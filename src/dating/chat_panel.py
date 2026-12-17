"""Сообщения чата из панели агентства: журнал сайта в нашу базу.

Где у конкретного сайта лежит журнал и каким форматом дат он говорит — **вопрос
драйвера сайта** (`site/site_import.py`, пятая грань): у панелей сети Goldenbride
это страница `userchatmessages` — список сообщений за диапазон: номер, время,
кто, кому, текст; у Step2Love такой страницы нет вовсе, и журнал разложен
ссылками на странице задач. Здесь — выбор драйвера, разбор приведённых строк и
запись. Сценарий у соседа (`чат: сообщения из панели` — имя тоже у драйвера)
остался дорогой для сайтов без заведённой панели.

## Зачем это, если сообщения ловит сокет

`src/dating/chat.py` держит вебсокет и складывает то, что приходит **пока
анкета подключена**. Это дырявый источник по природе: нет держателя — нет и
сообщений, а всё, что было до заведения учётки в панели, отсутствует вовсе.

Панель знает всё. Один прогон за неделю приносит переписку, которой у нас не было,
включая диалоги анкет, которые мы никогда не держали.

## ⚠ Отдельной таблицы под это нет намеренно

Сообщения ложатся в `dating_message` — туда же, куда пишет сокет. Иначе карточка
чата показывала бы половину переписки, а вторую половину пришлось бы подмешивать
вторым запросом и сортировать в Python.

Два различия при этом сохранены, и оба — колонкой `source`:

* **разные пространства номеров.** У сокета `message_uid` это ULID кадра, у панели
  свой числовой номер. Номера панели пишутся с приставкой (`panel:36594474`), и
  столкнуться им негде;
* **импорт не запускает автоответ.** Автоответчик берёт последнее неотвеченное
  входящее по собеседнику, и привезённая история выглядит для него свежей почтой.
  Отбор автоответа исключает `source = 'panel'` — ответы на привезённое отдельная
  задача (`answer.py`).

## Что считается «нашей стороной»

Панель показывает обе стороны переписки строками вида «181685 Semen Gorbunkov».
Своя сторона узнаётся по `site_uid` анкеты (`profile_.profile`): совпал
получатель — сообщение входящее, совпал отправитель — исходящее. Не совпал никто —
строка не про наши анкеты, и мы её пропускаем: панель агентства показывает всех, а
заводим мы у себя не всех.
"""

import json
import re
from datetime import datetime, timedelta

from datetime_.datetime_ import datetime_utc_now
from text_.text_emoji import text_emoji_same
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from src.dating.chat import chat_invites_to_history
from src.dating.feed import feed_write
from src.dating.people import people_name_case
from src.dating.scenario_field import scenario_field

from src.dating.message_twin import (message_twin_absent,
                                     message_twin_absent_args)
from src.dating.json_column import json_column_load
from src.dating.scenario import scenario_run
from src.dating.site_presence import site_presence
from src.dating.site.site_registry import site_registry_import
from src.dating.site_setting import site_setting
from src.rhapsody.rhapsody_api import RhapsodyError, rhapsody_api_scenario_find

# Имя шага, под которым сценарий отдаёт строки таблицы. Имя сценария у соседа —
# теперь у драйвера сайта (`site_import.py`): у разных сайтов сценарии разные.
CHAT_PANEL_FIELD = 'messages'

# Приставка к номеру сообщения. ⚠ Не украшение: `message_uid` общий с сокетом, и
# без неё числовой номер панели однажды сойдётся с чужим значением.
CHAT_PANEL_PREFIX = 'panel:'

# Сколько дней забираем по умолчанию. Неделя: панель отдаёт диапазон целиком, и
# запрашивать месяц ради вчерашних сообщений незачем — прогон стоит браузера.
CHAT_PANEL_DAYS = 7

# Предел диапазона в днях. Шире незачем: панель отдаёт таблицу целиком, и месяц
# переписки — это минуты прогона и десятки тысяч строк разбора.
CHAT_PANEL_DAYS_MAX = 60

# За сколько дней забирает **круг воркера**. Сутки, а не предел: круг идёт часто
# (по настройке сайта — от пяти минут), и брать неделю каждый раз значило бы
# привозить одно и то же по сотне раз. Историю забирают кнопкой, руками.
#
# ⚠ Сутки, а не «с прошлого раза»: панель отдаёт по датам, а не по времени, и
# сообщение, пришедшее в 00:05, при узком окне потерялось бы навсегда.
CHAT_PANEL_ROUND_DAYS = 1

# Окно «только новое» быстрого захода круга, секунды по времени сайта.
#
# ⚠⚠ Панель режет журнал **днями**, и страница за сутки приезжает целиком на
# каждом заходе. При заборе раз в 10 секунд (Ladadate, 30.11.2026 — пропущенные
# чаты) каждый заход заново перекладывал всю дневную переписку: ~200 `INSERT
# IGNORE` и столько же записей контактов в минуту на ровном месте. Быстрый заход
# теперь пишет только строки моложе этого окна; полный заход за сутки идёт своим
# сроком (`chat_hold.CHAT_PANEL_FULL_EVERY_SEC`) и подбирает отставшее.
# ⚠ Строка без разобранного времени не отсекается: потерять её хуже лишней записи.
CHAT_PANEL_NEW_SEC = 900

