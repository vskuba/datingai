"""Пропущенные чаты: страница панели «Missed Chats» — страховка круга чатов.

## ⚠⚠ Что сайт считает пропуском

Ladadate 30.11.2026 завела в панели страницу `missedchats`: сессия чата, где на
**первое** его сообщение девушка ответила позже ~40 секунд («After N s») или не
ответила вовсе («No reply»). Самое короткое опоздание в первом замере — 41 с.
Сессию открывает сайт сам, и граница сессий нам не видна: после нашего ответа
его следующая реплика нередко начинает **новую** сессию, и ответ, ушедший в
прежнюю, у новой не засчитан (Arnold → Diana, 30.11 06:48 — мы ответили через
82 с, а строка осталась «No reply»).

## ⚠ Чем мы закрываем пропуски — тремя слоями, и этот последний

1. Забор входящих чаще (`chat_check_every`): реплика доезжает к нам за секунды,
   а не за полминуты.
2. Быстрый ответ (`chat_quick_after`, у Ladadate 20 с — владелец 30.11.2026):
   агент не успел — уходит шаблон. ⚠ Отсчёт от нашего приёма (`received_at`),
   поэтому по часам сайта к сроку прибавляются забор и тики: 10 + 5 + 20 + 5 ≈
   40 с в худшем случае.
3. **Этот модуль** — заход круга чатов смотрит саму страницу пропусков. Строка
   «No reply», где последним говорил **он**, — это человек, которому мы так и не
   ответили: пара ложится в «обязательные ответы» (`chat_missed_pairs` →
   `answer._required`), идёт первой и без права судьи промолчать, а круг ответов
   будится сразу. Поздние («After») — уже отвеченные: их только считаем в ленту.

⚠ Пара, где последней сказала **она**, обязательной не становится, даже если
сайт пишет «No reply»: ответ уже ушёл (в соседнюю сессию), и «обязательный»
второй ответ был бы двумя репликами подряд.

⚠ Страница читается не чаще `CHAT_MISSED_EVERY_SEC`, своим слотом: забор
входящих ходит раз в несколько секунд, а пропуск по определению старше 40 с.
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from redis_.redis_ import redis_conn_get

from src.dating.feed import feed_write
from src.dating.panel_fetch import panel_fetch_html
from src.dating.round import round_slot_due, round_slot_mark
from src.dating.site_presence import site_presence
from src.dating.site.site_registry import site_registry_panel

# Как часто читать страницу пропусков у одного сайта.
CHAT_MISSED_EVERY_SEC = 60

# Слот «страницу этого сайта только что читали».
CHAT_MISSED_KEY = 'dating:chat:missed:site:{id}'

# Пары «без ответа» сайта: множество `её номер:его номер`. Живёт дольше захода
# (`CHAT_MISSED_PAIRS_TTL_SEC`), чтобы круг ответов, пришедший между заходами,
# видел их; каждый заход переписывает множество целиком.
CHAT_MISSED_PAIRS_KEY = 'dating:chat:missed:pairs:{id}'
CHAT_MISSED_PAIRS_TTL_SEC = 600


async def chat_missed_check(site_id: int) -> dict:
    """Прочитать страницу пропусков и отметить пары, которым мы не ответили.

    Returns:
        dict: `status` (`ok`/`skip`/`error`), `late` и `none` — сколько строк
        сегодня, `owed` — пар, которым ответ ещё должен уйти, `error`.

    ⚠ Ничего не бросает: это страховка, и её сбой не должен ронять забор чата.
    """
    try:
        presence = await site_presence(int(site_id))
        driver = site_registry_panel(presence)
        if not driver.MISSED_PATH:
            return {'status': 'skip'}

        if not round_slot_due(CHAT_MISSED_KEY, int(site_id), 'пропущенных чатов',
                              every=CHAT_MISSED_EVERY_SEC):
            return {'status': 'skip'}

        round_slot_mark(CHAT_MISSED_KEY, int(site_id), CHAT_MISSED_EVERY_SEC,
                        'пропущенных чатов')

        rows = driver.missed_rows(await panel_fetch_html(int(site_id),
                                                         driver.MISSED_PATH))
        owed = await _owed(int(site_id), [row for row in rows
                                          if row['reply'] == 'none'])
        _pairs_put(int(site_id), owed)
    except Exception as e:
        logger_info(f'[dating] пропущенные чаты сайта #{site_id} не прочитались: {e}')

        return {'status': 'error', 'error': str(e)}

    late = sum(1 for row in rows if row['reply'] == 'late')
    none = sum(1 for row in rows if row['reply'] == 'none')
    if owed:
        feed_write(int(site_id), 'warn',
                   f'Пропущенные чаты: без ответа {len(owed)} — отвечаем первыми')
        logger_info(f'[dating] пропущенные чаты сайта #{site_id}: должны ответ '
                    f'{sorted(owed)}')

    return {'status': 'ok', 'late': late, 'none': none, 'owed': len(owed)}


def chat_missed_pairs(site_id: int) -> set:
    """Пары «её номер на сайте, его номер», которым сайт засчитал «No reply»,
    а последним в нашей переписке остаётся он. Сбой Redis — пусто."""
    try:
        raw = redis_conn_get().smembers(CHAT_MISSED_PAIRS_KEY.format(id=int(site_id)))
    except Exception as e:
        logger_info(f'[dating] пары пропущенных чатов #{site_id} не прочитались: {e}')

        return set()

    pairs = set()
    for one in raw or ():
        text = one.decode() if isinstance(one, bytes) else str(one)
        girl, _, uid = text.partition(':')
        if girl and uid:
            pairs.add((girl, uid))

    return pairs


# ── Приватное ────────────────────────────────────────────────────────────────


async def _owed(site_id: int, rows: list) -> set:
    """Из строк «No reply» — пары, где последнее слово в нашей переписке **его**.

    ⚠ Быстрая строка (`quick`) ответом не считается — то же правило «последней
    реплики», что у круга ответов. Отражение нашей реплики из панели — исходящее,
    и «последнее слово наше» оно говорит верно.
    """
    owed = set()
    for row in rows:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT m.direction FROM message m'
                '  JOIN profile p ON p.id = m.profile_id'
                ' WHERE p.site_id = %s AND p.profile_id = %s AND m.sender_uid = %s'
                "   AND m.source <> 'quick'"
                ' ORDER BY m.created_at DESC, m.id DESC LIMIT 1',
                (site_id, row['girl'], row['uid']))
            last = await db.fetchone()

        if last and last.get('direction') == 'in':
            owed.add((str(row['girl']), str(row['uid'])))

    return owed


def _pairs_put(site_id: int, owed: set) -> None:
    """Переписать множество должных пар сайта целиком."""
    key = CHAT_MISSED_PAIRS_KEY.format(id=int(site_id))
    conn = redis_conn_get()
    conn.delete(key)
    if owed:
        conn.sadd(key, *[f'{girl}:{uid}' for girl, uid in sorted(owed)])
        conn.expire(key, CHAT_MISSED_PAIRS_TTL_SEC)
