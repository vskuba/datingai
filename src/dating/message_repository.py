"""Таблица `message`: **единственное место, где в неё пишут**.

Двадцать записей стояли в тринадцати файлах, и условие «его неотвеченные входящие»
было написано в шести из них. Новая отметка или колонка требовала обойти всех
глазами, а забытый файл молчал.

⚠⚠ Соединение и сделка — у **вызывающего**: функции берут курсор `db` и ничего не
подтверждают. Так перенос инвайтов и слова собеседника ложатся одной сделкой
(`chat._message_save`), а импорт — пачкой.

⚠ Здесь только «как записать». Когда и зачем метить, что делать при сбое, что
говорить в журнал — решает тот, кто зовёт.

⚠ Чтение сюда переезжает короткими повторяющимися вопросами; выборки страниц и
отборы кругов остаются у своих занятий — каждая из них и есть это занятие.
"""

import json

from src.dating.message_twin import message_twin_absent, message_twin_absent_args

# Колонки, которые вправе назвать кладущий. Имя уходит в текст запроса, поэтому
# списком, а не «что прислали».
MESSAGE_COLUMNS = ('profile_id', 'sender_uid', 'sender_name', 'text', 'message_uid',
                   'direction', 'is_answered', 'is_read', 'source', 'by_agent',
                   'media', 'created_at')

# Его реплики этой анкете, на которые ещё не ответили.
_HIS_OPEN = ("profile_id = %s AND sender_uid = %s"
             " AND direction = 'in' AND is_answered = 0")


# --- Кладём ---------------------------------------------------------------------

async def message_add(db, **row) -> bool:
    """Кладёт одну реплику; повтор того же `message_uid` молча пропускается.

    Не названная колонка берёт умолчание таблицы (`direction = 'in'`, время — сейчас).

    Returns:
        bool: легла новая строка.
    """
    unknown = [name for name in row if name not in MESSAGE_COLUMNS]
    if unknown:
        raise ValueError(f'нет такой колонки у реплики: {", ".join(unknown)}')

    if 'media' in row:
        row['media'] = json.dumps(row['media']) if row['media'] else None

    await db.execute(
        f"INSERT IGNORE INTO message ({', '.join(row)})"
        f" VALUES ({', '.join(['%s'] * len(row))})",
        tuple(row.values()))

    return bool(db.rowcount)


async def message_add_panel(db, row: dict, sent_at: str) -> bool:
    """Кладёт реплику из журнала панели, если у неё нет близнеца от нашей отправки.

    ⚠⚠ Проверка стоит **внутри вставки**, а не отдельным запросом: между ними
    успевает пройти другой заход импорта, и дубль появился бы ровно в ту щель,
    которую мы закрываем. `INSERT IGNORE` ловит другой случай — **свой** повтор,
    тот же номер панели из пересекающихся диапазонов.

    ⚠ Значения условия собирает **само правило**: текст уходит в него несколько
    раз, и счёт глазами сдвигался бы молча при первой же правке. Направление туда
    не идёт — от него зависит сам допуск, и оно вшито в текст запроса.

    ⚠ Не разобралось время — ставим время импорта: потерять сообщение из-за
    неожиданного формата даты хуже, чем показать его не тем часом.
    """
    await db.execute(
        'INSERT IGNORE INTO message'
        ' (profile_id, sender_uid, sender_name, text, message_uid, direction,'
        '  is_read, source, created_at, media)'
        " SELECT %s, %s, %s, %s, %s, %s, 1, 'panel',"
        " COALESCE(NULLIF(%s, ''), NOW()), %s"
        ' FROM DUAL WHERE 1 = 1'
        + message_twin_absent(row['direction']),
        (row['profile_id'], row['sender_uid'], row['sender_name'], row['text'],
         row['message_uid'], row['direction'], sent_at,
         json.dumps(row['media']) if row.get('media') else None)
        + message_twin_absent_args(row['profile_id'], row['sender_uid'],
                                   row['text'], sent_at))

    return bool(db.rowcount)


async def message_add_page(db, profile_id: int, uid: str, name: str, text: str,
                           message_uid: str, direction: str, answered: bool) -> bool:
    """Кладёт реплику, прочитанную со страницы чата; у знакомой правит «отвечено»."""
    await db.execute(
        'INSERT INTO message'
        ' (profile_id, sender_uid, sender_name, text, message_uid, direction, is_answered)'
        ' VALUES (%s, %s, %s, %s, %s, %s, %s)'
        ' ON DUPLICATE KEY UPDATE is_answered = VALUES(is_answered)',
        (profile_id, uid, name, text, message_uid, direction, int(answered)))

    # `rowcount` у обновления равен 2, у вставки — 1: считаем только новое.
    return db.rowcount == 1


