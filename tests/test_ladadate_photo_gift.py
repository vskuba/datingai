"""LadaDate: снимок в чат — два вопроса драйверу и один к `http`-ручке.

Драйвер (`site_chat_ladadate.py`) отвечает на «умеет ли» и «открыто ли»; ручка
`_send_http` — на «как именно»: текст уходит первым (`/chat-send`), снимок едет
вторым POST-ом (`/chat-photo`) multipart-ом под той же сессией, и **отказ
снимка не топит текст**: реплика принята, подарок закрывается с причиной, файл
галереи не помечается отправленным — следующий круг вправе попробовать другой.

Живого сайта в этих тестах нет: транспорт подменён `httpx.MockTransport`, выход
и настройки — заглушками. Что снимок приходит **без адреса** (сайт не отдаёт URL)
и потому окно рисует только подпись — проверено чтением кода страницы, а не сетью.
"""

import inspect
import json
import re

import httpx
import pytest

from src.dating import answer as answer_mod
from src.dating import send as send_mod
from src.dating.site.site_base import site_base_encode, site_base_render
from src.dating.site.site_chat_ladadate import DatingSiteChatLadadate
from src.dating.site.site_registry import site_registry_chat

pytestmark = pytest.mark.chat

# Presence LadaDate из продакшена (миграция 20260916170000 + `photo_path`):
# текст — ручка `/chat-send` с form-телом, снимок — `/chat-photo` тем же клиентом.
LADA = {'base': 'https://ladadate.com', 'driver': 'ladadate',
        'send': {'transport': 'http', 'path': '/chat-send',
                 'ok_mark': '"IsSuccess":true', 'encode': 'js_escape_form',
                 'body': 'id={{to}}&body={{text}}', 'photo_path': '/chat-photo'}}

# Анкета без базы: `_send_http` берёт из неё только сессию и номер сайта.
LADA_PROFILE = {'id': 5, 'site_id': 343,
                'storage_state': json.dumps({'cookies': [
                    {'name': 'sess', 'value': 'v-1', 'domain': '.ladadate.com'}]})}

SHOT = {'raw': b'\xff\xd8\xff\xe0jpeg bytes\xff\xd9', 'kind': 'image/jpeg',
        'about': 'a girl by the sea'}


@pytest.fixture
def http_ride(monkeypatch):
    """Транспорт и выход — заглушки: `_send_http` ходит в MockTransport, а не на сайт.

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

    monkeypatch.setattr(send_mod, 'site_setting', _setting)
    monkeypatch.setattr(send_mod, 'proxy_url', _no_proxy)
    monkeypatch.setattr(send_mod, 'http_pool_transport', _transport)
    return ride


async def _send(http_ride, send=None, photo=None):
    """Одна отправка через настоящий `_send_http` — с снимком или без."""
    return await send_mod._send_http(LADA_PROFILE, LADA, send or LADA['send'],
                                     'u-g', 'hello there', 'uid-1', photo)


class TestTheDriverKnowsThePhoto:
    def test_the_driver_declares_photos(self):
        assert DatingSiteChatLadadate({}).chat_photo() is True

    async def test_the_open_dialog_needs_no_asking(self):
        """Отправки снимков не переключаются — спрашивать сайт не о чем.

        ⚠ Порядок «сначала текст, потом снимок» сам держит условие «работает в
        активном чате»: без текста диалога снимок не уйдёт.
        """
        assert await DatingSiteChatLadadate({}).chat_photo_open(343, LADA, 'girl', 'u-g')

    def test_registry_picks_it_for_ladadate(self):
        driver = site_registry_chat({'driver': 'ladadate'})

        assert isinstance(driver, DatingSiteChatLadadate) and driver.chat_photo() is True

    def test_the_default_driver_still_sends_text_only(self):
        """⚠ Запас на всякий случай: сайту ещё не выдали драйвер — подхватывает
        умолчание goldenbride, текст идёт как ходил, без снимка."""
        driver = site_registry_chat({})

        assert not isinstance(driver, DatingSiteChatLadadate) and not driver.chat_photo()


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

    async def test_every_photo_gets_a_fresh_uid(self, http_ride):
        """Два снимка подряд — два разных `uid`: сайт кладёт их в разные места."""
        await _send(http_ride, photo=SHOT)
        await _send(http_ride, photo=SHOT)
        uids = [re.search(r'name="uid"\r?\n\r?\n([0-9a-f]{32})\r?\n',
                          r.content.decode('latin-1')).group(1)
                for r in http_ride['seen'] if r.url.path.endswith('/chat-photo')]

        assert len(uids) == 2 and len(set(uids)) == 2

    async def test_the_success_comes_back_without_an_address(self, http_ride):
        """Сайт снимок принял, но адреса не отдал — в окне остаётся подпись.

        `media` — пустой элемент: окно дорисует его как «снимок без ссылки» с
        подписью `about`; переотправка не нужна, реплика принята.
        """
        result = await _send(http_ride, photo=SHOT)

        assert result['ok'] is True and result['status'] == 200
        assert result['media'] == [{}] and 'photo_error' not in result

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


class TestTheRefusalClosesTheGiftWithoutTheGallery:
    async def test_the_refusal_closes_with_a_reason(self, monkeypatch):
        """Подарок с `raw: None` закрывается причиной — и галерею не трогает.

        Снимок обещан, но в чат не дошёл: файл обязан остаться свободным, иначе
        следующий круг не попробует другой.
        """
        done, gallery = [], []

        async def _done(intention_id, why):
            done.append((intention_id, why))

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

        assert done == [(77, 'без снимка: снимок не принят: photo is too large')]
        assert gallery == []

    async def test_the_shot_closes_with_the_gallery(self, monkeypatch):
        """Противовес: снимок дошёл — галерея помечена, намерение закрыто с именем."""
        done, gallery = [], []

        async def _done(intention_id, why):
            done.append((intention_id, why))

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

        assert done == [(77, 'снимок ушёл с ответом: sea.jpg')]
        assert gallery == [(5, 343, 'u-g', 7)]

    def test_the_refusal_wiring_is_in_the_answer(self):
        """Ответ обязан гасить `raw` при `photo_error` — иначе галерея заняла бы зря."""
        source = inspect.getsource(answer_mod.answer_run)

        assert "result.get('photo_error')" in source and "'raw': None" in source