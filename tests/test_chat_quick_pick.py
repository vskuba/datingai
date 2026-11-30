"""Быстрый ответ не повторяет прошлый текст пары (`chat_quick._pick`)."""

from src.dating import chat_quick


class TestTheNextQuickIsNotThePrevious:
    async def test_previous_text_is_never_picked_again(self, monkeypatch):
        monkeypatch.setattr(chat_quick, 'mysql_get_db_async',
                            lambda: _FakeDb({'text': 'one sec, I\'m with you'}))
        bodies = ["one sec, I'm with you", 'mm, reading you… one moment']

        picks = {await chat_quick._pick(bodies, 82, '880285') for _ in range(30)}

        assert picks == {'mm, reading you… one moment'}

    async def test_single_template_still_goes(self, monkeypatch):
        monkeypatch.setattr(chat_quick, 'mysql_get_db_async',
                            lambda: _FakeDb({'text': 'hi'}))

        assert await chat_quick._pick(['hi'], 82, '880285') == 'hi'

    async def test_db_failure_falls_back_to_plain_choice(self, monkeypatch):
        def broken():
            raise ConnectionError('down')

        monkeypatch.setattr(chat_quick, 'mysql_get_db_async', broken)

        assert await chat_quick._pick(['hi', 'hey'], 82, '880285') in {'hi', 'hey'}


class _FakeDb:
    def __init__(self, row):
        self.row = row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, query, args=None):
        return None

    async def fetchone(self):
        return self.row