# Сколько его реплике (по часам сайта) можно опоздать к нам, чтобы лечь временем
# приёма, если наш ответ по часам сайта уже стоит после неё (`_late_at`).
# ⚠ Больше окна быстрого захода не нужно: опоздание — это забор и тик, секунды.
CHAT_PANEL_LATE_SEC = 600

# Пределы столбцов `message`. Режем при разборе, а не при записи: обрезанное
# молча — то же враньё, только позже.
CHAT_PANEL_UID_MAX = 32
CHAT_PANEL_NAME_MAX = 190
CHAT_PANEL_MSG_UID_MAX = 64

# Какое сообщение считаем свежим. Час: круг ходит от пяти минут, и привезённое за
# последний час — это то, что человек и правда мог пропустить, пока не смотрел.
# Всё, что старше, — догон истории, а не событие.
CHAT_PANEL_FRESH_SEC = 3600

# Сколько разговоров отмечаем в ленте за один заход импорта. ⚠ Кольцо ленты
# тридцать строк **на все виды событий**: без потолка один заход вытеснил бы из
# неё и отправку, и ошибки.
CHAT_PANEL_TALKS_MAX = 5

# Сколько привезённых реплик докладываем соседу в историю за один заход.
#
# ⚠⚠ Потолок нужен не ради соседа, а ради захода: ручной импорт берёт до
# шестидесяти дней и приносит тысячи строк, а доклад — запрос на каждую. Круг
# ходит от минуты и привозит единицы, так что ему потолок не мешает вовсе.
#
# ⚠ Берутся **самые свежие**: лента агента и так показывает последние реплики,
# и месячный хвост в неё не попадёт, сколько его ни докладывай.
CHAT_PANEL_HISTORY_MAX = 50

# Номер собеседника из ячейки. Панель кладёт в неё ссылку с номером и имя рядом:
# «181685 Semen Gorbunkov». Номер берётся из отдельного поля сценария, а это —
# запасной путь, если ссылки в ячейке не окажется.
CHAT_PANEL_UID_RE = re.compile(r'\d+')

# Что разрешено в готовом ключе строки (поле `uid`, см. `chat_panel_rows`). Ключ
# уезжает в `message_uid` — столбец, по которому стоит уникальный ключ, — и
# пускать в него что попало со страницы сайта нельзя.
CHAT_PANEL_KEY_BAD = re.compile(r'[^0-9A-Za-z:_-]')


def chat_panel_rows(extract: dict, profiles: dict) -> list[dict]:
    """Строки панели — в записи `message`.

    Args:
        extract: `extract` прогона сценария.
        profiles: `site_uid` анкеты → её `id` у нас. По нему и определяется, какая
            сторона наша.

    Returns:
        list: записи `{profile_id, sender_uid, sender_name, text, message_uid,
        direction, sent_at}`. `sender_uid` — **собеседник**, а не автор: так же
        устроен сокет, и на этом держится группировка диалогов в карточке.

    ⚠ **`sender_uid` у исходящего — тоже собеседник.** Название столбца обманчиво,
    но менять его нельзя: по нему собран индекс диалога и группировка карточки
    (`profile_view.py`). Здесь это значит «с кем разговор», и исходящее
    сообщение попадает в тот же диалог, что и входящее.

    ## ⚠⚠ Ключ строки: `number` у письма, `uid` у реплики чата

    У письма в панели **есть свой номер** — им и ключуется строка. У реплики
    чата своего номера нет вовсе: номер есть у **сессии** (`Чат #738476`), а
    реплики внутри неё ничем не подписаны. Собрать ключ может только тот, кто
    видел страницу, — драйвер сайта; он и кладёт готовое в поле `uid`
    (`738476-3`: сессия и место реплики в ней).

    ⚠ Поэтому `uid` **не идёт через `_digits`**: та берёт первое число, и
    `738476-3` превратилось бы в `738476` — один ключ на всю сессию, то есть
    одна реплика из разговора вместо всех. Сверка `uid` — свой разбор
    (`_key`), и он запрещает лишние знаки, а не вырезает число.
    """
    rows = scenario_field(extract, CHAT_PANEL_FIELD)
    if not isinstance(rows, list):
        return []

    found, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue

        message_uid = (_key(scenario_field(row, 'uid'))
                       or _digits(scenario_field(row, 'number')))
        if not message_uid or message_uid in seen:
            continue

        from_uid = (_digits(scenario_field(row, 'from_uid'))
                    or _digits(scenario_field(row, 'from')))
        to_uid = (_digits(scenario_field(row, 'to_uid'))
                  or _digits(scenario_field(row, 'to')))

        # Чья это переписка и в какую сторону. Обе стороны могут оказаться нашими
        # анкетами — панель показывает и такое; считаем это входящим для
        # получателя: именно ему сообщение и пришло.
        if to_uid in profiles:
            profile_id, direction = profiles[to_uid], 'in'
            partner_uid, partner_cell = from_uid, scenario_field(row, 'from')
        elif from_uid in profiles:
            profile_id, direction = profiles[from_uid], 'out'
            partner_uid, partner_cell = to_uid, scenario_field(row, 'to')
        else:
            # Строка не про наши анкеты: панель агентства показывает всех, а
            # заводим мы у себя не всех. Это не ошибка разбора.
            continue

        text = _text(scenario_field(row, 'text'),
                     scenario_field(row, 'text_title'))
        if not text:
            continue

        seen.add(message_uid)
        found.append({
            'profile_id': profile_id,
            'sender_uid': str(partner_uid)[:CHAT_PANEL_UID_MAX],
            'sender_name': people_name_case(
                _name(partner_cell, partner_uid))[:CHAT_PANEL_NAME_MAX],
            'text': text,
            'message_uid': (CHAT_PANEL_PREFIX
                            + message_uid)[:CHAT_PANEL_MSG_UID_MAX],
            'direction': direction,
            'sent_at': _when(scenario_field(row, 'when')),
            # Снимки реплики `[{thumb, src}]` — у драйверов, которые их видят
            # (Luxee); прочие поле не кладут, и строка ложится без снимков.
            'media': row.get('media') if isinstance(row.get('media'), list) else [],
        })

    return found


