"""Драйвер админ-панели LadaDate: форма анкеты, история писем и пропущенные чаты."""

import html
import re
from src.dating.profile_param import profile_param_frame

from src.dating.site.site_panel import (DatingSitePanel, _birthday, _metric)


class DatingSitePanelLadadate(DatingSitePanel):
    """Панель Ladadate: `/partner/agency/userprofile/edit/{ID}`."""

    name = 'ladadate'

    path = 'userprofile/edit/{uid}'

    FIELDS = {
        'CountryId': 'country', 'Occupation': 'occupation',
        'EducationId': 'education', 'EnglishId': 'english',
        'MaritalStateId': 'marital_state', 'ChildrenId': 'children',
        'ReligionId': 'religion', 'EthnicityId': 'ethnicity',
        'BodyTypeId': 'body', 'HeightId': 'height', 'WeightId': 'weight',
        'HairColorId': 'hair', 'HairStyleId': 'hair_style',
        'EyesColorId': 'eyes', 'SmokeId': 'smoke', 'DrinkId': 'drink',
        'AgeFrom': 'age_from', 'AgeTo': 'age_to',
        'Interest': 'hobby', 'AboutPartner': 'about_partner',
    }

    BUILT = ('birthday',)

    SOURCES = ('BirthdayDay', 'BirthdayMonth', 'BirthdayYear')

    # История пары: `/partner/agency/usermessagehistory/{её ID}?id2={его ID}` —
    # письмо за письмом, свежие сверху, по пять на страницу (`mail_human.py`).
    HISTORY_PATH = 'usermessagehistory/{uid}'

    # «Missed Chats» — завела панель 30.11.2026: сессия чата, где на первое
    # его сообщение девушка ответила позже ~40 секунд («After N s») или не
    # ответила вовсе («No reply»). Без доводов страница отдаёт сегодня (UTC).
    MISSED_PATH = 'missedchats'

    def params(self, form: dict) -> dict:
        """То же, что у базового, плюс нормализация мер и сборка даты."""
        got = form or {}
        values = {our: got.get(theirs, '') for theirs, our in self.FIELDS.items()}

        values['height'] = _metric(values.get('height'))
        values['weight'] = _metric(values.get('weight'))
        values['birthday'] = _birthday(got.get('BirthdayDay'),
                                       got.get('BirthdayMonth'),
                                       got.get('BirthdayYear'))

        return profile_param_frame(values)

    def history_page(self, raw: str, her: str = '', him: str = '') -> list[dict]:
        """Страница истории пары: письма, свежие сверху, как их кладёт страница."""

        return ladadate_history_page(raw, her=her, him=him)

    def missed_rows(self, raw: str) -> list[dict]:
        """Строки «Missed Chats»: сессия, девушка, он, исход ответа."""

        return ladadate_missed_rows(raw)


# Начало блока письма. ⚠ Делим по открывающему тегу: вложенных `card-body` на
# странице нет, а всё, что идёт после последнего письма (подвал, скрипты),
# отсекает признак автора — такие куски просто не проходят дальше.
_LADADATE_HIST_BODY_RE = re.compile(r'<div class="card-body[^"]*"')

# Чьё письмо: шапка заголовка красная — её, серая — его.
_LADADATE_HIST_SIDE_RE = re.compile(r'card-title\s+text-(danger|secondary)')

# `ID: 853653413 | Ekaterina` — номер письма и автор одной строкой.
# ⚠ Та же форма есть в карточках профилей над списком, но там номер
# вложенной ссылкой, а не текстом, — регулярка их не берёт.
_LADADATE_HIST_ID_RE = re.compile(r'ID:\s*(\d+)\s*\|\s*([^<]+)')

# Время в шапке: «2026-11-26 17:06», секунды могут быть, а могут и не быть.
# ⚠ Ищем **до** тела письма: в самом тексте письма дата тоже может быть.
_LADADATE_HIST_AT_RE = re.compile(r'(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?')

# Тело письма. ⚠ Только `class="card-text"`: сразу за ним страница повторяет
# тот же текст обычным `<p>` для печати — взять оба значило бы удвоить письмо.
_LADADATE_HIST_TEXT_RE = re.compile(r'<p class="card-text"[^>]*>([\s\S]*?)</p>')

# Ссылка на вложение; уменьшенный вариант — тот же путь с `-s` перед расширением.
_LADADATE_HIST_FILE_RE = re.compile(r'<img[^>]*src="([^"]*attachments/[^"]*)"', re.I)

# Часовые пояса страницы: «Date UTC» панель подписывает им журнал чата;
# страницу истории та же рука пишет по тем же часам (замер 26.11.2026).
_LADADATE_HIST_SIDE = {'danger': 'her', 'secondary': 'his'}

# «Missed Chats»: строка таблицы — `<tr class="missed-row" data-session="N">`,
# раскрытая переписка — отдельная `<tr class="missed-messages">` (её грузит
# скрипт страницы, в HTML её нет).
_LADADATE_MISSED_ROW_RE = re.compile(
    r'<tr class="missed-row" data-session="(\d+)">([\s\S]*?)</tr>')

# Ячейка таблицы.
_LADADATE_MISSED_TD_RE = re.compile(r'<td[^>]*>([\s\S]*?)</td>')

# Номер анкеты в ссылке `userprofileview/{ID}` и время сессии.
_LADADATE_MISSED_ID_RE = re.compile(r'userprofileview/(\d+)')

