"""Быстрый ответ: чем закрыть паузу, пока агент сочиняет.

## ⚠⚠ Зачем занятие существует

Собеседник написал — и видит пустой чат, пока судья решает, отвечать ли, а LLM
пишет ответ: минута-две для живого разговора — вечность. Живая девушка на такую
паузу отвечает хотя бы «hi»; наше молчание собеседник читает как безразличие, и
часть разговоров умирает в этой паузе, не дожив до ответа.

Через `chat_quick_after` секунд тишины (настройка сайта, ноль — выключено) круг
`chat_quick_round.py` шлёт **случайный шаблон** из `chat_quick` — смайлик,
«hi», что угодно одной строкой. Случайный: одна и та же «привет» в тридцатый раз
выдаёт робота, разброс — нет.

⚠⚠ Тишина меряется по **нам**: отсчёт идёт от `message.received_at`, от минуты,
когда реплика легла к нам. По `created_at` он значил бы «сколько с той минуты,
как её написал сайт», а это разные вещи: импорт истории (`chat_panel.py`)
привозит реплики панели с её временем, и вчерашняя реплика, у нас оказавшаяся
сегодня, получила бы право на «hi» в уже умерший разговор. Время сайта при этом
не выброшено — по нему идут отсечка свежести (`QUICK_FRESH_SEC`) и повод для
сайта (`since` в отправке): там ждут именно его время, а не нашу минуту.

## ⚠⚠ Быстрый — НЕ ответ, и это главное правило занятия

Настоящий ответ агента пауза **не отменяет**: реплика в диалоге появится, а
неотвеченное входящее останется неотвеченным (`_answered_mark` быстрый не
ставит). Два сообщения на одно входящее — штатный исход. Из этого правила
растут все исключения `source = 'quick'` по коду:

* `send.py` — строка в `message` пишется `source='quick'`, `by_agent=0`, и
  пометка «отвечено» не ставится: круг ответов обязан увидеть это же входящее.
* `answer_waiting._waiting_find`, `_waiting_tail`, `_said_already` —
  «последняя реплика пары» считается **без** быстрых строк: с quick в ней
  диалог выглядел бы так, будто мы уже ответили, и автоответ прошёл бы мимо.
* `initiative._quiet` / `_pair_state` — таймеры тишины и «последнее слово»
  тоже не видят quick: с ним затихший разговор считался бы оживлённым нашим
  же «hi».
* `site_socket_luxee_send` — перед отправкой сокет смотрит живое окно диалога
  и отменяет ответ, если её сторона писала новее повода. Эхо нашего же быстрого
  ответа прилетает оттуда **как её реплика** — текст быстрая строка узнаёт по
  нашей базе (`send_panel_socket._quick_texts`), живое решение человека такое
  эхо не отменит.
* Близнецы (`message_twin`) — правку не требуют вовсе: правило прячет
  панельное отражение по условию `twin.source <> 'panel'`, и строка `quick`
  подходит под него сама; `chat_history_said` берёт только `source='panel'`.

Соседу (RhapsodyAi) быстрый ответ **не сообщается никогда**: ни `/chat/ask`,
ни доставками. Агент узнаёт о реплике из своего круга, как будто быстрого не
было, — иначе он отвечал бы на наш же смайлик.

## ⚠⚠ «В сети» — тем же порогом, что автоответ

Быстрая строка решает «писать или нет» **ровно тем же правилом**, что круг
ответов (`answer.answer_run`): `online_sure` — строгая дверь, где незнание значит
«не шлём», и то же исключение сайта, который умеет доставлять реплику не в сети
(`reaches_offline`, Luxee). Соблазн взять мягкий `online_check` здесь был: он
живёт в `send.py`, куда быстрая строка и так приходит. Но мягкая дверь значит
«не знаем — не мешаем», она написана для писем, а реплике в чат она стоила
вечного стука — ровно за то же, за что автоответ от неё отказался 08.11.2026.
Разные пороги у двух дорог к одному собеседнику значили бы, что «hi» уходит туда,
куда настоящий ответ не идёт.

## ⚠ Одна попытка на входящее

Отметка — ключ Redis `dating:chat_quick:tried:{номер входящего}` с TTL, большим
окна отбора: пара, которой разок не повезло (сайт отказал), не получает второй
стук в ту же дверь. Redis лёг — быстрая строка **не уходит**: это удобствие, а не
ответ; без отметки стучаться каждые пять секунд хуже, чем молчать. Ответит агент —
как отвечал всегда.

⚠ Отметка снимается **после** проверки «в сети», и это не мелочь, а весь смысл
порядка: собеседник ещё не вернулся в чат — попытка **не сожжена**, следующий тик
в окне постучится снова. Иначе первый же тик, заставший его офлайн, оставлял бы
разговор без быстрого ответа до конца окна, хотя сел он в сети через минуту.
"""

