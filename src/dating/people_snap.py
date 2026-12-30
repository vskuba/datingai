"""Съём и показ списков собеседников: кэш, фоновое обновление, выдержка и пол.

Ручки страницы — в `routers/dating/people.py`, там же рассказано, зачем списки устроены так.
Здесь то, что зовут и страница, и круг ленты: прежде оно лежало рядом с ручками, и круг в
воркере тянул за собой FastAPI. Сами снимки в Redis — `people_cache.py`.
"""

import asyncio
import time
from datetime import datetime

from datetime_.datetime_ import datetime_utc_now
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from redis_.redis_ import redis_conn_get

from src.dating.favorite import favorite_driver
from src.dating.guests import guests_feed
from src.dating.guests_round import guests_site_sweep, guests_slot_every_sec
from src.dating.log import log_write
from src.dating.panel_fetch import DatingPanelFetchError
from src.dating.panel_online import panel_online_on, panel_online_rows
from src.dating.people import people_rows
from src.dating.people_cache import (PEOPLE_API_BASE_SETTING, PEOPLE_KEEP_SEC,
                                     people_api_ready,
                                     people_cache_drop, people_cache_get,
                                     people_cache_key, people_cache_put)
from src.dating.people_api import (DatingPeopleApiError, people_api_kinds,
                                          people_api_rows)
from src.dating.ready import password_pick
from src.dating.scenario import scenario_run
from src.dating.site.site_feed import DatingSiteFeedError
from src.dating.site.site_registry import site_registry_feed
from src.dating.site_api import site_api_has_token
from src.dating.site_presence import site_presence
from src.dating.site_setting import site_seconds, site_setting
from src.rhapsody.rhapsody_api import (RhapsodyError, rhapsody_api_scenario_find,
                                       rhapsody_api_scenario_forget)
from src.dating.site_snapshot import site_brief

# Сколько снятый список считается свежим. Пять минут, а не пятнадцать секунд:
# прогон стоит **40 секунд живого браузера**, а состав избранных и тех, кто в
# сети, за пять минут меняется мало. Держать выдержку у самого предела значило бы
# платить сорока секундами за обновление, которого никто не просил.
PEOPLE_FRESH_SEC = 300

# ⚠ **Жёсткий пол: чаще этого к сайту не ходим ни при каких условиях.** Отдельно
# от выдержки, потому что закрывает другой случай — кнопку «обновить», которая
# кэш обходит намеренно. Нажать её десять раз подряд легко, и без пола это были бы
# десять входов в кабинет за минуту: сайт считает такое подозрением и отвечает
# блокировкой, а блокировка стоит анкеты, а не запроса.
#
# По достижении пола отдаём прежний снимок, а не отказ: у нас он есть, и показать
# его полезнее, чем сообщить «слишком часто».
PEOPLE_FLOOR_SEC = 15

# Виды списков: имя вида → (сценарий у соседа, имя шага, подстановки).
#
# Таблицей, а не двумя ручками: у списков одна механика и разное лишь то, какой
# сценарий гнать. Третий вид («кто добавил её в избранные», `favorites_side`)
# заводится строкой здесь, без нового кода.
PEOPLE_KINDS = {
    'favorite': {'scenario': 'избранные собеседники: список',
                 'field': 'favorites',
                 'variables': {'favorites_side': 'favorites'}},
    'online': {'scenario': 'анкеты мужчин: список',
               'field': 'men',
               'variables': {'status_filter': 'online'}},
    # Диалоги снимаются со страницы чата, а не из кабинета: там список тех, с кем
    # переписка уже есть. Отдельного класса у строк на той странице нет вовсе —
    # сценарий отбирает их по наличию фотографии внутри (`li:has(img)`), чем и
    # отсекает вкладки «ONLINE MEN» и «FAVORITES».
    'dialog': {'scenario': 'чат: список диалогов',
               'field': 'dialogs',
               'variables': {}},
}

# Как список зовётся в журнале анкеты. Отдельно от ключа: в ленте рядом со строками
# «Вход подтверждён» и «Автоответ включён» слово `favorite` выглядит чужим.
#
# Название — подлежащее целой фразы («Избранные с сайта: 18»), поэтому и звучать
# должно как подлежащее: «Диалоги», а не «Список диалогов».
PEOPLE_TITLES = {'favorite': 'Избранные', 'online': 'Кто в сети',
                        'dialog': 'Диалоги'}

# Виды списков, у которых срок хранения задаёт **настройка сайта**, а не эта
# константа. Ключ настройки — в `SITE_KNOWN` (`site_.py`).
#
# Пока такой один: избранные. У них срок и просили настраивать — состав избранных
# меняет человек, и на разных сайтах по-разному часто. Лента «кто в сети» и список
# диалогов живут умолчанием: понадобится — заводится строкой здесь.
PEOPLE_KEEP_SETTING = {'favorite': 'favorites_keep'}

# Виды списков, у которых **выдержку** задаёт настройка сайта.
#
# ⚠ Не путать с `PEOPLE_KEEP_SETTING`: тот про то, сколько снимок **живёт**
# (и показывается, пусть с пометкой «не обновлялся»), а этот — про то, как часто
# его **снимать заново**. Сроки разные по природе: лента живёт неделю, а освежать
# её просят каждые две минуты.
#
# Лента «кто в сети» — единственная, где это просили: состав меняется на глазах, а
# в ней решается, кому можно писать (`online.py`). Избранные и диалоги
# меняются медленно и живут умолчанием.
PEOPLE_FRESH_SETTING = {'online': 'online_check_every'}

# Настройка сайта с жёстким полом. ⚠ **Одна на все виды списков**, в отличие от
# выдержки: пол — про предел самого сайта («чаще этого он считает заходы
# подозрением»), а не про то, как быстро устаревает та или иная лента. Разные полы
# для избранных и для онлайна означали бы, что предел сайта зависит от того, что мы
# у него спрашиваем, — а он не зависит.
PEOPLE_FLOOR_SETTING = 'cache_floor'

PEOPLE_API_PASSWORD_SETTING = 'api_password'

# Сколько онлайн-анкет перебираем в поисках живого токена. Двадцати хватает: это
# перебор ключей Redis, каждый — доли миллисекунды, а больше двадцати девушек
# одновременно в сети у одного сайта пока не бывало.
PEOPLE_ONLINE_PICK_MAX = 20

# Идущие фоновые обновления: `(profile_id, вид)` → задача. Сторож от того, чтобы
# круг перерисовки завёл десять прогонов подряд; подробности — в `_refresh_start`.
_refreshing: dict[tuple[int, str], object] = {}

# Когда в последний раз **пробовали** обновить — удачно или нет. Второй сторож:
# без него сорвавшийся прогон запускался бы заново на каждом опросе страницы.
#
# ⚠ **Настоящий штамп живёт в Redis, эта копия — подпорка.** Ключ — тот же, к
# которому лежит снимок, с суффиксом `:att`. Страницу спрашивает uvicorn, а круг
# ленты заводит съём в воркере; читал бы каждый свой промежуток — сценарный сайт
# получал бы вдвое больше входов в панель, чем настройка «как часто» вообще
# обещает, и на панели это кончается лимитом попыток входа. Отсюда и `_attempt_at`
# ниже: решает Redis, копия здесь — только на его сбой.
_refresh_at: dict[str, float] = {}

