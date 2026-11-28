"""Входящие письма анкеты — через API сайта, без браузера и без соседа.

У сайта две ручки, и они делят работу пополам:

| Что | Ручка | Что отдаёт |
|-----|-------|-----------|
| список | `GET /messages?startDate=…` | номера, отправители, даты — **без текста** |
| одно письмо | `GET /messages/{id}` | то же плюс `Body` и вложение |

## ⚠ Два запроса, и второй — на каждое новое письмо

Текста в списке нет. Сорок писем — сорок запросов за телами; спрашивай мы их при
каждом открытии вкладки, страница открывалась бы полминуты. Поэтому забираем один
раз и храним у себя (`mail_in`), а тела берём **только у новых**: письмо,
которое уже лежит, второй раз не спрашиваем.

## ⚠ «Прочитано» — наш признак, а не сайта

У сайта его нет вовсе. Есть `IsReplied` — «ответили ли», и это другой вопрос: письмо
можно прочесть и не ответить, и таким оно для нас уже не новое. Поэтому `seen` живёт
в нашей таблице и ставится, когда человек открыл письмо в панели.

## С какого числа спрашиваем

`startDate` по умолчанию у сайта — **сегодняшняя полночь**, то есть вчерашние письма
он не отдаст вовсе. Спрашиваем от последнего, что у нас есть, минус запас: письмо
могло прийти в ту же секунду, что и прошлый заход, и без запаса оно потерялось бы
навсегда. Ничего нет — берём за неделю: столько живёт интерес к первому письму.
"""

from datetime import datetime, timedelta

from datetime_.datetime_ import datetime_utc_now
from text_.text_emoji import text_emoji_same
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.people import PEOPLE_NAME_MAX, PEOPLE_UID_MAX
from src.dating.feed import feed_write
from src.dating.favorite import (FAVORITE_STATES,
                                        FAVORITE_STATES_SQL)
from src.dating.request import REQUEST_MAIL
from src.dating.site_api import DatingSiteApiError, site_api_call

# Что зовём. Пути из документации сайта.
MAIL_IN_LIST_PATH = '/messages'
MAIL_IN_ONE_PATH = '/messages/{message_id}'

# Имена полей в ответе сайта.
MAIL_IN_ROWS = 'Messages'
MAIL_IN_ID = 'MessageId'
MAIL_IN_DATE = 'DatePost'
MAIL_IN_USER = 'User'
MAIL_IN_BODY = 'Body'
MAIL_IN_REPLIED = 'IsReplied'
MAIL_IN_ATTACH = 'Attachment'

# Поля отправителя — те же имена, что в списках собеседников.
MAIL_IN_USER_FIELDS = {'uid': 'AccountId', 'name': 'Name', 'age': 'Age',
                              'photo': 'ProfilePhoto', 'city': 'City',
                              'country': 'Country'}

# Сколько знаков текста храним. Письма на сайте короткие; предел здесь затем, чтобы
# чужой сбой не положил в базу мегабайт.
MAIL_IN_BODY_MAX = 20000

# Чем подписан снимок в тексте, который уезжает агенту.
#
# ⚠ Заголовок в рамке `=== … ===` — **тем же приёмом, каким разделены блоки в
# промптах соседа** (`=== What she promised ===`, `=== Chat with … ===`).
# Модель должна видеть, что это не слова собеседника, а пометка о вложении:
# обычной строкой описание уехало бы как часть письма, и девушка отвечала бы
# на «фотографию, которую он пересказал словами».
#
# ⚠ По-английски, как `companion_about` и описания галереи: читает его модель,
# а остальной промпт у соседа английский.
MAIL_IN_SHOT_TITLE = '=== Attached image description ==='

# Какое письмо считаем свежим. Час: круг ходит от двух минут, и пришедшее за
# последний час — то, что человек и правда мог пропустить. Старше — догон истории,
# и назвать его новым значит послать человека искать во входящих позавчерашнее.
MAIL_IN_FRESH_SEC = 3600

