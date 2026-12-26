"""Смайлик, записанный сайтом как «?», — отражение нашей строки.

Yana → Kerry (Step2Love), 26.12.2026: быстрый ответ «😊» вернулся из панели
знаком «?», сошёл за реплику оператора и отменил готовый ответ агента.
"""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating.message_twin import message_twin_same
from src.dating.send import _her_side_newer

pytestmark = pytest.mark.chat


@pytest.mark.parametrize('ours, theirs, same', [
    ('😊', '?', True),
    ('😊😍', '??', True),
    ('?', '?', True),
    (':)', '?', False),
    ('hi 😊', '?', False),
    ('😊', 'ok?', False),
    ('😊', '!', False),
])
async def test_the_rule(ours, theirs, same):
    async with mysql_get_db_async() as db:
        await db.execute(
            f"SELECT {message_twin_same('t.o', 't.p')} AS same"
            '  FROM (SELECT %s AS o, %s AS p) t', (ours, theirs))

        assert bool((await db.fetchone())['same']) is same


async def _out(girl, uid, text, source):
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            ' message_uid, direction, source, by_agent)'
            " VALUES (%s, %s, 'Kerry', %s, %s, 'out', %s, 0)",
            (girl, uid, text, f'zz-{uuid.uuid4().hex[:12]}', source))
        await db.connection.commit()


async def test_our_smile_does_not_cancel_the_answer(girl):
    await _out(girl, 'u-smile-1', '😊', 'quick')
    await _out(girl, 'u-smile-1', '?', 'panel')

    assert await _her_side_newer(girl, 'u-smile-1', '2020-01-01') == []


async def test_a_live_question_mark_still_does(girl):
    await _out(girl, 'u-smile-2', 'hello', 'quick')
    await _out(girl, 'u-smile-2', '?', 'panel')

    assert len(await _her_side_newer(girl, 'u-smile-2', '2020-01-01')) == 1