import random

from datetime_.datetime_ import datetime_utc_now
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from redis_.redis_ import redis_conn_get

from src.dating.answer_waiting import answer_on
from src.dating.block import block_pairs
from src.dating.chat_history import chat_history_her_line
from src.dating.chat_quick_pick import _last_quick as _quick_used, chat_quick_pick
from src.dating.feed import feed_write
from src.dating.online import online_sure, online_wrote_recently
from src.dating.send import send_message
from src.dating.site_presence import site_presence
from src.dating.site_setting import site_seconds
from src.dating.site.site_registry import site_registry_chat

# Настройка сайта: через сколько секунд тишины уходит быстрый ответ.
# Ноль — выключено (реестр и границы — в `site_setting.SITE_KNOWN`).
QUICK_AFTER_SETTING = 'chat_quick_after'

# Источник строки в `message`. ⚠ Значение enum — его заводит миграция
# `20261122120000_chat_quick.sql`; без правки миграции вставка падает.
QUICK_SOURCE = 'quick'

# Сколько ещё секунд после срока пара годна: окно `[N, N + 300]`. Нижняя
# граница — сам интервал, верхняя — страховка от круга, который проспал
# (воркер перезапускался, сайт молчал): реплике час — «hi» вчерашнему вопросу
# не нужен, это уже не быстрый ответ.
#
# ⚠ Окно меряется по `received_at` — по минуте, когда реплика легла к нам, а не
# по времени сайта; за время сайта смотрит `QUICK_FRESH_SEC` ниже.
QUICK_WINDOW_SEC = 300

# Свежесть реплики **по времени сайта**: старше десяти минут — не быстрый ответ.
# Окно тишины смотрит на `received_at`, и одна эта мера открывает дыру: импорт
# истории (`chat_panel.py`) привозит вчерашние реплики и кладёт их с
# `received_at` = сейчас. Для ленты диалогов это правильно, для шаблона — «hi» в
# разговор, умерший сутки назад. Поэтому пара годна, только если и сайт знает её
# за последние десять минут.
QUICK_FRESH_SEC = 600

# Сколько пар обслуживаем за один заход сайта. Запас сознательный: тик — пять
# секунд, и пара, не попавшая в десятку, попадёт в следующий тик, пока сидит
# в окне.
QUICK_LIMIT = 10

# TTL отметки «пробовали». ⚠ Больше всего окна (`N` до часа + `QUICK_WINDOW_SEC`):
# ключ обязан пережить срок, в течение которого пара может быть отобрана, —
# иначе он истечёт раньше окна, и вторая попытка всё-таки случится.
QUICK_TRIED_TTL_SEC = 7200

# Ключ отметки. ⚠ Метка `{id}` — номер **входящего**, породившего паузу: ровно
# одно быстрое сообщение на одно входящее, чем бы попытка ни кончилась.
QUICK_TRIED_KEY = 'dating:chat_quick:tried:{id}'

# Попытка моста (`chat_quick_bridge`) — своя: круг сжигает свою и на «ни одна».
QUICK_BRIDGE_KEY = 'dating:chat_quick:bridge:{id}'

# Настройка сайта: сколько нашей тишины (кроме инвайтов) до его реплики делает её
# началом сессии, годной для быстрого ответа (по умолчанию 30 минут).
QUICK_SESSION_GAP_SETTING = 'chat_quick_session_gap'

# Настройка сайта: не больше одного быстрого ответа паре за столько **минут**
# (владелец 19.12.2026; ноль — без предела). Держит **обе** дороги — круг и мост:
# собеседник видит строки, а не то, какая дорога их послала.
QUICK_PAIR_GAP_SETTING = 'chat_quick_pair_gap'

