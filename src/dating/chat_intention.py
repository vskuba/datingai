"""Намерения разговора: что агент пообещал и исполнено ли это.

Агент `dating_talk` по ходу разговора принимает решения, которых нет в тексте
ответа: «она обещала прислать фото», «он просил не писать до вечера». Сосед
помечает их инструментом `chat_intention_add` и отдаёт списком в ключе
`intentions` ответа `/chat/ask`. Этот модуль — **единственная дверь** к таблице,
где такое обещание ждёт исполнения.

## ⚠ Это не копия `companion_intention` у соседа

Та решает другую задачу: отметкой времени режет историю надвое, чтобы одно
обещание не приезжало на каждом следующем ответе. Там дедупликация внутри
разговора, здесь очередь работы.

## Кто это исполняет

`intention_do.py` — берёт открытое намерение, выбирает снимок по приметам
контекста и кладёт письмо в `intention_mail`; уносит его общий круг отправки.
Сегодня исполняется одна метка, `she_promised_send_photo`; неизвестная **ждёт
в пуле**, а не считается сделанной — метки присылает workflow у соседа, и
новая появится раньше своего исполнителя.

⚠ Отдельной «двери для исполнителя» здесь **нет и заводить её не надо**: открытые
намерения он берёт тем же `chat_intention_rows(site_id, status='open')`, что и
вкладка. Такая дверь была написана заранее и три дня простояла без единого
вызывающего, повторяя чужой отбор, — то есть ровно тем, что правила зовут
размазанным знанием.

⚠⚠ **Закрывает намерение не исполнитель, а `mail_send_mark`** — точка, через
которую проходят обе дороги письма, круг и кнопка. Своя отметка у каждой
разошлась бы: одна закрывала бы обещание, другая забывала, и тот же снимок
ушёл бы второй раз по следующему обещанию.

## ⚠ Пара — это «сайт и человек»

Номер собеседника уникален в пределах сайта, а не вообще, и ключ уникальности —
`(site_id, uid, profile_id, open_intention)`. Анкета в него входит: обещание
даёт она, и обещание другой девушки тому же человеку — своё.
"""

import json

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.gallery import GALLERY_PREVIEW_THUMB_W, gallery_img_url
from src.dating.json_column import json_column_load

# Предел длины метки, знаков — ровно тот, что у соседа
# (`CHAT_INTENTION_LENGTH_MAX` в его `chat_intention.py`): длиннее он не
# принимает, значит приехать не может.
#
# ⚠ Проверка стоит здесь, а не в двери к соседу: столбец принадлежит этому
# модулю. Полагаться на чужой предел нельзя — он правится у соседа.
CHAT_INTENTION_LENGTH_MAX = 100

# Предел заметки об исполнении, знаков — длина столбца `done_note`.
#
# ⚠⚠ Режем **мы**, а не база. MySQL в строгом режиме отвергает длинную вставку
# ошибкой, и закрытие намерения сорвалось бы из-за того, что исполнитель написал
# в заметке лишнего. Дело уже сделано — терять отметку из-за текста нельзя.
CHAT_INTENTION_NOTE_MAX = 500

# Строк на странице по умолчанию. Столько же, сколько у чёрного списка: списки
# соседние по виду, и разная высота читалась бы как разная важность.
CHAT_INTENTION_PAGE = 50

# Метка абзаца в письме агента.
#
# ⚠⚠ **Живой перенос строки в контексте прийти не может.** Контекст собирается
# у соседа склейкой JSON **текстом** (`{"letter": "%intention_letter%"}` шагом
# workflow), а перенос внутри строкового литерала JSON запрещён — разбор
# падает, и контекст приезжает **пустым**. Ровно это и случилось, как только
# письмо стало многоабзацным: модель написала три абзаца, а карточка вышла без
# текста вовсе.
#
# Поэтому абзац приезжает меткой, а разворачиваем его здесь. Чинить это на
# стороне соседа значило бы учить склейку экранированию — то есть городить
# JSON в шаблонизаторе, который про JSON ничего не знает.
CHAT_INTENTION_PARAGRAPH = '[P]'

# Префиксы заметок исполнения, в которых упоётся имя снятого файла. Их двое —
# двери, закрывающие намерение **снимком**: «ушло в чат со снимком …»
# (`intention_do.intention_chat_send`) и «снимок ушёл с ответом: …»
# (`answer._gift_close`). Читатель по ним находит снимок для **старых** строк,
# закрытых до того, как номер снимка стал писаться в контекст. Заметка двери
# письма («отправлено фото письмом: …») имени не несёт — строки письма
# покрыты картой вкладки «Написано» и меткой в контексте.
_DONE_NOTE_SHOTS = ('ушло в чат со снимком ', 'снимок ушёл с ответом: ')