async def chat_panel_import(site_id: int, days: int, fresh_sec: int = 0) -> dict:
    """Забирает переписку сайта из панели и кладёт в базу.

    Общая на два вызова: ручку панели («Забрать сообщения») и круг воркера, который
    делает это сам по настройке сайта. ⚠ **Одной функцией, а не двумя**: разойдись
    они — и автоматический импорт однажды стал бы разбирать ответ иначе, чем
    ручной, а заметить это было бы нечем.

    Returns:
        dict: `status` (`ok` | `error`), `total` — сколько строк отдала панель,
        `ours` — сколько из них про наши анкеты, `added`/`same`/`contacts` —
        сколько записалось, `from`/`to` — за какой диапазон, `error` — причина
        отказа, `warn` — чего недосчитались при удачном в целом заходе.

        ⚠ **Отказ здесь — значение, а не исключение.** Кругу воркера нельзя падать
        из-за того, что у сайта не заведён сценарий: он обходит все сайты подряд, и
        первый ненастроенный лишил бы импорта остальные. Ручка превращает эти
        причины в свои коды сама.

        ⚠⚠ `warn` при `status = 'ok'` — **не противоречие**: у сайта источников
        журнала бывает несколько (у Step2Love их два — история чата и списки
        писем), и беда одного не отменяет работу другого. Молчать о ней нельзя:
        сломанный источник чинить будет некому.

    Args:
        fresh_sec: больше нуля — писать только строки моложе стольких секунд
            (быстрый заход круга, `CHAT_PANEL_NEW_SEC`); ноль — всё за `days`.
            ⚠ Читается страница всё равно за сутки: панель режет днями.
    """
    site_id = int(site_id or 0)
    days = int(days)

    empty = {'status': 'error', 'total': 0, 'ours': 0, 'added': 0, 'same': 0,
             'contacts': 0, 'from': '', 'to': '', 'warn': ''}

    if not site_id:
        return {**empty, 'error': 'не выбран сайт'}

    if days < 1 or days > CHAT_PANEL_DAYS_MAX:
        return {**empty, 'error': f'диапазон от 1 до {CHAT_PANEL_DAYS_MAX} дней'}

    # Анкеты спрашиваем **до** прогона: без них разбирать нечего, и гонять браузер
    # сорок секунд ради ответа, который некуда положить, незачем.
    profiles = await chat_panel_profiles(site_id)
    if not profiles:
        return {**empty,
                'error': 'у сайта нет анкет с номером на сайте — сперва импортируйте анкеты'}

    # Драйвер сайта отвечает и за формат дат (панели понимают свои: Goldenbride —
    # `дд.мм.гггг`, Step2Love — `гггг-мм-дд`; на чужой формат панель молча
    # подставляет свой срок), и за то, где у неё журнал, и за имя сценария.
    driver = site_registry_import(await site_presence(site_id))

    today = datetime_utc_now()
    date_from = (today - timedelta(days=days)).strftime(driver.date_fmt())
    date_to = today.strftime(driver.date_fmt())

    # ⚠ **Панель настроена, и драйвер знает, где в ней журнал — читаем ручкой, а
    # не сценарием.** Разница замерена: 0,3 секунды против сорока, и главное — без
    # вкладки Chromium у соседа. Круг ходит от пяти минут, и сорок секунд браузера
    # на заход означали бы, что пул вкладок занят нами почти всё время
    # (`panel_fetch.py`).
    #
    # ⚠ Это **не запасной путь, а выбор по настройке**. Сайт без `admin_url`
    # (панель не заведена) идёт сценарием, как и раньше, — и молчаливого перехода
    # с одного на другой нет: иначе сломанная сессия выглядела бы медленной
    # работой, а не поломкой.
    #
    # ⚠ **`has_journal()` — вторая половина условия, и она родилась из 404.**
    # Панель Step2Love была заведена и жива, а страницы журнала у неё нет вовсе:
    # прежнее условие ходило за ней каждые пять минут и получало 404 там, где
    # панель была права. Панель без понятной драйверу страницы — теперь сценарий,
    # а не выдуманный путь.
    if await chat_panel_journal_ready(site_id, driver):
        return await _import_by_driver(driver, site_id, profiles,
                                       date_from, date_to, empty, fresh_sec)

    scenario_name = driver.scenario_name()

    try:
        scenario = await rhapsody_api_scenario_find(site_id, scenario_name)
    except RhapsodyError as e:
        return {**empty, 'error': str(e)}

    if not scenario:
        return {**empty, 'error': f'у сайта нет сценария «{scenario_name}»'}

    # Общей дверью (`scenario_run`): она пишет прогон в журнал прогонов.
    # Анкеты у импорта нет — он идёт по сайту целиком, и приписывать прогон одной
    # из привезённых анкет было бы враньём.
    #
    # `account_id = 0` — «все анкеты»: панель так и подписывает первый пункт
    # селекта. Спрашивать по одной значило бы двадцать прогонов вместо одного.
    try:
        run = await scenario_run(
            scenario, site_id, 0, '',
            {'account_id': '0', 'date_from': date_from, 'date_to': date_to}, {},
            keep_session=False)
    except RhapsodyError as e:
        return {**empty, 'from': date_from, 'to': date_to, 'error': str(e)}

    if str(run.get('status')) == 'error':
        return {**empty, 'from': date_from, 'to': date_to,
                'error': f"сценарий встал на шаге {run.get('step_no')}: "
                         f"{run.get('error')}"}

    extract = run.get('extract') or {}
    rows = _rows_fresh(chat_panel_rows(extract, profiles), fresh_sec)
    saved = await chat_panel_save(rows)

    # У сценарной дороги источник один — прогон, — и «прочиталось наполовину» у
    # неё не бывает: либо `extract` приехал, либо прогон встал на шаге.
    return {'status': 'ok',
            'total': len(scenario_field(extract, CHAT_PANEL_FIELD) or []),
            'ours': len(rows),
            'from': date_from, 'to': date_to, 'error': '', 'warn': '', **saved}