# Виды строки пула (`chat_quick.kind`): приветствие и продолжение разговора.
QUICK_KINDS = ('start', 'continue')


# ── Шаблоны ──────────────────────────────────────────────────────────────────


async def chat_quick_list(site_id: int) -> list[dict]:
    """Шаблоны сайта: `id`, `body`, `kind`, `created_at`, свежие снизу — как заводились."""
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT id, body, kind, created_at FROM chat_quick'
                ' WHERE site_id = %s ORDER BY id', (int(site_id),))
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] шаблоны быстрого ответа не прочитались: {e}')

        return []

    return [dict(row) for row in rows or []]


async def chat_quick_add(site_id: int, body: str, kind: str = 'continue') -> dict:
    """Заводит шаблон. Пустой (или из одних пробелов) — `ValueError`.

    `kind` — вид строки: `start` (приветствие) или `continue` (продолжение
    разговора, `chat_quick_pick.py`); иное — `ValueError`.

    ⚠ Переводы строк сворачиваются в пробелы: шаблон — **одна** реплика, а
    многострочная выглядела бы в чате как спам, и жребий между ними сравнивать
    нечего.
    """
    text = ' '.join(str(body or '').split())
    if not text:
        raise ValueError('шаблон пустой')
    if kind not in QUICK_KINDS:
        raise ValueError(f'вид шаблона — {" или ".join(QUICK_KINDS)}')

    # ⚠ Дубль — отказ: одна и та же строка дважды удваивает ей жребий, а
    # заводится она так легко — вторым нажатием, пока список не показал первую
    # («💋💋💋» трижды, 17.12.2026). Сравнение **побайтовое**: в
    # `utf8mb4_unicode_ci` любой эмодзи равен любому, и «💋» совпал бы с «😊».
    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT 1 FROM chat_quick WHERE site_id = %s'
                             ' AND body COLLATE utf8mb4_bin = %s LIMIT 1',
                             (int(site_id), text[:2000]))
            twin = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] шаблон быстрого ответа не сверился с прежними: {e}')
        twin = None
    if twin:
        raise ValueError('такой шаблон уже есть')

    try:
        async with mysql_get_db_async() as db:
            await db.execute('INSERT INTO chat_quick (site_id, body, kind)'
                             ' VALUES (%s, %s, %s)', (int(site_id), text[:2000], kind))
            await db.connection.commit()
            new_id = int(db.lastrowid or 0)
    except Exception as e:
        logger_info(f'[dating] шаблон быстрого ответа не записался: {e}')

        raise ValueError(f'шаблон не записался: {e}') from e

    return {'id': new_id, 'body': text, 'kind': kind}


async def chat_quick_drop(quick_id: int) -> bool:
    """Убирает шаблон. `False` — его уже нет (вторая рука успела)."""
    try:
        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM chat_quick WHERE id = %s', (int(quick_id),))
            await db.connection.commit()

            return bool(int(db.rowcount or 0))
    except Exception as e:
        logger_info(f'[dating] шаблон быстрого ответа не удалился: {e}')

        return False


# ── Круг ─────────────────────────────────────────────────────────────────────


