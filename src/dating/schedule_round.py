"""Круг расписания: воркер водит анкету по сменам.

Раз в минуту смотрит, кому пора быть в сети, и приводит состояние к расписанию:
смена началась — вход сценарием (после него держатель поднимет сокет сам), смена
кончилась — выход, и сокет отпускается.

## ⚠ Сокет не поднимается и не гасится напрямую

Вход сценарием заканчивается тем, что браузер подсматривает адрес чат-сокета и
кладёт его в анкету; держатель подхватывает адрес в течение минуты. Выход гасит
адрес — держатель следующим кругом отпускает соединение.

Дёргать сокет отдельно значило бы получить соединение по мёртвой сессии или живую
сессию без соединения. Поэтому круг управляет **входом**, а сокет — следствие.

Исключение одно, и оно про немедленность: **расписание выключили, пока сокет
жив** — тогда рвём сразу, не дожидаясь конца смены. Человек снял галочку, чтобы
анкета перестала работать сейчас, а не через сорок минут.

## Почему вход не мгновенный

Сценарий входа — минуты живого браузера. Смена, начавшаяся в 07:00, застанет анкету
в сети к 07:01–07:02. Это приемлемо: расписание про часы, а не про минуты.

⚠ **Входы идут по одному.** Каждый открывает вкладку Chromium у соседа, и десяток
разом уронил бы его пул. Тот же порядок, что у круга восстановления входов.
"""


from datetime_.datetime_ import datetime_offset_hours
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.log import log_write
from datetime_.datetime_ import datetime_day_minutes
from src.dating.pool import pool_drop
from src.dating.schedule import schedule_now
from src.dating.schedule_overtime import (schedule_overtime_clear,
                                          schedule_overtime_hold)

# Как часто круг просыпается. Минута: смены заданы с точностью до четверти часа, и
# чаще смотреть нечего — а реже значило бы входить с опозданием до пяти минут.
SCHEDULE_ROUND_TICK_SEC = 60


async def schedule_round_run(offset_hours: int = 0) -> dict:
    """Один круг: привести состояние анкет к расписанию.

    Args:
        offset_hours: часовое смещение панели (настройка `timezone`). Расписание
            задано местным временем, а сервер живёт по UTC.

    Returns:
        dict: `checked`, `entered`, `left`, `dropped` — сколько проверено, вошло,
        вышло и сколько сокетов оборвано из-за снятой галочки.
    """
    rows = await _rows()
    minutes = datetime_day_minutes(offset_hours)

    entered = left = dropped = 0

    for row in rows:
        profile_id = int(row['id'])
        online = str(row['status'] or '') == 'online'
        has_socket = bool(str(row['ws_url'] or '').strip())
        # ⚠ **Живая сессия — тоже «есть что отпускать».** Присутствие держится на
        # `storage_state`, а не на статусе и не на сокете: пока он лежит, анкета
        # остаётся вошедшей на сайте. Прежде конец смены смотрел только на статус
        # и сокет — и у анкеты, чей статус сбился в `error`, выход не срабатывал
        # вовсе: сессия оставалась жить, а точка в панели не гасла.
        has_state = bool(row.get('storage_state'))

        # ⚠ **Выключенную анкету круг отпускает**, даже если расписание включено:
        # «не ведём» значит не ведём совсем (`dating.md`, §5.11).
        if not bool(row['enabled']):
            if has_socket or online or has_state:
                if await _leave(profile_id, 'анкета выключена'):
                    dropped += 1

            continue

        on_shift = schedule_now(row['schedule'], minutes)

        if on_shift:
            schedule_overtime_clear(profile_id)

        if on_shift and not online:
            if await _enter(row):
                entered += 1

            continue

        if not on_shift and (online or has_socket or has_state):
            # ⚠⚠ Живой разговор держит анкету сверх смены (`schedule_overtime.py`):
            # выход посреди переписки — молчание на полуслове и «No reply» в
            # Missed Chats (Elena ↔ Salvador, 11.12.2026). Сбой проверки не
            # держит: смена кончилась, и расписание главнее.
            if online and await _overtime(row):
                continue

            if await _leave(profile_id, 'смена кончилась'):
                left += 1

    if entered or left or dropped:
        logger_info(f'[dating] круг расписания: вошло {entered}, вышло {left}, '
                    f'оборвано {dropped}')

    return {'checked': len(rows), 'entered': entered, 'left': left, 'dropped': dropped}


