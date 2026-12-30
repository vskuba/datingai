"""Слив конца смены: новые ответы не начинаем, идущие ждём.

## ⚠⚠ Зачем

08.12.2026, LadaDate (Олена → Фил): реплика мужчины пришла прямо перед концом
смены; уже шедшая задача ответа была отменена посреди LLM-вызова — реплика
потерялась, следующая смена ответила лишь через три минуты, и человек написал
«Are you here?».

Теперь конец смены подчиняется трём правилам:

1. Последние `CHAT_HOLD_NO_NEW_ASK_SEC` (90) секунд круг ответов и побудки не
   начинают новых ask'ов — ответ агента это десятки секунд и не успевает. Пара
   остаётся без ответа, и следующая смена её подбирает: отбор смотрит на
   последнюю строку диалога, а не на возраст смены.
2. К сроку `_answers_drain` ждёт идущую работу ответов до
   `CHAT_HOLD_DRAIN_SEC` (120) — прежде чем отменить круги.
3. Ожидание вкладывается в таймаут задачи смены: `worker_shift_enqueue` даёт
   hold + 600 секунд, слив (120) плюс `_service_wait` (60) — с большим запасом.

Все тесты ходят в процессе и никуда не стучатся: круги и побудка зовутся
напрямую с подменённым `auto_round` и `_profiles_ready`.
"""

import asyncio
import inspect
import time

import pytest

from src.dating import chat_hold

pytestmark = pytest.mark.chat


class TestTheQuietGate:
    """Врата конца смены: читают окно, и окно ставит смена."""

    def test_the_gate_reads_the_window(self, monkeypatch):
        """`None` — смена не идёт; прошлое — окно открыто; будущее — ещё нет."""
        monkeypatch.setattr(chat_hold, '_answers_quiet_from', None)
        assert chat_hold._answers_quiet() is False, \
            'одноразовый вызов ответа остался бы в долгу без окна'

        monkeypatch.setattr(chat_hold, '_answers_quiet_from', time.monotonic() - 1)
        assert chat_hold._answers_quiet() is True, \
            'открытое окно не читается — новые ответы не останавливаются'

        monkeypatch.setattr(chat_hold, '_answers_quiet_from', time.monotonic() + 3600)
        assert chat_hold._answers_quiet() is False, \
            'окно из будущего включилось бы раньше срока'

    def test_the_shift_sets_the_gate_before_the_deadline(self):
        """⚠ Врата ставит сама смена: последние 90 секунд до срока."""
        code = inspect.getsource(chat_hold.chat_hold_run)

        assert 'global _answers_quiet_from' in code, \
            'смена не может ставить процессные врата без `global`'
        assert '_answers_quiet_from = deadline - CHAT_HOLD_NO_NEW_ASK_SEC' in code, \
            'окно тишины ставится не от срока смены'


