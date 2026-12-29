"""Письмо уступает модель чату — но не вечно."""
import pytest

from mysql_.mysql_ import mysql_get_db_async

pytestmark = [pytest.mark.asyncio, pytest.mark.chat]


async def _say(girl: int, n: int, direction: str, source: str, ago: int = 5) -> None:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, text, message_uid, direction,'
            ' source, created_at, received_at) VALUES (%s, %s, %s, %s, %s, %s,'
            ' NOW() - INTERVAL %s SECOND, NOW() - INTERVAL %s SECOND)',
            (girl, f'busy{girl}', 'hi', f'busy-{girl}-{n}', direction, source, ago, ago))
        await db.connection.commit()


class TestSomebodyIsWaiting:

    async def test_only_a_real_answer_frees_the_model(self, girl_make):
        from src.dating.chat_busy import chat_busy

        girl = await girl_make()
        await _say(girl, 1, 'in', 'panel')
        assert await chat_busy()
        await _say(girl, 2, 'out', 'quick')
        assert await chat_busy()
        await _say(girl, 3, 'out', 'http')
        assert not await chat_busy()

    async def test_an_old_line_holds_nobody(self, girl_make):
        from src.dating.chat_busy import CHAT_BUSY_SEC, chat_busy

        await _say(await girl_make(), 1, 'in', 'panel', CHAT_BUSY_SEC + 60)
        assert not await chat_busy()


class TestTheWaitEnds:

    async def test_a_busy_evening_does_not_stop_letters(self, monkeypatch):
        from src.dating import chat_busy as mod

        asked, slept = [], []

        async def _busy():
            asked.append(1)
            return True

        async def _sleep(sec):
            slept.append(sec)

        monkeypatch.setattr(mod, 'chat_busy', _busy)
        monkeypatch.setattr(mod.asyncio, 'sleep', _sleep)
        await mod.chat_busy_wait()
        assert sum(slept) == mod.CHAT_BUSY_WAIT_SEC

    async def test_a_broken_check_does_not_break_letters(self, monkeypatch):
        from src.dating import chat_busy as mod

        async def _boom():
            raise RuntimeError('no db')

        monkeypatch.setattr(mod, 'chat_busy', _boom)
        await mod.chat_busy_wait()
