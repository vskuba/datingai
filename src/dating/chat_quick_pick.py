"""Быстрый ответ к месту: агент опаздывает — паузу закрывает строка из пула, выбранная под переписку.

## ⚠⚠ Зачем

LadaDate считает чат пропущенным, если на его реплику девушка ответила позже
~40 секунд по часам сайта (страница «Missed Chats», `chat_missed.py`). Агент
отвечает за 15–40 секунд, и часть ответов не успевает. Прежний быстрый ответ —
случайный шаблон («one sec, I'm with you») — закрывал срок, но читался
невпопад, а в каждом разговоре давал кашу «шаблон, потом ответ» (владелец
01.12.2026: «быстрый ответ — это не вариант»).

Теперь строку **выбирает агент**: пул в `chat_quick` (сотни нейтральных строк),
из него ~10 случайных нужного **вида** уходят тем же `dating_talk` веткой
«быстрый ответ» (`answer.answer_quick_choose`) — с историей переписки и одним
вопросом «какая подходит», ответ одним токеном. Не подходит ни одна — не шлём:
строка невпопад хуже опоздания.

## ⚠ Вид строки — начало или продолжение

`start` — приветствие, `continue` — нейтральная поддержка разговора. Решает
**его** тишина до этой реплики: прошлой его реплики не было дольше
`CHAT_QUICK_START_GAP_SEC` (15 минут) — это начало, иначе продолжение
(правило владельца 01.12.2026). «hi there» посреди разговора и «mm, give me a
sec» первой репликой одинаково выдают шаблон.

## ⚠ Когда — решает круг быстрого ответа, а не этот модуль

Только если агент опаздывает: срок `chat_quick_after` меряется **по часам
сайта** от его реплики (`chat_quick._waiting_pairs`), и ответа агента к нему
ещё нет. Обычно уходит один ответ агента, а быстрый закрывает только опоздания.
"""

import random

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.agent import agent_id
from src.dating.answer import answer_quick_choose

# Сколько кандидатов уходит агенту за раз. Больше — дольше читает и чаще путает
# номера; меньше — чаще «ни один не подошёл».
CHAT_QUICK_PICK_COUNT = 10

# Его тишина до этой реплики, после которой она считается началом разговора.
CHAT_QUICK_START_GAP_SEC = 900

# Виды строк пула. ⚠ Те же слова, что в столбце `chat_quick.kind`.
CHAT_QUICK_KIND_START = 'start'
CHAT_QUICK_KIND_CONTINUE = 'continue'


async def chat_quick_pick(row: dict, presence: dict, templates: list) -> str:
    """Строка пула, подходящая к его реплике, — или пусто: не слать ничего.

    Args:
        row: строка `_waiting_pairs` — анкета (`p.*`) и его реплика
            (`message_id`, `sender_uid`, `trigger_at`).
        presence: описание сайта.
        templates: пул сайта (`chat_quick_list`) — `body`, `kind`.

    Returns:
        str: текст или '' (не подошла ни одна, агента нет, сбой).
    """
    uid = str(row['sender_uid'])
    kind = await _kind(int(row['id']), uid, int(row['message_id']))
    last = await _last_quick(int(row['id']), uid)

    pool = [str(one['body']) for one in templates
            if str(one.get('kind') or CHAT_QUICK_KIND_CONTINUE) == kind
            and str(one['body']).strip() != last]
    if not pool:
        return ''

    options = random.sample(pool, min(CHAT_QUICK_PICK_COUNT, len(pool)))
    agent = await _agent(row)
    if not agent:
        return ''

    number = await answer_quick_choose(row, presence, agent, uid,
                                       await _his_text(int(row['message_id'])),
                                       options)
    if not number:
        logger_info(f"[dating] быстрый ответ #{row['message_id']}: "
                    f'агент не выбрал ни одного из {len(options)} ({kind})')

        return ''

    return options[number - 1]


# ── Приватное ────────────────────────────────────────────────────────────────


async def _kind(profile_id: int, uid: str, message_id: int) -> str:
    """Начало или продолжение: была ли его реплика за 15 минут до этой."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT 1 FROM message p'
            '  JOIN message m ON m.id = %s'
            ' WHERE p.profile_id = %s AND p.sender_uid = %s'
            "   AND p.direction = 'in' AND p.id <> m.id"
            '   AND p.created_at <= m.created_at'
            '   AND p.created_at >= m.created_at - INTERVAL %s SECOND'
            ' LIMIT 1',
            (int(message_id), int(profile_id), str(uid), CHAT_QUICK_START_GAP_SEC))
        found = await db.fetchone()

    return CHAT_QUICK_KIND_CONTINUE if found else CHAT_QUICK_KIND_START


async def _last_quick(profile_id: int, uid: str) -> str:
    """Текст прошлого быстрого ответа этой паре — его не повторяем. Сбой — ''."""
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT text FROM message'
                " WHERE profile_id = %s AND sender_uid = %s AND source = 'quick'"
                ' ORDER BY id DESC LIMIT 1', (int(profile_id), str(uid)))
            row = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] прошлый быстрый ответ {profile_id} → {uid} не спросился: {e}')

        return ''

    return str((row or {}).get('text') or '').strip()


async def _his_text(message_id: int) -> str:
    """Его реплика, на которую закрываем паузу."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT text FROM message WHERE id = %s', (int(message_id),))
        row = await db.fetchone()

    return str((row or {}).get('text') or '')


async def _agent(profile: dict) -> int:
    """Агент анкеты — тот же, что отвечает в чате. Нет — 0."""
    import json

    card = profile.get('profile')
    if isinstance(card, str):
        try:
            card = json.loads(card or '{}')
        except ValueError:
            card = {}

    try:
        return int(await agent_id(profile, card or {}) or 0)
    except Exception as e:
        logger_info(f"[dating] агент анкеты #{profile.get('id')} для быстрого ответа: {e}")

        return 0