async def chat_intention_put(profile_id: int, site_id: int, uid: str,
                             intentions: dict, message_id: int = 0) -> int:
    """Заводит намерения пары **ждущими доставки**. Отдаёт, сколько новых легло.

    Args:
        profile_id: чьё намерение — анкета, от чьего имени шёл разговор.
        site_id: сайт собеседника.
        uid: номер собеседника на сайте.
        intentions: намерения объектом «метка → контекст», как приехали от
            соседа. Контекст — с чем исполнять: текст письма, приметы снимка,
            время звонка; пустой законен.
        message_id: номер обмена разговора у соседа — по нему намерение
            откроется, когда реплика вправду уйдёт (`chat_intention_delivered`).

    ## ⚠⚠⚠ Строка ложится `waiting`, а не `open`

    Намерение даётся **в реплике**, и пока та не ушла, обещания не было.
    Прежде строка заводилась открытой — по ответу прогона, то есть до
    отправки, — и это вскрылось живьём: инициатива Olga → Benoit не ушла (сайт
    ответил `IsSuccess:false`), а намерение «пришлю фото письмом» встало в пул.
    Круг собрал бы письмо со снимком человеку, который обещания не слышал.

    ⚠ Открывает строку только доставка, и это **единственная** дорога в `open`.

    Returns:
        int: сколько строк вправду завелось. Ноль — всё уже лежало открытым
        либо писать было нечего, и это не ошибка.

    ## ⚠⚠ Повтор открытой строки — обычный исход, а не поломка

    Одно обещание держится в истории разговора много реплик, и агент вправе
    пометить его снова. Ключ базы такую вставку отвергает сам (`INSERT
    IGNORE`), и вызывающему довольно знать число новых. Выполненная строка ключ
    отпускает — следующее такое же обещание ляжет своей строкой.

    ⚠ Повторы внутри одной пачки тоже схлопывает ключ, а не разбор: одно
    правило вместо двух.

    ⚠ Пустой `uid` или пустая анкета — не пишем: намерению не к кому
    принадлежать.

    ## ⚠⚠ Контекст у открытой строки обновляется, а метка — нет

    Повтор метки ключ отвергает (`INSERT IGNORE`), но контекст при этом **не
    теряется**: свежий точнее прежнего — он собран по более полной истории
    разговора. Отсюда `ON DUPLICATE KEY UPDATE` на одну колонку: ключ остаётся
    защитой от дублей строк, а контекст догоняет.

    ⚠ Пустой контекст прежний **не затирает**: прогон, который пометил
    намерение, но не собрал контекст, не должен обнулять работу прошлого.
    """
    said = _pairs(intentions)

    if not (int(profile_id or 0) and str(uid or '').strip() and said):
        return 0

    put = 0

    async with mysql_get_db_async() as db:
        for one, context in said:
            await db.execute(
                'INSERT INTO chat_intention'
                '  (profile_id, site_id, uid, intention, context,'
                '   message_id, status)'
                " VALUES (%s, %s, %s, %s, %s, %s, 'waiting') AS new"
                # ⚠ `IF(new.context IS NULL, …)`, а не просто присваивание:
                # пустой контекст свежего прогона не должен стирать собранный
                # прошлым.
                #
                # ⚠ Через псевдоним строки (`AS new`), а не `VALUES(context)`:
                # MySQL 8.0.20 объявил вторую запись устаревшей, и живой прогон
                # кричит об этом предупреждением на каждую метку.
                #
                # ⚠⚠ Прежнее значение называется **с таблицей**
                # (`chat_intention.context`): с псевдонимом рядом голое имя
                # становится неоднозначным, и MySQL отвечает отказом 1052, а не
                # догадкой.
                ' ON DUPLICATE KEY UPDATE'
                '   context = IF(new.context IS NULL,'
                '                chat_intention.context, new.context)',
                (int(profile_id), int(site_id or 0), str(uid).strip(), one,
                 json.dumps(context, ensure_ascii=False) if context else None,
                 int(message_id or 0)))
            # ⚠ `rowcount` у `ON DUPLICATE KEY UPDATE` равен 2 при обновлении и
            # 1 при вставке: считаем только новые строки.
            put += int(db.rowcount == 1)

        await db.connection.commit()

    if put:
        logger_info(f'[dating] намерений записано: {put} '
                    f'(анкета {int(profile_id)}, собеседник {str(uid).strip()})')

    return put


