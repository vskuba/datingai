"""Звезда избранного у Luxee — событием сокета панели."""

import asyncio

from src.dating.site.site_favorite import DatingSiteFavorite


# Luxee: значения поля `favorite` у диалога и в `cl_tg_favorite` — константы
# `CHANEL_FAVORITE` / `CHANEL_NOT_FAVORITE` страницы чата панели (`chat.v2.js`).
SITE_FAVORITE_LUXEE_ON = 2

SITE_FAVORITE_LUXEE_OFF = 1


class DatingSiteFavoriteLuxee(DatingSiteFavorite):
    """Luxee: звезда на **диалоге** девушки с мужчиной — событием сокета панели.

    ## ⚠⚠ Сокет, а не сценарий

    В панели Luxee звёздочка стоит в чате агентства: `modelsChat.toggleFavorite`
    шлёт `cl_tg_favorite {ownerUid, identity, status}` в тот же socket.io, которым
    у нас уже идут забор и отправка (`site_socket_luxee.py`). Сценарий у соседа
    входил бы в панель на каждый прогон, а панели считают входы — Step2Love так
    нас и заблокировала 26.11.2026. Сокет работает по сессии, которую держит
    круг панели; новых входов нет (владелец 05.12.2026: «делай через сокет»).

    ## ⚠ Предел — 20 избранных на девушку

    Панель отказывает сверх двадцати («This profile already has 20 users in
    favourites», `FAVOURITES_LIMIT` страницы). Отказ приходит словами в `error`
    и ложится исходом `fail`, как любой отказ сайта.

    `ownerUid` — номер девушки **на сайте** (`profile_id`), `identity` диалога
    находит та же функция, что у отправки (`send_panel_socket_identity`).
    """

    name = 'luxee'

    def by_handle(self) -> bool:
        return True

    async def add(self, profile: dict, uid: str) -> dict:
        """Зажигает звезду диалога с ним. Ничего не бросает — исход словами."""
        return await self._toggle(profile, uid, SITE_FAVORITE_LUXEE_ON)

    async def forget(self, profile: dict, uid: str) -> dict:
        """Гасит звезду диалога с ним."""
        return await self._toggle(profile, uid, SITE_FAVORITE_LUXEE_OFF)

    async def uids(self, profile: dict) -> set:
        """Номера мужчин, чьи диалоги с ней в избранном.

        Raises:
            DatingPanelFetchError: сокет не открылся или не ответил. ⚠⚠ Бросаем
                намеренно: «список не пришёл» и «избранных нет» — разные ответы
                (`favorite.py`, сверка гасит пропавших).
        """
        from src.dating.site.site_socket_luxee import (site_socket_luxee_channels,
                                                       site_socket_luxee_open,
                                                       site_socket_luxee_outer)

        girl = self._girl(profile)
        if not girl:
            raise ValueError('у анкеты нет номера на сайте')

        async with site_socket_luxee_open(int(profile.get('site_id') or 0),
                                          self.presence, girl) as sock:
            outer = await site_socket_luxee_outer(sock, [girl])
            mine = {one for one, inner in outer.items() if inner == str(girl)}
            channels = await site_socket_luxee_channels(sock, girl)

        found = set()
        for channel in channels:
            if str(channel.get('favorite') or '') != str(SITE_FAVORITE_LUXEE_ON):
                continue
            # ⚠ Порядок сторон в номере диалога не гарантирован — множеством,
            # как у отправки (`send_panel_socket._identity`).
            found |= {side for side in str(channel.get('identity') or '').split('_')
                      if side and side not in mine}

        return found

    async def _toggle(self, profile: dict, uid: str, status: int) -> dict:
        """Одна команда звезды. ⚠ Ничего не бросает: зовёт круг по всем анкетам."""
        from src.dating.panel_fetch import DatingPanelFetchError
        from src.dating.send_panel_socket import send_panel_socket_identity
        from src.dating.site.site_socket_luxee import (site_socket_luxee_favorite,
                                                       site_socket_luxee_open)

        girl = self._girl(profile)
        if not girl:
            return {'ok': False, 'error': 'у анкеты нет номера на сайте'}

        try:
            async with site_socket_luxee_open(int(profile.get('site_id') or 0),
                                              self.presence, girl) as sock:
                identity = await send_panel_socket_identity(sock, girl, str(uid))
                if not identity:
                    return {'ok': False,
                            'error': 'диалога с этим собеседником у анкеты нет'}

                await site_socket_luxee_favorite(sock, girl, identity, int(status))
        except asyncio.TimeoutError:
            return {'ok': False,
                    'error': 'панель не подтвердила звезду — возможно, у анкеты уже '
                             '20 избранных (предел панели)'}
        except DatingPanelFetchError as e:
            return {'ok': False, 'error': str(e)}
        except Exception as e:  # noqa: BLE001 — круг не должен падать на одной анкете
            return {'ok': False, 'error': f'сокет чата: {e or type(e).__name__}'}

        return {'ok': True, 'error': ''}

    @staticmethod
    def _girl(profile: dict) -> int:
        """Номер девушки на сайте; нет — ноль."""
        girl = str(profile.get('profile_id') or profile.get('login') or '').strip()

        return int(girl) if girl.isdigit() else 0
