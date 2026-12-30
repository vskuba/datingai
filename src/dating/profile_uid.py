"""Номера анкет на сайте → номера у нас: чем сопоставить строки панели с анкетами."""

from mysql_.mysql_ import mysql_get_db_async

from src.dating.json_column import json_column_load


async def profile_uid_map(site_id: int) -> dict:
    """`site_uid` анкет сайта → их номер у нас.

    Номер на сайте лежит в JSON-столбце `profile`, а не своей колонкой: так его
    кладёт импорт анкет (`import_.py`). Анкеты без него в отборе не
    участвуют — сопоставить их строкам панели нечем.
    """
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id, profile FROM profile WHERE site_id = %s',
                         (int(site_id),))
        rows = await db.fetchall()

    found = {}
    for row in rows:
        site_uid = str((json_column_load(row['profile']) or {}).get('id') or '').strip()
        if site_uid:
            found[site_uid] = int(row['id'])

    return found
