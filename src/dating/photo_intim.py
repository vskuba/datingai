"""Интимное фото в чате: после каждых двух его сообщений — с вероятностью из настройки.

Решение владельца 15.12.2026 (LadaDate): «после каждых двух сообщений
собеседника с вероятностью 25 процентов — отправка **платной** фотографии из
папки intim». Доля — настройка сайта на вкладке «Галерея»
(`photo_intim_percent`, ноль — выключено). Фото одному собеседнику не
повторяются. Текст к снимку пишет агент **веткой «Инициатива»** с флагом
`photo_intim_due` (шаг 735 у соседа): «нравлюсь тебе на этом фото?».

## ⚠⚠ Это не фото-подарок и не обещание

| Что | Папка | Платно | Повод |
|-----|-------|--------|-------|
| подарок (`photo_gift.py`) | `public` | по `chat_photo_paid` | 30% у соседа, вместе с ответом |
| обещание (`intention_do.py`) | по просьбе | по `chat_photo_paid` | он просил снимок |
| **это** | интимные папки сайта | **всегда** | каждые 2 его сообщения × доля |

Отдельной репликой **после** нашего ответа: текст к снимку — свой ход разговора
(инициатива), а не хвост ответа на его слова.

## ⚠ «Каждые два сообщения» — один бросок на пару сообщений

Счёт — его входящие в паре; пара сообщений — номер `n // 2`. Бросок на неё
**один** (`SET NX` в Redis): иначе каждый ответ внутри пары бросал бы заново, и
25% на деле стали бы ~44%. Первая пара — после его второго сообщения.

## ⚠ Когда не шлём

- оператор ведёт разговор сам (его строка из панели за последние
  `PHOTO_INTIM_HUMAN_SEC`) — снимок поверх живого человека был бы третьим
  голосом;
- снимки в диалоге закрыты (у LadaDate — нет платной сессии текста);
- невиданных им интимных снимков нет.
Бросок при этом уже потрачен: следующая пара сообщений — новый бросок.
"""

import asyncio
import random

from google_drive_.google_drive_bytes import google_drive_bytes
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async
from redis_.redis_ import redis_conn_get

from src.dating.chat_intention import chat_intention_delivered
from src.dating.companion_gallery import companion_gallery_fresh, companion_gallery_sent
from src.dating.gallery_index import gallery_index_intim_groups
from src.dating.log import log_write
from src.dating.message_twin import message_twin_skip
from src.dating.percent import percent_share
from src.dating.photo_gift import photo_gift_open
from src.dating.send import send_message
from src.dating.site.site_registry import site_registry_chat
from src.rhapsody.rhapsody_api import rhapsody_api_chat_delivered

# Настройка сайта: доля в процентах (вкладка «Галерея»). Ноль — выключено.
PHOTO_INTIM_PERCENT_SETTING = 'photo_intim_percent'

# Каждые сколько его сообщений бросаем.
PHOTO_INTIM_EVERY = 2

# Ключ броска пары сообщений и срок его памяти.
PHOTO_INTIM_ROLL_KEY = 'dating:photo_intim:{profile}:{uid}:{pair}'
PHOTO_INTIM_ROLL_TTL_SEC = 30 * 86400

# Оператор писал в панели за последние столько секунд — разговор ведёт он.
PHOTO_INTIM_HUMAN_SEC = 600

# Ширина снимка, который уходит в чат (сайт сам режет до 1280).
PHOTO_INTIM_WIDTH = 1600

# Фоновые задачи: держим ссылку, иначе сборщик мусора снимет задачу на ходу.
_TASKS: set = set()


def photo_intim_after_answer(profile: dict, presence: dict, agent_id: int,
                             uid: str, name: str, language: str) -> None:
    """Запустить проверку и отправку **фоном** — ответ не ждёт минуты агента.

    ⚠ Зовёт `answer.answer_run` после **ушедшего** ответа на его реплику. Фоном,
    потому что строка к снимку стоит вызова агента (до минуты), а круг ответов
    этой анкеты ждать его не должен: в очереди живые собеседники.
    """
    task = asyncio.create_task(photo_intim_send(profile, presence, agent_id,
                                                uid, name, language))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def photo_intim_send(profile: dict, presence: dict, agent_id: int,
                           uid: str, name: str, language: str) -> str:
    """Проверить повод и, если выпало, отправить интимное фото с текстом агента.

    Returns:
        str: исход словами — `''` повода нет; иначе что случилось (для журнала
        и тестов). Не бросает.
    """
    try:
        return await _send(profile, presence, int(agent_id), str(uid),
                           str(name or ''), str(language or ''))
    except Exception as e:
        logger_info(f'[dating] интимное фото → {uid}: сбой {type(e).__name__}: {e}')

        return f'сбой: {e}'


