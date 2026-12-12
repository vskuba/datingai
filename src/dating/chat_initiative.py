"""Пул инициативы: строки, которыми возвращаются к затихшему разговору.

Здесь только работа с таблицей: положить карточку, найти ждущую, отметить исход.
Кого и чем звать — решает `initiative.py`, отправкой занят круг
(`initiative_round.py`).

⚠ **Устроено как три соседних пула** (`chat_reply`, `invite`, `mailing`): те же
три состояния, та же неудача, оставляющая строку в пуле с причиной. Четвёртый
способ хранить «текст, ждущий отправки» разошёлся бы с ними на первой правке.
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.schedule_overtime import schedule_overtime_sql

# Состояние «ушло приглашением, ждёт согласия». ⚠ Константой, потому что
# уезжает в SQL текстом из нескольких мест, а опечатка в нём не уронит ничего:
# запрос просто не найдёт строк, и круг молча перестанет разбирать
# приглашения.
CHAT_INITIATIVE_INVITED = 'invited'


async def chat_initiative_put(site_id: int, profile_id: int, uid: str,
                              name: str, body: str, try_no: int = 1,
                              talk_message_id: int = 0) -> int:
    """Кладёт карточку в пул. Возвращает номер строки, ноль — не легло.

    Args:
        site_id: сайт-закладка.
        profile_id: наша анкета.
        uid: собеседник на сайте.
        name: его имя на момент набора.
        body: чем заговорить.
        try_no: который это заход **подряд** в один промежуток тишины (предел —
            настройка `chat_initiative_repeat`). ⚠ Его ответ счёт обнуляет, так
            что «заход 1» бывает и у пары, которой уже писали сегодня: дневной
            предел (`chat_initiative_max_day`) считает те же заходы, только в
            окне суток, и его ответ обнуляет и его.
        talk_message_id: номер обмена разговора **у соседа** — тот, которым
            отмечается доставка (`rhapsody_api_chat_delivered`). Приходит из
            `_agent_ask` в момент сочинения, а отправка идёт другим кругом
            позже; без своего места в строке он до неё не дожил бы. Ноль
            значит «агент промолчал о номере» и ложится `NULL`, а не самим
            нулём — отметка на нуле ушла бы в никуда.

    ⚠ **Повтор не ошибка.** Ключ базы держит одну ждущую карточку на пару, и
    второй заход круга на ту же пару превращается в `INSERT IGNORE`, который
    ничего не делает.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()
            and str(body or '').strip()):
        return 0

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT IGNORE INTO chat_initiative'
            '  (site_id, profile_id, uid, name, body, try_no, talk_message_id)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s)',
            (int(site_id or 0), int(profile_id), str(uid), str(name or ''),
             str(body), max(1, int(try_no or 1)),
             int(talk_message_id or 0) or None))
        await db.connection.commit()

        return int(db.lastrowid or 0)


async def chat_initiative_waiting(profile_id: int, uid: str) -> dict:
    """Незакрытое дело пары: черновик в пуле либо висящее приглашение.

    Returns:
        dict: строка пула. Пусто — звать пару можно.

    ⚠⚠⚠ Состояния **два**, и второе важнее первого. `draft` — «карточка
    сочинена, ещё не ушла»; `invited` — «ушла приглашением, и текст лежит у
    собеседника в списке запросов». Во втором случае звать снова не просто
    лишнее, а вредно: он увидит от одной девушки два разных приглашения.

    Замер 03.11.2026, Anastasiya → Semen: пока здесь стоял один `draft`, круг
    отправил три приглашения за семь минут и набирал четвёртое.

    ⚠⚠⚠ **И текст при этом теряется.** Запрос у сайта **один на пару**:
    новое приглашение затирает прежнее — спрошено у сокета, из трёх ушедших
    висел текст последнего. То есть повторный зов не просто лишний, он
    **стирает** то, что собеседник ещё не успел прочитать.

    ⚠ Истечёт — строка **удаляется** (`initiative_round._invited`), и пара
    освободится сама. Второго правила «а это больше не держит» не нужно.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()):
        return {}

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, body, try_no, error, status FROM chat_initiative'
            ' WHERE profile_id = %s AND uid = %s'
            f"   AND status IN ('draft', '{CHAT_INITIATIVE_INVITED}')"
            ' ORDER BY id DESC LIMIT 1',
            (int(profile_id), str(uid)))
        row = await db.fetchone()

    return dict(row) if row else {}


async def chat_initiative_ready(site_id: int) -> list[dict]:
    """Карточки сайта, ждущие отправки, — свежие последними.

    ⚠ **Старые первыми**: карточка тем бесполезнее, чем дольше лежит. Разговор,
    затихший час назад, ещё живой; затихший вчера — уже нет, и его очередь должна
    прийти раньше, пока он не протух окончательно.

    ⚠ Берём **только у анкет в сети**: чат это вход под анкетой, и спящей девушке
    отправить нечем. Проверка стоит в запросе, а не после — иначе круг брал бы
    карточки спящих и каждый раз откладывал их, не доходя до тех, что можно
    отправить.

    ⚠ Отдаём и `talk_message_id`: круг отправки берёт номер отметки доставки
    отсюда — он сочинял карточку другим кругом и другим заходом, и другого
    источника у номера нет.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT i.id, i.site_id, i.profile_id, i.uid, i.name, i.body,'
            '       i.try_no, i.talk_message_id,'
            # ⚠ Возраст считает **база**: `created_at` лёг её `NOW()` (UTC), и
            # часы процесса рядом с ним дали бы сдвиг на пояс сервера.
            '       TIMESTAMPDIFF(SECOND, i.created_at, NOW()) AS age_sec'
            '  FROM chat_initiative i'
            '  JOIN profile p ON p.id = i.profile_id'
            " WHERE i.site_id = %s AND i.status = 'draft' AND i.error = ''"
            "   AND p.enabled = 1 AND p.status = 'online'"
            # ⚠ Сверх смены анкета только отвечает (`schedule_overtime.py`).
            + schedule_overtime_sql('p') +
            ' ORDER BY i.id',
            (int(site_id),))
        rows = await db.fetchall()

    return [dict(row) for row in (rows or [])]


