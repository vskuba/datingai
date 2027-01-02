"""Письмо избранному пересказом: списанное, его слова, история у соседа."""
from datetime import datetime, timedelta

import pytest

from mysql_.mysql_ import mysql_get_db_async

from tests.conftest import TEST_STAND_SITE

pytestmark = [pytest.mark.asyncio, pytest.mark.mail]

TEMPLATE = 'Would you let me steal your softest shirt and wear it while I make us coffee?'


async def _sql(sql: str, args: tuple = ()) -> int:
    async with mysql_get_db_async() as db:
        await db.execute(sql, args)
        last = int(db.lastrowid or 0)
        await db.connection.commit()
    return last


@pytest.fixture
def neighbor(monkeypatch):
    """Сосед, отвечающий заготовленным; помнит, что у него просили."""
    from src.dating import mail_agent

    asked, answers = [], []

    async def _id(*_a, **_k):
        return 7

    async def _ask(site_id, **kwargs):
        asked.append(kwargs)
        return answers.pop(0) if answers else ''

    async def _language(_site):
        return 'en'

    monkeypatch.setattr(mail_agent, '_agent_id', _id)
    monkeypatch.setattr(mail_agent, '_chat_ask', _ask)
    monkeypatch.setattr(mail_agent, 'mail_agent_language', _language)
    return asked, answers


class TestTheRetelling:

    async def test_a_copy_is_asked_again(self, neighbor):
        from src.dating.mail_agent import mail_remix

        asked, answers = neighbor
        answers += [TEMPLATE, 'Mind if I borrow your comfy flannel tomorrow morning?']
        got = await mail_remix(TEST_STAND_SITE, TEMPLATE, {'profile': {}})
        assert got.startswith('Mind if') and len(asked) == 2

    async def test_copies_only_is_no_letter(self, neighbor):
        from src.dating.mail_agent import mail_remix

        neighbor[1].extend([TEMPLATE] * 5)
        assert await mail_remix(TEST_STAND_SITE, TEMPLATE, {'profile': {}}) == ''

    @pytest.mark.parametrize('leak', [
        'She says the same thing to him again; she does not answer the old letter.',
        'Length: 31 to 46 words. One or two emoji.',
        'honey ' * 60,
        'Am I wild? Its joke and its boldness are kept: a hot letter stays hot.',
        'What happens in your pants, the joke and the boldness stay hot, right now',
        'Your lips on mine work wonders. But tell me, what exactly happens in it?',
        'You open this in your time. Still afraid of a girl who takes the lead?',
        'You open this whenever, wherever. I am waiting for you, honey.',
    ])
    async def test_the_instructions_are_not_a_letter(self, neighbor, leak):
        """⚠⚠⚠ 30.12.2026, анкета 41 → Angel: мужчине ушёл текст нашего промпта."""
        from src.dating.mail_agent import mail_remix

        asked, answers = neighbor
        answers += [leak, 'Mind if I borrow your comfy flannel tomorrow morning?']
        got = await mail_remix(TEST_STAND_SITE, TEMPLATE, {'profile': {}})
        assert got.startswith('Mind if') and len(asked) == 2

    @pytest.mark.parametrize('clock', [
        'How do I steal your eyes this evening, my dear?',
        'I looked up at the stars Tonight and thought of you.',
        'Goodnight kiss for you, honey, come closer.',
        'Extra marshmallows and a fun guy. How’s your night?',
        'It’s late here, I’m tucked under the covers, thinking of you.',
        'I’m pausing my morning for a quick check-in, darling.',
        'Evening hits and I’m sad you’re not here.',
    ])
    async def test_the_hour_of_the_day_is_not_named(self, neighbor, clock):
        """Он в другом поясе; 30.12.2026 судья пропустил два таких письма."""
        from src.dating.mail_agent import mail_remix

        asked, answers = neighbor
        answers += [clock, 'Mind if I borrow your comfy flannel tomorrow?']
        got = await mail_remix(TEST_STAND_SITE, TEMPLATE, {'profile': {}})
        assert got.startswith('Mind if') and len(asked) == 2

    async def test_only_declared_names_travel(self, neighbor):
        """Необъявленное имя у соседа отвечает 400 на весь прогон."""
        from src.dating.mail_agent import mail_remix

        neighbor[1].append('Fresh words entirely, promise.')
        await mail_remix(TEST_STAND_SITE, TEMPLATE, {'profile': {}}, 'hi there')
        sent = neighbor[0][0]['variables']
        assert set(sent) == {'mail_template', 'girl_bio', 'his_lines', 'recent_talk',
                             'mail_words_min',
                             'mail_words_max', 'mail_emoji', 'user_language'}
        assert sent['his_lines'] == 'hi there' and sent['mail_emoji'] == ''


