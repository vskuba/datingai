"""«Я здесь» оператора панели: сайт не должен счесть, что за панелью никого нет.

Открытая вкладка панели Luxee держит второй сокет, уведомлений
(`/notify/socket.io`), и шлёт в него событие `online`, пока человек двигает
мышью. Замолчала — сервер через 15 минут объявляет оператора ушедшим: вкладка
показывает «You're inactive… I am online», а девушки агентства гаснут **все
разом**, хотя «Set online» им нажали минуту назад (28.12.2026: 07:08, 09:40,
10:41). Проверено пробой: последнее `online` в 11:34:05, `become_offline` в
11:49:10, через шесть секунд в сети 0 из 11. Продление (`panel_presence_keep`)
от этого не спасает — оно про девушку, а здесь речь об операторе.

    panel_presence_keep ── раз в минуту, если включено `panel_online_on`:
        └─ panel_operator_beat(site) ── токен → сокет → одно `online` → закрыть

⚠ Соединение не держим: срок у сервера — 15 минут, и одного события в минуту
хватает с запасом на пропущенный тик и перезапуск воркера.

⚠ Только пока по расписанию в сети должна быть хоть одна девушка: решает
вызывающий. Ночью сайту незачем видеть оператора за панелью.
"""

import asyncio
import uuid
from urllib.parse import urlsplit

from socketio_.socketio_v2 import SocketIoV2Error, socketio_v2_open

from src.dating.panel import PANEL_URL_SETTING
from src.dating.panel_fetch import DatingPanelFetchError, panel_fetch_html
from src.dating.site_setting import site_setting

# Событие и поля — как у `sendOnline()` страницы (`/js/notify.js`): `2` —
# «вкладка на виду», `duration` — секунды с прошлого удара, у первого ноль.
PANEL_OPERATOR_EVENT = 'online'
PANEL_OPERATOR_TAB_ACTIVE = 2

# Сколько ждём после отправки: закрой мы сокет сразу, сервер мог бы не дочитать.
PANEL_OPERATOR_LINGER_SEC = 1.0


async def panel_operator_beat(site_id: int, driver) -> str:
    """Один раз сказать панели «оператор здесь».

    Args:
        site_id: сайт; сессию его панели держит `panel_round`.
        driver: драйвер панели (`site_panel.py`) — знает, где сокет и токен.

    Returns:
        str: пусто — ушло; иначе причина словами. ⚠ Не бросает: пропущенный удар
        не должен срывать сверку присутствия, рядом с которой он идёт.
    """
    if not driver.OPERATOR_SOCKET_PATH:
        return ''

    host = urlsplit(str(await site_setting(int(site_id), PANEL_URL_SETTING) or ''))
    if not host.netloc:
        return 'у сайта нет адреса панели'
    origin = f'{host.scheme}://{host.netloc}'

    try:
        raw = await panel_fetch_html(int(site_id), driver.OPERATOR_TOKEN_PATH,
                                     headers={'X-Requested-With': 'XMLHttpRequest'})
        token = driver.operator_token(raw)
        async with socketio_v2_open(
                f'wss://{host.netloc}{driver.OPERATOR_SOCKET_PATH}',
                query={'token': token, 'type': 'translator'},
                headers={'Origin': origin}) as sock:
            await sock.emit(PANEL_OPERATOR_EVENT, {
                'url': f'{origin}/profile/', 'tabId': uuid.uuid4().hex,
                'tabStatus': PANEL_OPERATOR_TAB_ACTIVE, 'duration': 0})
            await asyncio.sleep(PANEL_OPERATOR_LINGER_SEC)
    except (DatingPanelFetchError, SocketIoV2Error, ValueError, OSError) as e:
        return str(e)[:200] or type(e).__name__

    return ''
