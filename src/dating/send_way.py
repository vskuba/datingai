"""Способ отправки реплики в чат: общий договор пяти путей (Strategy).

Сайты шлют реплику по-разному: сокетом страницы, HTTP-ручкой, кадром чат-сервера,
сокетом панели агентства, сценарием у соседа. Дверь у всех одна — `send.send_message`:
проверки до отправки и запись после общие, а путь выбирает настройка сайта
(`send_way_registry.py`). Новый путь — наследник `DatingSendWay` в своём файле и строка
в реестре.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DatingSendLine:
    """Одна реплика и всё, что нужно любому пути, чтобы её унести."""

    profile: dict
    # Настройка сайта целиком и её раздел отправки.
    presence: dict
    send: dict
    # Драйвер чата сайта: форма кадров и разбор ответа.
    site: object
    to_uid: str
    text: str
    # Наш ключ реплики — под ним она ляжет в переписку.
    message_uid: str
    # Время повода: путь, который видит диалог, не шлёт поверх ответа её стороны.
    since: object = None
    # Снимок к реплике `{raw, kind}`.
    photo: dict | None = None
    # Можно ли звать приглашением, если разговора ещё нет.
    may_invite: bool = False


class DatingSendWay:
    """Один путь реплики к сайту."""

    name = ''
    # Что записать в `message.source`.
    #
    # ⚠ **Не украшение, а первый вопрос разбора**: сообщение не дошло — смотрят, чем
    # его отправляли. Сокет молчит иначе, чем отказывает ручка, а сценарий падает на
    # шаге вёрстки: три разных места, куда идти смотреть.
    #
    # Раньше здесь стояло `'scenario' if transport == 'scenario' else 'socket'`, и это
    # было верно, пока HTTP-путь никем не был настроен. С переводом LadaDate на
    # `/chat-send` каждое исходящее стало писаться как `socket` — у сайта, у которого
    # сокета нет вовсе, то есть ровно та путаница, от которой столбец и заводился.
    source = 'socket'
    # Видит ли путь диалог перед отправкой. Не видит — «её сторона уже ответила»
    # проверяет база (`send._her_side_newer`).
    sees_dialog = False
    # Глагол строки журнала «Запросы».
    method = 'POST'

    def takes_photo(self, send: dict) -> bool:
        """Умеет ли путь снимок к реплике."""
        return False

    def where(self, profile: dict, send: dict) -> str:
        """Куда ходили — словом для журнала «Запросы»."""
        return str(send.get('path') or '')

    async def run(self, line: DatingSendLine) -> dict:
        """Отнести реплику на сайт. Ничего не бросает, исход — словами.

        Returns:
            dict: `ok`, `error`, `offline`, `response`, `message_uid` — все пять и
            всегда (`send.send_message`).
        """
        raise NotImplementedError


def send_way_fail(error: str, message_uid: str = '', response: str = '') -> dict:
    """Неудача в форме, общей для всех путей."""
    return {'ok': False, 'error': error, 'offline': False,
            'response': response, 'message_uid': message_uid}
