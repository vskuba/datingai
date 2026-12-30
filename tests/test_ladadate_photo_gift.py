"""LadaDate: снимок в чат — два вопроса драйверу и один к `http`-ручке.

Драйвер (`site_chat_ladadate.py`) отвечает на «умеет ли» и «открыто ли»; ручка
`send_http_run` — на «как именно»: текст уходит первым (`/chat-send`), снимок едет
вторым POST-ом (`/chat-photo`) multipart-ом под той же сессией, и **отказ
снимка не топит текст**: реплика принята, подарок закрывается с причиной, файл
галереи не помечается отправленным — следующий круг вправе попробовать другой.

«Открыто ли» — не всегда «да»: снимок принимается только в платной текстовой
сессии мужчины, и с 07.12.2026 драйвер спрашивает `POST /chat-sync` под её
cookie. Ответ помним секундами, не часами: сессия живёт минуты.

Живого сайта в этих тестах нет: транспорт подменён `httpx.MockTransport`, выход
и настройки — заглушками. Снимок приходит **без адреса** (сайт не отдаёт URL),
поэтому превью в окне — адрес прокси панели для файла галереи
(`/api/dating/gallery/<анкета>/img/<файл>?w=…`): малая ширина — плитку диалога,
большая — ссылку полного размера. Что окно рисует `thumb`/`src` так же, как у
Luxee, — проверено чтением кода страницы, а не сетью.
"""

import inspect
import json
import pathlib
import re

import httpx
import pytest
from google_drive_.google_drive_bytes import GOOGLE_DRIVE_THUMB_SIZES

from src.dating import answer as answer_mod
from src.dating import photo_gift as gift_mod
from src.dating import send as send_mod
from src.dating import send_http
from src.dating import site_session as session_mod
from src.dating.site.site_base import DatingSiteChat, site_base_encode, site_base_render
from src.dating.site.site_chat_ladadate import DatingSiteChatLadadate
from src.dating.site.site_chat_luxee import DatingSiteChatLuxee
from src.dating.site.site_registry import site_registry_chat

pytestmark = pytest.mark.chat

# Presence LadaDate из продакшена (миграция 20260916170000 + `photo_path`):
# текст — ручка `/chat-send` с form-телом, снимок — `/chat-photo` тем же клиентом.
LADA = {'base': 'https://ladadate.com', 'driver': 'ladadate',
        'send': {'transport': 'http', 'path': '/chat-send',
                 'ok_mark': '"IsSuccess":true', 'encode': 'js_escape_form',
                 'body': 'id={{to}}&body={{text}}', 'photo_path': '/chat-photo'}}

# Анкета без базы: `send_http_run` берёт из неё только сессию и номер сайта.
LADA_PROFILE = {'id': 5, 'site_id': 343,
                'storage_state': json.dumps({'cookies': [
                    {'name': 'sess', 'value': 'v-1', 'domain': '.ladadate.com'}]})}

SHOT = {'raw': b'\xff\xd8\xff\xe0jpeg bytes\xff\xd9', 'kind': 'image/jpeg',
        'about': 'a girl by the sea',
        'file': {'id': 11, 'file_id': 'gf-99', 'name': 'sea.jpg',
                 'description': 'a girl by the sea'}}


@pytest.fixture
def http_ride(monkeypatch):
    """Транспорт и выход — заглушки: `send_http_run` ходит в MockTransport, а не на сайт.

    `ride` — то, чем тест управляет и чем читает: `seen` — все запросы по порядку,
    `paid` — что вернёт настройка `chat_photo_paid`, `json`/`code` — чем сайт
    ответит на снимок, `break_photo` — исключение вместо ответа (обрыв соединения).
    """
    ride = {'seen': [], 'paid': '0', 'code': 200,
            'json': {'IsSuccess': True, 'Message': ''}, 'break_photo': None}

    async def _setting(site_id, key, default=''):
        return ride['paid'] if key == 'chat_photo_paid' else default

    def _transport(proxy):
        async def _handle(request):
            ride['seen'].append(request)
            if request.url.path.endswith('/chat-photo'):
                if ride['break_photo']:
                    raise ride['break_photo']
                return httpx.Response(ride['code'], json=ride['json'])
            return httpx.Response(200, json={'IsSuccess': True, 'Message': ''})
        return httpx.MockTransport(_handle)

    async def _no_proxy(profile, claim=True):
        return ''

    monkeypatch.setattr(send_http, 'site_setting', _setting)
    monkeypatch.setattr(send_http, 'proxy_url', _no_proxy)
    monkeypatch.setattr(send_http, 'http_pool_transport', _transport)
    return ride


