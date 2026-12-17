"""Что из галереи уже ушло собеседнику: память об отправленных снимках.

## Зачем

Снимок, посланный человеку дважды, выдаёт агентство вернее любого текста: живая
девушка помнит, что показывала. Помнить за неё должен код — отправок бывают
сотни, и держать это в голове оператора нельзя.

## ⚠⚠ Отправки фото ещё нет, и дверь заведена раньше неё

Галерея сегодня — картотека: обход Диска, индекс, описание моделью, показ в
панели. Отправить снимок в чат пока нечем. Память заведена заранее намеренно:
она нужна в тот же миг, когда отправка появится, а заводить её потом значило бы
иметь первые сотни отправок без памяти — то есть ровно те дубли, ради которых
всё и затеяно.

## ⚠ Пара — это «сайт и человек», а не «анкета и человек»

Номер собеседника уникален в пределах сайта, и ключ уникальности таблицы —
`(site_id, uid, gallery_file_id)`. Анкета в ключ не входит: снимок принадлежит
её галерее, то есть отправить его может только она.

⚠ Вопрос «что **эта девушка** показывала этому человеку» всё равно задаётся
часто, поэтому `profile_id` в строке хранится — но для чтения, не для ключа.
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.gallery import gallery_group_of
from src.dating.gallery_vision import GALLERY_VISION_TAGS_ALL
from src.dating.json_column import json_column_list


# Публичная папка — запас снимков в чат, когда папка `chat` исчерпана.
COMPANION_GALLERY_PUBLIC = 'public'

async def companion_gallery_sent(profile_id: int, site_id: int, uid: str,
                                 gallery_file_id: int) -> bool:
    """Отмечает, что снимок ушёл этому собеседнику.

    Args:
        profile_id: от чьего имени ушло.
        site_id: сайт собеседника.
        uid: номер собеседника на сайте.
        gallery_file_id: строка `gallery_file`, та самая, что ушла.

    Returns:
        bool: `True` — отметка **новая**; `False` — она уже была, и это не
        ошибка.

    ⚠⚠ **Повтор не ошибка, а обычный исход.** Отправку могли отметить дважды:
    круг и кнопка, две попытки подряд. Ключ базы дубль не заводит, и вызывающему
    достаточно знать, новая это отметка или нет.

    ⚠⚠ **Повтор передвигает время показа**, а не проходит молча: на нём крутится
    прокрутка рассылки (`companion_gallery_repeat`). Осталось бы `INSERT
    IGNORE` — пересланный кадр сохранил бы первую отметку и навсегда сидел бы в
    начале очереди, то есть ходил бы этому человеку каждый раз.

    ⚠ «Новая» считаем по **вставке**, а не по «строку тронули»: `ON DUPLICATE`
    на обновление отдаёт `rowcount` 2, а на повтор в ту же секунду — 0, и по
    любому из них прежний смысл читался бы неверно.

    ⚠ Отметка ставится **после** удачной отправки, а не до: снимок, не ушедший
    из-за отказа сайта, не должен считаться показанным — иначе человек не увидит
    его никогда.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()
            and int(gallery_file_id or 0)):
        return False

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO companion_gallery_file'
            '  (profile_id, site_id, uid, gallery_file_id)'
            ' VALUES (%s, %s, %s, %s)'
            ' ON DUPLICATE KEY UPDATE sent_at = NOW()',
            (int(profile_id), int(site_id or 0), str(uid),
             int(gallery_file_id)))
        put = int(db.rowcount or 0)
        await db.connection.commit()

    return put == 1


