"""Первый удачный забор после отказа панели — полный, а не быстрый.

12.12.2026 сессия панели LadaDate не признавалась час. Быстрый заход берёт
строки моложе `CHAT_PANEL_NEW_SEC` (15 мин), и ответ собеседника из 07:41
заход в 07:59 не взял — реплика доехала полным заходом в 08:05, а в 08:00
поверх неё ушёл второй инвайт: пара ещё выглядела безответной.
"""

import pytest

from src.dating import chat_hold

pytestmark = pytest.mark.chat

SITE = 999343


@pytest.fixture
def import_stub(monkeypatch):
    calls = []
    answers = []

    async def _import(site_id, days, new_sec):
        calls.append(new_sec)
        return answers.pop(0)

    async def _nothing(*a, **k):
        return None

    monkeypatch.setattr(chat_hold, 'chat_panel_import', _import)
    monkeypatch.setattr(chat_hold, 'chat_history_said', _nothing)
    monkeypatch.setattr(chat_hold, 'chat_history_heard', _nothing)
    monkeypatch.setattr(chat_hold, 'feed_write', lambda *a, **k: 0)
    monkeypatch.setattr(chat_hold, 'feed_done', lambda *a, **k: None)
    slots = set()
    monkeypatch.setattr(chat_hold, 'round_slot_due',
                        lambda key, unit, *a, **k: (key, unit) not in slots)
    monkeypatch.setattr(chat_hold, 'round_slot_mark',
                        lambda key, unit, *a, **k: slots.add((key, unit)))
    monkeypatch.setattr(chat_hold, 'round_slot_release',
                        lambda key, unit, *a, **k: slots.discard((key, unit)))
    yield calls, answers


async def test_after_an_error_the_next_import_is_full(import_stub):
    calls, answers = import_stub
    answers += [{'status': 'ok', 'added': 0, 'contacts': 0},
                {'status': 'error', 'error': 'панель увела на вход'},
                {'status': 'ok', 'added': 0, 'contacts': 0}]

    await chat_hold._chat_import_site_once(SITE)   # полный: отметки нет
    await chat_hold._chat_import_site_once(SITE)   # быстрый — и отказ
    await chat_hold._chat_import_site_once(SITE)   # обязан быть полным

    assert calls == [0, chat_hold.CHAT_PANEL_NEW_SEC, 0]


async def test_without_errors_it_stays_quick(import_stub):
    calls, answers = import_stub
    answers += [{'status': 'ok', 'added': 0, 'contacts': 0}] * 2

    await chat_hold._chat_import_site_once(SITE)
    await chat_hold._chat_import_site_once(SITE)

    assert calls == [0, chat_hold.CHAT_PANEL_NEW_SEC]
