"""Новая смена снимает свежие отметки попытки: ответ, оборванный перезапуском,
уходит сразу, а не через пять минут выдержки (18.12.2026, Michał → Olena:
выкладка в 23:02:20, ответ через семь минут)."""

import inspect
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async
from src.dating import answer
from src.worker.dating import chat_worker
from src.dating import answer_waiting

pytestmark = pytest.mark.chat


async def _in(profile_id: int, tried_ago, silent: bool = False) -> int:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text, message_uid,'
            "  direction, source, is_answered, answer_tried_at, answer_silent_at)"
            " VALUES (%s, 'u-forget', 'Brian', 'hi', %s, 'in', 'panel', 0,"
            '         IF(%s IS NULL, NULL, NOW() - INTERVAL %s SECOND),'
            '         IF(%s, NOW(), NULL))',
            (int(profile_id), f'tf-{uuid.uuid4().hex[:12]}', tried_ago,
             int(tried_ago or 0), bool(silent)))
        await db.connection.commit()

        return int(db.lastrowid)


async def _tried(message_id: int):
    async with mysql_get_db_async() as db:
        await db.execute('SELECT answer_tried_at FROM message WHERE id = %s',
                         (int(message_id),))

        return (await db.fetchone())['answer_tried_at']


class TestTheNewShiftForgets:
    async def test_fresh_try_is_forgotten(self, girl):
        fresh = await _in(girl, 30)

        assert await answer_waiting.answer_tried_forget() >= 1
        assert await _tried(fresh) is None

    async def test_old_try_and_silence_stay(self, girl):
        old = await _in(girl, answer_waiting.ANSWER_RETRY_SEC + 60)
        silent = await _in(girl, 30, silent=True)

        await answer_waiting.answer_tried_forget()

        assert await _tried(old) is not None
        assert await _tried(silent) is not None

    def test_shift_calls_it_before_holding(self):
        code = inspect.getsource(chat_worker._hold)

        assert code.index('answer_tried_forget()') < code.index('chat_hold_run(')
