"""Библиотека писем оператора: что можно взять и чего брать нельзя."""

from datetime import date

import pytest

from tests.conftest import TEST_STAND_SITE

pytestmark = pytest.mark.mail

SPRING = date(2027, 4, 10)


async def _sql(text: str, args: tuple = ()):
    from mysql_.mysql_ import mysql_get_db_async

    async with mysql_get_db_async() as db:
        await db.execute(text, tuple(args))
        rows = await db.fetchall()
        last = int(db.lastrowid or 0)
        await db.connection.commit()

    return [dict(row) for row in (rows or [])], last


@pytest.fixture
async def library():
    async def add(body: str, season: str = '', is_on: int = 1) -> int:
        _, last = await _sql(
            'INSERT INTO favorite_mail_template (site_id, body, season, is_on)'
            ' VALUES (%s, %s, %s, %s)', (TEST_STAND_SITE, body, season, is_on))
        return last

    await _sql('DELETE FROM favorite_mail_template WHERE site_id = %s', (TEST_STAND_SITE,))
    yield add
    await _sql('DELETE FROM favorite_mail_template WHERE site_id = %s', (TEST_STAND_SITE,))


class TestTheSeasonFits:
    @pytest.mark.parametrize('day, season, fits', [
        (date(2026, 12, 25), 'christmas', True), (date(2026, 12, 27), 'christmas', False),
        (date(2026, 12, 31), 'new_year', True), (date(2027, 1, 10), 'new_year', True),
        (date(2026, 12, 31), 'year_end', True), (date(2027, 1, 1), 'year_end', False),
        (date(2027, 1, 11), 'new_year', False), (date(2028, 2, 29), 'winter', True),
        (date(2027, 3, 1), 'winter', False), (SPRING, '', True),
    ])
    def test_a_letter_is_taken_only_in_its_days(self, day, season, fits):
        from src.dating.favorite_mail_template import favorite_mail_seasons_now

        assert (season in favorite_mail_seasons_now(day)) is fits

    async def test_santa_does_not_come_in_spring(self, library):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        await library('Santa is at your door', 'christmas')
        assert await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING) is None


class TestOneLetterOncePerMan:
    async def test_a_letter_from_another_girl_counts_too(self, library, girl_make):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        girl = await girl_make()
        sent, fresh = await library('one'), await library('two')
        await _sql('INSERT INTO favorite_mail (site_id, profile_id, uid, body, status,'
                   " template_id) VALUES (%s, %s, 'm1', 'reworked', 'sent', %s)",
                   (TEST_STAND_SITE, girl, sent))

        got = await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING)
        assert got['id'] == fresh

    async def test_when_he_had_them_all_his_oldest_returns(self, library, girl_make):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        girl = await girl_make()
        recent, long_ago = await library('recent'), await library('long ago')
        for one, days in ((recent, 2), (long_ago, 40)):
            await _sql('INSERT INTO favorite_mail (site_id, profile_id, uid, body, status,'
                       " template_id, sent_at) VALUES (%s, %s, 'm1', 'x', 'sent', %s,"
                       ' NOW() - INTERVAL %s DAY)', (TEST_STAND_SITE, girl, one, days))
        # Общая очередь говорит обратное — для него решает его собственная.
        await _sql('UPDATE favorite_mail_template SET used_at = NOW() WHERE id = %s', (long_ago,))

        assert (await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING))['id'] == long_ago
        assert (await favorite_mail_template_pick(TEST_STAND_SITE, 'm2', SPRING))['id'] == recent


class TestTheyTalkedTheseDays:
    """«Ты пропал?» мужчине, с которым вчера болтали, — письмо невпопад."""

    async def test_complaints_wait_for_a_silent_man(self, library):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        for body in ('Haven’t heard from you in a while—should I send a search party?',
                     'I often see you online, but you don’t seem to notice me at all!',
                     'Darling, but then you disappeared so suddenly!'):
            await library(body)
        assert await favorite_mail_template_pick(
            TEST_STAND_SITE, 'm1', SPRING, talking=True) is None
        plain = await library('Would you let me steal your softest shirt?')
        got = await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING, talking=True)
        assert got['id'] == plain
        assert (await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING))['id'] != plain