async def _send(http_ride, send=None, photo=None):
    """Одна отправка через настоящий `send_http_run` — с снимком или без."""
    return await send_http.send_http_run(LADA_PROFILE, LADA, send or LADA['send'],
                                     'u-g', 'hello there', 'uid-1', photo)


@pytest.fixture
def sync_ride(monkeypatch):
    """Дверь `site_session_post` вместо сайта — MockTransport: чем ей ответят.

    `ride` — чем тест управляет: `seen` — запросы по порядку, `json`/`code` —
    чем сайт ответит на `/chat-sync`, `html` — ответить не-JSON (страница
    входа под кодом успеха), `break_sync` — исключение вместо ответа.
    """
    ride = {'seen': [], 'code': 200,
            'json': {'IsSuccess': True, 'ChatSessions': []},
            'html': None, 'break_sync': None}

    def _transport():
        async def _handle(request):
            ride['seen'].append(request)
            if ride['break_sync']:
                raise ride['break_sync']
            if ride['html'] is not None:
                return httpx.Response(ride['code'], text=ride['html'])
            return httpx.Response(ride['code'], json=ride['json'])
        return httpx.MockTransport(_handle)

    async def _no_proxy(profile, claim=True):
        return ''

    monkeypatch.setattr(session_mod, 'http_pool_transport', _transport)
    monkeypatch.setattr(session_mod, 'proxy_url', _no_proxy)
    return ride


async def _open_question(sync_ride, uid='9001', profile=None):
    """Один вопрос драйвера «открыто ли» — через настоящую дверь сессии."""
    return await DatingSiteChatLadadate(LADA).chat_photo_open(
        343, LADA, profile if profile is not None else LADA_PROFILE, uid)


class TestTheDriverKnowsThePhoto:
    def test_the_driver_declares_photos(self):
        assert DatingSiteChatLadadate({}).chat_photo() is True

    def test_the_open_dialog_is_asked_not_assumed(self):
        """⚠ Молчаливого True больше нет: у базы ответ «закрыто», и LadaDate
        обязан переопределять вопрос, а не подразумевать open."""
        assert DatingSiteChatLadadate.chat_photo_open is not \
            DatingSiteChat.chat_photo_open

    def test_registry_picks_it_for_ladadate(self):
        driver = site_registry_chat({'driver': 'ladadate'})

        assert isinstance(driver, DatingSiteChatLadadate) and driver.chat_photo() is True

    def test_the_default_driver_still_sends_text_only(self):
        """⚠ Запас на всякий случай: сайту ещё не выдали драйвер — подхватывает
        умолчание goldenbride, текст идёт как ходил, без снимка."""
        driver = site_registry_chat({})

        assert not isinstance(driver, DatingSiteChatLadadate) and not driver.chat_photo()


