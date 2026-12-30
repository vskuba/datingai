"""Звезда избранного у Step2Love — ручкой его же страницы чата."""

import json
from src.dating.chat_socket import chat_socket_hello, chat_socket_open
from src.dating.site_session import site_session_post

from src.dating.site.site_favorite import DatingSiteFavorite


# Путь ручки и команды — словами самого сайта (`chat_v4.min.js`, щелчок по
# `.icon-favorite`). Это не настройка: их задаёт движок сайта, а не владелец.
SITE_FAVORITE_PATH = '/ajax.php?com=ajax'

SITE_FAVORITE_ADD = 'add_favorites'

SITE_FAVORITE_DEL = 'del_favorites'

# ⚠⚠⚠ Без него отказ приезжает под кодом `200` — см. шапку файла.
SITE_FAVORITE_HEADERS = {'X-Requested-With': 'XMLHttpRequest'}

# Где в кадре авторизации лежит список избранных анкеты.
SITE_FAVORITE_LIST = 'favoriteList'

# Что сайт отвечает, когда сделал.
SITE_FAVORITE_OK = 'OK'


class DatingSiteFavoriteStep2Love(DatingSiteFavorite):
    """Step2Love: звезда ручкой, список — из кадра авторизации сокета."""

    name = 'step2love'

    def by_handle(self) -> bool:
        return True

    async def add(self, profile: dict, uid: str) -> dict:
        """Зажигает звезду на его анкете.

        Returns:
            dict: `ok` и `error` словами. ⚠ Ничего не бросает: зовёт круг,
            обходящий анкеты сайта, и исключение унесло бы остальных.
        """
        return await self._cmd(profile, uid, SITE_FAVORITE_ADD)

    async def forget(self, profile: dict, uid: str) -> dict:
        """Гасит звезду на его анкете."""
        return await self._cmd(profile, uid, SITE_FAVORITE_DEL)

    async def uids(self, profile: dict) -> set:
        """Номера тех, кто у неё в избранных.

        ⚠⚠ Берётся **из кадра авторизации** сокета, а не отдельным запросом:
        список приезжает тем же открытием соединения, которым идут отправка и
        приём приглашений, и лишнего похода на сайт не стоит.

        Raises:
            ChatSocketError: соединение не открылось (нет входа, сайт молчит).
                ⚠⚠ Бросаем намеренно: «список не пришёл» и «избранных нет» —
                разные ответы, и спутать их значит погасить всех живых при
                первом же моргании сайта (`favorite.py`, сверка).
        """
        send = self.presence.get('send') or {}
        base = str(send.get('base') or '').rstrip('/')

        opened = await chat_socket_open(profile, self.presence, send, base,
                                        str(profile.get('proxy_url') or ''))

        got = chat_socket_hello(opened['frames'], SITE_FAVORITE_LIST)

        return {str(one) for one in (got or []) if str(one).strip()}

    async def _cmd(self, profile: dict, uid: str, cmd: str) -> dict:
        """Одна команда звезды: общее у «зажечь» и «погасить» — всё, кроме слова.

        ⚠⚠ Удачу решает **тело ответа**, а не код: отказ «look like not Ajax»
        приезжает под `200`, и проверка по коду сочла бы звезду зажжённой.
        """
        base = str(self.presence.get('base') or '').rstrip('/')
        if not base:
            return {'ok': False, 'error': 'у сайта не задан адрес (presence.base)'}

        try:
            answer = await site_session_post(
                profile, base + SITE_FAVORITE_PATH,
                data={'jsonData': json.dumps({'cmd': cmd, 'userID': int(uid)})},
                headers={**(self.presence.get('headers') or {}),
                         **SITE_FAVORITE_HEADERS})
        except Exception as e:
            return {'ok': False, 'error': str(e)}

        try:
            said = answer.json()
        except Exception:
            said = {}

        # ⚠ Не-объект в ответе — тоже отказ, а не падение: `said.get` на строке
        # бросает `AttributeError`, и заход круга оборвался бы на одной анкете.
        # Поймано сторожем, а не на проде.
        if not isinstance(said, dict):
            said = {}

        if str(said.get('status') or '').upper() == SITE_FAVORITE_OK:
            return {'ok': True, 'error': ''}

        return {'ok': False,
                'error': str(said.get('reason')
                             or f'сайт отказал ({answer.status_code})')}