async def chat_panel_journal_ready(site_id: int, driver=None) -> bool:
    """Идёт ли сайт панельной дорогой: драйвер знает её журнал, панель заведена.

    ⚠ **Одна читалка на импорт и на ручку `chat/ready`**: кнопка и дело должны
    решать одинаково, и вторая копия условия разъехалась бы с первой в тот день,
    когда у сайта поменяется `admin_url`.

    ⚠ `has_journal()` — не вежливость: панель может быть заведена и жива, а
    журнал в ней — тот, что драйвер не умеет читать (базовый), и без этой
    половины кнопка зажигалась бы над дорогой, по которой импорт идёт в отказ.
    """
    driver = driver or site_registry_import(await site_presence(site_id))

    return driver.has_journal() and await _panel_ready(site_id)


async def chat_panel_profiles(site_id: int) -> dict:
    """`site_uid` анкет сайта → их номер у нас.

    Номер на сайте лежит в JSON-столбце `profile`, а не своей колонкой: так его
    кладёт импорт анкет (`import_.py`). Анкеты без него в отборе не
    участвуют — сопоставить их строкам панели нечем.
    """
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id, profile FROM profile WHERE site_id = %s',
                         (int(site_id),))
        rows = await db.fetchall()

    found = {}
    for row in rows:
        site_uid = str((json_column_load(row['profile']) or {}).get('id') or '').strip()
        if site_uid:
            found[site_uid] = int(row['id'])

    return found


