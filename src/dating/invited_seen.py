"""Приглашение, чей текст уже лежит в журнале сайта, — доставлено.

## ⚠⚠⚠ Зачем

Реплика, ушедшая приглашением, ждёт решения: открыт чат — доставлена, закрыт —
«не прочитали». Но к минуте проверки разговор мог **состояться и закончиться**:
чата уже нет, а текст стоит в расшифровке сессии. 26.12.2026, анкета 76 ↔ Tim
133932: ответ ушёл в 07:43:55, лёг в журнал сайта, а через десять минут получил
«приглашение не приняли — реплику не прочитали». Обмен у соседа остался
недоставленным, а копия в переписке выглядела словами оператора.

⚠ Журнал сайта — доказательство: непринятые приглашения импорт не читает вовсе
(фильтры сессий `1`/`2`, `site_import_step2love.py`).

⚠⚠ Спрашиваем **сразу**, не дожидаясь срока приглашения: через десять минут
`chat_history_said` доложил бы копию соседу словами оператора.
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.chat_intention import chat_intention_delivered
from src.dating.message_twin import MESSAGE_TWIN_WINDOW_OUT, message_twin_same
from src.rhapsody.rhapsody_api import rhapsody_api_chat_delivered

# Пулы, чьи реплики уходят приглашением. Имя уезжает в SQL текстом.
INVITED_SEEN_TABLES = ('chat_reply', 'chat_initiative')


async def invited_seen(table: str, card: dict) -> bool:
    """Есть ли текст приглашения в журнале сайта; есть — отмечает доставку.

    ⚠⚠ Отметку строки пула ставит вызывающий: у пулов она своя. Здесь — общее:
    копия помечается репликой агента, соседу уходит «доставлено».

    ⚠⚠ Копию, о которой соседу **уже доложили** (`history_at`), вторым докладом
    не удваиваем: реплика у него есть, пусть и словами оператора.

    Args:
        table: пул — один из `INVITED_SEEN_TABLES`.
        card: строка пула со статусом `invited`.

    Returns:
        bool: реплика в журнале. ⚠ Сбой запроса — `False`: решат прежние правила.
    """
    if table not in INVITED_SEEN_TABLES:
        raise ValueError(f'не пул приглашений: {table}')

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT m.id, m.history_at'
                f'  FROM {table} r'
                '  JOIN message m ON m.profile_id = r.profile_id'
                '   AND m.sender_uid = r.uid'
                " WHERE r.id = %s AND m.direction = 'out' AND m.source = 'panel'"
                '   AND m.created_at >= r.sent_at - INTERVAL %s SECOND'
                f"   AND {message_twin_same('r.body', 'm.text')}"
                ' ORDER BY m.id LIMIT 1',
                (int(card['id']), MESSAGE_TWIN_WINDOW_OUT))
            row = await db.fetchone()
            if not row:
                return False

            await db.execute(
                'UPDATE message SET by_agent = 1,'
                '  history_at = COALESCE(history_at, NOW()) WHERE id = %s',
                (int(row['id']),))
            await db.connection.commit()
    except Exception as e:
        logger_info(f'[dating] журнал сайта о приглашении не спросился: {e}')

        return False

    said = int(card.get('talk_message_id') or 0)
    if not row['history_at']:
        await rhapsody_api_chat_delivered(said)
    await chat_intention_delivered(said)

    return True