async def message_drop_said(db, profile_id: int, uid: str, text: str, at,
                            window_sec: int) -> int:
    """Убирает нашу реплику по паре, **тексту** и окну времени — нужны все три."""
    await db.execute(
        'DELETE FROM message'
        ' WHERE profile_id = %s AND sender_uid = %s'
        "   AND direction = 'out' AND text = %s"
        '   AND created_at BETWEEN %s - INTERVAL %s SECOND'
        '                      AND %s + INTERVAL %s SECOND',
        (profile_id, uid, text, at, window_sec, at, window_sec))

    return int(db.rowcount or 0)


# --- Отвечено, молчим, спрашивали -----------------------------------------------

async def message_mark_answered(db, profile_id: int, uid: str, upto: int = 0) -> None:
    """Его входящие отвечены: все либо только то, что агент видел (`upto`).

    ⚠⚠⚠ С границей закрывается повод (по номеру) и всё строго старше его по времени
    сайта; пришедшее, пока сочиняли, остаётся открытым.
    """
    if not upto:
        await db.execute(f'UPDATE message SET is_answered = 1 WHERE {_HIS_OPEN}',
                         (profile_id, uid))

        return

    await db.execute('SELECT created_at FROM message WHERE id = %s', (upto,))
    at = ((await db.fetchone()) or {}).get('created_at')
    await db.execute(f'UPDATE message SET is_answered = 1 WHERE {_HIS_OPEN}'
                     ' AND (id <= %s OR created_at < %s)',
                     (profile_id, uid, upto, at))


async def message_mark_silent(db, profile_id: int, uid: str) -> None:
    """Агент решил промолчать: его открытые реплики больше не повод."""
    await db.execute(f'UPDATE message SET answer_silent_at = NOW() WHERE {_HIS_OPEN}'
                     ' AND answer_silent_at IS NULL', (profile_id, uid))


async def message_mark_tried(db, profile_id: int, uid: str) -> None:
    """Про его открытые реплики агента уже спрашивали."""
    await db.execute(f'UPDATE message SET answer_tried_at = NOW() WHERE {_HIS_OPEN}',
                     (profile_id, uid))


async def message_mark_tried_one(db, message_id: int) -> None:
    """То же про одну реплику по номеру — в том числе **нашу**."""
    await db.execute('UPDATE message SET answer_tried_at = NOW() WHERE id = %s',
                     (message_id,))


async def message_lift_tried(db, profile_id: int, uid: str, message_id: int) -> None:
    """Снимает отметку попытки с повода и с его открытых реплик: спросить снова."""
    await db.execute('UPDATE message SET answer_tried_at = NULL'
                     f' WHERE id = %s OR ({_HIS_OPEN})',
                     (message_id, profile_id, uid))


async def message_lift_tried_fresh(db, within_sec: int) -> int:
    """Снимает у **всех** отметки попытки моложе срока; решённое молчание не трогает."""
    await db.execute(
        'UPDATE message SET answer_tried_at = NULL'
        " WHERE direction = 'in' AND is_answered = 0"
        '   AND answer_silent_at IS NULL'
        '   AND answer_tried_at > NOW() - INTERVAL %s SECOND', (within_sec,))

    return int(db.rowcount or 0)


async def message_lift_late(db, profile_id: int, uid: str, upto: int) -> int:
    """Ставит его реплики новее `upto` сразу за наш ответ — иначе пара выглядит отвеченной."""
    await db.execute('UPDATE message SET created_at = NOW() + INTERVAL 1 SECOND'
                     f' WHERE {_HIS_OPEN} AND answer_silent_at IS NULL AND id > %s',
                     (profile_id, uid, upto))

    return int(db.rowcount or 0)


# --- Прочитано, доложено соседу, чья реплика, снимок -----------------------------

async def message_mark_read(db, profile_id: int, uid: str | None = None) -> int:
    """Входящие прочитаны: одного разговора либо, без `uid`, всей анкеты.

    ⚠ «Без `uid`» — это `None`: пустая строка значит «пара без номера», и метить по
    ней всю анкету нельзя.
    """
    pair = '' if uid is None else ' AND sender_uid = %s'
    await db.execute('UPDATE message SET is_read = 1 WHERE profile_id = %s'
                     f"{pair} AND direction = 'in' AND is_read = 0",
                     (profile_id,) if uid is None else (profile_id, uid))

    return int(db.rowcount or 0)


