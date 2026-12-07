"""Выход админ-панели (настройка сайта `panel_proxy_id`) — один выход на всё.

Панель Step2Love блокирует адрес прод-сервера, а учётка агентства входит через
жилой прокси. Настройка сайта отвечает, **через какой выход** панель ходит: вход
сценарием соседа, проверка сессии по cookie и все запросы к страницам панели.

## ⚠⚠ Главный сторож здесь — отказ закрыт (fail closed)

Неразрешимый ненулевой выход **не даёт** панели уйти напрямую: прямой запрос
пришёл бы с того адреса, который панель уже заблокировала. Поэтому здесь три
группы проверок по одной и той же схеме:

    настройка 0     — всё как раньше, напрямую (пустой `proxy` у клиента);
    настройка N     — клиент и прогон получают выход N из реестра соседа;
    настройка, где N не разрешается — честная ошибка, ни одного запроса наружу.

Последняя — цена молчания: тихий откат впрямую панель увидела бы как второй
адрес у одной сессии и посчитала бы угоном.

⚠ Проверка не зависит от галочки `proxy_enabled` — она про анкеты (девушек), а
панель — учётка агентства, и идёт через выход и при снятой галочке.

## Заглушки

Сосед — `rhapsody_fake.py` (реестр прокси: выходы №7 и №8), панель —
`panel_fake.py` (`PANEL_FAKE_URL` и cookie того же домена). Ни один тест сюда не
ходит наружу: клиент панели подменяется вместе с `proxy`, чтобы номер выхода
было чем поймать.
"""

import httpx
import pytest

from src.dating import panel_fetch as panel_fetch_module
from src.dating import panel as panel_module
from src.dating import proxy as proxy_module
from src.dating.panel import panel_check, panel_login
from src.dating.panel_fetch import (DatingPanelFetchError, panel_fetch_html,
                                    panel_fetch_post)
from src.dating.proxy import DatingProxyError, proxy_panel, proxy_panel_ip
from src.dating.site_setting import SITE_KNOWN
from tests.panel_fake import (PANEL_FAKE_STATE, PANEL_FAKE_URL,
                              panel)  # noqa: F401 — фикстура

pytestmark = pytest.mark.core

# Номер выдуманный: живые настройки задевать нельзя (тот же диапазон, что у
# соседних проверок панели).
SITE = 999_783

# Выходы поддельного соседа: №7 — годный (пинг прошёл), №8 — пинг не прошёл.
EXIT_SEVEN = 'socks5://panel:pass@10.7.0.1:1080'
EXIT_SEVEN_IP = '10.7.0.1'
EXIT_EIGHT = 'socks5://panel2:pass@10.7.0.2:1080'


@pytest.fixture
async def exit_setting(monkeypatch):
    """Настройка сайта из словаря: `values[(site_id, ключ)] = значение`.

    ⚠ Кэш выхода чистится **до и после**: срок его — пять минут, и выход,
    разрешённый одним тестом, обслужил бы следующий из кэша — а настройка у того
    своя, и проверка стала бы ложью. Кэш реестра соседа — по той же причине:
    готовый список прокси спрятал бы и отказ «сосед молчит».
    """
    values = {}

    async def fake_setting(site_id, key):
        return values.get((int(site_id), str(key)))

    monkeypatch.setattr(proxy_module, 'site_setting', fake_setting)
    _clear_caches()
    yield values
    _clear_caches()


def _clear_caches() -> None:
    """Оба кэша выхода — прокси-модуля и модуля соседа — к пустому."""
    from src.rhapsody import rhapsody_api

    proxy_module._panel_proxy_cache.clear()
    rhapsody_api._proxy_cache.update({'rows': None, 'at': 0.0})


class TestSetting:
    """Настройка зарегистрирована: без записи в реестре она не доедет до страницы."""

    def test_setting_registered(self):
        row = SITE_KNOWN['panel_proxy_id']

        assert row['title'] == 'Выход панели: номер прокси в реестре'
        assert row['kind'] == 'number'
        assert row['default'] == '0'
        assert row['min'] == 0


