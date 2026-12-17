"""Фото-подарок: девушке просто захотелось прислать снимок — без просьбы.

Обещанное фото (`she_promised_send_photo`) появляется, когда тема зашла о
снимках. Этого мало: живая девушка шлёт фото и просто так, подарком. Решение
владельца 21.11.2026 — намерение `she_just_send_photo`: после двух-трёх его
сообщений, с вероятностью 30%.

## ⚠⚠ Решают двое, и каждый своё

| Кто | Что решает |
|-----|------------|
| мы (`photo_gift_due`) | **можно ли**: факты — медиа открыто, пределы, его сообщения, есть невиданный снимок |
| сосед (шаг «Жребий» `dating_talk`) | **хочется ли**: 30% — доля живёт у него одного |

Доля в двух местах уже стоила двойного счёта (зачин «писать первой неловко»
складывался из 15,9% у нас и 3% у соседа). Поэтому здесь нет ни одного
`random`: только факты, переменной `photo_gift_due` = `'1'`/`'0'`.

## ⚠⚠ Снимок уходит **вместе** с ответом

Выпал подарок — писатель соседа добавляет строку о снимке, а прогон метит
`she_just_send_photo` с приметами. Отправка ответа (`answer.py`) видит
ждущее намерение своего обмена и шлёт текст со снимком одним сообщением
(`photo_gift_attach`). Медиа закрылось или снимка нет — уходит один текст, а
намерение закрывается с причиной: подарок не обещание, ждать он не должен.

## ⚠ Порог «2–3 его сообщения» — жребий, но устойчивый

Свежий бросок на каждом его сообщении превратил бы «2–3» в «2»: первое же
низкое выпадение уносит пару. Бросок привязан к паре и времени последнего
снимка в чате — `dice_steady`, как срок инициативы.

## ⚠⚠ Пределы считают подарки в чате, а не всякий показанный снимок

Решение владельца 08.12.2026. `companion_gallery_file` копит и почтовые
фото: считать по нему суточный предел и паузу — подарок почти никогда бы не
проходил, его вечно отодвигало бы последнее письмо. Пределы идут по
самим подаркам: строки `chat_intention` с меткой `she_just_send_photo`,
`status = 'done'` и запиской `снимок ушёл с ответом…`, которую пишет
`answer._gift_close`. Префикс записки — константа `PHOTO_GIFT_DONE_PREFIX`:
ответ её пишет и счётчик по ней же отбирает — разойтись не могут.
Свежесть снимка (`companion_gallery_fresh`) — как прежде по всем показанным:
подарок не вправе повторять кадр, который человек уже видел, откуда бы тот
ни приходил.
"""

import time

from google_drive_.google_drive_bytes import google_drive_bytes
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.chat_intention import chat_intention_do_allowed
from src.dating.companion_gallery import (companion_gallery_chat_group,
                                         companion_gallery_fresh, companion_gallery_pick)
from src.dating.dice import dice_steady
from src.dating.site.site_registry import site_registry_chat
from src.dating.site_setting import site_seconds

# Метка намерения — слово в слово как у соседа (ветка подпотока
# `intention_context` и шаг «Подарок: намерение» в `dating_talk`).
PHOTO_GIFT_INTENTION = 'she_just_send_photo'

# Начало записки закрытия: «снимок ушёл с ответом: имя». Пишет `answer._gift_close`,
# по нему `_due` отличает подарки в чате от прочих закрытых намерений. Общая
# константа — чтобы пишущий и считающий не разъехались (владелец 08.12.2026).
PHOTO_GIFT_DONE_PREFIX = 'снимок ушёл с ответом'

# Настройки сайта (вкладка «Намерения и действия»).
PHOTO_GIFT_PER_DAY_SETTING = 'photo_gift_per_day'
PHOTO_GIFT_PER_DAY_DEFAULT = 2
PHOTO_GIFT_GAP_SETTING = 'photo_gift_gap_hours'
PHOTO_GIFT_GAP_DEFAULT = 3

# Сколько его сообщений с прошлого снимка: от и до, жребием на промежуток.
PHOTO_GIFT_AFTER_MIN = 2
PHOTO_GIFT_AFTER_MAX = 3

# Папку подарка решает `companion_gallery_chat_group`: `chat`, всё видел —
# `public` (владелец 18.12.2026). Интимное уходит лишь по просьбе словами.

# Ширина снимка, который уходит в чат.
PHOTO_GIFT_WIDTH = 1600

# Память ответа «открыто ли медиа в диалоге»: `{(сайт, она, он): (когда, да/нет)}`.
# ⚠ Сколько помнить каждый ответ — **у драйвера сайта** (`photo_open_ttl_yes` /
# `photo_open_ttl_no`): у Luxee медиа открывает разговор и само не закрывается —
# часы; у LadaDate за открытостью платная сессия текста, живущая минуты —
# секунды. Без памяти каждый ответ открывал бы сокет или ходил бы на сайт.
_OPEN: dict = {}


async def photo_gift_due(profile: dict, presence: dict, uid: str) -> bool:
    """Можно ли сейчас подарить этому собеседнику снимок. Ничего не бросает.

    ⚠ Порядок — от дешёвого к дорогому: сокет спрашивается последним.
    """
    try:
        return await _due(profile, presence, str(uid))
    except Exception as e:
        logger_info(f'[dating] фото-подарок {uid}: не посчитался ({e})')

        return False


