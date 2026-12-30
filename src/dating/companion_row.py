"""Карточка собеседника для кода: прочитать, дописать, показать.

Запись идёт общей дверью `companion_card.companion_save`, здесь — чтение и вид ответа.
Ручки страницы — в `routers/dating/companion.py`; прежде эти функции лежали там, и рассылка
со сбором описаний звали HTTP-модуль, то есть шли против слоёв.
"""

from datetime_.datetime_ import datetime_utc_now
from mysql_.mysql_ import mysql_get_db_async

from src.dating.companion_card import companion_save
from src.dating.companion_param import companion_param_shown
from src.dating.json_column import json_column_load
from src.dating.online import online_show
from src.dating.site_setting import site_seconds

# Как часто освежать анкету собеседника. Настройка сайта; ноль — снять один раз и
# больше не возвращаться.
COMPANION_ABOUT_EVERY_SETTING = 'companion_about_every'

COMPANION_ABOUT_EVERY_DEFAULT = 1209600


async def companion_get(site_id: int, uid: str) -> dict:
    """Карточка человека для кода. Нет такой — пустой словарь.

    Понадобится рассылке: она спросит, что известно про адресата, чтобы подставить
    `companion`-переменные и решить, есть ли чем.
    """
    uid = str(uid).strip()
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, site_id, uid, name, firstname, lastname, photo, age, city, country, email,'
            ' priority, about, params, about_state, about_error, about_at, created_at,'
            ' updated_at FROM companion WHERE site_id = %s AND uid = %s',
            (int(site_id), str(uid)))
        row = await db.fetchone()

    if not row:
        return {}

    return companion_row_answer(row, online_show(int(site_id), uid),
                                await companion_row_every(int(site_id)))


async def companion_touch(site_id: int, uid: str, **fields) -> dict:
    """Дописывает в карточку то, что стало известно. Нет карточки — заводит.

    Args:
        **fields: любые из `about`, `params`, `about_state`, `about_error`,
            `city`, `country`, `name`, `photo`, `age`. Что не назвали — не трогаем.

    Returns:
        dict: карточка после правки.

    ⚠ **Правим только названное.** Сведения о человеке приходят из разных мест:
    имя и фото — из ленты, описание и город — со страницы анкеты. Пиши мы всю
    строку целиком, каждый источник затирал бы чужое своими пустотами.

    ⚠ Для кода, а не ручкой: собирает описание круг рассылки, у которого ни сессии,
    ни прав нет. Ручка `POST` рядом — про другое: там лента заводит карточку по
    щелчку человека.
    """
    uid = str(uid or '').strip()
    if not uid:
        return {}

    # ⚠⚠ Своего запроса здесь больше нет — пишем общей дверью `companion_save`.
    # Прежде этот обработчик правил карточку сам, и правил **без**
    # `people_name_case`: имя «VINCENT» с сайта доезжало до письма криком, потому
    # что нормализацию звали два других пути, а этот про неё не знал. Заодно
    # оттуда же тянулись части имени — теперь их считает дверь, вместе с `name`.
    #
    # ⚠ Отдельного «заведи, если нет» больше не нужно: дверь заводит и правит
    # одним запросом, то есть и гонку двух кругов ловит там же.
    await companion_save(int(site_id), uid, **fields)

    return await companion_get(int(site_id), uid)


async def companion_row_every(site_id: int) -> int:
    """Срок обновления анкеты у сайта. Сбой — умолчание: подпись важнее точности."""
    try:
        return int(await site_seconds(int(site_id), COMPANION_ABOUT_EVERY_SETTING)
                   or COMPANION_ABOUT_EVERY_DEFAULT)
    except Exception:
        return COMPANION_ABOUT_EVERY_DEFAULT


def _stale(row: dict, every: int) -> bool:
    """Устарела ли снятая анкета — то же правило, что у сбора.

    ⚠ **Только для показа.** Ходить или нет, решает `companion_about_due`; здесь
    страница красит подпись «снято …», чтобы человек видел, что сведения старые, не
    дожидаясь следующего письма.

    ⚠ Не снимали вовсе (`none`) — не «устарело», а «ещё не было»: у такой карточки
    и даты нет, и подпись не рисуется.
    """
    when = row.get('about_at')
    if not when or int(every) <= 0:
        return False

    return (datetime_utc_now() - when).total_seconds() >= int(every)


def companion_row_answer(row: dict, online: dict = None, every: int = 0) -> dict:
    """Строка базы в ответ странице.

    Args:
        every: срок обновления анкеты у сайта, секундами. Ноль — не показывать
            устаревание вовсе.

    ⚠ **Срок приходит снаружи, а не спрашивается здесь.** Функция синхронная и
    зовётся на каждую строку списка: поход в настройки означал бы запрос к базе на
    каждого из трёхсот собеседников. Спрашивает вызывающий — один раз на ответ.
    """
    about = str(row['about'] or '')

    return {'id': int(row['id']),
            'site_id': int(row['site_id']),
            'uid': str(row['uid']),
            'name': str(row['name']),
            # ⚠ Части имени уезжают страницей **и** в подстановку: по ним
            # `mailing_companion_vars` показывает, чем подставится
            # `companion_first_name`, а `mailing_person_fields` предпочитает
            # поле карточки выводимому. Не отдай мы их — подстановка молча
            # скатилась бы на разбор `name`, то есть на догадку вместо факта.
            'firstname': str(row.get('firstname') or ''),
            'lastname': str(row.get('lastname') or ''),
            'photo': str(row['photo']),
            'age': int(row['age'] or 0),
            'city': str(row['city']),
            'country': str(row['country']),
            'email': str(row['email']),
            'priority': bool(row.get('priority')),
            'about': about,
            # Поля снятой страницы — строками [{'title','value','wide'}] и в
            # порядке реестра: MySQL пересортировал бы ключи JSON-колонки сам,
            # а русских подписей страница не знает (реестр — `companion_param`).
            'params': companion_param_shown(json_column_load(row.get('params'))),
            'about_state': str(row['about_state']),
            'about_error': str(row['about_error']),
            'about_at': row['about_at'],
            # Пора ли освежить анкету: срок задан сайтом
            # (`companion_about_every`), и считает его **сервер**.
            #
            # ⚠ Страница сроков не знает и знать не должна: правило одно —
            # `companion_about_due`, — и второй его вид на клиенте разошёлся бы с
            # первым молча, показывая «свежо» тому, за кем мы уже сходили.
            'about_stale': _stale(row, every),
            # Готов ли человек к письму, которое спрашивает про интересы. Считает
            # сервер, а не страница: правило одно, и вторая копия разошлась бы.
            'has_about': bool(about),
            # ⚠ Два поля, а не одно: «не в сети» и «не знаем» подписываются
            # по-разному, и слить их в `online: False` значило бы соврать про
            # каждого, кого не было в последнем снимке.
            'online': bool((online or {}).get('online')),
            'online_known': bool((online or {}).get('known')),
            # ⚠ Возраст снимка наружу: без него «точек нет» не отличить от «ленту
            # давно не снимали», а это разные вещи — и разные действия человека.
            'online_age': int((online or {}).get('age_sec') or -1),
            'created_at': row['created_at'],
            'updated_at': row['updated_at']}
