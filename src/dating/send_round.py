"""Круг отправки: письма каждого занятия уходят сами, по одному, по своему сроку.

Выключатели сайта — `mailing_send_on`, `reply_send_on` и `favorite_mail_send_on`
— только хранят решение; исполнитель у всех троих один, этот круг.

## ⚠ Отправка — самое заметное наружу действие панели

Письмо уходит живому человеку от имени девушки, и отменить его нельзя. Отсюда все
правила ниже; каждое из них — не осторожность вообще, а защита от конкретной беды.

**Выключатели раздельные.** «Готовим» и «шлём» — разные решения, и включённый
набор согласием на отправку не является. Пара своя у каждого из трёх занятий:
рассылки, ответов и переписки с избранными.

**Смены сайта соблюдаются.** Шлём в те же часы, когда набираем
(`mailing_schedule`): письмо в четыре утра выдаёт робота вернее любого текста.

**Каждый пул меряется своим сроком.** Ответы — `reply_every`, рассылку —
`send_every`, письма избранным — их собственное условие выборки (пауза анкеты,
жребий между `favorite_mail_gap` и `favorite_mail_gap_max`, см. `_oldest`).
Полсотни писем, ушедшие залпом, — рассылка
робота, чем она и является; пауза делает поток похожим на человека, который сидит
и пишет. Но чужой темп пул не держит: ответ ждёт свой срок, а не рассылочный —
человек написал и ждёт ответа, пока массовая рассылка копится в своей очереди.

**Норма суток — тоже своя.** У рассылки она сайтная (`send_max_day`, по её же
ушедшим строкам): даже за длинную смену уходит не больше, чем человек физически
написал бы. У писем избранным предел на человека и считается на наборе
(`favorite_mail_per_day`); у ответов потолка нет вовсе — молчание отвечают.

⚠ **Письма избранным — только от анкеты, которая сейчас в сети** (`status =
'online'`). Это возобновление затихшего разговора: человек читает письмо, пока
сидит на сайте, и отвечает сразу — а отвечает он девушке, которой там нет. Набор
пула к тому же отбирал тех, кто онлайн **в момент набора**, и отправка в её
отсутствие рассылала бы вчерашний отбор.

У рассылки и ответов такого условия нет: первое уходит незнакомому, второе — тому,
кто написал сам и ждёт, и ни то, ни другое не про «прямо сейчас».

⚠⚠ **Рассылка не уходит тому, кто ответил письмом.** Холодное обращение кончается
его письмом — дальше с ним работает «приставание» (`favorite_mail`). Проверяется
здесь **второй раз** после набора пула, и это не перестраховка: между сочинением и
отправкой у рассылки проходят часы, а письмо он мог прислать в любую из них.
Правило одно на четыре места — `pool_pair.pool_mail_answered_where`.

⚠ **Неудача не повторяется тут же.** `mail_send.py` оставляет письмо в пуле
с причиной в `error`; круг такое письмо пропускает до конца суток. Иначе один
отказ сайта («слишком часто») превращался бы в бесконечный цикл ровно тогда, когда
сайт просит остановиться.
"""


import asyncio

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.schedule_overtime import schedule_overtime_sql
from src.dating.json_column import json_column_list
from datetime_.datetime_ import datetime_day_minutes
from src.dating.round import (round_mem_due, round_mem_mark, round_sent_day,
                              round_sites)
from src.dating.mail_shot import DatingMailShotError, mail_shot_ready
from src.dating.mail_send import (MAIL_SEND_DELAY_TABLES,
                                  MAIL_SEND_SHOT_TABLES,
                                  MAIL_SEND_TALK_TABLES,
                                  DatingMailSendError, DatingMailWaitError,
                                  mail_send_fail, mail_send_one, mail_send_try)
from src.dating.mail_wait import (MAIL_WAIT_GIRL_HEADER, mail_wait_fresh_uids,
                                  mail_wait_girls, mail_wait_girls_left,
                                  mail_wait_girl_words, mail_wait_left,
                                  mail_wait_skip, mail_wait_uids,
                                  mail_wait_when)
from src.dating.pool_pair import pool_mail_answered_where
from src.dating.schedule import schedule_now
from src.dating.site_setting import site_seconds, site_setting

# Как часто круг просыпается. ⚠ Это **не** частота отправки: её задаёт каждый пул
# своим сроком (`_POOLS`), а круг лишь смотрит, кому из них пора.
#
# ⚠⚠ Было 30 секунд, и рассылка не могла уходить чаще тика: владелец 23.11.2026
# поставил паузу «1 минута» и получил письмо в 3–4 минуты. Тик стал **нижним
# пределом** паузы рассылки (`send_every`, `min` в реестре) — меньшее значение
# круг не исполнил бы, он не просыпается чаще.
SEND_ROUND_TICK_SEC = 5

# ⚠ Темп писем избранным, которого у них нет своей настройкой: их время живёт в
# условии выборки (пауза пары), а сайт целиком они проходили по письму за
# прежний тик. Тик ускорили ради рассылки — избранные остаются на прежних 30
# секундах, иначе свободные пары уходили бы залпом по письму в пять секунд.
SEND_ROUND_FAVORITE_SEC = 30

# ⚠⚠ **Пауза между двумя письмами одного захода. Написана по живому отказу.**
#
# Ручки сайта ограничены по частоте **на учётку**: два запроса с разрывом меньше
# ста миллисекунд дают `403 ERROR_TOO_MANY_REQUESTS`, и дальше учётка молчит ещё
# несколько секунд (проверено на проде: разрыв в секунду отказ не вызывает, разрыв
# в 50 мс вызывает всегда). Пулы же обходятся подряд, и `check-send` второго
# уходил сразу за удачной отправкой первого.
#
# Две секунды — заведомо больше измеренного порога и заведомо меньше тика круга
# (30 с), то есть пауза не съедает заход. ⚠ Точного порога сайт не называет, и
# выверять его до миллисекунды незачем: цена ошибки в сторону «подождали дольше» —
# две секунды, в обратную — похороненное письмо.
SEND_ROUND_GAP_SEC = 2.0

# Пулы круга: выключатель, таблица, настройка своего темпа и слово для шапки.
# ⚠ Порядок — порядок обхода, не приоритет: пулы независимы, и каждый, кому пора,
# уходит своим кругом, не дожидаясь соседей. Тем, у кого срок сайтный; у избранных
# `None` — их время живёт в условии выборки
# (`favorite_mail_pairs_busy_sql` в `_oldest`), а не в замке на сайт.
# Пулы, где остуда адресата держит только **пробованную** карточку: пишут
# контакту (избранному или ответившему), и предел входящих, выбранный письмом
# **другой** анкеты, к этой не относится (правило владельца 29.11.2026).
# Рассылка — холодное обращение: там чужой отказ честно предупреждает.
SEND_COOL_OWN_TRY = ('favorite_mail', 'mail_reply')

