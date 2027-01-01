"""Отправка реплики сокетом чата панели агентства — у сайта без кабинета девушки.

У Luxee под девушкой не входят вовсе: одна панель агентства на всех, и оператор
пишет из её страницы чата — socket.io, событие `cl_m_message`. Этим же путём
шлём и мы (транспорт `panel_socket`, настройка сайта «Чем отправляем
сообщения»): протокол — `site/site_socket_luxee.py`, общий с забором переписки.

## ⚠⚠ Писать можно только в существующий диалог

Диалог — это пара «мужчина + **внешняя** анкета девушки» (`2365098_3161888`),
а внешних у девушки по одной на проект агентства. Номер диалога ищем в её
списке: тот, где участвует этот мужчина, а при нескольких — самый свежий
(разговор идёт там, где он писал последним). Диалога нет — отказ словами и
флагом `no_dialog`: заводить новый от имени девушки ответ не вправе, это
холодное обращение, и до его начала отправку не будет принимать — повторять
такую попытку каждый круг нечем, кроме стука в панель.

## ⚠ «Принято» — это наше сообщение, вернувшееся от сервера

Страница считает реплику ушедшей, когда сервер присылает её обратно событием
`server_m_new` с нашим ключом. Отказ приходит `s_m_error` с кодом и словами —
частый у агентства «сначала Catch Up» (код 485): панель держит отправку, пока у
оператора висят задания. Не дождались ни того ни другого — **неудача**:
ложная удача закрыла бы черновик навсегда, а лишняя попытка упрётся в запрет
повтора (`send._said_already`) — привезённая панелью реплика встанет последней.
"""

import asyncio
from datetime import datetime, timezone

from src.dating.panel_fetch import DatingPanelFetchError
from src.dating.send_way import DatingSendLine, DatingSendWay
from src.dating.site.site_import_luxee import site_import_luxee_line
from src.dating.site.site_socket_luxee import (site_socket_luxee_channels,
                                               site_socket_luxee_open,
                                               site_socket_luxee_outer,
                                               site_socket_luxee_send)
from mysql_.mysql_ import mysql_get_db_async
from logging_.logging_ import logger_info


class DatingSendPanelSocket(DatingSendWay):
    """Сокет чата панели агентства — у сайта без кабинета девушки (Luxee)."""

    name = 'panel_socket'
    sees_dialog = True
    method = 'WS'

    def takes_photo(self, send: dict) -> bool:
        return True

    def where(self, profile: dict, send: dict) -> str:
        return 'сокет чата панели'

    async def run(self, line: DatingSendLine) -> dict:
        return await send_panel_socket_run(line.profile, line.presence, line.to_uid,
                                           line.text, line.message_uid, line.since,
                                           line.photo)


async def send_panel_socket_run(profile: dict, presence: dict, to_uid: str,
                                text: str, message_uid: str, since=None,
                                photo: dict | None = None) -> dict:
    """Шлёт реплику девушки собеседнику сокетом панели. Ответ — пятёрка `send_message`.

    Args:
        profile: строка `profile`; её внутренний номер — `profile_id` (запасной
            путь — `login`: у Luxee это одно и то же число).
        presence: описание сайта — нужен `base`.
        to_uid: номер собеседника на сайте.
        text: что отправляем.
        message_uid: наш ключ сообщения — под ним реплика ляжет в переписку;
            у сервера ключ свой, в форме страницы.
        since: время повода (UTC, `datetime` или `гггг-мм-дд чч:мм:сс`). Есть
            в диалоге реплика её стороны новее — ответ не уходит, в ответе
            `skipped: True` (девушка ответила сама, `site_socket_luxee_send`).
        photo: снимок к реплике `{raw, kind}` — уйдёт одним сообщением с
            текстом. Медиа в диалоге закрыто — ответ `no_media: True`, ничего
            не ушло; в удаче — `media` с адресами снимка.

    ⚠ Ничего не бросает: исход словами, как у прочих транспортов. Диалога нет —
    к словам добавляется флаг `no_dialog`: это не временная неудача, повторять
    попытку до тех пор, пока он сам не откроет диалог, нечем.

    ## ⚠⚠ Быстрая строка не считается «её ответом»

    Наш «привет» из шаблона (`chat_quick.py`) сервер возвращает в том же сокете
    **от лица девушки** — `author.uid` её, а не его. Для проверки `since` это
    выглядило бы репликой её стороны новее повода, и параллельный ответ агента
    отменялся бы собственной вежливостью: быстрый ответ молча съел бы то, ради
    чего не ставил пометку «отвечено». Поэтому рядом с `since` на проверку
    уезжает список **наших быстрых текстов** этой пары — сокет вычитает их из
    «её строк» (сверка скелетом текста, как у близнецов: сайт съедает знаки).
    """
    girl = str(profile.get('profile_id') or profile.get('login') or '').strip()
    if not girl.isdigit():
        return _result(False, 'у анкеты нет номера на сайте')

    # Только когда проверка `since` вообще будет работать (ноль — «не проверять»).
    ours = await _quick_texts(int(profile.get('id') or 0), str(to_uid), since,
                              int(profile.get('site_id') or 0)) if since else ()

    try:
        async with site_socket_luxee_open(int(profile.get('site_id') or 0),
                                          presence, int(girl)) as sock:
            identity = await _identity(sock, int(girl), str(to_uid))
            if not identity:
                # ⚠⚠ Флаг `no_dialog` — чтобы вызывающий не спутал это с временной
                # неудачей: диалог появится, только когда **он сам** начнёт писать,
                # и до того отправку не принять — повтор это просто стук в панель.
                # Замер 09.12.2026 (Luxee, анкета 61 → 2855473): круг ответов
                # принёс один и тот же черновик 532 раза за 11 часов.
                return {**_result(False, 'диалога с этим собеседником у анкеты нет'),
                        'no_dialog': True}

            # ⚠ Молчание ловим **здесь**, внутри соединения: снаружи его
            # перехватит дверь открытия и назовёт «сокет не ответил» — а это
            # другое событие (реплика, может быть, ушла).
            try:
                got = await site_socket_luxee_send(
                    sock, int(girl), identity, text, str(to_uid), _ms(since),
                    {**photo, 'site_id': int(profile.get('site_id') or 0)}
                    if photo else None, ours)
            except asyncio.TimeoutError:
                return _result(False, 'сервер чата не подтвердил отправку')
    except DatingPanelFetchError as e:
        return _result(False, str(e))

    if got.get('skipped'):
        return {**_result(False, got['error']), 'skipped': True,
                'theirs': [site_import_luxee_line(m)
                           for m in got.get('theirs') or [] if m.get('sid')]}

    if got.get('no_media'):
        return {**_result(False, got['error']), 'no_media': True}

    if not got['ok']:
        code = f" (код {got['code']})" if got['code'] else ''
        return _result(False, f"сервер чата отказал{code}: {got['error']}",
                       response=got['error'])

    return {'ok': True, 'error': '', 'offline': False,
            'response': got['sid'], 'message_uid': message_uid,
            'media': got.get('media') or []}


