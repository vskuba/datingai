"""Драйвер админ-панели Luxee: форма анкеты, присутствие кнопкой и лента «Clients»."""

import html
import json
import re
from src.dating.profile_param import profile_param_frame

from src.dating.site.site_panel import (DatingSitePanel, _bracket_metric)


class DatingSitePanelLuxee(DatingSitePanel):
    """Панель Luxee: `luxee.io/profile/update/{ID}/`, поля `FakeProfileModel[...]`.

    ⚠ Дата рождения приезжает **одним полем** и сразу ISO (`1971-06-08`): тройки
    дней-месяцев-года Ladadate здесь нет, сборка и не нужна. Рост и вес панель
    пишет обеими системами сразу, но не через черточку, а в скобках:
    `5'7.4&quot; (175 cm)`.
    """

    name = 'luxee'

    # ⚠ От корня сайта: корень панели Luxee — `…/profile` (`admin_url`
    # обязан кончаться чертой), и относительный путь ушёл бы этажом ниже.
    path = '/profile/update/{uid}/'

    FIELDS = {
        'FakeProfileModel[birthday]': 'birthday',
        'FakeProfileModel[country_id]': 'country',
        'FakeProfileModel[occupation]': 'occupation',
        'FakeProfileModel[education_level]': 'education',
        'FakeProfileModel[religion]': 'religion',
        'FakeProfileModel[marital_status]': 'marital_state',
        'FakeProfileModel[children]': 'children',
        'FakeProfileModel[body_type]': 'body',
        'FakeProfileModel[height]': 'height',
        'FakeProfileModel[weight]': 'weight',
        'FakeProfileModel[smoke]': 'smoke',
        'FakeProfileModel[drink]': 'drink',
        'FakeProfileModel[interests][]': 'hobby',
    }

    def params(self, form: dict) -> dict:
        """То же, что у базового, плюс рост и вес: метрическое — в скобках."""
        got = form or {}
        values = {our: got.get(theirs, '') for theirs, our in self.FIELDS.items()}

        values['height'] = _bracket_metric(values.get('height'))
        values['weight'] = _bracket_metric(values.get('weight'))

        return profile_param_frame(values)

    # ── Лента «Все онлайн»: раздел Clients ──────────────────────────────────
    #
    # ⚠⚠ У Luxee кабинета под девушкой нет — одна панель агентства на всех, и
    # мужчины, которые сейчас на сайте, видны в ней плитками `/clients/list/`.
    # Сценарий здесь не нужен: страница server-rendered, подкачка «Load more» —
    # тот же адрес с меткой `token`, ответ JSON `{success, html, token}`.
    #
    # ⚠⚠ Берём **только платящих** (`Payed`): бесплатный ответить не может, и
    # реплика ему потрачена впустую. Отбор двойной — фильтром сервера
    # (`purchased=2`, `is_online=10`: замер 16.11.2026 — 103 плитки за шесть
    # GET вместо листания всех) и проверкой ярлыков плитки: проглоти сайт
    # однажды фильтр молча, лента наполнилась бы бесплатными без единой ошибки.

    ONLINE_PATH = '/clients/list/'

    ONLINE_FILTER = {'ClientsFilterForm[is_online]': '10',
                     'ClientsFilterForm[purchased]': '2'}

    def online_params(self, token: str) -> dict:
        """Фильтр формы плюс метка страницы: `0` — первая."""
        return {'token': str(token or '0'), **self.ONLINE_FILTER}

    def online_page(self, raw: str) -> tuple[list[dict], str]:
        """Ответ подкачки — карточками нашего вида и меткой следующей страницы.

        Raises:
            ValueError: ответ не JSON подкачки или `success` ложен. ⚠ Отказ, а
                не пустой список: пустота погасила бы точки «в сети» у всех и
                читалась бы как «никого нет», хотя сломался разбор.
        """
        try:
            page = json.loads(raw)
        except (TypeError, ValueError):
            raise ValueError('панель ответила не JSON подкачки — '
                             'разметка раздела Clients сменилась?')

        if not isinstance(page, dict) or not page.get('success'):
            raise ValueError('панель не отдала страницу клиентов (success ложен)')

        rows = [card for card in map(_luxee_tile, _LUXEE_TILE_RE.split(
            str(page.get('html') or ''))[1:]) if card]

        # ⚠ Метка конца — пустая строка (иногда ноль): так сама страница
        # прячет кнопку «Load more».
        token = str(page.get('token') or '').strip()

        return rows, '' if token in ('', '0') else token

    # ── Присутствие девушки: «Set online» / «Set offline» ──────────────────
    #
    # ⚠⚠ У Luxee «в сети» девушку держит **сама панель**: кнопкой в меню плитки
    # анкеты, а не входом под ней — входить и некуда, кабинета нет. Кнопка —
    # обычный POST формой `profiles[]` + `online` (10 — в сети, 1 — нет), а
    # страница узнаёт статусы POST-ом `online-status` с теми же `profiles[]`.
    # CSRF ручки не спрашивают (замер 16.11.2026).

    PRESENCE_SET_PATH = '/profile/toggle-online/'
    PRESENCE_READ_PATH = '/profile/online-status/'

    PRESENCE_ON, PRESENCE_OFF = '10', '1'

    OPERATOR_SOCKET_PATH = '/notify/socket.io/'
    OPERATOR_TOKEN_PATH = '/notify/token/'

    def operator_token(self, raw: str) -> str:
        """Raises: ValueError: не JSON, отказ или пустой токен."""
        try:
            page = json.loads(raw)
        except (TypeError, ValueError):
            raise ValueError('панель не отдала токен уведомлений — сессия?')

        token = str(page.get('token') or '') if isinstance(page, dict) else ''
        if not token or not page.get('success'):
            raise ValueError('панель отказала в токене уведомлений')

        return token

    def presence_form(self, uids: list[str], online: bool | None = None) -> dict:
        """`profiles[]` всегда; `online` — только у переключения."""
        form = {'profiles[]': [str(uid) for uid in uids]}
        if online is not None:
            form['online'] = self.PRESENCE_ON if online else self.PRESENCE_OFF

        return form

    def presence_answer(self, raw: str) -> dict[str, bool]:
        """Оба ответа к одному виду «номер → в сети».

        Чтение отвечает `{"622348": true}`, переключение — тем же словарём
        внутри `data` и списком `errors` рядом.

        Raises:
            ValueError: не JSON, ошибки панели или пустой ответ. ⚠ Пустота —
                отказ: «никого не переключили» не должно читаться удачей.
        """
        try:
            page = json.loads(raw)
        except (TypeError, ValueError):
            raise ValueError('панель ответила не JSON — сессия или разметка?')

        if not isinstance(page, dict):
            raise ValueError('панель ответила не словарём статусов')

        errors = page.get('errors') or []
        if errors:
            raise ValueError('панель отказала: ' + '; '.join(
                str(one.get('message') if isinstance(one, dict) else one)
                for one in errors))

        got = page['data'] if isinstance(page.get('data'), dict) else page
        statuses = {str(uid): bool(state) for uid, state in got.items()
                    if str(uid).isdigit()}
        if not statuses:
            raise ValueError('панель не вернула ни одного статуса')

        return statuses