async def chat_quick_run(site_id: int) -> dict:
    """Один заход по сайту: кому тишина — тому случайный шаблон.

    Returns:
        dict: `checked` — пар нашли, `sent` — сколько ушло.

    ⚠ Заход **не бросает**: отказ одной отправки — строка в журнал, остальные
    идут. Возвращает всегда, не кидает: круг ходит по всем сайтам подряд, и
    первый кривой не имеет права лишать остальных.
    """
    after = await site_seconds(int(site_id or 0), QUICK_AFTER_SETTING)
    if after <= 0:
        return {'checked': 0, 'sent': 0}

    # ⚠ Тот же выключатель, что у автоответа (`answer_waiting.answer_on`), и по тому же
    # доводу: быстрый ответ — тень ответа. Site, которому агент не отвечает,
    # смайликами засыпать нельзя — человек снял галочку «отправка ответов»,
    # чтобы его анкета молчала.
    if not await answer_on(int(site_id or 0)):
        return {'checked': 0, 'sent': 0}

    templates = await chat_quick_list(int(site_id or 0))
    if not templates:
        # Пустой список — выключено: слать нечего, а отказ слова ради значил бы
        # строку в журнал каждые пять секунд по каждому голому сайту.
        return {'checked': 0, 'sent': 0}

    gap = await site_seconds(int(site_id or 0), QUICK_SESSION_GAP_SETTING)
    pair_gap = await _pair_gap_sec(int(site_id or 0))
    rows = await _waiting_pairs(int(site_id or 0), after, gap, pair_gap)
    if not rows:
        return {'checked': 0, 'sent': 0}

    blocked = {(int(profile_id), str(uid))
               for profile_id, uid in await block_pairs(int(site_id or 0), 'chat')}
    presence = await site_presence(int(site_id or 0))

    sent = 0
    for row in rows:
        pair = (int(row['id']), str(row['sender_uid']))
        if pair in blocked:
            # ⚠ Он закрылся от этой анкеты — и «hi» тому, кто просил не
            # писать, дороже обычного «hi»: сайт считает такие попытки
            # жалобой. Правило общее, `block.py`.
            continue

        # ⚠⚠ Тот же порог, что у автоответа (`answer.answer_run`): `online_sure`
        # — где незнание значит «не шлём», и та же поблажка сайту, который
        # доставляет реплику не в сети. Мягкое `online_check` из `send.py` сюда
        # не звать: оно для писем, и у двух дорог к одному человеку пороги
        # разъехались бы.
        #
        # ⚠ Стоит **до** отметки попытки: «его ещё нет в сети» — не проба, а
        # ждать его до конца окна без права на второй стук — значит оставить
        # разговор без быстрого ответа из-за минуты не в сети.
        #
        # ⚠⚠ И третий ключ, как там же: его **собственная** свежая реплика
        # (`online_wrote_recently`). Без него быстрый молчал у всякого, кого нет
        # в ленте «Все онлайн», хотя ответ агента уходил: Yana → 106882,
        # 20.12.2026 17:20 — быстрого нет, ответ на 57-й секунде, пропуск.
        if not site_registry_chat(presence).reaches_offline() \
                and not online_sure(int(site_id or 0), str(row['sender_uid'])) \
                and not await online_wrote_recently(int(row['id']),
                                                    str(row['sender_uid'])):
            # Молча: круг ходит раз в пять секунд, и за час это семьсот
            # одинаковых строк. Ждущая пара видна в диалоге.
            continue

        if not _tried(int(row['message_id'])):
            continue

        # ⚠⚠ Строку выбирает агент под переписку (`chat_quick_pick.py`); не
        # подошла ни одна — не шлём: строка невпопад хуже опоздания. Попытка
        # при этом сожжена — второго опроса агента по той же реплике не будет.
        text = await chat_quick_pick(dict(row), presence, templates)
        if not text:
            continue

        # ⚠⚠ Пока агент выбирал строку (секунды), настоящий ответ мог уйти — и
        # быстрый лёг бы **после** него (Olena → Michał, 01.12.2026 13:38:35 ответ,
        # 13:38:36 «there you are 😊»). Проверяем ещё раз у самой отправки.
        if await _answered_since(int(row['id']), str(row['sender_uid']),
                                 row['trigger_at']):
            continue

        got = await send_message(dict(row), presence, str(row['sender_uid']),
                                 text, since=row['trigger_at'], quick=True)
        if got['ok']:
            sent += 1
            # ⚠ Агент должен знать, что «она» уже сказала эту строку: иначе он
            # повторится или ответит, будто паузы не было. Ветка выбора сама в
            # историю ничего не пишет — докладываем ушедшее, как реплику её
            # стороны.
            await chat_history_her_line(int(row['id']), str(row['sender_uid']),
                                        str(row.get('sender_name') or ''), text,
                                        str(got.get('message_uid') or ''),
                                        datetime_utc_now().strftime('%Y-%m-%d %H:%M:%S'))
            continue

        # ⚠ Отказ — только журнал: повторной попытки у этого входящего всё
        # равно не будет (отметка снята до отправки), а долбить сайт
        # нечем — то же правило, что у автоответа.
        logger_info(f"[dating] быстрый ответ #{row['message_id']}: {got['error']}")

    if sent:
        feed_write(int(site_id or 0), 'chat', f"Быстрый ответ: {sent}")

    return {'checked': len(rows), 'sent': sent}


