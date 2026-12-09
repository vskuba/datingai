"""⚠⚠⚠ На его реплику агент не молчит никогда (владелец 09.12.2026).

Ниже — прежнее устройство, оставлено для истории: молчание было законным исходом и
закрывало реплику отметкой `answer_silent_at`. Теперь `answer_anyway` всегда '1', а
пустой ответ на реплику — сбой, и повод остаётся в работе (`TestEmptyIsNotSilence`).
Отметку молчания ставит только ветка «Инициатива».

Прежде:

Пустой ответ LLM значит «сейчас отвечать не надо». Помнить это было негде: ставилась
только отметка попытки, а `is_answered` оставался нулём. Отсюда два следствия, и
второе дороже первого:

* значок «нужен ответ» мигал вечно;
* ⚠ круг спрашивал агента снова каждые пять минут, тот снова молчал — **молчание
  стоило денег на LLM в цикле**.

База здесь настоящая: проверяется, что метка легла и что отбор её видит. Наружу не
ходит ничего — агент и отправка подменены.
"""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async
from src.dating import answer
from src.dating.answer import _waiting_find, answer_run
from src.uvicorn.routers.dating.profile_ import (DatingProfileSave,
                                                       profile_create,
                                                       profile_delete)
from src.uvicorn.routers.dating.profile_view import profile_view_card

pytestmark = pytest.mark.chat
# ⚠ Стенд, а не живой сайт: анкета сюиты не должна попадать в круги воркера
# (`test_mail_in.py`, `STAND_SITE`).
SITE = 999_343
UID = '77'


@pytest.fixture
async def talk(rhapsody):
    """Одноразовая анкета с одним входящим сообщением.

    ⚠ Своя, а не живая: сторож в `conftest` не даст писать в переписку
    существующих. Фикстура `rhapsody` нужна потому, что заведение анкеты сверяет
    сайт у соседа.
    """
    answer = await profile_create(
        DatingProfileSave(site_id=SITE, login=f'silent-{uuid.uuid4().hex[:8]}',
                          password='x'), user=None)
    profile_id = int(answer['result'])

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message'
            ' (profile_id, sender_uid, sender_name, text, message_uid,'
            '  direction, is_read, source)'
            " VALUES (%s, %s, 'Он', 'ты тут?', %s, 'in', 1, 'socket')",
            (profile_id, UID, f'probe-{uuid.uuid4().hex[:12]}'))
        await db.connection.commit()

    yield profile_id

    try:
        await profile_delete(profile_id, user=None)
    except Exception:
        pass


@pytest.fixture
def silent_agent(monkeypatch):
    """Агент, вернувший пустоту. Возвращает, о чём его спросили."""
    asked = []

    async def _ask(agent_id, question, language, profile=None,
                   history='', uid='', anyway=False, name='', **_):
        asked.append(question)

        return ('', '', 0, {})          # пустой ответ

    async def _send(profile, presence, uid, text, **_):
        raise AssertionError('после пустого ответа отправлять нечего')

    monkeypatch.setattr(answer, '_agent_ask', _ask)
    monkeypatch.setattr(answer, 'send_message', _send)

    return asked


class TestEmptyIsNotSilence:
    """⚠⚠⚠ Пустой ответ на его реплику — сбой, повод не закрывается.

    Владелец 09.12.2026: «у нас не может быть ситуации, когда мы не отвечаем
    собеседнику в чате». Прежде пустота ставила `answer_silent_at`, и реплика
    закрывалась навсегда — панель LadaDate считала её пропущенным чатом.
    """

    async def test_no_silence_mark(self, talk, silent_agent):
        result = await answer_run({'id': talk, 'site_id': SITE, 'role': 'lady'},
                                  {}, agent_id=1, limit=5)

        assert result['silent'] == 0 and result['sent'] == 0
        assert result['errors'], 'пустой ответ прошёл молча — сбоя не видно'

        async with mysql_get_db_async() as db:
            await db.execute('SELECT answer_silent_at, is_answered FROM message'
                             ' WHERE profile_id = %s', (talk,))
            row = await db.fetchone()

        assert row['answer_silent_at'] is None, \
            'реплика закрыта молчанием — на неё больше никто не ответит'
        assert row['is_answered'] == 0

    async def test_the_agent_was_asked(self, talk, silent_agent):
        await answer_run({'id': talk, 'site_id': SITE, 'role': 'lady'},
                         {}, agent_id=1, limit=5)

        assert silent_agent == ['ты тут?']


class TestAnswerStillWorks:
    """Обратная сторона: непустой ответ уходит как раньше.

    Без этой проверки правило могло бы оказаться безусловным — «молчим всегда», — и
    автоответ тихо перестал бы работать вовсе.
    """

    async def test_non_empty_answer_is_sent(self, talk, monkeypatch):
        sent = []

        async def _ask(agent_id, question, language, profile=None,
                   history='', uid='', anyway=False, name='', **_):
            return ('и тебе привет', '', 0, {})

        async def _send(profile, presence, uid, text, **_):
            sent.append(text)

            return {'ok': True, 'error': '', 'offline': False, 'response': '',
                    'message_uid': 'x'}

        monkeypatch.setattr(answer, '_agent_ask', _ask)
        monkeypatch.setattr(answer, 'send_message', _send)
        # ⚠ Собеседник в сети: круг шлёт, только когда **знает** это
        # (`online_sure`), а снимка в сюите нет. Без подмены проверялось бы
        # не «непустой ответ уходит», а «без снимка не уходит ничего».
        monkeypatch.setattr(answer, 'online_sure', lambda site_id, uid: True)

        result = await answer_run({'id': talk, 'site_id': SITE, 'role': 'lady'},
                                         {}, agent_id=1, limit=5)

        assert sent == ['и тебе привет'] and result['sent'] == 1

        async with mysql_get_db_async() as db:
            await db.execute('SELECT answer_silent_at FROM message'
                             ' WHERE profile_id = %s', (talk,))
            row = await db.fetchone()

        assert row['answer_silent_at'] is None, 'ответ отметили как молчание'
