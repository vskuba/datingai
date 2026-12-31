"""Обязательные ответы: очередь Catch Up панели (Luxee) и пропущенные чаты (LadaDate)."""


import time

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.site_setting import site_seconds
from src.dating.log import log_write
from src.dating.chat_missed import chat_missed_pairs
from src.dating.message_repository import message_heard_last
from src.dating.message_twin import message_twin_skip
from src.dating.site.site_registry import site_registry_chat


# Сколько после **нашей** реплики задание Catch Up ещё считается прежним
# «ответь», которое панель вот-вот снимет сама (`_required_trim`). Дольше —
# это «напиши повторно», и раз повтор не пишем, задание пропускается сразу.
# ⚠⚠ Прежде здесь стояли те же десять минут, что у повтора, а панель заводит
# «напиши повторно» уже через ~8: задание висело до десятой и запирало
# отправку (485) **всем** анкетам учётки — 14.12.2026 дважды ответ на «[wink]»
# не ушёл, и вместо агента писал оператор (Yekaterina → Floyd, Kateryna → Bg).
ANSWER_CATCHUP_STALE_SEC = 120

# Когда пара из очереди впервые увидена без единой реплики: `{(анкета, он): monotonic}`.
# ⚠ Память процесса, а не база: перезапуск лишь отсчитает две минуты заново.
_EMPTY_SINCE: dict[tuple[int, str], float] = {}

# Потолок повторов подряд по заданию «напиши повторно» и пауза между ними —
# настройки сайта (`_required_trim`). Сверх них задание пропускается.
ANSWER_FOLLOWUPS_SETTING = 'chat_catchup_followups'

ANSWER_FOLLOWUPS_DEFAULT = 2

ANSWER_FOLLOWUP_GAP_SETTING = 'chat_catchup_followup_gap'

ANSWER_FOLLOWUP_GAP_DEFAULT = 60


async def _required(profile: dict, presence: dict) -> set:
    """Собеседники этой анкеты, которым сайт требует ответа прямо сейчас.

    Спрашивает драйвер чата (`required_pairs`): у большинства сайтов таких нет,
    у Luxee это очередь Catch Up панели агентства. Пары приходят по всему
    сайту — здесь оставляем только свою девушку.
    """
    girl = str(profile.get('profile_id') or profile.get('login') or '').strip()
    pairs = await site_registry_chat(presence).required_pairs(
        int(profile.get('site_id') or 0), presence, girl)

    return {uid for owner, uid in pairs if owner == girl}


async def _missed(profile: dict) -> set:
    """Собеседники этой анкеты, которым сайт засчитал пропущенный чат без ответа,
    а последним в переписке остаётся он (`chat_missed.py`).

    ⚠ «Последнее слово его» проверяется **здесь ещё раз**: множество пар
    обновляется раз в минуту, а ответ мог уйти секунду назад — без сверки
    обязательный ответ стал бы второй репликой подряд.
    """
    girl = str(profile.get('profile_id') or '').strip()
    if not girl:
        return set()

    owed = set()
    for owner, uid in chat_missed_pairs(int(profile.get('site_id') or 0)):
        if owner != girl:
            continue
        try:
            state = await _followup_state(int(profile['id']), uid)
        except Exception as e:
            logger_info(f'[dating] пропущенный чат {girl} → {uid} не сверился: {e}')
            continue
        if not state['ours_last']:
            owed.add(uid)

    return owed


async def _required_trim(profile: dict, presence: dict, required: set) -> set:
    """Повторы по заданиям «напиши повторно»: сколько и как часто, остальное — Skip.

    Luxee заводит задание «напиши повторно» примерно через 15 минут его
    молчания и, пока оно висит, запирает все прочие диалоги учётки (485).
    Отвечая на каждое, агент писал молчащему раз в четверть часа: Kateryna →
    Specialted, 21.11.2026, двенадцать реплик подряд без единого ответа.

    Решение владельца: не больше `chat_catchup_followups` повторов подряд и не
    чаще `chat_catchup_followup_gap` минут; сверх этого задание **пропускается**
    кнопкой панели («Skip», причина «Non-active user»).

    ⚠⚠ Пропуск и тогда, когда пауза ещё не вышла: держать задание до срока
    значит держать замок на всю учётку — час без ответов всем остальным.

    ⚠ Пары, где последним говорил он, не трогаем: это задание «ответь».
    ⚠ Не снялось — пара остаётся обязательной: лучше лишний повтор, чем замок.
    """
    if not required:
        return required

    site_id = int(profile.get('site_id') or 0)
    cap, gap = await _followup_limits(site_id)
    girl = str(profile.get('profile_id') or profile.get('login') or '').strip()
    keep = set(required)

    for uid in sorted(required):
        state = await _followup_state(int(profile['id']), uid)
        # ⚠⚠ **Диалог без единой реплики**: он его открыл и ничего не написал.
        # Отвечать не на что, а задание запирало учётку полчаса (Margarita → Lee,
        # 31.12.2026). Две минуты ждём его первую строку — забор мог отстать.
        if state['empty']:
            since = _EMPTY_SINCE.setdefault((int(profile['id']), uid), time.monotonic())
            if time.monotonic() - since < ANSWER_CATCHUP_STALE_SEC:
                continue
            error = await site_registry_chat(presence).required_skip(
                site_id, presence, girl, uid)
            await log_write(int(profile['id']), 'fail' if error else 'info',
                            f'Catch Up {uid}: в диалоге нет ни одной реплики — '
                            + (f'пропуск не удался ({error})' if error
                               else 'задание пропущено'))
            if not error:
                _EMPTY_SINCE.pop((int(profile['id']), uid), None)
                keep.discard(uid)
            continue
        _EMPTY_SINCE.pop((int(profile['id']), uid), None)

        # ⚠ Первые секунды после нашей реплики в очереди ещё висит **прежнее**
        # задание «ответь» — панель снимает его не мгновенно. Пропускать его
        # незачем: повтор в это время и так не пишется (`_waiting_find`).
        # ⚠⚠ Окно — `ANSWER_CATCHUP_STALE_SEC`, а не десять минут повтора:
        # «напиши повторно» панель заводит уже через ~8 минут, и всё ожидание
        # до десятой держало замок 485 на **все** анкеты учётки.
        if not state['ours_last'] or state['quiet_sec'] < ANSWER_CATCHUP_STALE_SEC:
            continue

        if state['followups'] < cap and state['quiet_sec'] >= gap:
            continue

        why = (f'повторов уже {state["followups"]} из {cap}'
               if state['followups'] >= cap
               else f'с нашей реплики {state["quiet_sec"] // 60} мин из {gap // 60}')
        error = await site_registry_chat(presence).required_skip(
            site_id, presence, girl, uid)
        if error:
            await log_write(int(profile['id']), 'fail',
                            f'Catch Up {uid}: пропуск не удался ({error}) — пишем повтор')
            continue

        keep.discard(uid)
        await log_write(int(profile['id']), 'info',
                        f'Catch Up {uid}: задание пропущено — он молчит, {why}')

    return keep


