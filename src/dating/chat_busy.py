"""Ждёт ли сейчас кто-нибудь ответа в чате — чтобы фоновая работа уступила модель.

⚠⚠ Модель у чата и у писем одна. Замер 29.12.2026: пока сочинялось письмо
избранному, шаги ответа шли по 8 секунд вместо 1,5–4,5, и мужчина ждал 108
секунд. Письму минута ничего не стоит, человеку в чате — стоит разговора.
"""
import asyncio

from mysql_.mysql_ import mysql_get_db_async

from logging_.logging_ import logger_exception

# Сколько секунд реплика без ответа считается «отвечаем прямо сейчас». Дольше —
# значит, не отвечаем вовсе (автоответ выключен, анкета ушла), и ждать нечего.
CHAT_BUSY_SEC = 180

# Сколько последних строк переписки смотрим: своего индекса у времени приёма нет.
CHAT_BUSY_ROWS = 400

# Сколько ждём тишины и как часто переспрашиваем. ⚠ Предел обязателен: в живой
# вечер кто-нибудь ждёт всегда, и без него письма не писались бы вовсе.
CHAT_BUSY_WAIT_SEC = 120
CHAT_BUSY_STEP_SEC = 5


async def chat_busy() -> bool:
    """Есть ли свежая реплика, на которую ещё не ответили, — на любом сайте.

    ⚠ Быстрая строка и инвайт ответом не считаются: настоящий ещё пишется.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT 1 FROM message i'
            ' WHERE i.id > (SELECT MAX(id) FROM message) - %s'
            "   AND i.direction = 'in'"
            '   AND i.received_at > NOW() - INTERVAL %s SECOND'
            '   AND i.created_at > NOW() - INTERVAL %s SECOND'
            '   AND NOT EXISTS (SELECT 1 FROM message o'
            '        WHERE o.profile_id = i.profile_id'
            '          AND o.sender_uid = i.sender_uid'
            "          AND o.direction = 'out' AND o.id > i.id"
            "          AND o.source NOT IN ('quick', 'invite'))"
            ' LIMIT 1', (CHAT_BUSY_ROWS, CHAT_BUSY_SEC, CHAT_BUSY_SEC))
        return bool(await db.fetchone())


async def chat_busy_wait() -> None:
    """Ждёт, пока в чате ответят, но не дольше предела. Сбой не мешает работе."""
    try:
        for _ in range(CHAT_BUSY_WAIT_SEC // CHAT_BUSY_STEP_SEC):
            if not await chat_busy():
                return
            await asyncio.sleep(CHAT_BUSY_STEP_SEC)
    except Exception:
        logger_exception('[dating] не узнали, занят ли чат')
