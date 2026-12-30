"""Интимное фото в чате: каждые два его сообщения × доля, платно, без повторов.

Владелец 15.12.2026 (LadaDate). Код — `src/dating/photo_intim.py`.
"""

import inspect
import uuid
from datetime import datetime, timedelta

import pytest

from mysql_.mysql_ import mysql_get_db_async

import src.dating.answer as answer_mod
import src.dating.photo_intim as intim_mod
import src.dating.send_http as send_http
from src.dating.photo_intim import (PHOTO_INTIM_PERCENT_SETTING, photo_intim_roll,
                                    photo_intim_send)
from tests.conftest import TEST_STAND_SITE
from src.dating import answer_ask

pytestmark = pytest.mark.chat


def _uid() -> str:
    return f'u-{uuid.uuid4().hex[:8]}'


@pytest.fixture
async def site_set():
    keys = []

    async def _set(key, value):
        keys.append(key)
        async with mysql_get_db_async() as db:
            await db.execute(
                'UPDATE site SET settings = JSON_SET('
                ' COALESCE(settings, JSON_OBJECT()), %s, %s) WHERE site_id = %s',
                (f'$.{key}', str(value), TEST_STAND_SITE))
            await db.connection.commit()

    yield _set

    async with mysql_get_db_async() as db:
        for key in keys:
            await db.execute('UPDATE site SET settings = JSON_REMOVE(settings, %s)'
                             ' WHERE site_id = %s', (f'$.{key}', TEST_STAND_SITE))
        await db.connection.commit()


async def _his(girl: int, uid: str, n: int) -> None:
    async with mysql_get_db_async() as db:
        for i in range(n):
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, direction, source, text,"
                "                     message_uid, created_at)"
                " VALUES (%s, %s, 'in', 'panel', %s, %s, %s)",
                (girl, uid, f'line {i}', uuid.uuid4().hex,
                 datetime.now() - timedelta(minutes=10 - i)))
        await db.connection.commit()


class _FakeRedis:
    """`SET NX` в памяти: сюита в процессе живой Redis по имени не видит."""

    def __init__(self):
        self.keys = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True


@pytest.fixture(autouse=True)
def _redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(intim_mod, 'redis_conn_get', lambda: fake)
    return fake


class TestTheRoll:

    async def test_off_by_default(self, girl):
        uid = _uid()
        await _his(girl, uid, 2)

        assert await photo_intim_roll(TEST_STAND_SITE, girl, uid) is False

    async def test_one_message_is_not_a_pair(self, girl, site_set):
        await site_set(PHOTO_INTIM_PERCENT_SETTING, '100')
        uid = _uid()
        await _his(girl, uid, 1)

        assert await photo_intim_roll(TEST_STAND_SITE, girl, uid) is False

    async def test_two_messages_roll_once(self, girl, site_set):
        """⚠⚠ Один бросок на пару: второй ответ внутри пары не бросает заново."""
        await site_set(PHOTO_INTIM_PERCENT_SETTING, '100')
        uid = _uid()
        await _his(girl, uid, 2)

        assert await photo_intim_roll(TEST_STAND_SITE, girl, uid) is True
        assert await photo_intim_roll(TEST_STAND_SITE, girl, uid) is False, \
            'пара бросила дважды — доля на деле выше настройки'

        await _his(girl, uid, 2)  # следующая пара — новый бросок
        assert await photo_intim_roll(TEST_STAND_SITE, girl, uid) is True


class TestTheSend:

    async def test_no_intim_folders_does_nothing(self, girl, site_set, monkeypatch):
        await site_set(PHOTO_INTIM_PERCENT_SETTING, '100')
        called = []

        async def _never(*a, **k):
            called.append(1)
            return False
        monkeypatch.setattr(intim_mod, 'photo_intim_roll', _never)

        got = await photo_intim_send({'id': girl, 'site_id': TEST_STAND_SITE},
                                     {'driver': 'ladadate'}, 1, _uid(), 'x', 'en')

        assert got == '' and not called, 'без интимных папок бросок не нужен вовсе'

    def test_the_photo_goes_paid(self):
        code = inspect.getsource(intim_mod._send)

        assert "'paid': True" in code, 'интимное фото обязано уходить платным'

    def test_the_http_path_obeys_the_paid_flag(self):
        code = inspect.getsource(send_http._photo_paid)

        assert "photo.get('paid')" in code

    def test_only_unseen_intim_files(self):
        """Одному собеседнику снимки не повторяются — отбор только невиданных."""
        code = inspect.getsource(intim_mod._send)

        assert 'companion_gallery_fresh(' in code and 'groups)' in code
        assert 'companion_gallery_sent(' in code, 'показанное не метится — повторы'

    def test_the_text_comes_from_the_initiative_branch(self):
        code = inspect.getsource(answer_ask.answer_photo_intim_line)

        assert 'initiative=True' in code and 'photo_intim=True' in code

    def test_the_flag_rides_only_with_initiative(self):
        code = inspect.getsource(answer_ask._agent_ask)

        assert "'photo_intim_due': '1' if (photo_intim and initiative) else '0'" in code

    def test_it_runs_after_a_sent_answer_and_in_background(self):
        code = inspect.getsource(answer_mod._out_sent)
        at = code.index('photo_intim_after_answer(')

        assert code.index('chat_reply_sent(') < at, 'фото до ответа на его слова'
        assert 'if upto:' in code[at - 300:at], 'повод — его реплика, а не вопрос'
        assert 'create_task' in inspect.getsource(intim_mod.photo_intim_after_answer)