class TestTheAnswersSkipNewAsksInTheWindow:
    """Последние 90 секунд: круг и побудка не начинают новых ask'ов."""

    @staticmethod
    def _fakes(monkeypatch, calls, ready_calls=None):
        """Подменить `auto_round` и `_profiles_ready` — счётчиками вместо базы."""
        async def _round(profiles):
            calls.append(profiles)
            return {'profiles': len(profiles), 'sent': 0, 'silent': 0}

        async def _ready():
            if ready_calls is not None:
                ready_calls.append(1)
            return [{'profile': {'id': 42, 'site_id': 42}, 'presence': {}}]

        monkeypatch.setattr(chat_hold, 'auto_round', _round)
        monkeypatch.setattr(chat_hold, '_profiles_ready', _ready)

    async def test_the_wake_skips_when_the_window_is_open(self, monkeypatch):
        """Побудка в окне тишина: ни round'а, ни метки в `_wake_running`."""
        calls = []
        self._fakes(monkeypatch, calls)
        monkeypatch.setattr(chat_hold, '_answers_quiet_from', time.monotonic() - 1)

        await chat_hold._answer_wake(42)

        assert calls == [], 'побудка начала новый ask в окне тишины'
        assert not chat_hold._wake_running, \
            'побудка оставила метку в `_wake_running` — следующая пропустит сайт'

    async def test_the_wake_answers_when_the_window_is_not_open(self, monkeypatch):
        """Контроль: окно закрыто — побудка работает как прежде."""
        calls = []
        self._fakes(monkeypatch, calls)
        monkeypatch.setattr(chat_hold, '_answers_quiet_from', None)

        await chat_hold._answer_wake(42)

        assert len(calls) == 1, 'побудка пропустила round при закрытом окне'
        assert not chat_hold._wake_running

    async def test_the_loop_skips_ticks_when_the_window_is_open(self, monkeypatch):
        """Круг в окне тишина: тик проходит, не трогая ни базу, ни агента."""
        calls, ready_calls = [], []
        self._fakes(monkeypatch, calls, ready_calls)
        monkeypatch.setattr(chat_hold, '_answers_quiet_from', time.monotonic() - 1)
        monkeypatch.setattr(chat_hold, 'AUTO_PERIOD_SEC', 0.05)

        await chat_hold._answer_loop(time.monotonic() + 0.3)

        assert calls == [], 'круг начал новый ask в окне тишины'
        assert ready_calls == [], \
            'круг стучится в базу даже в окне тишины — отбор не нужен'

    async def test_the_loop_answers_when_the_window_is_not_open(self, monkeypatch):
        """Контроль: окно закрыто — круг тикает как прежде."""
        calls = []
        self._fakes(monkeypatch, calls)
        monkeypatch.setattr(chat_hold, '_answers_quiet_from', None)
        monkeypatch.setattr(chat_hold, 'AUTO_PERIOD_SEC', 0.05)

        await chat_hold._answer_loop(time.monotonic() + 0.25)

        assert calls, 'круг перестал отвечать при закрытом окне'

    async def test_the_wake_does_not_start_a_second_round_when_the_window_opens(self, monkeypatch):
        """Окно открылось посреди round'а: идущий кончить можно, второй не начинать.

        Иначе побудка сайта крутилась бы до самого срока, отъедая у слива время.
        """
        calls = []
        self._fakes(monkeypatch, calls)

        async def _round_then_open(profiles):
            calls.append(profiles)
            chat_hold._wake_again.add(42)
            monkeypatch.setattr(chat_hold, '_answers_quiet_from', time.monotonic() - 1)
            return {'profiles': len(profiles), 'sent': 0, 'silent': 0}

        async def _ready():
            return [{'profile': {'id': 42, 'site_id': 42}, 'presence': {}}]

        monkeypatch.setattr(chat_hold, '_answers_quiet_from', None)
        monkeypatch.setattr(chat_hold, 'auto_round', _round_then_open)
        monkeypatch.setattr(chat_hold, '_profiles_ready', _ready)

        try:
            await chat_hold._answer_wake(42)

            assert len(calls) == 1, \
                f'побудка сделала {len(calls)} round после открытия окна'
        finally:
            chat_hold._wake_again.discard(42)


class TestTheDrainWaitsForInflightWork:
    """Слив: идущее ждём, на потолке уступаем следующей смене."""

    async def test_drain_waits_for_inflight_work(self):
        """Идущий ответ кончается до конца смены — реплика не теряется."""
        finished = []

        async def _answer():
            await asyncio.sleep(0.05)
            finished.append(1)

        task = asyncio.create_task(_answer())
        await chat_hold._answers_drain(task)

        assert finished == [1], 'слив не дождался идущий ответ'
        assert task.done(), 'слив вернул управление с неотменённой задачей'

    async def test_drain_gives_up_after_its_ceiling(self, monkeypatch):
        """⚠ Потолок обязателен: смена кончается, за ней очередь."""
        monkeypatch.setattr(chat_hold, 'CHAT_HOLD_DRAIN_SEC', 0.1)
        gate = asyncio.Event()

        async def _stuck():
            await gate.wait()

        task = asyncio.create_task(_stuck())
        try:
            await asyncio.wait_for(chat_hold._answers_drain(task), 5)

            assert not task.done(), \
                'слив забыл потолок — смена виснет на вечном ответе'
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_drain_with_nothing_running_returns_at_once(self):
        """Ждать нечего — слив не задерживает смену."""
        await asyncio.wait_for(chat_hold._answers_drain(), 1)

    def test_the_shift_drains_before_cancelling(self):
        """⚠⚠ Слив — первое дело в `finally`: прежде чем отменять круги."""
        code = inspect.getsource(chat_hold.chat_hold_run)

        assert '_answers_drain(' in code, 'смена вовсе не сливает ответы'
        assert '_wake_tasks' in code, 'слив не получает побудки импорта'
        assert '_answers_quiet_from = None' in code, \
            'врата не сбрасываются — следующая смена унаследует окно прежней'
        assert code.index('_answers_drain(') < code.index('for task in tasks:'), \
            'слив зовётся после отмены — идущий ответ погибнет впустую'

    def test_the_drain_fits_in_the_job_headroom(self):
        """⚠ Слив + служебное ожидание < запаса таймаута задачи смены.

        `worker_shift_enqueue` даёт hold + `WORKER_SHIFT_JOB_EXTRA_SEC` секунд;
        если слив с уборкой в него не вкладываются, rq убьёт задачу раньше
        конца смены — и именно это чинили 08.12.2026.
        """
        from worker_ import worker_shift

        budget = chat_hold.CHAT_HOLD_DRAIN_SEC + chat_hold.CHAT_HOLD_SHUTDOWN_SEC

        assert budget < worker_shift.WORKER_SHIFT_JOB_EXTRA_SEC, \
            f'слив не влезает в таймаут задачи: {budget} >= ' \
            f'{worker_shift.WORKER_SHIFT_JOB_EXTRA_SEC}'