async def chat_quick_bridge(profile: dict, presence: dict, uid: str, name: str,
                            message_id: int, since) -> bool:
    """Случайная строка «продолжения», пока агент **переписывает** ответ.

    Владелец 17.12.2026: ответ агента снят (снимки закрылись, почти повтор), и
    агент пишет заново — ещё полминуты-минута тишины посреди живого разговора
    (Olena → Michał: 2 мин 41 с). Поэтому в эту минуту уходит **случайный**
    шаблон вида `continue`, без выбора агентом: выбор стоил бы те же секунды,
    ради которых мост и заведён.

    Returns:
        bool: ушла ли строка.

    ⚠ Правила те же, что у круга быстрых: выключатель `chat_quick_after` и
    `answer_on`, одна попытка на входящее (`_tried` — общий ключ с кругом: если
    круг уже закрыл эту паузу, второй строки не будет), последние строки пары не
    повторяются, соседу строка докладывается как её реплика. ⚠ Правила «только
    начало сессии» здесь **нет** намеренно — мост и нужен посреди разговора.
    Не бросает.

    ⚠⚠ Ключ попытки у моста **свой** (`QUICK_BRIDGE_KEY`), а «уже было» —
    реально ушедшая быстрая строка после его реплики (`_quick_went`). Общий
    ключ с кругом глушил мост всегда: круг сжигает попытку, даже когда агент
    выбрал «ни одной» (вопрос, откровенное), — 17.12.2026 21:10 мост не ушёл,
    ответ пришёл через 108 с.
    """
    site_id = int(profile.get('site_id') or 0)
    try:
        if await site_seconds(site_id, QUICK_AFTER_SETTING) <= 0 \
                or not await answer_on(site_id):
            return False

        used = await _quick_used(int(profile['id']), str(uid))
        lines = [t['body'] for t in await chat_quick_list(site_id)
                 if t.get('kind') == 'continue' and str(t['body']).strip() not in used]
        if not lines or await _quick_went(int(profile['id']), str(uid), since):
            return False
        if await _quick_recent(int(profile['id']), str(uid),
                               await _pair_gap_sec(site_id)):
            return False
        if not _tried(int(message_id), QUICK_BRIDGE_KEY):
            return False

        text = random.choice(lines)
        got = await send_message(profile, presence, str(uid), text,
                                 since=since, quick=True)
        if not got.get('ok'):
            logger_info(f"[dating] мост быстрого ответа #{message_id}: {got.get('error')}")

            return False

        await chat_history_her_line(int(profile['id']), str(uid), str(name or ''), text,
                                    str(got.get('message_uid') or ''),
                                    datetime_utc_now().strftime('%Y-%m-%d %H:%M:%S'))

        return True
    except Exception as e:
        logger_info(f'[dating] мост быстрого ответа #{message_id} не ушёл: {e}')

        return False


# ── Приватное ────────────────────────────────────────────────────────────────


