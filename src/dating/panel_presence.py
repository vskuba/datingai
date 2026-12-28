"""Присутствие девушки кнопкой панели: агентство само включает её «в сети».

У Luxee кабинета под девушкой нет: одна панель агентства на всех, и «в сети»
девушку держит **сама панель** — пунктами «Set online» / «Set offline» в меню
её плитки. Входить под анкетой некуда и незачем; значит, вход по смене у такого
сайта — это нажатие «Set online», а выход — «Set offline».

## Кто нажимает

| Когда | Кто | Что |
|-------|-----|-----|
| смена началась, кнопка «Войти» | `login_run` → `panel_presence_enter` | «Set online» |
| смена кончилась, сняли галочку, выключили анкету | `schedule_round._state_clear` → `panel_presence_leave` | «Set offline» |
| раз в минуту | круг панели → `panel_presence_keep` | сверка с расписанием |

## ⚠⚠ Зачем сверка, если вход и выход нажимают сами

Панель меняет статус и без нас: у неё есть окно «Confirm your activity… I am
online» — бездействие оператора она замечает. А наш выход мог не дойти (сеть,
протухшая сессия): статус у нас погашен, круг расписания к анкете больше не
вернётся, а девушка горит в панели до утра. Сверка — то, что **держит**
расписание правдой с обеих сторон: читает статусы всех анкет сайта одним POST и
переключает расходящихся.

⚠ Сверка трогает **только анкеты с включённым расписанием**: без галочки
анкету ведут руками, и гасить её по часам значило бы отменить ручное решение —
та же граница, что у круга расписания (`schedule_round._rows`).

## ⚠⚠ Продление: «Set online» и тем, кто ещё горит

Панель гасит девушку сама через 15 минут после нажатия, и сверка поднимает её
до минуты спустя: у Luxee это ~90 провалов в сутки у каждой (замер 28.12.2026).
Галочка сайта `panel_online_on` нажимает «Set online» разом всем, кому велит
расписание, раз в `panel_online_every` минут — тот же POST, что у пункта панели
«Set online (All profiles)». ⚠ Срок обязан быть **меньше** пятнадцати минут:
на пятнадцатой девушка уже погасла.

⚠⚠ Та же галочка раз в минуту отмечает **оператора** «я здесь»
(`panel_operator.py`): уснувшая вкладка гасит всех разом, мимо всякого продления.

## ⚠ Своего входа в панель здесь нет

Сессию держит круг панели (`panel_round.py`). Не признала — отказ, а не вход:
два входа наперегонки — тот же довод, что у `panel_fetch`.
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.json_column import json_column_load
from src.dating.log import log_write
from src.dating.panel import PANEL_URL_SETTING
from src.dating.panel_fetch import (DatingPanelFetchError, panel_fetch_post)
from src.dating.panel_operator import panel_operator_beat
from src.dating.schedule import schedule_now
from src.dating.schedule_overtime import schedule_overtime_ids
from src.dating.site.site_registry import site_registry_panel
from src.dating.site_presence import site_presence
from src.dating.site_setting import site_boxes, site_seconds, site_setting


# Ручки присутствия страница зовёт `$.post` — с этим заголовком; без него 403.
PANEL_PRESENCE_HEADERS = {'X-Requested-With': 'XMLHttpRequest',
                          'Accept': 'application/json, text/javascript, */*'}


# Настройки сайта: продлевать ли «в сети» всем разом и раз в сколько минут.
PANEL_ONLINE_ON = 'panel_online_on'
PANEL_ONLINE_EVERY = 'panel_online_every'


class DatingPanelPresenceError(RuntimeError):
    """Панель не переключила или не ответила. Текст годен для журнала анкеты."""


async def panel_presence_on(site_id: int) -> bool:
    """Держит ли этот сайт присутствие кнопкой панели.

    ⚠ Нужны оба условия: драйвер знает ручку **и** у сайта задан адрес панели
    — без адреса нет сессии, и обещать эту дорогу значило бы спрятать прежнюю.
    """
    if not site_id:
        return False

    if not str(await site_setting(int(site_id), PANEL_URL_SETTING) or '').strip():
        return False

    return bool((await _driver(int(site_id))).PRESENCE_SET_PATH)


async def panel_presence_enter(profile: dict) -> None:
    """«Set online» одной анкете; удача — анкета у нас `online`.

    Raises:
        DatingPanelPresenceError: номера нет, панель отказала или статус после
            нажатия не тот.
    """
    await _press(profile, True)
    await _status_set([int(profile['id'])], 'online')


async def panel_presence_leave(profile_id: int) -> None:
    """«Set offline» одной анкете. Не бросает: выход не должен срываться.

    ⚠ Неудачу пишем в журнал анкеты и идём дальше — свою половину выхода
    (`status`, сокет) вызывающий делает всё равно, а недошедшее нажатие
    выправит сверка (`panel_presence_keep`) на следующей минуте.
    """
    profile = await _profile(int(profile_id))
    if not profile or not await panel_presence_on(int(profile['site_id'])):
        return

    try:
        await _press(profile, False)
    except DatingPanelPresenceError as e:
        await log_write(int(profile_id), 'fail',
                        f'Панель: «Set offline» не прошло — {e}; выправит сверка')


async def panel_presence_every(site_id: int) -> int:
    """Раз в сколько секунд продлевать «в сети» всем. Ноль — выключено."""
    if not await site_boxes(int(site_id), PANEL_ONLINE_ON):
        return 0

    return await site_seconds(int(site_id), PANEL_ONLINE_EVERY) * 60


async def panel_presence_keep(site_id: int, minutes: int,
                              refresh: bool = False,
                              operator: bool = False) -> dict:
    """Сверка: статус каждой анкеты в панели — как велит её расписание.

    Args:
        site_id: сайт с присутствием кнопкой панели.
        minutes: минута местных суток — по ней решается «в смене ли».
        refresh: нажать «Set online» и тем, кто уже в сети, — продлить срок,
            по которому панель гасит их сама. Вне смены не включает никого.
        operator: отметить оператора «я здесь» (`panel_operator.py`), если в
            сети должна быть хоть одна: ушедший оператор гасит всех разом.

    Returns:
        dict: `checked` — сколько анкет сверили, `on` / `off` — скольких
        включили и погасили, `error` — чем кончилось, если не вышло.
    """
    rows = [row for row in await _site_profiles(int(site_id)) if row['uid']]
    if not rows:
        return {'checked': 0, 'on': 0, 'off': 0, 'error': ''}

    driver = await _driver(int(site_id))
    try:
        now = await _read(int(site_id), driver, rows)
    except DatingPanelPresenceError as e:
        return {'checked': 0, 'on': 0, 'off': 0, 'error': str(e)}

    # Анкеты, которых панель не знает, выпадают из сверки целиком: переключать
    # их нечем.
    rows = [row for row in rows if row['uid'] in now]

    # ⚠⚠ Сверх смены (`schedule_overtime.py`) девушка остаётся «в сети»: круг
    # расписания держит её ради живого разговора, и сверка не должна гасить её
    # кнопкой панели через минуту.
    held = set(schedule_overtime_ids())
    want = {row['uid']: bool(row['enabled']) and (
                schedule_now(row['schedule'], minutes) or int(row['id']) in held)
            for row in rows}

    if operator and any(want.values()):
        why = await panel_operator_beat(int(site_id), driver)
        if why:
            logger_info(f'[dating] «я здесь» оператора сайта #{site_id} не ушло: {why}')

    done = {True: 0, False: 0}
    final = {row['uid']: bool(now.get(row['uid'])) for row in rows}
    for state in (True, False):
        uids = [uid for uid, wish in want.items()
                if wish is state and now.get(uid) is not state]
        # Продление идёт тем же POST-ом; в счёт и журнал — только переключённые.
        press = [uid for uid, wish in want.items() if wish] \
            if refresh and state else uids
        if not press:
            continue

        try:
            await _ask(int(site_id), driver, driver.PRESENCE_SET_PATH,
                       driver.presence_form(press, state))
        except DatingPanelPresenceError as e:
            logger_info(f'[dating] сверка присутствия сайта #{site_id}: {e}')
            continue

        done[state] = len(uids)
        for row in rows:
            if row['uid'] in uids:
                final[row['uid']] = state
                await log_write(int(row['id']), 'info',
                                'Панель: расписание велит быть в сети — «Set online»'
                                if state else
                                'Панель: вне смены — «Set offline»')

    # Наш статус — по тому, что **теперь** в панели, а не по желаемому: круг
    # расписания смотрит на него и не должен входить в анкету, которую сверка
    # уже включила; а несработавшее нажатие не должно рисовать «в сети».
    await _status_set([int(row['id']) for row in rows if final[row['uid']]], 'online')
    await _status_set([int(row['id']) for row in rows if not final[row['uid']]],
                      'offline')

    return {'checked': len(rows), 'on': done[True], 'off': done[False], 'error': ''}


# ── Приватное ────────────────────────────────────────────────────────────────

async def _driver(site_id: int):
    return site_registry_panel(await site_presence(int(site_id)))


async def _read(site_id: int, driver, rows: list[dict]) -> dict[str, bool]:
    """Статусы анкет одним POST. Чужие — те, кого нет в ответе.

    ⚠ Номер, которого панель не знает, она просто **не возвращает** (замер
    16.11.2026: анкета 622339 есть у нас и нет в панели). Такой анкете —
    строка в журнале: в присутствии по расписанию она не участвует, и молчать
    об этом значило бы держать её «вне сети» без объяснения.
    """
    got = await _ask(site_id, driver, driver.PRESENCE_READ_PATH,
                     driver.presence_form([row['uid'] for row in rows]))

    for row in rows:
        if row['uid'] not in got:
            await log_write(int(row['id']), 'fail',
                            f"Панель не знает анкету {row['uid']}: в присутствии "
                            'по расписанию она не участвует')

    return got


async def _press(profile: dict, online: bool) -> None:
    """Нажимает кнопку одной анкете и сверяет ответ панели."""
    uid = _uid(profile)
    if not uid:
        raise DatingPanelPresenceError('у анкеты нет номера на сайте')

    driver = await _driver(int(profile['site_id']))
    got = await _ask(int(profile['site_id']), driver, driver.PRESENCE_SET_PATH,
                     driver.presence_form([uid], online))

    if uid not in got:
        raise DatingPanelPresenceError(f'панель не знает анкету {uid}')

    if got.get(uid) is not online:
        raise DatingPanelPresenceError(
            f"панель ответила «{'в сети' if got.get(uid) else 'не в сети'}» "
            f"на «{'Set online' if online else 'Set offline'}»")


async def _ask(site_id: int, driver, path: str, form: dict) -> dict:
    """POST ручки присутствия и разбор ответа драйвером.

    ⚠ `files={}` — форма уходит строкой полей, как шлёт её `$.post` страницы:
    пустой словарь файлов многочастную кодировку не включает
    (`panel_fetch_post`).

    ⚠⚠ `X-Requested-With` обязателен: без него обе ручки отвечают
    `403 Forbidden` (поймано первым же заходом на проде 16.11.2026 — все
    двенадцать «Set online» легли отказом).
    """
    try:
        raw = await panel_fetch_post(site_id, path, form, files={},
                                     headers=PANEL_PRESENCE_HEADERS)
        return driver.presence_answer(raw)
    except (DatingPanelFetchError, ValueError) as e:
        raise DatingPanelPresenceError(str(e))


def _uid(profile: dict) -> str:
    """Номер анкеты на сайте: ключ карточки, иначе колонка.

    ⚠ Номер лежит в двух местах сразу (`profile_card.py`), и читают их разные
    места — берём оба, как `profile_panel`.
    """
    card = json_column_load(profile.get('profile')) or {}

    return str(card.get('id') or profile.get('profile_id') or '').strip()


async def _profile(profile_id: int) -> dict:
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id, site_id, profile_id, profile FROM profile'
                         ' WHERE id = %s', (int(profile_id),))
        row = await db.fetchone()

    return dict(row) if row else {}


async def _site_profiles(site_id: int) -> list[dict]:
    """Анкеты сайта под расписанием — их и сверяем (см. заголовок)."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id, site_id, profile_id, profile, enabled, schedule'
                         '  FROM profile WHERE site_id = %s AND schedule_on = 1'
                         ' ORDER BY id', (int(site_id),))
        rows = await db.fetchall() or []

    return [{**dict(row), 'uid': _uid(row)} for row in rows]


async def _status_set(profile_ids: list[int], status: str) -> None:
    """Ставит статус пачке анкет. ⚠ `last_seen_at` — только включённым."""
    if not profile_ids:
        return

    marks = ', '.join(['%s'] * len(profile_ids))
    seen = ', last_seen_at = NOW(), last_error = %s' if status == 'online' else ''
    args = [status] + ([''] if seen else []) + [int(one) for one in profile_ids]

    async with mysql_get_db_async() as db:
        await db.execute(f'UPDATE profile SET status = %s{seen}'
                         f' WHERE id IN ({marks})', tuple(args))
        await db.connection.commit()