async def chat_intention_delivered(message_id: int) -> int:
    """Реплика ушла — её намерения становятся открытыми. Отдаёт, сколько.

    Args:
        message_id: номер обмена разговора у соседа. Ноль — делать нечего:
            обмена не было, и открывать нечего.

    Returns:
        int: сколько намерений открылось. Ноль — обычный исход: в этой реплике
        агент ничего не обещал.

    ## ⚠⚠⚠ Это единственная дорога из `waiting` в `open`

    Обещание даётся **в реплике**, и пока та не ушла, его не существует.
    Заводи мы намерение открытым — круг собрал бы письмо человеку, который
    обещания не слышал; так и случилось с инициативой Olga → Benoit
    31.10.2026, когда сайт ответил `IsSuccess:false`.

    ⚠ Зовётся рядом с `rhapsody_api_chat_delivered` и везде, где она стоит:
    это один и тот же вопрос — «реплика дошла». Дорог три (чат, инициатива,
    письма), и сторож следит, чтобы их не стало больше без этой двери.

    ## ⚠⚠ Дубль обещания снимается, а не копится

    Агент метит одно обещание на каждой реплике, пока оно висит в истории:
    обменов несколько, ждущих строк столько же. Открыть надо **одну** — ключ
    `uq_chat_intention_open` второй такой и не даст, — а прочие ждущие той же
    пары и метки стираются: их реплики несут то же обещание, и держать их
    незачем.

    ⚠ Открытие и уборка идут **в одной сделке**: оборвись она посередине,
    осталось бы открытое намерение рядом с ждущими дублями, и следующая
    доставка споткнулась бы о ключ.
    """
    message_id = int(message_id or 0)
    if not message_id:
        return 0

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, profile_id, uid, intention, context'
            '  FROM chat_intention'
            " WHERE message_id = %s AND status = 'waiting'", (message_id,))
        rows = list(await db.fetchall() or [])

        opened = 0
        for row in rows:
            # ⚠ Условный `UPDATE`: между чтением и записью строку мог открыть
            # другой заход — ключ отверг бы вторую, и мы получили бы отказ там,
            # где делать нечего.
            try:
                await db.execute(
                    "UPDATE chat_intention SET status = 'open'"
                    " WHERE id = %s AND status = 'waiting'", (int(row['id']),))
                opened += int(db.rowcount or 0)
            except Exception:
                # ⚠⚠ Ключ занят — такое обещание **уже открыто** прошлой
                # репликой, и это не ошибка: агент метит одно обещание много
                # раз, пока оно висит в истории.
                #
                # ⚠⚠ Но контекст свежей реплики **переносим**: он собран по
                # более полной истории, и правило «свежий точнее прежнего»
                # старше этой правки (`chat_intention_put`). Потеряй мы его —
                # письмо ушло бы по старому тексту.
                if row.get('context') is not None:
                    await db.execute(
                        'UPDATE chat_intention SET context = %s'
                        ' WHERE profile_id = %s AND uid = %s'
                        "   AND intention = %s AND status = 'open'",
                        (row['context'], int(row['profile_id']),
                         str(row['uid']), str(row['intention'])))

                # ⚠ И саму ждущую убираем: обещание есть, второго не нужно, а
                # висящий дубль мешал бы следующей доставке.
                await db.execute('DELETE FROM chat_intention WHERE id = %s',
                                 (int(row['id']),))
                continue

            await db.execute(
                'DELETE FROM chat_intention'
                ' WHERE profile_id = %s AND uid = %s AND intention = %s'
                "   AND status = 'waiting' AND id <> %s",
                (int(row['profile_id']), str(row['uid']),
                 str(row['intention']), int(row['id'])))

        await db.connection.commit()

    if opened:
        logger_info(f'[dating] реплика #{message_id} дошла: '
                    f'намерений открылось {opened}')

    return opened


