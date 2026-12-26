"""Приглашение, чей текст уже в журнале сайта, — доставлено, а не «не прочитали».

26.12.2026, Step2Love, анкета 76 ↔ Tim: ответ ушёл приглашением, лёг в
расшифровку сессии, а через десять минут получил отказ — чат успел закрыться.
"""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating import answer as answer_mod
from src.dating import chat_request, initiative_round, invited_seen
from src.dating.chat_initiative import chat_initiative_put
from src.dating.chat_reply import chat_reply_invited, chat_reply_put

pytestmark = pytest.mark.chat

STAND_SITE = 999_343
PRESENCE = {'driver': 'step2love'}
BODY = 'oh, i’m the trouble, not the participant'
COPY = 'oh, im the trouble, not the participant'


async def _sql(sql: str, *args) -> dict:
    async with mysql_get_db_async() as db:
        await db.execute(sql, args)
        row = await db.fetchone() if sql.startswith('SELECT') else None
        await db.connection.commit()

        return dict(row) if row else {'id': db.lastrowid}


async def _message(girl, uid, text, direction, source, history=None, ago=590):
    got = await _sql(
        'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
        ' message_uid, direction, source, history_at, created_at)'
        " VALUES (%s, %s, 'Tim', %s, %s, %s, %s, %s,"
        ' NOW() - INTERVAL %s SECOND)',
        girl, uid, text, f'zz-{uuid.uuid4().hex[:12]}', direction, source,
        history, ago)

    return int(got['id'])


async def _reply(girl, uid, ago=700) -> int:
    said = await _message(girl, uid, 'hi', 'in', 'panel', ago=ago + 30)
    reply = await chat_reply_put(STAND_SITE, girl, said, uid, 'Tim', BODY)
    await chat_reply_invited(reply)
    await _sql('UPDATE chat_reply SET talk_message_id = 77,'
               ' sent_at = NOW() - INTERVAL %s SECOND WHERE id = %s', ago, reply)

    return reply


@pytest.fixture
def told(monkeypatch):
    """Кому доложили «доставлено»; чат у собеседника уже закрыт."""
    seen = []

    async def _closed(*_a, **_k):
        return False

    async def _told(said):
        seen.append(said)

    async def _quiet(*_a, **_k):
        return None

    monkeypatch.setattr(chat_request, 'chat_request_talk_open', _closed)
    monkeypatch.setattr(initiative_round, 'chat_request_talk_open', _closed,
                        raising=False)
    monkeypatch.setattr(invited_seen, 'rhapsody_api_chat_delivered', _told)
    monkeypatch.setattr(invited_seen, 'chat_intention_delivered', _quiet)

    return seen


async def _status(table, row_id):
    return (await _sql(f'SELECT status FROM {table} WHERE id = %s', row_id)
            ).get('status')


class TestTheReply:
    async def test_the_copy_in_the_transcript_is_delivery(self, girl, told):
        reply = await _reply(girl, 'u-seen-1')
        copy = await _message(girl, 'u-seen-1', COPY, 'out', 'panel', ago=699)

        assert await answer_mod._invited_check({'id': girl}, PRESENCE) == 1

        assert await _status('chat_reply', reply) == 'sent'
        assert told == [77]
        row = await _sql('SELECT by_agent, history_at FROM message WHERE id = %s',
                         copy)
        assert row['by_agent'] == 1 and row['history_at'], \
            'копия снова уедет соседу словами оператора'
        out = await _sql("SELECT COUNT(*) n FROM message WHERE profile_id = %s"
                         " AND direction = 'out'", girl)
        assert out['n'] == 1, 'реплика задвоилась в переписке'

    async def test_it_does_not_wait_for_the_term(self, girl, told):
        """⚠⚠ Иначе `chat_history_said` доложит копию раньше нас."""
        reply = await _reply(girl, 'u-seen-2', ago=60)
        await _message(girl, 'u-seen-2', COPY, 'out', 'panel', ago=59)

        await answer_mod._invited_check({'id': girl}, PRESENCE)

        assert await _status('chat_reply', reply) == 'sent'

    async def test_a_reported_copy_is_not_reported_twice(self, girl, told):
        reply = await _reply(girl, 'u-seen-3')
        await _message(girl, 'u-seen-3', COPY, 'out', 'panel',
                       history='2026-12-26 07:55:00', ago=699)

        await answer_mod._invited_check({'id': girl}, PRESENCE)

        assert await _status('chat_reply', reply) == 'sent'
        assert told == []

    async def test_without_the_copy_it_is_still_unread(self, girl, told):
        reply = await _reply(girl, 'u-seen-4')
        await _message(girl, 'u-seen-4', 'something else', 'out', 'panel',
                       ago=699)

        await answer_mod._invited_check({'id': girl}, PRESENCE)

        assert await _status('chat_reply', reply) == 'failed'
        assert told == []

    async def test_a_young_one_without_the_copy_waits(self, girl, told):
        reply = await _reply(girl, 'u-seen-5', ago=60)

        await answer_mod._invited_check({'id': girl}, PRESENCE)

        assert await _status('chat_reply', reply) == 'invited'


class TestTheInitiative:
    async def _card(self, girl, uid, ago=700):
        card = await chat_initiative_put(STAND_SITE, girl, uid, 'Tim', BODY,
                                         talk_message_id=77)
        await _sql("UPDATE chat_initiative SET status = 'invited',"
                   ' sent_at = NOW() - INTERVAL %s SECOND WHERE id = %s',
                   ago, card)

        return card

    @pytest.fixture(autouse=True)
    def _site(self, monkeypatch):
        async def _presence(_site_id):
            return PRESENCE

        monkeypatch.setattr(initiative_round, '_presence', _presence)

    async def test_the_copy_keeps_the_card(self, girl, told):
        card = await self._card(girl, 'u-seen-6')
        await _message(girl, 'u-seen-6', COPY, 'out', 'panel', ago=699)

        await initiative_round._invited(STAND_SITE)

        assert await _status('chat_initiative', card) == 'sent'
        assert told == [77]

    async def test_without_the_copy_it_expires(self, girl, told):
        card = await self._card(girl, 'u-seen-7')

        await initiative_round._invited(STAND_SITE)

        assert await _status('chat_initiative', card) is None