async def companion_gallery_fresh(profile_id: int, site_id: int, uid: str,
                                  limit: int = 0,
                                  group: str | tuple = '') -> list[dict]:
    """Снимки анкеты, которых этот собеседник ещё не видел.

    Args:
        profile_id: чья галерея.
        site_id: сайт собеседника.
        uid: номер собеседника на сайте.
        limit: сколько строк вернуть. Ноль — все.
        group: папка внутри галереи (`public`, `intim`) либо кортеж имён;
            пусто — любая.

    Returns:
        list[dict]: строки `gallery_file` — номер, имя, путь, описание, теги.

    ## ⚠⚠ Пропавшие и видео не отдаются

    `is_gone` значит «файла на Диске не застали» — послать его нечем. Видео
    отсекается здесь же: оно живёт на Диске целиком, и отправка его в чат — не
    та работа, что отправка снимка.

    ⚠ Порядок — по номеру строки, то есть по времени появления в индексе:
    свежие снимки показываются последними. Жребий здесь был бы хуже — человек,
    глядя на переписку, не поймёт, почему выбрано именно это.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()):
        return []

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT g.id, g.file_id, g.name, g.path, g.description, g.tags'
            '  FROM gallery_file g'
            ' WHERE g.profile_id = %s AND g.is_gone = 0 AND g.kind = %s'
            # Условие «уже показано» — общим куском, `_SEEN_MATCH` ниже.
            # Кусок открывает группу и закрывает свой `EXISTS`; первую скобку
            # `NOT EXISTS` закрываем здесь же, второй скобкой.
            '   AND NOT EXISTS (SELECT 1 FROM companion_gallery_file c'
            '                    WHERE c.site_id = %s AND c.uid = %s'
            '                      AND ' + _SEEN_MATCH + '))'
            ' ORDER BY g.id',
            (int(profile_id), 'image', int(site_id or 0), str(uid)))
        rows = [dict(row) for row in (await db.fetchall() or [])]

    # ⚠⚠ Группа отбирается **здесь, общим правилом** (`gallery_group_of`), а не
    # выражением в SQL. Имя группы — последняя папка над файлом, и повторить это
    # в запросе значило бы завести второе правило о том же:
    # `SUBSTRING_INDEX(path, '/', 1)` дало бы приставку `photo`, а не `public`,
    # и отбор молча расходился бы с тем, что человек видит на вкладке.
    rows = _group_keep(rows, group)

    # ⚠ Предел — после отбора по группе: примени его запрос, в окно попали бы
    # чужие группы, а своих не осталось бы вовсе.
    return rows[:int(limit)] if int(limit or 0) > 0 else rows


async def companion_gallery_repeat(profile_id: int, site_id: int, uid: str,
                                   group: str | tuple = '') -> list[dict]:
    """Снимки анкеты в том порядке, в каком их славать этому человеку.

    Args:
        profile_id: чья галерея.
        site_id: сайт собеседника.
        uid: номер собеседника на сайте.
        group: папка внутри галереи (`public`, `intim`) либо кортеж имён;
            пусто — любая.

    Returns:
        list[dict]: строки `gallery_file`: невиданные — первыми, по номеру
        строки; за ними показанные, по давности последнего показа.

    ## ⚠⚠ Здесь порядок, а не отбор: пропускать уже нечего

    `companion_gallery_fresh` отвечает «чего он ещё не видел» и на исчерпанной
    галерее отдаёт пустоту — для письма по жребию это обычный исход. Рассылке
    же снимок **обязан** каждому письму — правило владельца от 08.11.2026:
    «Единственное исключение, если у профиля нету в галерее изображений».
    Значит, когда невиданных не осталось, письмо не становится текстовым —
    галерея прокручивается, и кадр уходит повторно.

    ⚠ Первыми всё равно невиданные — той же дорогой `companion_gallery_fresh`,
    со сверкой близнецов по `md5`. Прокрутка ниже глядит только на то, что
    делать, когда невиданных нет вовсе.

    ## ⚠ Давность — по **последнему** показу (`MAX(sent_at)`)

    Пересланный кадр передвигает отметку (`companion_gallery_sent`) и уезжает в
    конец очереди — так показ по кругу честен. Считай по первому показу, и
    пересланный кадр навсегда сидел бы первым: человек получал бы его каждый
    раз.

    ⚠ Строки без отметки идут первыми и здесь — в прокрутку они попадают лишь
    когда `md5` у них пустой, а отметки нет: для памяти это невиданный кадр,
    и верен он, а не очередь.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()):
        return []

    fresh = await companion_gallery_fresh(int(profile_id), int(site_id),
                                          str(uid), group=group)
    if fresh:
        return fresh

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT g.id, g.file_id, g.name, g.path, g.description, g.tags,'
            '       (SELECT MAX(c.sent_at) FROM companion_gallery_file c'
            '         WHERE c.site_id = %s AND c.uid = %s'
            # Две скобки на конце куска: группа условия и сама подвыборка.
            '           AND ' + _SEEN_MATCH + ')) AS shown_at'
            '  FROM gallery_file g'
            ' WHERE g.profile_id = %s AND g.is_gone = 0 AND g.kind = %s'
            ' ORDER BY shown_at, g.id',
            (int(site_id or 0), str(uid), int(profile_id), 'image'))
        rows = [dict(row) for row in (await db.fetchall() or [])]

    # Группа — общим правилом и на том же месте, что у `companion_gallery_fresh`:
    # в запросе вышло бы второе правило о том же.
    return _group_keep(rows, group)