class TestPanelExit:
    """Разрешение выхода: номер из настройки → строка реестра соседа."""

    async def test_zero_setting_goes_direct(self, exit_setting, rhapsody):
        # Пустая настройка — прямая панель, как до выходов: ни похода к реестру.
        assert await proxy_panel(SITE) == (0, '')
        assert await proxy_panel_ip(SITE) == ''
        assert [c for c in rhapsody.calls if 'proxy/address' in c[1]] == []

    async def test_nonzero_setting_resolves_the_exit(self, exit_setting, rhapsody):
        exit_setting[(SITE, 'panel_proxy_id')] = '7'

        assert await proxy_panel(SITE) == (7, EXIT_SEVEN)
        assert await proxy_panel_ip(SITE) == EXIT_SEVEN_IP

    async def test_exit_resolved_once_per_window(self, exit_setting, rhapsody):
        # Кэш: второй поход за той же строкой — без второго запроса к реестру.
        exit_setting[(SITE, 'panel_proxy_id')] = '7'

        await proxy_panel(SITE)
        await proxy_panel(SITE)
        await proxy_panel_ip(SITE)

        assert len([c for c in rhapsody.calls if 'proxy/address' in c[1]]) == 1

    async def test_exit_with_failed_ping_is_still_an_exit(
            self, exit_setting, rhapsody):
        # Номер из настройки — явный выбор человека; сдохший пинг его не отменяет.
        exit_setting[(SITE, 'panel_proxy_id')] = '8'

        assert await proxy_panel(SITE) == (8, EXIT_EIGHT)

    async def test_unknown_exit_fails_closed(self, exit_setting, rhapsody):
        # Отказ **не кэшируется**: следующий круг имеет право разрешить выход снова.
        # ⚠ Считаем не походы к реестру, а кэш: у модуля соседа свой срок в 15 секунд,
        # и второй поход за той же строкой обслужился бы из него — походы здесь
        # не то, что проверяется.
        exit_setting[(SITE, 'panel_proxy_id')] = '99'

        with pytest.raises(DatingProxyError, match='прокси #99'):
            await proxy_panel(SITE)
        assert SITE not in proxy_module._panel_proxy_cache, \
            'отказ ушёл бы в кэш, и следующий круг не смог бы разрешить выход снова'
        with pytest.raises(DatingProxyError, match='прокси #99'):
            await proxy_panel(SITE)

    async def test_offline_neighbor_fails_closed(self, exit_setting, rhapsody):
        # Сосед молчит — выход не разрешается, а прямой поход запрещён.
        exit_setting[(SITE, 'panel_proxy_id')] = '7'
        rhapsody.offline()

        with pytest.raises(DatingProxyError, match='сосед молчит'):
            await proxy_panel(SITE)

    async def test_broken_setting_fails_closed(self, exit_setting, monkeypatch):
        # Настройка не прочиталась — отказ, а не прямая панель: при заданном
        # выходе прямой поход ушёл бы с заблокированного адреса.
        async def broken(site_id, key):
            raise ValueError('база молчит')

        monkeypatch.setattr(proxy_module, 'site_setting', broken)

        with pytest.raises(DatingProxyError, match='не прочиталась'):
            await proxy_panel(SITE)