# Граница плитки клиента: номер человека — в `data-key`.
_LUXEE_TILE_RE = re.compile(r'<div class="profile-tile-wrap-outside" data-key="')

# Заглушка вместо фотографии: силуэт, общий для всех без снимка.
_LUXEE_BLANK_PHOTO = '/blank/'


def _luxee_tile(chunk: str) -> dict | None:
    """Плитка клиента — карточкой ленты. Не платящий или не в сети — `None`.

    ⚠ Вид карточки тот же, что у API сайта и у сценария (`people_api.py`,
    `people_row_card`): лента одна, источники разные, и разойдись поля —
    страница рисовала бы плитки по-разному в зависимости от дороги.
    """
    from src.dating.people import (PEOPLE_NAME_MAX, PEOPLE_UID_MAX,
                                   people_name_case, people_photo_uid)

    uid = chunk.split('"', 1)[0].strip()
    if not uid.isdigit():
        return None

    status = _luxee_text(chunk, r'class="profile-status[^"]*">([^<]*)<')
    paid = _luxee_text(chunk, r'class="profile-sync[^"]*">([^<]*)<')
    if status.lower() != 'online' or paid.lower() != 'payed':
        return None

    photo = _luxee_text(chunk, r'background-image:\s*url\(&quot;([^&"]*)')
    if _LUXEE_BLANK_PHOTO in photo:
        photo = ''

    age = _luxee_text(chunk, r'<div class="age">\s*(\d+)')

    return {'uid': uid[:PEOPLE_UID_MAX],
            'name': people_name_case(
                _luxee_text(chunk, r'<div class="username">([^<]*)<'))[:PEOPLE_NAME_MAX],
            'age': int(age) if age else 0,
            'photo': photo,
            'photo_uid': people_photo_uid(photo),
            'online': True,
            'is_new': False,
            # Анкеты клиента по адресу у панели нет — только окно по номеру.
            'link': '',
            'city': _luxee_text(chunk, r'<div class="location">([^<]*)<')}


def _luxee_text(chunk: str, pattern: str) -> str:
    """Первая группа совпадения, без сущностей и лишних пробелов."""
    found = re.search(pattern, chunk)

    return ' '.join(html.unescape(found.group(1)).split()) if found else ''
