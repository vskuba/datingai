"""Строки прогона гостей — карточками с датами визита: чистый разбор, без базы и сети.

Отдельно от ленты (`guests.py`): разбор зовут драйверы сайтов, а лента зовёт сбор анкет,
который сам спрашивает драйвер, — в одном файле они замыкались в круг.
"""

import re
from datetime import date, timedelta

from src.dating.people import people_row_card, people_rows
from src.dating.scenario_field import scenario_field

# Имя сценария у соседа и имя шага съёма. `scenario_find` допустимо и «имя», и
# «имя (Метка)» — второе заведено конвенцией, когда голое имя занято; здесь
# голое, сосед сам разберётся, под каким именем он его прячет.
GUESTS_SCENARIO = 'гости: список'

# Имя шага-съёма в прогоне — латиницей, как требуют правила переезда имён
# (`scenario_field.py`); кириллический вариант подставит маппинг.
GUESTS_FIELD = 'guests'

# Даты страница подписывает словами и числами по-разному: «17 окт 2026 19:42»,
# «Вчера», «3 дн. назад», «07.10.2026». Разбираем и русское, и английское
# написание: сайты отдают что угодно обоими.
#
# ⚠ Списком пар, а не словарём: ключи словаря — имена по правилу именования
# (§1.2), а эти слова — **данные страницы**, они и в тексте кода остаются
# словами-строками.
_GUESTS_MONTHS = (('янв', 1), ('фев', 2), ('мар', 3), ('апр', 4),
                  ('мая', 5), ('май', 5), ('июн', 6), ('июл', 7),
                  ('авг', 8), ('сен', 9), ('окт', 10), ('ноя', 11),
                  ('дек', 12),
                  ('jan', 1), ('feb', 2), ('mar', 3), ('apr', 4), ('may', 5),
                  ('jun', 6), ('jul', 7), ('aug', 8), ('sep', 9), ('oct', 10),
                  ('nov', 11), ('dec', 12))

# «17 окт 2026 19:42» — и месяц точкой («окт.»), и без.
_GUESTS_MONTH_RE = re.compile(r'(\d{1,2})\s+([а-яёa-z]{3,4})\.?\s+(\d{4})')

# «07.10.2026», «07.10.26» — год может быть и двузначным. У Step2Love та же
# дата пишется тире («27-10-2026») — формат живёт в тексте карточки.
_GUESTS_NUM_RE = re.compile(r'^(\d{1,2})[.](\d{1,2})[.](\d{2,4})')

_GUESTS_DASH_RE = re.compile(r'^(\d{1,2})-(\d{1,2})-(\d{2,4})')

# «3 дн. назад», «5 days ago» — срок, а не дата.
_GUESTS_DAYS_RE = re.compile(r'(\d{1,4})\s*(?:дн|дней|день|day|days)',
                             re.IGNORECASE)


def guests_visit_day(text: str) -> date | None:
    """Дата визита словами со страницы — в дату. Не понял — `None`, а не догадка.

    ⚠ **Пустота и догадка — разные ответы.** Возврат — дата или `None`: столбец
    `visit_at` для непонятного стоит NULL, то есть «не знаем», и врать нулевой
    датой («1 января 1970» в ленте) незачем.

    ⚠ Относительные сроки («3 дн.») считаются от **сегодня**. Они и сняты
    сегодня: прогон живёт минуты, и расхождение на сутки означало бы лишь то,
    что круг ошибся порядком, а не тем, что гость был три дня назад.
    """
    said = ' '.join(str(text or '').split()).lower()
    if not said:
        return None

    today = date.today()

    if 'позавчера' in said:
        return today - timedelta(days=2)

    if 'вчера' in said or 'yesterday' in said:
        return today - timedelta(days=1)

    if said in ('сегодня', 'today', 'now', 'сейчас'):
        return today

    match = _GUESTS_MONTH_RE.search(said)
    if match:
        month = next((number for word, number in _GUESTS_MONTHS
                      if match.group(2).rstrip('.') == word), 0)
        if month:
            return _safe_date(int(match.group(3)), month, int(match.group(1)))

    match = _GUESTS_NUM_RE.match(said) or _GUESTS_DASH_RE.match(said)
    if match:
        year = int(match.group(3))
        return _safe_date(year + 2000 if year < 100 else year,
                         int(match.group(2)), int(match.group(1)))

    match = _GUESTS_DAYS_RE.search(said)
    if match:
        return today - timedelta(days=int(match.group(1)))

    return None


def guests_rows(extract: dict, field: str = GUESTS_FIELD) -> list[dict]:
    """Строки съёма — карточками с датами визита.

    Args:
        extract: `extract` прогона сценария «гости: список».
        field: имя шага-съёма в прогоне; сайту с другим именем его задаёт
            драйвер (`site/site_guests.py`), а не правка здесь.

    Returns:
        list: те же карточки, что отдаёт `people_rows` (`uid`, `name`, `age`,
        `photo`, …), и у каждой `visit` — дата или `None`. Порядок — как на
        странице: гости отсортированы по свежести, и порядок этот мы храним.

    ⚠ Разбор карточек **не свой**, а общий со всеми лентами: и `people_rows`, и
    наша таблица дат строятся одним разбором строки (`people_row_card`) — иначе
    номер, по которому дата притягивается к карточке, считался бы в двух местах
    по-разному, а это ровно та грабля, что уже стоила нам потерянных строк.

    ⚠ Дату берёт **первая** строка с этим номером: `people_rows` из близнецов
    оставляет первую, и дата обязана быть её же, а не последней копии.
    """
    visits = {}
    for row in scenario_field(extract, field) or []:
        card = people_row_card(row)
        if card and card['uid'] not in visits:
            visits[card['uid']] = guests_visit_day(scenario_field(row, 'when'))

    return [{**one, 'visit': visits.get(one['uid'])}
            for one in people_rows(extract, field)]


def _safe_date(year: int, month: int, day: int) -> date | None:
    """Дату из разобранных частей — либо `None`, если календарь её не знает.

    ⚠ Сайт показал «31.02», строчка уехала в кривой разбор, а разбор не должен
    уносить с собой весь прогон: ради одной строки ленты терять остальные
    незачем.
    """
    try:
        return date(year, month, day)
    except ValueError:
        return None
