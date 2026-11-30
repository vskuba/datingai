"""Быстрый заход забора переписки пишет только новое (`chat_panel._rows_fresh`)."""

from datetime import timedelta

from datetime_.datetime_ import datetime_utc_now

from src.dating import chat_panel


class TestOnlyTheFreshRowsAreWritten:
    def test_old_rows_drop_new_and_undated_stay(self):
        rows = [{'id': 'old', 'sent_at': _at(3600)},
                {'id': 'new', 'sent_at': _at(30)},
                {'id': 'undated', 'sent_at': ''}]

        kept = chat_panel._rows_fresh(rows, chat_panel.CHAT_PANEL_NEW_SEC)

        assert [row['id'] for row in kept] == ['new', 'undated']

    def test_zero_window_is_the_full_pass(self):
        rows = [{'id': 'old', 'sent_at': _at(86000)}]

        assert chat_panel._rows_fresh(rows, 0) == rows


class TestALateQuestionIsNotSwallowed:
    """Его реплика, доехавшая после нашего ответа, ложится временем приёма."""

    async def test_late_inbound_takes_receipt_time(self):
        row = {'direction': 'in', 'sent_at': _at(25), 'profile_id': 82,
               'sender_uid': '880285'}

        got = await chat_panel._late_at(_FakeDb({'1': 1}), row)

        assert got > row['sent_at']

    async def test_without_our_reply_after_it_the_site_time_stays(self):
        row = {'direction': 'in', 'sent_at': _at(25), 'profile_id': 82,
               'sender_uid': '880285'}

        assert await chat_panel._late_at(_FakeDb(None), row) == row['sent_at']

    async def test_old_and_outgoing_rows_are_untouched(self):
        old = {'direction': 'in', 'sent_at': _at(3600), 'profile_id': 82,
               'sender_uid': '880285'}
        out = {'direction': 'out', 'sent_at': _at(25), 'profile_id': 82,
               'sender_uid': '880285'}

        assert await chat_panel._late_at(_FakeDb({'1': 1}), old) == old['sent_at']
        assert await chat_panel._late_at(_FakeDb({'1': 1}), out) == out['sent_at']


def _at(seconds_ago: int) -> str:
    return (datetime_utc_now() - timedelta(seconds=seconds_ago)).strftime(
        '%Y-%m-%d %H:%M:%S')


class _FakeDb:
    def __init__(self, row):
        self.row = row

    async def execute(self, query, args=None):
        return None

    async def fetchone(self):
        return self.row