_POOLS = (
    ('reply_send_on', 'mail_reply', 'reply_every', 'ответов'),
    ('favorite_mail_send_on', 'favorite_mail', None, 'писем избранным'),
    ('mailing_send_on', 'mailing', 'send_every', 'рассылки'),
    # ⚠⚠ Письма-исполнения уносит **этот же круг**, а не свой. Разговор с
    # сайтом у них тот же до последнего поля, а пауза между письмами одной
    # учётки (`SEND_ROUND_GAP_SEC`) — общая: заведи им отдельный круг, два
    # круга слали бы от одной анкеты одновременно, и сайт ответил бы
    # `ERROR_TOO_MANY_REQUESTS` обоим.
    #
    # ⚠⚠ Выключатель — **уже существующий** `chat_intention_do_on` («выполнять
    # действия»), а не своя пара `make/send`, как у прочих пулов. У тех две
    # галочки разделяют «сочинять» и «слать живому человеку», потому что первое
    # стоит вызовов LLM. Здесь сочинять нечего — текст письма приехал вместе с
    # намерением, — и вторая галочка отвечала бы на тот же вопрос, что уже
    # задан на вкладке.
    ('chat_intention_do_on', 'intention_mail', 'intention_send_every',
     'обещанных фото'),
)

# Когда пул сайта слал в последний раз: `{(сайт, пул): время}`. В памяти процесса —
# как у круга присутствия: перезапуск смены стоит одного лишнего письма, а не
# потока. Избранных здесь нет: их темп отсчитывается от ушедших писем в базе,
# а не от памяти процесса.
_sent_at: dict[tuple[int, str], float] = {}


async def send_round_run(offset_hours: int = 0) -> dict:
    """Один круг: по письму из каждого пула, которому пора, с каждого готового сайта.

    Args:
        offset_hours: часовое смещение панели — смены заданы местным временем.

    Returns:
        dict: `sent` — сколько ушло, `failed` — сколько не ушло.
    """
    sites = await _sites()
    if not sites:
        return {'sent': 0, 'failed': 0}

    minutes = datetime_day_minutes(offset_hours)
    sent = failed = waited = 0
    # Был ли за этот заход поход к сайту: по нему решается пауза перед следующим
    # пулом (см. `SEND_ROUND_GAP_SEC`).
    touched = False

    for site in sites:
        site_id = int(site['site_id'])

        for flag, table, setting, _said in _POOLS:
            if not int(site[flag]):
                continue

            # ⚠⚠ Смены — **у каждого пула свои** (`_schedule_open`).
            if not _schedule_open(site, table, minutes):
                continue

            # ⚠ Темп у пула свой: ответ ждёт `reply_every`, а не рассылочные
            # три минуты; рассылка не смотрит на соседние сроки.
            every = (await _every(site_id, setting) if setting
                     else SEND_ROUND_FAVORITE_SEC)
            if not round_mem_due(_sent_at, (site_id, table), every):
                continue

            # ⚠ Норма рассылки считает её собственные ушедшие письма: ответы
            # и письма избранным под неё не попадают — у тех пределы свои
            # и стоят на «Фаворитах».
            if table == 'mailing' and \
                    await _today(site_id, offset_hours) >= await _max_day(site_id):
                continue

            # ⚠ Строки с прежней ошибкой `_oldest` не берёт: неудача оставляет
            # письмо в пуле с причиной, и круг к нему не возвращается — такое
            # письмо ждёт человека. Иначе отказ сайта («слишком часто») стал бы
            # бесконечным повтором ровно тогда, когда сайт просит остановиться.
            letter = await _oldest(site_id, table)
            if not letter:
                continue

            round_mem_mark(_sent_at, (site_id, table))

            # ⚠⚠ **Пауза перед вторым пулом захода, и она не вежливость.**
            #
            # Пулы обходятся подряд, и `check-send` следующего уходил через
            # 64–94 мс после удачного `/messages/send` предыдущего. Сайт на такой
            # разрыв отвечает `403 ERROR_TOO_MANY_REQUESTS` — и письмо второго
            # пула умирало ни за что. Четыре таких случая за трое суток в журнале
            # запросов, и все с одинаковой приметой: отказ сразу за удачей.
            if touched:
                await asyncio.sleep(SEND_ROUND_GAP_SEC)

            touched = True

            got = await _send(letter, table)

            # ⚠⚠ **«Подождать» паузу не тратит.** Отказ «ящик получателя полон
            # за час» — про него, а не про нас: письмо не ушло, сайт ничего не
            # получил. Замер 23.11.2026 на Ladadate: две попытки из трёх легли
            # таким отказом, и каждая съедала целую паузу — при «1 минуте» уходило
            # письмо в 3–4 минуты. Следующее письмо (другому человеку: остывший
            # выпал из очереди, `mail_wait_uids`) идёт следующим тиком.
            #
            # ⚠ Только `wait`: `fail` может значить поломку сайта целиком, и без
            # паузы круг похоронил бы весь пул причинами за минуту.
            if got == 'wait':
                _sent_at.pop((site_id, table), None)
            sent += got == 'sent'
            waited += got == 'wait'
            failed += got == 'fail'

    if sent or failed or waited:
        logger_info(f'[dating] круг отправки: ушло {sent}'
                    + (f', не ушло {failed}' if failed else '')
                    + (f', ждут {waited}' if waited else ''))

    return {'sent': sent, 'failed': failed, 'waited': waited}


async def send_why(site_id: int, table: str, offset_hours: int = 0) -> str:
    """Почему из этого пула сейчас ничего не уходит. Пусто — уходит, повода нет.

    Args:
        site_id: сайт-закладка.
        table: чей пул спрашивают — `mailing`, `mail_reply` или
            `favorite_mail`. У каждого занятия теперь всё своё: и выключатель,
            и срок, и норма — потому и ответ у каждого свой.
        offset_hours: часовое смещение панели.

    Returns:
        str: одна строка для шапки пула, человеческими словами.

    ⚠⚠ **Молчащий пул неотличим от сломанного, и это уже стоило времени.** «Пул
    50 из 50», анкеты в сети, смена идёт — и ничего не уходит; причина законная,
    но лежит в журнале воркера, а человек смотрит на страницу.

    ⚠ **Норма объясняется своим числом и только у своего пула.** Потолок
    `send_max_day` рассылки — и только рассылку: строка о нём в шапке ответов
    была бы ложью, ответы под ним не стоят.

    ⚠ **Считается теми же вопросами и в том же порядке, что и круг**, а не второй
    их копией.
    """
    site_id = int(site_id or 0)
    pool = next((one for one in _POOLS if one[1] == str(table)), None)
    if not site_id or not pool:
        return ''

    flag, table, _, said = pool

    try:
        site = {int(one['site_id']): one for one in await _sites()}.get(site_id)
        if not site or not int(site.get(flag) or 0):
            return f'отправка {said} выключена'

        if not _schedule_open(site, table, datetime_day_minutes(offset_hours)):
            where = ('«Фавориты → Приставание»' if table == 'favorite_mail'
                     else '«Письма → Рассылка»')
            return f'сейчас не смена: письма уходят по часам расписания {where}'

        if table == 'mailing':
            today, cap = await _today(site_id, offset_hours), await _max_day(site_id)
            if today >= cap:
                return (f'норма рассылки на сегодня выбрана: ушло {today} из {cap}. '
                        'Поднять — настройка сайта «Не больше писем рассылки '
                        'в сутки»')

        if await _oldest(site_id, str(table)):
            return ''

        return await _nothing_to_send(site_id, str(table))
    except Exception as e:
        logger_info(f'[dating] повод простоя отправки не спросился: {e}')

        return ''