class TestTheOpenQuestion:
    """`chat_photo_open` — один POST `/chat-sync` пустым телом под её cookie.

    Активно ровно тогда, когда в `ChatSessions` есть его строка с
    `IsTextChat: true`; всякая неудача — «закрыто» (fail closed).
    """

    async def test_the_paid_session_opens_the_photo(self, sync_ride):
        sync_ride['json'] = {'IsSuccess': True,
                             'ChatSessions': [{'AccountId': 9001,
                                              'IsTextChat': True, 'ChatMinutes': 4}]}

        assert await _open_question(sync_ride) is True
        assert len(sync_ride['seen']) == 1, 'один вопрос — один запрос'

    async def test_his_session_among_others_opens_it_too(self, sync_ride):
        """Номер сравниваем строкой: сайт шлёт `AccountId` и числом, и строкой."""
        sync_ride['json'] = {'IsSuccess': True, 'ChatSessions': [
            {'AccountId': '44', 'IsTextChat': True},
            {'AccountId': 9001, 'IsTextChat': True}]}

        assert await _open_question(sync_ride, uid='9001') is True

    async def test_nothing_of_his_says_closed(self, sync_ride):
        """Ни одной сессии — закрыто. Инцидент 07.12.2026: текст есть, сессии нет."""
        sync_ride['json'] = {'IsSuccess': True, 'ChatSessions': [],
                             'ChatRequests': [{'AccountId': 9001}]}

        assert await _open_question(sync_ride) is False

    async def test_someone_elses_session_is_not_hers_with_him(self, sync_ride):
        sync_ride['json'] = {'IsSuccess': True,
                             'ChatSessions': [{'AccountId': 777, 'IsTextChat': True}]}

        assert await _open_question(sync_ride) is False

    async def test_his_row_without_the_text_flag_is_closed(self, sync_ride):
        """⚠ Ровно та развилка инцидента: он отвечал через запрос, `IsTextChat`
        — false; снимок сайт отверг бы «Photos can be sent during an active
        chat», и дарить нечего."""
        sync_ride['json'] = {'IsSuccess': True,
                             'ChatSessions': [{'AccountId': 9001, 'IsTextChat': False}]}

        assert await _open_question(sync_ride) is False

    async def test_the_refused_answer_is_closed(self, sync_ride):
        sync_ride['json'] = {'IsSuccess': False, 'Reason': 'AUTH_REQUIRED'}

        assert await _open_question(sync_ride) is False

    async def test_the_answer_that_is_not_json_is_closed(self, sync_ride):
        """Страница входа под кодом успеха (редирект) — тоже «закрыто», не исключение."""
        sync_ride['html'] = '<html><body>Sign in</body></html>'

        assert await _open_question(sync_ride) is False

    async def test_the_broken_sync_is_closed_not_open(self, sync_ride):
        """Сбой сети решает «закрыто»: ложное «открыто» стоит отказа сайта."""
        sync_ride['break_sync'] = httpx.ConnectError('connection refused')

        assert await _open_question(sync_ride) is False

    async def test_the_profile_without_a_session_is_closed(self, sync_ride):
        """Дверь не пустит анкету без входа — и это «закрыто», а не авария круга."""
        assert await _open_question(sync_ride,
                                    profile={'id': 5, 'site_id': 343}) is False
        assert sync_ride['seen'] == [], 'на сайт не ходили'

    async def test_the_request_is_the_pages_sync(self, sync_ride):
        """Запрос — слово в слово как у страницы: пустое тело, JSON-заголовки,
        ссылка на `/chat`; cookie — её, а не анонимно."""
        await _open_question(sync_ride)
        request = sync_ride['seen'][0]

        assert request.method == 'POST' and request.url.path == '/chat-sync'
        assert request.content == b'', 'тело пустое — ручка ничего не ждёт'
        assert request.headers['content-type'] == 'application/json'
        assert request.headers['accept'] == 'application/json'
        assert request.headers['x-requested-with'] == 'XMLHttpRequest'
        assert request.headers['referer'] == 'https://ladadate.com/chat'
        assert 'sess=v-1' in request.headers.get('cookie', '')


class TestTheAnswerAgeIsTheDrivers:
    """Срок памяти ответа «открыто ли» — у драйвера: у LadaDate сессия живёт
    минуты, у Luxee медиа открывается разговором и не закрывается."""

    def test_lada_dates_clock_is_seconds(self):
        driver = DatingSiteChatLadadate({})

        assert driver.photo_open_ttl_yes == 60 and driver.photo_open_ttl_no == 60

    def test_the_old_sites_keep_the_hours(self):
        """⚠ Luxee и умолчание не тронуты: 6 часов на «открыто», полчаса на «закрыто»."""
        for driver in (DatingSiteChat({}), DatingSiteChatLuxee({})):
            assert driver.photo_open_ttl_yes == 6 * 3600
            assert driver.photo_open_ttl_no == 1800

    async def test_the_gift_asks_the_drivers_clock(self, monkeypatch):
        """`photo_gift.photo_gift_open` берёт срок у драйвера, своей у него больше нет."""
        asks = []

        class _Driver:
            photo_open_ttl_yes = 60
            photo_open_ttl_no = 60

            async def chat_photo_open(self, site_id, presence, profile, uid):
                asks.append(uid)
                return True

        class _Clock:
            now = 1000.0

            def monotonic(self):
                return self.now

        clock = _Clock()
        monkeypatch.setattr(gift_mod, 'time', clock)
        gift_mod._OPEN.clear()

        assert await gift_mod.photo_gift_open(_Driver(), 343, LADA, {'id': 5, 'site_id': 343},
                                    '9001') is True
        clock.now += 30
        assert await gift_mod.photo_gift_open(_Driver(), 343, LADA, {'id': 5, 'site_id': 343},
                                    '9001') is True
        assert asks == ['9001'], 'полминуты помним, не дёргаем сайт'
        clock.now += 40
        assert await gift_mod.photo_gift_open(_Driver(), 343, LADA, {'id': 5, 'site_id': 343},
                                    '9001') is True
        assert asks == ['9001', '9001'], 'минута платной сессии — спрашиваем снова'