async def _waiting_pairs(site_id: int, after_sec: int, gap_sec: int = 1800,
                         pair_gap_sec: int = 0) -> list[dict]:
    """Пары сайта, у которых тишина ровно в окне `[N, N + 300]` секунд.

    Отбор **одним запросом** — и в нём ровно те условия, что у занятия:

    * анкета сайта, включена и `status = 'online'` — мёртвый вход не то что
      не шлёт, он и тишину считать не должен;
    * **последняя** реплика пары — его входящее без ответа и без решения
      молчать (`is_answered = 0`, `answer_silent_at IS NULL`): судья уже
      промолчал — быстрый лезть не вправе, и ждущее ответа слово — тоже не
      пауза;
    * старше `N` секунд, но не старше `N + 300` — окно выше;
    * **никакой** нашей исходящей строки новее неё — в том числе быстрой:
    * «последняя» считается по **всем** строкам, и quick в этом отборе участвует
      (в отличие от автоответа, который его не видит): ушли «hi» пять секунд
      назад — последняя реплика наша, тишины нет.

    ⚠⚠ Окно — по `m.received_at`, по минуте приёма к нам. По `created_at` оно
    значило бы «сколько с минуты, как реплику написал сайт», а в эту колонку
    импорт панели кладёт время агентства (`chat_panel.py`), и вчерашняя реплика,
    у нас оказавшаяся сегодня, стояла бы в окне. Строки старше миграции
    (`received_at IS NULL`) не берутся: чем мерить их паузу, неизвестно.

    ⚠ Поверх окна — **свежесть по времени сайта** (`QUICK_FRESH_SEC`): импорт
    истории привозит вчерашние реплики с `received_at` = сейчас, и одно окно
    приняло бы их за трёхсекундную тишину. `created_at` для такой реплики —
    вчерашний, и он единственное, что об этом знает.

    ⚠ Порядок по времени, `id` лишь при совпадении — та же мерка, что у
    `answer_waiting._waiting_find` и списка диалогов: импорт кладёт историю сегодня.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT m.id AS message_id, m.sender_uid, m.sender_name,'
                # Повод для сайта — **его** время: `since` сравнивается с
                # репликами собеседника, которые приходят с сайта с его же
                # отметками (`send_panel_socket_run`). Наше `received_at` сюда
                # не подставить: импорт привёл реплику сегодня, а написана она
                # вчера, и каждая строка диалога выглядела бы «новее повода».
                '       m.created_at AS trigger_at, p.*'
                '  FROM profile p'
                '  JOIN (SELECT m2.profile_id, m2.sender_uid,'
                '               MAX(m2.created_at) AS last_at'
                '          FROM message m2'
                "         WHERE m2.profile_id IN (SELECT id FROM profile"
                '                                   WHERE site_id = %s'
                "                                     AND enabled = 1"
                "                                     AND status = 'online')"
                '         GROUP BY m2.profile_id, m2.sender_uid) t'
                '    ON t.profile_id = p.id'
                '  JOIN message m'
                '    ON m.profile_id = t.profile_id AND m.sender_uid = t.sender_uid'
                '   AND m.created_at = t.last_at'
                '   AND m.id = (SELECT MAX(x.id) FROM message x'
                '                 WHERE x.profile_id = t.profile_id'
                '                   AND x.sender_uid = t.sender_uid'
                '                   AND x.created_at = t.last_at)'
                " WHERE p.site_id = %s AND p.enabled = 1 AND p.status = 'online'"
                "   AND m.direction = 'in' AND m.is_answered = 0"
                '   AND m.answer_silent_at IS NULL'
                # ⚠⚠ Срок — **по часам сайта** (01.12.2026): его меряет сайт,
                # считая пропущенный чат, и забор с тиками к нему прибавлялись
                # молча — при сроке 35 от приёма шаблон уходил на 45–56 с.
                # `received_at` остаётся признаком «реплика доехала».
                '   AND m.received_at IS NOT NULL'
                # ⚠⚠ Только **начало сессии** (02.12.2026): пропуск сайт считает
                # по первой реплике сессии, а быстрый ответ посреди живого
                # разговора давал «шаблон, потом ответ» на каждой реплике —
                # Henry спросил прямо: «are you sure you are not an AI bot?».
                # Наша реплика (кроме инвайта) за `chat_quick_session_gap` до его — сессия идёт.
                '   AND NOT EXISTS (SELECT 1 FROM message o'
                '                    WHERE o.profile_id = m.profile_id'
                '                      AND o.sender_uid = m.sender_uid'
                "                      AND o.direction = 'out' AND o.source <> 'invite'"
                '                      AND o.created_at < m.created_at'
                '                      AND o.created_at >= m.created_at'
                '                          - INTERVAL %s SECOND)'
                # Не больше одного быстрого паре за `chat_quick_pair_gap`
                # (19.12.2026). Ноль — условие пустое: `NOW() - 0` моложе любой
                # строки, и прошлых быстрых в окне не бывает.
                '   AND NOT EXISTS (SELECT 1 FROM message q'
                '                    WHERE q.profile_id = m.profile_id'
                '                      AND q.sender_uid = m.sender_uid'
                "                      AND q.direction = 'out' AND q.source = 'quick'"
                '                      AND q.created_at > NOW() - INTERVAL %s SECOND)'
                '   AND m.created_at < NOW() - INTERVAL %s SECOND'
                '   AND m.created_at >= NOW() - INTERVAL %s SECOND'
                # …и не старше десяти минут — даже при огромном сроке.
                '   AND m.created_at >= NOW() - INTERVAL %s SECOND'
                ' ORDER BY m.created_at DESC, m.id DESC LIMIT %s',
                (int(site_id), int(site_id), int(gap_sec), max(0, int(pair_gap_sec)),
                 int(after_sec), int(after_sec) + QUICK_WINDOW_SEC, QUICK_FRESH_SEC,
                 QUICK_LIMIT))
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] пары для быстрого ответа не спросились: {e}')

        return []

    return [dict(row) for row in rows or []]


async def _answered_since(profile_id: int, uid: str, since) -> bool:
    """Ушла ли уже наша настоящая реплика этой паре после его повода — или
    агент решил на него **промолчать**.

    ⚠ Быстрая строка ответом не считается — тут спрашивают про агента и
    оператора. Сбой чтения — «ушла»: лишний быстрый после ответа хуже, чем
    пропущенный.

    ⚠⚠ Молчание — тоже «не слать» (01.12.2026, Yana → Henry: на «baby?» судья
    промолчал, а быстрый «one second» ушёл — девушка сказала «секунду» и
    замолчала, что хуже простого молчания). Быстрый ответ обещает ответ; нет
    ответа — нет и обещания.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT 1 FROM message'
                ' WHERE profile_id = %s AND sender_uid = %s AND created_at >= %s'
                "   AND ((direction = 'out' AND source <> 'quick')"
                "        OR (direction = 'in' AND answer_silent_at IS NOT NULL))"
                ' LIMIT 1',
                (int(profile_id), str(uid), since))
            return bool(await db.fetchone())
    except Exception as e:
        logger_info(f'[dating] перепроверка ответа {profile_id} → {uid} не спросилась: {e}')

        return True