async def schedule_round_drop(profile_id: int) -> bool:
    """Отпускает анкету сейчас же: гасит адрес сокета и вход.

    Зовётся ручкой, когда человек снял галочку расписания. ⚠ **Именно ручкой, а не
    кругом**: только она знает, что переход случился. Круг видит лишь текущее
    состояние, и отпуская всё без галочки, он сбрасывал бы ручные входы — так и
    вышло на живой базе, семь анкет.

    Returns:
        bool: было ли что отпускать. `False` — анкета и так не в сети, и говорить
        человеку «сокет снят» было бы неправдой.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute("SELECT status, ws_url FROM profile WHERE id = %s",
                             (int(profile_id),))
            row = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] состояние #{profile_id} не прочиталось: {e}')

        return False

    if not row:
        return False

    held = str(row['status'] or '') == 'online' or bool(str(row['ws_url'] or '').strip())
    if not held:
        return False

    return await _state_clear(int(profile_id))


# ── Приватное ────────────────────────────────────────────────────────────────

async def _overtime(row: dict) -> bool:
    """Держать ли анкету сверх смены: идёт разговор и потолок не вышел."""
    profile_id = int(row['id'])
    try:
        hold = await schedule_overtime_hold(profile_id, int(row.get('site_id') or 0))
    except Exception as e:
        logger_info(f'[dating] сверхурочные #{profile_id} не спросились: {e}')

        return False

    if hold and hold['first']:
        await log_write(profile_id, 'info',
                        f"Расписание: смена кончилась, но идёт разговор с {hold['uid']} — "
                        f"держу в сети, пока он пишет (не дольше {hold['max_min']} мин), "
                        f"новых разговоров не начинаю")

    return bool(hold)


async def _rows() -> list[dict]:
    """Анкеты, которые круг ведёт или обязан отпустить.

    ⚠ **Только с включённым расписанием**, и это исправление настоящей ошибки.
    Сперва круг брал всех, у кого жив сокет, — чтобы «выключенное расписание рвало
    соединение сразу». Получилось, что **ручной вход становится невозможен**:
    нажали «Войти», через минуту круг вышел, потому что галочки нет. Проверено на
    живой базе — круг сбросил вход у семи анкет, залогиненных руками.

    Обрыв при снятии галочки делает теперь **ручка** `PUT /{id}/schedule-on`: она
    знает, что переход случился, и рвёт мгновенно, а не через минуту. Круг же
    отвечает ровно за то, что ему поручили, — за анкеты с включённым расписанием.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                # ⚠ `site_id` и счётчик неудач берём здесь же: вход по расписанию
                # спрашивает дверь (`login_retry_allowed`) **до** записи в журнал,
                # а ей нужна и настройка сайта, и череда отказов.
                'SELECT id, login, site_id, schedule, schedule_on, enabled, status,'
                '       ws_url, login_fail_tries, login_fail_at,'
                '       storage_state IS NOT NULL AS storage_state'
                '  FROM profile WHERE schedule_on = 1 ORDER BY id')
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] анкеты для круга расписания не спросились: {e}')

        return []

    return [dict(row) for row in rows or []]


