"""Пул писем: ручки страницы «Письма рассылка».

Рассылка делается в два приёма, и это главное решение здесь. Сперва письма
**готовятся** — набирается пул карточек: кто, кому, с каким текстом. Потом их
читают, правят и только затем отправляют.

⚠ **Ради того и разделено, что письма уходят живым людям.** Кнопка «разослать»,
делающая всё разом, не оставляет места посмотреть, что получилось, — а получиться
может что угодно: агент выдумывает, переменные бывают не заполнены, шаблон правили
вчера.

⚠ **Сам набор живёт не здесь**, а в `src/dating/mailing.py`: его зовут двое
— человек кнопкой и круг рассылки по расписанию сайта. Тут только то, что делает
его ручкой: разбор запроса, отказы словами и права.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.auth.auth import AuthUser, auth_required
from src.dating.json_column import json_column_load
from src.dating.mail import MAIL_BODY_MAX
from src.dating.mail_cold_panel import (mail_cold_panel_subject,
                                        mail_cold_panel_want)
from src.dating.mail_send import (DatingMailSendError, mail_send_fail,
                                         mail_send_one)
from src.dating.intention_do import (intention_mail_delivery,
                                     intention_mail_delivery_scope)
from src.dating.mail_reply import (mail_reply_delivery,
                                          mail_reply_delivery_scope)
from src.dating.online import online_show
from src.dating.mail_shot import (DatingMailShotError, mail_shot_join,
                                  mail_shot_ready)
from src.dating.pool_pair import (pool_delivery_where,
                                         pool_mail_answered_where,
                                         pool_pair_girl, pool_pair_joins,
                                         pool_pair_select, pool_pick_where)
from src.dating.mail_wait import mail_wait_girl_said
from src.dating.send_round import (send_card_day_sent, send_card_wait,
                                   send_why)
from src.dating.mailing import (MAILING_BATCH_DEFAULT,
                                       MAILING_BATCH_MAX,
                                       mailing_gaps, mailing_girls,
                                       mailing_make, mailing_people,
                                       mailing_templates)
from src.dating.site_setting import site_setting
from src.uvicorn.routers.dating.pool_handle import (pool_handle_clear,
                                                    pool_handle_drop,
                                                    pool_handle_sender)
from src.uvicorn.routers.setting import setting_timezone_hours
# ⚠ Сборка строки ответа берётся у соседа, а не повторяется здесь: журнал доставки
# показывает ответы теми же полями, что «Письма → Входящие», и вторая сборка
# разошлась бы с первой — у неё, например, лицо приходит из письма (`in_photo`).
#
# ⚠ Цикла нет и быть не может: `mail_in` не знает про `mailing` (проверено), а
# общее у них — только `site_`.

router = APIRouter(prefix='/api/dating/mailing', tags=['dating'])

# Сколько писем отдаём странице разом. Пул читают глазами, и тысячная карточка не
# помогает никому.
MAILING_LIMIT = 300

# Сколько строк на странице журнала доставки. ⚠ **То же число, что у доставки
# инвайтов и писем избранным**: три журнала стоят на соседних вкладках, выглядят
# одинаково и листаются одним пейджером — разные размеры страницы читались бы как
# разница по существу, которой нет.
MAILING_DELIVERY_PER = 25



class DatingMailingGenerate(BaseModel):
    """Чего просят у кнопки «Генерировать письма»."""

    site_id: int = Field(..., gt=0, description='Сайт: его анкеты, его адресаты')
    mail_ids: list[int] = Field(default_factory=list,
                                description='Шаблоны, по которым готовим письма')
    # ⚠ Ноль — «сколько задано настройкой сайта», а не «нисколько». Так ручка
    # остаётся отвечать и тем, кто про это поле не знает.
    limit: int = Field(0, ge=0, le=MAILING_BATCH_MAX,
                       description='Сколько пар пробуем за это нажатие')
    # ⚠ Ноль — «от всех, у кого включена рассылка». Так же, как пустой список
    # шаблонов означает «любым из включённых»: выбор на странице **сужает**.
    profile_id: int = Field(0, ge=0,
                            description='Писать только от этой анкеты')
    first_uid: str = Field('', max_length=32,
                           description='Кого поставить первым — карточка, '
                                       'выбранная в ленте «Все онлайн». '
                                       '⚠ Перестановка, а не отбор')


class DatingMailingEdit(BaseModel):
    """Правка письма в пуле — то, что человек поменял, прочитав."""

    body: str = Field(..., min_length=1, max_length=MAIL_BODY_MAX)


@router.get('', include_in_schema=False)
async def mailing_list(site_id: int = 0, status_: str = 'draft',
                              user: AuthUser = Depends(auth_required)):
    """Пул писем сайта — свежие сверху.

    Args:
        site_id: сайт-закладка. Ноль — пустой список, а не письма всех сайтов.
        status_: `draft` (пул), `sent`, `failed`, `delivery` или `all`. ⚠ **Можно
            несколько через запятую.**

            `delivery` — не статус, а вопрос: «что происходило с доставкой». Он
            шире перечисления `sent,failed`, и вот почему. Неудачная отправка
            **оставляет письмо в пуле** (`draft` с непустым `error`, см.
            `mail_send.py`), чтобы её можно было повторить, — и по статусу
            такое письмо от нетронутого не отличить. Спрашивай вкладка
            «Доставка» `sent,failed`, она молчала бы ровно о тех письмах, ради
            которых на неё и заходят: о тех, что не дошли.

    В ответе, помимо полей строки, — имена анкеты и адресата: карточка показывает
    «от кого кому», и без них страница делала бы два лишних запроса на каждое
    письмо.
    """
    if not int(site_id or 0):
        return {'result': [], 'send_why': ''}

    sql = ('SELECT m.id, m.site_id, m.profile_id, m.mail_id, m.uid,'
           # ⚠ Имя и лицо собеседника — общим куском
           # (`pool_pair.py`): их собирают три пула писем, и свой
           # запрос в каждом однажды разошёлся — у рассылки лица не
           # было вовсе, хотя оно лежало в базе.
           + pool_pair_select('m', own_photo=False) +
           ' m.body, m.status, m.error, m.sent_at, m.created_at,'
           # ⚠ Время последней попытки: по нему страница рисует «последняя
           # попытка HH:MM — не ушло» у карточки, что стоит в пуле (`try_at`,
           # ставит `mail_send.mail_send_try`).
           ' m.try_at,'
           ' p.login AS profile_login, p.profile AS profile_card,'
           ' t.name AS mail_name'
           # ⚠⚠ Снимок письма — **тем же куском**, что у трёх прочих пулов
           # (`mail_shot_join`): в строке лежит номер строки индекса, а превью
           # отдаётся по номеру файла на Диске, и спутать их легко — оба
           # числа, а ошибка видна лишь пустым квадратом. Своё написание здесь
           # разошлось бы с соседями молча.
           + mail_shot_join('m')[0] +
           ' FROM mailing m'
           ' LEFT JOIN profile p ON p.id = m.profile_id'
           ' LEFT JOIN mail t ON t.id = m.mail_id'
           + mail_shot_join('m')[1]
           + pool_pair_joins() +
           ' WHERE m.site_id = %s')
    args = [int(site_id)]

    # ⚠ Незнакомое имя молча отбрасываем, а не отвечаем отказом: `status_` приходит
    # из адреса, и опечатка в нём не повод показывать человеку ошибку вместо писем.
    # Не осталось ни одного знакомого — значит спрашивали про всё.
    asked = [one.strip() for one in str(status_ or '').split(',')]
    wanted = [one for one in asked if one in ('draft', 'sent', 'failed')]

    # ⚠ «Всё про доставку» — это статусы плюс **черновики с причиной отказа**:
    # неудавшаяся отправка оставляет письмо в пуле, и по статусу его от нетронутого
    # не отличить.
    delivery = 'delivery' in asked

    if delivery:
        sql += (" AND (m.status IN ('sent', 'failed')"
                "      OR (m.status = 'draft' AND m.error <> ''))")
    elif wanted:
        sql += ' AND m.status IN (%s)' % ', '.join(['%s'] * len(wanted))
        args.extend(wanted)

    sql += ' ORDER BY m.id DESC LIMIT %s'
    args.append(MAILING_LIMIT)

    async with mysql_get_db_async() as db:
        await db.execute(sql, tuple(args))
        rows = await db.fetchall()

    # Тема — **той же функцией, что на отправке** (`mail_cold_panel_subject`), и
    # только там, где её правда шлют: панель сочиняет письма сайтов без ручки.
    # Сайты с ручкой тему не отправляют вовсе — там её рождает сайт, и строка
    # «Тема» в окне врала бы о письме, у которого темы нет.
    panel = await mail_cold_panel_want(int(site_id), 'mailing')

    result = [{**_answer(row),
               'subj': (mail_cold_panel_subject(str(row['body']))
                        if panel else ''),
               # ⚠ Время последней попытки — `_answer` собирает словарь по
               # списку полей, и выбранный запросом столбец сам сюда не едет;
               # строкой, как прочие метки времени.
               'try_at': str(row.get('try_at') or '')}
              for row in rows]

    # ⚠ Почему карточка стоит — **правилами очереди**
    # (`send_round.send_card_wait`), и только у черновиков: ушедшим и
    # похороненным вопрос «почему ждёт» не стоит.
    waits = await send_card_wait(
        int(site_id), 'mailing',
        [one for one in result if one['status'] == 'draft'])
    for one in result:
        one['wait'] = waits.get(int(one['id']), '')

    # ⚠ Отказ сайта, закрывший анкете письма, — сырым текстом и минутой: окно
    # письма показывает его у карточки, которая сама к сайту не ходила.
    girl_said = mail_wait_girl_said(int(site_id), 'mailing')
    for one in result:
        said = girl_said.get(int(one.get('profile_id') or 0)) if one['wait'] else None
        one['wait_said'] = str((said or {}).get('said') or '')
        one['wait_at'] = str((said or {}).get('at') or '')

    # ⚠ Что уже ушло из анкеты за 24 часа — рядом с причиной ожидания, в той же
    # подсказке карточки (`send_round.send_card_day_sent`): «ждёт» без ответа на
    # «много ли она уже написала» заставляло бы человека считать это самому по
    # «Доставке». Считается **одним запросом по анкетам страницы**, а не на
    # карточку; показывать или нет — решает чип, здесь поле есть у всех.
    day = await send_card_day_sent(result)
    for one in result:
        one['day_sent'] = day.get(int(one.get('profile_id') or 0), {})

    return {'result': result,
            # ⚠ Почему полный пул не уходит — вместе со списком: «50 из 50» без
            # объяснения читается как поломка (`send_round.py`).
            'send_why': await send_why(int(site_id), 'mailing',
                                              await setting_timezone_hours())}


@router.get('/delivery', include_in_schema=False)
async def mailing_delivery(site_id: int = 0, profile_id: int = 0, uid: str = '',
                                  page: int = 1, per: int = 0,
                                  user: AuthUser = Depends(auth_required)):
    """Журнал доставки писем: **рассылка и ответы одним списком**, страницей.

    Args:
        site_id: сайт-закладка. Ноль — пустой список.
        profile_id: только письма этой анкеты. Ноль — всех.
        uid: только письма этому собеседнику. Пусто — всем.

            ⚠ Отбор именами — нажатием по имени **в строке журнала**, как у инвайтов
            (§3.9) и у писем избранным. Обе стороны порознь и обе разом.

            ⚠⚠ Считается он **на сервере**, вместе со страницей: отбери мы среди
            присланного, «все письма Семёну» означало бы «те из них, что попали на
            открытую страницу», — а журнал растёт на письмо в минуту.
        page: страница, с единицы. Больше последней — отдаём последнюю.
        per: сколько строк на ней. Ноль — умолчание `MAILING_DELIVERY_PER`.

    Returns:
        dict: `result` — строки обоих родов, свежие сверху, у каждой `kind`
        (`mailing` — ушло по шаблону рассылки, `reply` — ответ на его письмо).
        Рядом `total`, `page`, `pages` — ими страница рисует пейджер.

        ⚠⚠ Ответы — **только парам, которых нет в избранных**: ответ избранному живёт
        в журнале «Фаворитов» (§3.7.7). Журналы делят их без пересечения, и вместе это
        все ответы ровно по одному разу.

    ## ⚠⚠ Почему ручка одна, а не две

    Страница показывала этот журнал **двумя запросами** и сливала их у себя. Со
    страницами так нельзя: «вторая страница рассылки» плюс «вторая страница
    ответов» — не вторая страница журнала, и число страниц по такому слиянию
    посчитать нечем. Отсюда одна ручка: она и сливает, и считает.

    ⚠ **Метку `kind` ставит сервер.** Страница не должна угадывать род письма по
    набору полей: карточки выглядят одинаково («Diana → Semen»), а вещи разные —
    первое ушло незнакомому по шаблону, второе написано на его письмо.

    ## ⚠⚠ Как берётся страница: слияние двух отсортированных списков

    Чтобы отдать первые `page * per` строк журнала, довольно взять по столько же
    свежих из каждой таблицы, слить и отрезать нужный кусок: строки за этим
    пределом в срез не попадут ни при каком порядке. Счёт — сумма двух `COUNT` по
    тем же условиям.

    ⚠ **Цена приёма растёт с номером страницы**: сороковая страница по 25 строк
    читает по тысяче строк из каждой таблицы. Журнал читают с первых страниц, и это
    терпимо; станет мало — надо идти дальше `UNION ALL` по скелету
    (`источник, id, время`) со страницей на нём и дозагрузкой полных строк по
    ключам. Приём выбран сознательно, и предел его назван, чтобы следующий читатель
    не считал это недосмотром.
    """
    if not int(site_id or 0):
        # ⚠ Поля пейджера есть и в пустом ответе: страница читает их без проверок,
        # и `pages: undefined` нарисовало бы пейджер из одной мёртвой страницы.
        return {'result': [], 'page': 1, 'pages': 1, 'total': 0}

    per = min(int(per or 0) or MAILING_DELIVERY_PER, MAILING_LIMIT)
    page = max(1, int(page or 1))
    # Сколько свежих строк хватит взять из каждой таблицы, чтобы отрезать нужную
    # страницу слияния.
    take = page * per

    # ⚠ Отбор именами — общей `pool_pick_where` для писем и `…_scope` для ответов:
    # то же условие, что уйдёт в выборку ниже. Разойдись счёт с выборкой — число
    # страниц перестало бы отвечать содержимому.
    own, own_args = pool_pick_where('m', int(profile_id), str(uid or ''))
    # ⚠⚠ `favorites=False` — это **не «без отбора»**, а вторая половина: ответы парам,
    # которых нет в звёздочках. Пары из звёздочек показывает журнал «Фаворитов», и
    # прежде строка честно попадала в оба — человек это отменил.
    reply_join, reply_where, reply_args = mail_reply_delivery_scope(
        favorites=False, profile_id=int(profile_id), uid=str(uid or ''))
    # ⚠⚠ **Третий источник — письма по обещаниям.** Журнал «Писем» отвечает на
    # «что вообще ушло с сайта», и письмо по обещанию уходит так же: живому
    # человеку, от имени анкеты, однажды и навсегда. У него есть своя вкладка,
    # и повтор намеренный — род строки написан на ней чипсом.
    #
    # ⚠ Деления между журналами у этих строк нет, в отличие от ответов: те
    # делятся по звёздочке, чтобы не показаться дважды. Здесь же показ в двух
    # журналах — сам смысл правки: искать ушедшее письмо человек идёт в
    # «Письма», а не в занятие, которым оно вызвано.
    deed, deed_args = intention_mail_delivery_scope(int(profile_id),
                                                   str(uid or ''))

    # Тема — тем же правилом, что у пула выше: только там, где панель её
    # правда шлёт, и из начала самого письма.
    panel = await mail_cold_panel_want(int(site_id), 'mailing')

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT (SELECT COUNT(*) FROM mailing m WHERE m.site_id = %s'
            + pool_delivery_where('m') + own +
            ') AS letters,'
            ' (SELECT COUNT(*) FROM mail_reply r' + reply_join +
            '   WHERE r.site_id = %s' + reply_where +
            ') AS replies,'
            ' (SELECT COUNT(*) FROM intention_mail m WHERE m.site_id = %s'
            + deed +
            ') AS deeds',
            tuple([int(site_id)] + own_args + [int(site_id)] + reply_args
                  + [int(site_id)] + deed_args))
        counts = (await db.fetchone()) or {}
        total = (int(counts.get('letters') or 0)
                 + int(counts.get('replies') or 0)
                 + int(counts.get('deeds') or 0))

        pages = max(1, -(-total // per))
        # ⚠ Страницу поправляем, а не отвергаем: журнал мог укоротиться, пока
        # человек листал, и отказ вместо последней страницы читался бы как поломка.
        page = min(page, pages)
        take = page * per

        # ⚠ Письма рассылки — **тем же запросом, что пул** (`mailing_list`): поля
        # собираются одним куском (`pool_pair_select`), и второй запрос за теми же
        # строками разошёлся бы с первым на первой правке.
        await db.execute(
            'SELECT m.id, m.site_id, m.profile_id, m.mail_id, m.uid,'
            + pool_pair_select('m', own_photo=False) +
            ' m.body, m.status, m.error, m.sent_at, m.created_at, m.author,'
            ' p.login AS profile_login, p.profile AS profile_card,'
            ' t.name AS mail_name'
            # ⚠ Кадр — тем же куском, что у пула: строка журнала показывает
            # снимок чипсом (`letterShotChip`), и без колонки письмо со снимком
            # ничем не отличалось бы в «Доставке» от письма без него.
            + mail_shot_join('m')[0] +
            ' FROM mailing m'
            ' LEFT JOIN profile p ON p.id = m.profile_id'
            ' LEFT JOIN mail t ON t.id = m.mail_id'
            + mail_shot_join('m')[1]
            + pool_pair_joins() +
            ' WHERE m.site_id = %s'
            + pool_delivery_where('m') + own
            # ⚠ По времени события, а не по номеру: журнал читают как ленту «что
            # происходило», и неудача, случившаяся позже удачи, обязана стоять выше.
            # У неудачной `sent_at` нет вовсе — его снимает сама неудача.
            + ' ORDER BY COALESCE(m.sent_at, m.created_at) DESC, m.id DESC'
            ' LIMIT %s',
            tuple([int(site_id)] + own_args + [take]))
        letters = [{**_answer(row), 'kind': 'mailing',
                    'subj': (mail_cold_panel_subject(str(row['body']))
                             if panel else '')}
                   for row in (await db.fetchall()) or []]

        # ⚠⚠ Ответы читает **общая функция** (`mail_reply_delivery`), а не свой
        # запрос: тот же журнал есть на «Фаворитах», и вторая копия чтения разошлась
        # бы с первой — полями, порядком или условием отбора.
        #
        # ⚠ Здесь **вторая половина** ответов: пары, которых нет в звёздочках. Первую
        # показывает «Фавориты → Доставка», и делят они их без пересечения.
        replies = await mail_reply_delivery(db, int(site_id), take, favorites=False,
                                           profile_id=int(profile_id),
                                           uid=str(uid or ''))

        # ⚠ Тем же соединением и с тем же `take`: слияние режет страницу по
        # общему ключу времени, и список своего размера сдвинул бы срез.
        deeds = await intention_mail_delivery(db, int(site_id), take,
                                              profile_id=int(profile_id),
                                              uid=str(uid or ''))

    # ⚠ Ключ сортировки — **время события**, и он же стоит в обоих запросах.
    # Разойдись они — срез брал бы строки не по тому порядку, в котором их считали.
    #
    # ⚠ `updated_at` в ключе — ради **ответов**: у неудачного это единственное его
    # время (`sent_at` снимает сама неудача). У писем рассылки столбца нет вовсе, и
    # для них звено просто пустое.
    rows = sorted(letters + replies + deeds,
                  key=lambda one: (str(one.get('sent_at')
                                       or one.get('updated_at')
                                       or one.get('created_at') or ''),
                                   int(one.get('id') or 0)),
                  reverse=True)

    return {'result': rows[(page - 1) * per:page * per],
            'page': page, 'pages': pages, 'total': total}


@router.get('/gaps', include_in_schema=False)
async def mailing_gaps_list(site_id: int = 0,
                                   user: AuthUser = Depends(auth_required)):
    """Каким анкетам сайта нечем заполнить письмо.

    ⚠ **Отдельной ручкой, а не полем в списке анкет.** Список анкет читают все
    четыре вкладки и вторая страница, а ответ здесь нужен одной: считать его
    всем — это лишний обход шаблонов и значений на каждое обновление списка.

    Args:
        site_id: сайт-закладка. Ноль — пустой ответ: анкеты выбираются по сайту.

    Returns:
        dict: `result` — анкета (строкой, ключом объекта) → чего не хватает. В
        ответе **только проблемные**: пустой объект значит «все готовы».
    """
    if not int(site_id or 0):
        return {'result': {}}

    gaps = await mailing_gaps(int(site_id))

    return {'result': {str(profile_id): names for profile_id, names in gaps.items()}}


@router.post('/generate', include_in_schema=False)
async def mailing_generate(payload: DatingMailingGenerate,
                                  user: AuthUser = Depends(auth_required)):
    """Набирает пул: письма по выбранным шаблонам.

    Returns:
        dict: `made` — сколько письмо готово, `skipped` — сколько пар пропущено из-за
        нехватки переменных, `reasons` — чего именно не хватило (первые несколько),
        `left` — сколько пар осталось на следующее нажатие.

    Raises:
        HTTPException: 422 — шаблонов нет вовсе, нет анкет с рассылкой или в сети
            никого нет.

    ⚠ **Пустой `mail_ids` — «любой из всех включённых»**, а не отказ: выбор шаблонов
    сужает набор, а не открывает его. Так же и `profile_id`: ноль — от всех анкет с
    рассылкой, номер — только от этой.

    ⚠ **Повторное нажатие продолжает с того же места**, а не делает то же самое:
    пары, для которых письмо уже лежит в пуле или ушло, пропускаются. Поэтому
    кнопку можно жать, пока пул не наберётся, и не бояться дублей.
    """
    site_id = int(payload.site_id)
    mail_ids = [int(one) for one in (payload.mail_ids or []) if int(one) > 0]

    # ⚠ **Пустой выбор — «любой из всех», а не отказ.** Прежде здесь стоял 422
    # «выберите хотя бы один шаблон»: рассудили, что молчаливую рассылку всеми
    # человек не заказывал. На деле выходило наоборот — выбирать приходилось перед
    # каждым нажатием, хотя обычно всё равно, каким шаблоном писать.
    #
    # Теперь выбор означает **сужение**: отметил три — пишем ими, не отметил ничего
    # — берём из всех включённых. Отказаться от сужения можно кнопкой сброса рядом
    # со списком. Тот же порядок, что у круга по расписанию, где выбирать некому.
    templates = await mailing_templates(site_id, mail_ids)
    if not templates:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=('на этом сайте нет включённых шаблонов — заведите их на «Письмах»'
                    if not mail_ids else 'выбранных шаблонов на этом сайте нет'))

    # ⚠ Пустоту называем **до** набора, а не после. Набор на пустом месте вернул бы
    # «сделано 0», и человек прочитал бы это как «сходили и ничего не нашлось» —
    # тогда как на деле он не включил рассылку ни одной анкете.
    # ⚠ Отбор требует и **сети**: письмо уходит от её имени, и сайт покажет
    # получателю отправителя, которого на сайте нет. Причину называем вслух —
    # «нет анкет с рассылкой» человек прочитал бы как «сними галочку где-то ещё»,
    # хотя галочка на месте, а девушка просто спит.
    girls = await mailing_girls(site_id)
    if not girls:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='нет анкет, готовых к рассылке: нужна включённая рассылка '
                   '(«Анкеты») и статус «в сети» — письма готовятся только от '
                   'тех, кто сейчас на сайте')

    # ⚠ Выбранная анкета без рассылки — **отказ, а не молчаливый ноль**. Человек
    # выбрал её в списке и нажал кнопку: «сделано 0» он прочитал бы как «адресатов
    # не нашлось», а дело в галочке, которую он видит на другой странице.
    profile_id = int(payload.profile_id or 0)
    # Выбранный в ленте — вперёд очереди. ⚠ Не отбор: остальные адресаты
    # остаются, а уже занятого пропустит `_taken`, как и прежде.
    first_uid = str(payload.first_uid or '').strip()
    if profile_id and not any(girl['id'] == profile_id for girl in girls):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=('выбранная анкета не готова к рассылке: либо у неё выключена '
                    'рассылка (включают на «Анкетах»), либо она сейчас не в сети '
                    '— письма готовятся только от тех, кто на сайте'))

    if not await mailing_people(site_id):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='в сети сейчас никого нет — некому писать')

    # ⚠ **Сколько готовить, говорит кнопка.** Настройки сайта здесь больше нет:
    # порция (`mailing_batch`) отвечала на тот же вопрос, что и потолок пула,
    # вторым голосом, а круг теперь добирает пул целиком (`mailing_round.py`).
    #
    # Числа с кнопки нет (старая вкладка, другой клиент) — берём умолчание:
    # столько, сколько прежде брала настройка по умолчанию.
    limit = min(int(payload.limit or 0) or MAILING_BATCH_DEFAULT,
                MAILING_BATCH_MAX)

    result = await mailing_make(site_id, templates, limit, profile_id,
                                       first_uid)

    return {'result': {**result, 'limit': limit}}


@router.put('/{mailing_id}', include_in_schema=False)
async def mailing_edit(mailing_id: int, payload: DatingMailingEdit,
                              user: AuthUser = Depends(auth_required)):
    """Правит текст письма в пуле.

    Raises:
        HTTPException: 404 — письма нет; 409 — оно уже ушло.

    ⚠ **Отправленное не правится.** Журнал отвечает на вопрос «что человек
    получил», и задним числом этот ответ меняться не должен.

    ⚠ Поправленный текст — уже **текст человека**: `author = 'human'`
    (правило владельца 29.11.2026, сбор писем живых людей). Только при
    настоящей правке — «открыл и сохранил как было» автора не меняет. ⚠ Метка
    считается **до** записи тела: MySQL присваивает слева направо.
    """
    row = await _row(mailing_id)
    if row['status'] != 'draft':
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail='письмо уже ушло — его текст не меняется')

    async with mysql_get_db_async() as db:
        await db.execute("UPDATE mailing SET author = IF(body <> %s, 'human', author),"
                         ' body = %s WHERE id = %s',
                         (payload.body, payload.body, int(mailing_id)))
        await db.connection.commit()

    return {'result': await _row(mailing_id)}


@router.post('/{mailing_id}/send', include_in_schema=False)
async def mailing_send(mailing_id: int,
                              user: AuthUser = Depends(auth_required)) -> dict:
    """Отправляет одно письмо из пула — то, на кнопку которого нажали.

    Returns:
        dict: письмо после отправки — страница показывает новое состояние, не
        перечитывая пул целиком.

    Raises:
        HTTPException: 404 — письма нет; 409 — не ушло, с причиной словами.

    ⚠ **Отправку заводит человек, а не круг.** Письма уходят живым людям, и решение
    «это письмо отправить» принимается по прочтении — на карточке, где текст перед
    глазами. Кругового отправителя нет вовсе (`mail_send.py`).

    ⚠ **Не ушло — 409, а не 500.** Отказ сайта («слишком часто», «пароль не подошёл»)
    это не поломка панели: она отработала верно и принесла причину. Пятисотый увёл бы
    человека искать ошибку у нас.

    ⚠ **Не ушло — письмо остаётся в пуле.** Причина ложится в `error`, строка
    остаётся `draft`, и попробовать можно ещё раз. Почему не `failed` — в
    `mail_send.py`.

    ⚠⚠ **Ответившему письмом кнопка тоже отказывает — 409.** Рассылка это холодное
    обращение, и его письмо обращение заканчивает: дальше работает «приставание»
    (§3.7.7). Правило одно на круг и на кнопку (`pool_mail_answered_where`): дай мы
    человеку послать то, что круг отвергает, — вторая дверь сделала бы ровно ту
    беду, от которой закрыта первая, и ровно тогда, когда карточка полежала в пуле.

    Открыто всем вошедшим, как и правка письма: с пулом работает оператор, и это
    та самая работа, ради которой панель и открывают.
    """
    letter = await _row(mailing_id)

    if await _answered(mailing_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='он уже ответил письмом: рассылка таким не уходит — '
                   'с ним работает «приставание» на «Фаворитах»')

    profile = await pool_handle_sender(int(letter['profile_id']), 'письма')
    site_id = int(letter['site_id'])

    base = str(await site_setting(site_id, 'api_base')).strip()
    password = str(await site_setting(site_id, 'api_password')).strip()

    # ⚠⚠ Снимок готовится **до** отправки и **одной дверью** с кругом
    # (`mail_shot_ready`): между `check-send` и `send` в сеть не ходят, а своя
    # подготовка у кнопки разошлась бы с круговой — и одно письмо круг послал
    # бы с кадром, а кнопка то же послала текстом. Исход при неудаче **тот же,
    # что у круга**: две двери не выдумывают два правила. Номер снимка при
    # этом снимается — иначе память запомнила бы кадр показанным, хотя он никуда
    # не ушёл, и по другой памяти тот же кадр ушёл бы вторым.
    if int(letter.get('gallery_file_id') or 0):
        try:
            letter = await mail_shot_ready(letter)
        except DatingMailShotError as e:
            letter = {**letter, 'gallery_file_id': 0}
            logger_info(f'[dating] письмо #{mailing_id} уйдёт текстом: {e}')

    try:
        await mail_send_one(letter, profile, base, password)
    except DatingMailSendError as e:
        # ⚠ Причину храним **до** ответа: страница покажет её на карточке, а человек
        # закроет вкладку и вернётся завтра — в ответе HTTP её к тому времени нет.
        # ⚠ Но **не всякую**: временная причина письмо не портит — решает это
        # `mail_send_fail`, одна дверь на круг и три кнопки.
        await mail_send_fail(letter, e)
        logger_info(f'[dating] письмо #{mailing_id} не ушло: {e}')

        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))

    return {'result': await _row(mailing_id)}


@router.delete('', include_in_schema=False)
async def mailing_clear(site_id: int = 0,
                               user: AuthUser = Depends(auth_required)):
    """Очищает пул сайта — разом всё, что ещё не ушло.

    Args:
        site_id: сайт-закладка. Ноль — отказ, а не «очистить у всех»: очистка
            необратима, и промах в одну цифру стоил бы чужого пула.

    Returns:
        dict: `dropped` — сколько писем убрано.

    Raises:
        HTTPException: 422 — сайт не назван.

    ⚠ **Убираются только черновики.** Ушедшие письма остаются: они уже случились,
    и стереть запись значило бы соврать журналу — то же правило, что у удаления по
    одному.

    ⚠ **Путь без номера, и объявлен он до `/{mailing_id}`.** Иначе пустой хвост
    однажды прочитался бы как номер письма — тот же порядок, что у `/draft` и
    `/var` на «Письмах» (`api.md`, §3.7).
    """
    return await pool_handle_clear('mailing', site_id, what='рассылки')


@router.delete('/{mailing_id}', include_in_schema=False)
async def mailing_drop(mailing_id: int,
                              user: AuthUser = Depends(auth_required)):
    """Убирает письмо из пула.

    Raises:
        HTTPException: 404 — письма нет; 409 — оно уже ушло.

    Убрать из пула — значит «это письмо не пойдёт». Ушедшее удалить нельзя: оно уже
    случилось, и стереть запись значило бы соврать журналу.
    """
    return await pool_handle_drop(
        'mailing', mailing_id,
        missing=f'письма #{mailing_id} нет',
        sent='письмо уже ушло — из журнала оно не убирается')


# ── Приватное ────────────────────────────────────────────────────────────────


#
# ⚠ Здесь только то, что превращает строку базы в ответ странице. Сам набор
# писем — в `src/dating/mailing.py`: его зовёт и круг рассылки, а круг
# не должен ходить в роутеры.

async def _answered(mailing_id: int) -> bool:
    """Ответил ли адресат этого письма — её же анкете, письмом.

    ⚠⚠ **Спрашиваем тем же условием, которым отбирает круг**
    (`pool_mail_answered_where`): правило одно, запрос другой. Круг спрашивает
    «дай годные письма сайта», здесь вопрос «годно ли это» — и напиши мы его
    своими словами, две проверки разошлись бы на первой правке. Тот же приём и тот
    же довод, что у кнопки инвайта (`invite_send._answered`).

    Запрос построен **от отрицания**: строка приходит, когда адресат письмом не
    отвечал. Так условие остаётся дословно тем же, что в очереди, и его не
    приходится переворачивать — перевёрнутая копия и есть второе правило.

    ⚠ Сбой базы — **«отвечал»**, то есть отказ слать. Не зная, был ли ответ, мы
    рискуем рассылкой поверх живой переписки; цена ошибки в другую сторону — одно
    неотправленное письмо, которое человек пошлёт повторным нажатием.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT 1 AS free_ FROM mailing m WHERE m.id = %s'
                             + pool_mail_answered_where('m'), (int(mailing_id),))

            return not await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] письмо #{mailing_id}: не спросить, '
                    f'отвечал ли он: {e}')

        return True