async def chat_panel_save(rows: list) -> dict:
    """Кладёт сообщения и заводит недостающих собеседников.

    Returns:
        dict: `added` — сколько новых, `same` — сколько уже было, `contacts` —
        скольким собеседникам завели карточку.

    ⚠ **Повторы пропускаются молча** (`INSERT IGNORE` по паре анкета + номер).
    Импорт за пересекающиеся диапазоны — обычное дело: человек нажимает кнопку
    дважды, круг забирает неделю поверх вчерашней недели. Ловить это отказом
    значило бы запрещать нормальную работу.

    ⚠ **`is_read = 1` у привезённых.** Импорт это догон журнала, а не доставка:
    пометь мы недельную историю непрочитанной, панель зажглась бы счётчиками по
    всем диалогам разом, и человек не отличил бы новое от привезённого.

    Собеседник заводится, если его ещё нет: без карточки строка в диалогах
    осталась бы без имени и фотографии. Заводим только имя и номер — остальное
    (фото, возраст, город) панель не даёт, и выдумывать его нечем.
    """
    added, contacts, fresh = 0, 0, 0

    # Реплики, которые лягут и которые надо доложить соседу в историю. Копим, а
    # докладываем **после** записи: доклад ходит по сети, а держать на это время
    # открытую запись в базу — верный способ упереться в чужой таймаут.
    told: list = []

    # Кладём по времени, от старых к свежим. Порядок показа от этого не зависит —
    # карточка чата сортирует по `created_at` (`profile_view.py`), — но
    # реплики, пришедшиеся на одну секунду, различаются только по `id`, и пусть он
    # идёт туда же, куда время: у панели время с точностью до секунды.
    rows = sorted(rows, key=lambda row: row['sent_at'] or '')

    # Пары «анкета — человек», у которых появилась свежая входящая реплика:
    # по ним поднимется значок у вкладки «Диалоги» (`_talks_feed`).
    talks: dict[tuple, str] = {}

    # ⚠⚠ **Пары, у которых разговора ещё не было** — им перенесём инвайты.
    #
    # Спрашиваем **до** вставки: после неё все пары выглядят говорившими, и
    # отличить начало разговора от продолжения будет нечем.
    fresh_pairs = await _talks_new(rows)

    async with mysql_get_db_async() as db:
        for row in rows:
            if row['sender_uid']:
                await db.execute(
                    'INSERT INTO contact (profile_id, uid, name) VALUES (%s, %s, %s)'
                    ' ON DUPLICATE KEY UPDATE name = IF(name = %s, VALUES(name), name)',
                    (row['profile_id'], row['sender_uid'], row['sender_name'], ''))
                # `rowcount` у вставки — 1, у обновления — 2, у «ничего не
                # изменилось» — 0. Считаем только заведённых.
                contacts += 1 if db.rowcount == 1 else 0

            # ⚠⚠ **`SELECT … WHERE NOT EXISTS`, а не `VALUES`** — и вот зачем.
            #
            # Наше исходящее уже лежит в таблице: его записала отправка
            # (`send.py`), своей строкой с ULID. Журнал сайта возвращает ту же
            # реплику со своим номером — `panel:52447706`, — и `INSERT IGNORE`
            # повтором её не считает: ключ `анкета + message_uid` у них разный.
            # Так в переписке появлялась вторая строка того же сообщения.
            #
            # ⚠ Собеседнику при этом уходило **одно** сообщение: у журнала сайта
            # двойников нет, двоилась только наша таблица.
            #
            # Проверка стоит **внутри вставки**, а не отдельным запросом: между
            # ними успевает пройти другой заход импорта, и дубль появился бы ровно
            # в ту щель, которую мы закрываем.
            #
            # `INSERT IGNORE` остаётся: он ловит **свой** повтор — тот же номер
            # панели из пересекающихся диапазонов, — а это другой случай.
            #
            # ⚠⚠ Его реплика, опоздавшая к нам **после** нашего ответа, ложится
            # временем приёма, а не сайта (`_late_at`): иначе по часам сайта она
            # старше нашего ответа, пара выглядит отвеченной, и вопрос остаётся
            # без ответа навсегда (Frode → Yana, 30.11.2026: «Why sad?»).
            # Время правится и в самой строке: дальше по ней докладывают соседу
            # (`said_at`), и агент тоже должен видеть вопрос после своего ответа.
            sent_at = await _late_at(db, row)
            row['sent_at'] = sent_at
            await db.execute(
                'INSERT IGNORE INTO message'
                ' (profile_id, sender_uid, sender_name, text, message_uid, direction,'
                '  is_read, source, created_at, media)'
                # Не разобралось время — ставим время импорта: потерять сообщение
                # из-за неожиданного формата даты хуже, чем показать его не тем часом.
                " SELECT %s, %s, %s, %s, %s, %s, 1, 'panel',"
                " COALESCE(NULLIF(%s, ''), NOW()), %s"
                ' FROM DUAL WHERE 1 = 1'
                + message_twin_absent(row['direction']),
                (row['profile_id'], row['sender_uid'], row['sender_name'], row['text'],
                 row['message_uid'], row['direction'], sent_at,
                 json.dumps(row['media']) if row.get('media') else None)
                # ⚠ Значения условия собирает **само правило**: текст уходит в
                # него несколько раз, и счёт глазами сдвигался бы молча при
                # первой же правке условия. Направление туда не идёт — от него
                # зависит сам допуск, и оно вшито в текст запроса.
                + message_twin_absent_args(
                    row['profile_id'], row['sender_uid'], row['text'],
                    row['sent_at']))
            if db.rowcount:
                added += 1
                # ⚠⚠ **Доложить соседу — то, что реально легло.** Строка легла
                # значит, что у нас её не было; не было у нас — не было и у
                # него, потому что все прочие дороги кладут её обеим сторонам
                # разом. На этом и держится защита от дубля в истории.
                #
                # Докладываем **входящие**: наше исходящее у соседа пишет та
                # дорога, которая его сочинила, а привезённая копия — близнец
                # (`chat_history.py`, раздел про исходящие).
                if row['direction'] == 'in':
                    told.append(row)
                # ⚠⚠ **Первый ответ — момент, когда приглашения становятся
                # диалогом.** Инвайты в переписку не пишутся при отправке: пока
                # человек молчит, разговора нет. Ответил — и последние из них
                # нужны, чтобы понять, **на что** он ответил.
                #
                # То же правило и тот же код, что у сокета (`chat.py`), и сюда его
                # пришлось добавить отдельно: у сайта без сокета — а это LadaDate,
                # весь наш прод — реплики приходят только этой дорогой, и перенос
                # не срабатывал никогда. На проде не нашлось **ни одного**
                # сообщения с `source = 'invite'`.
                pair = (int(row['profile_id']), str(row['sender_uid']))
                if row['direction'] == 'in' and pair in fresh_pairs:
                    fresh_pairs.discard(pair)
                    await chat_invites_to_history(db, pair[0], pair[1])
                # ⚠ Считаем **свежие отдельно**, и это не украшение отчёта.
                # «Привезено 5» значит «пять строк, каких у нас не было», а импорт
                # берёт сутки назад: почти всегда это старая переписка, которую мы
                # просто не видели. Назови её «новыми сообщениями» — и человек
                # пойдёт искать в диалогах то, чего там нет: на это и пожаловались,
                # открыв «Чат → Диалоги» и увидев реплики недельной давности.
                if _fresh(row.get('sent_at')):
                    fresh += 1
                    # ⚠ Пары копим **по свежим входящим**: по ним поднимется
                    # значок у вкладки «Диалоги» (см. ниже).
                    if row['direction'] == 'in' and row['sender_uid']:
                        talks[(int(row['profile_id']), str(row['sender_uid']))] = \
                            str(row['sender_name'] or row['sender_uid'])

        await db.connection.commit()

    await _told(told)
    await _talks_feed(talks)

    return {'added': added, 'fresh': fresh, 'same': len(rows) - added,
            'contacts': contacts}