async def photo_intim_roll(site_id: int, profile_id: int, uid: str) -> bool:
    """Выпал ли бросок на текущую пару его сообщений. Бросок — один на пару.

    ⚠ Пара считается по **его** входящим в этой переписке: после второго
    сообщения — пара 1, после четвёртого — пара 2. Неполная пара не бросает.
    """
    share = await percent_share(int(site_id), PHOTO_INTIM_PERCENT_SETTING, 0.0)
    if share <= 0:
        return False

    async with mysql_get_db_async() as db:
        await db.execute("SELECT COUNT(*) AS n FROM message"
                         " WHERE profile_id = %s AND sender_uid = %s AND direction = 'in'",
                         (int(profile_id), str(uid)))
        n = int(((await db.fetchone()) or {}).get('n') or 0)

    pair = n // PHOTO_INTIM_EVERY
    if pair < 1:
        return False

    fresh = redis_conn_get().set(PHOTO_INTIM_ROLL_KEY.format(profile=int(profile_id),
                                                             uid=str(uid), pair=pair),
                                 '1', nx=True, ex=PHOTO_INTIM_ROLL_TTL_SEC)
    if not fresh:
        return False

    return random.random() < share


async def _send(profile: dict, presence: dict, agent_id: int, uid: str,
                name: str, language: str) -> str:
    # ⚠ Отложенно: `answer` сам зовёт этот модуль после ответа — круг импортов.
    from src.dating.answer import answer_photo_intim_line

    site_id, profile_id = int(profile.get('site_id') or 0), int(profile['id'])
    driver = site_registry_chat(presence)
    if not driver.chat_photo():
        return ''

    groups = await gallery_index_intim_groups(site_id)
    if not groups:
        return ''

    if not await photo_intim_roll(site_id, profile_id, uid):
        return ''

    who = f'{name} {uid}'.strip()
    if await _human_active(profile_id, uid):
        await log_write(profile_id, 'info',
                        f'{who}: интимное фото выпало, но разговор ведёт оператор — не шлём')
        return 'оператор'

    fresh = await companion_gallery_fresh(profile_id, site_id, uid, 1, groups)
    if not fresh:
        await log_write(profile_id, 'info',
                        f'{who}: интимное фото выпало, но невиданных им интимных снимков нет')
        return 'нет снимка'
    file = fresh[0]

    if not await photo_gift_open(driver, site_id, presence, profile, uid, fresh=True):
        await log_write(profile_id, 'info',
                        f'{who}: интимное фото выпало, но снимки в диалоге закрыты')
        return 'закрыто'

    text, error, message_id, _ = await answer_photo_intim_line(agent_id, profile, uid,
                                                               language, name)
    if error or not text:
        await log_write(profile_id, 'fail',
                        f'{who}: строка к интимному фото не сочинилась: {error or "пусто"}')
        return f'нет текста: {error}'

    raw, kind = await google_drive_bytes(str(file['file_id']), PHOTO_INTIM_WIDTH)
    photo = {'raw': raw, 'kind': kind or 'image/jpeg',
             'about': file.get('description') or '', 'file': file, 'paid': True}
    result = await send_message(profile, presence, uid, text, by_agent=True, photo=photo)
    if not result.get('ok'):
        await log_write(profile_id, 'fail',
                        f'{who}: интимное фото не ушло: {result.get("error") or "отказ"}')
        return f'не ушло: {result.get("error")}'

    # Текст принят — реплика сказана, отметка соседу обязательна, даже если
    # снимок сайт не принял (агент иначе не помнил бы своих слов).
    await rhapsody_api_chat_delivered(message_id)
    await chat_intention_delivered(message_id)
    if result.get('photo_error'):
        await log_write(profile_id, 'fail',
                        f'{who}: текст ушёл, интимное фото не принято — {result["photo_error"]}')
        return f'снимок не принят: {result["photo_error"]}'

    await companion_gallery_sent(profile_id, site_id, uid, int(file['id']))
    await log_write(profile_id, 'out',
                    f'{who}: интимное фото (платно) {file.get("name")} — «{text[:200]}»')

    return f'ушло: {file.get("name")}'


async def _human_active(profile_id: int, uid: str) -> bool:
    """Писал ли оператор этой паре из панели за последние `PHOTO_INTIM_HUMAN_SEC`.

    ⚠ Отражения наших реплик не в счёт — общее правило близнецов.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT 1 FROM message m'
            ' WHERE m.profile_id = %s AND m.sender_uid = %s'
            "   AND m.source = 'panel' AND m.direction = 'out' AND m.by_agent = 0"
            '   AND m.created_at >= NOW() - INTERVAL %s SECOND'
            + message_twin_skip('m') + ' LIMIT 1',
            (int(profile_id), str(uid), PHOTO_INTIM_HUMAN_SEC))
        return bool(await db.fetchone())