class TestThePhotoRidesTheHttpHand:
    async def test_text_then_photo_under_one_session(self, http_ride):
        """Два запроса подряд, под одной сессией: текст — первым, снимок — следом."""
        result = await _send(http_ride, photo=SHOT)

        assert [r.url.path for r in http_ride['seen']] == ['/chat-send', '/chat-photo']
        assert result['ok'] is True and result['message_uid'] == 'uid-1'
        for request in http_ride['seen']:
            assert 'sess=v-1' in request.headers.get('cookie', ''), \
                'снимок едет под той же сессией, что и текст'

    async def test_the_text_request_carries_the_form(self, http_ride):
        """Текст — как и ходил: form-тело из `presence.send.body` с кодировкой сайта."""
        await _send(http_ride, photo=SHOT)
        request = http_ride['seen'][0]
        expected = site_base_render(LADA['send']['body'], 'u-g',
                                    site_base_encode('hello there', 'js_escape_form'),
                                    'uid-1')

        assert request.method == 'POST'
        assert request.headers['content-type'] == 'application/x-www-form-urlencoded'
        assert request.content.decode() == expected

    async def test_the_photo_request_is_the_pages_multipart(self, http_ride):
        """Снимок — multipart, как на странице: поля `id`/`uid`/`isPaid` и файл.

        ⚠ `Content-Type` задаёт **запрос**, а не клиент: заголовок-умолчание
        клиента (`application/x-www-form-urlencoded`) подменило бы тип multipart-а.
        """
        await _send(http_ride, photo=SHOT)
        request = http_ride['seen'][1]
        body = request.content.decode('latin-1')

        assert request.headers['content-type'].startswith('multipart/form-data; boundary=')
        assert request.headers['x-requested-with'] == 'XMLHttpRequest'
        assert request.headers['accept'] == 'application/json'
        assert re.search(r'name="id"\r?\n\r?\nu-g\r?\n', body), 'поля формы — как у страницы'
        assert re.search(r'name="uid"\r?\n\r?\n[0-9a-f]{32}\r?\n', body), \
            'uid снимка — свежий случайный hex, не адрес сообщения'
        assert re.search(r'name="isPaid"\r?\n\r?\nfalse\r?\n', body), \
            'умолчание — бесплатно (`chat_photo_paid` = `0`)'
        assert re.search(r'content-disposition: form-data; name="file"; '
                         r'filename="photo\.jpg"', body, re.I)
        assert re.search(r'content-type: image/jpeg', body, re.I)
        assert SHOT['raw'] in request.content, 'файл — те самые байты снимка'

    async def test_paid_setting_flips_is_paid(self, http_ride):
        """Настройка сайта `chat_photo_paid` — единственное, чем платность берётся."""
        http_ride['paid'] = '1'
        await _send(http_ride, photo=SHOT)
        body = http_ride['seen'][1].content.decode('latin-1')

        assert re.search(r'name="isPaid"\r?\n\r?\ntrue\r?\n', body)

    async def test_the_preview_says_paid_or_free(self, http_ride):
        """Владелец 18.12.2026: окно метит снимок — платно или бесплатно ушёл."""
        (free,) = (await _send(http_ride, photo=SHOT))['media']
        http_ride['paid'] = '1'
        (paid,) = (await _send(http_ride, photo=SHOT))['media']
        (forced,) = (await _send(http_ride, photo={**SHOT, 'paid': False}))['media']

        assert free['paid'] is False and paid['paid'] is True
        assert forced['paid'] is False, 'решение вызывающего важнее настройки сайта'

    async def test_every_photo_gets_a_fresh_uid(self, http_ride):
        """Два снимка подряд — два разных `uid`: сайт кладёт их в разные места."""
        await _send(http_ride, photo=SHOT)
        await _send(http_ride, photo=SHOT)
        uids = [re.search(r'name="uid"\r?\n\r?\n([0-9a-f]{32})\r?\n',
                          r.content.decode('latin-1')).group(1)
                for r in http_ride['seen'] if r.url.path.endswith('/chat-photo')]

        assert len(uids) == 2 and len(set(uids)) == 2

    async def test_the_success_comes_back_without_an_address(self, http_ride):
        """Сайт снимок принял, но адреса не отдал — превью берёт прокси панели.

        `media` — элемент с `thumb` и `src`: адрес прокси галереи для
        **отправленного** файла (малая ширина — плитку диалога, большая —
        полный размер); подпись доложит `_media_about` при записи. Переотправка
        не нужна, реплика принята.
        """
        result = await _send(http_ride, photo=SHOT)

        assert result['ok'] is True and result['status'] == 200
        assert 'photo_error' not in result
        (item,) = result['media']
        assert item['thumb'] == '/api/dating/gallery/5/img/gf-99?w=200'
        assert item['src'] == '/api/dating/gallery/5/img/gf-99?w=1600'

    async def test_the_refusal_keeps_the_text_and_names_the_reason(self, http_ride):
        """⚠ Снимок сайт не принял — текст **не** переотправляется.

        Реплика принята (её уже увидел собеседник), а причина отказа едет в
        `photo_error`: вызывающий закроет подарок с причиной и не пометит файл
        галереи отправленным.
        """
        http_ride['json'] = {'IsSuccess': False, 'Message': 'photo is too large'}
        result = await _send(http_ride, photo=SHOT)

        assert [r.url.path for r in http_ride['seen']] == ['/chat-send', '/chat-photo'], \
            'текст ушёл один раз, снимок не повторяется'
        assert result['ok'] is True and 'media' not in result
        assert result['photo_error'] == 'photo is too large'

    async def test_the_broken_hand_is_a_reason_not_a_failure(self, http_ride):
        """Обрыв на снимок — та же причина, а не провал отправки: текст уже ушёл."""
        http_ride['break_photo'] = httpx.ReadError('connection reset')
        result = await _send(http_ride, photo=SHOT)

        assert result['ok'] is True and 'media' not in result
        assert result['photo_error'].startswith('ReadError')

    async def test_without_a_photo_path_the_ride_goes_alone(self, http_ride):
        """Без `photo_path` снимок молча остаётся: уходит одна реплика текстом."""
        send = {k: v for k, v in LADA['send'].items() if k != 'photo_path'}
        result = await _send(http_ride, send=send, photo=SHOT)

        assert [r.url.path for r in http_ride['seen']] == ['/chat-send']
        assert result['ok'] is True
        assert 'media' not in result and 'photo_error' not in result


