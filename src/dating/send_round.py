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
жребий между `favorite_mail_gap` и `favorite_mail_gap_max`, см. `send_queue_next`).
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

from src.dating.json_column import json_column_list
from datetime_.datetime_ import datetime_day_minutes
from src.dating.round import (round_mem_due, round_mem_mark, round_sent_day,
                              round_sites)
from src.dating.mail_shot import DatingMailShotError, mail_shot_ready
from src.dating.mail_pool import MAIL_POOLS, mail_pool
from src.dating.mail_send import (DatingMailSendError, DatingMailWaitError,
                                  mail_send_fail, mail_send_one, mail_send_try)
from src.dating.mail_wait import (mail_wait_girl_words, mail_wait_left,
                                  mail_wait_skip, mail_wait_uids)
from src.dating.schedule import schedule_now
from src.dating.send_queue import (send_queue, send_queue_idle,
                                   send_queue_next)
from src.dating.site_setting import site_seconds, site_setting

# Как часто круг просыпается. ⚠ Это **не** частота отправки: её задаёт каждый пул
# своим сроком (`MAIL_POOLS`), а круг лишь смотрит, кому из них пора.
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

        for pool in MAIL_POOLS:
            table = pool.table
            if not int(site[pool.flag]):
                continue

            # ⚠⚠ Смены — **у каждого пула свои** (`_schedule_open`).
            if not _schedule_open(site, table, minutes):
                continue

            # ⚠ Темп у пула свой: ответ ждёт `reply_every`, а не рассылочные
            # три минуты; рассылка не смотрит на соседние сроки.
            every = (await _every(site_id, pool.every) if pool.every
                     else SEND_ROUND_FAVORITE_SEC)
            if not round_mem_due(_sent_at, (site_id, table), every):
                continue

            # ⚠ Норма рассылки считает её собственные ушедшие письма: ответы
            # и письма избранным под неё не попадают — у тех пределы свои
            # и стоят на «Фаворитах».
            if pool.day_max and \
                    await _today(site_id, offset_hours) >= await _max_day(site_id):
                continue

            # ⚠ Строки с прежней ошибкой `send_queue_next` не берёт: неудача оставляет
            # письмо в пуле с причиной, и круг к нему не возвращается — такое
            # письмо ждёт человека. Иначе отказ сайта («слишком часто») стал бы
            # бесконечным повтором ровно тогда, когда сайт просит остановиться.
            letter = await send_queue_next(site_id, table)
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
    pool = mail_pool(table)
    if not site_id or not pool:
        return ''

    try:
        site = {int(one['site_id']): one for one in await _sites()}.get(site_id)
        if not site or not int(site.get(pool.flag) or 0):
            return f'отправка {pool.said} выключена'

        if not _schedule_open(site, table, datetime_day_minutes(offset_hours)):
            return ('сейчас не смена: письма уходят по часам расписания '
                    f'{pool.schedule_where}')

        if pool.day_max:
            today, cap = await _today(site_id, offset_hours), await _max_day(site_id)
            if today >= cap:
                return (f'норма рассылки на сегодня выбрана: ушло {today} из {cap}. '
                        'Поднять — настройка сайта «Не больше писем рассылки '
                        'в сутки»')

        if await send_queue_next(site_id, str(table)):
            return ''

        return await send_queue_idle(site_id, str(table))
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

    ⚠⚠ **Причину спрашивают у тех же помощников, что и `send_queue_next`, — в этом весь
    смысл.** Паузу анкеты и остуду читают из `mail_wait`, паузу пары — из
    `_pairs_busy`, сеть — из того же `status`, что стоит в выборке. Заведи мы
    второй копией то же правило для страницы, разошлись бы на первой же правке,
    и карточка врала бы человеку о причине, по которой он её разглядывает.

    Причина одна, первая совпавшая; порядок — от общего к частному: пауза
    анкеты держит весь пул, остуда — адресата, пауза пары и вне сети —
    частное.
    """
    pool = mail_pool(table)
    if not rows or not pool:
        return {}

    # Пауза анкеты — тем же списком, что держит её в силе, и причиной заодно:
    # карточка и шапка пула говорят об одном отказе одними словами
    # (`mail_wait_girl_words`), а не двумя записями одного правила.
    paused = mail_wait_girl_words(int(site_id), str(table))
    cooling = {str(one) for one in mail_wait_uids(int(site_id), str(table))}

    own = await send_queue(table).cards(int(site_id), rows)

    wait = {}
    for row in rows:
        profile_id = int(row.get('profile_id') or 0)
        uid = str(row.get('uid') or '')
        # Держит ли карточку чужой отказ: своя проба была либо пулу она не положена.
        held = bool(row.get('try_at')) or not pool.own_try
        # ⚠ Пауза анкеты — только пробованной карточке: непробованную очередь
        # пропускает мимо паузы (`send_queue_next`), и «ждёт» здесь было бы неправдой.
        why = paused.get(profile_id, '') if held else ''
        # ⚠ Остуда адресата у фаворитов — тоже только пробованной карточке
        # (`SEND_COOL_OWN_TRY`): чужой отказ этой не приговор.
        if not why and uid in cooling and held:
            why = mail_wait_skip(mail_wait_left(int(site_id), uid, str(table)))
        why = why or own.get(int(row.get('id') or 0), '')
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


async def _sites() -> list[dict]:
    """Сайты, где включён хоть один выключатель отправки."""
    # ⚠⚠ Выключатели перечислены **именами, а не выведены из `MAIL_POOLS`**, и это
    # не недосмотр. Застава `test_site_flags_alive.py` ищет читателя флага
    # **внутри функции**: мёртвая константа на уровне модуля читателем не
    # считается — именно так однажды тихо перестала работать `chat_answer_on`.
    # Выведи мы список выражением, `mailing_send_on` исчез бы из поля её зрения,
    # и галочка, перестав читаться по-настоящему, прошла бы незамеченной.
    #
    # ⚠ Расхождение с `MAIL_POOLS` закрывает не derivation, а сторож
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
    column = mail_pool(table).schedule

    return not column or schedule_now(json_column_list(site.get(column)), minutes)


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
            if mail_pool(table).shot_must:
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
