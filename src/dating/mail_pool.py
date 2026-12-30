"""Пулы писем: чем они отличаются друг от друга — одним описанием на пул.

Писем четыре вида, и дорога наружу у них одна: `send_round` берёт, `mail_send_one` шлёт,
`mail_send_mark` отмечает. Разное — выключатель, темп, расписание и то, что делать после
отправки. Прежде это жило списками таблиц и проверками «если это рассылка» в пяти файлах,
и новый пул надо было вписать в каждое место.

⚠ Здесь только данные. Чем пулы различаются **в запросе очереди** — `send_queue.py`.
⚠ Почему у пула именно такое значение, написано у списка, который из него собран
(`mail_send.py`, `send_queue.py`, `mail_cold_panel.py`).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DatingMailPool:
    """Один пул писем."""

    # Таблица пула. ⚠ Уезжает в SQL текстом — поэтому берётся только отсюда.
    table: str
    # Чьи письма, для фраз «отправка … выключена».
    said: str
    # Выключатель отправки — колонка `site`.
    flag: str
    # Настройка своего темпа; пусто — срок живёт в условии выборки.
    every: str = ''
    # Расписание смен — колонка строки сайта (`send_round._sites`); пусто — смен нет.
    schedule: str = ''
    # Где это расписание на странице.
    schedule_where: str = ''
    # Есть дневная норма на сайт (`send_max_day`).
    day_max: bool = False
    # Обмен у соседа есть (`message_id`), и после отправки он отмечается доставленным.
    talk: bool = False
    # Обмена нет, но собеседник это прочтёт — после отправки кладём в историю агента.
    history: bool = False
    # Бывает пересказом из библиотеки: у такого письма обмена нет, и в историю кладём сами.
    library: bool = False
    # Входит в паузу и дневной счёт пары «анкета + человек».
    gap: bool = False
    # Ждёт столько, сколько письмо писал бы человек (`reply_delay.py`).
    delay: bool = False
    # Несёт снимок (`gallery_file_id`).
    shot: bool = True
    # Без снимка не уходит: снимок и есть суть письма.
    shot_must: bool = False
    # У сайта без API уходит страницей панели (`mail_cold_panel.py`).
    cold_panel: bool = False
    # Паузы и остуды держат только карточку, которая уже пробовала уйти.
    own_try: bool = False
    # Ответ на письмо: спрашивает, не ответил ли человек, и уходит формой панели.
    reply: bool = False
    # Исполняет обещание: после отправки обещание закрывается.
    promise: bool = False


# ⚠ Порядок — порядок обхода круга, не приоритет: пулы независимы, и каждый, кому пора,
# уходит своим кругом, не дожидаясь соседей.
MAIL_POOLS = (
    DatingMailPool('mail_reply', 'ответов', 'reply_send_on', 'reply_every',
                   talk=True, gap=True, delay=True, own_try=True, reply=True),
    # ⚠ Темпа нет: время живёт в условии выборки (`favorite_mail_pairs_busy_sql`), а не в
    # замке на сайт.
    DatingMailPool('favorite_mail', 'писем избранным', 'favorite_mail_send_on',
                   schedule='favorite_mail_schedule',
                   schedule_where='«Фавориты → Приставание»',
                   talk=True, library=True, gap=True, cold_panel=True, own_try=True),
    DatingMailPool('mailing', 'рассылки', 'mailing_send_on', 'send_every',
                   schedule='schedule', schedule_where='«Письма → Рассылка»',
                   day_max=True, cold_panel=True),
    # ⚠⚠ Письма-исполнения уносит **этот же круг**, а не свой. Разговор с
    # сайтом у них тот же до последнего поля, а пауза между письмами одной
    # учётки (`SEND_ROUND_GAP_SEC`) — общая: заведи им отдельный круг, два
    # круга слали бы от одной анкеты одновременно, и сайт ответил бы
    # `ERROR_TOO_MANY_REQUESTS` обоим.
    #
    # ⚠⚠ Выключатель — **уже существующий** `chat_intention_do_on` («выполнять
    # действия»), а не своя пара `make/send`, как у прочих пулов. У тех две
    # галочки разделяют «сочинять» и «слать живому человеку», потому что первое
    # стоит вызовов LLM. Здесь сочинять нечего — текст письма приехал вместе с
    # намерением, — и вторая галочка отвечала бы на тот же вопрос, что уже
    # задан на вкладке.
    DatingMailPool('intention_mail', 'обещанных фото', 'chat_intention_do_on',
                   'intention_send_every', history=True, gap=True, delay=True,
                   shot_must=True, cold_panel=True, promise=True),
)

_BY_TABLE = {one.table: one for one in MAIL_POOLS}


def mail_pool(table: str) -> DatingMailPool | None:
    """Описание пула по таблице; `None` — такого пула писем нет."""
    return _BY_TABLE.get(str(table or ''))


def mail_pool_tables(trait: str = 'table') -> tuple[str, ...]:
    """Таблицы пулов, у которых есть этот признак; без довода — все."""
    return tuple(one.table for one in MAIL_POOLS if getattr(one, trait))