# Запас назад от последнего известного письма. Минута: письмо могло прийти в ту же
# секунду, что и прошлый заход, и без запаса оно не попало бы ни в тот, ни в этот.
MAIL_IN_OVERLAP_MIN = 1

# За сколько дней спрашиваем, когда у анкеты нет ни одного письма. Неделя: столько
# живёт интерес к первому письму, а глубже сайт всё равно отдаёт неохотно.
MAIL_IN_FIRST_DAYS = 7

# Сколько тел забираем за один заход. Каждое — отдельный запрос; полсотни писем это
# полсотни запросов, и на плохой день сайта заход растянулся бы на минуты.
MAIL_IN_BODY_LIMIT = 40


class DatingMailInError(RuntimeError):
    """Письма не забрались. Текст годен для страницы и журнала анкеты."""


async def mail_in_fetch(profile: dict, base: str, password: str) -> dict:
    """Забирает новые входящие письма анкеты и кладёт их к нам.

    Args:
        profile: строка `profile`: нужны `id`, `site_id`, `login`, `password`,
            `password_source`.
        base: корень API сайта (настройка `api_base`).
        password: общий пароль анкет сайта (настройка `api_password`).

    Returns:
        dict: `found` — сколько писем отдал сайт, `added` — сколько легло впервые,
        `fresh` — сколько из них пришли за последний час, `bodies` — скольким
        забрали текст.

        ⚠ `added` и `fresh` — **разные числа**: первое про нашу базу («таких у нас
        не было»), второе про время сайта («пришло только что»). Забор берёт от
        последнего известного минус запас, а первый заход — за неделю, и почти
        всегда `added` больше.

    Raises:
        DatingMailInError: сайт не ответил или отказал.

    ⚠ **Тела берём только у новых.** Письмо, которое уже лежит, второй раз не
    спрашиваем: его текст не меняется, а запрос стоит похода к сайту.
    """
    from src.dating.ready import password_pick

    profile_id = int(profile.get('id') or 0)
    site_id = int(profile.get('site_id') or 0)

    if not str(base or '').strip():
        raise DatingMailInError('у сайта не задан адрес API '
                                '(настройка сайта «Адрес API сайта»)')

    secret = password_pick(profile, password)
    since = await _since(profile_id)

    try:
        body = await site_api_call(
            profile, base, secret,
            f'{MAIL_IN_LIST_PATH}?startDate={since}', method='GET',
            door=REQUEST_MAIL)
    except DatingSiteApiError as e:
        raise DatingMailInError(f'письма не забрались: {e}')

    rows = body.get(MAIL_IN_ROWS)
    if not isinstance(rows, list):
        return {'found': 0, 'added': 0, 'fresh': 0, 'bodies': 0}

    known = await _known(profile_id)
    added = bodies = fresh = 0

    for row in rows:
        if not isinstance(row, dict):
            continue

        message_id = _int(row.get(MAIL_IN_ID))
        if not message_id:
            continue

        # ⚠ Уже лежит — обновляем только `IsReplied`: он меняется на сайте, когда
        # там ответили, а прочее у письма неизменно.
        if message_id in known:
            await _touch_replied(profile_id, message_id,
                                 bool(row.get(MAIL_IN_REPLIED)))
            continue

        text, attach = '', ''
        if bodies < MAIL_IN_BODY_LIMIT:
            # ⚠ Номер отправителя нужен **адресу вложения**: без него путь к
            # файлу не собрать (`mail_in_attach_url`). Берём его из той же
            # записи списка, что и имя с лицом.
            user = row.get(MAIL_IN_USER)
            text, attach = await _body(
                profile, base, secret, message_id,
                str((user if isinstance(user, dict) else {})
                    .get(MAIL_IN_USER_FIELDS['uid']) or ''))
            bodies += 1

        await _put(site_id, profile_id, message_id, row, text, attach)
        await _talk_new(site_id, profile_id, row)
        added += 1
        # ⚠ **«Привезено» и «свежих» — разные числа.** Забор берёт письма от
        # последнего известного минус запас, а первый заход — за несколько суток:
        # «новых 5» почти всегда значит пять писем, каких у нас не было, а не пять
        # только что пришедших. Разницу человек видит сразу — открывает входящие и
        # находит там позавчерашнее.
        if _fresh(row.get(MAIL_IN_DATE)):
            fresh += 1

    if added:
        logger_info(f'[dating] входящие анкеты #{profile_id}: новых {added} '
                    f'из {len(rows)}')

    return {'found': len(rows), 'added': added, 'fresh': fresh, 'bodies': bodies}