async def _told(rows: list) -> None:
    """Докладывает привезённые реплики соседу — в историю разговора.

    ## ⚠⚠⚠ Зачем: у сайта без сокета агент не видел разговора вовсе

    В `companion_session` вели две дороги — прогон workflow и приём реплики
    сокетом, — и обе мимо импорта. У Step2Love сокета нет ни одного, и история
    пары состояла ровно из той реплики, на которую агент отвечал прямо сейчас:
    ни своего зачина, ни прежних его слов он не видел. Поймано живьём на паре
    Anastasiya ↔ Semen — агент ответил «I'm glad you wrote» человеку, которому
    написали первыми мы.

    ⚠ Докладываем **самые свежие** и не больше потолка: лента агента показывает
    последние реплики, и месячный хвост в неё не попадёт, сколько его ни вози, а
    стоит он запроса на строку.

    ⚠ Порядок — хронологический: у соседа лента строится по времени реплики, и
    доклад вразнобой читался бы разговором вразнобой.

    ⚠ Неудача одной строки не уносит остальные: дверь доклада сама не бросает,
    а пишет в журнал.
    """
    from src.dating.chat_history import chat_history_incoming

    take = sorted(rows, key=lambda one: one.get('sent_at') or '')[-CHAT_PANEL_HISTORY_MAX:]

    if len(rows) > len(take):
        logger_info(f'[dating] в историю соседа доложено {len(take)} реплик из '
                    f'{len(rows)} — остальные старше потолка захода')

    for row in take:
        if row.get('media'):
            row = await _history_shot(row)
        await chat_history_incoming(int(row['profile_id']), row)


async def _history_shot(row: dict) -> dict:
    """Его реплика со снимком — соседу с описанием снимка, а не словом «[photo]».

    ⚠⚠ История у соседа пишется **здесь**, один раз: доложи мы «[photo]», агент
    и через десять реплик помнил бы снимок пустым словом. Поэтому снимок
    описывается до доклада (`message_vision.py`); не вышло — уходит как есть,
    молчание зрения разговор не держит.
    """
    from src.dating.message_vision import message_vision_line, message_vision_run

    try:
        await message_vision_run(profile_id=int(row['profile_id']), uid=str(row['sender_uid']))
        async with mysql_get_db_async() as db:
            await db.execute('SELECT text, media FROM message'
                             ' WHERE profile_id = %s AND message_uid = %s',
                             (int(row['profile_id']), str(row['message_uid'])))
            got = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] снимок реплики для истории не описался: {e}')
        return row

    return {**row, 'text': message_vision_line(got['text'], got['media'])} if got else row


async def _panel_ready(site_id: int) -> bool:
    """Есть ли у сайта заведённая админ-панель. Она и решает, чем забирать."""
    from src.dating.panel import PANEL_URL_SETTING
    return bool(await site_setting(site_id, PANEL_URL_SETTING))


async def _talks_new(rows: list) -> set:
    """Пары, у которых входящих реплик у нас ещё нет: им переносятся инвайты.

    ⚠ **Спрашиваем одним запросом на весь заход**, а не по паре: импорт привозит
    сотни строк, и вопрос «говорили ли уже» у них общий.

    ⚠ Сбой чтения отвечает пустым множеством — то есть «все пары уже говорили», и
    перенос не делается. Лишний перенос вклинил бы приглашения в середину давнего
    разговора; пропущенный стоит того, что автоответ увидит реплику без повода, и
    следующий импорт это исправит.
    """
    pairs = {(int(row['profile_id']), str(row['sender_uid']))
             for row in rows
             if row.get('direction') == 'in' and row.get('sender_uid')}
    if not pairs:
        return set()

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT DISTINCT profile_id, sender_uid FROM message'
                " WHERE direction = 'in' AND (%s)"
                % ' OR '.join(['(profile_id = %s AND sender_uid = %s)'] * len(pairs)),
                tuple(one for pair in pairs for one in pair))
            talked = {(int(row['profile_id']), str(row['sender_uid']))
                      for row in await db.fetchall() or []}
    except Exception as e:
        logger_info(f'[dating] начатые разговоры не спросились: {e}')

        return set()

    return pairs - talked