async def chat_intention_done(intention_id: int, note: str = '',
                              gallery_file_id: int = 0) -> bool:
    """Отмечает намерение исполненным.

    Args:
        intention_id: номер строки `chat_intention`.
        note: чем исполнили, словами — «отправлено фото public/a.png». Пусто
            законно: исполнитель может не иметь что сказать.
        gallery_file_id: номер ушедшего снимка в `gallery_file`. Легает меткой
            в контекст намерения, чтобы колонка «Сделано» показала **ушедший**
            кадр, а не свежий отбор. Ноль — контекст остаётся нетронутым.

    Returns:
        bool: `True` — отметка наша; `False` — строки нет либо её уже закрыли,
        и это не ошибка.

    ## ⚠⚠ Условный `UPDATE`, а не вопрос «ещё открыта?» отдельным запросом

    Исполнителей может быть несколько — круг и кнопка, два воркера, — и между
    вопросом и записью они разошлись бы: оба увидели бы открытую строку и оба
    сделали бы дело. Условие стоит **внутри** записи, а `rowcount` отвечает,
    чья это отметка. Тем же приёмом живёт `invite_send`.

    ⚠ Отметка **отпускает ключ**: `open_intention` гаснет в `NULL`, и следующее
    такое же обещание той же паре ложится своей строкой.

    ⚠ Заметка не нашей отметки никуда не пишется: условие одно на все столбцы, и
    второй исполнитель, опоздавший на миг, не затирает рассказ первого.

    ## ⚠⚠ Метка снимка живёт в контексте, а не в отдельной колонке

    Дверь закрытия одна на всех трёх исполнителей (чат, письмо, фото-подарок), и
    контекст — единственный свободный карман в ней: колонка под метку означала бы
    ещё одну форму строки, которую помнит каждый читатель. Слияние — на стороне
    Python (`json_column_load`), тем же разбором, что и чтение контекста: SQL-выражение
    JSON стало бы пятой копией разбора.

    ⚠ Чтение и запись — в одном соединении: между ними контекст открытой строки
    мог смениться (`chat_intention_delivered` переносит его при дубле), и слитая
    метка легла бы поверх свежей. Окно — миг до записи `done`, после которого
    контекст больше не пишут; строка при этом своя, потеря нестрашна.
    """
    if int(intention_id or 0) <= 0:
        return False

    said = str(note or '').strip()[:CHAT_INTENTION_NOTE_MAX]
    shot = int(gallery_file_id or 0)
    merged = None

    async with mysql_get_db_async() as db:
        if shot > 0:
            await db.execute('SELECT context FROM chat_intention WHERE id = %s',
                             (int(intention_id),))
            context = json_column_load((await db.fetchone() or {}).get('context')) or {}
            context['gallery_file_id'] = shot
            merged = json.dumps(context, ensure_ascii=False)

        await db.execute(
            "UPDATE chat_intention"
            "   SET status = 'done', done_at = NOW(), done_note = %s,"
            "       context = COALESCE(%s, context)"
            " WHERE id = %s AND status = 'open'",
            (said, merged, int(intention_id)))
        done = int(db.rowcount or 0)
        await db.connection.commit()

    return bool(done)


async def chat_intention_drop(intention_id: int) -> dict:
    """Убирает намерение из пула вместе с его черновиком письма.

    Args:
        intention_id: номер строки `chat_intention`.

    Returns:
        dict: `dropped` — убрали ли намерение, `mail` — сколько черновиков
        ушло следом. Строки нет — `{'dropped': 0, 'mail': 0}`, и это не ошибка:
        её могли закрыть или убрать, пока человек смотрел на список.

    ## ⚠⚠ Письмо уносим **сами**, внешнего ключа нет

    У `intention_mail.intention_id` нет `FOREIGN KEY` (таблицы заведены
    порознь), и удали мы одно намерение — черновик остался бы сиротой:
    `uq_intention_mail_once` держит его номер навсегда, то есть следующее
    такое же обещание той же паре собрать было бы нечем. Молча.

    ⚠ **Ушедшее письмо не трогаем.** Удаление намерения значит «эту работу мы
    делать не будем», а `sent` — работа уже сделанная, и её след в журнале
    доставки принадлежит не пулу, а истории: собеседник письмо получил.

    ⚠ Порядок — сперва письмо, потом намерение: оборвись дело посередине,
    осиротевшего черновика не останется. Обратный порядок оставил бы ровно его.
    """
    if int(intention_id or 0) <= 0:
        return {'dropped': 0, 'mail': 0}

    async with mysql_get_db_async() as db:
        await db.execute(
            "DELETE FROM intention_mail"
            " WHERE intention_id = %s AND status <> 'sent'",
            (int(intention_id),))
        mail = int(db.rowcount or 0)

        await db.execute('DELETE FROM chat_intention WHERE id = %s',
                         (int(intention_id),))
        dropped = int(db.rowcount or 0)

        await db.connection.commit()

    if dropped:
        logger_info(f'[dating] намерение #{intention_id} убрано руками'
                    f' (черновиков следом: {mail})')

    return {'dropped': dropped, 'mail': mail}


async def chat_intention_row(intention_id: int) -> dict:
    """Одно намерение со всем, что к нему прицеплено. Нет строки — пусто.

    Args:
        intention_id: номер строки `chat_intention`.

    Returns:
        dict: та же форма, что у строки списка — имена обеих сторон,
        разобранный контекст; у исполненного — `photo_thumb` и `photo_path`
        ушедшего снимка. Пустой словарь значит «такой строки нет».

    ⚠ Сайт здесь **не спрашивается**, хотя у списка он обязателен: номер строки
    однозначен сам по себе, и требовать к нему сайт значило бы заставить
    вызывающего знать то, что он и так получит из ответа.

    ⚠ Форма ответа та же, что у списка, — и собирает её тот же `_intention_row`:
    вторая форма у той же записи заставила бы читателя различать, откуда она
    приехала.
    """
    if int(intention_id or 0) <= 0:
        return {}

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT i.id, i.profile_id, i.site_id, i.uid, i.intention,'
                '       i.context, i.status, i.created_at, i.done_at,'
                '       i.done_note, comp.name, comp.photo,'
                '       p.profile AS profile_card, p.login AS profile_login'
                + _SOURCE + ' WHERE i.id = %s', (int(intention_id),))
            row = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] намерение #{intention_id} не прочиталось: {e}')

        return {}

    if not row:
        return {}

    got = _intention_row(row)
    await _done_shots([got])

    return got


