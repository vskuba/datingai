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


def _at(seconds_ago: int) -> str:
    return (datetime_utc_now() - timedelta(seconds=seconds_ago)).strftime(
        '%Y-%m-%d %H:%M:%S')
