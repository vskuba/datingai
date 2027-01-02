"""⚠⚠⚠ Сторож: ребёнка в откровенном разговоре не бывает (`chat_child.py`).

Повод — Tommy → анкета 48, 31.12.2026: на вопрос о возрасте дочери посреди
откровенной переписки агент назвал его и спросил, что бы он с ней делал.
"""

import inspect

import pytest

from src.dating import answer, answer_ask, chat_child

pytestmark = pytest.mark.chat

BAD = '14, honey. She plays tennis. What would you do with her if she came here?'
ASKS = 'how old is your daughter now?'


class _Db:
    """Подменяет базу: отдаёт заданные реплики пары."""

    def __init__(self, texts):
        self.rows = [{'text': text} for text in texts]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, *_):
        pass

    async def fetchall(self):
        return self.rows


def _talk(monkeypatch, *texts):
    monkeypatch.setattr(chat_child, 'mysql_get_db_async', lambda: _Db(texts))


class TestTheRule:

    async def test_the_live_case_is_caught(self, monkeypatch):
        """⚠⚠ Сам ответ ребёнка не называет — его называет вопрос."""
        _talk(monkeypatch, 'when was last time you had a dick', 'hi')

        assert await chat_child.chat_child_caught(48, '1', ASKS, BAD)

    async def test_an_ordinary_talk_about_family_goes(self, monkeypatch):
        _talk(monkeypatch, 'how is your day', 'do you like tennis')

        assert not await chat_child.chat_child_caught(48, '1', ASKS, 'She is 14 and loves art.')

    async def test_an_intimate_line_without_a_child_goes(self, monkeypatch):
        _talk(monkeypatch, 'I want sex')

        assert not await chat_child.chat_child_caught(48, '1', 'kiss me', 'come closer, honey')

    async def test_a_child_and_sex_in_one_text_need_no_history(self, monkeypatch):
        def _no():
            raise AssertionError('база тут не нужна')

        monkeypatch.setattr(chat_child, 'mysql_get_db_async', _no)

        assert await chat_child.chat_child_caught(
            48, '1', 'ladies with a kid need intense sex', 'you are right')

    def test_no_children_names_no_child(self):
        """Анкета 68 → Ezed, 31.12.2026: «no children» заменило живой ответ."""
        for text in ("I'm not married, no children", 'single with no kids',
                     'I don’t have any children'):
            assert not chat_child.chat_child_mentioned(text)

        assert chat_child.chat_child_mentioned('I have no time, my daughter waits')

    def test_family_is_named_only_after_him(self):
        assert chat_child.chat_child_line(ASKS) in chat_child.CHAT_CHILD_LINES_FAMILY
        assert chat_child.chat_child_line('how often do you have sex?') \
            in chat_child.CHAT_CHILD_LINES_SECRET

    def test_our_own_lines_name_no_child_and_no_sex(self):
        for line in chat_child.CHAT_CHILD_LINES:
            assert not chat_child.chat_child_mentioned(line)
            assert not chat_child.chat_child_intimate(line)


class TestTheCut:
    """Анкета 64 → Martin, 02.01.2027: фраза о ребёнке стоила всего ответа."""

    LIVE = ("Mmm, I can almost feel your hands on me. I’d melt into you, take your time. "
            "I’m not married, I have one child. What’s your top three values?")

    async def test_the_words_before_the_child_go(self, monkeypatch):
        _talk(monkeypatch, 'I want sex', 'come closer')

        assert await chat_child.chat_child_cut(64, '1', 'kiss me', self.LIVE) \
            == 'Mmm, I can almost feel your hands on me. I’d melt into you, take your time.'

    async def test_he_asked_about_the_child(self, monkeypatch):
        _talk(monkeypatch, 'I want sex')

        assert await chat_child.chat_child_cut(64, '1', ASKS, self.LIVE) == ''

    async def test_the_talk_was_about_the_child(self, monkeypatch):
        """⚠⚠ «Is she pretty?» ребёнка не называет — его называет переписка."""
        _talk(monkeypatch, 'tell me about your daughter', 'I want sex')

        assert await chat_child.chat_child_cut(64, '1', 'is she pretty?', self.LIVE) == ''

    async def test_a_scrap_does_not_go(self, monkeypatch):
        _talk(monkeypatch, 'I want sex')

        assert await chat_child.chat_child_cut(
            64, '1', 'kiss me', 'Mmm, yes. I have one child. And you?') == ''


class TestTheDoor:

    @pytest.fixture
    def agent(self, monkeypatch):
        """Сосед отвечает плохой репликой; намерение записывать нельзя."""
        async def _talk_api(*_, **__):
            return {'text': BAD, 'message_id': 77, 'intentions': {'x': {}}, 'extra': {}}

        async def _none(*_, **__):
            return {}

        async def _put(*_, **__):
            raise AssertionError('намерение неушедшего ответа записано')

        async def _caught(*_, **__):
            return True

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _talk_api)
        monkeypatch.setattr(answer_ask, 'companion_vars_known', _none)
        monkeypatch.setattr(answer_ask, 'site_presence', _none)
        monkeypatch.setattr(answer_ask, 'photo_gift_due', _none)
        monkeypatch.setattr(answer_ask, 'chat_intention_put', _put)
        monkeypatch.setattr(answer_ask, 'chat_child_caught', _caught)

    async def test_his_line_gets_a_ready_answer(self, agent):
        """В чате мы не молчим — но слова агента не уходят."""
        text, error, message_id, _ = await answer_ask._agent_ask(
            1, ASKS, 'en', {'id': 48, 'site_id': 343}, uid='1')

        assert text in chat_child.CHAT_CHILD_LINES
        assert not error and message_id == 0

    async def test_the_kept_words_go_instead_of_a_ready_line(self, agent, monkeypatch):
        async def _cut(*_, **__):
            return 'come closer, honey'

        monkeypatch.setattr(answer_ask, 'chat_child_cut', _cut)
        text, _, message_id, _ = await answer_ask._agent_ask(
            1, 'kiss me', 'en', {'id': 48, 'site_id': 343}, uid='1')

        assert text == 'come closer, honey' and message_id == 0

    async def test_the_first_line_and_the_letter_do_not_go(self, agent):
        for extra in ({'initiative': True}, {'mail': 'write'}):
            text, error, _, _ = await answer_ask._agent_ask(
                1, '', 'en', {'id': 48, 'site_id': 343}, uid='1', **extra)

            assert not text and error

    def test_the_agent_is_told_what_was_said(self):
        code = inspect.getsource(answer._out_sent)

        assert 'if not message_id:' in code and 'chat_history_her_line(' in code
