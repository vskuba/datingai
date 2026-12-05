"""Звезда избранного у Luxee: событие сокета панели, а не сценарий.

Сокет подменён целиком: живого HTTP и сокетов в сюите нет (`testing.md`, §1.2).
"""
import asyncio
from contextlib import asynccontextmanager

import pytest

from src.dating.panel_fetch import DatingPanelFetchError
from src.dating.site import site_socket_luxee as luxee
from src.dating.site.site_favorite import (SITE_FAVORITE_LUXEE_OFF, SITE_FAVORITE_LUXEE_ON,
                                           DatingSiteFavoriteLuxee)
from src.dating.site.site_registry import site_registry_favorite

pytestmark = pytest.mark.chat

GIRL_PROFILE = {'id': 59, 'site_id': 999344, 'profile_id': '622180'}
OUR_OUTER = '3161905'
HIM = '3184791'
IDENTITY = f'{OUR_OUTER}_{HIM}'


@pytest.fixture
def sock(monkeypatch):
    """Поддельный сокет: что отправили и что ответит сервер."""
    state = {'sent': [], 'confirm': True, 'channels': [
        {'identity': IDENTITY, 'favorite': '1', 'lastActivity': 2},
        {'identity': f'{OUR_OUTER}_555', 'favorite': '2', 'lastActivity': 1}]}

    class _Sock:
        async def emit(self, event, payload):
            state['sent'].append(payload)

    @asynccontextmanager
    async def _open(site_id, presence, owner):
        yield _Sock()

    async def _outer(s, girls):
        return {OUR_OUTER: '622180'}

    async def _channels(s, girl):
        return list(state['channels'])

    async def _wait(s, match):
        if not state['confirm']:
            raise asyncio.TimeoutError()
        payload = state['sent'][-1]['data']
        update = {'message': {'channel': {'identity': payload['identity'],
                                          'favorite': payload['status']}}}
        assert match('server_c_update', update), 'сверка подтверждения не узнала своё'
        return update

    monkeypatch.setattr(luxee, 'site_socket_luxee_open', _open)
    monkeypatch.setattr(luxee, 'site_socket_luxee_outer', _outer)
    monkeypatch.setattr(luxee, 'site_socket_luxee_channels', _channels)
    monkeypatch.setattr(luxee, '_wait', _wait)
    # ⚠ Поиск диалога живёт у отправки и держит свои ссылки на функции сокета.
    from src.dating import send_panel_socket
    monkeypatch.setattr(send_panel_socket, 'site_socket_luxee_outer', _outer)
    monkeypatch.setattr(send_panel_socket, 'site_socket_luxee_channels', _channels)

    return state


class TestTheRegistryPicksIt:
    def test_luxee_stars_by_handle(self):
        driver = site_registry_favorite({'driver': 'luxee'})

        assert isinstance(driver, DatingSiteFavoriteLuxee) and driver.by_handle()


class TestTheStar:
    async def test_add_sends_the_page_event_and_waits_for_the_update(self, sock):
        got = await DatingSiteFavoriteLuxee({}).add(GIRL_PROFILE, HIM)

        assert got == {'ok': True, 'error': ''}
        sent = sock['sent'][-1]
        assert sent['type'] == 'cl_tg_favorite'
        assert sent['data'] == {'ownerUid': 622180, 'identity': IDENTITY,
                                'status': SITE_FAVORITE_LUXEE_ON}

    async def test_forget_sends_off(self, sock):
        got = await DatingSiteFavoriteLuxee({}).forget(GIRL_PROFILE, HIM)

        assert got['ok'] is True
        assert sock['sent'][-1]['data']['status'] == SITE_FAVORITE_LUXEE_OFF

    async def test_no_confirmation_is_a_refusal_naming_the_limit(self, sock):
        """⚠ Сверх 20 избранных панель молчит — это отказ, а не удача."""
        sock['confirm'] = False

        got = await DatingSiteFavoriteLuxee({}).add(GIRL_PROFILE, HIM)

        assert got['ok'] is False and '20' in got['error']

    async def test_no_dialog_is_a_refusal_without_sending(self, sock):
        got = await DatingSiteFavoriteLuxee({}).add(GIRL_PROFILE, '999999')

        assert got['ok'] is False and sock['sent'] == []

    async def test_girl_without_site_number(self, sock):
        got = await DatingSiteFavoriteLuxee({}).add({'site_id': 999344}, HIM)

        assert got['ok'] is False and sock['sent'] == []


class TestTheList:
    async def test_only_starred_dialogs_and_only_his_side(self, sock):
        assert await DatingSiteFavoriteLuxee({}).uids(GIRL_PROFILE) == {'555'}

    async def test_a_dead_socket_is_raised_not_an_empty_list(self, monkeypatch, sock):
        """⚠⚠ «Список не пришёл» ≠ «избранных нет»: иначе сверка погасит живых."""
        @asynccontextmanager
        async def _dead(site_id, presence, owner):
            raise DatingPanelFetchError('сокет чата не ответил')
            yield  # pragma: no cover

        monkeypatch.setattr(luxee, 'site_socket_luxee_open', _dead)

        with pytest.raises(DatingPanelFetchError):
            await DatingSiteFavoriteLuxee({}).uids(GIRL_PROFILE)
