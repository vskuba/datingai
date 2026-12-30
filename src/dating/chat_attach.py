"""Вложения живого чата: номер снимка из журнала панели → ссылка на файл.

⚠⚠ Журнал панели Step2Love называет присланный снимок **номером** («ID:5429332»), самого
файла на странице нет. Агент видел «[photo]» и отвечал «I can't see it here» человеку,
который за отправку заплатил (Kerry → Yana, 30.12.2026). Ссылку знает сокет чата: кадр
авторизации несёт живые чаты с сообщениями, и у сообщения со снимком лежит `attachInfo`
под тем же номером.

⚠ Только **живой** чат: закрылся — сообщений в кадре нет, и ссылку взять негде. Поэтому
спрашиваем в тот же заход, что привёз реплику, и только о свежих. Не вышло — реплика
ложится с «[photo]», как прежде: молчание сокета разговор не держит.

⚠ Файл открывается без сессии — дальше его описывает и показывает общая дорога снимков
чата (`message.media`, `message_vision.py`).
"""

import time

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from src.dating.chat_socket import chat_socket_open
from src.dating.proxy import proxy_url
from src.dating.site_presence import site_presence

# Сколько помним ответ о вложении. Забор ходит раз в несколько секунд и всякий раз
# приносит весь разговор: без памяти каждый заход открывал бы соединение ради снимка,
# который уже лежит в базе.
CHAT_ATTACH_KEEP_SEC = 3600

# Сколько раз спрашиваем о снимке, которого в кадре не нашлось: чат мог закрыться, и
# тогда он не появится никогда.
CHAT_ATTACH_TRIES = 2

# (сайт, номер вложения) → {'media', 'tries', 'at'}
_KNOWN: dict = {}


async def chat_attach_media(site_id: int, girl_uid: str, numbers: list[str]) -> dict:
    """Ссылки на вложения чата этой анкеты.

    Args:
        site_id: сайт.
        girl_uid: номер анкеты на сайте — под ней открывается соединение.
        numbers: номера вложений из журнала панели.

    Returns:
        dict: номер → `{'src', 'thumb'}`. Чего не нашлось, того в ответе нет.

    ⚠ **Ничего не бросает**: зовёт забор переписки, и упасть из-за снимка он не вправе.
    """
    now = time.monotonic()
    for key in [k for k, v in _KNOWN.items() if now - v['at'] > CHAT_ATTACH_KEEP_SEC]:
        del _KNOWN[key]

    known = {n: _KNOWN.get((int(site_id), str(n))) or {} for n in numbers}
    asked = [n for n, one in known.items()
             if not one.get('media') and int(one.get('tries') or 0) < CHAT_ATTACH_TRIES]

    if asked:
        try:
            fresh = await _ask(int(site_id), str(girl_uid))
        except Exception as e:
            fresh = {}
            logger_info(f'[dating] вложения чата анкеты {girl_uid} не узнались: {e}')

        for number in asked:
            known[number] = {'media': fresh.get(str(number)) or {}, 'at': now,
                             'tries': int(known[number].get('tries') or 0) + 1}
            _KNOWN[(int(site_id), str(number))] = known[number]

    return {n: one['media'] for n, one in known.items() if one.get('media')}


def chat_attach_links(frames: list, host: str) -> dict:
    """Снимки из кадров открытия: номер вложения → `{'src', 'thumb'}`.

    ⚠ Обходим кадр целиком, а не по пути `chatObjectList[…].messageList`: списки у сайта
    бывают и массивом, и объектом по номерам, а примета одна — непустой `attachInfo`.

    ⚠ Видео пропускаем: описывать и показывать картинкой его нечем.
    """
    found, stack = {}, list(frames or [])

    while stack:
        one = stack.pop()
        if isinstance(one, list):
            stack.extend(one)
            continue
        if not isinstance(one, dict):
            continue

        info = one.get('attachInfo')
        if isinstance(info, dict) and info.get('upload_path') and not info.get('video'):
            src = str(info['upload_path'])
            found[str(info.get('ID') or one.get('attachID'))] = {
                'src': _full(host, src),
                'thumb': _full(host, str(info.get('thumb_photo') or src))}

        stack.extend(v for v in one.values() if isinstance(v, (dict, list)))

    return found


def _full(host: str, path: str) -> str:
    return host + path if path.startswith('/') else path


async def _ask(site_id: int, girl_uid: str) -> dict:
    """Открывает соединение чата под анкетой и собирает её вложения."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT * FROM profile WHERE site_id = %s AND profile_id = %s LIMIT 1',
                         (site_id, girl_uid))
        profile = await db.fetchone()

    presence = await site_presence(site_id) if profile else {}
    send = presence.get('send') or {}
    base = str(send.get('base') or '').rstrip('/')
    if not base:
        return {}

    opened = await chat_socket_open(dict(profile), presence, send, base,
                                    await proxy_url(dict(profile)))

    return chat_attach_links(opened['frames'], str(presence.get('base') or '').rstrip('/'))