# Чем кончилась последняя попытка обновить, если неудачно. Ответ ручки уходит
# раньше, чем фоновый прогон добирается до конца, — и без этой памяти колонка
# показывала бы «кеш от 29.08» бесконечно, ни словом не обмолвившись, что новый
# список не снимается уже которую попытку.
#
# ⚠ Та же судьба, что у штампа попытки: «не обновилось» не должно зависеть от
# того, кто завёл съём — прогон заводит либо страница (uvicorn), либо круг
# (воркер), и лежала бы причина в памяти завёвшего — второй показывал бы
# устаревшее молча. Решает Redis (`:err` рядом со снимком), копия здесь —
# подпорка на его сбой; читают `_error_get`.
_refresh_error: dict[str, str] = {}

# Гости: фоновая съёмка, заведённая кнопкой «обновить». Круг гостит в воркере,
# а кнопка — в этом процессе, и ждать его круг здесь некому: ответ ручки
# обязан вернуться за секунду, а съём десяти анкет — минуты.
_guests_refreshing: dict[int, object] = {}

_guests_refresh_error: dict[int, str] = {}


class DatingPeopleError(ValueError):
    """Список отдать нельзя: спросили неизвестное или заходить не под кем. Текст — для страницы."""


async def people_snap_guests(site_id: int, fresh: bool = False, profile_id: int = 0) -> dict:
    """Ответ ленты гостей: строки `companion_guest`, а не снимок. Подробности — у ручки."""
    if fresh:
        _guests_refresh_start(site_id)

    feed = await guests_feed(site_id, profile_id)
    task = _guests_refreshing.get(int(site_id))
    age = _guests_age(feed['taken_at'])

    # Таймер «когда обновим сами» — от того же срока, по которому круг смотрит
    # в слот анкеты (`guests_slot_every_sec`). Нет ни одного снимка — круг идёт
    # на первый заход уже сейчас, на следующем тике.
    next_in = max(0, await guests_slot_every_sec(site_id) - age) if age >= 0 else 0

    return {'result': {'people': _online_now(feed['people'], site_id, 'guests'),
                       'cached': True,
                       'age_sec': age,
                       'taken_at': feed['taken_at'],
                       'refreshing': bool(task and not task.done()),
                       'error': _guests_refresh_error.get(int(site_id), ''),
                       'next_in_sec': next_in}}


async def people_snap_site(site_id: int, kind: str, fresh: bool = False) -> dict:
    """Ответ списка **по сайту**. Подробности — у ручки `people_site_list`.

    Raises:
        DatingPeopleError: неизвестный вид списка или заходить не под кем.
    """
    if kind not in PEOPLE_KINDS:
        raise DatingPeopleError(f'неизвестный список «{kind}»')

    if kind == 'favorite':
        return await _favorite_site_feed(int(site_id))

    key = people_cache_key(kind, site_id=site_id)
    cached = people_cache_get(key)

    # Анкету ищем только когда собираемся ходить на сайт: свежий снимок отдаётся
    # и без неё, а лишний запрос в базу на каждую перерисовку страницы не нужен.
    # Выдержку читаем один раз на запрос: она нужна и проверке срока, и таймеру.
    if cached:
        fresh_sec = await _fresh_sec(kind, site_id)

        if time.time() - cached['at'] < (await _floor_sec(site_id) if fresh
                                         else fresh_sec):
            # Таймер «когда обновим сами» считаем от выдержки, а не от пола: кнопка
            # «обновить» пол обходит, и срок у ленты всё равно тот, что у круга.
            return _answer(
                cached, cached=True, error='', site_id=site_id, kind=kind,
                next_in=max(0, fresh_sec - int(time.time() - cached['at'])))

    profile = await _panel_door(site_id, kind) or await _site_profile(site_id)
    via_api = True
    feed = False
    if not profile:
        via_api = await _api_for(site_id, kind)
        feed = kind == 'online' and await _feed_on(site_id)
        if via_api:
            profile = {}
        # Сценарному сайту спящая анкета не помеха: сценарий входит в панель сам.
        # Ленточному (kind онлайн, `_feed_on`) — помеха: там вход не в панель, а
        # под самой анкетой, и спящей двери нет.
        elif not feed:
            profile = await _site_sleeper(site_id)

    if not profile:
        # ⚠ Не «нет анкет», а «нет анкет **в сети**»: разница существенная —
        # первое чинят заведением учётки, второе проходит само, когда начнётся
        # смена. Отдаём прежний снимок, если он есть: он честнее пустоты.
        why = ('ни одна анкета не в сети' if via_api or feed
               else 'у сайта нет ни одной включённой анкеты с логином')
        if cached:
            return _answer(cached, cached=True,
                           error=f'{why} — список не обновляется',
                           site_id=site_id, kind=kind)

        raise DatingPeopleError(f'{why} — под кем заходить? Список снимается от лица '
                                + ('работающей девушки' if via_api else 'её анкет'))

    return await _list(kind, fresh, profile, key, log_id=0, cached=cached,
                       scheduled=kind in PEOPLE_FRESH_SETTING)


async def people_snap_profile(profile: dict, kind: str, fresh: bool = False) -> dict:
    """Ответ списка **по анкете**. Подробности — у ручки `people_list`."""
    profile_id = int(profile['id'])
    got = await _list(kind, fresh, profile, people_cache_key(kind, profile_id=profile_id),
                      log_id=profile_id, hold=await _hold_why(profile))

    # ⚠⚠ Лента «My favorites» — **наши** избранные, а не все звёзды сайта
    # (правило владельца 28.11.2026): звезда без единого его сообщения не
    # фаворит, и снять её на сайте удаётся не всегда — 13 человек отдаёт API,
    # а страница `/favorites` не показывает, и сценарию нечего нажать.
    return await _favorite_ours_only(int(profile_id), got) if kind == 'favorite' else got


async def people_snap_due(site_id: int) -> bool:
    """Постарел ли снимок ленты «Все онлайн» у этого сайта.

    Returns:
        bool: `True` — пора обновлять. Снимка нет вовсе — тоже `True`: первый съём
        надо когда-то сделать.

    Для круга ленты (`online_round.py`). ⚠ Своей выдержки у него нет — та
    же настройка сайта, что у страницы: два числа для одного вопроса разошлись бы, и
    объяснить, почему лента обновляется то так, то этак, стало бы нечем.
    """
    cached = people_cache_get(people_cache_key('online', site_id=int(site_id)))
    if not cached:
        return True

    return time.time() - cached['at'] >= await _fresh_sec('online', int(site_id))