@pytest.fixture
def check(monkeypatch):
    """Проверка сессии под подменяемыми дверями: что ушло и чем кончилось."""
    seen = {'proxies': [], 'cookies': [], 'saved': []}

    async def url(site_id):
        return PANEL_FAKE_URL

    async def row(site_id):
        return {'panel_state': PANEL_FAKE_STATE}

    async def save(site_id, answer):
        seen['saved'].append(answer)

    async def config(site_id):
        return {'base': PANEL_FAKE_URL, 'alive': []}

    async def check_answer(client, cookies, cfg, values=None):
        seen['cookies'].append(cookies)

        return {'status': 'online', 'error': '', 'ms': 5}

    class _Redis:
        def delete(self, *keys):
            pass

    def client(proxy: str = ''):
        seen['proxies'].append(proxy)

        return httpx.AsyncClient()

    monkeypatch.setattr(panel_module, '_url', url)
    monkeypatch.setattr(panel_module, '_row', row)
    monkeypatch.setattr(panel_module, '_save', save)
    monkeypatch.setattr(panel_module, '_config', config)
    monkeypatch.setattr(panel_module, 'redis_conn_get', _Redis)
    monkeypatch.setattr(panel_module, 'http_heartbeat_check', check_answer)
    monkeypatch.setattr(panel_module, 'http_heartbeat_client', client)

    return seen


class TestCheckExit:
    """Проверка сессии: клиент получает адрес выхода, отказ — без запроса."""

    async def test_zero_exit_checks_directly(self, exit_setting, check):
        answer = await panel_check(SITE)

        assert answer['status'] == 'online'
        assert check['proxies'] == [''], 'клиент без выхода — напрямую'
        assert check['cookies'] and check['cookies'][0].get('SID') == 's1'
        assert check['saved'] == [answer]

    async def test_nonzero_exit_checks_through_it(self, exit_setting, check):
        exit_setting[(SITE, 'panel_proxy_id')] = '7'

        answer = await panel_check(SITE)

        assert answer['status'] == 'online'
        assert check['proxies'] == [EXIT_SEVEN]

    async def test_unresolvable_exit_is_error_not_offline(self, exit_setting,
                                                          check):
        # ⚠ `error`, а не `offline`: иначе круг гонял бы браузер соседа из-за
        # нашей же настройки, а не из-за панели. И ни одного запроса наружу.
        exit_setting[(SITE, 'panel_proxy_id')] = '99'

        answer = await panel_check(SITE)

        assert answer['status'] == 'error'
        assert 'прокси #99' in answer['error']
        assert check['proxies'] == []
        assert check['cookies'] == []
        assert check['saved'] == []


@pytest.fixture
def login(monkeypatch, rhapsody):
    """Вход сценарием: сценарий сайта есть, двери сессии — записывают и молчат.

    ⚠ У поддельного соседа нет вкладок и их состояния, поэтому снятие состояния,
    погашение вкладки и запись cookie подменяются здесь — под проверкой остаётся
    то, ради чего выход заведён: **номер выхода в теле прогона** соседнему
    сценарию. Сам прогон идёт настоящей дверью `scenario_run` через HTTP-заглушку.
    """
    seen = {'saved': [], 'states': []}

    rhapsody.scenarios.append({'id': 511, 'site_id': SITE,
                               'name': panel_module.PANEL_SCENARIO})

    async def state(session_id):
        return {'cookies': [{'name': 'SID', 'value': 's1',
                             'domain': 'panel.test'}], 'origins': []}

    async def close(session_id):
        pass

    async def state_save(site_id, st):
        seen['states'].append(st)

    async def save(site_id, answer):
        seen['saved'].append(answer)

    monkeypatch.setattr(panel_module, 'rhapsody_api_session_state', state)
    monkeypatch.setattr(panel_module, '_session_close', close)
    monkeypatch.setattr(panel_module, '_state_save', state_save)
    monkeypatch.setattr(panel_module, '_save', save)

    return seen