def mail_in_body_for_agent(body: str, about: str) -> str:
    """Текст письма для агента: снимок — словами, под самим письмом.

    Args:
        body: текст письма, как он пришёл.
        about: описание присланного снимка (`mail_in.attachment_about`).
            Пусто — вложения не было либо его ещё не описали.

    Returns:
        str: то, что уедет агенту вопросом.

    ## ⚠⚠ Зачем вообще: иначе агент снимка не видит

    Собеседник присылает фотографию письмом, и до сих пор она пропадала: в
    промпт уезжал один текст. Отвечать на «вот я на рыбалке» словами «спасибо за
    письмо» — ровно то, по чему человек узнаёт автомат. На проде это уже
    случилось: Mike написал Diana «I send you photo», а следом — «oh no...I
    didn't get any photo».

    ## ⚠⚠ Описание едет **в самом вопросе**, а не отдельной переменной

    Объявлять ради него входную переменную у соседа не надо: текст письма уже
    едет `prompt_user`, и снимок — часть того же письма. Своя переменная
    стоила бы объявления в `dating_talk`, правки промпта ветки и жёсткого
    порядка выкладки (присылка необъявленного имени — `400` на весь прогон), а
    дала бы ровно то же.

    ⚠ Подпись английская — как `companion_about` и описания галереи: её читает
    модель, а не человек, и ей отвечают на языке сайта.

    ⚠ Пустое описание **ничего не добавляет**: письмо без вложения не должно
    нести пустую строку-заголовок, которую модель прочтёт как «снимок был, но
    про него ничего не известно».
    """
    body = str(body or '').strip()
    about = str(about or '').strip()

    if not about:
        return body

    return f'{body}\n\n{MAIL_IN_SHOT_TITLE}\n{about}'.strip()


def mail_in_body_text(raw) -> str:
    """Тело письма с сайта → обычный текст: `<br/>` в переносы, сущности в знаки.

    ## ⚠⚠ Сайт отдаёт тело **HTML-ом**, а читают его как текст

    Ladadate кладёт в `Body` разметку: переносы — `<br/>`, апостроф — `&#39;`,
    кавычки — `&quot;`. Окно разговора показывало это сырыми знаками («I&#39;m»,
    «<br/><br/>»), и то же читал агент (Mark → Yana, 28.11.2026). Чинится **на
    входе**, как эмодзи: одна функция на забор и на правку накопленного.

    ⚠ Прочие теги не трогаем: письмо — текст человека, и «<3» или «<_<» в нём
    законны; вырезать «всё в угловых скобках» значило бы резать сам текст.
    """
    import html
    import re

    text = re.sub(r'(?i)<br\s*/?>', '\n', str(raw or ''))

    return html.unescape(text).strip()