async def chat_initiative_sent(initiative_id: int,
                               delivered: bool = True) -> None:
    """Отмечает, что карточка ушла.

    Args:
        initiative_id: номер строки пула.
        delivered: дошла ли реплика до собеседника. ⚠⚠⚠ `False` у сайта, где
            разговор открывается приглашением: текст лежит у него в списке
            запросов и ждёт согласия, а сайт стирает запрос по своему сроку.
            Такая строка метится `invited` и ждёт решения — её судьбу разберёт
            круг (`initiative_round._invited`).

    ⚠⚠ Состояния три, а не два, и `draft` сюда не годится: оставь строку
    черновиком — круг разошлёт второе приглашение через минуту, третье через
    две. У пула нет способа отличить «ещё не звали» от «позвали и ждём».
    """
    if not int(initiative_id or 0):
        return

    async with mysql_get_db_async() as db:
        await db.execute(
            'UPDATE chat_initiative SET status = %s, error = %s,'
            ' sent_at = NOW() WHERE id = %s',
            ('sent' if delivered else CHAT_INITIATIVE_INVITED,
             '' if delivered else 'приглашение ушло, ждёт согласия',
             int(initiative_id)))
        await db.connection.commit()


async def chat_initiative_hanging(profile_id: int, uid: str) -> list[dict]:
    """Приглашения пары, которые ждут согласия. Для показа человеку.

    Returns:
        list: строки пула со статусом `invited`, от старых к свежим.

    ⚠⚠ Отдельно от `chat_initiative_invited`: та отбирает **по сайту и
    сроку** — её спрашивает круг, чтобы решить судьбу. Эта отвечает «что
    сейчас висит у этой пары», и срок ей не нужен: человеку показывают и то,
    что ушло минуту назад.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()):
        return []

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT id, body, sent_at FROM chat_initiative'
                ' WHERE profile_id = %s AND uid = %s'
                f"   AND status = '{CHAT_INITIATIVE_INVITED}'"
                ' ORDER BY sent_at, id',
                (int(profile_id), str(uid)))
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] висящие приглашения не спросились: {e}')

        return []

    return [dict(row) for row in rows or []]


async def chat_initiative_invited(site_id: int, older_sec: int) -> list[dict]:
    """Приглашения, по которым пора принять решение.

    Args:
        site_id: сайт-закладка.
        older_sec: сколько секунд должно пройти с отправки. ⚠ Срок берётся у
            сайта: раньше него решать нечего — собеседник ещё может нажать.

    Returns:
        list: строки пула со статусом `invited`.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT * FROM chat_initiative'
                f" WHERE site_id = %s AND status = '{CHAT_INITIATIVE_INVITED}'"
                '   AND sent_at IS NOT NULL'
                '   AND sent_at < NOW() - INTERVAL %s SECOND'
                ' ORDER BY sent_at',
                (int(site_id), int(older_sec)))
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] ждущие приглашения не спросились: {e}')

        return []

    return [dict(row) for row in rows or []]


