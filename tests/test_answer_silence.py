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
from src.dating import answer, auto
from src.dating.answer_waiting import _waiting_find
from src.dating.answer import answer_run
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


class TestARepeatIsAskedAgainAtOnce:
    """⚠⚠ Ответ снят как повтор — агента спрашивают сразу, а не через пять минут.

    Olena → Michał, 10.12.2026: «почти повтор», и следующий вопрос агенту — только
    после `ANSWER_RETRY_SEC`: живой разговор молчал 6:50 и 6:39.
    """

    @pytest.fixture
    def repeats(self, monkeypatch):
        """Сайт снимает первые `left` ответов как повтор, остальные берёт."""
        state = {'left': 1, 'sent': [], 'asked': 0}

        async def _ask(*args, **kwargs):
            state['asked'] += 1
            return (f"ответ {state['asked']}", '', 0, {})

        async def _send(profile, presence, uid, text, **kwargs):
            if state['left'] and not (state['kind'] == 'near' and kwargs['allow_near']):
                state['left'] -= 1
                return {'ok': False, 'error': 'повтор', 'offline': False,
                        'response': '', 'message_uid': '', 'duplicate': True,
                        'near': state['kind'] == 'near'}
            state['sent'].append(text)
            return {'ok': True, 'error': '', 'offline': False, 'response': '',
                    'message_uid': 'x'}

        async def _yes(*args, **kwargs):
            return True

        async def _agent(*args, **kwargs):
            return 1

        # ⚠ Счётчик живёт в Redis, а сюите он закрыт: без подмены предел
        # считался бы исчерпанным с первого раза.
        tries = {}

        def _tries(message_id, add=False):
            tries[message_id] = tries.get(message_id, 0) + int(add)
            return tries[message_id]

        monkeypatch.setattr(answer, '_near_tries', _tries)
        state['kind'] = 'near'
        monkeypatch.setattr(answer, '_agent_ask', _ask)
        monkeypatch.setattr(answer, 'send_message', _send)
        monkeypatch.setattr(answer, 'online_sure', lambda site_id, uid: True)
        monkeypatch.setattr(auto, 'answer_on', _yes)
        monkeypatch.setattr(auto, '_agent_id', _agent)

        return state

    async def _round(self, talk):
        return await auto.auto_round([{'profile': {
            'id': talk, 'site_id': SITE, 'role': 'lady', 'auto_answer': 1,
            'enabled': 1}, 'presence': {}}])

    async def test_the_second_answer_goes_in_the_same_round(self, talk, repeats):
        await self._round(talk)

        assert repeats['sent'] == ['ответ 2'], 'пара осталась без ответа до выдержки'

    async def test_a_stubborn_formula_goes_on_the_third(self, talk, repeats):
        repeats['left'] = 99
        await self._round(talk)

        assert repeats['sent'] == ['ответ 3']

    async def test_an_exact_repeat_stops(self, talk, repeats):
        """Точный дубль не уходит никогда — и агента не крутит без конца."""
        repeats['left'], repeats['kind'] = 99, 'exact'
        await self._round(talk)
        await self._round(talk)

        assert repeats['sent'] == [] and repeats['asked'] == 3


class TestAClosedPhotoRewritesTheAnswer:
    """⚠⚠ Снимки закрылись, пока агент писал, — ответ про фото не уходит без фото.

    Olena → Michał, 11.12.2026 23:08: подарок решён при вопросе, агент писал
    минуту, платная сессия LadaDate погасла — ушло «How do I look in this photo»
    без снимка. Теперь перед отправкой свежий вопрос сайту, и закрыто — агент
    пишет заново сразу, уже без подарка.
    """

    @pytest.fixture
    def gift(self, monkeypatch):
        state = {'asked': 0, 'sent': [], 'open': [False], 'fresh': []}

        async def _ask(*args, **kwargs):
            state['asked'] += 1
            return (f"ответ {state['asked']}", '', 0, {})

        async def _send(profile, presence, uid, text, **kwargs):
            state['sent'].append((text, bool(kwargs.get('photo'))))
            return {'ok': True, 'error': '', 'offline': False, 'response': '',
                    'message_uid': 'x'}

        async def _gift(profile, message_id, uid):
            # подарок только у первого ответа: новый вопрос идёт без него
            if state['asked'] == 1:
                return {'intention_id': 0, 'raw': b'jpg', 'kind': 'image/jpeg',
                        'file': {'id': 1, 'file_id': 'f'}}
            return {}

        async def _open(driver, site_id, presence, profile, uid, fresh=False):
            state['fresh'].append(fresh)
            return state['open'].pop(0) if state['open'] else True

        async def _yes(*args, **kwargs):
            return True

        async def _agent(*args, **kwargs):
            return 1

        tries = {}

        def _tries(message_id, add=False):
            tries[message_id] = tries.get(message_id, 0) + int(add)
            return tries[message_id]

        monkeypatch.setattr(answer, '_near_tries', _tries)
        monkeypatch.setattr(answer, '_agent_ask', _ask)
        monkeypatch.setattr(answer, 'send_message', _send)
        monkeypatch.setattr(answer, '_gift', _gift)
        monkeypatch.setattr(answer, 'photo_gift_open', _open)
        monkeypatch.setattr(answer, 'online_sure', lambda site_id, uid: True)
        monkeypatch.setattr(auto, 'answer_on', _yes)
        monkeypatch.setattr(auto, '_agent_id', _agent)

        return state

    async def _round(self, talk):
        return await auto.auto_round([{'profile': {
            'id': talk, 'site_id': SITE, 'role': 'lady', 'auto_answer': 1,
            'enabled': 1}, 'presence': {}}])

    async def test_closed_photo_is_rewritten_at_once(self, talk, gift):
        await self._round(talk)

        assert gift['sent'] == [('ответ 2', False)], (
            'ответ про снимок ушёл без снимка или пара осталась без ответа')
        assert gift['fresh'] == [True], 'сайт спрошен из памяти, а не заново'

    async def test_a_quick_line_covers_the_rewrite(self, talk, gift, monkeypatch):
        """Владелец 17.12.2026: пока агент переписывает, уходит быстрый ответ."""
        bridged = []

        async def _bridge(profile, presence, uid, name, message_id, since):
            bridged.append((uid, message_id, len(gift['sent'])))
            return True

        monkeypatch.setattr('src.dating.answer.chat_quick_bridge', _bridge)
        await self._round(talk)

        assert len(bridged) == 1 and bridged[0][2] == 0, (
            'быстрый ответ не ушёл до переписанного ответа')
        assert gift['sent'] == [('ответ 2', False)]

    async def test_open_photo_rides_with_the_answer(self, talk, gift):
        gift['open'] = [True]
        await self._round(talk)

        assert gift['sent'] == [('ответ 1', True)]
