"""Библиотека писем оператора: какой шаблон взять для письма избранному.

Поиск: выбрать шаблон письма избранному, библиотека писем оператора, сезон шаблона.

Агент, сочинявший письмо избранному с нуля, писал одинаково: вход почти один и тот
же — и выход тоже. Решение владельца 29.12.2026: агент **переделывает** случайное
письмо живого оператора. Здесь только выбор; переделывает его workflow у соседа.

⚠⚠ **Один шаблон мужчине — один раз, от какой бы анкеты ни писали**, пока у
него не кончатся все остальные. Две
переделки одного письма от двух женщин узнаются так же, как одно письмо дважды.
Держит это `favorite_mail.template_id`, и им же размечены письма, которые
оператор уже отправил руками.

⚠ Не путать с `mail`: там шаблоны рассылки, занятие другое.
"""

from datetime import date

from mysql_.mysql_ import mysql_get_db_async

# Когда сезонный шаблон уместен: пары (месяц, день) «с — по» включительно. Конец
# раньше начала — промежуток через Новый год. ⚠ Пустой сезон сюда не входит: он
# уместен всегда. ⚠ Новый ключ в базе без строки здесь не берётся никогда —
# лучше молчащий шаблон, чем Санта в марте.
FAVORITE_MAIL_SEASONS = {
    'christmas': ((12, 1), (12, 26)),
    'new_year': ((12, 20), (1, 10)),
    # «Год кончается», «сейчас декабрь»: с 1 января такое письмо врёт (01.01.2027).
    'year_end': ((12, 1), (12, 31)),
    'winter': ((12, 1), (2, 29)),
    'valentine': ((2, 7), (2, 14)),
    'spring': ((3, 1), (5, 31)),
    'summer': ((6, 1), (8, 31)),
    'autumn': ((9, 1), (11, 30)),
}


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


async def favorite_mail_library_on(site_id: int) -> bool:
    """Есть ли у сайта библиотека писем оператора — хоть одно включённое."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT 1 FROM favorite_mail_template'
                         ' WHERE site_id = %s AND is_on = 1 LIMIT 1', (int(site_id),))

        return bool(await db.fetchone())


# Шаблоны «ты пропал»: женщина жалуется на молчание. Мужчине, с которым она на днях
# говорила, такое письмо невпопад. ⚠ Отбирает код, а не судья у соседа: на живой
# проверке 29.12.2026 модель пропустила жалобу в одном случае из двух. Лишнее слово
# здесь не страшно — шаблон не пропадает, он ждёт мужчину, который и правда молчит.
FAVORITE_MAIL_SILENCE_RE = (
    r"silence|silent|gone quiet|heard from you|word from you|lost track of me"
    r"|notice me|ignor(e|ing) me|you (have |just )?(disappeared|vanished)"
    r"|did you (disappear|vanish)|search party|forg[eo]t(ten)? (about )?me"
    r"|try to forget you|waiting for (a|your) (reply|answer|message|letter)"
    r"|miss(ed|ing)? (your|our) (message|text|letter|chat|conversation)"
    r"|where (have|are) you (been|hiding|my)|where are you,|been a while"
    r"|not wanted|moved on|reply to me|answer me|your inbox|my inbox|scroll past me")


async def favorite_mail_template_pick(site_id: int, uid: str,
                                      today: date | None = None,
                                      talking: bool = False) -> dict | None:
    """Самый давно не бранный шаблон; сперва те, которых мужчина не получал.

    ⚠⚠ **Ротация, а не жребий** (решение владельца 29.12.2026): шаблон берётся
    снова только после того, как взяты все остальные. Сперва ни разу не бранные,
    дальше — по дате последнего использования, старые первыми. Случай решает
    одно: порядок среди равных, иначе ни разу не бранные шли бы подряд так, как
    их загрузили.

    ⚠ **Получил все — идём по кругу и для него**: берётся тот, что он получал
    давнее всех (решение владельца 29.12.2026). Агент переделает его иначе, а
    молчание вместо письма оставило бы без писем как раз самых давних.

    Args:
        site_id: сайт-закладка.
        uid: собеседник на сайте.
        today: день, на который выбираем; пусто — сегодня.
        talking: они говорили на днях — шаблоны «ты пропал» не берём.

    Returns:
        dict | None: `id` и `body`. `None` — на этот сезон включённых шаблонов
        у сайта нет вовсе.

    ⚠ Отметку `used_at` ставит сам выбор, а не отправка: между ними часы, и
    следующая анкета того же захода потянула бы тот же шаблон.
    """
    seasons = favorite_mail_seasons_now(today or date.today())
    marks = ', '.join(['%s'] * len(seasons))

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT t.id, t.body FROM favorite_mail_template t'
            ' LEFT JOIN (SELECT f.template_id,'
            '                   MAX(COALESCE(f.sent_at, f.created_at)) AS his_at'
            '              FROM favorite_mail f'
            '             WHERE f.site_id = %s AND f.uid = %s'
            '               AND f.template_id IS NOT NULL'
            '             GROUP BY f.template_id) his ON his.template_id = t.id'
            f' WHERE t.site_id = %s AND t.is_on = 1 AND t.season IN ({marks})'
            + (' AND NOT REGEXP_LIKE(t.body, %s, \'i\')' if talking else '') +
            ' ORDER BY his.his_at IS NOT NULL, his.his_at,'
            '          t.used_at IS NOT NULL, t.used_at, RAND()'
            ' LIMIT 1',
            (int(site_id), str(uid), int(site_id), *seasons,
             *((FAVORITE_MAIL_SILENCE_RE,) if talking else ())))
        got = await db.fetchone()
        if not got:
            return None

        await db.execute('UPDATE favorite_mail_template SET used_at = NOW()'
                         ' WHERE id = %s', (int(got['id']),))
        await db.connection.commit()

    return {'id': int(got['id']), 'body': str(got['body'])}


async def favorite_mail_template_of(site_id: int, body: str) -> int:
    """Номер шаблона с ровно этим текстом, с отметкой «взят». Ноль — такого нет.

    Оператор шлёт письма руками и берёт их из той же библиотеки: узнанный шаблон
    ложится в строку письма, и агент не пришлёт этому мужчине его переделку. Дату
    он сдвигает так же, как выбор агента: ротация одна на обоих.
    """
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id FROM favorite_mail_template'
                         ' WHERE site_id = %s AND body = %s LIMIT 1',
                         (int(site_id), str(body or '').strip()))
        row = await db.fetchone()
        if not row:
            return 0

        await db.execute('UPDATE favorite_mail_template SET used_at = NOW()'
                         ' WHERE id = %s', (int(row['id']),))
        await db.connection.commit()

    return int(row['id'])