async def chat_intention_rows(site_id: int, profile_id: int = 0, uid: str = '',
                              status: str = '', page: int = 1,
                              per: int = 0) -> dict:
    """Намерения страницей, с именами обеих сторон.

    Единственный способ прочитать намерения: им пользуются обе колонки вкладки
    («что сделано» и «что в пуле») и им же возьмёт работу будущий исполнитель —
    `status='open'`.

    Args:
        site_id: сайт. Ноль — пусто, а не намерения всех сайтов.
        profile_id: сузить до анкеты. Ноль — все анкеты сайта.
        uid: сузить до собеседника. Пусто — все.
        status: `open`, `done` либо `waiting`. Пусто — открытые и
            сделанные, **без ждущих**: обещание, чья реплика не
            ушла, показывать нечего.
        page: страница, с единицы. За концом — поправится сама.
        per: строк на странице. Ноль — `CHAT_INTENTION_PAGE`.

    Returns:
        dict: `rows`, `page`, `pages`, `total`. У исполненной строки — ещё
        `photo_thumb` и `photo_path` ушедшего снимка (у строк без снимка полей нет).

    ⚠ **Сайт обязателен.** Круги панели обходят сайты поодиночке (`round_sites`),
    и отбор «по всем сразу» не нужен ни одному вызывающему. Ноль молча отдаёт
    пусто, а не всю таблицу: вторая форма однажды уехала бы в круг и унесла
    чужие строки.

    ⚠ **Страницы считает сервер.** Список копится сам и не убывает — намерение не
    истекает. Отданный целиком, он кончается молча, и конец прокрутки читается как
    конец списка.

    ⚠ Порядок зависит от отбора: исполненные — свежие сверху (человек смотрит,
    что сделано последним), открытые — старые сверху (старое обещание исполняют
    раньше нового).
    """
    site_id = int(site_id or 0)

    if not site_id:
        return _empty()

    pid, who = int(profile_id or 0), str(uid or '').strip()
    what = str(status or '').strip()
    # ⚠⚠⚠ Пустой статус значит «открытые и сделанные», но **не ждущие**:
    # обещание даётся в реплике, и пока та не ушла, показывать его человеку
    # нечего. Считай мы их за «все», колонка пула показывала бы обещания,
    # которых собеседник не слышал, — ровно то, что случилось с инициативой
    # Olga → Benoit 31.10.2026.
    #
    # ⚠ Спросить ждущих всё же можно — явным `status='waiting'`: это нужно
    # отладке и сторожам, а молча их не отдаёт никто.
    where = (_WHERE_SITE + "   AND (%s = '' OR i.uid = %s)"
                           "   AND (CASE WHEN %s = '' THEN i.status <> 'waiting'"
                           "             ELSE i.status = %s END)")
    args = (site_id, pid, pid, who, who, what, what)

    order = (' ORDER BY i.done_at DESC, i.id DESC' if what == 'done'
             else ' ORDER BY i.id')
    per = max(1, int(per or 0) or CHAT_INTENTION_PAGE)

    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) AS n FROM chat_intention i' + where,
                             args)
            total = int(((await db.fetchone()) or {}).get('n') or 0)
            page, pages = _page_clamp(total, page, per)

            await db.execute(
                # ⚠⚠ `i.context` обязан стоять **в списке колонок**: не
                # выбранный запросом, он до страницы не доезжает вовсе, и
                # карточка выходит пустой без единого отказа. Та же грабля, что
                # уже была с `reply_to` в `send_round.py` и с отметкой
                # `delivered_at` у писем.
                'SELECT i.id, i.profile_id, i.site_id, i.uid, i.intention,'
                '       i.context, i.status, i.created_at, i.done_at,'
                '       i.done_note, comp.name, comp.photo,'
                '       p.profile AS profile_card, p.login AS profile_login'
                + _SOURCE + where + order + ' LIMIT %s OFFSET %s',
                (*args, per, (page - 1) * per))
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] намерения сайта #{site_id} не прочитались: {e}')

        return _empty()

    rows = [_intention_row(row) for row in (rows or [])]
    await _done_shots(rows)

    return {'rows': rows, 'page': page, 'pages': pages, 'total': total}