async def people_snap_start(site_id: int) -> bool:
    """Заводит фоновый съём ленты этого сайта. `False` — не завёлся.

    Не заводится по трём причинам, и все они законные: съём уже идёт, выдержка
    между попытками не кончилась, у сайта нет анкет — заходить не под кем (на
    сценарном сайте это значит «нет ни одной включённой»: спящая годится,
    `_site_sleeper`; на ленточном GET'ом — «нет ни одной в сети»: снимок
    остаётся прежним с пометкой, `_feed_on`).

    ⚠ **Не ждёт результата**, как и страница: съём это ~40 секунд живого браузера.
    Круг заводит его и идёт дальше; снимок появится в кэше сам.

    ⚠ **`log_id=0`** — прогон не пишется в журнал случайно выбранной анкеты: список
    про сайт, а не про неё. След остаётся в журнале прогонов
    (`scenario.py`).
    """
    site_id = int(site_id)
    profile = await _panel_door(site_id, 'online') or await _site_profile(site_id)
    if not profile:
        if await _feed_on(site_id):
            # Лентному сайту спящая анкета не подмога: сценарий, который вошёл бы
            # в панель сам, здесь не гонится вовсе, а GET живёт ровно на живом
            # cookie. Ни одной анкеты в сети — держим снимок с пометкой, стучать
            # некуда и незачем (`site/site_feed.py`).
            _error_mark(people_cache_key('online', site_id=site_id),
                        'ни одна анкета не в сети — лента не снялась')

            return False

        if not await _api_for(site_id, 'online'):
            profile = await _site_sleeper(site_id)
    if not profile:
        return False

    return _refresh_start(profile, 'online', people_cache_key('online', site_id=site_id),
                          log_id=0, fresh=False,
                          fresh_sec=await _fresh_sec('online', site_id),
                          floor_sec=await _floor_sec(site_id))


class _PeopleFailure(RuntimeError):
    """Снять список не вышло. Текст пригоден для журнала анкеты и для страницы."""


def _refresh_start(profile: dict, kind: str, key: str, log_id: int,
                   fresh: bool = False,
                   fresh_sec: int = PEOPLE_FRESH_SEC,
                   floor_sec: int = PEOPLE_FLOOR_SEC) -> bool:
    """Заводит фоновое обновление снимка, если его пора и можно заводить.

    Args:
        fresh: пришли по кнопке «обновить». Тогда выдержка между попытками
            сокращается до жёсткого пола — см. ниже.
        fresh_sec: выдержка этого вида списка.
        floor_sec: жёсткий пол сайта.

            ⚠ **Оба приходят параметром, а не читаются здесь**: их задают настройки
            сайта, а чтение настройки асинхронное — функция же обязана остаться
            синхронной, её результат уходит прямо в ответ ручки.

    Returns:
        bool: идёт ли обновление прямо сейчас — своё или начатое раньше.

    ⚠ **Два сторожа, и оба обязательны.**

    Первый — «уже идёт»: страница спрашивает список, пока ждёт результата, и без
    него каждый опрос плодил бы ещё один прогон.

    Второй — **выдержка между попытками**. Он закрывает случай, который первый
    пропускает: прогон не удался, снимок остался старым, и следующий же опрос
    завёл бы новую попытку. Раз в пятнадцать секунд, бесконечно — то есть ровно
    то, от чего бережёт кэш. Поэтому попытка считается попыткой независимо от
    того, чем кончилась, и следующая — не раньше конца выдержки.

    ⚠ **Кнопке «обновить» второй сторож укорачивается до жёсткого пола.** Иначе
    она молча ничего не делала: минуту назад прошёл удачный прогон, человек видит
    список полуторной минуты и нажимает «⟳» — а обновление не заводится, потому
    что выдержка ещё не кончилась. Кнопка обходит выдержку по своему смыслу
    (`fresh` в ручке); пол не обходит никто, потому что пол — про предел сайта.

    ⚠ **Выдержка считается по общему штампу, а не по памяти процесса.** Страницу
    спрашивает uvicorn, а круг ленты заводит съём в воркере: читал бы каждый свою
    копию, сценарный сайт ловил бы по заходу с каждого процесса за одну выдержку.
    Для ленты, где каждый заход — **вход в панель агентства**, это ровно то, чем
    панель считает лишним: лимитом попыток входа она и встала 28.10.2026 на несколько
    часов. Отсюда `_attempt_mark` ниже.
    """
    task = _refreshing.get(key)
    if task and not task.done():
        return True

    # ⚠ Выдержка не мешает **первому** заходу: пока снимка не было, обновление
    # никто не заводил, и ждать пять минут ради первого показа незачем. Порог тут
    # про повторные попытки, а не про начало работы.
    if time.time() - _attempt_at(key) < (floor_sec if fresh else fresh_sec):
        return False

    _attempt_mark(key)
    _refreshing[key] = asyncio.ensure_future(_refresh_run(profile, kind, key, log_id))

    return True


def _attempt_at(key: str) -> float:
    """Когда в последний раз пробовали снять этот список; 0 — не пробовали никогда.

    Решает штамп в Redis (тот же ключ, что у снимка, с суффиксом `:att`), копия
    `_refresh_at` — подпорка на его сбой: тот же размен, что у самого кэша. На
    пустом Redis не полагаемся на память: нулевой ответ честнее чужого штампа
    другого процесса.
    """
    try:
        raw = redis_conn_get().get(key + ':att')
    except Exception:
        raw = None

    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    return _refresh_at.get(key, 0.0)


def _attempt_mark(key: str) -> None:
    """Ставит штамп попытки. Не бросает — как чтение и запись кэша."""
    now = time.time()
    _refresh_at[key] = now
    try:
        # Срок — вдвое с запасом против самой длинной выдержки: протухший штамп
        # читался бы как «не пробовали», и первый же опрос завёл бы попытку раньше
        # срока. PEOPLE_KEEP_SEC — самое длинное, чем живёт список.
        redis_conn_get().set(key + ':att', repr(now), ex=2 * PEOPLE_KEEP_SEC)
    except Exception as e:
        logger_info(f'[dating] штамп попытки «{key}» не записался: {e}')


def _error_mark(key: str, why: str) -> None:
    """Запоминает, чем кончилась неудачная попытка. Не бросает — как запись кэша.

    Пишет тот процесс, что заводил прогон, а читает любой: лежала бы причина
    в памяти завёвшего — второй показывал бы устаревшее без единого слова о том,
    почему оно не обновляется.
    """
    _refresh_error[key] = why
    try:
        # Срок — как у штампа попытки: причина нужна ровно столько, сколько
        # человек видит устаревший снимок, и дольше недели показывать нечего.
        redis_conn_get().set(key + ':err', why, ex=2 * PEOPLE_KEEP_SEC)
    except Exception as e:
        logger_info(f'[dating] причина сбоя «{key}» не записалась: {e}')


def _error_clear(key: str) -> None:
    """Снимает причину: удачный снимок снимает и старую неудачу."""
    _refresh_error.pop(key, None)
    try:
        redis_conn_get().delete(key + ':err')
    except Exception as e:
        logger_info(f'[dating] причина сбоя «{key}» не снялась: {e}')