async def companion_gallery_pick(profile_id: int, site_id: int, uid: str,
                                 tags, group: str | tuple = '') -> dict:
    """Снимок под приметы намерения: лучший из тех, что этот человек не видел.

    Args:
        profile_id: чья галерея.
        site_id: сайт собеседника.
        uid: номер собеседника на сайте.
        tags: приметы из контекста намерения — строка через запятую либо
            список. Пусто — отбирать не по чему.
        group: папка галереи либо кортеж имён; пусто — любая.

    Returns:
        dict: `file` — выбранная строка `gallery_file` (пусто — не выбралось),
        `score` — сколько примет совпало, `fresh` — сколько снимков человек
        ещё не видел, `why` — словами, почему не выбралось.

    ## ⚠⚠ Три «ничего не выбралось» — это три разных ответа, а не пустота

    У анкеты нет галереи; галерея есть, но всё уже показано; есть
    непоказанное, но ни одна примета не совпала. Для глаза это одна и та же
    карточка без снимка, а делать с ними надо разное: завести папку, подождать
    обхода, поправить приметы. Поэтому причина возвращается **словами**, и
    `fresh` отвечает «сколько вообще было из чего выбирать».

    ## ⚠ Приметы принимаются в двух видах, и это не всеядность

    Контекст намерения свободен по форме (`chat_intention.context`), и его
    собирает подпоток у соседа — промпт просит строку через запятую, но
    единственный, кто это обещание держит, это промпт. Читатель обязан
    смотреть на своё поле и не падать: список здесь так же законен.

    ## ⚠⚠ Порога совпадения нет: хватает одной приметы

    «Не меньше двух из пяти» — правило, которого не объяснить ни оператору, ни
    себе через полгода. Совпало больше — снимок выше в порядке; совпало одно —
    он всё равно лучше случайного. Ноль совпадений снимок не берёт вовсе:
    приметы тогда не значат ничего, и выбор перестал бы быть выбором.

    ⚠ Старые теги словарю не подчиняются («lace dress», «sofa» — разбор был до
    закрытого словаря) и просто не совпадают. Отдельного обращения им не надо:
    снимок с ними проигрывает размеченному и выигрывает у ненайденного.

    ⚠ Ровные совпадения разводит **точность разметки**: при равном числе
    совпавших примет берётся тот, у кого тегов **меньше**. Порядком строк
    разводить нельзя: снимок, размеченный всем словарём разом, пересекается с
    любым запросом и на жребии номера обгоняет размеченный честно. Случилось
    это на проде 06.11.2026: фото в лифте получило от зрения все 24 тега,
    пересеклось с кухонными приметами на четырёх — ровно как настоящая кухня, —
    и выиграло по номеру строки. Письмо обещало кухню с чаем, уехал лифт.
    Меньше тегов — уже обещание; жребий здесь не нужен: ответ одинаков на
    каждое обновление страницы.

    ## ⚠ Про папку эта функция политики не держит

    Приметы могут указать на `intim`, и отбор туда пойдёт, если вызывающий не
    сузил `group`. Решает вызывающий: обещанное фото — `intention_photo_pick`
    (публичная или интимная папка по контексту обещания), подарок — только
    публичная.
    """
    want = _tags_wanted(tags)
    fresh = await companion_gallery_fresh(profile_id, site_id, uid, group=group)

    if not fresh:
        seen = await companion_gallery_seen(profile_id, uid)
        why = ('все снимки этот человек уже видел' if seen
               else 'галереи у анкеты нет')

        return {'file': {}, 'score': 0, 'fresh': 0, 'why': why}

    if not want:
        return {'file': {}, 'score': 0, 'fresh': len(fresh),
                'why': 'в контексте нет примет: выбирать не по чему'}

    best, best_tags, score = {}, frozenset(), 0

    for row in fresh:
        tags_of = _tags_of(row.get('tags'))
        got = len(want & tags_of)

        # ⚠ Ключ сравнения — пара «совпало, точность разметки»: при равном
        # числе совпадений берётся снимок с **меньшим числом тегов**. Иначе
        # размеченный всем словарём разом обгонял размеченный честно просто
        # номером строки (процедура выше).
        if got and (got, -len(tags_of)) > (score, -len(best_tags)):
            best, best_tags, score = row, tags_of, got

    if not score:
        return {'file': {}, 'score': 0, 'fresh': len(fresh),
                'why': f'ни один из {len(fresh)} снимков не подошёл по приметам:'
                       f' {", ".join(sorted(want))}'}

    return {'file': best, 'score': score, 'fresh': len(fresh), 'why': ''}


