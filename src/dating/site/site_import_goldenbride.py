"""Goldenbride-образная панель: журнал на одной странице `userchatmessages`.

Такую панель знают все сайты сети Goldenbride (он сам, LadaDate и соседние):
страница `userchatmessages` рядом со страницей агентства, даты формата
`дд.мм.гггг`. Прежде этот путь был **зашит** в `chat_panel.py` константами и
считался общим для всех сайтов — на нём и вырос 404 у Step2Love, у которого такой
страницы нет.

⚠ Путь строится от **корня панели**, а не от корня домена: таблицы лежат рядом с
той страницей, что стоит в настройке `admin_url` (`panel_fetch._session`). Для
Goldenbride это `/partner/agency/…`.

## ⚠⚠⚠ С 16.12.2026 страница — сводка сессий, а не реплики

LadaDate переверстал `userchatmessages` около 13:19 UTC 16.12.2026: вместо пяти
столбцов «ID, дата, от, кому, текст» — строка на **сессию** (`data-session`):
начало, девушка, мужчина, счёт реплик «его / её», первое сообщение. Сами реплики
страница догружает по щелчку JSON-ом `missedchatmessages?id=<сессия>` (та же
ручка, что у «Missed Chats»). Прежний разбор читал столбцы со сдвигом, ни одна
строка не находила нашу анкету — импорт отвечал `ok` с нулём **21 час**, и
LadaDate не получил ни одного ответа на входящие (панель: «No reply»).

Поэтому раскладка определяется по разметке: есть `data-session` — новая дорога,
нет — прежняя таблица.

⚠⚠ Своего номера у реплики нет — ключ собирает драйвер (`4883746-0`: сессия и
место реплики в ней), как у Step2Love (`chat_panel_rows`, раздел про `uid`).

⚠⚠ Сессию перечитываем, **только когда сменился её счёт** «его / её»: забор
LadaDate ходит раз в пять секунд, и JSON на каждую сессию дня каждые пять
секунд — десятки запросов к панели без нужды. Счёт помним в Redis и ставим
**после записи** (`journal_saved`): упади запись — следующий заход перечитает.

⚠⚠ Реплики старше `GOLDENBRIDE_SESSIONS_SINCE` не берутся: они уже лежат в базе
под ключами прежней страницы (`panel:<номер>`), и новые ключи завели бы их второй
раз — входящие близнецами не сводятся.
"""

import json
import re
from datetime import datetime, timedelta

from logging_.logging_ import logger_info
from redis_.redis_ import redis_conn_get

from src.dating.panel_fetch import (DatingPanelFetchError, panel_fetch_html,
                                    panel_fetch_table)
from src.dating.site.site_import import DatingSiteImport

# Реплики сессии: JSON `{IsSuccess, Messages: [{Time, Body, IsLady, Name, IsContext}]}`.
GOLDENBRIDE_SESSION_PATH = 'missedchatmessages'

# Номер сессии у строки сводки.
GOLDENBRIDE_SESSION_RE = re.compile(r'<tr[^>]*\bdata-session="(\d+)"')

# Счёт реплик сессии, который мы уже записали: хэш на сайт, `сессия → «1 / 0»`.
GOLDENBRIDE_SESSION_MARKS = 'dating:goldenbride:session:{site_id}'
GOLDENBRIDE_SESSION_MARKS_TTL_SEC = 3 * 86400

# Граница смены страницы (UTC): всё не позже — уже в базе прежними ключами.
GOLDENBRIDE_SESSIONS_SINCE = '2026-12-16 13:18:41'