def _error_get(key: str) -> str:
    """Последняя неудача этого списка; пустая строка — неудачи нет.

    Решает Redis: ключа нет — значит кто-то уже успешно снял, и доживающая копия
    этого процесса не должна воскрешать причину, которую другой уже снял. Ею
    пользуемся только когда сам Redis лёг — тот же размен, что у `people_cache_get`.
    """
    try:
        raw = redis_conn_get().get(key + ':err')
    except Exception as e:
        logger_info(f'[dating] причина сбоя «{key}» не прочиталась: {e}')

        return _refresh_error.get(key, '')

    if raw is None:
        return ''

    return raw if isinstance(raw, str) else raw.decode()


async def _refresh_run(profile: dict, kind: str, key: str, log_id: int) -> None:
    """Снимает список в фоне и переписывает кэш. Не бросает: ждать его некому.

    Ошибку пишем в журнал анкеты — там её и ищут. В ответ ручки она не попадёт:
    тот запрос давно ушёл со старым снимком, а следующий увидит либо новый
    снимок, либо прежний, если прогон не удался.
    """
    title = PEOPLE_TITLES.get(kind, kind)

    try:
        people = await _snapshot(profile, kind)
    except _PeopleFailure as e:
        _error_mark(key, str(e))
        if log_id:
            await log_write(log_id, 'fail', f'{title} с сайта не снялись: {e}')
        logger_info(f'[dating] фоновый список «{key}» не снялся: {e}')

        return
    except Exception as e:
        # Сюда падает то, чего мы не предусмотрели. Ждать эту задачу некому, и без
        # перехвата исключение утонуло бы в логе `asyncio` без следа на странице.
        _error_mark(key, f'обновление сорвалось: {e}')
        logger_info(f'[dating] фоновый список «{key}» упал: {e}')

        return

    people_cache_put(key, {'at': time.time(),
                     'when': datetime_utc_now().strftime('%Y-%m-%d %H:%M:%S'),
                     'people': people},
               await _keep_sec(kind, int(profile.get('site_id') or 0)))
    _error_clear(key)
    if log_id:
        await log_write(log_id, 'ok', f'{title} с сайта: {len(people)} собеседников')


async def _favorite_ours_only(profile_id: int, got: dict) -> dict:
    """Оставляет в ленте избранных только действующих у нас (`FAVORITE_STATES`).

    ⚠ Список приходит с сайта, а «фаворит ли» решает наша таблица: её ведёт
    круг избранных (пишет только написавших) и сверка (не заводит
    неподтверждённых). Погашенный `gone` и незнакомый — мимо.

    ⚠ Не спросилась таблица — лента как есть: пустая лента выглядела бы
    «избранных нет», а это неправда.
    """
    from src.dating.favorite import FAVORITE_STATES, favorite_settled

    settled = await favorite_settled(int(profile_id))
    result = (got or {}).get('result') or {}
    if not settled or not isinstance(result.get('people'), list):
        return got

    keep = {uid for uid, row in settled.items() if row.get('state') in FAVORITE_STATES}
    result['people'] = [one for one in result['people']
                        if str(one.get('uid') or '') in keep]

    return got


async def _hold_why(profile: dict) -> str:
    """Почему за списком этой анкеты на сайт не идём. Пустая строка — идём.

    ⚠⚠ **Написано по живому следу в журнале.** Открытая страница «Профили» зовёт
    эту ручку на каждое открытие карточки (вкладки «Чат» и «Фавориты»), а решение
    «идти или нет» принималось **только по возрасту снимка**: состояние анкеты не
    смотрели вовсе. В журнале это выглядело так:

        21:39:52 Diana | Избранные с сайта не снялись: вход отложен на 2388 с

    Анкета была офлайн вторые сутки, а панель всё равно шла за её избранными — то
    есть за входом под спящей учёткой. Лестница пауз (`site_api`) вход не
    пустила, и строка — это её отчёт; но самой попытки быть не должно.

    ⚠ **Разница с лентой «Все онлайн» существенная.** Та про **сайт**: список
    мужчин один на всех, и снять его можно от лица любой работающей девушки.
    Избранные и диалоги — данные **этой** анкеты, и прочитать их можно, только
    войдя под ней.

    ⚠ **Даром — можно.** Токен API живёт у анкеты 12 часов: пока он цел, запрос не
    стоит ни входа, ни риска, и запрещать его незачем — девушка ушла со смены час
    назад, а человек смотрит, кого она набрала. Нет токена (или сайт работает
    сценарием, где токена не бывает вовсе) — поход означает вход, и мы его не
    делаем.
    """
    if str(profile.get('status') or '') == 'online':
        return ''

    site_id = int(profile.get('site_id') or 0)
    if await people_api_ready(site_id) and site_api_has_token(int(profile.get('id') or 0)):
        return ''

    return 'анкета не в сети — список не обновляется'


async def _api_for(site_id: int, kind: str) -> bool:
    """Берём этот вид списка у самого сайта, а не сценарием.

    Одно условие на три двери: прогон в `_snapshot`, выбор анкеты у вызывающих
    да подпись на странице. Расползись оно копиями, разошёлся бы и источник —
    настройка сайта уже выбирает его, а не код.
    """
    return kind in people_api_kinds() and await people_api_ready(site_id)


async def _api_rows(profile: dict, kind: str, site_id: int) -> list:
    """Список через API сайта. Пароль — по настройке анкеты `password_source`.

    ⚠ **Источник пароля выбирает анкета явно**, а не правило «свой, если задан»
    (`password_pick`). Здесь это правило и стояло, и на живой установке оно
    сломало ровно одну анкету из тринадцати:

        Избранные с сайта не снялись: сайт не принял вход: неверный логин или
        пароль: Login or password invalid (…) (/auth/login → 400)

    У анкеты 849 в поле пароля лежала строка от прежних времён, а `password_source`
    стоял `site` — то есть человек решил ходить общим паролем агентства. Правило
    «свой сильнее» этого решения не видело: у него нет состояния, и оставленная в
    поле строка молча перебивала выбор. У остальных двенадцати поле было пусто, они
    падали в общий пароль и работали — оттого и выглядело, будто дело в самой Диане.

    Остальные двери сайта (письма, звёздочки, карточка мужчины) спрашивали
    `password_pick` с самого начала; расходилась только эта.
    """
    password = password_pick(profile, str(
        await site_setting(site_id, PEOPLE_API_PASSWORD_SETTING)).strip())
    base = str(await site_setting(site_id, PEOPLE_API_BASE_SETTING)).strip()

    try:
        return await people_api_rows(profile, kind, base, password)
    except DatingPeopleApiError as e:
        # В общую неудачу: кэш и страница поступают с ней так же, как с отказом
        # соседа, — показывают прежний снимок и причину.
        raise _PeopleFailure(str(e))