# ── Приватное ────────────────────────────────────────────────────────────────


async def send_card_wait(site_id: int, table: str,
                         rows: list[dict]) -> dict[int, str]:
    """Почему каждая карточка пула стоит прямо сейчас — теми же правилами, что и очередь.

    Args:
        rows: строки пула: `id`, `profile_id`, `uid`, `try_at`.

    Returns:
        dict: `{id: причина}`; строк без причины в ответе нет.

    ⚠⚠ **Причину спрашивают у тех же помощников, что и `_oldest`, — в этом весь
    смысл.** Паузу анкеты и остуду читают из `mail_wait`, паузу пары — из
    `_pairs_busy`, сеть — из того же `status`, что стоит в выборке. Заведи мы
    второй копией то же правило для страницы, разошлись бы на первой же правке,
    и карточка врала бы человеку о причине, по которой он её разглядывает.

    Причина одна, первая совпавшая; порядок — от общего к частному: пауза
    анкеты держит весь пул, остуда — адресата, пауза пары и вне сети —
    частное.
    """
    if not rows or not any(one[1] == str(table) for one in _POOLS):
        return {}

    # Пауза анкеты — тем же списком, что держит её в силе, и причиной заодно:
    # карточка и шапка пула говорят об одном отказе одними словами
    # (`mail_wait_girl_words`), а не двумя записями одного правила.
    paused = mail_wait_girl_words(int(site_id), str(table))
    cooling = {str(one) for one in mail_wait_uids(int(site_id), str(table))}

    busy: dict = {}
    offline: set[int] = set()
    if table == 'favorite_mail':
        from src.dating.favorite_mail import _pairs_busy

        busy = await _pairs_busy(int(site_id))
        offline = await _cards_offline(rows)

    wait = {}
    for row in rows:
        profile_id = int(row.get('profile_id') or 0)
        uid = str(row.get('uid') or '')
        # ⚠ Пауза анкеты — только пробованной карточке: непробованную очередь
        # пропускает мимо паузы (`_oldest`), и «ждёт» здесь было бы неправдой.
        why = (paused.get(profile_id, '')
               if row.get('try_at') or str(table) not in SEND_COOL_OWN_TRY else '')
        # ⚠ Остуда адресата у фаворитов — тоже только пробованной карточке
        # (`SEND_COOL_OWN_TRY`): чужой отказ этой не приговор.
        if not why and uid in cooling and (row.get('try_at')
                                           or str(table) not in SEND_COOL_OWN_TRY):
            why = mail_wait_skip(mail_wait_left(int(site_id), uid, str(table)))
        if not why:
            held = busy.get((profile_id, uid))
            if held:
                why = f'пауза пары ещё {mail_wait_when(int(held["left"]))}'
        if not why and profile_id in offline:
            why = 'анкета не в сети'

        if why:
            wait[int(row.get('id') or 0)] = why

    return wait


async def send_card_day_sent(rows: list[dict]) -> dict[int, dict]:
    """Что успело уйти из каждой анкеты за последние 24 часа — в подсказку карточки.

    Args:
        rows: строки пула: `profile_id`. ⚠ Спрашиваем **только про анкеты
            вернувшейся страницы**, а не про весь сайт: список отдаёт несколько
            сотен карточек, а анкет у сайта — десятки, и лишний охват здесь —
            лишние строки UNION ради цифр, которые никто не увидел бы.

    Returns:
        dict: `{profile_id: {'mailing': N, 'favorite_mail': M, 'mail_reply': K}}`;
            каждая анкета, про которую спрашивали, возвращается со всеми тремя
            числами, нулями включительно, — странице нечего додумывать.

    ⚠ **Что считать ушедшим — то же правило, что у `round_sent_day`:**
    `status = 'sent'`, а время события — `sent_at`. Черновик не уходил, отказ не
    дошел — для рассказа об анкете оба значат «не писала». Окно здесь сворачивает
    не правило, а взгляд: 24 часа назад от текущего мгновения вместо местных
    календарных суток — карточка отвечает на «что она уже написала», а не «сколько
    выбрано из нормы», и норма считает отдельно, по `round_sent_day`.

    ⚠ **Три таблицы одним `UNION`, а не три запроса.** Одна страница висит над
    двумя списками — и тот же вопрос здесь задают обоим; три ожидания подряд
    вместо одного человек чувствует глазами.

    ⚠ `mailing` — единственная из трех таблиц без `updated_at`, и правило сюда
    не дотягивается до неё: `sent_at` хватает всем, а запрос, вспомнивший
    `updated_at`, умер бы на рассылке ошибкой неизвестного столбца.
    """
    ids = sorted({int(one.get('profile_id') or 0)
                  for one in rows or []} - {0})
    if not ids:
        return {}

    marks = ', '.join(['%s'] * len(ids))
    gone = (' SELECT \'mailing\' AS kind, profile_id FROM mailing'
            "   WHERE status = 'sent'"
            '     AND sent_at >= NOW() - INTERVAL 24 HOUR'
            f'     AND profile_id IN ({marks})'
            ' UNION ALL'
            " SELECT 'favorite_mail', profile_id FROM favorite_mail"
            "   WHERE status = 'sent'"
            '     AND sent_at >= NOW() - INTERVAL 24 HOUR'
            f'     AND profile_id IN ({marks})'
            ' UNION ALL'
            " SELECT 'mail_reply', profile_id FROM mail_reply"
            "   WHERE status = 'sent'"
            '     AND sent_at >= NOW() - INTERVAL 24 HOUR'
            f'     AND profile_id IN ({marks})')

    stats = {one: {'mailing': 0, 'favorite_mail': 0, 'mail_reply': 0}
             for one in ids}

    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT kind, profile_id, COUNT(*) AS n FROM ('
                             + gone + ') AS gone GROUP BY kind, profile_id',
                             tuple(ids) * 3)

            for row in (await db.fetchall()) or []:
                stats[int(row['profile_id'])][str(row['kind'])] = int(row['n'])
    except Exception as e:
        # Цифры — пояснение к подсказке, а не ответ списка: ради них список
        # не вправе краснеть.
        logger_info(f'[dating] письма анкет за 24 часа не спросились: {e}')

    return stats