class DatingSiteImportGoldenbride(DatingSiteImport):
    """Одна страница, все анкеты разом."""

    name = 'goldenbride'

    # Страница журнала. Путь тот же, на который ходил сценарий: разметку читает
    # ручка (`panel_fetch.py`), браузер тому не товарищ.
    PATH = 'userchatmessages'

    # Ячейки прежней таблицы по порядку: ID, дата UTC, от, кому, текст. ⚠ Имена те
    # же, что у шагов сценария, — разбор строк (`chat_panel_rows`) общий на обе
    # дороги, и расходиться им нельзя.
    CELLS = ('number', 'when', 'from', 'to', 'text')

    def __init__(self, presence: dict | None = None):
        super().__init__(presence)
        self._site_id = 0
        self._pending: dict = {}
        self._lines: dict = {}

    def has_journal(self) -> bool:
        return True

    async def journal_rows(self, site_id: int, profiles: dict, date_from: str,
                           date_to: str) -> tuple[int, list[dict], str]:
        # `AccountId=0` — «все анкеты»: панель так и подписывает первый пункт
        # селекта. Спрашивать по одной значило бы тринадцать запросов вместо одного.
        html = await panel_fetch_html(site_id, self.PATH, {
            'AccountId': '0',
            'DateFrom.DateValue': date_from,
            'DateTo.DateValue': date_to,
        })

        table = panel_fetch_table(html)
        sessions = GOLDENBRIDE_SESSION_RE.findall(str(html or ''))
        if sessions:
            return await self._by_sessions(site_id, table, sessions)

        # Источник здесь один — одна страница, — и «прочиталось наполовину» у
        # него не бывает: либо страница отдалась, либо `panel_fetch` отказал.
        return len(table), self._cells(table), ''

    async def journal_saved(self, site_id: int, skipped: set = frozenset()) -> None:
        # ⚠⚠ Сессия с отброшенной быстрым заходом репликой не метится: метка
        # спрятала бы реплику от полного захода навсегда.
        gone = {str(key).split(':', 1)[-1] for key in skipped or ()}
        for session, uids in self._lines.items():
            if uids & gone:
                self._pending.pop(session, None)
        if self._pending and int(site_id) == self._site_id:
            key = GOLDENBRIDE_SESSION_MARKS.format(site_id=int(site_id))
            redis = redis_conn_get()
            redis.hset(key, mapping=self._pending)
            redis.expire(key, GOLDENBRIDE_SESSION_MARKS_TTL_SEC)
        self._pending = {}

    async def _by_sessions(self, site_id: int, table: list,
                           sessions: list) -> tuple[int, list[dict], str]:
        """Новая раскладка: сводка сессий и реплики каждой изменившейся."""
        self._site_id, self._pending, self._lines = int(site_id), {}, {}
        if len(sessions) != len(table):
            raise DatingPanelFetchError(
                f'сводка сессий не разобралась: сессий {len(sessions)}, строк {len(table)}')

        marks = _marks_get(site_id)
        out, why = [], []
        for session, row in zip(sessions, table):
            head = goldenbride_session_head(row)
            if not head or head['count'] == marks.get(session):
                continue

            try:
                raw = await panel_fetch_html(site_id, GOLDENBRIDE_SESSION_PATH,
                                             {'id': session},
                                             headers={'X-Requested-With': 'XMLHttpRequest'})
                answer = json.loads(raw)
            except (DatingPanelFetchError, ValueError) as e:
                why.append(f'сессия {session}: {e}')
                continue

            if not answer.get('IsSuccess'):
                why.append(f'сессия {session}: панель ответила отказом')
                continue

            lines = goldenbride_session_lines(session, head, answer.get('Messages') or [])
            self._lines[session] = {line['uid'] for line in lines}
            out.extend(lines)
            self._pending[session] = head['count']

        if why:
            logger_info(f'[dating] журнал сайта #{site_id}: ' + '; '.join(why[:3]))

        return len(table), out, '; '.join(why[:3])

    def _cells(self, table: list) -> list[dict]:
        """Ячейки прежней таблицы — в записи того же вида, что отдаёт сценарий.

        ⚠ Вид общий намеренно: разбор строк (`chat_panel_rows`) один на обе
        дороги, и вторая его копия под ручку разошлась бы с первой на первой же
        правке.

        Номера сторон берём из **ссылки** ячейки: панель пишет туда «181685 Semen
        Gorbunkov», где номер — ссылка на карточку, а имя стоит рядом. Текст
        сообщения — из подсказки `title`, потому что в самой ячейке он обрезан
        шириной колонки.
        """
        out = []
        for row in table:
            one = {}
            for at, name in enumerate(self.CELLS):
                cell = row[at] if at < len(row) else {}
                one[name] = cell.get('text', '')
                if name in ('from', 'to'):
                    one[f'{name}_uid'] = cell.get('link', '')
                if name == 'text':
                    one['text_title'] = cell.get('title', '')

            out.append(one)

        return out