async def _favorite_site_feed(site_id: int) -> dict:
    """Избранные всего сайта — сумма по его анкетам, из нашей базы.

    Args:
        site_id: сайт-закладка.

    Returns:
        dict: та же форма ответа, что у прочих лент.

    ## ⚠⚠ Почему из базы, а не с сайта

    Вопрос ленты — «кто у нас вообще в избранных по этому сайту», и ответ на
    него целиком наш: звёздочки жмём мы, и каждая лежит строкой в `favorite`.
    Поход на сайт дал бы то же самое ценой входа под анкетой — а главное, без
    единой анкеты в сети не дал бы **ничего**: снимок по сайту берётся под
    девушкой, и ручка честно отвечала `422` «под кем заходить?».

    ⚠⚠ Прежде здесь стоял отбор из ленты «Все онлайн» по отметке `favorite`, и
    на вопрос «кто в избранных» панель не отвечала вовсе: пока никто из них не
    в сети, лента пуста. 08.11.2026 у Step2Love было три звёздочки на три
    анкеты — лента показывала ноль, и это читалось как поломка.

    ⚠⚠ **Источник «кто в сети» при этом остался один** — снимок ленты
    (`_online_now`). Правило, по которому отбор и завели, было именно про него,
    и оно цело: второго списка онлайна не появилось, изменилось лишь то, что
    принадлежность ленте больше не значит «в сети». Теперь это говорит точка.

    ⚠ Сумма, а не перечень пар: человека, отмеченного двумя девушками, лента
    показывает **раз** — она отвечает «кто у нас в избранных», а не «сколько
    звёздочек нажато». Дубли снимает сам `favorite_site_uids` (`DISTINCT`).

    ⚠ Ответ всегда свежий (`cached: False`, `age_sec: 0`): это чтение базы, а
    не снимок в Redis, и возраст у него был бы выдумкой — страница показала бы
    «кеш 40 мин назад» под строкой, прочитанной секунду назад.
    """
    from src.dating.favorite import favorite_site_uids
    from src.dating.people_known import people_known_rows

    rows = await people_known_rows(site_id, sorted(await favorite_site_uids(site_id)))
    rows = _online_now(rows, site_id, 'favorite')

    # ⚠ Кто в сети — в начало: лента прокручивается, а работать человек будет с
    # теми, кому можно написать прямо сейчас. Сортировка устойчивая, то есть
    # внутри каждой половины порядок остаётся прежним.
    rows.sort(key=lambda one: not one.get('online'))

    return {'result': {'people': rows,
                       'cached': False,
                       'age_sec': 0,
                       'taken_at': datetime_utc_now(),
                       'refreshing': False,
                       'error': '',
                       'next_in_sec': -1}}


async def _handle_rows(profile: dict, site_id: int) -> list:
    """Избранные своей ручкой сайта: номера от него, лица — из наших карточек.

    ⚠⚠ **Номера спрашиваются под самой анкетой**: список избранных свой у
    каждой девушки, и отдаёт его кадр авторизации её сокета. Карточка же
    (`companion`) одна на сайт и человека и про «чей он» не знает ничего —
    отсюда и разделение: кто чей, говорит сайт, кто эти люди, отвечаем мы.

    ⚠ Порядок задаём сами (`sorted`): драйвер отдаёт **множество**, и порядок в
    нём случаен — лента перетасовывалась бы при каждом чтении.
    """
    from src.dating.favorite import DatingFavoriteError, favorite_uids
    from src.dating.people_known import people_known_rows

    try:
        # ⚠ Адрес и пароль API пустые намеренно: у сайта с ручкой их нет, а
        # `favorite_uids` уходит в драйвер раньше, чем на них смотрит.
        uids = await favorite_uids(profile, '', '')
    except DatingFavoriteError as e:
        raise _PeopleFailure(str(e))

    return await people_known_rows(site_id, sorted(uids))


async def _floor_sec(site_id: int) -> int:
    """Жёсткий пол: чаще этого к сайту не ходим ни при каких условиях.

    Настройкой, а не константой, потому что предел у сайтов разный: один терпит
    заход раз в четверть минуты, другой считает подозрением и заход в минуту.
    Умолчание — прежние 15 секунд.

    ⚠ **Пол остаётся полом.** Выдержку кнопка «обновить» обходит по своему смыслу,
    а пол не обходит никто: он про то, чего не выдержит сайт, а блокировка стоит
    анкеты, а не запроса.
    """
    if not site_id:
        return PEOPLE_FLOOR_SEC

    return await site_seconds(site_id, PEOPLE_FLOOR_SETTING) \
        or PEOPLE_FLOOR_SEC


async def _fresh_sec(kind: str, site_id: int) -> int:
    """Через сколько снимок этого вида стоит снять заново.

    У ленты «кто в сети» срок задаёт настройка сайта: в ней решается, кому можно
    писать, и на разных сайтах состав меняется по-разному быстро. Остальные виды
    живут умолчанием — понадобится, заводится строкой в
    `PEOPLE_FRESH_SETTING`.

    ⚠ **Пол этим не обходится.** Он остаётся поверх выдержки (`_floor_sec`): пол
    про предел самого сайта, а не про то, чего хочет страница. Поставь кто-нибудь «каждые две минуты» и жми «обновить» — к сайту всё
    равно уйдёт не чаще раза в четверть минуты.
    """
    setting = PEOPLE_FRESH_SETTING.get(kind)
    if not setting or not site_id:
        return PEOPLE_FRESH_SEC

    return await site_seconds(site_id, setting) or PEOPLE_FRESH_SEC


async def _keep_sec(kind: str, site_id: int) -> int:
    """Сколько держим и показываем снимок этого вида.

    У избранных срок задаёт настройка сайта: состав избранных меняет человек, и на
    разных сайтах по-разному часто. Остальные виды живут умолчанием — понадобится,
    заводится строкой в `PEOPLE_KEEP_SETTING`.
    """
    setting = PEOPLE_KEEP_SETTING.get(kind)
    if not setting or not site_id:
        return PEOPLE_KEEP_SEC

    return await site_seconds(site_id, setting) or PEOPLE_KEEP_SEC


async def _panel_door(site_id: int, kind: str) -> dict:
    """Дверь ленты панельного сайта: «анкета» без анкеты. Не тот сайт — пусто.

    ⚠ Ленту такого сайта снимает **агентство**, а не девушка
    (`panel_online.py`), и спрашивать «кто в сети, под кем войти» значило бы
    гасить её ночью словами «ни одна анкета не в сети», хотя сессия панели
    жива. Дальше по цепочке от «анкеты» нужен только номер сайта; номер
    анкеты ноль — журнал ведётся по сайту, как у всякого списка по сайту.
    """
    if kind != 'online' or not await panel_online_on(site_id):
        return {}

    return {'id': 0, 'site_id': int(site_id), 'login': ''}


async def _feed_on(site_id: int) -> bool:
    """Сайт читает ленты GET'ом под cookie анкеты, а не сценарием?

    Дверь, которой нет: на таком сайте ленте нужна анкета **в сети** — со
    снятым кругом присутствия cookie, — а спящая или сценарий ей не заменят
    ничего (`site/site_feed.py`, блокировка Step2Love 26.11.2026).
    """
    return site_registry_feed(await site_presence(int(site_id))).by_http()