def mail_in_attach_url(said, sender_uid: str) -> str:
    """Рабочий адрес вложения из того, что прислал сайт. Нет вложения — пусто.

    Args:
        said: поле `Attachment` ответа сайта. `None` — вложения не было.
        sender_uid: номер **отправителя** на сайте.

    Returns:
        str: адрес, по которому файл вправду отдаётся. Пусто — вложения нет
        либо собрать адрес нечем.

    ## ⚠⚠ Ссылка, которую отдаёт сайт, не работает

    Приходит она в виде `…/content/attachments/<файл>.jpg` и отвечает `404` —
    и без cookie, и под сессией получательницы. Настоящий путь несёт **номер
    отправителя**: `…/content/attachments/<его uid>/<файл>.jpg`. Проверено на
    живом письме (Jann Kränzlin → STELA, 29.10.2026): 404 против 200 и 37 КБ.

    Та же грабля, что с `AttachmentName` у отправки: ответ сайта описывает не
    то, что сайт делает, и верить ему на слово нельзя.

    ⚠ Номер в присланном пути **не добавляем вслепую**: придёт однажды готовый
    адрес с номером — и мы вставили бы второй. Берём только имя файла.

    ⚠ Без номера отправителя адреса нет, и это не ошибка: письмо ляжет без
    вложения, а человек увидит его на самом сайте.
    """
    said = str(said or '').strip()
    uid = str(sender_uid or '').strip()

    if not said or not uid:
        return ''

    name = said.rstrip('/').rsplit('/', 1)[-1]
    if not name:
        return ''

    head = said[:said.rfind('/')] if '/' in said else ''
    # ⚠ Если номер в пути уже стоит, второй раз его не вставляем.
    if head.rstrip('/').endswith('/' + uid):
        return said

    return f'{head}/{uid}/{name}' if head else ''


async def mail_in_unread(site_id: int) -> dict:
    """Непрочитанные письма каждой анкеты сайта, **где они лежат** и их время.

    Returns:
        dict: `{profile_id: {'all': сколько непрочитанных,
        'fav': сколько из них от избранных,
        'last_at': когда пришло последнее письмо (UTC) или None,
        'fav_last_at': когда пришло последнее письмо **от избранного** (UTC)
        или None}}`.
        Анкет, у которых не было ни одного письма, в нём нет вовсе.

    ⚠ **Не только анкет с непрочитанными.** После прочтения значок не гаснет, а
    пульсирует двенадцать часов от последнего письма — окно решает страница
    (`FRESH_WINDOW_MS`), времени у неё нет. Поэтому отвечают и прочитанные
    анкеты, со счётом нулём и отметкой времени; страницы без писем не отвечают
    вовсе.

    ⚠ **`fav` нужен не для счёта, а для перехода.** Письмо от избранного
    показывается только на «Фавориты → Диалоги», от прочих — только на «Письма →
    Входящие» (`api.md`, §3.7.4). Значок в списке анкет вёл всегда во «Входящие», и
    для письма от избранного это был переход в пустоту: человек щёлкал по конверту
    с числом и попадал на «писем пока нет».

    ⚠ **`fav_last_at` — для значка вкладки «Фавориты → Диалоги»**: там считаются
    письма именно от избранных, и пульс после прочтения идёт от последнего
    *избранного* письма, а не от любого.

    Отдельной функцией и одним запросом: значок стоит в списке анкет, и спрашивать
    по анкете значило бы двадцать запросов на каждую отрисовку списка.
    """
    from src.dating.favorite import FAVORITE_STATES, FAVORITE_STATES_SQL

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT m.profile_id,'
            '       SUM(m.seen = 0) AS n,'
            '       SUM(m.seen = 0 AND EXISTS (SELECT 1 FROM favorite f'
            '                                  WHERE f.profile_id = m.profile_id'
            '                                    AND f.uid = m.uid'
            f'                                    AND f.state IN ({FAVORITE_STATES_SQL}))) AS fav,'
            '       MAX(m.created_at) AS last_at,'
            '       MAX(CASE WHEN EXISTS (SELECT 1 FROM favorite f'
            '                        WHERE f.profile_id = m.profile_id'
            '                          AND f.uid = m.uid'
            f'                          AND f.state IN ({FAVORITE_STATES_SQL}))'
            '         THEN m.created_at END) AS fav_last_at'
            '  FROM mail_in m'
            ' WHERE m.site_id = %s GROUP BY m.profile_id',
            (*FAVORITE_STATES, *FAVORITE_STATES, int(site_id)))
        rows = await db.fetchall()

    return {int(row['profile_id']): {'all': int(row['n'] or 0),
                                     'fav': int(row['fav'] or 0),
                                     'last_at': row['last_at'],
                                     'fav_last_at': row['fav_last_at']}
            for row in rows or []}


