"""Запись в `message` через одну дверь: что метится, а что обязано остаться."""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async
from src.dating import message_repository as repo

pytestmark = pytest.mark.chat

UID = '990771'


async def _add(db, girl: int, text: str = 'hi', **more) -> int:
    row = {'sender_uid': UID, 'text': text, 'message_uid': uuid.uuid4().hex, **more}
    assert await repo.message_add(db, profile_id=girl, **row)

    return int(db.lastrowid)


async def _read(db, number: int) -> dict:
    await db.execute('SELECT * FROM message WHERE id = %s', (number,))

    return await db.fetchone()


async def test_the_same_line_is_laid_once(girl):
    async with mysql_get_db_async() as db:
        row = {'profile_id': int(girl), 'sender_uid': UID, 'text': 'hi',
               'message_uid': uuid.uuid4().hex}

        assert await repo.message_add(db, **row)
        assert not await repo.message_add(db, **row)


async def test_an_unknown_column_does_not_reach_the_query():
    with pytest.raises(ValueError):
        await repo.message_add(None, **{'text) VALUES (1); --': 1})


async def test_a_line_that_came_while_we_wrote_stays_open(girl):
    """⚠⚠⚠ «Do you have any toys?», 09.12.2026: метка без границы закрыла вопрос."""
    async with mysql_get_db_async() as db:
        seen = await _add(db, int(girl))
        late = await _add(db, int(girl), 'and you?')
        await repo.message_mark_answered(db, int(girl), UID, seen)

        assert (await _read(db, seen))['is_answered'] == 1
        assert (await _read(db, late))['is_answered'] == 0

        await repo.message_mark_answered(db, int(girl), UID)

        assert (await _read(db, late))['is_answered'] == 1


async def test_reading_an_empty_pair_does_not_read_the_whole_profile(girl):
    async with mysql_get_db_async() as db:
        await _add(db, int(girl))
        await _add(db, int(girl), sender_uid='990772')

        assert await repo.message_mark_read(db, int(girl), '') == 0
        assert await repo.message_mark_read(db, int(girl), UID) == 1
        assert await repo.message_mark_read(db, int(girl)) == 1


async def test_the_tried_mark_comes_and_goes(girl):
    async with mysql_get_db_async() as db:
        line = await _add(db, int(girl))
        await repo.message_mark_tried(db, int(girl), UID)
        assert (await _read(db, line))['answer_tried_at']

        await repo.message_lift_tried(db, int(girl), UID, line)
        assert (await _read(db, line))['answer_tried_at'] is None


async def test_questions_about_a_pair(girl):
    async with mysql_get_db_async() as db:
        assert not await repo.message_heard(db, int(girl), UID)
        assert (await repo.message_heard_last(db, int(girl), UID))['at'] is None

        line = await _add(db, int(girl), sender_name='Rui')
        await _add(db, int(girl), 'one second', direction='out', source='quick')

        assert await repo.message_heard(db, int(girl), UID, 60)
        assert await repo.message_heard_count(db, int(girl), UID) == 1
        assert (await repo.message_heard_last(db, int(girl), UID))['ago'] <= 5
        assert await repo.message_quick_went(db, int(girl), UID)
        assert await repo.message_quick_went(db, int(girl), UID, within_sec=60)
        assert await repo.message_quick_texts(db, int(girl), UID, 5) == ['one second']
        assert await repo.message_name(db, int(girl), UID) == 'Rui'
        assert (await repo.message_one(db, line))['text'] == 'hi'
        assert await repo.message_one(db, 0) == {}