async def _site_profile(site_id: int) -> dict:
    """Анкета **в сети**, под которой снимаем список. Нет таких — пустой словарь.

    Какая именно, на результат не влияет: «кто в сети» одинаков под любой учёткой.
    Порядок задан явно (сперва те, у кого снят вход, дальше по номеру), чтобы
    список не снимался то одной анкетой, то другой: в журнале прогонов это
    выглядело бы как случайная чехарда.

    ⚠⚠ **Только `status = 'online'`, и это исправление живой беды.** Прежде бралась
    любая анкета сайта, даже спящая, — и круг ленты ходил на сайт круглые сутки, в
    том числе когда работать было некому. Смысла в снимке тогда нет: лента «Все
    онлайн» нужна тем анкетам, что сейчас в чате, а их ноль.

    Цена такого хождения оказалась высокой. Общий агентский пароль перестал
    подходить 13 сентября, вход стал давать `400`, токена не появлялось — и круг
    честно пробовал войти **каждые две минуты**. За сутки 484 неудачных входа, и
    сайт закрыл наш IP целиком: `ERROR_SING_IN_BY_IP_DAILY_FAILED_LIMIT`. Анкета в
    сети такого не устроит: пока она в сети, вход у неё уже есть.

    ⚠⚠ **Среди онлайн берём ту, у которой уже есть токен.** Токен API живёт у
    каждой анкеты свой и держится 12 часов. Возьми мы просто «первую по номеру»,
    смена онлайн-состава (утро, вечер, чужое расписание) означала бы новый вход
    при каждой перемене — а входы сайт считает и за них закрывает адрес. Спросив
    сперва Redis, круг чаще всего не логинится вовсе: ходит тем, что уже есть.

    Токена нет ни у кого — берём первую по прежнему правилу, и это один вход на
    двенадцать часов, а не один на каждые две минуты.

    ⚠ **`password_source` и `password` в выборке не нужны.** Пароль берётся общий
    агентский (`password_pick` без этих полей отвечает «общий»), и это
    верно: список снимается от лица сайта, а не конкретной девушки.

    ⚠ `storage_state` — поле **ленточной дороги**: GET под анкетой живёт на её
    cookie (`site_session.py`), и без них анкета в сети ничего не стоит. Сценарной
    дороге оно не нужно и не мешает: она из этой строки берёт только номер и логин.

    Спит весь сайт — на сценарных сайтах за лентой идём всё равно, дверью служит
    первая включённая анкета: `_site_sleeper`.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, site_id, login, storage_state FROM profile '
            ' WHERE site_id = %s AND login <> %s'
            "   AND enabled = 1 AND status = 'online'"
            ' ORDER BY storage_state IS NULL, id LIMIT %s',
            (int(site_id), '', PEOPLE_ONLINE_PICK_MAX))
        rows = await db.fetchall() or []

    if not rows:
        return {}

    for row in rows:
        if site_api_has_token(int(row['id'])):
            return dict(row)

    return dict(rows[0])


async def _site_sleeper(site_id: int) -> dict:
    """Первая включённая анкета сайта, спит она или нет. Пусто — пустой словарь.

    ⚠ **Дополняет `_site_profile`, а не отменяет её: только для сайтов, которые
    снимают список сценарием.** Правило «только в сети» стережёт вход паролем
    анкеты (осенняя история в `_site_profile`); сценарий же того пароля не
    спрашивает вовсе: он входит в агентскую панель её же логином (переменные
    `panel_login`/`panel_password`) и оттуда попадает в кабинет девушки по
    автологину. Спящая анкета здесь — дверь, а не ключи: лента не умирает,
    когда смена кончилась и «в сети» не держит никто.

    Частота входа не отдана на волю и здесь: тот же срок `online_check_every`,
    круг ходит не чаще него.

    ⚠ **Для сайтов с своим API не зовётся.** Там вход — это вход паролем
    анкеты, и оживлять им спящих значит вернуть сентябрь.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, site_id, login FROM profile '
            ' WHERE site_id = %s AND login <> %s'
            '   AND enabled = 1'
            ' ORDER BY storage_state IS NULL, id LIMIT 1',
            (int(site_id), ''))
        row = await db.fetchone()

    return dict(row) if row else {}


async def _snapshot(profile: dict, kind: str) -> list:
    """Снимает список: **через API сайта, если он настроен, иначе сценарием**.

    Любая неудача — `_PeopleFailure`. Разные поводы не получить список сведены в
    одно исключение намеренно: страница поступает с ними одинаково — показывает
    прежний снимок и причину, — а разбирать, чем «сосед занят» отличается от
    «сайт просит подождать», по тексту причины проще, чем по веткам кода.

    ⚠ **Источник — настройка сайта, а не выбор кода.** `people_source: api` у сайта
    с настроенным адресом означает, что список берётся прямо у сайта: 70–170 мс
    вместо 35–40 секунд браузера, и полный список вместо первой страницы (замер:
    201 человек в сети против 20 у сценария). Сайт без API работает как работал.

    Вида, которого API не отдаёт (`dialog`), это не касается: он уходит к сценарию,
    как и раньше.

    ⚠⚠ **Третья дорога — своя ручка сайта, и только для избранных.** У сайта без
    API и без сценариев список всё-таки есть: он приезжает в кадре авторизации
    сокета под самой анкетой (`site/site_favorite.py`) — но одними номерами,
    имена и лица к ним приставляют наши карточки (`people_known`). Прежде лента
    такого сайта писала «не снялось» при живых звёздочках: 08.11.2026 две
    анкеты Step2Love добавили одного человека, сайт показывал обеим, панель — ни
    одной.

    ⚠⚠ **Пятая дорога — лента GET'ом под cookie анкеты**, для сайтов, которым
    вход в панель агентства дорог: Step2Love платил им на каждый прогон ленты и
    был заблокирован 26.11.2026 (`site/site_feed.py`).
    """
    site_id = int(profile.get('site_id') or 0)
    if kind == 'favorite' and await favorite_driver(site_id):
        return await _handle_rows(profile, site_id)

    # ⚠⚠ Четвёртая дорога — страница админ-панели, только для ленты: у Luxee
    # кабинета под девушкой нет, мужчины в сети видны в панели агентства, и
    # снимаются они GET-ом по сессии круга панели (`panel_online.py`).
    if kind == 'online' and await panel_online_on(site_id):
        try:
            return await panel_online_rows(site_id)
        except DatingPanelFetchError as e:
            raise _PeopleFailure(str(e))

    # ⚠⚠ Пятая дорога — лента под сессией анкеты, только для онлайна: сайтам,
    # которым вход в панель агентства дорог. На Step2Love каждый прогон сценария
    # «анкеты мужчин: список» был входом в панель, и 26.11.2026 агентство за это
    # заблокировало нас, замолчав всех десять девушек (site/site_feed.py). Умеем
    # читать GET'ом под живым cookie — сценария эти списки не просят и не найдутся.
    if kind == 'online':
        feed = site_registry_feed(await site_presence(site_id))

        if feed.by_http():
            try:
                return await feed.online_rows(profile)
            except DatingSiteFeedError as e:
                raise _PeopleFailure(str(e))

    if await _api_for(site_id, kind):
        return await _api_rows(profile, kind, site_id)

    spec = PEOPLE_KINDS[kind]

    # Сайт спрашиваем здесь, а не в ручке: он живёт у соседа, и его недоступность
    # — такая же неудача прогона, как занятый браузер, а не повод погасить колонку
    # с готовым снимком: нет сайта — общая неудача, и кэш отработает по своим правилам.
    site = await site_brief(int(profile['site_id']))
    if not site:
        raise _PeopleFailure(f"нет сайта с номером {profile['site_id']}")

    site_id = int(site['id'])

    try:
        scenario = await rhapsody_api_scenario_find(site_id, spec['scenario'])
    except RhapsodyError as e:
        raise _PeopleFailure(str(e))

    if not scenario:
        raise _PeopleFailure(f"у сайта нет сценария «{spec['scenario']}» — "
                             f'заведите его в RhapsodyAi на вкладке «Сценарии»')

    # Логин анкеты передаём мы, пароль — переменная сайта у соседа (`girl_password`):
    # у агентства он общий на все анкеты, а импортированные анкеты своего пароля и
    # не имеют — панель его не показывает.
    #
    # `keep_session=False`: вкладка нужна на один прогон, и держать её незачем —
    # она стоит ~143 МБ в пуле, общем с соседом.
    # Общей дверью (`scenario_run`): она пишет прогон в журнал прогонов и в
    # журнал самой анкеты — список снимается под ней, и след должен быть у неё.
    try:
        run = await scenario_run(
            scenario, site_id, int(profile['id']), '',
            {**spec['variables'], 'profile_login': str(profile['login'])}, {},
            keep_session=False)
    except RhapsodyError as e:
        # «Нет такого сценария» у соседа — повод забыть его номер: сценарий
        # переименовали или удалили, а мы держим номер до конца выдержки и стучимся
        # по нему каждый раз. Прочие отказы номера не порочат.
        if ' → 404' in str(e):
            rhapsody_api_scenario_forget(site_id, spec['scenario'])
        raise _PeopleFailure(str(e))

    if str(run.get('status')) == 'error':
        raise _PeopleFailure(f"сценарий встал на шаге {run.get('step_no')}: {run.get('error')}")

    return people_rows(run.get('extract') or {}, spec['field'])