class TestTheGiftPreviewIsTheGalleryProxy:
    """Превью принятого снимка — прокси панели для файла галереи, без новых ручек.

    Сайт адреса не отдаёт, поэтому `thumb`/`src` строит `gallery_img_url`: прокси
    галереи сверяет владельца файла и тянет байты с Диска; ширины — из закрытого
    набора прокси (`GOOGLE_DRIVE_THUMB_SIZES`). Окно рисует их так же, как у
    Luxee: корень-относительный адрес годится прямо в `<img src>`.
    """

    def test_the_url_is_the_proxy_route_of_the_sent_file(self):
        item = send_http._http_photo_media(LADA_PROFILE, SHOT)[0]

        assert item['thumb'] == '/api/dating/gallery/5/img/gf-99?w=200'
        assert item['src'] == '/api/dating/gallery/5/img/gf-99?w=1600'
        assert send_http.GALLERY_PREVIEW_THUMB_W in GOOGLE_DRIVE_THUMB_SIZES
        assert send_http.GALLERY_PREVIEW_SRC_W in GOOGLE_DRIVE_THUMB_SIZES

    def test_the_saved_row_carries_the_preview_and_the_caption(self):
        """Запись в переписке — превью плюс подпись из описания файла галереи."""
        media = send_mod._media_about(send_http._http_photo_media(LADA_PROFILE, SHOT),
                                      SHOT)

        assert media == [{'thumb': '/api/dating/gallery/5/img/gf-99?w=200',
                          'src': '/api/dating/gallery/5/img/gf-99?w=1600',
                          'about': 'a girl by the sea'}]

    def test_the_photo_without_a_gallery_file_keeps_the_bare_item(self):
        """⚠ Снимка галереи нет — превью не обещаем: элемент голый, подпись
        (`about`) всё равно доложится `_media_about` как раньше."""
        assert send_http._http_photo_media({'id': 5}, {'raw': b'x'}) == [{}]
        assert send_mod._media_about([{}], {'about': 'a girl by the sea'}) == \
            [{'about': 'a girl by the sea'}]

    def test_the_window_renders_thumb_and_src_like_luxee(self):
        """Окно диалога рисует `x.thumb || x.src` в картинке и `x.src || x.thumb`
        в ссылке — те же ключи, что у Luxee; корень-относительный адрес годится
        прямо в `src` (страница и прокси на одном хосте)."""
        html = (pathlib.Path(__file__).resolve().parents[1]
                / 'data/uvicorn/template/admin/dating/profile.html').read_text(encoding='utf-8')

        assert 'x.thumb || x.src' in html and 'x.src || x.thumb' in html
        assert 'x.about' in html