async def send_panel_socket_identity(sock, girl: int, man: str) -> str:
    """Номер диалога девушки с этим мужчиной — наружу для проверки медиа."""
    return await _identity(sock, girl, man)


async def _identity(sock, girl: int, man: str) -> str:
    """Номер диалога девушки с этим мужчиной; несколько — самый свежий."""
    outer = await site_socket_luxee_outer(sock, [girl])
    mine = {uid for uid, inner in outer.items() if inner == str(girl)}

    found = []
    for channel in await site_socket_luxee_channels(sock, girl):
        identity = str(channel.get('identity') or '')
        # ⚠ Порядок сторон в номере не гарантирован (видели только «мужчина
        # первым», но оба номера возрастают, и это может быть сортировка):
        # сверяем множеством, а не позицией.
        sides = set(identity.split('_'))
        if man in sides and sides & mine:
            found.append((int(channel.get('lastActivity') or 0), identity))

    return max(found)[1] if found else ''


def _result(ok: bool, error: str, response: str = '') -> dict:
    """Пятёрка ответа `send_message`: ключи все и всегда."""
    return {'ok': ok, 'error': error, 'offline': False, 'response': response,
            'message_uid': ''}


def _ms(since) -> int:
    """Время повода в миллисекундах UTC; не разобралось — ноль, то есть «не проверять»."""
    if not since:
        return 0

    try:
        moment = since if isinstance(since, datetime) else \
            datetime.strptime(str(since)[:19], '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return 0

    return int(moment.replace(tzinfo=timezone.utc).timestamp() * 1000)


async def _quick_texts(profile_id: int, to_uid: str, since, site_id: int = 0) -> list:
    """Тексты наших быстрых ответов этой пары с момента повода — для проверки `since`.

    ⚠ Окно с запасом в 5 секунд **до** повода: наши часы и час базы сверены, но
    строка, рождённая кругом в ту же секунду, что и повод, не должна проскочить
    в «её строки новее повода». Дольше повода быстрых строк и так быть не может
    по построению занятия (он отправляет их после реплики, а не до).

    ⚠ Сбой базы — пустой список, как было до занятия: риск тогда прежний
    (эхо может отменить ответ), новой поломки сбой не добавляет.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT text FROM message'
                ' WHERE profile_id = %s AND sender_uid = %s'
                "   AND direction = 'out' AND source = 'quick'"
                '   AND created_at >= %s - INTERVAL 5 SECOND',
                (int(profile_id), str(to_uid)[:32], since))

            texts = [str(r.get('text') or '') for r in (await db.fetchall() or [])]

            # ⚠⚠ И весь запас строк сайта: быстрая могла уйти секунду назад и ещё
            # не лечь в `message` — анкета 67 → Reda, 31.12.2026: своё «ooohh 😍»
            # принято за слова оператора, ответ ушёл через шесть минут.
            await db.execute('SELECT body FROM chat_quick WHERE site_id = %s',
                             (int(site_id),))

            return texts + [str(r.get('body') or '') for r in (await db.fetchall() or [])]
    except Exception as e:
        logger_info(f'[dating] быстрые тексты пары не прочитались: {e}')

        return []