async def _required_release(profile: dict, presence: dict, uid: str, why: str) -> None:
    """Реплики по заданию Catch Up не будет — задание пропускается, чтобы снять замок.

    ⚠⚠ Молчание агента законно на «напиши повторно», но задание от него не уходит,
    а запирает кодом 485 **все** анкеты учётки: 30.12.2026 агент промолчал за
    Kateryna, и ответы Irina и Yekaterina три минуты стояли готовыми.

    ⚠ Очередь переспрашивается: пока агент думал, её снимок могли сбросить.
    ⚠ Не снялось — строка в журнал; пара осталась в очереди, следующий заход
    возьмёт её снова.
    """
    site_id = int(profile.get('site_id') or 0)
    girl = str(profile.get('profile_id') or profile.get('login') or '').strip()
    driver = site_registry_chat(presence)
    try:
        if (girl, str(uid)) not in await driver.required_pairs(site_id, presence, girl):
            return
        error = await driver.required_skip(site_id, presence, girl, uid)
    except Exception as e:
        error = str(e)

    await log_write(int(profile['id']), 'fail' if error else 'info',
                    f'Catch Up {uid}: пропуск не удался ({error})' if error
                    else f'Catch Up {uid}: задание пропущено — {why}')


async def _followup_limits(site_id: int) -> tuple[int, int]:
    """Потолок повторов подряд и пауза между ними (в секундах)."""
    try:
        cap = max(0, int(await site_seconds(site_id, ANSWER_FOLLOWUPS_SETTING)))
        gap = max(0, int(await site_seconds(site_id, ANSWER_FOLLOWUP_GAP_SETTING))) * 60
    except Exception as e:
        logger_info(f'[dating] пределы повторов Catch Up не прочитались: {e}')
        cap, gap = ANSWER_FOLLOWUPS_DEFAULT, ANSWER_FOLLOWUP_GAP_DEFAULT * 60

    return cap, gap


async def _followup_state(profile_id: int, uid: str) -> dict:
    """Чья реплика последняя, сколько наших повторов после его слова, сколько тишины.

    ⚠ Повтором считается каждая наша реплика после его последней, **кроме
    первой** — первая и есть ответ ему. ⚠ Отражения из панели не считаются:
    наша реплика лежит дважды (`message_twin_skip`).
    ⚠ Быстрая строка не повтор и не «наше последнее слово»: шаблонное «hi» не
    съедаёт квоту повторов и не выдаёт тишину за разговор
    (`chat_quick.py`).
    """
    async with mysql_get_db_async() as db:
        his = (await message_heard_last(db, int(profile_id), str(uid)))['at']

        await db.execute(
            'SELECT COUNT(*) AS n, MAX(m.created_at) AS at,'
            '       TIMESTAMPDIFF(SECOND, MAX(m.created_at), NOW()) AS quiet'
            '  FROM message m'
            " WHERE m.profile_id = %s AND m.sender_uid = %s AND m.direction = 'out'"
            "   AND m.source <> 'quick'"
            '   AND (%s IS NULL OR m.created_at > %s)'
            + message_twin_skip('m'),
            (int(profile_id), str(uid), his, his))
        ours = (await db.fetchone()) or {}

    n = int(ours.get('n') or 0)

    return {'ours_last': n > 0,
            'empty': n == 0 and his is None,
            'followups': max(0, n - 1),
            'quiet_sec': int(ours.get('quiet') or 0)}
