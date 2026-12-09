"""⚠⚠⚠ Сторож: в чате на реплику собеседника агент не молчит никогда.

Владелец 09.12.2026: «у нас не может быть ситуации, когда мы не отвечаем
собеседнику в чате. Таких ситуаций не существует». Повод — Jon → анкета 41 на
LadaDate: панель насчитала пять пропущенных чатов.

Молчание входило тремя дверями, и сторожится каждая:

* `answer_anyway` был '1' только в первых `chat_answer_anyway_first` ответах
  пары — дальше судья у соседа вправе был промолчать. Теперь значение одно на
  все вызовы (`ANSWER_ANYWAY`), и довода выбора у `_agent_ask` нет вовсе:
  вернуть довод — значит вернуть молчание;
* пустой ответ на его реплику ставил `answer_silent_at` и закрывал её навсегда.
  Теперь это сбой, повод остаётся в работе (`test_answer_silence.py`);
* нигде в коде не должно появиться `'answer_anyway': '0'`.
"""

import inspect
import pathlib

import pytest

from src.dating import answer

pytestmark = pytest.mark.chat

SRC = pathlib.Path(__file__).resolve().parents[1] / 'src'


class TestTheJudgeMayNotStaySilent:

    def test_the_value_is_one(self):
        assert answer.ANSWER_ANYWAY == '1', \
            'судье у соседа снова открыт путь молчания'

    def test_the_value_is_sent_unconditionally(self):
        code = inspect.getsource(answer._agent_ask)

        assert "'answer_anyway': ANSWER_ANYWAY" in code, \
            '`answer_anyway` снова считается по условию — молчание вернётся'

    def test_there_is_no_switch(self):
        """⚠⚠ Довода `anyway` нет: его появление — первый шаг назад."""
        assert 'anyway' not in inspect.signature(answer._agent_ask).parameters, \
            'у `_agent_ask` снова есть выключатель обязательного ответа'

    def test_nobody_sends_zero(self):
        found = []
        for path in SRC.rglob('*.py'):
            text = path.read_text(encoding='utf-8')
            for bad in ("'answer_anyway': '0'", '"answer_anyway": "0"',
                        "if anyway else '0'"):
                if bad in text:
                    found.append(f'{path.relative_to(SRC)}: {bad}')

        assert not found, f'молчание разрешено снова: {found}'


class TestEmptyAnswerDoesNotCloseHisLine:

    def test_the_question_branch_comes_first(self):
        """⚠⚠ Пустота на его реплику уходит в сбой **до** отметки молчания."""
        code = inspect.getsource(answer.answer_run)
        guard = code.index('if not answer and question:')
        silent = code.index('_silent_mark(')

        assert guard < silent, \
            'пустой ответ на его реплику снова закрывает её молчанием'


class TestBothDoorsKnowHeJustWrote:
    """⚠⚠ Свежая его реплика открывает **обе** двери «только в сеть».

    09.12.2026: правило поставили только в круг ответов, а сама отправка
    (`send.send_message`) держала свою проверку ленты — и ответ Jon не ушёл,
    хотя сайт его принимает.
    """

    def test_the_round_asks_it(self):
        assert 'online_wrote_recently(' in inspect.getsource(answer.answer_run)

    def test_the_send_asks_it(self):
        from src.dating import send

        assert 'online_wrote_recently(' in inspect.getsource(send.send_message)