async def chat_initiative_expired(initiative_id: int) -> None:
    """Убирает карточку совсем: приглашение истекло, никто её не читал.

    ⚠ Имя не `*_drop`: оно **уже занято** соседней дверью, которая убирает
    ждущие карточки пары по номеру анкеты и собеседника. Две функции с одним
    именем в модуле Python не ссорятся — побеждает вторая, молча, и вызов
    первой падает на чужих доводах уже в работе (поймано на проде, заход
    инициативы ронялся каждую минуту).

    ⚠⚠ Именно `DELETE`, а не `failed`: строка с причиной держала бы пару
    «позванной» — круг к ней не возвращается, и одно непринятое приглашение
    погасило бы разговор навсегда. Убрали — пара снова свободна, и круг
    позовёт её своим чередом.
    """
    if not int(initiative_id or 0):
        return

    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM chat_initiative WHERE id = %s',
                         (int(initiative_id),))
        await db.connection.commit()


async def chat_initiative_failed(initiative_id: int, error: str) -> None:
    """Запоминает причину неудачи, оставляя карточку в пуле.

    ⚠ Не `failed`, а `draft` с причиной: разговор всё так же затих, и повторить
    стоит. ⚠⚠ Но круг такую карточку **больше не возьмёт** (`error = ''` в
    отборе) — её досылает человек кнопкой. Иначе круг бился бы об одну и ту же
    ошибку каждую минуту, сжигая попытки и журнал.
    """
    if not int(initiative_id or 0):
        return

    async with mysql_get_db_async() as db:
        await db.execute(
            "UPDATE chat_initiative SET status = 'draft', error = %s,"
            ' sent_at = NULL WHERE id = %s',
            (str(error or '')[:500], int(initiative_id)))
        await db.connection.commit()


async def chat_initiative_drop(profile_id: int, uid: str) -> int:
    """Убирает ждущие карточки пары. Возвращает, сколько убрал.

    Зовётся, когда инициатива стала не нужна: человек ответил сам, пару закрыли.
    Ушедшие не трогаем — они часть переписки.
    """
    if not int(profile_id or 0):
        return 0

    async with mysql_get_db_async() as db:
        await db.execute(
            "DELETE FROM chat_initiative WHERE profile_id = %s AND uid = %s"
            " AND status = 'draft'", (int(profile_id), str(uid or '')))
        await db.connection.commit()

        return int(db.rowcount or 0)


async def chat_initiative_stale(profile_id: int, uid: str) -> int:
    """Снимает ждущую карточку, если собеседник заговорил сам.

    ## ⚠⚠ Зачем это отдельно от `drop`

    Он ответил — инициатива стала не просто не нужна, а **вредна**: её текст
    сочинялся под тишину («заговори сама»), и уйдя после его реплики, он прозвучит
    мимо разговора. Отвечать теперь будет автоответ, и ответит он на сказанное.

    Возвращает, сколько сняли, — для журнала круга.
    """
    try:
        return await chat_initiative_drop(profile_id, uid)
    except Exception as e:
        logger_info(f'[dating] протухшая инициатива не снялась: {e}')

        return 0


async def chat_initiative_reset(profile_id: int, uid: str) -> bool:
    """Обнуляет счёт заходов пары: отметка на её последней ушедшей карточке.

    Args:
        profile_id: наша анкета.
        uid: собеседник на сайте.

    Returns:
        bool: `True` — отметка легла; `False` — у пары нет ушедших карточек, и
        обнулять нечего. ⚠ Второе не ошибка: кнопку могли нажать на разговоре,
        куда инициатива ещё не уходила.

    ## ⚠⚠ Зачем отметка, а не правка статуса

    Счёт заходов считает ушедшие карточки пары после его последней реплики
    (`initiative._since_sql`). Обнулить его, не трогая журнал,
    можно только сдвинув нижнюю границу счёта — это и делает `reset_at`.

    Статус у ушедших карточек при этом не меняется: они часть переписки, и
    переписать историю ради счётчика нельзя.

    ⚠ Отметка **не выключает счёт**: карточки, ушедшие после неё, он видит.
    Иначе щелчок снимал бы потолок с пары навсегда.

    ⚠⚠ Граница у обоих счётов одна, поэтому отметка обнуляет **и дневной**
    (`chat_initiative_max_day`). Прежде он мерился от «сутки назад» и отметки не
    замечал: человек нажимал «отпустить пару», счёт «подряд» обнулялся, а пара
    стояла дальше — «за сутки 1 из 1». Кнопка, которая не отпускает, хуже
    отсутствующей.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()):
        return False

    async with mysql_get_db_async() as db:
        # ⚠ Отметка на **последней** ушедшей карточке, одним запросом: выбери мы
        # её отдельным, между выбором и записью успел бы встать круг отправки.
        await db.execute(
            'UPDATE chat_initiative SET reset_at = NOW()'
            " WHERE profile_id = %s AND uid = %s AND status = 'sent'"
            ' ORDER BY sent_at DESC, id DESC LIMIT 1',
            (int(profile_id), str(uid)))
        done = int(db.rowcount or 0)
        await db.connection.commit()

    return bool(done)