async def _row(mailing_id: int) -> dict:
    """Письмо по номеру или 404."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT m.id, m.site_id, m.profile_id, m.mail_id, m.uid,'
            + pool_pair_select('m', own_photo=False) +
            ' m.body, m.status, m.error, m.sent_at, m.created_at,'
            ' p.login AS profile_login, p.profile AS profile_card,'
            ' t.name AS mail_name,'
            # ⚠ Номер снимка — **кнопке**: карточке кадр показывают колонками
            # `gallery_file`/`gallery_path` из куска ниже, а отправке решать,
            # что готовить, надо по номеру. Без него `mail_shot_ready` не узнал
            # бы о кадре, и клик досылал бы текстом то, что круг послал бы с ним.
            ' m.gallery_file_id'
            # ⚠ Снимок — **тем же куском**, что у пула (`mailing_list`): окно
            # письма рисует кадр парой `letterShot`, и без колонки оно молчало
            # бы о фотографии, которая ушла этим письмом.
            + mail_shot_join('m')[0] +
            ' FROM mailing m'
            ' LEFT JOIN profile p ON p.id = m.profile_id'
            ' LEFT JOIN mail t ON t.id = m.mail_id'
            + mail_shot_join('m')[1]
            + pool_pair_joins() +
            ' WHERE m.id = %s', (int(mailing_id),))
        row = await db.fetchone()

    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f'письма #{mailing_id} нет')

    # Тема — как в списке (`mailing_list`): кнопка подставляет этот ответ в
    # строку пула, и без темы окно отправленного письма молчало бы о том,
    # что на самом деле ушло.
    panel = await mail_cold_panel_want(int(row['site_id']), 'mailing')

    return {**_answer(row),
            'subj': (mail_cold_panel_subject(str(row['body']))
                     if panel else '')}


def _answer(row: dict) -> dict:
    """Строка базы в ответ странице."""
    card = json_column_load(row.get('profile_card'))

    # В сети ли адресат — **из снимка ленты, а не походом на сайт**. Тем же
    # `online_show`, что и карточки собеседников: правило одно, и вторая
    # копия разошлась бы. Снимок держит свежим круг ленты, страница его не трогает.
    #
    # ⚠ Два поля, а не одно: «не в сети» и «не знаем» подписываются по-разному, и
    # слить их в `online: False` значило бы соврать про каждого, кого не было в
    # последнем снимке.
    online = online_show(int(row['site_id']), str(row['uid']))

    got = {'online': bool(online.get('online')),
            'online_known': bool(online.get('known')),
            'id': int(row['id']),
            'site_id': int(row['site_id']),
            'profile_id': int(row['profile_id']),
            'mail_id': int(row['mail_id'] or 0),
            'uid': str(row['uid']),
            'name': str(row['name']),
            'body': str(row['body']),
            'status': str(row['status']),
            'error': str(row['error'] or ''),
            'sent_at': row['sent_at'],
            'created_at': row['created_at'],
            # Кто написал — значок в журнале доставки; пул столбец не выбирает.
            'author': str(row.get('author') or ''),
            'mail_name': str(row.get('mail_name') or 'шаблон удалён'),
            # ⚠ Переносим **явно**: `_answer` собирает свой словарь по списку
            # полей, а не правит строку, и выбранный запросом столбец до
            # страницы сам не доедет — карточка молча лишится снимка, хотя
            # письмо уйдёт с ним. Та же грабля, что у журнала ответов
            # (`mail_reply.py`): там её нашли и описали, здесь поле просто
            # не попало в список.
            'gallery_file': str(row.get('gallery_file') or ''),
            'gallery_path': str(row.get('gallery_path') or ''),
            # ⚠ Номер — **с тем же явным переносом**: кнопка по нему решает,
            # готовить ли снимок (`mail_shot_ready`). Та же грабля, что у двух
            # строк выше: выбранный запросом столбец не едет в ответ сам.
            'gallery_file_id': int(row.get('gallery_file_id') or 0)}

    # ⚠ Имя, лицо и номер анкеты — тем же общим куском, что у остальных
    # пулов: окно письма рисует обе стороны одним видом (`talkSide`).
    return pool_pair_girl(got, card or {})
