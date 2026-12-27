"""Выбор быстрого ответа к месту (`chat_quick_pick`): вид строки, без повтора, агент решает."""

import uuid

from mysql_.mysql_ import mysql_get_db_async

from src.dating import chat_quick_pick as pick

STAND_SITE = 999_343

POOL = [{'body': 'hello, nice to see you', 'kind': 'start'},
        {'body': 'hey there 😊', 'kind': 'start'},
        {'body': 'mm, give me a second', 'kind': 'continue'},
        {'body': 'haha you made me smile', 'kind': 'continue'}]


class TestTheKindFollowsHisSilence:
    """Его реплика после 15 минут тишины — начало, иначе продолжение."""

    async def test_first_message_is_a_start(self, girl_make, monkeypatch):
        girl = await girl_make(online=True)
        message_id = await _said(girl, 'u-pick', age_sec=40)
        seen = _agent_spy(monkeypatch, answer=1)

        await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert set(seen['options']) <= {'hello, nice to see you', 'hey there 😊'}

    async def test_message_within_fifteen_minutes_is_a_continuation(self, girl_make,
                                                                   monkeypatch):
        girl = await girl_make(online=True)
        await _said(girl, 'u-pick', age_sec=300)
        message_id = await _said(girl, 'u-pick', age_sec=40)
        seen = _agent_spy(monkeypatch, answer=1)

        await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert set(seen['options']) <= {'mm, give me a second', 'haha you made me smile'}


    async def test_our_reply_within_three_hours_is_a_continuation(self, girl_make,
                                                                  monkeypatch):
        """Приветствие — только настоящему началу: наша реплика час назад — уже
        продолжение, хотя он молчал дольше 15 минут."""
        girl = await girl_make(online=True)
        await _said(girl, 'u-pick', direction='out', source='socket', age_sec=3600)
        message_id = await _said(girl, 'u-pick', age_sec=40)
        seen = _agent_spy(monkeypatch, answer=1)

        await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert set(seen['options']) <= {'mm, give me a second', 'haha you made me smile'}


class TestContentIsNotGreeted:
    """На серьёзную длинную реплику не здороваемся даже после долгой паузы."""

    async def test_a_long_first_message_gets_neutral_lines(self, girl_make, monkeypatch):
        girl = await girl_make(online=True)
        message_id = await _said(girl, 'u-pick', age_sec=40, text=(
            'do you want a relationship with me for real so we meet up'))
        seen = _agent_spy(monkeypatch, answer=1)

        await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert seen['options']
        assert set(seen['options']) <= {'mm, give me a second', 'haha you made me smile'}

    async def test_a_short_hello_is_still_greeted(self, girl_make, monkeypatch):
        girl = await girl_make(online=True)
        message_id = await _said(girl, 'u-pick', age_sec=40, text='hi beautiful how are you?')
        seen = _agent_spy(monkeypatch, answer=1)

        await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert seen['options']
        assert set(seen['options']) <= {'hello, nice to see you', 'hey there 😊'}


class TestTheAgentDecides:
    async def test_chosen_number_gives_its_line(self, girl_make, monkeypatch):
        girl = await girl_make(online=True)
        message_id = await _said(girl, 'u-pick', age_sec=40)
        seen = _agent_spy(monkeypatch, answer=2)

        got = await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert got == seen['options'][1]

    async def test_none_fits_sends_nothing(self, girl_make, monkeypatch):
        girl = await girl_make(online=True)
        message_id = await _said(girl, 'u-pick', age_sec=40)
        _agent_spy(monkeypatch, answer=0)

        assert await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL) == ''

    async def test_previous_quick_of_the_pair_is_not_offered(self, girl_make, monkeypatch):
        girl = await girl_make(online=True)
        await _said(girl, 'u-pick', direction='out', source='quick', age_sec=200,
                    text='mm, give me a second')
        await _said(girl, 'u-pick', age_sec=100)
        message_id = await _said(girl, 'u-pick', age_sec=40)
        seen = _agent_spy(monkeypatch, answer=1)

        await pick.chat_quick_pick(await _row(girl, message_id), {}, POOL)

        assert seen['options'] == ['haha you made me smile']


def _agent_spy(monkeypatch, answer: int) -> dict:
    """Агент без соседа: помнит кандидатов и отвечает заданным номером."""
    seen = {'options': []}

    async def _choose(profile, presence, agent, uid, question, options):
        seen['options'] = list(options)

        return answer

    async def _agent(profile):
        return 5

    monkeypatch.setattr(pick, 'answer_quick_choose', _choose)
    monkeypatch.setattr(pick, '_agent', _agent)

    return seen


async def _said(profile_id: int, uid: str, direction: str = 'in', source: str = 'socket',
                age_sec: int = 0, text: str = 'hi') -> int:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            '  message_uid, direction, source, by_agent, created_at, received_at)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, 0,'
            '         NOW() - INTERVAL %s SECOND, NOW() - INTERVAL %s SECOND)',
            (int(profile_id), uid, 'Brian', text, f'zp-{uuid.uuid4().hex[:12]}',
             direction, source, int(age_sec), int(age_sec)))
        await db.connection.commit()

        return int(db.lastrowid)


async def _row(profile_id: int, message_id: int) -> dict:
    async with mysql_get_db_async() as db:
        await db.execute('SELECT * FROM profile WHERE id = %s', (int(profile_id),))
        row = dict(await db.fetchone())

    row.update({'message_id': message_id, 'sender_uid': 'u-pick'})

    return row
