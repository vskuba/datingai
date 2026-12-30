"""Снимки списков собеседников в Redis: ключ, чтение, запись — и свой ли у сайта API.

Отдельно от съёма (`people_snap.py`): снимок ленты «Все онлайн» читают рассылка, инвайты и
плательщики, а снимать им нечего.
"""

import json

from logging_.logging_ import logger_info
from redis_.redis_ import redis_conn_get

from src.dating.site_setting import site_setting

# Сколько снимок хранится и показывается по умолчанию. Неделя — не «сколько он
# годен», а «сколько его есть чем заменить»: пока сценарий не принёс новый список,
# старый остаётся единственным, что мы знаем о собеседниках анкеты.
#
# Выбросив его по сроку, мы поменяли бы список на слово «гружу…», под которым сорок
# секунд ожидания и, может быть, отказ занятого браузера. Помеченный недельный
# список честнее пустоты.
PEOPLE_KEEP_SEC = 7 * 24 * 3600

# Настройки сайта, которыми выбирается источник списков. Ключи — в
# `SITE_KNOWN` (`site_.py`), там же их подписи и набор значений.
PEOPLE_SOURCE_SETTING = 'people_source'

PEOPLE_API_BASE_SETTING = 'api_base'

# Значение `people_source`, при котором список берётся у самого сайта.
PEOPLE_SOURCE_API = 'api'

# Ключ снимка в Redis. С именем проекта в начале: Redis общий с очередью `dating`
# и с однопоточным замком воркера, и ключи разных хозяйств не должны сталкиваться.
PEOPLE_KEY = 'dating:people:{profile_id}:{kind}'

# ⚠ Подпорка на время недоступности Redis: ключ → тот же JSON, что лёг бы в него.
#
# Не замена и не возврат к прежнему кэшу в памяти. Прогон идёт **в фоне**, и его
# результат доезжает до страницы только через кэш: не запишись он — список не
# появился бы вовсе, а не «появился бы медленнее». То есть сбой Redis ломал бы не
# ускорение, а саму работу.
#
# Пока Redis жив, сюда не пишется и отсюда не читается: строк здесь единицы (по
# одной на видимый список), и переживать перезапуск им незачем — это и есть та
# разница, из-за которой кэш переехал в Redis.
_CACHE_FALLBACK: dict[str, str] = {}

# Ключ снимка по сайту. Отдельный, а не тот же с чужим номером: списки по анкете и
# по сайту живут рядом, и общий вид ключа однажды свёл бы их в один.
PEOPLE_SITE_KEY = 'dating:people:site:{site_id}:{kind}'


def people_cache_key(kind: str, profile_id: int = 0, site_id: int = 0) -> str:
    """Ключ снимка: по анкете или по сайту.

    Он же служит ключом сторожей фонового обновления — одна строка на один список,
    и разъехаться им негде.
    """
    return (PEOPLE_KEY.format(profile_id=profile_id, kind=kind) if profile_id
            else PEOPLE_SITE_KEY.format(site_id=site_id, kind=kind))


async def people_api_ready(site_id: int) -> bool:
    """Настроен ли у сайта его собственный API.

    Двух условий мало по одному: выбранный источник без адреса — это опечатка в
    настройке, а адрес при выбранном сценарии — заготовка на будущее. Ни то ни
    другое не повод молча ходить не туда, поэтому нужны оба.
    """
    if not site_id:
        return False

    source = str(await site_setting(site_id, PEOPLE_SOURCE_SETTING)).strip()

    return source == PEOPLE_SOURCE_API and bool(
        str(await site_setting(site_id, PEOPLE_API_BASE_SETTING)).strip())


def people_cache_get(key: str) -> dict | None:
    """Снимок из Redis или None.

    ⚠ **Сбой Redis не должен ронять ручку.** Кэш — ускорение, а не источник
    правды: не прочитался — сходим к соседу, как в первый раз. Ронять из-за этого
    страницу значило бы менять «медленно» на «никак».

    Не прочитался — смотрим в подпорку (`_CACHE_FALLBACK`): результат фонового
    прогона едет к странице только через кэш, и без неё «никак» получилось бы всё
    равно, просто тихо.
    """
    try:
        raw = redis_conn_get().get(key)
    except Exception as e:
        logger_info(f'[dating] кэш собеседников не прочитался: {e}')

        raw = _CACHE_FALLBACK.get(key)

    if not raw:
        return None

    try:
        snapshot = json.loads(raw)
    except ValueError:
        return None

    return snapshot if isinstance(snapshot, dict) and 'people' in snapshot else None


def people_cache_drop(key: str) -> None:
    """Убирает снимок, переживший свой срок. Не бросает — как чтение и запись."""
    _CACHE_FALLBACK.pop(key, None)
    try:
        redis_conn_get().delete(key)
    except Exception as e:
        logger_info(f'[dating] кэш собеседников не убрался: {e}')


def people_cache_put(key: str, snapshot: dict, keep: int = PEOPLE_KEEP_SEC) -> None:
    """Кладёт снимок в Redis на заданный срок. Не бросает — как и чтение.

    Срок ставится и здесь, и проверяется при показе, и это не дубль: Redis чистит
    место, а проверка при показе выполняет настройку, которую могли укоротить уже
    после записи.

    Не записался — кладём в подпорку: срок там сторожит проверка при показе, а
    иначе снятый список пропал бы вместе с сорока секундами работы браузера.
    """
    raw = json.dumps(snapshot, ensure_ascii=False)
    try:
        redis_conn_get().set(key, raw, ex=max(60, int(keep)))
        _CACHE_FALLBACK.pop(key, None)
    except Exception as e:
        logger_info(f'[dating] кэш собеседников не записался: {e}')

        _CACHE_FALLBACK[key] = raw