async def _talks_feed(talks: dict) -> None:
    """Отмечает в ленте разговоры, где только что появилась реплика.

    ## ⚠⚠ Зачем это здесь, а не только у сокета

    Значок у вкладки «Диалоги» поднимает событие `talk`, а писал его один лишь
    держатель сокетов (`chat._talk_new`). Сайтам без сокета — а это LadaDate,
    весь наш прод — реплики привозит **импорт из панели**, и значок у них не
    поднимался никогда: механизм был, кормить его было некому.

    Поймано глазами: в «Чат → Диалоги» появился ответ Семёна Горбункова, а полоса
    вкладок молчала.

    ## ⚠⚠ Почему не на всё привезённое

    Импорт берёт сутки назад и привозит сотни строк разом, включая переписку
    месячной давности: отметь мы каждую — лента заполнилась бы «новыми диалогами»
    годичной давности, а кольцо у неё тридцать строк на все виды событий.

    Поэтому отмечаются только **свежие** реплики (`_fresh`, час по времени сайта)
    и **по одной на пару**: пять реплик подряд от одного человека — это один
    разговор, о котором стоит сказать один раз.

    ⚠ **Потолок на заход.** Даже свежих пар бывает много (панель молчала час,
    потом отдала всё разом), а кольцо одно на все события: полтора десятка
    разговоров вытеснили бы из него отправку и ошибки.

    ⚠ Сбой ленты молчит: она подсказка, а не работа. Не записалось — реплики всё
    равно легли, и разговор виден на своей вкладке.
    """
    if not talks:
        return

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT id, site_id FROM profile WHERE id IN (%s)'
                % ', '.join(['%s'] * len({one[0] for one in talks})),
                tuple({one[0] for one in talks}))
            sites = {int(row['id']): int(row['site_id'])
                     for row in await db.fetchall() or []}

        for (profile_id, _), who in list(talks.items())[:CHAT_PANEL_TALKS_MAX]:
            site_id = sites.get(int(profile_id)) or 0
            if site_id:
                feed_write(site_id, 'talk', f'Новое в диалоге: {who}', profile_id)
    except Exception as e:
        logger_info(f'[dating] разговоры из панели не отметились: {e}')


# ── Приватное ────────────────────────────────────────────────────────────────