async def _quick_went(profile_id: int, uid: str, since) -> bool:
    """Ушла ли паре быстрая строка после его реплики. Сбой — «ушла»: две подряд хуже."""
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT 1 FROM message'
                " WHERE profile_id = %s AND sender_uid = %s AND source = 'quick'"
                "   AND direction = 'out' AND created_at >= %s LIMIT 1",
                (int(profile_id), str(uid), since or '1970-01-01'))
            return bool(await db.fetchone())
    except Exception as e:
        logger_info(f'[dating] быстрые строки {profile_id} → {uid} не спросились: {e}')

        return True


async def _pair_gap_sec(site_id: int) -> int:
    """Предел «один быстрый паре за N минут» — в секундах. Ноль — без предела.

    ⚠ Настройка числом в **минутах** (форма — цифровой инпут), а весь отбор меряет
    секундами: перевод здесь один на обе дороги, иначе круг и мост разошлись бы.
    """
    return max(0, int(await site_seconds(int(site_id), QUICK_PAIR_GAP_SETTING))) * 60


async def _quick_recent(profile_id: int, uid: str, gap_sec: int) -> bool:
    """Уходил ли паре быстрый ответ за последние `gap_sec` секунд.

    Ноль — предела нет, `False`. Сбой — «уходил»: лишняя строка хуже пропущенной.
    """
    if int(gap_sec or 0) <= 0:
        return False
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT 1 FROM message'
                " WHERE profile_id = %s AND sender_uid = %s AND source = 'quick'"
                "   AND direction = 'out' AND created_at > NOW() - INTERVAL %s SECOND"
                ' LIMIT 1', (int(profile_id), str(uid), int(gap_sec)))
            return bool(await db.fetchone())
    except Exception as e:
        logger_info(f'[dating] недавние быстрые {profile_id} → {uid} не спросились: {e}')

        return True


def _tried(message_id: int, key: str = QUICK_TRIED_KEY) -> bool:
    """Снимаем отметку «пробовали». `True` — можно слать, проба наша.

    ⚠⚠ `SET NX EX` — проверка и запись **одним** атомарным ударом: два круга
    (или два воркера) у одного входящего иначе послали бы по шаблону.

    ⚠ Сбой Redis — **не** слать: без отметки занятие стучалось бы по каждой
    зависшей паре каждые пять секунд, а это ровно то «долбить», чего правило
    бережёт. Агент не пострадает: его путь от Redis не зависит.
    """
    try:
        return bool(redis_conn_get().set(key.format(id=int(message_id)),
                                         '1', nx=True, ex=QUICK_TRIED_TTL_SEC))
    except Exception as e:
        logger_info(f'[dating] отметка быстрого ответа не снялась: {e}')

        return False