async def _enter(profile: dict) -> bool:
    """Вход по расписанию. Не бросает: один сорванный вход не должен лишать
    остальных.

    ⚠⚠ **Сперва спрашиваем дверь, потом обещаем.** Строка «смена началась, вхожу»
    писалась раньше проверки, и при запрете за ней не следовало ничего: журнал
    обещал вход каждую смену, а его не было. Живой случай — анкета #40 (Ladadate),
    30.09: потолок неудач исчерпан, автомат к сайту не ходил сутки, а в журнале
    стояло только «вхожу».

    Проверка двойная (внутри `login_run` она своя), и это не расточительность:
    её ответ нужен **до** записи, а между нашим вопросом и дверью может лечь
    неудача соседней попытки — потому ветка `DatingLoginHeld` ниже и остаётся.
    """
    from src.dating.login import DatingLoginError, login_run
    from src.dating.login_retry import DatingLoginHeld, login_retry_allowed

    profile_id = int(profile['id'])

    allowed, why = await login_retry_allowed(profile)
    if not allowed:
        # ⚠ Строку пишем, а не молчим: повтор не копится, потому что `log_write`
        # схлопывает одинаковые подряд — в ленте останется одна запись со временем
        # последней проверки. Тем же приёмом и по той же причине метит свои анкеты
        # круг восстановления (`revive_db_site_missing`).
        await log_write(profile_id, 'info', f'Расписание: смена идёт, но {why}')

        return False

    try:
        await log_write(profile_id, 'info', 'Расписание: смена началась, вхожу')
        result = await login_run(profile_id)
    except DatingLoginHeld as e:
        # ⚠⚠ **Пауза — не отказ, и здесь журнал о ней молчит.** Это гонка, а не
        # обычный путь: запрет мы уже спросили выше и он нас пропустил, значит
        # между вопросом и дверью успела лечь чужая неудача. Писать вторую строку
        # об одном и том же незачем — про запрет уже сказано там, где он виден.
        #
        # Именно этот круг и долбил сайт: он входил прямым вызовом, мимо лестницы
        # автовосстановления, — девять входов за четырнадцать минут. Теперь
        # правило стоит у самой двери (`login_retry.py`).
        logger_info(f'[dating] расписание, вход #{profile_id} отложен: {e}')

        return False
    except DatingLoginError as e:
        await log_write(profile_id, 'fail', f'Расписание: войти не вышло — {e}')

        return False
    except Exception as e:
        logger_info(f'[dating] расписание, вход #{profile_id}: {e}')

        return False

    if str(result.get('status')) == 'error':
        await log_write(profile_id, 'fail',
                               f"Расписание: войти не вышло — {result.get('error')}")

        return False

    return True


async def _leave(profile_id: int, why: str) -> bool:
    """Выход по расписанию: гасим адрес сокета и снимаем вход.

    ⚠ **Полного отключения (`disconnect_run`) здесь нет намеренно.** Оно
    требует собранного контекста — сессий у соседа, сценария выхода, — и собирает
    его роутер: в воркере FastAPI нет вовсе. Тащить сборку сюда значило бы завести
    вторую копию того, что уже расходилось однажды.

    Здесь достаточно нашей половины: гасим `ws_url` и `storage_state`. Держатель
    отпускает соединение по пустому адресу следующим кругом — это и делает выход
    немедленным.

    ⚠ **Сессия у соседа остаётся жить** до своего срока. Это приемлемо: она сама
    закроется, а следующий вход её и так выбросит (сайт держит одну на анкету).
    Разница в цене: вкладка у соседа стоит памяти, но не действий на сайте, — а
    висящий сокет означал бы, что анкета «в сети» вне смены, то есть ровно то, от
    чего расписание и уводит.
    """
    await log_write(profile_id, 'info', f'Расписание: {why}, выхожу')

    return await _state_clear(profile_id)


async def _state_clear(profile_id: int) -> bool:
    """Гасит адрес сокета и вход. Держатель отпустит соединение следующим кругом.

    `status` ставим `offline` сразу: иначе круг увидел бы анкету «в сети» и вышел
    из неё второй раз через минуту.

    ⚠⚠ У сайта, где «в сети» держит кнопка панели (Luxee), выход — это ещё и
    «Set offline» там (`panel_presence_leave`): нашего столбца мало, девушка
    горела бы в панели до утра. Здесь, а не в `_leave`, потому что сюда же
    приходят снятая галочка и выключенная анкета. Не бросает: недошедшее
    нажатие выправит сверка круга панели.
    """
    from src.dating.panel_presence import panel_presence_leave

    # ⚠ Придержка сверх смены снимается на **любом** выходе — и по снятой
    # галочке тоже: забытая, она молча отнимала бы новые разговоры у анкеты,
    # вошедшей потом руками (`schedule_overtime_sql`).
    schedule_overtime_clear(int(profile_id))
    await panel_presence_leave(int(profile_id))

    try:
        async with mysql_get_db_async() as db:
            await db.execute("UPDATE profile SET ws_url = '', storage_state = NULL, "
                             "       status = 'offline' WHERE id = %s",
                             (int(profile_id),))
            await db.connection.commit()
    except Exception as e:
        logger_info(f'[dating] выход по расписанию #{profile_id} не записался: {e}')

        return False

    # ⚠ Черновики уходят вместе с анкетой. Потолок пула — **на сайт**, и письма,
    # которые не могут уйти (отправка ждёт анкету в сети), занимали бы его до её
    # следующей смены: сайт молчал бы целиком, хотя в сети есть кому писать
    # (`pool.py`).
    await pool_drop(profile_id, 'смена кончилась')

    return True