# ── Приватное ────────────────────────────────────────────────────────────────

async def _since(profile_id: int) -> str:
    """С какого времени спрашивать письма — в виде, который принимает сайт.

    ⚠ **От последнего известного минус запас**, а не «от сегодня»: у сайта
    `startDate` по умолчанию — сегодняшняя полночь, и вчерашние письма он не отдаст
    вовсе. Запас нужен на письмо, пришедшее в ту же секунду, что и прошлый заход.
    """
    async with mysql_get_db_async() as db:
        await db.execute('SELECT MAX(date_post) AS last FROM mail_in'
                         ' WHERE profile_id = %s', (int(profile_id),))
        row = await db.fetchone()

    last = (row or {}).get('last')
    since = (last - timedelta(minutes=MAIL_IN_OVERLAP_MIN)) if last \
        else (datetime_utc_now() - timedelta(days=MAIL_IN_FIRST_DAYS))

    return since.strftime('%Y-%m-%dT%H:%M:%S')


async def _known(profile_id: int) -> set:
    """Номера писем, которые уже лежат у нас."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT message_id FROM mail_in'
                         ' WHERE profile_id = %s', (int(profile_id),))
        rows = await db.fetchall()

    return {int(row['message_id']) for row in rows or []}


async def _body(profile: dict, base: str, secret: str,
                message_id: int, sender_uid: str = '') -> tuple[str, str]:
    """Текст письма и адрес его вложения. Возвращает `(текст, адрес)`.

    Args:
        profile: анкета-получательница.
        base: корень API сайта.
        secret: общий пароль анкет сайта.
        message_id: номер письма на сайте.
        sender_uid: номер **отправителя** — без него адрес вложения не собрать
            (`mail_in_attach_url`).

    ⚠ **Одно неудачное тело не должно ронять весь забор.** Письмо ляжет без текста
    и будет видно в списке; текст доедет следующим заходом, а до тех пор человек
    хотя бы знает, что письмо есть.
    """
    try:
        answer = await site_api_call(
            profile, base, secret,
            MAIL_IN_ONE_PATH.format(message_id=int(message_id)), method='GET',
            door=REQUEST_MAIL)
    except DatingSiteApiError as e:
        logger_info(f'[dating] тело письма #{message_id} не забралось: {e}')

        return '', ''

    # ⚠ Эмодзи к одному виду: письмо приходит тем же путём, что и всё снаружи.
    # ⚠ И из HTML в текст: сайт отдаёт тело с `<br/>` и сущностями (`&#39;`).
    text = text_emoji_same(
        mail_in_body_text(answer.get(MAIL_IN_BODY)))[:MAIL_IN_BODY_MAX]

    return text, mail_in_attach_url(answer.get(MAIL_IN_ATTACH), sender_uid)


async def _put(site_id: int, profile_id: int, message_id: int, row: dict,
               text: str, attach: str = '') -> None:
    """Кладёт письмо. `INSERT IGNORE` ловит гонку двух заходов разом.

    ⚠ `attach` — **уже рабочий адрес**, собранный `mail_in_attach_url`: тот,
    что прислал сайт, отвечает `404`. Чинить его у читателей было бы правилом
    в нескольких местах разом.
    """
    user = row.get(MAIL_IN_USER)
    user = user if isinstance(user, dict) else {}
    f = MAIL_IN_USER_FIELDS

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT IGNORE INTO mail_in'
            ' (site_id, profile_id, message_id, uid, name, photo, age, city,'
            '  country, body, attachment, date_post, is_replied)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)',
            (int(site_id), int(profile_id), int(message_id),
             str(user.get(f['uid']) or '')[:PEOPLE_UID_MAX],
             str(user.get(f['name']) or '')[:PEOPLE_NAME_MAX],
             str(user.get(f['photo']) or '')[:500],
             _int(user.get(f['age'])),
             str(user.get(f['city']) or '')[:PEOPLE_NAME_MAX],
             str(user.get(f['country']) or '')[:PEOPLE_NAME_MAX],
             str(text or ''),
             str(attach or '')[:500],
             _stamp(row.get(MAIL_IN_DATE)),
             1 if row.get(MAIL_IN_REPLIED) else 0))
        await db.connection.commit()


async def _talk_new(site_id: int, profile_id: int, row: dict) -> None:
    """Отмечает в ленте начало переписки с избранным: он написал впервые.

    ⚠ **Только избранные, и только первое письмо.** Вкладка «Фавориты → Диалоги»
    показывает переписку с ними, и счётчик у её названия отвечает на один вопрос:
    «кто-то из них заговорил?». Письмо от незнакомца — работа «Писем → Входящих»,
    и там свой вид события.

    ⚠ **Первым считается письмо, после которого писем стало одно.** Спросить «есть
    ли прежние» **до** записи здесь нельзя: `_put` уже отработал, а вставлял он
    `INSERT IGNORE` — повтор мы бы приняли за первое слово. Поэтому вопрос задаётся
    после и считает строки.

    Сбой ленты молчит: она подсказка, а не работа.
    """
    user = row.get(MAIL_IN_USER)
    user = user if isinstance(user, dict) else {}
    uid = str(user.get(MAIL_IN_USER_FIELDS['uid']) or '')
    if not uid:
        return

    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) AS n FROM mail_in'
                             ' WHERE profile_id = %s AND uid = %s',
                             (int(profile_id), uid))
            if int(((await db.fetchone()) or {}).get('n') or 0) != 1:
                return

            # ⚠ Тем же набором состояний, каким их отбирает сама вкладка: возьми
            # мы шире, счётчик считал бы разговор, которого в списке нет.
            await db.execute(
                'SELECT 1 FROM favorite WHERE profile_id = %s AND uid = %s'
                f'   AND state IN ({FAVORITE_STATES_SQL}) LIMIT 1',
                (int(profile_id), uid, *FAVORITE_STATES))
            if not await db.fetchone():
                return

        who = str(user.get(MAIL_IN_USER_FIELDS['name']) or '').strip() or uid
        feed_write(int(site_id), 'favtalk', f'Новый диалог: {who}',
                          int(profile_id))
    except Exception as e:
        logger_info(f'[dating] начало переписки с избранным не отметилось: {e}')


async def _touch_replied(profile_id: int, message_id: int, replied: bool) -> None:
    """Обновляет «ответили ли» у письма, которое уже лежит.

    ⚠ Только это поле: прочее у письма неизменно, а `seen` — наш признак, и сайт про
    него ничего не знает. Затри мы его ответом сайта — прочитанное письмо снова
    считалось бы новым.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'UPDATE mail_in SET is_replied = %s'
            ' WHERE profile_id = %s AND message_id = %s AND is_replied <> %s',
            (1 if replied else 0, int(profile_id), int(message_id),
             1 if replied else 0))
        await db.connection.commit()


def _fresh(value) -> bool:
    """Пришло ли письмо только что — в пределах `MAIL_IN_FRESH_SEC`.

    ⚠ По времени **сайта** (`DatePost`), а не по времени забора: письмо, привезённое
    сейчас, могло быть написано позавчера, и считать его свежим значило бы обещать
    во входящих то, чего человек там не увидит.
    """
    raw = _stamp(value)
    if not raw:
        return False

    try:
        when = datetime.strptime(raw, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return False

    return (datetime_utc_now().replace(tzinfo=None) - when).total_seconds() \
        <= MAIL_IN_FRESH_SEC


def _stamp(value) -> str:
    """Время сайта в вид MySQL. Не разобралось — `None`: пустая дата честнее
    выдуманной, а «сейчас» подставило бы письму чужой возраст."""
    raw = str(value or '').strip().replace('T', ' ')
    raw = raw.rstrip('Z').split('.')[0].split('+')[0].strip()

    return raw[:19] if len(raw) >= 19 else None


def _int(value) -> int:
    """Число из чужого ответа. Мусор — ноль: сайт вправе прислать что угодно."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