class TestLoginExit:
    """Вход сценарием: номер выхода уезжает соседу в теле прогона."""

    async def test_login_sends_the_exit_to_the_neighbor(self, exit_setting,
                                                        login, rhapsody):
        exit_setting[(SITE, 'panel_proxy_id')] = '7'

        answer = await panel_login(SITE)

        assert answer == {'status': 'ok', 'error': ''}
        body = rhapsody.bodies['/api/browser/scenario/511/run']
        assert body['proxy_id'] == 7, 'вход ушёл бы с адреса сервера'
        assert body['keep_session'] is True, 'вкладку гасить нельзя — cookie с неё'
        assert login['states'] and login['states'][0]['cookies']

    async def test_zero_exit_still_runs_the_scenario(self, exit_setting, login,
                                                     rhapsody):
        answer = await panel_login(SITE)

        assert answer == {'status': 'ok', 'error': ''}
        body = rhapsody.bodies['/api/browser/scenario/511/run']
        assert body['proxy_id'] == 0, 'ноль — выход не нужен, прогон всё равно идёт'

    async def test_unresolvable_exit_saves_error_without_run(self, exit_setting,
                                                             login, rhapsody):
        exit_setting[(SITE, 'panel_proxy_id')] = '99'

        answer = await panel_login(SITE)

        assert answer['status'] == 'error'
        assert 'прокси #99' in answer['error']
        assert not any(p.endswith('/run') for _, p in rhapsody.calls), \
            'прогон ушёл бы без разрешённого выхода'
        assert login['saved'] and login['saved'][0]['status'] == 'error'


@pytest.fixture
def fetch(panel, monkeypatch):
    """Чтение панели: клиент пишется вместе с `proxy`, журнал — вместе с `proxy_ip`.

    ⚠ Подменяется клиент и **запись журнала** (`request_write`), а не `_note`:
    строка журнала собирается настоящей `_note`, и в ней проверяется то, ради чего
    выход виден в журнале, — адрес, под которым панель нас видела.
    """
    seen = {'proxies': [], 'notes': []}

    async def url(site_id):
        return PANEL_FAKE_URL

    async def row(site_id):
        return {'panel_state': PANEL_FAKE_STATE}

    async def note_write(**kwargs):
        seen['notes'].append(kwargs)

    def client(proxy: str = ''):
        seen['proxies'].append(proxy)

        return httpx.AsyncClient(transport=httpx.MockTransport(panel.answer),
                                 follow_redirects=True)

    monkeypatch.setattr(panel_module, '_url', url)
    monkeypatch.setattr(panel_module, '_row', row)
    monkeypatch.setattr(panel_fetch_module, 'http_heartbeat_client', client)
    monkeypatch.setattr('src.dating.request.request_write', note_write)

    return seen


class TestFetchExit:
    """Страницы и формы панели: все запросы — одним выходом сайта."""

    async def test_zero_exit_fetches_directly(self, exit_setting, fetch):
        page = await panel_fetch_html(SITE, 'userchatmessages')

        assert page, 'панель ничего не ответила'
        assert fetch['proxies'] == ['']
        assert fetch['notes'] and fetch['notes'][-1]['proxy_ip'] == ''

    async def test_nonzero_exit_fetches_through_it(self, exit_setting, fetch):
        exit_setting[(SITE, 'panel_proxy_id')] = '7'

        page = await panel_fetch_html(SITE, 'userchatmessages')
        said = await panel_fetch_post(SITE, 'usermessage', {'ToBody': 'привет'})

        assert page and said
        assert fetch['proxies'] == [EXIT_SEVEN, EXIT_SEVEN], \
            'чтение и отправка разошлись бы по адресам — два адреса у одной сессии'
        assert fetch['notes'][-1]['proxy_ip'] == EXIT_SEVEN_IP

    async def test_unresolvable_exit_fails_closed_without_request(self,
                                                                  exit_setting,
                                                                  fetch):
        exit_setting[(SITE, 'panel_proxy_id')] = '99'

        with pytest.raises(DatingPanelFetchError, match='прокси #99'):
            await panel_fetch_html(SITE, 'userchatmessages')

        assert fetch['proxies'] == [], 'клиент-panel ушёл бы без разрешённого выхода'
        # ⚠ Журнал соседней двери (`door='rhapsody'` — сам поход за реестром) — не
        #-panel: проверяется, что строк **панели** в журнале нет вовсе.
        assert [n for n in fetch['notes'] if n['door'] == 'panel'] == []