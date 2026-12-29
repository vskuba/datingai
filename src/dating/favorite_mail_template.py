"""Библиотека писем оператора: какой шаблон взять для письма избранному.

Поиск: выбрать шаблон письма избранному, библиотека писем оператора, сезон шаблона.

Агент, сочинявший письмо избранному с нуля, писал одинаково: вход почти один и тот
же — и выход тоже. Решение владельца 29.12.2026: агент **переделывает** случайное
письмо живого оператора. Здесь только выбор; переделывает его workflow у соседа.

⚠⚠ **Один шаблон мужчине — один раз, от какой бы анкеты ни писали.** Две
переделки одного письма от двух женщин узнаются так же, как одно письмо дважды.
Держит это `favorite_mail.template_id`, и им же размечены письма, которые
оператор уже отправил руками.

⚠ Не путать с `mail`: там шаблоны рассылки, занятие другое.
"""

import random
from datetime import date

from mysql_.mysql_ import mysql_get_db_async

# Когда сезонный шаблон уместен: пары (месяц, день) «с — по» включительно. Конец
# раньше начала — промежуток через Новый год. ⚠ Пустой сезон сюда не входит: он
# уместен всегда. ⚠ Новый ключ в базе без строки здесь не берётся никогда —
# лучше молчащий шаблон, чем Санта в марте.
FAVORITE_MAIL_SEASONS = {
    'christmas': ((12, 1), (12, 26)),
    'new_year': ((12, 20), (1, 10)),
    'winter': ((12, 1), (2, 29)),
    'valentine': ((2, 7), (2, 14)),
    'spring': ((3, 1), (5, 31)),
    'summer': ((6, 1), (8, 31)),
    'autumn': ((9, 1), (11, 30)),
}

# Из скольких самых давно не бранных тянем жребий. Чистый случай на тысяче
# шаблонов одни брал бы пятый раз, другие ни разу; чистая очередь отдавала бы
# соседним анкетам соседние письма.
FAVORITE_MAIL_TEMPLATE_POOL = 200


def favorite_mail_seasons_now(today: date) -> list[str]:
    """Какие сезоны уместны в этот день. Пустая строка («всегда») — первой."""
    now = (today.month, today.day)
    fits = ['']
    for season, (start, end) in FAVORITE_MAIL_SEASONS.items():
        inside = (start <= now <= end if start <= end
                  else now >= start or now <= end)
        if inside:
            fits.append(season)

    return fits


async def favorite_mail_template_pick(site_id: int, uid: str,
                                      today: date | None = None) -> dict | None:
    """Случайный шаблон, которого этот мужчина ещё не получал.

    Args:
        site_id: сайт-закладка.
        uid: собеседник на сайте.
        today: день, на который выбираем; пусто — сегодня.

    Returns:
        dict | None: `id` и `body`. `None` — подходящих не осталось, и это
        ответ: писать ему нечем, а не повод взять уже отправленное.

    ⚠ Отметку `used_at` ставит сам выбор, а не отправка: между ними часы, и
    следующая анкета того же захода потянула бы тот же шаблон.
    """
    seasons = favorite_mail_seasons_now(today or date.today())
    marks = ', '.join(['%s'] * len(seasons))

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT t.id, t.body FROM favorite_mail_template t'
            f' WHERE t.site_id = %s AND t.is_on = 1 AND t.season IN ({marks})'
            '   AND NOT EXISTS (SELECT 1 FROM favorite_mail f'
            '                    WHERE f.site_id = t.site_id AND f.uid = %s'
            '                      AND f.template_id = t.id)'
            ' ORDER BY t.used_at IS NOT NULL, t.used_at, RAND()'
            ' LIMIT %s',
            (int(site_id), *seasons, str(uid), FAVORITE_MAIL_TEMPLATE_POOL))
        rows = await db.fetchall()
        if not rows:
            return None

        got = random.choice(list(rows))
        await db.execute('UPDATE favorite_mail_template SET used_at = NOW()'
                         ' WHERE id = %s', (int(got['id']),))
        await db.connection.commit()

    return {'id': int(got['id']), 'body': str(got['body'])}


async def favorite_mail_template_of(site_id: int, body: str) -> int:
    """Номер шаблона с ровно этим текстом. Ноль — такого нет.

    Оператор шлёт письма руками и берёт их из той же библиотеки: узнанный шаблон
    ложится в строку письма, и агент не пришлёт этому мужчине его переделку.
    """
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id FROM favorite_mail_template'
                         ' WHERE site_id = %s AND body = %s LIMIT 1',
                         (int(site_id), str(body or '').strip()))
        row = await db.fetchone()

    return int(row['id']) if row else 0
