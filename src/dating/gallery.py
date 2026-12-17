"""Галерея анкеты: что показать на вкладке и как это сгруппировать.

Читает **индекс в базе**, а не Диск. Диск опрашивает `gallery_index.py` по
заданию Cronicle и по кнопке «Обновить»; страница же обязана открываться
быстро и открываться тогда, когда Диск молчит.

⚠ **Группы берутся из путей, а не из зашитых имён.** Раскладку придумывает
человек: сегодня это `photo/public` и `photo/intim`, завтра он заведёт третью
папку. Зашей мы два слова в код — третья не появилась бы, и никто бы не понял
почему.

⚠ Порядок групп задаём мы, а имена — он: `public` первой, остальные по
алфавиту. Снимок, который видят все, важнее того, что показывают изредка.
"""

from datetime import datetime, timedelta

from datetime_.datetime_ import datetime_utc_now
from mysql_.mysql_ import mysql_get_db_async

from src.cronjob.cronjob import cronjob_last
from src.dating.gallery_index import gallery_index_chat_groups, gallery_index_intim_groups
from src.dating.json_column import json_column_list

# Группа, которую показываем первой. Остальные — по алфавиту следом.
#
# ⚠ Это **порядок**, а не отбор: папка с любым другим именем не прячется, а
# встаёт ниже. Отбор именами означал бы, что заведённая человеком папка
# пропадает молча.
GALLERY_GROUP_FIRST = 'public'

# Сколько плиток отдаём на вкладку за раз. Сорок снимков на анкету — обычный
# объём; потолок нужен не ради него, а ради папки, куда однажды высыпали всё.
GALLERY_FILES_MAX = 500

# Чьи заходы считаем своими: имя задания планировщика (`CRONJOB_JOBS`).
# ⚠ Совпадение с тем списком сторожит тест: разойдись имена, страница вечно
# показывала бы «заходов ещё не было» при исправно работающем задании.
GALLERY_ROUND_JOB = 'gallery_round'

# Шаг планировщика, когда заходов было меньше двух и мерить ещё нечем.
#
# ⚠⚠ **Это запасной ответ, а не запись расписания.** Шаг берётся из **самих
# заходов** — разницы между последним и предыдущим (`cronjob_last`), — и
# потому поспевает за планировщиком сам. Держи мы его числом, получилась бы
# вторая копия чужого расписания: 28.10.2026 step сменили с часа на четверть, и
# такая копия час обещала бы «возьмёт через час», не соврав ни в одной строке
# кода.
GALLERY_ROUND_EVERY_SEC = 3600

# Во сколько шагов задание должно опоздать, чтобы мы сказали «не приходит».
# Пропуск одного захода — ещё не беда (Cronicle мог ждать прошлый), двух — уже
# повод смотреть в расписание.
#
# ⚠ Считается **в шагах**, а не в секундах: step теперь измеряется, и запись
# «два часа» разъехалась бы с ним при первой же правке расписания.
GALLERY_ROUND_LATE_STEPS = 2

# Корень ручек галереи — дверь панели (`src/uvicorn/routers/dating/gallery.py`).
# Адрес живёт здесь, а не в пишущем коде, чтобы составитель превью-ссылок и сама
# дверь не разъехались: сменится корень — сменится и в ссылках.
GALLERY_API_PREFIX = '/api/dating/gallery'

# Ширины превью для окна разговора: маленький — плитку диалога, большой — ссылку
# «полный размер». Обе — из закрытого набора прокси (`GOOGLE_DRIVE_THUMB_SIZES`),
# чужая ширина отвечает `422`.
GALLERY_PREVIEW_THUMB_W = 200
GALLERY_PREVIEW_SRC_W = 1600


def gallery_img_url(profile_id: int, file_id: str, width: int) -> str:
    """Адрес превью файла через прокси панели — корень-относительный.

    Окно вставляет его прямо в `<img src>`: запрос уходит с cookie оператора,
    прокси сверяет, что файл принадлежит **этой** анкете, и отдаёт байты с Диска
    (токен Диска наружу не уходит). `width` — из `GOOGLE_DRIVE_THUMB_SIZES`.
    """
    return (f'{GALLERY_API_PREFIX}/{int(profile_id)}/img/'
            f'{file_id}?w={int(width)}')


def gallery_folder_name(profile: dict) -> str:
    """Имя папки девушки на Диске — то, что выбрал человек, и ничего больше.

    Args:
        profile: строка анкеты — нужен `gallery_folder`.

    Returns:
        Имя папки; **пустая строка значит «папка не выбрана»** — законное
        состояние, при котором на Диск не ходят вовсе.

    ⚠⚠ **Подстановка логина отсюда убрана 27.10.2026, и это не упрощение.**
    Правило «папка зовётся логином анкеты» было снято с данных 01.10.2026 —
    тогда папка `bogiladiana9021@bigmir.net` и правда так называлась. На
    рабочем Диске оно мертво: из двенадцати папок логином не названа **ни
    одна** (`ekaterina_ sheiko__lada`, `Браткова Ирина -Амурли (ск Вика )`).
    Подставляя логин, панель обещала обход папки, которой нет, и получала
    «папки «luchinskaolena@gmail.com» нет» — отказ, из которого человек узнаёт
    только то, что он чего-то не делал.

    ⚠ Пустое значение поэтому **не чинится догадкой**: оно честно говорит
    «папку не выбрали», а выбор делает человек из списка.
    """
    return str(profile.get('gallery_folder') or '').strip()


