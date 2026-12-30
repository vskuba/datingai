"""Её сторона уже ответила в панели сайта — наш ответ не уходит.

LadaDate 15.12.2026, анкета 82 ↔ 604366: живой оператор ответил из панели в
22:13:59, а ответ агента, сочинявшийся минуту, ушёл поверх в 22:15:07 — и снова
в 22:17:25. Сокет панели Luxee видит это сам (`since` у `send_panel_socket_run`);
прочим путям проверку делает база (`send._her_side_newer`).
"""

import inspect
import uuid
from datetime import datetime, timedelta

import pytest

from mysql_.mysql_ import mysql_get_db_async

import src.dating.send as send_mod
from src.dating.send import _her_side_newer
from src.dating.send_way_registry import SEND_WAYS

pytestmark = pytest.mark.chat


async def _line(girl: int, uid: str, direction: str, source: str, by_agent: int,
                text: str, at: datetime) -> None:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, direction, source, by_agent,'
            '                     text, message_uid, created_at)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (girl, uid, direction, source, by_agent, text,
             f'panel:{uuid.uuid4().int % 10**9}' if source == 'panel'
             else uuid.uuid4().hex, at))
        await db.connection.commit()


class TestHerSideAnswered:

    async def test_the_operator_line_after_his_is_seen(self, girl):
        uid, now = f'u-{uuid.uuid4().hex[:8]}', datetime.now().replace(microsecond=0)
        his = now - timedelta(seconds=60)
        await _line(girl, uid, 'in', 'panel', 0, 'yes baby', his)
        await _line(girl, uid, 'out', 'panel', 0, '#cherries#', his + timedelta(seconds=6))

        got = await _her_side_newer(girl, uid, his)

        assert [one['text'] for one in got] == ['#cherries#']
        assert not got[0]['uid'].startswith('panel:'), \
            'ключ импорта приставку ставит вызывающий — двойная «panel:panel:»'

    async def test_older_operator_lines_do_not_count(self, girl):
        uid, now = f'u-{uuid.uuid4().hex[:8]}', datetime.now().replace(microsecond=0)
        await _line(girl, uid, 'out', 'panel', 0, 'earlier', now - timedelta(seconds=120))
        await _line(girl, uid, 'in', 'panel', 0, 'hi', now - timedelta(seconds=60))

        assert await _her_side_newer(girl, uid, now - timedelta(seconds=60)) == []

    async def test_the_reflection_of_our_own_answer_does_not_count(self, girl):
        """⚠⚠ Наш ответ возвращается из панели близнецом — это не её реплика."""
        uid, now = f'u-{uuid.uuid4().hex[:8]}', datetime.now().replace(microsecond=0)
        his = now - timedelta(seconds=60)
        await _line(girl, uid, 'in', 'panel', 0, 'hello', his)
        await _line(girl, uid, 'out', 'http', 1, 'hey you, nice to see you', his + timedelta(seconds=20))
        await _line(girl, uid, 'out', 'panel', 0, 'hey you, nice to see you', his + timedelta(seconds=21))

        assert await _her_side_newer(girl, uid, his) == []


class TestTheSendObeysIt:

    def test_it_is_asked_before_the_transport(self):
        code = inspect.getsource(send_mod.send_message)

        assert '_her_side_newer(' in code
        assert code.index('_her_side_newer(') < code.index('way.run('), \
            'проверка стоит после отправки — ответ уйдёт поверх оператора'

    def test_the_socket_keeps_its_own_check(self):
        """Сокет панели видит диалог сам — база ему вторым голосом не нужна."""
        code = inspect.getsource(send_mod.send_message)
        at = code.index('_her_side_newer(')

        assert 'not way.sees_dialog' in code[at - 200:at]
        assert [one.name for one in SEND_WAYS.values() if one.sees_dialog] == ['panel_socket']

    def test_the_skip_speaks_the_socket_shape(self):
        """⚠ Ответ тот же, что у сокета: `skipped` и `theirs` — их читает `answer.py`."""
        code = inspect.getsource(send_mod.send_message)
        at = code.index('_her_side_newer(')

        assert "'skipped': True" in code[at:at + 400]
        assert "'theirs': theirs" in code[at:at + 400]