async def _nothing_to_send(site_id: int, table: str) -> str:
    """Почему очередь пуста: черновиков нет вовсе или все с прежней ошибкой."""
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f"SELECT COUNT(*) AS total, SUM(error <> '') AS failed"
                f'  FROM {table} WHERE site_id = %s AND status = %s',
                (int(site_id), 'draft'))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] разбор простоя отправки не удался: {e}')

        return ''

    total = int(row.get('total') or 0)
    if not total:
        return 'пул пуст: отправлять нечего'

    if int(row.get('failed') or 0) >= total:
        return ('все письма с ошибкой — круг такие не берёт, '
                'их досылают кнопкой')

    # ⚠ **Четвёртая причина простоя, и она появилась вместе с остудой.** Пул полон,
    # ошибок нет, девушки свободны — а получателям сайт сейчас писать не даёт. Без
    # этой строки человек видел бы полный пул и молчащую отправку, то есть то же
    # самое состояние, которое прежде означало поломку.
    left = await _cooling_wait(site_id, table)
    if left:
        return left

    left = await _girls_limit_wait(site_id, table)
    if left:
        return left

    # ⚠ **Пятая причина простоя: все письма пула — тем, кто уже ответил письмом.**
    # Такие рассылка не уносит вовсе (`_oldest`), а подметает их круг набора — то
    # есть раз в свой срок, не раньше. До уборки пул выглядит полным и живым, и без
    # этой строки молчание читалось бы как поломка.
    if str(table) == 'mailing':
        left = await _answered_wait(site_id)
        if left:
            return left

    # ⚠ **Третья причина простоя, и она появилась вместе с паузой.** Пул полон,
    # ошибок нет, а круг уходит ни с чем: у каждого черновика ещё висит срок
    # его пары. Без этой строки человек видел бы полный пул и молчащую отправку
    # — состояние, которое читается как поломка, а на деле работает ровно так,
    # как настроено.
    if str(table) == 'favorite_mail':
        left = await _pairs_wait(site_id)
        if left:
            return left

    # ⚠ **Шестая причина: письмо ещё «пишется».** Задержка по длине текста
    # держит готовое письмо, пока не наберётся время, которое человек потратил
    # бы на эти слова. Пул при этом полон и без ошибок — то есть снова
    # состояние, неотличимое от поломки, пока оно не названо.
    #
    # ⚠ Пулов здесь два, как и у самой задержки: ответ и обещание агента. Без
    # второго человек видел бы полный пул обещаний и молчащую отправку без
    # всякого объяснения — ровно та беда, ради которой строка и писалась.
    if str(table) in MAIL_SEND_DELAY_TABLES:
        left = await _replies_wait(site_id, table)
        if left:
            return left

    return ''


async def _replies_wait(site_id: int, table: str = 'mail_reply') -> str:
    """Все ли письма пула ещё пишутся. Пусто — не все.

    ⚠ Спрашивает **тем же счётом**, которым отбирает круг (`reply_delay_hold`):
    ответ «почему стоим» обязан считаться тем же кодом, что решает за круг,
    иначе он объяснит не тот простой.

    ⚠ Называет **ближайший** срок, а не самый длинный: человек ждёт первого
    ушедшего ответа, а не последнего.
    """
    from src.dating.reply_delay import reply_delay_hold, reply_delay_why

    hold = await reply_delay_hold(site_id, table)
    if not hold:
        return ''

    try:
        async with mysql_get_db_async() as db:
            # ⚠ Имя пула уезжает в запрос текстом, поэтому берётся **только из
            # списка** `MAIL_SEND_DELAY_TABLES`: вызывающий тут свой, но
            # правило «имя таблицы не из доводов» общее на проект.
            await db.execute(
                f'SELECT COUNT(*) AS ready FROM {table}'
                " WHERE site_id = %s AND status = 'draft' AND error = ''",
                (int(site_id),))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] задержка пула {table} не спросилась: {e}')

        return ''

    # ⚠ Считаем **вычитанием**, а не вторым запросом с `NOT IN`: держащий список
    # уже в руках, и в нём ровно те же черновики, что считает этот `COUNT` —
    # отбор у них один (`reply_delay_hold`). Свободен хоть один — объяснять
    # нечего, круг унесёт его тем же заходом.
    if int(row.get('ready') or 0) > len(hold):
        return ''

    return reply_delay_why(min(hold.values()))


async def _girls_limit_wait(site_id: int, table: str) -> str:
    """Все ли письма пула — от анкет на суточном пределе сайта. Пусто — не все.

    ⚠ Спрашивает **тем же списком**, которым отбирает круг (`mail_wait_girls`):
    ответ «почему стоим» обязан считаться тем же кодом, что решает за круг.
    Заведено 26.11.2026: 22 ручных письма Diana стояли полным пулом, а шапка
    молчала — причина была видна только в журнале воркера.
    """
    paused = mail_wait_girls(site_id, table)
    if not paused:
        return ''

    holes = ', '.join(['%s'] * len(paused))

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f'SELECT COUNT(*) AS free FROM {table}'
                f" WHERE site_id = %s AND status = 'draft' AND error = ''"
                + (f'   AND (try_at IS NULL OR profile_id NOT IN ({holes}))'
                   if table in SEND_COOL_OWN_TRY else f'   AND profile_id NOT IN ({holes})'),
                (int(site_id), *paused))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] пауза анкет по пределу сайта не спросилась: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    left = mail_wait_girls_left(site_id, table)
    when = f' — ещё {mail_wait_when(left)}' if left else ''

    return (f'{MAIL_WAIT_GIRL_HEADER} до конца суток '
            f'({len(paused)} анк. получили отказ в этом пуле): ждём сброса в 00:00 UTC{when}. '
            f'Письма целы и уйдут сами')