def _answer(snapshot: dict | None, cached: bool, error: str, refreshing: bool = False,
            site_id: int = 0, kind: str = '', next_in: int = -1) -> dict:
    """Ответ ручки из снимка. Нет снимка — пустой список и возраст `-1`.

    `-1` вместо нуля: ноль значит «снят только что», и показать его там, где
    снимка нет вовсе, значило бы соврать свежестью.

    `refreshing` — «прямо сейчас снимаем новый»: страница по нему знает, что стоит
    вернуться за результатом, и показывает, что список обновляется.

    `next_in` — через сколько секунд лента сама пойдёт на сайт по своему сроку;
    `-1` — расписания у этого списка нет (страница по такому таймер не показывает).
    Считает тот же срок, по которому круг ленты решает «пора» (`people_snap_due`),
    — вторая цифра на тот же вопрос разъехалась бы с кругом на первой правке.
    """
    if not snapshot:
        return {'result': {'people': [], 'cached': False, 'age_sec': -1,
                           'taken_at': '', 'refreshing': refreshing, 'error': error,
                           'next_in_sec': next_in}}

    # Возраст меряется календарными часами, а не монотонными: снимок переживает
    # перезапуск процесса, а монотонные часы после него начинаются заново — и
    # недельный снимок объявили бы свежим.
    return {'result': {'people': _online_now(snapshot['people'], site_id, kind),
                       'cached': cached,
                       'age_sec': max(0, int(time.time() - snapshot['at'])),
                       'taken_at': snapshot['when'],
                       'refreshing': refreshing,
                       'error': error,
                       'next_in_sec': next_in}}


def _online_now(people: list, site_id: int, kind: str) -> list:
    """Проставляет «в сети» по ленте сайта, а не по тому, что сказал список.

    ⚠⚠ **Список избранных врал про онлайн, и врал долго.** Его снимают раз в
    несколько часов (`favorites_keep`) и держат в кэше; признак `online` в нём —
    это «был ли он в сети **в момент съёмки**». Человек смотрел на виджет «Мои
    фавориты», видел серую точку у собеседника, который в это же время горел
    зелёным в ленте «Все онлайн», — и оба списка были по-своему правы.

    Ответ на «кто в сети прямо сейчас» в панели один — снимок ленты
    (`online.py`): по нему решает отправка, по нему же светятся точки в
    диалогах. Здесь он и берётся.

    ## ⚠⚠⚠ Лента «Все онлайн» горит **вся**, и признака списка не спрашивает

    Попасть в неё — значит быть в сети: сайт отдаёт её как ответ на вопрос «кто
    сейчас онлайн», и второго условия у принадлежности нет. Прежде лента
    возвращалась отсюда нетронутой, и точка зависела от поля `online` **в самой
    записи** — а его присылает не всякий сайт: на проде 01.11.2026 у Step2Love
    поле пустовало у **всех 67** человек ленты, и она стояла целиком серой, тогда
    как у Ladadate горели все 183. Один и тот же вопрос получал два разных
    ответа в зависимости от того, что положил в запись чужой разбор.

    ⚠ Возраст снимка здесь не спрашивается, и это не недосмотр: ленту показывают
    **вместе с её временем** («кеш 1 мин назад»), человек видит, насколько она
    свежа, и гасить точки у снимка, который сам же подписан минутой, значило бы
    спорить с подписью рядом.

    ## ⚠⚠ Прочим спискам порог нужен, но **показной**, а не отправочный

    Гости и избранные сверяются со снимком ленты, и сверка идёт по
    `online_show`, а не по `online_check`: у первого порог 15 минут, у второго 5.
    Пять минут — это «слать ли письмо прямо сейчас», решение с последствием; а
    «горит ли точка» — сведение к размышлению. Лента же обновляется по настройке
    сайта (`online_check_every`, на проде десять минут), и с пятиминутным порогом
    совпадение гасло **чаще, чем светилось**: тот же человек горел в «Онлайн» и
    был серым в «Гостях» через ряд на той же странице.

    ⚠ **«Не знаем» — не повод гасить точку.** Ленты может не быть вовсе (её ещё не
    снимали) или она протухла; тогда оставляем то, что сказал список — соврать
    «офлайн» там, где мы просто не смотрели, хуже устаревшей правды.
    """
    site_id = int(site_id or 0)
    if not site_id or not people:
        return people

    # Лента сама себе ответ: принадлежность ей и означает «в сети».
    if kind == 'online':
        return [{**dict(one), 'online': True} for one in people]

    from src.dating.online import online_show

    out = []
    for one in people:
        row = dict(one)
        state = online_show(site_id, str(row.get('uid') or ''))
        if state.get('known'):
            row['online'] = bool(state.get('online'))
        out.append(row)

    return out