async def gallery_view(profile_id: int, folder: str = '') -> dict:
    """Что показать на вкладке: плитки группами, как их разложил человек.

    Args:
        profile_id: чья галерея.
        folder: имя папки — только чтобы вернуть его странице; данные берутся
            из индекса по номеру анкеты.

    Returns:
        `{'folder': str, 'groups': [{'name': str, 'files': [...]}],
          'total': int, 'taken_at': str|None}`. Ушедшие файлы (`is_gone`) не
        показываются вовсе — но и не удаляются, см. `gallery_index.py`.

    ⚠ **Пустые группы не отдаются.** Папка `intim` без снимков — это не
    «раздел, который забыли наполнить», а просто ничего; подпись над пустотой
    человек читает как поломку.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, file_id, path, name, mime, kind, size, width, height, '
            '       description, tags, described_at, described_error, edited_at, '
            '       updated_at '
            '  FROM gallery_file '
            ' WHERE profile_id = %s AND is_gone = 0 '
            ' ORDER BY path LIMIT %s', (profile_id, GALLERY_FILES_MAX))
        rows = [dict(row) for row in (await db.fetchall() or [])]

    groups: dict[str, list] = {}
    taken_at = None
    for row in rows:
        seen = row.pop('updated_at', None)
        if seen and (taken_at is None or seen > taken_at):
            taken_at = seen
        groups.setdefault(gallery_group_of(row['path']), []).append(_file_of(row))

    return {'folder': folder,
            'groups': [{'name': name, 'files': groups[name]}
                       for name in sorted(groups, key=_group_order)],
            'total': len(rows),
            'taken_at': taken_at.isoformat() if taken_at else None}


async def gallery_round_when() -> dict:
    """Когда обход Диска возьмёт в работу новые файлы.

    Вопрос человека на вкладке простой: «я положил фотографию на Диск — когда
    она тут появится?». Ответ складывается из факта (когда задание заходило) и
    известного шага (раз в час), а не из расписания: расписание живёт у
    Cronicle.

    Returns:
        `{'last_at': str, 'next_at': str, 'late': bool, 'every_sec': int}` —
        время UTC в ISO, пустая строка значит «не было». **Часовой пояс
        накладывает страница**, как и везде в панели.

    ⚠⚠ **`last_at` пустой — это не «скоро будет», а «задания нет в
    расписании».** Отличать их обязательно: иначе свежая установка, где
    Cronicle не настроен вовсе, обещала бы человеку заход через час — и так
    каждый час.

    ⚠ `late` поднимается, когда заход просрочен вдвое: один пропуск — обычное
    дело, два подряд значат, что планировщик до нас не доходит.
    """
    last = await cronjob_last(GALLERY_ROUND_JOB)
    if not last['at']:
        return {'last_at': '', 'next_at': '', 'late': False,
                'every_sec': GALLERY_ROUND_EVERY_SEC}

    was = datetime.fromisoformat(last['at'])
    every = _step_of(last)
    next_at = was + timedelta(seconds=every)
    late = datetime_utc_now() - was > timedelta(seconds=every * GALLERY_ROUND_LATE_STEPS)

    return {'last_at': was.isoformat(), 'next_at': next_at.isoformat(),
            'late': late, 'every_sec': every}


async def gallery_intim_counts(profiles: dict[int, int]) -> dict[int, dict]:
    """Сколько снимков анкет лежит в **интимных** папках и сколько из них разобрано.

    Args:
        profiles: `{номер анкеты: номер сайта}` — сайт решает, какие папки интимные.

    Returns:
        `{номер анкеты: {'intim': N, 'intim_described': M, 'chat': K,
        'chat_described': L}}`; анкеты без интимных и чатовых снимков в ответе
        нет. Публичное вызывающий считает вычитанием из общего. Папки чата
        (`gallery_chat_folders`, 18.12.2026) считаются тем же правилом.

    ⚠⚠ Группа файла — **тем же правилом**, что у отбора обещанного фото
    (`gallery_group_of`, последняя папка над файлом, против настройки сайта
    `gallery_intim_folders`): чипс списка обязан делить снимки ровно так, как
    их делит отправка. Поэтому SQL отдаёт только **папку** файла (их у анкеты
    единицы), а группу из неё считает Python — правило в запросе было бы второй
    его записью.

    ⚠ Видимое (`is_gone = 0`) — как и общий счёт рядом.
    """
    ids = [int(one) for one in profiles if int(one or 0)]
    if not ids:
        return {}

    intim_of: dict[int, tuple] = {}
    chat_of: dict[int, tuple] = {}
    for site_id in set(profiles.values()):
        intim_of[int(site_id)] = await gallery_index_intim_groups(int(site_id))
        chat_of[int(site_id)] = await gallery_index_chat_groups(int(site_id))
    if not any(intim_of.values()) and not any(chat_of.values()):
        return {}

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT profile_id,'
            '       LEFT(path, CHAR_LENGTH(path) - CHAR_LENGTH(SUBSTRING_INDEX(path, %s, -1)))'
            '         AS dir,'
            '       COUNT(*) AS n, SUM(described_at IS NOT NULL) AS d'
            '  FROM gallery_file'
            f' WHERE is_gone = 0 AND profile_id IN ({", ".join(["%s"] * len(ids))})'
            ' GROUP BY profile_id, dir',
            tuple(['/'] + ids))
        rows = await db.fetchall() or []

    out: dict[int, dict] = {}
    for row in rows:
        site_id = int(profiles.get(int(row['profile_id'])) or 0)
        group = gallery_group_of(f"{row['dir'] or ''}file").lower()
        # ⚠ Интимная папка важнее папки чата: имя в обоих списках — интимное.
        kind = ('intim' if group in (intim_of.get(site_id) or ())
                else 'chat' if group in (chat_of.get(site_id) or ()) else '')
        if not kind:
            continue
        got = out.setdefault(int(row['profile_id']),
                             {'intim': 0, 'intim_described': 0,
                              'chat': 0, 'chat_described': 0})
        got[kind] += int(row['n'] or 0)
        got[f'{kind}_described'] += int(row['d'] or 0)

    return out


def gallery_group_of(path: str) -> str:
    """Имя группы из пути файла: последняя папка над ним.

    Берём именно последнюю, а не весь путь: `photo/public` и `photo/intim`
    человек читает как «public» и «intim», а приставка `photo/` у всех одна и
    ничего не различает.

    ⚠⚠ **Публичная, и это не стиль.** Отбор снимков под отправку спрашивает тот
    же вопрос («какой группы этот файл»), и своя копия правила разошлась бы с
    показом: человек видел бы снимок в «public», а отбор считал бы его чужим.
    Повторить это в SQL тем более нельзя — `SUBSTRING_INDEX(path, '/', 1)` даёт
    приставку `photo`, а не группу.
    """
    where = path.rpartition('/')[0]
    return where.rpartition('/')[2] if where else ''


def _step_of(last: dict) -> int:
    """Шаг планировщика по двум последним заходам; нечем мерить — умолчание.

    ⚠⚠ Шаг **измеряется, а не записывается**: расписанием распоряжается
    Cronicle, и своя запись о нём — вторая копия чужого правила, расходящаяся
    молча. Две отметки дают его фактом и бесплатно.

    ⚠ Отрицательная или нулевая разница (часы переставили, отметки легли в одну
    секунду) — не step: берём умолчание, иначе «следующий заход» оказался бы в
    прошлом.
    """
    if not last.get('prev'):
        return GALLERY_ROUND_EVERY_SEC

    try:
        step = (datetime.fromisoformat(last['at'])
               - datetime.fromisoformat(last['prev'])).total_seconds()
    except ValueError:
        return GALLERY_ROUND_EVERY_SEC

    return int(step) if step > 0 else GALLERY_ROUND_EVERY_SEC


def _group_order(name: str) -> tuple:
    """Порядок групп: `public` первой, остальные по алфавиту."""
    return (0 if name == GALLERY_GROUP_FIRST else 1, name)


def _file_of(row: dict) -> dict:
    """Запись файла для страницы: без внутренних отметок, но с их смыслом.

    Страница не должна знать ни про `is_gone`, ни про то, как хранится время.
    Ей нужно другое: показывать ли плитку-заглушку, можно ли открыть кадр, и
    чем помечено описание — моделью или рукой человека.
    """
    return {
        'id': row['file_id'],
        # ⚠ Номер **строки индекса** — рядом с номером файла на Диске, а не
        # вместо: превью просится по второму, а шаблон письма держит первый
        # (`mail.gallery_file_id`), и окно выбора кадра шаблону шлёт его.
        'row_id': int(row['id']),
        'name': row['name'],
        'kind': row['kind'],
        'mime': row['mime'],
        'size': int(row['size'] or 0),
        'width': int(row['width'] or 0),
        'height': int(row['height'] or 0),
        'description': row['description'] or '',
        # ⚠ Через json_column_list: JSON-столбец приезжает то списком,
        # то строкой — смотря какой драйвер и как настроен.
        'tags': json_column_list(row['tags']),
        'described': bool(row['described_at']),
        'described_error': row['described_error'] or '',
        'edited': bool(row['edited_at']),
        # Полный кадр видео отдаёт просмотрщик Диска, а не мы: гонять десятки
        # мегабайт через панель значило бы качать их внутрь.
        'view_url': (f'https://drive.google.com/file/d/{row["file_id"]}/view'
                     if row['kind'] == 'video' else ''),
    }
