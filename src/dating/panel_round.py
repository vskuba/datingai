"""Круг админ-панели: сессия агентства держится живой круглые сутки.

Раз в `PANEL_ROUND_TICK_SEC` обходит сайты с заданным адресом панели
(`admin_url`) и у тех, чей срок вышел, спрашивает панель одним GET по сохранённым
cookie. Не признала — заходит сценарием и спрашивает снова.

## ⚠ Расписания здесь нет, и это не упущение

Прочие круги спят по сменам сайта: письма и инвайты уходят живым людям, и слать их
ночью незачем. Панель — наша собственная страница агентства, и вопрос к ней один:
жива ли сессия. Она должна быть жива **всегда** — в том числе в три часа ночи,
когда придёт круг импорта переписки.

## ⚠ Когда ходили — помним в Redis

Смена держателя перезапускается (свой срок, деплой, перезапуск воркера), и память
процесса сбрасывалась бы вместе с ней: после каждого перезапуска круг спрашивал бы
все панели заново. Тот же приём, что у забора писем и звёздочек.

## ⚠ Сайты обходятся по одному

Проверка дешева, а вот вход — вкладка Chromium у соседа. Две панели, у которых
сессия истекла разом, дали бы два одновременных прогона; у соседа они всё равно
встанут в очередь (`rhapsody_api_scenario_run` держит замок), но уже после того,
как мы обещали себе параллельность.
"""

from datetime_.datetime_ import datetime_day_minutes
from logging_.logging_ import logger_info

from src.dating.feed import feed_write
from src.dating.round import (round_slot_due,
                            round_slot_mark)
from src.dating.panel_presence import (panel_presence_every, panel_presence_keep,
                                       panel_presence_on)
from src.dating.panel import (panel_every, panel_keep,
                                     panel_sites)

# Как часто круг просыпается. ⚠ Не частота проверки: её задаёт `admin_every`, а
# минута — мельчайший из его вариантов.
PANEL_ROUND_TICK_SEC = 60

# Отметка «эту панель только что спрашивали». В Redis — переживает смену держателя.
PANEL_ROUND_KEY = 'dating:panel:round:{id}'

# Отметка «всем девушкам этого сайта только что продлили „в сети“».
PANEL_ROUND_ONLINE_KEY = 'dating:panel:online:{id}'


async def panel_round_run(offset_hours: int = 0) -> dict:
    """Один круг: спросить панели, чей срок вышел, и сверить присутствие.

    Args:
        offset_hours: часовое смещение панели (настройка `timezone`): смены
            заданы местным временем, а сверка присутствия решает по ним.

    Returns:
        dict: `sites` — сколько панелей спросили, `online` — сколько живы,
        `logged_in` — сколько пришлось заводить входом сценарием, `kept` —
        скольким анкетам сверка переключила статус в панели.
    """
    ran = online = logged = kept = 0
    minutes = datetime_day_minutes(offset_hours)

    for site_id in await panel_sites():
        # ⚠⚠ Сверка присутствия — **каждый тик**, а не по сроку `admin_every`:
        # это heartbeat девушек сайта, у которого «в сети» держит кнопка панели
        # (`panel_presence.py`). Один POST на сайт в минуту; панель гасит девушку
        # за бездействие оператора, и пять минут тишины были бы пятью минутами
        # вне сети посреди смены. Идёт до проверки сессии и не ждёт её: протухла
        # — POST ответит отказом, и сверка промолчит до входа.
        if await panel_presence_on(site_id):
            every = await panel_presence_every(site_id)
            refresh = bool(every) and round_slot_due(
                PANEL_ROUND_ONLINE_KEY, site_id, 'продления «в сети»', every=every)
            if refresh:
                round_slot_mark(PANEL_ROUND_ONLINE_KEY, site_id, every,
                                'продления «в сети»')

            kept_now = await panel_presence_keep(
                site_id, minutes, refresh=refresh, operator=bool(every))
            kept += kept_now['on'] + kept_now['off']
            if kept_now['error']:
                logger_info(f"[dating] сверка присутствия сайта #{site_id}: "
                            f"{kept_now['error']}")

        # ⚠ Сбой — молчим: лишний заход может кончиться вкладкой Chromium.
        if not round_slot_due(PANEL_ROUND_KEY, site_id, 'панели',
                              every=await panel_every(site_id)):
            continue

        # ⚠ Отметку ставим **до** захода: вход сценарием идёт десятками секунд, и
        # следующий тик завёл бы второй, пока идёт первый.
        round_slot_mark(PANEL_ROUND_KEY, site_id, await panel_every(site_id),
                        'панели')

        ran += 1
        answer = await panel_keep(site_id)

        if answer.get('logged_in'):
            logged += 1
            # ⚠ В ленту пишем **вход**, а не каждую проверку: проверка идёт раз в
            # пять минут и отвечает «всё по-прежнему», а вход — это событие, после
            # которого стоит посмотреть, не было ли перед ним отказов.
            feed_write(site_id, 'panel', 'Сессия админ-панели поднята заново')

        if answer.get('status') == 'online':
            online += 1
        else:
            feed_write(site_id, 'warn',
                              f"Админ-панель: {answer.get('error') or answer.get('status')}")
            logger_info(f"[dating] панель сайта #{site_id}: {answer.get('status')} "
                        f"— {answer.get('error')}")

    return {'sites': ran, 'online': online, 'logged_in': logged, 'kept': kept}


# ── Приватное ────────────────────────────────────────────────────────────────

