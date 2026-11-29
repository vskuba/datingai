"""Статистика попыток писем: копим исходы, чтобы выйти на лимиты сайта.

## Зачем

Свои пределы сайт не объявляет — установить их можно только пробами и ошибками
(слова владельца 29.11.2026). Под 403 у Ladadate несколько разных пределов:

| код | о чём |
|-----|-------|
| `ERROR_MESSAGE_USER_NON_CONTACT_DAILY_SEND_LIMIT` | её письма не-контактам за сутки |
| `ERROR_MESSAGE_USER_HOUR_IN_LIMIT` | его ящик за час |
| `ERROR_MESSAGE_USER_DAILY_IN_LIMIT` | его ящик за сутки |

Таблица `mail_statistic` — строка на **каждую** попытку письма через API сайта:
исход, код отказа и давность **его** последнего сообщения ей на момент попытки.
Остальное (сколько она уже отправила за сутки, сколько отказов его ящик собрал за
час) считается из неё же по времени — поэтому писать надо всё, а не выборку.

## Отчёты

* `mail_statistic_contact_report` — кто для сайта «контакт»: давность его
  последнего сообщения против отказов «не-контакт», только по попыткам
  **после** первого такого отказа анкеты в те сутки (до него «пропущено» ничего
  не значит — предел не выбран). Первая догадка (29.11.2026): до двух недель
  проходят все.

Запуск: `python -m src.dating.mail_statistic [site_id]`.
"""
import asyncio
import re
import sys

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

# Примета отказа «предел писем не-контактам».
MAIL_STATISTIC_NON_CONTACT = 'ERROR_MESSAGE_USER_NON_CONTACT_DAILY_SEND_LIMIT'

# Корзины давности его последнего сообщения, дни: (подпись, до скольких включительно).
MAIL_STATISTIC_BUCKETS = (('≤7', 7), ('8–14', 14), ('15–21', 21), ('22–30', 30),
                          ('31–60', 60), ('>60', 10 ** 6))


async def mail_statistic_note(site_id: int, profile_id: int, uid: str, pool: str,
                              refusal: str = '') -> None:
    """Пишет попытку письма. `refusal` пуст — сайт разрешил.

    ⚠ Ничего не бросает: это статистика, отправка важнее.
    """
    refusal = str(refusal or '')
    found = re.search(r'ERROR_[A-Z_]+', refusal) if refusal else None
    code = found.group(0) if found else ('other' if refusal else '')

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO mail_statistic (site_id, profile_id, uid, pool, outcome,'
                '  reason, his_last_at)'
                ' SELECT %s, %s, %s, %s, %s, %s, NULLIF(GREATEST('
                '   COALESCE((SELECT MAX(date_post) FROM mail_in'
                "             WHERE profile_id = %s AND uid = %s), '1970-01-01'),"
                '   COALESCE((SELECT MAX(created_at) FROM message'
                '             WHERE profile_id = %s AND sender_uid = %s'
                "               AND direction = 'in'), '1970-01-01')),"
                "   '1970-01-01')",
                (int(site_id), int(profile_id), str(uid), str(pool)[:20],
                 'refused' if refusal else 'ok', code[:80],
                 int(profile_id), str(uid), int(profile_id), str(uid)))
            await db.connection.commit()
    except Exception as e:
        logger_info(f'[dating] попытка письма {uid} в статистику не легла: {e}')


async def mail_statistic_contact_report(site_id: int = 343) -> list[dict]:
    """Давность его последнего сообщения → пропущено / отказ «не-контакт» / прочее.

    Returns:
        list[dict]: `bucket`, `ok`, `non_contact`, `other` по корзинам
        `MAIL_STATISTIC_BUCKETS` плюс `never` (он не писал ей вовсе).

    ⚠ Только попытки **после** первого отказа «не-контакт» той же анкеты в те
    же сутки (UTC): до него «пропущено» ничего не говорит. Порядок — по номеру
    строки, а не по секундам: попытки ложатся по нескольку в секунду.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT s.outcome, s.reason, DATEDIFF(s.tried_at, s.his_last_at) AS days'
            '  FROM mail_statistic s'
            '  JOIN (SELECT profile_id, DATE(tried_at) AS d, MIN(id) AS first_id'
            '          FROM mail_statistic'
            '         WHERE site_id = %s AND reason = %s'
            '         GROUP BY profile_id, DATE(tried_at)) n'
            '    ON n.profile_id = s.profile_id AND DATE(s.tried_at) = n.d'
            '   AND s.id >= n.first_id'
            ' WHERE s.site_id = %s',
            (int(site_id), MAIL_STATISTIC_NON_CONTACT, int(site_id)))
        rows = await db.fetchall()

    out = {label: {'bucket': label, 'ok': 0, 'non_contact': 0, 'other': 0}
           for label, _ in MAIL_STATISTIC_BUCKETS}
    out['never'] = {'bucket': 'never', 'ok': 0, 'non_contact': 0, 'other': 0}

    for row in rows or []:
        days = row['days']
        label = 'never' if days is None else next(
            name for name, top in MAIL_STATISTIC_BUCKETS if int(days) <= top)
        kind = ('ok' if row['outcome'] == 'ok' else
                'non_contact' if row['reason'] == MAIL_STATISTIC_NON_CONTACT else 'other')
        out[label][kind] += 1

    return list(out.values())


def _print(rows: list[dict]) -> None:
    print(f'{"давность, дн":>12} {"пропущено":>10} {"не-контакт":>11} {"прочее":>7}')
    for one in rows:
        print(f'{one["bucket"]:>12} {one["ok"]:>10} {one["non_contact"]:>11} '
              f'{one["other"]:>7}')


if __name__ == '__main__':
    _print(asyncio.run(mail_statistic_contact_report(
        int(sys.argv[1]) if len(sys.argv) > 1 else 343)))