async def chat_intention_pairs(site_id: int, profile_id: int = 0, page: int = 1,
                               per: int = 0) -> dict:
    """Пары, у которых есть намерения: по строке на пару, свежие сверху.

    Args:
        site_id: сайт. Ноль — пусто.
        profile_id: сузить до анкеты. Ноль — все анкеты сайта.
        page: страница, с единицы. За концом — поправится сама.
        per: строк на странице. Ноль — `CHAT_INTENTION_PAGE`.

    Returns:
        dict: `rows`, `page`, `pages`, `total`. В строке — обе стороны,
        `open_count`, `done_count` и `last_at` (время последнего намерения).

    ⚠ **Пары без намерений сюда не попадают по построению**: группировка идёт по
    самой таблице намерений. Вкладка отвечает на вопрос «что агент наобещал», и
    пары, где он не обещал ничего, — шум; их на живом сайте сотни.

    ⚠⚠ Счётчики приводятся к `int` **здесь**: `SUM()` в MySQL отдаёт `Decimal`,
    и ручка упала бы не на запросе, а на сериализации ответа в JSON — то есть
    жаловалась бы не на то.
    """
    site_id = int(site_id or 0)

    if not site_id:
        return _empty()

    pid = int(profile_id or 0)
    args = (site_id, pid, pid)
    per = max(1, int(per or 0) or CHAT_INTENTION_PAGE)

    try:
        async with mysql_get_db_async() as db:
            # ⚠ Счёт **пар**, а не строк: `COUNT(DISTINCT …)` по двум столбцам
            # считает именно их, и подзапрос ради этого не нужен.
            await db.execute(
                'SELECT COUNT(DISTINCT i.profile_id, i.uid) AS n'
                '  FROM chat_intention i' + _WHERE_SITE, args)
            total = int(((await db.fetchone()) or {}).get('n') or 0)
            page, pages = _page_clamp(total, page, per)

            await db.execute(
                'SELECT i.profile_id, i.site_id, i.uid,'
                "       SUM(i.status = 'open') AS open_count,"
                "       SUM(i.status = 'done') AS done_count,"
                '       MAX(i.created_at) AS last_at,'
                '       comp.name, comp.photo,'
                '       p.profile AS profile_card, p.login AS profile_login'
                + _SOURCE + _WHERE_SITE +
                ' GROUP BY i.profile_id, i.site_id, i.uid,'
                '          comp.name, comp.photo, p.profile, p.login'
                ' ORDER BY last_at DESC, i.profile_id, i.uid'
                ' LIMIT %s OFFSET %s',
                (*args, per, (page - 1) * per))
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] пары намерений сайта #{site_id} не прочитались: {e}')

        return _empty()

    out = []
    for row in rows or []:
        got = _intention_row(row)
        got['open_count'] = int(got.get('open_count') or 0)
        got['done_count'] = int(got.get('done_count') or 0)
        got['last_at'] = str(got['last_at']) if got.get('last_at') else ''
        out.append(got)

    return {'rows': out, 'page': page, 'pages': pages, 'total': total}


async def chat_intention_do_allowed(site_id: int) -> bool:
    """Разрешено ли панели исполнять намерения этого сайта.

    Args:
        site_id: сайт-закладка.

    Returns:
        bool: `True` — человек поднял галочку «выполнять действия»; `False` —
        снята, строки сайта нет, или прочитать не вышло.

    ## ⚠⚠ Спрашивают это ПЕРЕД работой, а не вместо работы

    Галочка не трогает набор пула: намерения пишет прогон агента, и запрет
    исполнять не означает запрет замечать. Снятая галочка откладывает работу, а
    не стирает историю обещаний.

    ## ⚠⚠ Сбой чтения — это `False`

    Исполнение уходит живому человеку, и «на всякий случай сделал» отменить
    нельзя. Не смогли узнать — не делаем. Тем же правилом живёт `chat_answer_on`
    в `auto.py`; у настроек-сроков правило обратное (умолчание), и путать их
    дорого: там цена ошибки — лишняя пауза, здесь — необратимое действие.

    ⚠ Галочка гасит занятие **целиком** — и сбор черновиков, и отправку:
    круг исполнения спрашивает её же (`intention_round._sites`). Второй пары
    выключателей `make/send`, как у соседних пулов, здесь нет: там две галочки
    разделяют «сочинять» и «слать живому человеку», потому что первое стоит
    вызовов LLM, а здесь сочинять нечего — текст приехал вместе с намерением.
    """
    if int(site_id or 0) <= 0:
        return False

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT chat_intention_do_on FROM site WHERE site_id = %s',
                (int(site_id),))
            row = await db.fetchone()
    except Exception as e:
        logger_info(f'[dating] разрешение исполнять намерения сайта #{int(site_id)} '
                    f'не прочиталось: {e}')

        return False

    return bool((row or {}).get('chat_intention_do_on'))


