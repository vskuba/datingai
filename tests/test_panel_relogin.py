"""Умершая сессия панели будит круг панели сразу, а не через `admin_every`.

LadaDate 02.12.2026 19:03–19:07 и 03.12.2026 14:20–14:24: сессия умерла сразу после
проверки круга, и забор переписки четыре минуты получал увод на вход — сорок отказов
подряд. Теперь увод на вход снимает слот круга панели, и следующий тик (минута)
проверяет сессию и входит заново.
"""
import types

import pytest

from src.dating import panel_fetch
from src.dating.panel_fetch import DatingPanelFetchError
from src.dating.panel_round import PANEL_ROUND_KEY

pytestmark = pytest.mark.core


async def test_redirect_to_login_releases_the_panel_slot(monkeypatch):
    released = []

    async def _note(*args, **kwargs):
        return None

    monkeypatch.setattr(panel_fetch, '_note', _note)
    monkeypatch.setattr('src.dating.round.round_slot_release',
                        lambda key, unit=None, what='': released.append((key, unit)))
    monkeypatch.setattr('src.dating.round.round_slot_left',
                        lambda key, unit=None, what='', every=None: 120)

    answer = types.SimpleNamespace(status_code=302, text='', headers={})

    with pytest.raises(DatingPanelFetchError):
        await panel_fetch._page(343, 'https://panel.example', '/partner/agency/x', {},
                                answer, 0.0, 'GET')

    assert released == [(PANEL_ROUND_KEY, 343)]


async def test_a_long_manual_block_is_kept(monkeypatch):
    """⚠⚠ Недельная заслонка Step2Love не снимается: 03.12.2026 первая редакция её
    сняла, и круг пошёл входить в заблокированную панель."""
    released = []

    async def _note(*args, **kwargs):
        return None

    monkeypatch.setattr(panel_fetch, '_note', _note)
    monkeypatch.setattr('src.dating.round.round_slot_release',
                        lambda key, unit=None, what='': released.append((key, unit)))
    monkeypatch.setattr('src.dating.round.round_slot_left',
                        lambda key, unit=None, what='', every=None: 7 * 86400)

    answer = types.SimpleNamespace(status_code=302, text='', headers={})

    with pytest.raises(DatingPanelFetchError):
        await panel_fetch._page(999345, 'https://panel.example', '/x', {}, answer, 0.0, 'GET')

    assert released == []