async def photo_gift_attach(profile: dict, message_id: int, uid: str) -> dict:
    """Снимок к ответу, если прогон пометил подарок. Пусто — подарка нет.

    Returns:
        dict: `intention_id`, `file` (строка `gallery_file`), `raw`, `kind` —
        готово к `send_message(photo=…)`; `{'intention_id': N, 'why': …}` —
        подарок помечен, но снимка нет; `{}` — подарка в этом обмене нет.
    """
    if not int(message_id or 0):
        return {}

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, context FROM chat_intention'
            ' WHERE message_id = %s AND intention = %s AND profile_id = %s'
            ' ORDER BY id DESC LIMIT 1',
            (int(message_id), PHOTO_GIFT_INTENTION, int(profile['id'])))
        row = await db.fetchone()
    if not row:
        return {}

    from src.dating.json_column import json_column_load

    context = json_column_load(row.get('context'))
    # ⚠⚠ Сперва папка `chat`, всё видел — публичная (владелец 18.12.2026).
    group = await companion_gallery_chat_group(int(profile['id']),
                                               int(profile['site_id']), str(uid))
    pick = await companion_gallery_pick(int(profile['id']), int(profile['site_id']),
                                        str(uid), context.get('tags'), group)
    file = pick.get('file') or {}
    if not file.get('file_id'):
        # ⚠ Приметы ни к чему не подошли — берём любой невиданный из открытой
        # папки: подарок не обещал определённого кадра.
        fresh = await companion_gallery_fresh(int(profile['id']), int(profile['site_id']),
                                              str(uid), 1, group)
        file = fresh[0] if fresh else {}
    if not file.get('file_id'):
        return {'intention_id': int(row['id']), 'why': pick.get('why') or 'снимка нет'}

    raw, kind = await google_drive_bytes(file['file_id'], PHOTO_GIFT_WIDTH)

    return {'intention_id': int(row['id']), 'file': file, 'raw': raw,
            'kind': kind or 'image/jpeg'}


async def photo_gift_open(driver, site_id: int, presence: dict, profile: dict,
                          uid: str, fresh: bool = False) -> bool:
    """Открыта ли отправка снимка в диалоге пары — с памятью ответа по сроку драйвера.

    ⚠ Зовут **две** двери снимка: подарок (выше) и обещанное фото в чат
    (`intention_do.intention_chat_send`). Вторая жила без проверки, и у LadaDate
    вне платной сессии уходил текст «вот я, отправляю» без снимка, а обещание
    закрывалось «со снимком» (Valentina → Frank, 11.12.2026 20:41).

    Args:
        fresh: спросить сайт мимо памяти (ответ всё равно запоминается). Нужно у
            самой отправки: подарок решается при вопросе агенту, а агент пишет
            минуту — платная сессия LadaDate за это время закрывается.
    """
    girl = str(profile.get('profile_id') or profile.get('login') or '').strip()
    key = (site_id, girl, uid)
    seen = None if fresh else _OPEN.get(key)
    if seen:
        ttl = driver.photo_open_ttl_yes if seen[1] else driver.photo_open_ttl_no
        if time.monotonic() - seen[0] < ttl:
            return seen[1]

    answer = await driver.chat_photo_open(site_id, presence, profile, uid)
    _OPEN[key] = (time.monotonic(), bool(answer))

    return bool(answer)


async def _due(profile: dict, presence: dict, uid: str) -> bool:
    site_id, profile_id = int(profile.get('site_id') or 0), int(profile['id'])
    driver = site_registry_chat(presence)
    if not driver.chat_photo() or not await chat_intention_do_allowed(site_id):
        return False

    per_day = int(await site_seconds(site_id, PHOTO_GIFT_PER_DAY_SETTING))
    gap = int(await site_seconds(site_id, PHOTO_GIFT_GAP_SETTING)) * 3600
    if per_day <= 0:
        return False

    async with mysql_get_db_async() as db:
        # ⚠ Пределы — по подаркам в чате, а не по `companion_gallery_file`:
        # та таблица копит и почтовые фото, и пауза вечно уезжала бы за
        # последнее письмо (владелец 08.12.2026). Подарок в чате — закрытое
        # намерение с запиской `PHOTO_GIFT_DONE_PREFIX` от `_gift_close`.
        await db.execute(
            'SELECT MAX(done_at) AS last_at,'
            '       SUM(done_at > NOW() - INTERVAL 1 DAY) AS day,'
            '       TIMESTAMPDIFF(SECOND, MAX(done_at), NOW()) AS ago'
            '  FROM chat_intention'
            " WHERE profile_id = %s AND site_id = %s AND uid = %s"
            "   AND intention = %s AND status = 'done'"
            '   AND done_note LIKE %s',
            (profile_id, site_id, uid, PHOTO_GIFT_INTENTION,
             PHOTO_GIFT_DONE_PREFIX + '%'))
        shown = (await db.fetchone()) or {}
        if int(shown.get('day') or 0) >= per_day:
            return False
        if shown.get('last_at') and int(shown.get('ago') or 0) < gap:
            return False

        await db.execute(
            "SELECT COUNT(*) AS n FROM message WHERE profile_id = %s AND sender_uid = %s"
            "   AND direction = 'in' AND (%s IS NULL OR created_at > %s)",
            (profile_id, uid, shown.get('last_at'), shown.get('last_at')))
        his = int(((await db.fetchone()) or {}).get('n') or 0)

    need = dice_steady(f'photo_gift:{profile_id}:{uid}:{shown.get("last_at") or ""}',
                       PHOTO_GIFT_AFTER_MIN, PHOTO_GIFT_AFTER_MAX)
    if his < need:
        return False

    if not await companion_gallery_fresh(
            profile_id, site_id, uid, 1,
            await companion_gallery_chat_group(profile_id, site_id, uid)):
        return False

    return await photo_gift_open(driver, site_id, presence, profile, uid)