class TestTheLibraryIsSpentEvenly:
    async def test_a_switched_off_letter_is_not_taken(self, library):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        await library('off', is_on=0)
        assert await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING) is None

    async def test_no_letter_returns_before_all_the_others_were_taken(self, library):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        ids = {await library(f'letter {i}') for i in range(5)}
        got = [(await favorite_mail_template_pick(TEST_STAND_SITE, f'm{i}', SPRING))['id']
               for i in range(5)]
        assert set(got) == ids

    async def test_the_oldest_date_goes_first(self, library):
        from src.dating.favorite_mail_template import favorite_mail_template_pick

        new, old, mid = [await library(b) for b in ('new', 'old', 'mid')]
        for one, days in ((new, 1), (old, 30), (mid, 7)):
            await _sql('UPDATE favorite_mail_template SET used_at = NOW() - INTERVAL %s DAY'
                       ' WHERE id = %s', (days, one))

        got = [(await favorite_mail_template_pick(TEST_STAND_SITE, f'm{i}', SPRING))['id']
               for i in range(3)]
        assert got == [old, mid, new]

    async def test_the_operators_letter_moves_the_date_too(self, library):
        from src.dating.favorite_mail_template import (favorite_mail_template_of,
                                                       favorite_mail_template_pick)

        by_hand, other = await library('by hand'), await library('other')
        await _sql('UPDATE favorite_mail_template SET used_at = NOW() - INTERVAL 5 DAY'
                   ' WHERE site_id = %s', (TEST_STAND_SITE,))
        await favorite_mail_template_of(TEST_STAND_SITE, 'by hand')
        got = await favorite_mail_template_pick(TEST_STAND_SITE, 'm1', SPRING)
        assert got['id'] == other and got['id'] != by_hand


class TestTheOperatorsOwnLetter:
    async def test_the_exact_text_is_recognised(self, library):
        from src.dating.favorite_mail_template import favorite_mail_template_of

        one = await library('Would you?')
        assert await favorite_mail_template_of(TEST_STAND_SITE, ' Would you? ') == one
        assert await favorite_mail_template_of(TEST_STAND_SITE, 'Could you?') == 0

    async def test_his_letter_keeps_the_number_in_the_pool(self, library, girl_make):
        from src.dating.favorite_mail import _put

        girl, one = await girl_make(), await library('Would you?')
        mail = await _put(TEST_STAND_SITE, girl, {'uid': 'm1'}, 'Would you?',
                          shot=0, author='human')
        rows, _ = await _sql('SELECT template_id FROM favorite_mail WHERE id = %s', (mail,))
        assert rows[0]['template_id'] == one


class TestNoLetterWhileTheyChat:
    """⚠⚠ Письмо ждёт час после **его** последней реплики в чате (29.12.2026)."""

    async def _said(self, girl: int, uid: str, minutes: int, direction: str = 'in'):
        await _sql(
            'INSERT INTO message (profile_id, sender_uid, message_uid, direction, text,'
            ' created_at) VALUES (%s, %s, UUID(), %s, %s, NOW() - INTERVAL %s MINUTE)',
            (girl, uid, direction, 'or kiss?', minutes))

    async def test_the_pair_waits_an_hour_after_his_line(self, girl_make):
        from src.dating.favorite_mail import _pairs_busy, favorite_mail_girl_soon

        girl = await girl_make()
        await self._said(girl, 'now', 10)
        await self._said(girl, 'long-ago', 70)
        await self._said(girl, 'only-she', 5, 'out')

        # Пауза выключена (0, 0) — разговор держит и тогда.
        why = {uid: await favorite_mail_girl_soon(girl, uid, 0, 0)
               for uid in ('now', 'long-ago', 'only-she')}
        assert 'общается с ним в чате' in why['now']
        assert why['long-ago'] == why['only-she'] == ''

        busy = {uid: one['left'] for (who, uid), one
                in (await _pairs_busy(TEST_STAND_SITE)).items() if who == girl}
        assert set(busy) == {'now'} and 2900 < busy['now'] <= 3000

    async def test_the_sending_round_leaves_the_ready_draft(self, girl_make):
        from src.dating.favorite_mail import favorite_mail_pairs_busy_sql

        girl = await girl_make()
        for uid in ('now', 'quiet'):
            await _sql('INSERT INTO favorite_mail (site_id, profile_id, uid, body, status)'
                       " VALUES (%s, %s, %s, 'x', 'draft')", (TEST_STAND_SITE, girl, uid))
        await self._said(girl, 'now', 1)
        rows, _ = await _sql(
            'SELECT m.uid FROM favorite_mail m WHERE m.profile_id = %s'
            + await favorite_mail_pairs_busy_sql(TEST_STAND_SITE), (girl,))
        assert [one['uid'] for one in rows] == ['quiet']
