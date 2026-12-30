"""Хвост неотвеченного не тянет реплики прошлых недель.

Анкета 75 ↔ Kerry, 26.12.2026: «hi» после пяти недель тишины уехало агенту
вместе с ноябрьским «i need to get back to my rest», и ответ был на него.
"""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating.answer_waiting import _waiting_tail

pytestmark = pytest.mark.chat


async def _in(profile_id: int, uid: str, text: str, ago_sec: int) -> dict:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            ' message_uid, direction, created_at)'
            " VALUES (%s, %s, 'Kerry', %s, %s, 'in', NOW() - INTERVAL %s SECOND)",
            (profile_id, uid, text, f'zz-{uuid.uuid4().hex[:12]}', ago_sec))
        await db.connection.commit()
        await db.execute('SELECT * FROM message WHERE id = %s', (db.lastrowid,))

        return dict(await db.fetchone())


async def test_the_old_goodbye_is_left_out(girl):
    await _in(girl, 'u-tail-1', 'i need to get back to my rest', 39 * 86400)
    row = await _in(girl, 'u-tail-1', 'hi', 30)

    assert await _waiting_tail(girl, 'u-tail-1', row) == 'hi'


async def test_the_same_talk_stays_whole(girl):
    await _in(girl, 'u-tail-2', 'you want to come?', 3600)
    row = await _in(girl, 'u-tail-2', 'oh', 30)

    assert await _waiting_tail(girl, 'u-tail-2', row) == 'you want to come?\n\noh'