def goldenbride_session_head(row: list) -> dict:
    """Строка сводки → `{started, lady, lady_uid, man, man_uid, count}`; пусто — не разобралась.

    Ячейки: начало («▸2026-12-17 09:25»), девушка, мужчина (номер — ссылка, имя
    рядом), счёт «его / её».
    """
    if len(row) < 4:
        return {}

    started = re.search(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', row[0].get('text', ''))
    lady_uid, man_uid = row[1].get('link', '').strip(), row[2].get('link', '').strip()
    if not started or not lady_uid.isdigit() or not man_uid.isdigit():
        return {}

    return {'started': started.group(0),
            'lady': row[1].get('text', ''), 'lady_uid': lady_uid,
            'man': row[2].get('text', ''), 'man_uid': man_uid,
            'count': ' '.join(row[3].get('text', '').split())}


GOLDENBRIDE_MIDNIGHT_SLACK = timedelta(hours=1)


def goldenbride_session_lines(session: str, head: dict, messages: list) -> list[dict]:
    """Реплики сессии — в записи вида `chat_panel_rows` (`uid`, `when`, `from`, `to`, `text`).

    ⚠ Время у реплики без даты (`09:25:14`): дата — от начала сессии, а время
    **намного** меньше начала значит, что сессия перешла полночь.
    ⚠⚠ Начало панель отдаёт **до минуты**, и первая реплика бывает секундами
    раньше неё (начало `21:36`, реплика `21:35:56`): строгое «меньше начала»
    уносило её на сутки вперёд (анкета 54, 18.12.2026), и будущая строка
    считалась последней репликой пары на сутки. Полночь — только разрыв
    больше `GOLDENBRIDE_MIDNIGHT_SLACK`.
    ⚠ `IsContext` — реплики **вне** этой сессии, показанные для связности: они
    принадлежат своей сессии и придут с ней; взять их здесь — завести дубль.
    """
    start = datetime.strptime(head['started'], '%Y-%m-%d %H:%M')
    out, at = [], 0
    for message in messages:
        if not isinstance(message, dict) or message.get('IsContext'):
            continue

        place, at = at, at + 1
        try:
            clock = datetime.strptime(str(message.get('Time') or ''), '%H:%M:%S').time()
        except ValueError:
            continue

        when = datetime.combine(start.date(), clock)
        if when < start - GOLDENBRIDE_MIDNIGHT_SLACK:
            when += timedelta(days=1)
        when = when.strftime('%Y-%m-%d %H:%M:%S')
        if when <= GOLDENBRIDE_SESSIONS_SINCE:
            continue

        lady = bool(message.get('IsLady'))
        said, heard = ((head['lady'], head['lady_uid']), (head['man'], head['man_uid']))
        if not lady:
            said, heard = heard, said
        out.append({'uid': f'{session}-{place}', 'number': '', 'when': when,
                    'from': said[0], 'from_uid': said[1],
                    'to': heard[0], 'to_uid': heard[1],
                    'text': str(message.get('Body') or ''), 'text_title': ''})

    return out


def _marks_get(site_id: int) -> dict:
    """Записанный счёт сессий сайта: `сессия → «1 / 0»`."""
    raw = redis_conn_get().hgetall(GOLDENBRIDE_SESSION_MARKS.format(site_id=int(site_id))) or {}

    return {(k.decode() if isinstance(k, bytes) else str(k)):
            (v.decode() if isinstance(v, bytes) else str(v)) for k, v in raw.items()}