def _fresh(sent_at) -> bool:
    """Пришло ли сообщение только что — в пределах `CHAT_PANEL_FRESH_SEC`.

    ⚠ Считаем по времени **сайта** (`sent_at`), а не по времени импорта: повторный
    заход иначе делал бы недельную реплику свежей.

    ⚠⚠ **Это счёт для отчёта и значка, а не запрет отвечать.** Рядом когда-то стоял
    порог свежести у отбора автоответа — его убрали: ответ на реплику **один**
    (`is_answered` закрывает пару), и возраст повода отвечать не мешает. Здесь же
    свежесть нужна затем, чтобы «привезено 5» не читалось как «пять новых
    сообщений», когда это старая переписка, которую мы просто не видели.
    """
    if not sent_at:
        return False

    try:
        when = datetime.strptime(str(sent_at)[:19], '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return False

    return (datetime_utc_now().replace(tzinfo=None) - when).total_seconds() \
        <= CHAT_PANEL_FRESH_SEC


def _key(value) -> str:
    """Готовый ключ строки — как есть, если в нём нет лишних знаков.

    Такой ключ приносит драйвер сайта для того, у чего своего номера в панели
    нет (реплики чата: номер есть у сессии, у реплики — нет). Поэтому здесь
    **сверка, а не вырезание числа**: вырежи мы первое число из `738476-3`, и
    все реплики сессии получили бы один ключ на всех — то есть в базу легла бы
    ровно одна из них, молча.

    Чужой знак — не повод чинить ключ догадкой: строка просто остаётся без
    готового ключа и ключуется прежним путём (`number`), а не ложится под
    испорченным именем.
    """
    text = str(value or '').strip()

    return '' if not text or CHAT_PANEL_KEY_BAD.search(text) else text


def _digits(value) -> str:
    """Номер из ячейки: сама ссылка или первое число в тексте."""
    text = str(value or '').strip()
    if text.isdigit():
        return text

    match = CHAT_PANEL_UID_RE.search(text)

    return match.group(0) if match else ''


def _name(cell, uid: str) -> str:
    """Имя из ячейки «181685 Semen Gorbunkov» — без номера в начале.

    Режем по номеру, а не по первому пробелу: у имён пробелы бывают («Semen
    Gorbunkov»), и деление по пробелу оставило бы половину имени.
    """
    text = ' '.join(str(cell or '').split())
    if uid and text.startswith(uid):
        text = text[len(uid):]

    return text.strip()


def _text(body, title) -> str:
    """Текст сообщения: из ячейки или из её подсказки — что длиннее.

    ⚠ Сайт кладёт полную строку в `title`, а в теле она может быть обрезана
    вёрсткой. Какая длиннее, заранее не известно, и брать «правильную» наугад
    значило бы терять хвост длинных сообщений через раз.
    """
    body, title = str(body or '').strip(), str(title or '').strip()

    # ⚠⚠ Эмодзи к одному виду. Панель отдаёт их номером в пять шестнадцатеричных
    # цифр, а её разборщик читает четыре: 😉 приезжает парой «ὠ9». Текст при этом
    # не ломается — он просто становится другим, и наша же реплика, вернувшаяся
    # из журнала сайта, перестаёт совпадать с той, что мы отправили.
    return text_emoji_same(title if len(title) > len(body) else body)


def _when(value) -> str:
    """Время из панели. Она подписывает колонку «Date UTC» — значит перевод не нужен.

    Не разобралось — пусто, и запись ляжет с временем импорта: потерять сообщение
    из-за неожиданного формата даты хуже, чем показать его не тем часом.

    ⚠⚠ Секунд у панели бывает **нет**: LadaDate с 13.12.2026 пишет
    `2026-12-14 05:14`, и такая строка ложилась временем импорта — копия нашей
    реплики, привезённая через пять минут, не узнавалась близнецом и стояла в
    окне вторым экземпляром (Yulia → Pierre, 14.12.2026). Берётся **конец**
    минуты, но не позже «сейчас»: начало сделало бы его реплику старше
    настоящей до 59 с — старше нашего ответа в ту же минуту, и пара выглядела
    бы отвеченной; быстрый ответ, считающий срок по часам сайта, срабатывал бы
    раньше. Позже настоящей она не станет: панель не показывает будущего.
    Допуск близнеца — минуты, лишние секунды он переносит.
    """
    text = ' '.join(str(value or '').split())
    if len(text) == 16 and text[4] == '-' and text[13] == ':':
        now = datetime_utc_now().strftime('%Y-%m-%d %H:%M:%S')
        text = min(text + ':59', now)

    if len(text) == 19 and text[4] == '-' and text[13] == ':':
        return text

    if text:
        logger_info(f'[dating] время сообщения панели не разобралось: {text[:40]!r}')

    return ''


async def _import_by_driver(driver, site_id: int, profiles: dict, date_from: str,
                            date_to: str, empty: dict, fresh_sec: int = 0) -> dict:
    """Забор журнала панельной дорогой: страницу читает драйвер, пишем мы.

    ⚠ **Своего входа не делает и драйвер тоже.** Сессию держит круг панели
    (`panel_round.py`), и вход отсюда означал бы два входа наперегонки,
    когда за таблицами придут двое. Протухшая сессия — отказ с причиной: круг
    поднимет её в свой срок, а мы скажем правду вместо тихой пустоты.

    Где страница, какие у неё параметры и как зовутся столбцы — у драйвера сайта
    (`site/site_import.py`): здесь только привод строк к записи `message`.

    ⚠⚠ **`warn` — не то же, что `error`, и путать их нельзя.** `error` значит
    «не забрали ничего», и заход неудачен. `warn` значит «забрали не всё»: у
    сайта источников журнала бывает несколько (у Step2Love их два), и беда
    одного не отменяет работу другого. Обе строки доходят до человека, но
    первая останавливает заход, а вторая — нет.
    """
    from src.dating.panel_fetch import DatingPanelFetchError

    try:
        total, cells, why = await driver.journal_rows(site_id, profiles,
                                                      date_from, date_to)
    except DatingPanelFetchError as e:
        return {**empty, 'from': date_from, 'to': date_to, 'error': str(e)}

    every = chat_panel_rows({CHAT_PANEL_FIELD: cells}, profiles)
    rows = _rows_fresh(every, fresh_sec)
    saved = await chat_panel_save(rows)

    # ⚠ После записи, а не после чтения: драйвер, помнящий место чтения,
    # ставит отметку здесь — упади запись, и следующий заход прочтёт то же.
    # ⚠⚠ И с ключами, которые быстрый заход **отбросил** по свежести: они не
    # легли, и отметка поверх них спрятала бы их от полного захода навсегда
    # (LadaDate 17.12.2026: 17 реплик отмечены прочитанными, не легла ни одна).
    await driver.journal_saved(site_id, skipped={row['message_uid'] for row in every}
                               - {row['message_uid'] for row in rows})

    return {'status': 'ok', 'total': total, 'ours': len(rows),
            'from': date_from, 'to': date_to, 'error': '', 'warn': why, **saved}


def _rows_fresh(rows: list, fresh_sec: int) -> list:
    """Только строки моложе `fresh_sec` по времени сайта; ноль — все.

    ⚠ Без времени (`sent_at` пуст) строка остаётся: см. `CHAT_PANEL_NEW_SEC`.
    """
    if int(fresh_sec or 0) <= 0:
        return rows

    edge = (datetime_utc_now() - timedelta(seconds=int(fresh_sec))).strftime(
        '%Y-%m-%d %H:%M:%S')

    return [row for row in rows if not row.get('sent_at') or row['sent_at'] >= edge]


async def _late_at(db, row: dict) -> str:
    """Время его реплики для записи: сайта — или нашего приёма, если опоздала.

    Опоздавшей считается **его** свежая реплика (моложе `CHAT_PANEL_LATE_SEC` по
    часам сайта), после которой по тем же часам уже стоит **наш** ответ, ушедший
    из панели сам (`http`/`socket`): его писали, не видя её. Ответ оператора из
    панели (`panel`) её видел и закрывает честно; быстрый (`quick`) и инвайт —
    не ответы. ⚠ Старое не трогаем: после простоя круг привозит часы переписки,
    и поднять её «на сейчас» значило бы отвечать на вчерашнее.
    """
    at = str(row.get('sent_at') or '')
    if row.get('direction') != 'in' or not at:
        return at

    edge = (datetime_utc_now() - timedelta(seconds=CHAT_PANEL_LATE_SEC)).strftime(
        '%Y-%m-%d %H:%M:%S')
    if at < edge:
        return at

    await db.execute(
        'SELECT 1 FROM message'
        ' WHERE profile_id = %s AND sender_uid = %s AND direction = %s'
        "   AND source NOT IN ('panel', 'quick', 'invite') AND created_at > %s"
        ' LIMIT 1',
        (row['profile_id'], row['sender_uid'], 'out', at))
    if not await db.fetchone():
        return at

    return datetime_utc_now().strftime('%Y-%m-%d %H:%M:%S')