async def companion_gallery_seen(profile_id: int, uid: str) -> list[dict]:
    """Что эта девушка уже показывала этому человеку — свежее первым.

    Args:
        profile_id: чья галерея.
        uid: номер собеседника на сайте.

    Returns:
        list[dict]: строки с именем файла и временем отправки.

    ⚠ Для глаза человека: он открывает переписку и хочет знать, что уже видел
    собеседник. Отбором занят `companion_gallery_fresh`.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()):
        return []

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT c.gallery_file_id, c.sent_at, g.file_id, g.name, g.path'
                '  FROM companion_gallery_file c'
                '  JOIN gallery_file g ON g.id = c.gallery_file_id'
                ' WHERE c.profile_id = %s AND c.uid = %s'
                ' ORDER BY c.sent_at DESC, c.id DESC',
                (int(profile_id), str(uid)))
            rows = await db.fetchall()

        return [dict(row) for row in (rows or [])]
    except Exception as e:
        logger_info(f'[dating] показанное этому человеку не прочиталось: {e}')

        return []


async def companion_gallery_shown(profile_id: int, site_id: int, uid: str,
                                  gallery_file_id: int) -> bool:
    """Этот кадр этот человек уже видел? Да/нет, тем же правилом, что и отбор.

    Args:
        profile_id: чья галерея (память читается по паре, но спрос без анкеты
            был бы вторым договором о том, чей это кадр).
        site_id: сайт собеседника.
        uid: номер собеседника на сайте.
        gallery_file_id: строка `gallery_file`, о которой вопрос.

    Returns:
        bool: `True` — показан.

    ## ⚠⚠ Вопрос «не повторять человеку» при привязке кадра к шаблону

    С 04.11.2026 кадр принадлежит шаблону (`mail_shot_for_template`), и письмо
    наследует его, — но шаблон не лицензия слать человеку показанное: этим
    вопросом сверяют кадр с памятью пары перед тем, как положить письмо
    (`mailing._put` и дозор `mailing_shots_fill`). Своё условие повтора у
    сверки означало бы «кадр не показан» ровно там, где отбор его прячет.

    ⚠ Сверка — общим куском `_SEEN_MATCH`: и номер строки, и близнецы по `md5`.
    """
    if not (int(profile_id or 0) and str(uid or '').strip()
            and int(gallery_file_id or 0)):
        return False

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT EXISTS (SELECT 1 FROM companion_gallery_file c,'
            '                    gallery_file g'
            '                   WHERE g.id = %s'
            '                     AND c.site_id = %s AND c.uid = %s'
            # Кусок открывает свою скобку; закрываем её и `EXISTS` здесь.
            '                     AND ' + _SEEN_MATCH + '))',
            (int(gallery_file_id), int(site_id or 0), str(uid)))
        row = await db.fetchone()

    return bool(list(dict(row or {}).values())[0])


# ⚠⚠ «Показано» — одним куском: его зовут и отбор невиданного
# (`companion_gallery_fresh`), и прокрутка (`companion_gallery_repeat`). Заведи
# каждый своё написание — правка в одном забыла бы другое, и кадр перестал бы
# считаться показанным молча, а это ровно те дубли, ради которых память и
# затеяна.
#
# ⚠⚠⚠ Сверяется **и содержимое** (`md5`), а не только номер строки. Один и тот
# же снимок лежит на Диске под разными именами — «…_n.jpg» и «…_n (1).jpg», —
# и в индексе это две строки с разными номерами. Память об отправленном стоит
# на номере, и второй файл считался невиданным: Diana → Christopher получил
# один кадр дважды (04.11.2026, строки 97874 и 97875, `md5` и размер совпадают
# до байта).
#
# Замер прода: 1836 файлов, 1770 разных снимков — **66 дублей** у девяти анкет.
#
# ⚠ Пустой `md5` в сверку не идёт: он значит «не считали», и приравнять такие
# строки друг к другу — скрыть всю непосчитанную галерею разом.
_SEEN_MATCH = ('(c.gallery_file_id = g.id'
               '  OR EXISTS (SELECT 1 FROM gallery_file d'
               '              WHERE d.id = c.gallery_file_id'
               "                AND d.md5 <> ''"
               '                AND d.md5 = g.md5)')


async def companion_gallery_chat_group(profile_id: int, site_id: int,
                                       uid: str) -> tuple[str, ...]:
    """Из какой папки брать снимок **в чат** этому собеседнику.

    Returns:
        Папки для чата сайта (`gallery_chat_folders`), пока в них есть снимок,
        которого он не видел; всё видел (или папок нет) — `('public',)`.

    ## ⚠⚠ Правило владельца 18.12.2026

    Снимки в чат — из папки `chat`; когда этому собеседнику ушли все из неё,
    дальше берётся публичная. Одна функция на все дороги снимка в чат: подарок
    (`photo_gift.py`) и обещанное фото в чате (`intention_do.intention_photo_pick`)
    — своя развилка у каждого разошлась бы на первой правке. ⚠ Письма
    (рассылка, обещанное фото письмом) сюда не ходят — у них по-прежнему
    публичная. ⚠ Интимные — своя дорога (`photo_intim.py`), не тронута.
    """
    from src.dating.gallery_index import gallery_index_chat_groups

    chat = await gallery_index_chat_groups(int(site_id or 0))
    if chat and await companion_gallery_fresh(profile_id, site_id, uid, 1, chat):
        return chat

    return (COMPANION_GALLERY_PUBLIC,)


def _tags_wanted(tags) -> set:
    """Приметы из контекста → набор слов. Два вида на входе, один на выходе.

    ## ⚠⚠ Здесь стоит сторож третьей копии словаря

    Список тегов живёт **в трёх местах**: `GALLERY_VISION_TAGS` у нас, промпт
    зрения у соседа и промпт подпотока `intention_context` — последний и
    присылает эти приметы. Разойдись он со словарём, модель назовёт слова,
    которых у снимков нет, отбор не найдёт ничего — и промолчит, потому что
    «не подошло» выглядит обычным исходом.

    ⚠ Поэтому чужое слово **не выбрасывается**, а идёт в журнал и остаётся в
    наборе: выброшенное скрыло бы расхождение, а оставленное просто не
    совпадёт — и причина отказа назовёт его человеку словами.
    """
    if isinstance(tags, str):
        got = [word for word in tags.replace('\n', ',').split(',')]
    elif isinstance(tags, (list, tuple, set)):
        got = [str(word) for word in tags]
    else:
        got = []

    want = {word.strip().lower() for word in got if word.strip()}
    strange = want - set(GALLERY_VISION_TAGS_ALL)

    if strange:
        logger_info(f'[dating] приметы намерения вне словаря:'
                    f' {", ".join(sorted(strange))} — сверьте промпт подпотока'
                    f' intention_context у соседа с GALLERY_VISION_TAGS')

    return want


def _tags_of(value) -> set:
    """Теги снимка из JSON-столбца → набор слов для сравнения.

    ⚠ Словарём **не** сверяются: у снимков, размеченных до закрытого словаря,
    лежат свободные слова («lace dress», «sofa»), и `gallery_vision_tags_keep`
    их бы отбросил. Здесь они безвредны — просто не совпадут.
    """
    return {str(tag).strip().lower()
            for tag in json_column_list(value) if str(tag).strip()}


def _group_keep(rows: list[dict], group) -> list[dict]:
    """Оставить строки нужной группы: имя папки или кортеж имён; пусто — все.

    ⚠ Группа — общим правилом `gallery_group_of` (последняя папка над файлом),
    одним местом на `companion_gallery_fresh` и `companion_gallery_repeat`.
    Кортеж нужен интимным папкам: их у сайта может быть несколько
    (`gallery_intim_folders`), а сравнение без регистра — как у обхода.
    """
    if isinstance(group, (tuple, list, set, frozenset)):
        want = {str(one).strip().lower() for one in group if str(one).strip()}
        if not want:
            return rows
        return [row for row in rows if gallery_group_of(row['path']).lower() in want]

    if not str(group or '').strip():
        return rows

    want = str(group).strip()
    return [row for row in rows if gallery_group_of(row['path']) == want]