async def _cooling_wait(site_id: int, table: str) -> str:
    """Все ли адресаты пула сейчас остывают. Пусто — не все.

    ⚠ Спрашивает **тем же списком**, которым отбирает круг (`mail_wait_uids`):
    ответ «почему стоим» обязан считаться тем же кодом, что решает за круг.
    """
    cooling = mail_wait_uids(site_id, table)
    if not cooling or not any(one[1] == str(table) for one in _POOLS):
        return ''

    # ⚠ Список подстановок собирается отдельной строкой, а не `%`-форматированием
    # запроса: в запросе есть и свои `%s`, и формат съел бы их первыми.
    holes = ', '.join(['%s'] * len(cooling))

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f'SELECT COUNT(*) AS free FROM {table}'
                f" WHERE site_id = %s AND status = 'draft' AND error = ''"
                + (f'   AND (try_at IS NULL OR uid NOT IN ({holes}))'
                   if table in SEND_COOL_OWN_TRY else f'   AND uid NOT IN ({holes})'),
                (int(site_id), *cooling))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] остуда адресатов не спросилась: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    return (f'сайт сейчас не даёт писать ни одному адресату пула: у них выбран '
            f'предел входящих ({len(cooling)} чел. остывают). Письма целы — '
            f'уйдут, когда предел отпустит')


