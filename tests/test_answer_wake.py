"""Импорт принёс свежую реплику — круг ответов зовётся сразу, не ждя тика.

## ⚠⚠ Зачем

Замер прода 09.11.2026, пара Vironika → Lance:

| Момент | Время | Δ |
|--------|-------|---|
| он дописал | 19:49:17 | — |
| импорт панели забрал | 19:49:38 | +22 с |
| **круг ответов проснулся** | 19:50:10 | **+31 с** |
| агент ответил | 19:50:32 | +22 с |
| попытка отправки | 19:50:32 | «нет открытого чата» |

Из 75 секунд работа заняла 22, остальное — ожидание тиков. И эти полминуты
решают: у Step2Love чат живёт, пока собеседник сидит в окне, и к 19:50 он уже
закрылся.

Полминуты брались ниоткуда: импорт кладёт реплику и уходит, а круг ответов
спит свою минуту. Теперь импорт его будит — но **только привезя свежее**
(`fresh`), иначе побудка стала бы вторым кругом с тиком импорта.

⚠ Будим по **сайту**, чей импорт сработал: анкеты прочих сайтов к этой реплике
отношения не имеют, а заход по ним стоит отбора и запросов.

⚠⚠ Заходы не накладываются: побудка и цикл берут один замок. Без него два
захода в одну секунду спросили бы агента дважды об одном и том же.
"""

import asyncio
import inspect

import pytest

from src.dating import chat_hold

pytestmark = pytest.mark.chat


class TestTheImportWakesTheAnswers:
    """Главное: связь есть, и она не даром."""

    def test_the_import_calls_the_wake(self):
        code = inspect.getsource(chat_hold._chat_import_site_once)

        assert '_answer_wake(' in code, \
            'импорт больше не будит круг ответов'

    def test_it_wakes_only_on_fresh(self):
        """⚠ Побудка — на **свежую** реплику, а не на любой заход.

        Импорт берёт сутки назад, и «привезено 5» почти всегда значит пять
        старых строк, которых у нас не было. Буди мы на них — круг ответов
        ходил бы с тиком импорта, то есть вчетверо чаще без всякого повода.
        """
        code = inspect.getsource(chat_hold._chat_import_site_once)
        at = code.index('_answer_wake(')
        before = code[:at]

        assert 'fresh' in before.rsplit('if', 1)[-1], \
            'побудка зовётся не по признаку свежести'

    def test_the_wake_takes_the_site(self):
        """⚠ По сайту, а не по всем анкетам разом."""
        got = inspect.signature(chat_hold._answer_wake)

        assert 'site_id' in got.parameters


class TestTheRoundsDoNotOverlap:
    """⚠⚠ Побудка не ждёт общий круг, но одну анкету два захода не берут.

    01.12.2026: общий замок держал свежую реплику, пока круг шёл по чужим
    разговорам (66 с, пропущенный чат). Теперь круг держит свой замок, побудка —
    свой «по сайту», а двойной ответ одной анкете держит замок на анкету.
    """

    def test_the_loop_keeps_its_lock_and_the_wake_does_not_wait_for_it(self):
        wake = inspect.getsource(chat_hold._answer_wake)
        loop = inspect.getsource(chat_hold._answer_loop)

        assert '_answer_lock' in loop, 'цикл ответов идёт мимо замка'
        assert '_answer_lock.locked()' not in wake, \
            'побудка снова ждёт общий круг — свежая реплика встанет в очередь'
        assert '_wake_running' in wake

    def test_the_lock_is_one(self):
        assert isinstance(chat_hold._answer_lock, asyncio.Lock), \
            'замок стал не замком — заходы снова могут наложиться'

    async def test_two_wakes_of_one_site_never_run_at_once(self, monkeypatch):
        """Вторая побудка, пришедшая во время первой, повторяет заход **после**
        неё, а не параллельно: побудка сайта одна за раз."""
        running, peak, runs = [0], [0], [0]

        async def _slow(profiles):
            running[0] += 1
            runs[0] += 1
            peak[0] = max(peak[0], running[0])
            await asyncio.sleep(0.1)
            running[0] -= 1

            return {'profiles': 0, 'sent': 0, 'silent': 0}

        async def _ready():
            return [{'profile': {'id': 1, 'site_id': 999_343}, 'presence': {}}]

        monkeypatch.setattr(chat_hold, 'auto_round', _slow)
        monkeypatch.setattr(chat_hold, '_profiles_ready', _ready)

        await asyncio.gather(chat_hold._answer_wake(999_343),
                             chat_hold._answer_wake(999_343))

        assert peak[0] == 1, 'две побудки одного сайта пошли разом'
        assert runs[0] == 2, 'вторая побудка потерялась — свежее осталось бы до тика'

    async def test_one_profile_is_never_answered_twice_at_once(self, monkeypatch):
        """Круг и побудка разом: анкету берёт одна дорога, вторая её пропускает."""
        from src.dating import auto

        calls = []

        async def _answer(profile, presence, agent, limit=0):
            calls.append(profile['id'])
            await asyncio.sleep(0.1)

            return {'asked': 0, 'sent': 0, 'silent': 0}

        async def _yes(site_id):
            return True

        async def _agent(profile):
            return 5

        monkeypatch.setattr(auto, 'answer_run', _answer)
        monkeypatch.setattr(auto, 'answer_on', _yes)
        monkeypatch.setattr(auto, '_agent_id', _agent)
        item = [{'profile': {'id': 777_001, 'site_id': 999_343, 'enabled': 1},
                 'presence': {}}]

        await asyncio.gather(auto.auto_round(item), auto.auto_round(item))

        assert calls == [777_001], f'анкету взяли {len(calls)} раза'