class TestTheRefusalClosesTheGiftWithoutTheGallery:
    async def test_the_refusal_closes_with_a_reason(self, monkeypatch):
        """Подарок с `raw: None` закрывается причиной — и галерею не трогает.

        Снимок обещан, но в чат не дошёл: файл обязан остаться свободным, иначе
        следующий круг не попробует другой.
        """
        done, gallery = [], []

        async def _done(intention_id, why, shot=0):
            done.append((intention_id, why, shot))

        async def _sent(profile_id, site_id, uid, file_id):
            gallery.append((profile_id, site_id, uid, file_id))

        monkeypatch.setattr(answer_mod, 'chat_intention_done', _done)
        monkeypatch.setattr(answer_mod, 'companion_gallery_sent', _sent)
        async def _log(*a, **k):
            pass

        monkeypatch.setattr(answer_mod, 'log_write', _log)

        await answer_mod._gift_close({'id': 5, 'site_id': 343}, 'u-g',
                                     {'intention_id': 77, 'raw': None,
                                      'why': 'снимок не принят: photo is too large'})

        # ⚠ Отказ закрывается с нулевой меткой: снимка не было, и контекст
        # намерения остаётся нетронутым — превью показывать не из чего.
        assert done == [(77, 'без снимка: снимок не принят: photo is too large', 0)]
        assert gallery == []

    async def test_the_shot_closes_with_the_gallery(self, monkeypatch):
        """Противовес: снимок дошёл — галерея помечена, намерение закрыто с именем."""
        done, gallery = [], []

        async def _done(intention_id, why, shot=0):
            done.append((intention_id, why, shot))

        async def _sent(profile_id, site_id, uid, file_id):
            gallery.append((profile_id, site_id, uid, file_id))

        monkeypatch.setattr(answer_mod, 'chat_intention_done', _done)
        monkeypatch.setattr(answer_mod, 'companion_gallery_sent', _sent)
        async def _log(*a, **k):
            pass

        monkeypatch.setattr(answer_mod, 'log_write', _log)

        await answer_mod._gift_close({'id': 5, 'site_id': 343}, 'u-g',
                                     {'intention_id': 77, 'raw': b'jpeg',
                                      'file': {'id': 7, 'name': 'sea.jpg'}})

        # ⚠ Снимок закрывается меткой номер 7: колонка «Сделано» покажет им
        # ушедший кадр, а не свежий отбор.
        assert done == [(77, 'снимок ушёл с ответом: sea.jpg', 7)]
        assert gallery == [(5, 343, 'u-g', 7)]

    def test_the_refusal_wiring_is_in_the_answer(self):
        """Ответ обязан гасить `raw` при `photo_error` — иначе галерея заняла бы зря."""
        source = inspect.getsource(answer_mod.answer_run)

        assert "result.get('photo_error')" in source and "'raw': None" in source