async def message_mark_told(db, message_id: int) -> None:
    """Реплика доложена соседу в историю агента."""
    await db.execute('UPDATE message SET history_at = NOW()'
                     ' WHERE id = %s AND history_at IS NULL', (message_id,))


async def message_mark_told_uid(db, profile_id: int, message_uid: str) -> None:
    """То же по номеру реплики на сайте — когда нашего номера на руках нет."""
    await db.execute('UPDATE message SET history_at = NOW()'
                     ' WHERE profile_id = %s AND message_uid = %s'
                     '   AND history_at IS NULL', (profile_id, message_uid))


async def message_mark_agent(db, message_id: int) -> None:
    """Строка из панели оказалась репликой агента — и соседу она уже известна."""
    await db.execute('UPDATE message SET by_agent = 1,'
                     '  history_at = COALESCE(history_at, NOW()) WHERE id = %s',
                     (message_id,))


async def message_media_save(db, message_id: int, items: list) -> None:
    """Снимки реплики вместе с их описанием."""
    await db.execute('UPDATE message SET media = %s WHERE id = %s',
                     (json.dumps(items, ensure_ascii=False), message_id))


# --- Короткие вопросы о паре ----------------------------------------------------

async def message_heard(db, profile_id: int, uid: str, within_sec: int = 0) -> bool:
    """Писал ли он этой анкете: вообще либо за последние `within_sec` секунд.

    ⚠ Свежесть — по **нашей** минуте приёма (`received_at`): в `created_at` у
    привезённого из панели время сайта.
    """
    fresh = ' AND received_at >= NOW() - INTERVAL %s SECOND' if within_sec else ''
    await db.execute(
        "SELECT 1 FROM message WHERE profile_id = %s AND sender_uid = %s"
        f" AND direction = 'in'{fresh} LIMIT 1",
        (profile_id, uid, within_sec) if within_sec else (profile_id, uid))

    return bool(await db.fetchone())


async def message_heard_count(db, profile_id: int, uid: str, since=None) -> int:
    """Сколько реплик он написал: всего либо позже `since`."""
    await db.execute(
        'SELECT COUNT(*) AS n FROM message WHERE profile_id = %s AND sender_uid = %s'
        " AND direction = 'in' AND (%s IS NULL OR created_at > %s)",
        (profile_id, uid, since, since))

    return int(((await db.fetchone()) or {}).get('n') or 0)


async def message_heard_last(db, profile_id: int, uid: str) -> dict:
    """Его последняя реплика: `at` — когда, `ago` — сколько секунд назад; молчал — `None`."""
    await db.execute(
        'SELECT MAX(created_at) AS at,'
        '       TIMESTAMPDIFF(SECOND, MAX(created_at), NOW()) AS ago'
        '  FROM message WHERE profile_id = %s AND sender_uid = %s'
        "   AND direction = 'in'", (profile_id, uid))

    return (await db.fetchone()) or {'at': None, 'ago': None}


async def message_quick_went(db, profile_id: int, uid: str, since=None,
                             within_sec: int = 0) -> bool:
    """Уходила ли паре быстрая строка: с минуты `since` либо за `within_sec` секунд."""
    when, arg = (('created_at > NOW() - INTERVAL %s SECOND', within_sec) if within_sec
                 else ('created_at >= %s', since or '1970-01-01'))
    await db.execute(
        'SELECT 1 FROM message WHERE profile_id = %s AND sender_uid = %s'
        f" AND source = 'quick' AND direction = 'out' AND {when} LIMIT 1",
        (profile_id, uid, arg))

    return bool(await db.fetchone())


async def message_quick_texts(db, profile_id: int, uid: str, limit: int) -> list[str]:
    """Последние быстрые строки пары, свежие первыми."""
    await db.execute(
        'SELECT text FROM message WHERE profile_id = %s AND sender_uid = %s'
        " AND source = 'quick' ORDER BY id DESC LIMIT %s", (profile_id, uid, limit))

    return [str(row.get('text') or '') for row in await db.fetchall() or []]


async def message_one(db, message_id: int) -> dict:
    """Реплика по нашему номеру: текст и снимки. Нет такой — пустой словарь."""
    await db.execute('SELECT text, media FROM message WHERE id = %s', (message_id,))

    return (await db.fetchone()) or {}


async def message_name(db, profile_id: int, uid: str) -> str:
    """Имя собеседника из переписки — когда карточки нет. Обычно пусто."""
    await db.execute(
        'SELECT MAX(sender_name) AS name FROM message'
        " WHERE profile_id = %s AND sender_uid = %s AND sender_name <> ''",
        (profile_id, uid))

    return str(((await db.fetchone()) or {}).get('name') or '')