def intention_letter_text(letter) -> str:
    """Текст письма из контекста: метки абзацев — настоящими переносами.

    Args:
        letter: поле `letter` контекста. Пусто — пустая строка.

    Returns:
        str: текст, годный и для отправки, и для показа человеку.

    ## ⚠ Зовётся **на чтении**, а не на записи

    Метка это след дороги, которой контекст к нам приехал
    (`CHAT_INTENTION_PARAGRAPH`), а не часть письма. В столбце он лежит как
    прислан — чинить присланное записью значило бы потерять то, что
    действительно сказал агент. Разворачивает его `_intention_row`, то есть
    **все** читатели разом: и карточка в панели, и исполнитель обещания.
    Разойдись они, оператор видел бы `[P]` там, где собеседнику придёт пустая
    строка.

    ⚠ Живой перенос, если он всё же пришёл, **сохраняется**: правило чинит
    склейку, а не запрещает переносы. Письмо, пришедшее другой дорогой (рука
    человека, другой workflow), не должно от этого пострадать.

    ⚠ Подряд идущие метки схлопываются в один пустой промежуток: модель иногда
    ставит `[P][P]`, и три пустые строки в письме выглядят браком вёрстки.
    """
    text = str(letter or '').strip()

    if not text:
        return ''

    while CHAT_INTENTION_PARAGRAPH * 2 in text:
        text = text.replace(CHAT_INTENTION_PARAGRAPH * 2,
                            CHAT_INTENTION_PARAGRAPH)

    return text.replace(CHAT_INTENTION_PARAGRAPH, '\n\n').strip()


# ── детали реализации ──────────────────────────────────────────────────────

# Источник строк: сама таблица плюс обе стороны пары. ⚠ Один текст на оба
# читателя: разойдись их `JOIN`, список намерений и колонка пар показывали бы
# разные имена для одной и той же строки.
_SOURCE = ('  FROM chat_intention i'
           '  JOIN profile p ON p.id = i.profile_id'
           '  LEFT JOIN companion comp'
           '    ON comp.site_id = i.site_id AND comp.uid = i.uid')

# Начало отбора, общее обоим читателям: сайт обязателен, анкета — фильтр.
# ⚠ Ноль в `profile_id` значит «все анкеты сайта», и выражено это **в запросе**,
# а не ветвлением на стороне Python: одна форма строки на оба случая.
_WHERE_SITE = ' WHERE i.site_id = %s AND (%s = 0 OR i.profile_id = %s)'


def _pairs(intentions) -> list[tuple]:
    """Намерения в пары «метка, контекст», отбросив негодные.

    ⚠ Предел длины метки проверяется здесь, а не у соседа: он принадлежит
    **столбцу**, а длинная вставка в строгом режиме MySQL сорвала бы запись
    всей пачки — вместе с годными метками рядом.

    ⚠ Контекст не той формы становится пустым, а намерение остаётся: метка
    важнее своего контекста, и терять её из-за испорченной половины нельзя.
    """
    if not isinstance(intentions, dict):
        return []

    out = []
    for name, context in intentions.items():
        word = str(name or '').strip()
        if word and len(word) <= CHAT_INTENTION_LENGTH_MAX:
            out.append((word, context if isinstance(context, dict) and context else None))

    return out


def _empty() -> dict:
    """Ответ «читать нечего» в той же форме, что и удачный.

    ⚠ Функцией, а не константой: словарь изменяем, и вызывающий, дописавший в
    него поле, испортил бы ответ всем следующим.
    """
    return {'rows': [], 'page': 1, 'pages': 1, 'total': 0}


