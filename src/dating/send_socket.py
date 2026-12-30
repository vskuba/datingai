"""Отправка реплики кадром в чат-сокет — так шлёт сама страница сайта.

**Как выглядят кадры и что считать доставкой — знает драйвер сайта**
(`src/dating/site/`). Здесь остаётся порядок разговора: дождаться приветствия,
открыть диалог, послать, дождаться ответа. Порядок один на все сайты, а имена
методов и форма кадра — свои у каждого.
"""

import asyncio
import json
import time

import websockets

from http_.http_proxy import http_proxy_ws_url
from logging_.logging_ import logger_info

from src.dating.presence import DATING_PRESENCE_TIMEOUT
from src.dating.proxy import proxy_url
from src.dating.send_way import (DatingSendLine, DatingSendWay, send_way_fail)

# Сколько ждать ответного кадра после отправки. Сайт отвечает за доли секунды,
# а молчание — обычное дело: подтверждения шлют не все.
SEND_ACK_SEC = 6.0

# Сколько ждать приветствия. Оно приходит за доли секунды; дольше ждать значит,
# что соединение не поднялось.
SEND_HELLO_SEC = 15.0

# Пауза между кадрами прелюдии: страница шлёт их не залпом, и сервер успевает
# обработать каждый.
SEND_BEFORE_PAUSE = 0.4


class DatingSendSocket(DatingSendWay):
    """Вебсокет чата сайта."""

    name = 'ws'
    method = 'WS'

    def where(self, profile: dict, send: dict) -> str:
        # Адрес сокета без параметров: в строке у некоторых сайтов едет токен
        # сессии, а журнал читают глазами и копируют в переписку.
        return str(profile.get('ws_url') or '').split('?')[0]

    async def run(self, line: DatingSendLine) -> dict:
        return await send_socket_run(line.profile, line.site, line.to_uid, line.text,
                              line.message_uid)


async def send_socket_run(profile: dict, site, to_uid: str, text: str, message_uid: str) -> dict:
    """Кадр в чат-сокет — так шлёт сама страница сайта.

    Порядок разговора здесь, форма кадров — у драйвера сайта (`site`).

    ⚠ **В журнал запросов пишется весь разговор целиком, одной строкой.** Сокет —
    не запрос: открылся, поздоровался, отдал кадр, дождался подтверждения. Строка
    на каждый кадр отвечала бы на вопрос, которого никто не задаёт, а строка на
    отправку отвечает на тот, который задают всегда: ушло ли сообщение и за
    сколько.
    """
    # ⚠⚠ **Наружу не пошли — строки в журнале нет.** Адрес сокета не снят: до
    # сайта мы не дотянулись ни разу, и запись об этом означала бы, что журнал
    # запросов врёт о походе, которого не было. Такую беду показывает журнал
    # анкеты — она про неё, а не про сайт.
    url = str(profile.get('ws_url') or '').strip()
    if not url:
        return send_way_fail('адрес чат-сокета не снят: сначала «Залогиниться»')

    return await _socket_talk(profile, site, to_uid, text, message_uid)


async def _socket_talk(profile: dict, site, to_uid: str, text: str,
                       message_uid: str) -> dict:
    """Сам разговор по сокету. Вынесен, чтобы исход писался в журнал одним местом.

    Адрес сокета проверен вызывающим: без него сюда не заходят вовсе.
    """
    url = str(profile.get('ws_url') or '').strip()
    frame = site.send_frame(to_uid, text, message_uid)

    try:
        # ⚠ **Сокет идёт тем же выходом, что и вход.** Сайт считает учётки по
        # внешнему адресу, и сокет с другого IP для него — вторая учётка на ту же
        # анкету. `proxy=None` (выхода нет) значит прямой выход: разбираться, можно
        # ли так, — дело вызывающего, здесь мы лишь не подменяем адрес молча.
        async with websockets.connect(url, open_timeout=DATING_PRESENCE_TIMEOUT,
                                      proxy=http_proxy_ws_url(await proxy_url(profile)) or None,
                                      subprotocols=[site.subprotocol()]) as socket:
            # Сначала дожидаемся приветствия сервера. До него он присланное молча
            # игнорирует — без ошибки, без отказа, просто в никуда. Именно так
            # уходили все наши сообщения: сайт принимал кадр, показывал его в
            # переписке отправителя, а адресату не доставлял ничего.
            if not await _hello_wait(socket, site):
                return send_way_fail('чат не поздоровался: сообщение слать некуда')

            await _open_dialog(socket, to_uid, site)
            await socket.send(json.dumps(frame, ensure_ascii=False))
            answer = await _ack_wait(socket, site, message_uid)
    except Exception as e:
        return send_way_fail(f'{type(e).__name__}: {e}')

    # Что означает ответ — решает драйвер: у каждого сайта свои метки отказа,
    # свой признак «нет в чате» и своё подтверждение доставки.
    read = site.ack_read(answer, message_uid)

    return {**read, 'response': answer, 'message_uid': message_uid}


async def _open_dialog(socket, to_uid: str, site) -> None:
    """Повторяет то, что страница делает перед отправкой.

    Снято с живых страниц: сайт может принять кадр сообщения и не доставить его
    никому, если перед этим не открыть диалог. Какими кадрами это делается и куда
    в каждом кладётся номер собеседника — знает драйвер сайта.

    Пауза между кадрами здесь, а не у драйвера: она про то, как мы себя ведём —
    страница шлёт их не залпом, и сервер успевает обработать каждый.
    """
    for frame in site.prelude_frames(to_uid):
        try:
            await socket.send(json.dumps(frame))
            await asyncio.sleep(SEND_BEFORE_PAUSE)
        except Exception as e:
            logger_info(f"[dating] подготовка «{frame.get('method')}» не ушла: {e}")
            return


async def _hello_wait(socket, site) -> bool:
    """Ждёт приветствие сервера — до него отправлять бесполезно.

    Сервер здоровается и только после этого начинает слушать клиента; ровно так
    же ведёт себя страница сайта. Чем именно он здоровается, знает драйвер.
    """
    deadline = time.monotonic() + SEND_HELLO_SEC

    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(socket.recv(), timeout=deadline - time.monotonic())
        except Exception:
            return False

        if site.is_hello(raw):
            return True

    return False


async def _ack_wait(socket, site, message_uid: str) -> str:
    """Ждёт ответный кадр про наше сообщение. Молчание — не ошибка.

    Кадры чата идут потоком: входящие сообщения, статусы камер, пинги. Наш —
    тот, где встретился номер отправленного сообщения либо имя метода ответа,
    если сайт его называет. Всё остальное пропускаем, а не считаем ответом.
    """
    method = site.ack_method()
    mark = site.ack_ok_mark()
    deadline = time.monotonic() + SEND_ACK_SEC
    seen = []

    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(socket.recv(), timeout=deadline - time.monotonic())
        except asyncio.TimeoutError:
            break
        except Exception:
            break

        answer = raw if isinstance(raw, str) else str(raw)
        if message_uid not in answer and not (method and f'"{method}"' in answer):
            continue

        seen.append(answer[:300])
        # На принятое сообщение сервер отвечает двумя кадрами: сначала эхо
        # клиенту, потом собственное подтверждение. Ждём именно второе — на
        # первом останавливаться значит принять эхо за доставку.
        if mark in answer:
            break

    return ' | '.join(seen)