async def _list(kind: str, fresh: bool, profile: dict, key: str, log_id: int,
                cached: dict | None = None, hold: str = '',
                scheduled: bool = False) -> dict:
    """Общее тело обоих списков: кэш, фоновое обновление, запись в журнал.

    Args:
        kind: вид списка.
        fresh: обходить выдержку (но не жёсткий пол).
        profile: под какой анкетой заходить на сайт.
        key: ключ снимка в Redis — по анкете или по сайту.
        log_id: чей журнал ведём. Ноль — списка по сайту: он не про одну анкету, и
            писать его в журнал случайно выбранной было бы враньём. След прогона
            при этом остаётся в журнале прогонов (`scenario.py`).
        cached: уже прочитанный снимок, если вызывающий его читал.
        hold: почему на сайт сейчас не идём (`_hold_why`). Непусто — отдаём
            прежний снимок с этой причиной и обновления **не заводим**.
        scheduled: есть ли у этого снимка круг, который обновит его сам. Таймер
            «через сколько зайдём сами» честно только у таких; у прочего его нет
            и в ответе (`-1`), иначе страница обещала бы срок, которого никто не
            держит.
    """
    site_id = int(profile.get('site_id') or 0)
    keep = await _keep_sec(kind, site_id)
    floor = await _floor_sec(site_id)
    # Выдержку читаем один раз на вызов и передаём дальше: она уходит и в проверку
    # снимка, и в сторож фоновых попыток, а два чтения настройки на один запрос —
    # два обращения в базу за одним и тем же числом.
    fresh_sec = await _fresh_sec(kind, site_id)

    cached = cached if cached is not None else people_cache_get(key)

    # ⚠ **Срок проверяем при показе, а не только сроком Redis.** Снимок мог лечь с
    # прежним, длинным сроком, а настройку после этого укоротили: Redis о правке не
    # знает и додержит его до своего конца. Показать в таком случае старое значило
    # бы не выполнить то, о чём попросили настройкой.
    #
    # Ключ заодно убираем: место в Redis держать незачем, а следующий заход и так
    # начнёт со чистого листа.
    if cached and time.time() - cached['at'] >= keep:
        people_cache_drop(key)
        cached = None

    # Свежий снимок отдаём не спрашивая сайт — ради этого кэш и существует. Кнопка
    # «обновить» (`fresh`) выдержку обходит, но пол — нет: он про предел самого
    # сайта, а не про то, чего хочет страница.
    if cached and time.time() - cached['at'] < (floor if fresh else fresh_sec):
        # Таймер ставим и здесь, хотя у scheduled-видов ручка обычно отдаёт
        # свежий снимок сама, не доходя до этой строки: сюда она доходит, только
        # если фоновый прогон успел переписать кэш между двумя чтениями.
        return _answer(cached, cached=True, error='', site_id=site_id, kind=kind,
                       next_in=(max(0, fresh_sec - int(time.time() - cached['at']))
                                if scheduled else -1))

    # ⚠⚠ **Анкете не в сети список не снимаем.** Снимок берётся **под ней**: для
    # сайта это вход, а вход под спящей учёткой — лишний поход наружу, который в
    # плохой день кормит счётчик неудачных входов и стоит блокировки адреса всей
    # установке. Отдаём прежний снимок с причиной: он честнее пустоты, и человек
    # видит, почему список не обновился.
    #
    # ⚠ Кнопка «обновить» этого **не обходит** — в отличие от выдержки. Выдержка
    # про нашу бережливость, а здесь про цену для сайта, и щелчок её не отменяет.
    if hold:
        return _answer(cached, cached=bool(cached), error=hold,
                       site_id=site_id, kind=kind)

    # ⚠ **Ручка не ждёт прогона. Никогда.**
    #
    # Прогон — это вход на сайт под анкетой, сорок секунд живого браузера, а с
    # очередью и минуты. Ждать его в запросе значит держать страницу пустой всё это
    # время: белое окно вместо списка, который либо уже есть, либо появится сам.
    #
    # Поэтому: есть снимок — отдаём его, нет — отдаём пустой, и в обоих случаях
    # заводим обновление в фоне. Страница по `refreshing` знает, что стоит вернуться
    # за результатом, и показывает «снимаю…» вместо «пусто».
    #
    # `error` — чем кончилась прошлая попытка: молча показывать старое хуже всего,
    # человек смотрит на список и не знает, что новый не снимается.
    refreshing = _refresh_start(profile, kind, key, log_id, fresh, fresh_sec, floor)

    # ⚠ **Таймер нужен и здесь, а не только на свежей дороге.** Именно на этой
    # дороге человек сидит дольше всего: круг заводит, сайт список не даёт, и без
    # счётчика остаётся «кеш · не обновилось» — ни срока, ни признака, что это
    # кончится. Считаем от попытки — тем же штампом, каким `_refresh_start` меряет
    # свою выдержку: две цифры на вопрос «когда следующая попытка» сошлись бы
    # только в удачный день, а разъезжаются молча. По штампу попытки, а не по
    # возрасту снимка: при неудачах снимок стареет бесконечно и счётчик весь этот
    # срок врал бы «скоро», хотя сторож держит заход до конца выдержки.
    next_in = (max(0, fresh_sec - int(time.time() - _attempt_at(key)))
               if scheduled and cached else -1)

    return _answer(cached, cached=bool(cached), error=_error_get(key),
                   refreshing=refreshing, site_id=site_id, kind=kind,
                   next_in=next_in)


def _guests_refresh_start(site_id: int) -> None:
    """Заводит фоновый съём гостей — тот, что просит кнопка «обновить».

    ⚠ Один сайт не снимается дважды: задача жива — второй клик ничего нового
    не заводит. Два параллельных прогона одних и тех же анкет — это два входа
    на сайт под одной учёткой подряд, а лимит входов сайт считает по IP, не
    разбирая, кто стучится.
    """
    key = int(site_id)
    task = _guests_refreshing.get(key)

    if task and not task.done():
        return

    async def _run() -> None:
        try:
            got = await guests_site_sweep(key, due_only=False, cap=0)
            why = str(got.get('error') or '')
            if why:
                _guests_refresh_error[key] = why
            else:
                _guests_refresh_error.pop(key, None)
        except Exception as e:
            _guests_refresh_error[key] = str(e) or type(e).__name__
            logger_info(f'[dating] гости сайта #{key} не обновились: {e}')

    _guests_refreshing[key] = asyncio.create_task(_run())


def _guests_age(taken_at: str) -> int:
    """Возраст ленты в секундах — с момента, когда мы записали последний визит.

    ⚠ Меряем по **нашему** времени записи, а не по дате визита: дата отвечает
    «когда он заходил» (и то словами со страницы, а то и пустотой), возраст —
    «когда мы это узнали». Сместить одно другим значило бы доложить «лента
    обновлялась вчера» там, где сегодня сняли анкету с вчерашним гостем.

    `-1` — ленты нет вовсе; ноль был бы враньём свежестью (см. `_answer`).
    """
    if not taken_at:
        return -1

    try:
        when = datetime.strptime(taken_at, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return -1

    return max(0, int((datetime_utc_now() - when).total_seconds()))