def _page_clamp(total: int, page: int, per: int) -> tuple:
    """Номер страницы и сколько их всего.

    ⚠ Страница за концом **правится, а не отвергается**: строку могли закрыть с
    последней страницы, пока человек на неё смотрел, и отказ вместо предыдущей
    читался бы как поломка. То же правило, что у журнала доставки.
    """
    pages = max(1, -(-int(total) // int(per)))

    return min(max(int(page or 1), 1), pages), pages


def _intention_row(row: dict) -> dict:
    """Строка базы → строка для страницы: имена, лица, даты строками.

    ## ⚠ Имя анкеты выводится здесь, а не выражением в SQL

    В списках панели так заведено везде (`block_rows`, `mail_reply`, `mailing`,
    `chat.py`): запрос берёт `p.profile` целиком, а имя, лицо и номер на сайте
    достаёт Python. Выражение `JSON_EXTRACT` в запросе стояло бы пятой копией, и
    ради него пришлось бы ещё и присоединять карточку второй раз.

    ⚠ Собеседник без карточки в `companion` отдаётся **номером**, а не пустотой:
    карточка заводится по требованию, и по пустому месту человека не узнать.
    """
    got = dict(row)
    card = json_column_load(got.pop('profile_card', None)) or {}

    got['profile_name'] = str(card.get('name')
                              or got.pop('profile_login', '') or '')
    got.pop('profile_login', None)
    got['profile_photo'] = str(card.get('photo') or '')
    got['profile_uid'] = str(card.get('id') or '')

    got['name'] = str(got.get('name') or '') or str(got.get('uid') or '')
    got['photo'] = str(got.get('photo') or '')
    got['done_note'] = str(got.get('done_note') or '')

    # ⚠ Контекст разбирается **здесь**, а не на странице: столбец приезжает то
    # структурой, то строкой — зависит от драйвера, и страница знала бы об этом
    # вторым правилом. Пустой — законное состояние: намерение помечено, а
    # собирать было нечем.
    got['context'] = json_column_load(got.get('context')) or {}

    # ⚠⚠ Метки абзацев разворачиваются **здесь**, на общей двери чтения, а не
    # у каждого читателя. Их двое — карточка в панели и исполнитель обещания,
    # — и своя обработка у каждого разошлась бы ровно там, где это заметнее
    # всего: оператор видел бы `[P]` посреди письма, которое уйдёт с пустой
    # строкой. Почему метка вообще есть — `CHAT_INTENTION_PARAGRAPH`.
    if got['context'].get('letter'):
        got['context']['letter'] = intention_letter_text(
            got['context']['letter'])

    for key in ('created_at', 'done_at'):
        got[key] = str(got[key]) if got.get(key) else ''

    return got


def _note_shot(note: str) -> str:
    """Имя снятого файла из заметки исполнения, пусто — если имени в ней нет.

    Заметку пишут три двери, и упоминают снимок две: дверь чата
    («ушло в чат со снимком …») и дверь подарка («снимок ушёл с ответом: …»).
    Дверь письма («отправлено фото письмом: …») имени не несёт — её снимок
    покрыт меткой в контексте и картой вкладки «Написано».
    """
    said = str(note or '').strip()
    for prefix in _DONE_NOTE_SHOTS:
        if said.startswith(prefix):
            return said[len(prefix):].strip()

    return ''


def _done_shot_key(row: dict) -> tuple:
    """Где искать снимок исполненного намерения.

    Отдаёт `('id', 0, номер)` — метка из контекста (`gallery_file_id`), либо
    `('name', profile_id, имя)` — имя из заметки. Пустой кортеж значит, что
    намерение сделано без снимка (сказку, например), и показывать нечего.

    ⚠ Метка в контексте — источник главный: её пишут все три двери с тех пор,
    как превью стало писаться при закрытии. Имя в заметке — подстраховка для строк,
    закрытых до метки (прод 09.12.2026, строки 156/157).
    """
    shot = int((row.get('context') or {}).get('gallery_file_id') or 0)
    if shot > 0:
        return ('id', 0, shot)

    name = _note_shot(row.get('done_note'))

    return ('name', int(row.get('profile_id') or 0), name) if name else ()


async def _done_shots(rows: list) -> None:
    """Дописывает исполненным строкам `photo_thumb` и `photo_path` — превью ушедшего снимка.

    ## ⚠⚠ Колонка «Сделано» должна показать **ушедший** кадр, а не свежий отбор

    Отбор пересчитывается на каждый вопрос, и к моменту исполнения он мог
    измениться; ушедший снимок — тот, что выбрали на момент закрытия. Превью —
    прокси галереи (`gallery_img_url`) шириной 200, то же, что у карточки пула.

    ⚠ Один запрос на всю страницу: снимок ищется то по метке (`id`), то по имени
    (`profile_id` + `name`, подстраховка старых строк). Пропавший файл — законное
    состояние: строка отдаётся без полей превью, и страница рисует пустое гнездо.

    ⚠ Своя неудача не роняет весь читатель: намерения читаются, теряется лишь
    превью — то же правило, что у читателя журнала доставки.
    """
    done = [row for row in (rows or []) if str(row.get('status') or '') == 'done']
    keys = [key for key in map(_done_shot_key, done) if key]
    if not keys:
        return

    conds, args = [], []
    for kind, pid, value in keys:
        if kind == 'id':
            conds.append('id = %s')
            args.append(value)
        else:
            conds.append('profile_id = %s AND name = %s')
            args.extend((pid, value))

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT profile_id, id, file_id, name, path FROM gallery_file'
                ' WHERE ' + ' OR '.join(conds), tuple(args))
            files = [dict(file) for file in (await db.fetchall() or [])]
    except Exception as e:
        logger_info(f'[dating] превью исполненных намерений не прочиталось: {e}')

        return

    by_id = {int(file['id']): file for file in files}
    by_name = {(int(file['profile_id']), str(file['name'])): file for file in files}

    for row in done:
        # ⚠ Пустой ключ — намерение без снимка (рассказ): распаковка пустого
        # кортежа роняла весь список «Сделано» (`ValueError`, прод 09.12.2026).
        key = _done_shot_key(row)
        if not key:
            continue
        kind, pid, value = key

        file = by_id.get(value) if kind == 'id' else by_name.get((pid, value))
        if not file or not file.get('file_id'):
            continue

        row['photo_thumb'] = gallery_img_url(int(file['profile_id']),
                                             str(file['file_id']),
                                             GALLERY_PREVIEW_THUMB_W)
        row['photo_path'] = str(file.get('path') or file.get('name') or '')
