"""`mail_statistic`: попытка письма ложится строкой с исходом, кодом и давностью;
отчёт «кто контакт» считает только попытки после первого отказа «не-контакт»."""
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating.mail_statistic import (mail_statistic_contact_report,
                                       mail_statistic_note)

pytestmark = pytest.mark.mail

SITE = 999_792


async def _girl_site(girl) -> None:
    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM mail_statistic WHERE site_id = %s', (SITE,))
        await db.connection.commit()


async def _wrote(girl: int, uid: str, days_ago: int) -> None:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text, message_uid,'
            " direction, created_at) VALUES (%s, %s, 'Him', 'hi', %s, 'in',"
            ' NOW() - INTERVAL %s DAY)', (girl, uid, f't-{uuid.uuid4().hex}', days_ago))
        await db.connection.commit()


class TestTheProbe:
    async def test_the_attempt_lands_with_outcome_and_his_last(self, girl):
        await _girl_site(girl)
        uid = f'c{uuid.uuid4().hex[:8]}'
        await _wrote(girl, uid, 3)

        await mail_statistic_note(SITE, girl, uid, 'favorite_mail',
                                 'Daily message sending limit for non-contacts exceeded'
                                 ' (ERROR_MESSAGE_USER_NON_CONTACT_DAILY_SEND_LIMIT)')

        async with mysql_get_db_async() as db:
            await db.execute('SELECT outcome, reason, DATEDIFF(tried_at, his_last_at) d'
                             ' FROM mail_statistic WHERE site_id = %s AND uid = %s',
                             (SITE, uid))
            row = await db.fetchone()
        assert row['outcome'] == 'refused'
        assert row['reason'] == 'ERROR_MESSAGE_USER_NON_CONTACT_DAILY_SEND_LIMIT'
        assert row['d'] == 3, 'давность его последнего сообщения не записана'

    async def test_the_mailing_is_recorded_too(self, girl):
        """Пишется **каждая** попытка — и рассылка: из неё считаются его ящик и её сутки."""
        await _girl_site(girl)
        await mail_statistic_note(SITE, girl, 'x-mailing', 'mailing')
        async with mysql_get_db_async() as db:
            await db.execute("SELECT pool, outcome, reason FROM mail_statistic"
                             " WHERE site_id = %s", (SITE,))
            row = await db.fetchone()
        assert (row['pool'], row['outcome'], row['reason']) == ('mailing', 'ok', '')

    async def test_the_report_counts_only_after_the_limit_was_hit(self, girl):
        await _girl_site(girl)
        fresh, old = f'f{uuid.uuid4().hex[:8]}', f'o{uuid.uuid4().hex[:8]}'
        await _wrote(girl, fresh, 2)
        await _wrote(girl, old, 40)

        await mail_statistic_note(SITE, girl, fresh, 'favorite_mail')  # до предела
        await mail_statistic_note(SITE, girl, old, 'favorite_mail', 'x (ERROR_MESSAGE_USER_NON_CONTACT_DAILY_SEND_LIMIT) y')
        await mail_statistic_note(SITE, girl, fresh, 'favorite_mail')  # после

        got = {one['bucket']: one for one in await mail_statistic_contact_report(SITE)}
        assert got['≤7']['ok'] == 1, 'попытка до предела засчитана как контакт'
        assert got['31–60']['non_contact'] == 1
