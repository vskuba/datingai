"""Ушедшие приглашения — в переписку, когда человек впервые ответил.

Зовут обе дороги входящего: живой сокет (`chat.py`) и импорт из панели (`chat_panel.py`).
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.site_setting import site_seconds

# Сколько последних инвайтов пары **показываем в диалоге**, когда собеседник
# ответил (`invite_history.invite_history_carry`).
#
# ⚠⚠ **Ничего не удаляет.** Прежде эта же настройка подрезала историю пары:
# лишние строки стирались, как только в пул ложился новый инвайт. Оказалось
# лишним — удаление в таблице ровно одно, по сроку (`invite_clean_hours`), и
# двух правил на «сколько строк живёт» быть не должно: они спорили бы друг с
# другом, а человек не знал бы, какое сработало.
INVITE_KEEP_SETTING = 'invite_keep'
INVITE_KEEP_DEFAULT = 2


async def invite_history_carry(db, profile_id: int, uid: str) -> int:
    """Кладёт в переписку последние инвайты этой пары — их столько, сколько
    просит настройка сайта `invite_keep`.

    Args:
        db: открытая сделка вызывающего. ⚠ **Своей не заводим**: перенос и запись
            ответа обязаны случиться вместе, иначе сбой между ними оставил бы
            диалог без повода или повод без диалога.
        profile_id: девушка.
        uid: собеседник на сайте.

    Returns:
        int: сколько приглашений перенесено. Ноль — обычный случай: ответ пришёл
        человеку, которому мы не писали (он сам начал разговор).

    ## ⚠⚠ Время берём от инвайта, а не текущее

    `created_at` ставится равным `sent_at` приглашения. Поставь мы `NOW()` —
    приглашение оказалось бы **новее** ответа на него, и диалог читался бы задом
    наперёд: сначала «привет, как ты?», потом наше «спорим, ты улыбнулся».
    Разбор истории у нас идёт по времени, а не по `id` (`send._said_already`),
    так что это не косметика.

    ## ⚠ Берём только отправленные

    Черновик в пуле человеку не уходил — в переписке ему места нет. `status` у
    инвайта как раз это и различает: `sent` — ушло, `draft` — лежит, `failed` —
    не дошло.
    """
    keep = await _invite_keep(profile_id)

    await db.execute(
        'SELECT uid, body, sent_at FROM invite'
        "  WHERE profile_id = %s AND uid = %s AND status = 'sent'"
        '    AND sent_at IS NOT NULL'
        '  ORDER BY sent_at DESC LIMIT %s',
        (int(profile_id), str(uid), max(1, int(keep or INVITE_KEEP_DEFAULT))))
    invites = await db.fetchall() or []

    for one in reversed(invites):
        # ⚠ `message_uid` собираем из номера строки инвайта: у приглашения нет
        # номера сообщения на сайте (его даёт сокет, а инвайт уходит ручкой), а
        # `INSERT IGNORE` без уникального ключа пустит одно и то же дважды.
        await db.execute(
            'INSERT IGNORE INTO message'
            ' (profile_id, sender_uid, sender_name, text, message_uid, direction,'
            "  is_answered, source, created_at, by_agent)"
            # ⚠ Инвайт сочиняет агент: шаблон пишет его workflow.
            " VALUES (%s, %s, '', %s, %s, 'out', 1, 'invite', %s, 1)",
            (int(profile_id), str(uid), str(one['body'] or ''),
             f"invite-{profile_id}-{uid}-{one['sent_at']:%Y%m%d%H%M%S}",
             one['sent_at']))

    return len(invites)


async def _invite_keep(profile_id: int) -> int:
    """Сколько приглашений переносить — настройка **сайта** этой анкеты.

    Сайт спрашиваем по анкете: у пары его в руках нет, а настройка живёт у сайта.
    Сбой чтения даёт умолчание — перенести два приглашения безопаснее, чем не
    перенести ни одного и оставить автоответ без повода.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT site_id FROM profile WHERE id = %s',
                             (int(profile_id),))
            row = await db.fetchone()

        site_id = int((row or {}).get('site_id') or 0)
        if not site_id:
            return INVITE_KEEP_DEFAULT

        return int(await site_seconds(site_id, INVITE_KEEP_SETTING)
                   or INVITE_KEEP_DEFAULT)
    except Exception as e:
        logger_info(f'[dating] сколько инвайтов переносить не спросилось: {e}')

        return INVITE_KEEP_DEFAULT
