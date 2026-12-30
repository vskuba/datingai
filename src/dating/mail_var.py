"""Переменные писем: реестр сайта и значения анкеты — то, что спрашивает код.

Ручки страницы (завести, поправить, удалить) — в `routers/dating/mail_var.py`; здесь
чтение, которым живут рассылка, агент писем и круг шаблонов. Лежало оно рядом с ручками,
и круги тянули за собой FastAPI вместе с проверкой прав.
"""

from mysql_.mysql_ import mysql_get_db_async

from src.dating.json_column import json_column_load

# Занятия, из которых переменную можно выключить. Страница рисует по этому списку
# табличку с галочками, код спрашивает `mail_var_used`.
#
# ⚠ **Список живёт здесь, а не на странице.** Ключ читает код при отборе, и
# набор допустимых — его условие, а не украшение формы. Тот же довод, что у
# реестра настроек сайта (`site_.SITE_KNOWN`).
#
# ⚠ **Занятие — не то же, что `source`.** `source` отвечает, откуда берётся
# значение (у анкеты, из карточки, вычисляется); занятие — где переменная вообще
# участвует. Переменная может браться из карточки и при этом не годиться агенту,
# который пишет шаблоны, — ровно случай `companion_last_name`.
MAIL_VAR_USES = [
    ('mail_write', 'Генерация шаблонов для писем',
     'агент, сочиняющий черновик шаблона, получает эту переменную и обязан её '
     'использовать. Снимите — и в новых шаблонах её не будет. ⚠ Уже написанные '
     'шаблоны не меняются: там её убирают руками'),
]


def mail_var_used(var: dict, use: str) -> bool:
    """Участвует ли переменная в этом занятии.

    ⚠ **Умолчание — участвует.** В `uses` хранится только снятое, и это сохраняет
    поведение для строк, заведённых до появления занятия: не найдя ключа, код
    ведёт себя так же, как вёл, пока галочек не было. Обратное умолчание
    выключило бы разом весь реестр на всех сайтах.
    """
    return bool((var.get('uses') or {}).get(str(use), True))


async def mail_var_rows(site_id: int) -> list[dict]:
    """Реестр переменных сайта.

    Отдельной функцией, потому что его спрашивают из трёх мест: список для
    страницы, проверка шаблона (что за имена вообще бывают) и сборка переменных
    анкеты. Три запроса на месте разошлись бы в порядке и в наборе полей.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, site_id, name, source, title, default_value, uses'
            ' FROM mail_var WHERE site_id = %s ORDER BY id', (int(site_id),))
        rows = await db.fetchall()

    return [{'id': int(row['id']),
             'site_id': int(row['site_id']),
             'name': str(row['name']),
             'source': str(row['source']),
             'title': str(row['title']),
             'default_value': str(row['default_value']),
             # ⚠ Отдаём **весь набор**, дописав умолчания: странице нужна
             # табличка целиком, а в базе лежит только снятое. Собирай она
             # умолчания сама — правило «нет ключа значит участвует» жило бы в
             # двух местах и однажды разошлось.
             'uses': {key: mail_var_used({'uses': json_column_load(row['uses'])}, key)
                      for key, _, _ in MAIL_VAR_USES}} for row in rows]


async def mail_var_names(site_id: int) -> set[str]:
    """Имена переменных сайта — для проверки шаблона."""
    return {row['name'] for row in await mail_var_rows(int(site_id))}


async def profile_var_values(profile_id: int) -> dict[str, str]:
    """Значения переменных анкеты — «имя → чем подставлять».

    ⚠ **Умолчание реестра идёт в дело, если своего значения нет.** Так задумано:
    переменную заводят с умолчанием ровно затем, чтобы письмо ушло и у анкеты, где
    её не заполнили. Пусто и там и там — имени в ответе не будет вовсе, и
    `mail_missing` посчитает это нехваткой.

    Для отправки: сюда ходит круг рассылки, когда он появится.
    """
    async with mysql_get_db_async() as db:
        await db.execute('SELECT site_id FROM profile WHERE id = %s',
                         (int(profile_id),))
        profile = await db.fetchone()
        if not profile:
            return {}

        await db.execute(
            'SELECT name, value FROM profile_var WHERE profile_id = %s',
            (int(profile_id),))
        mine = {row['name']: str(row['value'] or '') for row in await db.fetchall()}

    found = {}
    for var in await mail_var_rows(int(profile['site_id'])):
        # `companion` и `live` сюда не попадают: первое даёт карточка адресата,
        # второе сочиняет агент — и подмешивает их отправка, а не анкета.
        if var['source'] != 'profile':
            continue

        value = mine.get(var['name']) or var['default_value']
        if value:
            found[var['name']] = value

    return found