async def _answered_wait(site_id: int) -> str:
    """Все ли письма рассылки — тем, кто уже ответил письмом. Пусто — не все.

    ⚠ Спрашивает **тем же условием**, которым отбирает круг
    (`pool_mail_answered_where`): ответ «почему стоим» обязан считаться тем же
    кодом, что решает за круг, иначе он объяснит не тот простой.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT COUNT(*) AS free FROM mailing m'
                "  WHERE m.site_id = %s AND m.status = 'draft' AND m.error = ''"
                + pool_mail_answered_where('m'), (int(site_id),))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] ответившие письмом не спросились: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    return ('все письма пула — тем, кто уже ответил письмом: таким рассылка не '
            'уходит, с ними работает «приставание». Черновики уберёт следующий '
            'заход набора')


async def _pairs_wait(site_id: int) -> str:
    """Все ли пары черновиков пула избранных сейчас в паузе. Пусто — не все.

    ⚠ Спрашивает **тем же условием**, которым отбирает круг
    (`favorite_mail_pairs_busy_sql`): ответ «почему стоим» обязан считаться тем
    же кодом, что решает за круг, иначе он объяснит не тот простой.
    """
    from src.dating.favorite_mail import (favorite_mail_gap_range,
                                          favorite_mail_pairs_busy_sql)

    free = await favorite_mail_pairs_busy_sql(site_id)
    if not free:
        return ''

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT COUNT(*) AS free FROM favorite_mail m'
                "  WHERE m.site_id = %s AND m.status = 'draft' AND m.error = ''"
                + free, (int(site_id),))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] пауза пар не спросилась: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    from src.dating.favorite_mail import favorite_mail_gap_words

    # ⚠ Называем **промежуток**, а не выпавшую кому-то паузу: пар здесь много,
    # и срок у каждой свой. «Пауза 4–6 часов» отвечает на вопрос «долго ли
    # стоим», а чужая выпавшая пятёрка только сбила бы с толку.
    low, high = await favorite_mail_gap_range(site_id)

    return (f'у каждого черновика ещё не прошла пауза между письмами '
            f'{favorite_mail_gap_words(low, high)}')


async def _sites() -> list[dict]:
    """Сайты, где включён хоть один выключатель отправки."""
    # ⚠⚠ Выключатели перечислены **именами, а не выведены из `_POOLS`**, и это
    # не недосмотр. Застава `test_site_flags_alive.py` ищет читателя флага
    # **внутри функции**: мёртвая константа на уровне модуля читателем не
    # считается — именно так однажды тихо перестала работать `chat_answer_on`.
    # Выведи мы список выражением, `mailing_send_on` исчез бы из поля её зрения,
    # и галочка, перестав читаться по-настоящему, прошла бы незамеченной.
    #
    # ⚠ Расхождение с `_POOLS` закрывает не derivation, а сторож
    # `TestTheFlagsAgree` — та же договорённость, что у `TestTheyAgree` в
    # соседних занятиях: два выражения одного правила держат тестом, а не
    # сведением одного к другому.
    flags = ('mailing_send_on', 'reply_send_on', 'favorite_mail_send_on',
             'chat_intention_do_on')

    return await round_sites(flags=flags, any_of=True,
                             schedule='mailing_schedule',
                             extra=flags + ('favorite_mail_schedule',),
                             what='отправке')


def _schedule_open(site: dict, table: str, minutes: int) -> bool:
    """Идёт ли сейчас смена **этого пула** — его собственным расписанием.

    ⚠⚠ Правило владельца 28.11.2026: расписание рассылки — только рассылке,
    расписание «Приставания» — и сочинению, и отправке писем избранным. До того
    все пулы уходили по сменам рассылки: человек открывал «Приставание» ночью,
    видел там смену и стоящий пул, а держало его чужое расписание.

    ⚠ Ответам и обещаниям смен нет — как и у их наборов (`reply_round`,
    `intention_round`): на письмо человека отвечаем в свой срок, обещание в
    живом разговоре до утра не ждёт. Пустое расписание — «нет», а не «всегда»:
    правило одно на проект.
    """
    column = {'mailing': 'schedule',
              'favorite_mail': 'favorite_mail_schedule'}.get(str(table))
    if not column:
        return True

    return schedule_now(json_column_list(site.get(column)), minutes)


async def _oldest(site_id: int, table: str) -> dict | None:
    """Самое давнее неотправленное письмо таблицы. Порядок — очередь, а не стопка.

    ⚠ Имя таблицы подставляется в запрос, поэтому берётся **только из белого
    списка** `_POOLS`.
    """
    if not any(one[1] == table for one in _POOLS):
        return None

    # ⚠ **Письма избранным уходят только от анкеты, которая сейчас в сети.**
    #
    # Это возобновление затихшего разговора: человек видит письмо, пока сидит на
    # сайте, и отвечает сразу — а отвечает он девушке, которой там нет. Хуже того,
    # набор пула уже отобрал тех, кто **сейчас** онлайн (`favorite_mail`), и
    # отправка в её отсутствие рассылала бы вчерашний отбор случайным людям.
    #
    # ⚠ **У рассылки и ответов этого условия нет, и это не недосмотр.** Письмо
    # рассылки уходит незнакомому, ответ — тому, кто написал сам и ждёт; ни то, ни
    # другое не обещает, что девушка на сайте прямо сейчас. Здесь обещает: письмо
    # написано под сиюминутный разговор.
    # ⚠ И не сверх смены: там анкета только отвечает (`schedule_overtime.py`).
    online_only = (" AND p.status = 'online'" + schedule_overtime_sql('p')
                   if table == 'favorite_mail' else '')

    # ⚠⚠ **Пауза между письмами пары — здесь, а не только в наборе.**
    #
    # Настройки `favorite_mail_gap` и `favorite_mail_gap_max` говорят: одной
    # анкете одному человеку не писать чаще, чем раз в срок, а сам срок паре
    # бросается жребием между ними (решение владельца 26.11.2026; до того срок
    # висел на отправительнице, и было это не от бедности — 21 сентября Елена
    # отправила четыре письма четверым за восемь минут, 18:29–18:37. Плату за
    # возврат к ключу-паре — ту же прыть одной анкеты по разным мужчинам —
    # владелец принял).
    #
    # Проверяй срок только набором пула — правило осталось бы на
    # бумаге: черновики лежат готовыми, а уносит их этот круг по письму за раз.
    #
    # ⚠ Приезжает оно **списком занятых пар**, а не сроком в условии: жребий
    # бросается в одном месте и на Python, второй его записи на языке MySQL быть
    # не должно (`favorite_mail_pairs_busy_sql`).
    #
    # ⚠ **Условием в запросе, а не отсевом после.** Круг берёт из пула **одно**
    # письмо за заход; отсей мы пару в паузе после выборки, заход кончился бы
    # ничем — и сайт молчал бы всю паузу, хотя писать готовы двенадцать других.
    # Условие же просто отдаёт следующее письмо следующей свободной паре.
    #
    # ⚠ Правило живёт в `favorite_mail.py` и отсюда только спрашивается: там же
    # его читает набор пула, и две копии разошлись бы на первой правке.
    busy = ''
    if table == 'favorite_mail':
        from src.dating.favorite_mail import favorite_mail_pairs_busy_sql

        busy = await favorite_mail_pairs_busy_sql(site_id)

    # ⚠⚠ **Ответ ждёт столько, сколько его писал бы человек.**
    #
    # Собеседник видит два времени рядом — своё письмо и наш ответ, — и четыреста
    # слов через четыре минуты выдают автомат вернее любого текста. Срок считает
    # `reply_delay.py` по длине письма и отсчитывает его **от входящего**.
    #
    # ⚠ Условием в запросе, а не отсевом после: круг берёт **одно** письмо за
    # заход, и отсев после выборки оставил бы сайт молчать всю задержку, хотя
    # следующий ответ давно готов. Тот же довод, что у паузы строкой выше.
    #
    # ⚠ Два пула из четырёх: рассылка и приставание пишутся первыми, входящего
    # у них нет, и сравнивать собеседнику нечего. У обещания сравнивать есть —
    # оно само сказало «напишу скоро» (`reply_delay.py`).
    if table in MAIL_SEND_DELAY_TABLES:
        from src.dating.reply_delay import reply_delay_hold_sql

        busy = await reply_delay_hold_sql(site_id, table=table)

    # ⚠⚠⚠ **Номер письма, на которое отвечаем, — у ответов обязателен.**
    #
    # Он уезжает в `ReplyForMessageId`, и без него сайт показывает наш ответ
    # **отдельным письмом**: собеседник не понимает, на что ему отвечают. Кнопка
    # человека (`mail_reply_send`) его передавала всегда, а этот запрос поля не
    # выбирал вовсе — то есть **всё, что уходило кругом, шло не ответом**. Найдено
    # 26.09.2026 при разведке панели: она числила неотвеченными письма, на которые
    # ответ ушёл сутки назад.
    #
    # ⚠ Он же нужен и панельному пути: `MessageId` формы — это тот самый номер.
    reply_to = (', i.message_id AS reply_to' if table == 'mail_reply' else '')
    reply_join = ('  LEFT JOIN mail_in i ON i.id = m.mail_in_id'
                  if table == 'mail_reply' else '')

    # ⚠⚠ **Номер обмена разговора — у пулов `dating_talk` обязателен.**
    #
    # `mail_send_mark` отмечает им доставку у соседа (`companion_session`), и
    # читает ровно это поле из строки письма. Не выбери его запрос — грабля та
    # же, что с `reply_to` строкой выше: отметка не уйдёт никогда, и узнать об
    # этом можно только через сутки, случайно. У `mailing` колонки нет вовсе —
    # ей и выбирать нечего.
    message_id = (', m.message_id' if table in MAIL_SEND_TALK_TABLES else '')
    if table == 'favorite_mail':
        message_id += ', m.template_id, m.author'

    # ⚠⚠ **Столбцы исполнения — той же дорогой, и по той же причине.** После
    # отправки `mail_send_mark` зовёт `intention_mail_done`, а та читает из
    # строки `intention_id` и `gallery_file_id`: закрыть обещание и запомнить
    # снимок. Не выбери их запрос — обе отметки лягут на нули и **молча не
    # сделают ничего**: письмо ушло, обещание осталось открытым, снимок числится
    # непоказанным — и следующее обещание отправит его второй раз.
    #
    # Так и было на проде 31.10.2026: письмо ушло кругом в 09:49, обещание
    # висело открытым, `companion_gallery_file` пустовала. Кнопка человека при
    # этом отмечала верно — она берёт строку целиком (`_mail_row`), и беда жила
    # только у круга. Третий раз та же грабля: `reply_to`, `message_id`, эта.
    #
    # ⚠⚠ **Номер снимка выбирают три пула, а номер обещания — один.** Снимок
    # выпадает жребием и ответу, и приставанию (`mail_shot.py`); не выбери его
    # запрос у них, письмо ушло бы текстом при назначенном кадре — и ровно так
    # же молча. Обещание же есть только у своего пула.
    shot = (', m.gallery_file_id' if table in MAIL_SEND_SHOT_TABLES else '')
    doing = ((', m.intention_id' if table == 'intention_mail' else '') + shot)

    # ⚠⚠⚠ **`m.name` выбирается безусловно и прямо в списке — это четвёртый раз
    # той же грабли.** Имя адресата читает `_history_write`: из него собирается
    # правая половина ключа собеседника у соседа (`companion_name`). Нет имени —
    # `companion_name` законно скатывается на номер, ключ выходит `207556_207556`
    # вместо `207556_christopher_buchas`, и сосед **заводит новую пару**: письмо
    # ушло, строка в истории есть, а разговор у агента остался без неё.
    #
    # Так и было на проде 01.11.2026, Diana → Christopher Buchas: письмо уехало
    # в 11:19:07, история легла записью `207556_207556` рядом с живой
    # `207556_christopher_buchas`. Ни ошибки, ни пустой строки — ровно то же
    # молчание, что у трёх прежних случаев в таблице сторожа.
    #
    # ⚠ Безусловно, а не куском под свою таблицу: `name` есть у **всех шести**
    # пулов (сверено со схемой), и условная добавка ждала бы пятого читателя.
    #
    # ⚠⚠ Отметки свои столбцы носят кусками (`{doing}`) потому, что у прочих
    # пулов их нет вовсе и запрос упал бы «Unknown column». С именем наоборот:
    # условие здесь было бы лишним различением там, где различия нет.

    # ⚠⚠ **Остывшие получатели выпадают из очереди, а не отсеиваются после.**
    #
    # Круг берёт из пула **одно** письмо за заход. Отсей мы остывшего после
    # выборки — заход кончился бы ничем, и сайт молчал бы всю минуту, имея
    # сорок девять писем другим людям. Тот же довод и то же решение, что у паузы
    # пары строкой выше.
    #
    # ⚠ Список берём у `mail_wait`, а не считаем здесь: его же читает набор пула,
    # и две копии правила разошлись бы на первой правке.
    # ⚠⚠ Остуда — **своего пула** (`mail_wait._cool_key`): рассылка не имеет
    # отношения к письмам фаворитам (владелец 29.11.2026).
    cooling = mail_wait_uids(site_id, table)
    # ⚠ Рассылке — ещё и те, кому письмо дошло за последний час: удача выбирает
    # его часовую норму, и следующая анкета упиралась бы в отказ
    # (`mail_wait.MAIL_WAIT_FRESH_KEY`). Прочим пулам — нет: там ждут ответа.
    if table == 'mailing':
        cooling = sorted(set(cooling) | set(mail_wait_fresh_uids(site_id)))
    # ⚠ Анкета, выбравшая свой суточный предел писем не-контактам, выпадает из
    # очереди до конца суток (`mail_wait.MAIL_WAIT_GIRL_KEY`): иначе жгла бы
    # попытку за попыткой. Числа — свои, в запрос текстом безопасно.
    #
    # ⚠⚠ **Пауза — этого пула, а не общая** (решение владельца 26.11.2026).
    # Отказ рассылки держит рассылку; письма избранным пробуют сами и встают на
    # паузу только на своём отказе (`mail_wait._girl_key`). До того отметка была
    # одна, и 21 анкета, выбравшая предел рассылкой к 08:00 UTC, не предложила
    # сайту ни одного письма избранным до полуночи. Читается для **всех** пулов:
    # ответу и обещанию такой отказ не приходит (они пишут контактам), а придёт —
    # пул не будет долбить сайт тем же письмом каждые пять секунд.
    #
    # ⚠⚠ **Пауза держит только пробованное** (правило владельца 28.11.2026):
    # каждая карточка хоть раз предлагается сайту сама. Отказ пришёл другому
    # письму той же анкеты, а это — например, контакту, которому предел
    # не-контактов не мешает; «сайт не принимает» без единой своей попытки
    # было бы неправдой. Непробованное (`try_at IS NULL`) идёт мимо паузы,
    # своим отказом получает отметку попытки и встаёт под паузу дальше.
    #
    # ⚠⚠ **Только у фаворитов и ответов** (`SEND_COOL_OWN_TRY`). Обход пускал
    # и рассылку: 21 тысяча черновиков незнакомым шла к сайту по разу каждый,
    # и после выкладки 27.11.2026 отказов «не-контакт» стало 200–530 в час
    # против 0–7 — сайт видит сотни заведомо отказанных писем от анкеты.
    # Рассылке чужая пауза анкеты честно говорит «не пройдёт».
    paused = mail_wait_girls(site_id, table)
    if paused:
        held = ', '.join(str(int(one)) for one in paused)
        busy += (f' AND (m.try_at IS NULL OR m.profile_id NOT IN ({held}))'
                 if table in SEND_COOL_OWN_TRY else f' AND m.profile_id NOT IN ({held})')
    # ⚠⚠ **Фаворитам остуда — только пробованному** (правило владельца
    # 29.11.2026): пределы входящих у сайта считаются для холодных писем, а
    # контакту — избранному, ответившему — анкета пишет сколько угодно. Отказ,
    # полученный **другой** анкетой, этой ничего не говорит: непробованная
    # карточка идёт к сайту сама хоть раз и встаёт под остуду на своём отказе.
    cool = ''
    if cooling:
        holes = ', '.join(['%s'] * len(cooling))
        cool = (f' AND (m.try_at IS NULL OR m.uid NOT IN ({holes}))'
                if table in SEND_COOL_OWN_TRY else f' AND m.uid NOT IN ({holes})')

    # ⚠⚠ **Рассылка не уходит тому, кто за это время ответил письмом.**
    #
    # Холодное обращение кончается его письмом: дальше разговор ведёт
    # «приставание» (`favorite_mail`), которое пишет по переписке, а рассылка
    # пишет как незнакомой. Набор пула это правило уже знает — и его одного мало
    # **по устройству**: между сочинением и отправкой у рассылки проходят часы.
    #
    # Живой случай 04.10.2026, Yulia ↔ Riano: письмо сочинено в 13:21:33, его
    # письмо пришло в 13:25:41, ответ на него ушёл в 13:30:54 — а рассылка уехала
    # в 14:10:04, следом за ответом и в ту же нить.
    #
    # ⚠ **Условием в запросе, а не отсевом после.** Круг берёт из пула **одно**
    # письмо за заход; отсей мы такое после выборки — заход кончился бы ничем, и
    # сайт молчал бы весь срок, имея сорок девять писем незнакомым. Тот же довод и
    # то же решение, что у остуды выше и паузы пары.
    #
    # ⚠ Правило живёт в `pool_pair.py` и отсюда только спрашивается: его же читают
    # набор пула, уборка и кнопка, и четыре копии разошлись бы на первой правке.
    answered = pool_mail_answered_where('m') if table == 'mailing' else ''

    # ⚠⚠ **Рассылка идёт по девушкам по очереди, а не по номеру письма.**
    #
    # Пул набирается пачками на анкету, и `ORDER BY m.id` уносил подряд письма
    # той, чьи черновики легли раньше: за 12 часов 23.11.2026 у Nadezhda ушло 17,
    # у Natalia 5 при полном пуле у обеих. Первой теперь идёт анкета, чья
    # последняя рассылка самая давняя (не писавшая за сутки — раньше всех), и
    # внутри неё — самое старое письмо.
    #
    # ⚠ Отметка берётся **одной выборкой на сайт** за сутки (индекс
    # `idx_dating_mailing_pool`), а не подзапросом на каждый черновик: круг
    # спрашивает очередь каждые несколько секунд.
    turn_join, turn_order, turn_args = '', '', ()
    if table == 'mailing':
        turn_join = ('  LEFT JOIN (SELECT profile_id, MAX(sent_at) AS last_at'
                     '    FROM mailing WHERE site_id = %s AND status = \'sent\''
                     '     AND sent_at > NOW() - INTERVAL 1 DAY'
                     '   GROUP BY profile_id) turn ON turn.profile_id = m.profile_id')
        turn_order = 'turn.last_at IS NOT NULL, turn.last_at, '
        turn_args = (int(site_id),)

    # ⚠⚠ **Непробованное — прежде пробованного, пробованное — по давности
    # попытки.** `m.id` первым делал очередь очередью на одну карточку: письмо,
    # которое временной причиной (не сведённой в паузу) не уходит, оставалось
    # первым и билось в него каждый тик, не пуская соседей. Замер прода
    # 26.11.2026: `favorite_mail` #2276 — повтор каждые 6 секунд. Отметку
    # попытки ставит одна дверь `mail_send.mail_send_try`; `NULL` — не
    # пробовали — идёт первым, как шло до правки.
    try_order = 'm.try_at IS NOT NULL, m.try_at, '

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f'SELECT m.id, m.site_id, m.profile_id, m.uid, m.name, m.body,'
                f' m.status, p.login, p.password, p.password_source'
                f'{reply_to}{message_id}{doing}'
                f'  FROM {table} m'
                f'  JOIN profile p ON p.id = m.profile_id'
                f'{reply_join}{turn_join}'
                f" WHERE m.site_id = %s AND m.status = 'draft' AND m.error = ''"
                f'   AND p.enabled = 1{online_only}{busy}{cool}{answered}'
                f' ORDER BY {turn_order}{try_order}m.id LIMIT 1',
                (*turn_args, int(site_id), *cooling))
            row = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] очередь отправки {table} не спросилась: {e}')

        return None

    return dict(row) if row else None


async def _cards_offline(rows: list[dict]) -> set[int]:
    """Каких анкет из строк нет в сети. То же `p.status = 'online'`, что стоит
    в выборке пула: круг офлайн-анкету не берёт, и ждать ей не у чего."""
    ids = sorted({int(row.get('profile_id') or 0) for row in rows} - {0})
    if not ids:
        return set()

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT id FROM profile WHERE id IN (%s)'
                " AND status <> 'online'" % ', '.join(['%s'] * len(ids)),
                tuple(ids))

            return {int(one['id']) for one in await db.fetchall() or []}
    except Exception as e:
        logger_info(f'[dating] сеть анкет карточек не спросилась: {e}')

        return set()


async def _send(letter: dict, table: str) -> str:
    """Отправляет одно письмо. Не бросает: круг обходит остальные сайты дальше.

    Returns:
        str: `sent` — ушло, `wait` — сайт просит подождать (письмо цело),
        `fail` — не ушло, причина в письме.

    ⚠ **Три исхода, а не два.** Прежде был `bool`, и «подождать» неизбежно
    считалось неудачей — а это разные события: после `fail` письмо ждёт человека,
    после `wait` его унесёт следующий заход.
    """
    site_id = int(letter['site_id'])
    base = str(await site_setting(site_id, 'api_base')).strip()
    password = str(await site_setting(site_id, 'api_password')).strip()

    profile = {'id': letter['profile_id'], 'site_id': site_id,
               'login': letter['login'], 'password': letter['password'],
               'password_source': letter['password_source']}

    # ⚠ `letter` уезжает в отправку как есть, вместе с `reply_to`: он пришёл из
    # запроса выше и нужен обоим путям — `ReplyForMessageId` у ручки API и
    # `MessageId` у формы панели.

    # ⚠⚠ Снимок добывается **здесь, до отправки**: между `check-send` и `send`
    # нельзя ходить в сеть, а Диск отвечает секунды. Готовит его одна дверь на
    # все пулы и обе дороги (круг и кнопка человека) — своя подготовка у
    # каждого разошлась бы, и один слал бы снимок, другой то же письмо текстом.
    if int(letter.get('gallery_file_id') or 0):
        try:
            letter = await mail_shot_ready(letter)
        except DatingMailShotError as e:
            # ⚠⚠ **Исход тут разный, и это главное различие пулов.** У письма
            # по обещанию снимок — суть дела: о нём просили, и «вот моё фото»
            # без фото это обман, поэтому письмо ждёт, пока снимок вернётся.
            # У ответа и приставания снимок выпал жребием, он украшение — и
            # терять из-за него живое письмо незачем: уходит текстом.
            if table == 'intention_mail':
                # ⚠ Это **не** отказ сайта: наружу мы ещё не ходили. Причина
                # ложится в письмо тем же путём, и круг вернётся к нему, когда
                # снимок появится.
                await mail_send_fail(letter, DatingMailSendError(str(e)),
                                     table=table)
                logger_info(f"[dating] {table} #{letter['id']} без снимка: {e}")

                return 'fail'

            # ⚠ Номер снимка снимаем со строки письма: иначе отправка
            # отметила бы кадр показанным, хотя он никуда не ушёл.
            letter = {**letter, 'gallery_file_id': 0}
            logger_info(f"[dating] {table} #{letter['id']} уйдёт текстом: {e}")

    try:
        await mail_send_one(letter, profile, base, password, table)
    except DatingMailSendError as e:
        # ⚠ Причину храним — но не всякую: временную в письмо писать нельзя,
        # круг к такому письму не вернулся бы никогда. Решает это одна дверь
        # `mail_send_fail`, а не здешний разбор рода ошибки.
        await mail_send_fail(letter, e, table=table)
        logger_info(f"[dating] {table} #{letter['id']} не ушло: {e}")

        return 'wait' if isinstance(e, DatingMailWaitError) else 'fail'
    except Exception as e:
        # ⚠⚠ Отметка попытки — и здесь. Дверь `mail_send_fail` этот случай не
        # видит (ошибка не нашего рода), а не отмеченное письмо поворачивалось
        # бы первым и на следующем тике — та самая петля из одного письма, ради
        # которой очередь и закрутили (26.11.2026).
        await mail_send_try(letter, table)
        logger_info(f"[dating] {table} #{letter['id']} сорвалось: {e}")

        return 'fail'

    return 'sent'


async def _today(site_id: int, offset_hours: int = 0) -> int:
    """Сколько писем рассылки ушло за сегодня. Правило общее — `round_sent_day`.

    ⚠ Считает **только рассылку**: норма `send_max_day` отныне её собственная,
    и соседние пулы её не едят — у ответов и писем избранным свои пределы
    на «Фаворитах».

    ⚠ Сомнение — в сторону молчания: неизвестный потолок считают выбранным,
    а лишнее письмо отменить нельзя.
    """
    return await round_sent_day('mailing', site_id, offset_hours, 10 ** 6,
                                'отправки')
async def _every(site_id: int, setting: str) -> int:
    """Пауза этого пула, в секундах.

    ⚠ Предела поверх нет, и он не нужен: темп задан **набором** значений, а
    `site_seconds` чужое значение не берёт — возвращает реестровое умолчание.
    """
    return int(await site_seconds(site_id, setting))


async def _max_day(site_id: int) -> int:
    """Сколько писем рассылки в сутки разрешено этому сайту."""
    return int(await site_seconds(site_id, 'send_max_day'))