class TestHisWords:

    @pytest.fixture
    async def said(self, girl_make):
        girl = await girl_make()

        async def make(text: str, days: float) -> None:
            await _sql('INSERT INTO message (profile_id, sender_uid, text, message_uid,'
                       " direction, created_at) VALUES (%s, 'm1', %s, %s, 'in', %s)",
                       (girl, text, f'remix-{girl}-{text}'[:60],
                        datetime.utcnow() - timedelta(days=days)))
        return girl, make

    @staticmethod
    async def _lines(girl, days, monkeypatch):
        from src.dating import favorite_mail as mod

        async def _days(_site, _key):
            return days

        monkeypatch.setattr(mod, 'site_seconds', _days)
        return await mod.favorite_mail_his_lines(TEST_STAND_SITE, girl, 'm1')

    async def test_fresh_words_only(self, said, monkeypatch):
        girl, say = said
        await say('month ago', 30)
        await say('yesterday', 1)
        assert await self._lines(girl, 3, monkeypatch) == 'yesterday'

    async def test_zero_days_means_never(self, said, monkeypatch):
        girl, say = said
        await say('yesterday', 1)
        assert await self._lines(girl, 0, monkeypatch) == ''

    async def test_words_before_our_last_letter_are_old_news(self, said, monkeypatch):
        girl, say = said
        await say('before', 2)
        await _sql('INSERT INTO favorite_mail (site_id, profile_id, uid, body, status, sent_at)'
                   " VALUES (%s, %s, 'm1', 'x', 'sent', NOW() - INTERVAL 1 DAY)",
                   (TEST_STAND_SITE, girl))
        assert await self._lines(girl, 3, monkeypatch) == ''


class TestTheirTalk:
    """Письмо не должно прийти невпопад с чатом — и её слова тут тоже нужны."""

    async def test_both_sides_oldest_first(self, girl_make, monkeypatch):
        from src.dating import favorite_mail as mod

        async def _days(_site, _key):
            return 3

        monkeypatch.setattr(mod, 'site_seconds', _days)
        girl = await girl_make()
        now = datetime.utcnow()
        for n, (way, source, text, hours) in enumerate((
                ('in', 'panel', 'long ago', 200), ('in', 'panel', 'my knee is better', 5),
                ('out', 'http', 'so glad!', 4), ('out', 'panel', 'so glad!', 4),
                ('out', 'quick', 'reading you', 3), ('out', 'invite', 'hey stranger', 2))):
            await _sql('INSERT INTO message (profile_id, sender_uid, text, message_uid,'
                       " direction, source, created_at) VALUES (%s, 'm1', %s, %s, %s, %s, %s)",
                       (girl, text, f'talk-{girl}-{n}', way, source,
                        now - timedelta(hours=hours)))
        assert await mod.favorite_mail_recent_talk(TEST_STAND_SITE, girl, 'm1') == \
            'He: my knee is better\nShe: so glad!'


class TestTheNeighborLearnsOfTheLetter:
    """Прогон пересказа обмена не пишет — его кладёт отправка, и ровно раз."""

    @pytest.mark.parametrize('extra, told', [
        ({'template_id': 5, 'author': 'agent', 'message_id': None}, 1),
        ({'template_id': 5, 'author': 'agent', 'message_id': 9}, 0),
        ({'template_id': 5, 'author': 'human', 'message_id': None}, 0),
        ({'template_id': None, 'author': 'agent', 'message_id': None}, 0),
    ])
    async def test_once(self, girl_make, monkeypatch, extra, told):
        from src.dating import mail_send

        written = []

        async def _write(letter, table):
            written.append(table)

        async def _quiet(*_a, **_k):
            return None

        monkeypatch.setattr(mail_send, '_history_write', _write)
        monkeypatch.setattr(mail_send, 'rhapsody_api_chat_delivered', _quiet)
        monkeypatch.setattr(mail_send, 'chat_intention_delivered', _quiet)
        girl = await girl_make()
        await mail_send.mail_send_mark(
            {'id': 0, 'profile_id': girl, 'site_id': TEST_STAND_SITE, 'uid': 'm1', **extra},
            sent=True, table='favorite_mail')
        assert len(written) == told
