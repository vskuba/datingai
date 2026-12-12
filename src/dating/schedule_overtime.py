"""Сверхурочное время анкеты: смена кончилась, а разговор ещё идёт.

Круг расписания выводит анкету из сети ровно в конце смены (`schedule_round`).
Посреди живой переписки это значит молчание на полуслове: 11.12.2026 смена
Elena кончилась в 23:45, пока Salvador писал ей, две его реплики остались без
ответа, LadaDate засчитала «No reply» в Missed Chats, а ответ ушёл через
2 ч 45 мин — он решил, что обидел её. Решение владельца 12.12.2026: продлевать.

## Правило

Смена кончилась, но у анкеты есть **его входящая реплика моложе тишины**
(`schedule_overtime_quiet`, 10 минут) — круг её не выводит, а держит и
проверяет снова через минуту. Держит не дольше **потолка**
(`schedule_overtime_max`, час) от первой придержки: иначе разговорчивый
собеседник держал бы её в сети до утра. Ноль в потолке выключает продление.

## ⚠⚠ Сверх смены — только ответы

Анкета, которую держат, не начинает новых разговоров: инвайты, инициатива и
письма избранным её не берут (`schedule_overtime_sql` в их отборах). Иначе она
сама заводила бы разговоры и продлевала себя дальше, а смысл продления — не
бросить тот, что уже идёт. Ответы, быстрые строки и ответы на письма идут.

## Где живёт

Начало придержки — хэш в Redis (`SCHEDULE_OVERTIME_KEY`: анкета → unix-время).
Столбца нет намеренно: состояние минутное, и пропади оно — худшее, что
случится, это потолок начнёт считаться заново один раз.
"""

import time

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from redis_.redis_ import redis_conn_get

from src.dating.site_setting import site_seconds

SCHEDULE_OVERTIME_KEY = 'dating:schedule:overtime'
SCHEDULE_OVERTIME_QUIET = 'schedule_overtime_quiet'
SCHEDULE_OVERTIME_MAX = 'schedule_overtime_max'


def schedule_overtime_ids() -> list[int]:
    """Анкеты, которых сейчас держат сверх смены. Redis молчит — пусто."""
    try:
        raw = redis_conn_get().hkeys(SCHEDULE_OVERTIME_KEY) or []
    except Exception as e:
        logger_info(f'[dating] сверхурочные не прочитались: {e}')

        return []

    ids = []
    for key in raw:
        key = key.decode() if isinstance(key, bytes) else str(key)
        if key.isdigit():
            ids.append(int(key))

    return sorted(ids)


def schedule_overtime_sql(alias: str = 'p') -> str:
    """Условие «анкета не сверх смены» для отборов, начинающих разговор.

    ⚠ Числа подставляются текстом — они только из `isdigit()`, чужого ввода тут нет.
    """
    ids = schedule_overtime_ids()
    if not ids:
        return ''

    return f" AND {alias}.id NOT IN ({', '.join(str(i) for i in ids)})"


def schedule_overtime_clear(profile_id: int) -> None:
    """Придержки больше нет: смена началась снова или анкета вышла."""
    try:
        redis_conn_get().hdel(SCHEDULE_OVERTIME_KEY, str(int(profile_id)))
    except Exception as e:
        logger_info(f'[dating] сверхурочные #{profile_id} не снялись: {e}')


async def schedule_overtime_hold(profile_id: int, site_id: int) -> dict:
    """Держать ли анкету сверх смены прямо сейчас.

    Returns:
        dict: `{}` — отпускать (разговора нет, потолок вышел или продление
        выключено); иначе `{'uid': он, 'first': впервые ли держим, 'max_min': потолок}`.
    """
    quiet = int(await site_seconds(int(site_id), SCHEDULE_OVERTIME_QUIET) or 0)
    most = int(await site_seconds(int(site_id), SCHEDULE_OVERTIME_MAX) or 0)
    if most <= 0 or quiet <= 0:
        schedule_overtime_clear(profile_id)

        return {}

    conn = redis_conn_get()
    started = conn.hget(SCHEDULE_OVERTIME_KEY, str(int(profile_id)))
    started = int(started) if started else 0
    if started and time.time() - started >= most:
        schedule_overtime_clear(profile_id)

        return {}

    async with mysql_get_db_async() as db:
        # ⚠ Время **нашего приёма** (`received_at`): импорт панели кладёт в
        # `created_at` время сайта, и привезённое с опозданием выглядело бы старым.
        await db.execute(
            'SELECT sender_uid FROM message'
            " WHERE profile_id = %s AND direction = 'in'"
            '   AND COALESCE(received_at, created_at) >= NOW() - INTERVAL %s SECOND'
            ' ORDER BY id DESC LIMIT 1',
            (int(profile_id), int(quiet)))
        row = await db.fetchone()

    if not row:
        schedule_overtime_clear(profile_id)

        return {}

    if not started:
        conn.hset(SCHEDULE_OVERTIME_KEY, str(int(profile_id)), str(int(time.time())))

    return {'uid': str(row['sender_uid'] or ''), 'first': not started,
            'max_min': most // 60}