_LADADATE_MISSED_AT_RE = re.compile(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2})')

# Исход: «After 65 s» — ответила поздно; «No reply» — не ответила.
_LADADATE_MISSED_AFTER_RE = re.compile(r'After\s+(\d+)\s*s', re.I)


def ladadate_history_page(raw: str, her: str = '', him: str = '') -> list[dict]:
    """Страница истории пары — письма в порядке страницы, свежие сверху.

    Returns:
        list[dict]: `message_id` (число), `side` (`her`/`his`/'' — не понял),
        `name`, `at` (`ГГГГ-ММ-ДД ЧЧ:ММ:СС`, как пишет панель), `body`,
        `attachment` (ссылка первого снимка; '' — вложений нет).

    ## ⚠⚠ Сторона — классом шапки, имя только сверяется

    Красный заголовок — её письмо, серый — его. Именем сторону не решаем:
    панельная вёрстка переживает смену имён (девушка переименовывается,
    собеседник приходит со своим), а класс — разметка, она и есть признак.
    Имя — **запасная ступень**: когда ни один класс не узнался (перевёрстка),
    сверяем с переданными, и то молча. Тот же порядок и та же причина, что у
    импорта чата Step2Love.

    ⚠ Письмо без узнавшейся стороны в результат попадает со `side=''` —
    вызывающий такие не берёт: угадать чужое письмо как её хуже, чем потерять
    одно своё (потеряется следующим забором страницы, а ложная реплика
    рассказана соседу).
    """

    letters = []

    for chunk in _LADADATE_HIST_BODY_RE.split(str(raw or ''))[1:]:
        who = _LADADATE_HIST_ID_RE.search(chunk)
        if not who:
            # Карточка профиля в начале страницы, подвал — всё, что не письмо.
            continue

        name = who.group(2).strip()
        mark = _LADADATE_HIST_SIDE_RE.search(chunk)
        side = _LADADATE_HIST_SIDE.get(mark.group(1), '') if mark else ''

        if not side:
            lowered = name.lower()
            side = ('her' if her and lowered == her.strip().lower()
                    else 'his' if him and lowered == him.strip().lower() else '')

        # Время ищем в шапке, до первого `<p>`: в теле письма дата — чужая.
        head = chunk[:chunk.find('<p')] if '<p' in chunk else chunk
        when = _LADADATE_HIST_AT_RE.search(head)
        at = ''
        if when:
            at = (when.group(1) + ' ' + when.group(2)
                  + (':' + when.group(3) if when.group(3) else ':00'))

        text = _LADADATE_HIST_TEXT_RE.search(chunk)
        body = _ladadate_history_text(text.group(1)) if text else ''

        files = _LADADATE_HIST_FILE_RE.findall(chunk)
        # Уменьшенный — он же превью: полноразмерный тянуть в ленту незачем.
        attach = next((f for f in files if '-s.' in f), files[0] if files else '')

        letters.append({'message_id': int(who.group(1)), 'side': side,
                        'name': name, 'at': at, 'body': body,
                        'attachment': attach.strip()})

    return letters


def ladadate_missed_rows(raw: str) -> list[dict]:
    """Строки страницы «Missed Chats» — по одной на пропущенную сессию.

    Returns:
        list[dict]: `session`, `at`, `girl`, `uid`, `name`, `reply`
        (`none`/`late`), `after` — см. `DatingSitePanel.missed_rows`.

    ⚠ Строка без двух номеров (её и его) не берётся: без пары её не к кому
    приложить. ⚠ Исход не узнался (ни «After», ни «No reply») — строка тоже
    пропускается: перевёрстку лучше заметить пустым списком, чем принять
    поздний ответ за молчание и заставить агента писать второй раз.
    """
    rows = []

    for session, body in _LADADATE_MISSED_ROW_RE.findall(str(raw or '')):
        cells = _LADADATE_MISSED_TD_RE.findall(body)
        if len(cells) < 6:
            continue

        girl = _LADADATE_MISSED_ID_RE.search(cells[1])
        man = _LADADATE_MISSED_ID_RE.search(cells[2])
        if not girl or not man:
            continue

        tail = re.sub(r'<[^>]+>', ' ', cells[5])
        after = _LADADATE_MISSED_AFTER_RE.search(tail)
        if after:
            reply, seconds = 'late', int(after.group(1))
        elif 'no reply' in tail.lower():
            reply, seconds = 'none', 0
        else:
            continue

        when = _LADADATE_MISSED_AT_RE.search(cells[0])
        name = html.unescape(re.sub(r'<a[^>]*>[\s\S]*?</a>', '', cells[2]))
        rows.append({'session': int(session), 'at': when.group(1) if when else '',
                     'girl': girl.group(1), 'uid': man.group(1),
                     'name': re.sub(r'\s+', ' ', name).strip(),
                     'reply': reply, 'after': seconds})

    return rows


def _ladadate_history_text(raw: str) -> str:
    """Тело письма из HTML: переносы сохраняем, разметку снимаем."""
    text = re.sub(r'<br\s*/?>', '\n', str(raw or ''))
    text = html.unescape(re.sub(r'<[^>]+>', '', text))

    # Пробелы построчно и не более одного пустого ряда подряд: панелью
    # абзацы разделены парой `<br/>`, а хвостовые переносы — просто мусор.
    lines = [line.strip() for line in text.splitlines()]
    out = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)

    return '\n'.join(out).strip()
