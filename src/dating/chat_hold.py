"""Постоянное присутствие в чате: держим сокет каждой учётки, а не подключаемся на минуту.

Зачем это отдельная работа. Сообщение сайт отдаёт **только тому, кто в этот момент
держит соединение**. Проверено на живых учётках: письмо дошло до сайта, но пока
сокета не было, оно легло в раздел «Missed chat» кабинета, а очередь чата осталась
пустой (`notSendMessages: []`). Пропущенное в чат не возвращается — значит принимать
можно ровно столько, сколько держишь соединение.

HTTP-опрос (`presence`) даёт «на сайте», но не «в чате»: это разные состояния
на стороне сайта, и одно другим не заменяется.

Цена мала: соединение стоит десятки килобайт против ~143 МБ за вкладку Chromium,
поэтому двести учёток укладываются в единицы мегабайт и держатся одним процессом.

**Список учёток перечитывается на ходу.** Держатель живёт часами, а анкеты заводят и
удаляют в это же время; без пересмотра новая учётка ждала бы конца смены. Поэтому
раз в `CHAT_HOLD_RESCAN_SEC` список сверяется с базой: появившиеся берутся в
работу, исчезнувшие отпускаются.

Обрыв — обычное дело, а не ошибка: сайт рвёт соединение сам, токены в адресе
протухают после нового входа. Поэтому переподключение с нарастающей паузой, а адрес
пересниматься браузером — но не чаще, чем раз в `CHAT_HOLD_RECAPTURE_SEC`:
каждый перехват это открытая вкладка, и частить ими дороже, чем подождать.
"""

import asyncio
import time

from logging_.logging_ import logger_exception, logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.auto import AUTO_PERIOD_SEC, auto_round
from src.dating.chat_history import chat_history_heard, chat_history_said
from src.dating.chat_live import chat_live_run
from src.dating.chat_missed import chat_missed_check
from src.dating.feed import feed_done, feed_write
from src.dating.shift_rounds import SHIFT_ROUNDS
from src.dating.round import (round_loop, round_slot_due, round_slot_mark, round_slot_release)
from src.dating.message_vision import message_vision_run
from src.dating.chat_panel import (CHAT_PANEL_NEW_SEC, CHAT_PANEL_ROUND_DAYS,
                                          chat_panel_import)
from src.dating.ready import (READY_PASSWORD_SETTING, ready_check,
                                     ready_transport, ready_write)
from src.dating.site_setting import site_seconds, site_settings
from src.dating.socket_ import socket_write
from src.rhapsody.rhapsody_api import rhapsody_api_error_write
from src.dating.site_presence import site_presence
from src.dating.chat import chat_listen
from src.dating.presence import presence_beat, presence_ready
from src.dating.ws import ws_capture

# Как часто сверять список учёток с базой.
CHAT_HOLD_RESCAN_SEC = 60

# Как часто круг импорта переписки просыпается и смотрит, кому пора.
#
# ⚠ Это **тик круга**, а не частота импорта: та своя у каждого сайта (настройка
# `chat_check_every`). Тик мельче самой частой настройки, иначе «каждые
# пятнадцать секунд» превратилось бы в «пятнадцать секунд плюс тик».
#
# ⚠⚠ Пятнадцать, а не минута, и довод замерен. Прежде здесь стояло 60, потому
# что заход шёл **сценарием** — живой браузер у соседа, ~40 секунд на сайт. У
# сайта с заведённой панелью дорога другая: обычные HTTP-запросы по
# удерживаемой сессии, и три подряд захода Step2Love на проде 03.11.2026 дали
# **1417, 1378 и 1284 мс**. Тик в минуту означал бы, что входящая реплика ждёт
# ответа до минуты там, где забор стоит полторы секунды.
#
# ⚠⚠ Пять, а не пятнадцать — 30.11.2026: Ladadate считает чат пропущенным, если
# девушка ответила на первое его сообщение позже ~40 секунд, а при заборе раз в
# 45 с плюс тик 15 реплика доезжала к нам в среднем через 30 с (90-я доля — 56 с).
# Сайту ставится `chat_check_every` = 10, и тик обязан быть мельче.
# ⚠ 01.12.2026 — забор раз в 5 с (ответ агента обязан уложиться в ~40 с сайта
# целиком, и забор съедал из них до 13), тик опущен до двух.
CHAT_IMPORT_TICK_SEC = 2

# Настройка сайта с частотой импорта. Ключ — в `SITE_KNOWN`.
CHAT_IMPORT_SETTING = 'chat_check_every'

# Полный заход забора — вся переписка за сутки — не чаще раза в этот срок; между
# ними заход пишет только новое (`chat_panel.CHAT_PANEL_NEW_SEC`). ⚠ Полный
# подбирает реплику, которую панель показала с опозданием больше окна.
CHAT_PANEL_FULL_EVERY_SEC = 600

# Слот «полный заход у сайта был».
CHAT_PANEL_FULL_KEY = 'dating:chat:import:full:{id}'

# Отметка «у этого сайта только что забирали». Живёт в Redis ровно столько, сколько
# сказано настройкой, — по её истечению круг и понимает, что пора снова.
CHAT_IMPORT_KEY = 'dating:chat:import:site:{id}'

# Пауза после обрыва: от секунд до минуты. Растёт, пока не выйдет соединение —
# сайт, который рвёт связь, не станет добрее от того, что мы стучимся чаще.
CHAT_HOLD_BACKOFF_MIN = 5
CHAT_HOLD_BACKOFF_MAX = 60

# Сколько неудач подряд терпим, прежде чем пересниматьадрес сокета браузером.
CHAT_HOLD_FAIL_LIMIT = 3

# Не чаще этого перехватываем адрес одной учётки: перехват открывает вкладку.
CHAT_HOLD_RECAPTURE_SEC = 600

# Как часто подтверждать присутствие в чате. Пятнадцать секунд — ритм самой
# страницы сайта; реже сайт считает учётку ушедшей и перестаёт слать ей что-либо.
CHAT_HOLD_BEAT_SEC = 15

# Сколько heartbeat'ов разом: запрос идёт ~0.6 с, значит двести учёток за 15
# секунд требуют девяти параллельных — берём с запасом.
CHAT_HOLD_BEAT_PARALLEL = 16

# Сколько ждём, пока отменённые служебные задачи уберут за собой. Уборка у них —
# запросы к соседу (закрыть вкладку Chromium), и им нужно время; но зависший сосед
# не имеет права держать конец смены вечно: за ней стоит очередь со следующей.
CHAT_HOLD_SHUTDOWN_SEC = 60

# За сколько секунд до конца смены переставать начинать новые ответы.
#
# ⚠ 08.12.2026, LadaDate (Олена → Фил): реплика мужчины пришла прямо перед концом
# смены; ответ уже шёл, когда смену отменили — реплика потерялась, и следующая смена
# взяла её лишь через три минуты. Человек написал «Are you here?». Ответ агента —
# десятки секунд LLM и отправки: тик, начатый на исходе, не успевает. Пара остаётся
# без ответа (`answer_tried_at` остаётся NULL), и следующая смена её подбирает —
# отбор смотрит на последнюю строку диалога, а не на возраст смены.
CHAT_HOLD_NO_NEW_ASK_SEC = 90

# Сколько ждём на конце смены идущую работу ответов, прежде чем отменять круги.
#
# ⚠ Ожидание ограничено: смена обязана кончиться, за ней стоит очередь со следующей.
# 120 секунд — больше самого длинного круга ответов (до AUTO_PER_PROFILE = 2
# разговоров, десятки секунд каждый); не уложился — отменим, пара останется без
# ответа, подберёт следующая смена. Место в таймауте задачи смены:
# `worker_shift_enqueue` даёт hold + 600 секунд, слив (120) плюс `_service_wait`
# (60) в него вкладываются с большим запасом.
CHAT_HOLD_DRAIN_SEC = 120

# ⚠⚠ Замок захода ответов: круг зовут **двое** — свой цикл по тику и побудка
# импорта (`_answer_wake`), привёзшая свежую реплику. Без замка два захода в
# одну секунду спросили бы агента дважды об одном и том же: отметку попытки
# ставит сам `answer_run`, но ставит он её **после** ответа агента, а не до.
#
# ⚠ Занятый замок — повод **пропустить** заход, а не встать в очередь:
# дождавшийся прошёлся бы ровно по тому, что первый только что разобрал.
_answer_lock = asyncio.Lock()

# Побудка ответов по сайту: идёт ли сейчас и просили ли повторить (`_answer_wake`).
_wake_running: set[int] = set()
_wake_again: set[int] = set()
_wake_tasks: set = set()

# Врата конца смены: с какого момента переставать начинать новые ответы — момент на
# `time.monotonic()`. `None` — смена не идёт, ответы разрешены всегда (одноразовые
# вызовы, тесты). `chat_hold_run` ставит их на старте: последние
# `CHAT_HOLD_NO_NEW_ASK_SEC` секунд до срока. ⚠ Идущий круг при этом разрешено
# кончить — останавливают только «новые» ответы.
_answers_quiet_from: float | None = None


# ⚠⚠ Замок забора переписки — **по сайту**: забор зовут двое, круг по тику и
# живой сокет сайта (`chat_live.py`), и два забора одного сайта в одну секунду
# записали бы одно и то же наперегонки, а отметки диалогов поставил бы тот, кто
# кончил вторым. Занятый замок — повод не ждать, а пометить сайт «повторить»:
# реплика могла прийти, когда идущий забор уже прошёл её диалог.
_chat_locks: dict = {}
_chat_again: set = set()
# Фоновые заборы сайтов (`_chat_import_round`): ссылка держит задачу от
# сборщика мусора, как `_wake_tasks`.
_chat_tasks: set = set()


async def chat_hold_run(seconds: float) -> dict:
    """Держит сокеты всех готовых учёток заданное время.

    Args:
        seconds: сколько работать. По исходу соединения закрываются — смену
            перезапустит очередь, и код обновится вместе с ней.

    Returns:
        dict: `profiles` — сколько учёток держали, `saved` — сколько сообщений
        записали, `sec` — сколько отработали.
    """
    global _answers_quiet_from

    deadline = time.monotonic() + float(seconds)
    # ⚠ Врата конца смены (08.12.2026, LadaDate): в последние
    # `CHAT_HOLD_NO_NEW_ASK_SEC` секунд до срока круг ответов и побудки перестают
    # начинать новые ответы — ответ агента не успевает, а пара без ответа
    # подбирается следующей сменой. Идущую работу ждёт слив (`_answers_drain`).
    _answers_quiet_from = deadline - CHAT_HOLD_NO_NEW_ASK_SEC
    holders: dict[int, dict] = {}
    counters: dict[int, int] = {}

    logger_info(f'[dating] держатель чата запущен на {int(seconds)} с')

    # Присутствие держим отсюда, а не со страницы админки. Сайт считает учётку в
    # чате не по открытому сокету, а по heartbeat: пока его слала только открытая
    # вкладка `/admin/dating`, сокет молчал и умирал через полторы минуты — то
    # есть чат работал ровно пока человек смотрел на экран.
    beat = asyncio.create_task(_presence_loop(deadline))

    # Автоответ — основной путь, а кнопка на странице запасной: анкету заводят,
    # чтобы она разговаривала сама. Отдельной задачей, потому что её ритм свой:
    # раз в минуту, по ограничению сайта, и он не должен тормозить приём.
    answer = asyncio.create_task(_answer_loop(deadline))

    # Входящие из панели агентства. ⚠ **Единственный источник сообщений там, где у
    # сайта нет сокета** (Ladadate): без этого круга они приходили только по кнопке
    # «Забрать сообщения», то есть пока человек смотрит на экран.
    chat = asyncio.create_task(_chat_import_loop(deadline))

    # Живое соединение с чатом сайта (`chat_live.py`): у сайта, чей сервер сам
    # шлёт события (Luxee), забор зовётся сразу на новой реплике, а не по тику.
    # ⚠ Ускорение, а не замена: круг выше остаётся страховкой.
    live_chat = asyncio.create_task(chat_live_run(deadline, _chat_live_sites, _chat_wake))

    # Остальные круги — каждый своей задачей: ни один не ждёт соседа.
    tasks = [beat, answer, chat, live_chat,
             *(asyncio.create_task(one.loop(deadline)) for one in SHIFT_ROUNDS)]

    try:
        while time.monotonic() < deadline:
            profiles = await _profiles_ready()
            _holders_sync(holders, counters, profiles, deadline)
            # Снимок для страницы «Сокеты»: держатели живут в памяти этого
            # процесса, а панель — отдельный, и другого канала между ними нет.
            socket_write(holders, counters, deadline - time.monotonic())

            await asyncio.sleep(min(CHAT_HOLD_RESCAN_SEC,
                                    max(1.0, deadline - time.monotonic())))
    finally:
        # ⚠⚠ Слив конца смены (08.12.2026, LadaDate): прежде чем отменять круги,
        # даём идущей работе ответов кончить — текущему кругу круга ответов и
        # идущим побудкам. Отменить сразу — и ответ погибнет посреди LLM-вызова,
        # пара останется без ответа, подберёт её следующая смена. Ждём до
        # `CHAT_HOLD_DRAIN_SEC`: смена обязана кончиться.
        await _answers_drain(answer, *_wake_tasks)
        # Врата — состояние процессное: сбрасываем, чтобы следующая смена не
        # унаследовала окно прежней. Побудки, не уложившиеся в слив (потолок),
        # отменяем — смена не оставляет после себя задач, а пары остаются без
        # ответа, и следующая их подберёт.
        _answers_quiet_from = None
        for task in set(_wake_tasks):
            task.cancel()
        for task in tasks:
            task.cancel()
        for held in holders.values():
            held['task'].cancel()
        # Ждём отмены: без этого соединения закрываются уже после выхода, и в
        # логе появляется хвост из «Task was destroyed but it is pending».
        await asyncio.gather(*(held['task'] for held in holders.values()),
                             return_exceptions=True)
        # ⚠ Ждать надо **все** отменённые задачи, а не часть: не дождавшаяся
        # закрывается уже после выхода, и в логе остаётся хвост из «Task was
        # destroyed but it is pending». Поэтому список один на отмену и ожидание.
        await _service_wait(*tasks)

    saved = sum(counters.values())
    logger_info(f'[dating] держатель чата закончил: учёток {len(counters)}, сообщений {saved}')

    return {'profiles': len(counters), 'saved': saved, 'sec': int(seconds)}


async def chat_hold_profile(profile: dict, presence: dict, site_url: str,
                                   deadline: float, counters: dict) -> None:
    """Держит сокет одной учётки до срока, переподключаясь после обрывов.

    Обрыв не считается ошибкой: сайт рвёт связь сам, и единственная разумная
    реакция — подождать и подключиться снова. Ошибкой становится череда неудач,
    и лечится она свежим адресом сокета.
    """
    profile_id = int(profile['id'])
    backoff = CHAT_HOLD_BACKOFF_MIN
    fails = 0
    captured_at = 0.0

    while time.monotonic() < deadline:
        left = deadline - time.monotonic()
        result = await chat_listen(profile, seconds=left, presence=presence)
        counters[profile_id] = counters.get(profile_id, 0) + int(result.get('saved') or 0)

        if not result.get('error'):
            # Соединение закрылось само и без жалоб — обычный обрыв, начинаем заново.
            fails, backoff = 0, CHAT_HOLD_BACKOFF_MIN
        else:
            fails += 1
            logger_info(f"[dating] чат #{profile_id}: обрыв ({fails}) — {result['error'][:120]}")

        if fails >= CHAT_HOLD_FAIL_LIMIT and \
                time.monotonic() - captured_at > CHAT_HOLD_RECAPTURE_SEC:
            captured_at = time.monotonic()
            fails = 0
            profile = await _profile_row(profile_id) or profile
            url = await ws_capture(profile, presence, site_url)
            # Пустой ответ — неудача перехвата, а не «адреса больше нет». Затереть
            # им прежний значило бы обречь учётку на «нужен вход» до конца смены,
            # даже когда старый адрес ещё работал.
            if url:
                profile = {**profile, 'ws_url': url}
            logger_info(f"[dating] чат #{profile_id}: адрес сокета "
                        f"{'обновлён' if url else 'снять не вышло'}")
            # Череда неудач — это уже не рабочий обрыв, а поломка: она уходит во
            # вкладку «Ошибки» страницы браузера, где её ищут вместе с остальными.
            await _error_write(profile_id, profile.get('login', ''),
                               'чат не поднимается: '
                               + ('адрес сокета переснят' if url else 'адрес сокета снять не вышло'),
                               result.get('error', ''))

        await asyncio.sleep(min(backoff, max(0.0, deadline - time.monotonic())))
        backoff = min(backoff * 2, CHAT_HOLD_BACKOFF_MAX)


async def _service_wait(*tasks) -> None:
    """Дожидается отменённых служебных задач — так же, как выше дожидаются держатели.

    Отменить мало: у круга восстановления после отмены есть работа. Он ловит
    `CancelledError` посреди входа и закрывает за собой вкладку Chromium (~143 МБ),
    а это HTTP-запрос к соседу. Уйди смена отсюда сразу, `asyncio.run` воркера
    своим `_cancel_all_tasks` отменил бы ту же задачу **второй раз** — ровно посреди
    уборки, — и вкладка пережила бы смену, которая её открыла. Пул общий с соседом,
    и такие вкладки копятся от смены к смене.

    Потолок обязателен: уборка стучится к соседу, а он может и не ответить. Ждать
    его бесконечно значило бы не закончить смену, а за ней стоит следующая.
    """
    try:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True),
                               CHAT_HOLD_SHUTDOWN_SEC)
    except (asyncio.TimeoutError, TimeoutError):
        # Не дождались — уходим всё равно: смена обязана кончиться. Оставшееся
        # доотменит `asyncio.run`, и хвост в логе честнее запертой очереди.
        logger_info(f'[dating] служебные задачи не убрались за '
                    f'{CHAT_HOLD_SHUTDOWN_SEC} с — заканчиваю смену')


async def _answers_drain(*tasks) -> None:
    """Ждёт идущую работу ответов перед концом смены.

    Args:
        tasks: задача круга ответов и идущие побудки — снимок `_wake_tasks` на
            момент слива.

    ⚠⚠ 08.12.2026, LadaDate: смена раньше отменяла всё по сроку, и идущий ответ
    погибал посреди LLM-вызова — реплика терялась. Теперь ждём до
    `CHAT_HOLD_DRAIN_SEC`; не уложившееся отменим — пара останется без ответа,
    подберёт следующая смена. Потолок обязателен: за сменой стоит очередь со
    следующей, и висеть вечно она не имеет права.
    """
    running = [task for task in tasks if not task.done()]
    if not running:
        return

    _, pending = await asyncio.wait(running, timeout=CHAT_HOLD_DRAIN_SEC)

    if pending:
        logger_info(f'[dating] {len(pending)} задач ответов не уложились в '
                    f'{CHAT_HOLD_DRAIN_SEC} с — заканчиваю смену; пары останутся без '
                    f'ответа, следующая их подберёт')


def _holders_sync(holders: dict, counters: dict, profiles: list, deadline: float) -> None:
    """Приводит набор держателей в соответствие списку учёток из базы.

    Сверяется не только состав, но и адрес сокета: новый вход выдаёт новый адрес,
    а держатель, не заметив этого, продолжал бы висеть на прежнем. Соединение при
    этом выглядит живым — сайт его не рвёт, просто перестаёт слать по нему что-либо.

    ⚠ **Держим только тех, у кого есть адрес сокета.** «Готова к работе» и «есть что
    держать» — разные вещи, и с появлением сценарного транспорта они разошлись:
    анкета Ladadate готова работать (сценарий войдёт сам), но сокета у её сайта нет
    вовсе, и держать нечего.

    Поймано по логу: отбор стал отдавать все готовые анкеты, держатель честно полез
    подключаться к каждой и выдал **264 жалобы «адрес сокета не снят» за десять
    минут**. Работе это не мешало, но такой лог нельзя читать — а читают его именно
    тогда, когда что-то сломалось.
    """
    fresh = {int(item['profile']['id']): item
             for item in profiles
             if str(item['profile'].get('ws_url') or '').strip()}

    for profile_id, held in list(holders.items()):
        item = fresh.get(profile_id)
        gone = item is None
        moved = not gone and str(item['profile'].get('ws_url') or '') != held['ws_url']
        if gone or moved or held['task'].done():
            held['task'].cancel()
            holders.pop(profile_id, None)
            if moved:
                logger_info(f'[dating] чат #{profile_id}: адрес сокета сменился, переподключаюсь')

    for profile_id, item in fresh.items():
        if profile_id in holders:
            continue
        holders[profile_id] = {
            'ws_url': str(item['profile'].get('ws_url') or ''),
            # Логин кладём сюда же: снимок читает страница, а лезть за именем в
            # базу по каждой строке значило бы сотню запросов на один показ.
            'login': str(item['profile'].get('login') or ''),
            'task': asyncio.create_task(
                chat_hold_profile(item['profile'], item['presence'], item['site_url'],
                                         deadline, counters)),
        }
        logger_info(f"[dating] чат #{profile_id} ({item['profile']['login']}): взят в работу")


async def _profiles_ready() -> list[dict]:
    """Учётки, с которыми есть смысл работать, и настройка их сайта.

    ⚠ **Отбор больше не по «снят вход».** Прежде стояло `storage_state IS NOT NULL`
    — верно для сокетного сайта (без входа нет адреса сокета), но у Ladadate сокета
    нет вовсе: там пишут сценарием, который входит сам, каждый раз заново. Из 24
    анкет Ladadate воркер видел **ноль**, и понять это по панели было нельзя.

    Теперь берём всех, кого ведут (`enabled`), а годность считаем по транспорту
    сайта (`ready.py`) и **тут же пишем** в `can_work`: круг всё равно
    обходит эти анкеты, и отдельный обход ради пересчёта был бы вторым проходом по
    той же таблице.

    Условие `enabled` — в SQL, а годность — в Python, и это не небрежность:
    `enabled` ставит человек, он в базе всегда свежий; годность зависит от настройки
    сайта, а та живёт у соседа и читается по сайту, а не по анкете.
    """
    async with mysql_get_db_async() as db:
        # ⚠ Адрес сайта — **левым** join-ом к снимку (`site_`), а не
        # обычным: строка снимка появляется сверкой с соседом, и анкета сайта,
        # который ещё не сверяли, иначе выпала бы из работы целиком. Прежде
        # адрес брался из карточки соседа, и для этого её и спрашивали.
        await db.execute(
            'SELECT p.id, p.login, p.site_id, p.storage_state, p.ws_url, '
            '       p.auto_answer, p.auto_answer_only, p.enabled, p.can_work, '
            # ⚠ Номер анкеты на сайте: им ключуются факты у соседа
            # (`agent_site_uid`). Забудь его здесь — и факты всех девушек
            # легли бы в один документ.
            '       p.profile_id, '
            '       p.work_reason, p.role, p.profile, '
            '       p.password <> %s AS has_password, '
            '       COALESCE(s.url, %s) AS site_url '
            '  FROM profile p '
            '  LEFT JOIN site s ON s.site_id = p.site_id '
            ' WHERE p.enabled = 1 ORDER BY p.id', ('', ''))
        rows = await db.fetchall()

    # Описание сайта — по разу на сайт, а не на анкету: сайтов единицы, анкет
    # сотни, и сотня одинаковых чтений на каждый круг была бы работой впустую.
    sites: dict[int, dict] = {}
    # Настройки сайта и общий пароль — по разу на сайт, не на анкету: сайтов
    # единицы, анкет сотни.
    settings: dict[int, dict] = {}
    site_passwords: dict[int, str] = {}
    ready = []
    for row in rows or []:
        site_id = int(row['site_id'])
        if site_id not in sites:
            # ⚠⚠ **Описание берём у себя, а не у соседа.** Этот отбор зовут три
            # петли держателя — присутствие раз в 15 секунд, главный цикл и
            # автоответ раз в минуту, — и каждая спрашивала карточку сайта
            # ручкой `GET /api/browser/site/{id}`. По журналу прода: 412
            # обращений в час на сайт ради трёхсот байт, не менявшихся пять дней.
            #
            # Хуже цены зависимость: сосед лежит — встаёт чат, хотя отправка
            # идёт нашей ручкой по нашим cookie и браузера не касается вовсе.
            sites[site_id] = await site_presence(site_id)
            settings[site_id] = await site_settings(site_id)
            site_passwords[site_id] = str(
                (settings[site_id] or {}).get(READY_PASSWORD_SETTING) or '')

        presence = sites[site_id]

        # Готовность считаем и записываем всегда — даже для той анкеты, которую
        # дальше не возьмём. ⚠ Иначе причина «нет пароля» не появилась бы в панели
        # никогда: анкета молча выпадала бы из отбора, как это и было с Ladadate.
        state = ready_check(
            {**row, 'password': '1' if row.get('has_password') else ''},
            ready_transport(presence, settings.get(site_id) or {}),
            site_passwords.get(site_id, ''))
        await ready_write(int(row['id']), state)

        if not state['can']:
            continue

        # Опрос присутствия — условие только для сокетного пути: у сценарного сайта
        # его может не быть вовсе, а работать с анкетой это не мешает.
        #
        # ⚠ Спрашиваем **и свою настройку сайта** (`site_id`), а не только описание
        # соседа: сайт, присутствие которого настроено у нас, иначе выпадал бы из
        # держателя — при том что в сети он держится исправно.
        if row.get('storage_state') and not await presence_ready(
                presence, int(row['site_id'])):
            continue

        # ⚠ Выключенные анкеты **остаются в списке**, и это не недосмотр: держать
        # их сокет надо — входящие принимаются и у выключенной (`dating.md`, §5.10).
        # Отсеивает их круг автоответа, а не этот отбор.
        profile = {'id': row['id'], 'login': row['login'], 'site_id': row['site_id'],
                   'storage_state': row['storage_state'], 'ws_url': row['ws_url'],
                   'auto_answer': row['auto_answer'],
                   'auto_answer_only': row['auto_answer_only'],
                   'enabled': row['enabled'], 'role': row['role'],
                   'profile_id': row['profile_id'],
                   'profile': row['profile']}
        ready.append({'profile': profile, 'presence': presence,
                      # ⚠ Адрес — из нашего снимка списка сайтов, а не из карточки
                      # соседа: снимок и заведён затем, чтобы раздел не зависел от
                      # него в мелочах (`api.md`, §3.5). Пустой снимок — не беда:
                      # `base` описания говорит то же самое.
                      'site_url': str(row.get('site_url')
                                      or presence.get('base') or '')})

    return ready


async def _presence_loop(deadline: float) -> None:
    """Держит «я в чате» у всех учёток, пока идёт смена.

    Один запрос на учётку, а не полный опрос: двести анкет раз в 15 секунд — это
    13 запросов в секунду вместо сорока. Статус и счётчики обновляет страница,
    когда её открывают; здесь важен только сам факт присутствия.
    """
    limit = asyncio.Semaphore(CHAT_HOLD_BEAT_PARALLEL)

    async def beat(item):
        async with limit:
            await presence_beat(item['profile'], item['presence'])

    while time.monotonic() < deadline:
        try:
            profiles = await _profiles_ready()
            if profiles:
                await asyncio.gather(*(beat(item) for item in profiles), return_exceptions=True)
        except Exception as e:
            # Своя обёртка, не `round_loop`: присутствие спит **после**
            # работы — оно нужно с первой секунды смены, а не через тик.
            logger_exception(f'[dating] присутствие: {e}', exc=e)

        await asyncio.sleep(min(CHAT_HOLD_BEAT_SEC,
                                max(1.0, deadline - time.monotonic())))


async def _answer_loop(deadline: float) -> None:
    """Отвечает за анкеты, у которых включён автоответ.

    Список перечитывается каждый круг: анкеты подключают и отключают на ходу, а
    флаг автоответа переключают прямо в карточке — читать его один раз значило бы
    узнать о выключении только к концу смены.

    ⚠⚠ Заход берёт **общий замок** `_answer_lock`: кроме этого цикла круг зовёт
    побудка импорта (`_answer_wake`), и два захода в одну секунду спросили бы
    агента дважды об одной и той же реплике.
    """

    async def body() -> None:
        if _answers_quiet():
            # ⚠ Последние 90 секунд до конца смены: новый ask не начинаем — ответ
            # агента это десятки секунд и не успевает (08.12.2026, LadaDate). Пара
            # останется без ответа, подберёт её следующая смена; идущий круг при
            # этом разрешено кончить (слив, `_answers_drain`).
            return

        if _answer_lock.locked():
            # Заход уже идёт — этот тик пропускаем. Ждать очереди нельзя:
            # дождавшийся выполнился бы сразу после текущего и прошёлся бы по
            # уже разобранному.
            return

        async with _answer_lock:
            profiles = await _profiles_ready()
            if profiles:
                await auto_round(profiles)

    await round_loop(deadline, AUTO_PERIOD_SEC, 'автоответа', body)


async def _answer_wake(site_id: int) -> None:
    """Зовёт круг ответов сразу — импорт привёз свежую реплику.

    Args:
        site_id: сайт, чей импорт сработал.

    ## ⚠⚠ Зачем, если круг и так ходит раз в минуту

    Затем, что минута здесь решает. Замер прода 09.11.2026, пара
    Vironika → Lance: он дописал в 19:49:17, импорт забрал в 19:49:38, а круг
    ответов проснулся **в 19:50:10** — тридцать одна секунда ожидания просто
    потому, что тик попал в паузу. Агент ответил за 22 секунды, и к 19:50:32
    чат Step2Love был уже закрыт: он живёт, пока собеседник сидит в окне.

    Из семидесяти пяти секунд работой были двадцать две; остальное — сон
    кругов, и половину этого сна снимает побудка.

    ⚠ Будим **по сайту**, чей импорт сработал: анкеты прочих сайтов к этой
    реплике отношения не имеют, а заход по ним стоит отбора и запросов к базе.

    ⚠ Отказ не роняет импорт: круг ответов — его сосед, а не часть. Своих
    неудач он пишет сам (`round_loop` журналит их у цикла).
    """
    if _answers_quiet():
        # ⚠ Смена кончается: новый ask не начинаем — пара останется без ответа,
        # подберёт её следующая смена (08.12.2026, LadaDate). Идущие побудки при
        # этом дожидаются слив (`_answers_drain`).
        return

    # ⚠⚠ Общий замок круга здесь **не берётся** (01.12.2026): прежде занятый
    # замок значил «пропустить», и свежая реплика ждала, пока круг пройдёт чужие
    # разговоры, — до минуты (Olena ↔ Frank C, 30.11 22:00, 66 с). Двойной ответ
    # одной анкете теперь держит замок на анкету (`auto._profile_locks`).
    # ⚠ Побудка сайта одна за раз: пришла вторая, пока идёт первая, — сайт
    # метится «ещё раз», и заход повторится сразу, а не через тик.
    if int(site_id) in _wake_running:
        _wake_again.add(int(site_id))
        return

    _wake_running.add(int(site_id))
    try:
        while True:
            _wake_again.discard(int(site_id))
            profiles = [one for one in await _profiles_ready()
                        if int(one['profile'].get('site_id') or 0) == int(site_id)]
            if profiles:
                await auto_round(profiles)
            # ⚠⚠ Окно открылось посреди круга — второй round не начинаем: идущий
            # уже дождались сливом, остаток оставим следующей смене (она подберёт
            # пару: отбор смотрит на неотвеченные, а не на метки).
            if _answers_quiet() or int(site_id) not in _wake_again:
                break
    except Exception as e:
        logger_exception(f'[dating] побудка ответов сайта #{site_id}: {e}', exc=e)
    finally:
        _wake_running.discard(int(site_id))


async def _chat_import_loop(deadline: float) -> None:
    """Забирает входящие из панели агентства — по каждому сайту в свой срок.

    ⚠ **Частота своя у каждого сайта** (настройка `chat_check_every`): прогон стоит
    сорока секунд живого браузера и вкладки в общем пуле соседа, и одному сайту
    хватает часа, а другому нужны пять минут.

    ⚠ **Когда ходили — помним в Redis, а не в памяти процесса.** Смена держателя
    перезапускается (свой срок, перезапуск воркера, деплой), и память процесса
    сбрасывалась бы вместе с ней: после каждого перезапуска импорт шёл бы заново,
    независимо от настройки. На живой установке это десятки лишних прогонов в день.

    Сайты обходятся **по одному, последовательно**: каждый прогон открывает вкладку
    Chromium у соседа, и пять сайтов разом уронили бы его пул. Тот же порядок, что
    у круга восстановления входов, и по той же причине.
    """
    await round_loop(deadline, CHAT_IMPORT_TICK_SEC,
                            'импорта переписки', _chat_import_round)


async def _chat_import_round() -> list:
    """Один обход сайтов: у кого срок вышел — забираем **своей задачей на сайт**.

    ⚠⚠ Задачей, а не `await` по очереди (02.12.2026): забор Luxee идёт
    десятки секунд (по запросу `/chats/` на каждую из 11 девушек плюс сокет), и
    LadaDate за ним в очереди забиралась раз в 25–50 секунд вместо пяти —
    реплика доезжала через 30–44 с, и при ответе агента за 40 с панель
    засчитывала пропуск (Henry 18:10, Frode 18:17). Наложения заходов одного
    сайта нет и так: его держит замок `_chat_import_site`.

    Returns:
        list: заведённые задачи — круг их не ждёт, ждут тесты.
    """
    started = []
    for site_id in await _chat_sites():
        every = await site_seconds(site_id, CHAT_IMPORT_SETTING)
        if not every:
            continue

        if not _chat_due(site_id, int(every)):
            continue

        # Отметку ставим **до** прогона, а не после: он длится минуту, и следующий
        # тик круга завёл бы второй, пока идёт первый. Тот же приём, что у сторожа
        # фоновых обновлений списков (`people.py`).
        _chat_mark(site_id, int(every))

        task = asyncio.create_task(_chat_import_safe(site_id))
        _chat_tasks.add(task)
        task.add_done_callback(_chat_tasks.discard)
        started.append(task)

    return started


async def _chat_import_safe(site_id: int) -> None:
    """Забор сайта фоновой задачей: отказ — в журнал, а не в никуда.

    ⚠ `round_loop` ловил исключения сам, пока забор шёл внутри него; у фоновой
    задачи ловить некому, и необработанный отказ ушёл бы только в «Task
    exception was never retrieved».
    """
    try:
        await _chat_import_site(int(site_id))
    except Exception as e:
        logger_exception(f'[dating] забор переписки сайта #{site_id}: {e}', exc=e)


async def _chat_import_site(site_id: int) -> None:
    """Забор переписки одного сайта — общий для круга по тику и живого сокета.

    ⚠ Замок на сайт (`_chat_locks`): занят — сайт метится «повторить», и
    идущий забор пройдёт ещё раз сразу по окончании, а не через тик.
    """
    lock = _chat_locks.setdefault(int(site_id), asyncio.Lock())
    if lock.locked():
        _chat_again.add(int(site_id))
        return

    async with lock:
        while True:
            _chat_again.discard(int(site_id))
            await _chat_import_site_once(site_id)
            if int(site_id) not in _chat_again:
                break


async def _chat_wake(site_id: int) -> None:
    """Живой сокет сайта увидел новое — забрать сейчас, не дожидаясь тика."""
    try:
        await _chat_import_site(int(site_id))
    except Exception as e:
        logger_info(f'[dating] забор по сигналу сокета сайта #{site_id}: {e}')


async def _chat_import_site_once(site_id: int) -> None:
    """Один забор сайта: импорт, доклад соседу, лента, побудка ответов."""
    # ⚠ В ленту пишем **до** захода и **всегда**, а не только при добыче.
    # Прежде строка появлялась, лишь когда что-то привезли, — а привозить чаще
    # всего нечего, и чат в ленте не показывался вовсе: человек видел там одну
    # почту и решил, что переписка не забирается. Теперь заход виден так же,
    # как заход за письмами: «иду» → тот же ряд заменяется итогом.
    # ⚠ Без многоточия: оно читается как обрезанный текст, а не как «идёт».
    started = feed_write(site_id, 'chat', 'Забираю переписку из панели')

    # ⚠ Сбой Redis — полный заход (`unknown=True`): лишняя запись дешевле
    # потерянной реплики.
    full = round_slot_due(CHAT_PANEL_FULL_KEY, site_id, 'полного забора переписки',
                          unknown=True, every=CHAT_PANEL_FULL_EVERY_SEC)
    if full:
        round_slot_mark(CHAT_PANEL_FULL_KEY, site_id, CHAT_PANEL_FULL_EVERY_SEC,
                        'полного забора переписки')

    result = await chat_panel_import(site_id, CHAT_PANEL_ROUND_DAYS,
                                     0 if full else CHAT_PANEL_NEW_SEC)

    # ⚠⚠ **Доклад сказанного мимо нас — отдельным шагом и до разбора
    # итога.** Он спрашивает базу, а не привезённое, и потому не зависит
    # от того, чем кончился заход: строка, легшая в прошлый раз, созрела
    # для доклада именно сейчас (ей нужна выдержка, `chat_history.py`).
    # Привяжи его к удачному заходу — и первый же отказ панели отложил бы
    # операторскую реплику до следующей удачи.
    await chat_history_said(site_id)
    # Его реплики, не уехавшие соседу при записи (потолок захода, молчание
    # соседа): без них агент отвечает по обрывку разговора.
    await chat_history_heard(site_id)

    if result['status'] == 'error':
        logger_info(f"[dating] переписка сайта #{site_id} не забралась: "
                    f"{result['error']}")
        # ⚠⚠ Первый удачный заход после отказа — **полный**: быстрый берёт строки
        # моложе `CHAT_PANEL_NEW_SEC`, а за время отказа реплики старше него
        # копятся. 12.12.2026 сессия панели LadaDate лежала час; его ответ
        # из 07:41 быстрый заход в 07:59 не взял, доехал полным в 08:05 — и в
        # 08:00 поверх него ушёл второй инвайт.
        round_slot_release(CHAT_PANEL_FULL_KEY, site_id, 'полного забора переписки')
        feed_done(site_id, started, 'warn',
                         f"Переписка не забралась: {result['error']}")

        return

    # В лог — только когда что-то привезли: он растёт бесконечно, и «привезено
    # 0» забило бы его до бесполезности. Лента живёт иначе — она кольцо на
    # тридцать записей, и её задача как раз показать, что круг ходил.
    if result['added']:
        logger_info(f"[dating] переписка сайта #{site_id}: "
                    f"новых {result['added']}, собеседников {result['contacts']}")

    # ⚠ **«Привезено» и «свежих» — разные числа, и путать их дорого.** Импорт
    # берёт сутки назад, и «привезено 5» почти всегда значит пять старых
    # реплик, которых у нас не было. Назови их новыми — человек откроет «Чат →
    # Диалоги» и не найдёт там ничего свежего; на это и пожаловались.
    fresh = int(result.get('fresh') or 0)
    if not result['added']:
        summary = 'Новой переписки нет'
    elif fresh:
        summary = f"Переписка: сообщений {result['added']}, свежих {fresh}"
    else:
        summary = f"Переписка: привезено {result['added']} — все старые"

    # ⚠⚠ Забрали не всё — скажи об этом, даже когда заход удался. У сайта
    # источников журнала бывает несколько (у Step2Love их два), и беда
    # одного не отменяет работу другого: чат доехал, письма — нет. Молчи
    # здесь — и сломанный источник чинить будет некому, потому что в
    # остальном заход выглядит исправным.
    warn = str(result.get('warn') or '')
    if warn:
        logger_info(f'[dating] переписка сайта #{site_id} забралась не вся: '
                    f'{warn}')

    feed_done(site_id, started, 'warn' if warn else 'chat',
              f'{summary}. Не всё: {warn}' if warn else summary)

    # ⚠⚠ **Привезли свежее — будим круг ответов, не дожидаясь его тика.**
    # Он ходит раз в минуту, и на проде 09.11.2026 эта минута стоила
    # разговора: реплика легла в 19:49:38, круг проснулся в 19:50:10, и к
    # ответу чат Step2Love закрылся (`_answer_wake`).
    #
    # ⚠ Только на `fresh`, а не на любой `added`: импорт берёт сутки
    # назад, и привезённое почти всегда — старые строки, которых у нас не
    # было. Буди мы на них, круг ответов ходил бы с тиком импорта.
    # ⚠⚠ Снимки — словами **до** побудки ответов: агент сядет отвечать сразу,
    # и неописанный снимок он увидел бы словом «[photo]» (`message_vision.py`).
    try:
        await message_vision_run(site_id=int(site_id))
    except Exception as e:
        logger_info(f'[dating] снимки чата сайта #{site_id} не описались: {e}')

    # ⚠ Страница пропущенных чатов — страховка, своим слотом раз в минуту
    # (`chat_missed.py`): «No reply», где последним остаётся он, ложится в
    # обязательные ответы, и круг ответов будится, не дожидаясь свежего.
    missed = await chat_missed_check(site_id)

    # ⚠⚠ Побудка — **фоновой задачей**, а не `await` (01.12.2026): ответ агента
    # идёт 20–40 секунд, и всё это время забор сайта стоял — следующая его
    # реплика ждала конца чужого ответа. Ссылку держим в `_wake_tasks`, иначе
    # сборщик мусора вправе снять задачу на полпути.
    if fresh or missed.get('owed'):
        task = asyncio.create_task(_answer_wake(site_id))
        _wake_tasks.add(task)
        task.add_done_callback(_wake_tasks.discard)


async def _chat_live_sites() -> list[int]:
    """Сайты с включённым забором переписки — им и держать живое соединение."""
    found = []
    for site_id in await _chat_sites():
        if await site_seconds(site_id, CHAT_IMPORT_SETTING):
            found.append(int(site_id))

    return found


async def _chat_sites() -> list[int]:
    """Сайты, у которых есть наши анкеты. По ним и ходим — у прочих забирать нечего.

    ⚠ Отбор по анкетам, а не по списку сайтов: снимок `site_` держит и те, что
    завели «на будущее», и ушедшие (`is_gone`). Гонять браузер по ним значило бы
    платить сорока секундами за пустой ответ.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT DISTINCT site_id FROM profile '
                             ' WHERE site_id > 0 ORDER BY site_id')
            rows = await db.fetchall()
    except Exception as e:
        logger_info(f'[dating] сайты для импорта переписки не спросились: {e}')

        return []

    return [int(row['site_id']) for row in rows or []]


def _chat_due(site_id: int, every: int) -> bool:
    """Пора ли забирать у этого сайта. Сбой Redis — идём: пропустить хуже.

    ⚠⚠ `unknown=True`, и это **единственный** слот панели с перевёрнутой
    стороной сомнения. У прочих занятий лишний заход платит вызовами модели или
    вкладкой Chromium, и сбой читается как «не пора». Здесь наоборот:
    пропущенный круг означает, что сообщение полежит до следующего, — и это
    замечает человек («она не отвечает»); лишний прогон стоит сорока секунд,
    которых не замечает никто.

    ⚠ Прежде ради этого рядом с общим правилом жила своя копия функции с
    перевёрнутым `return` — четвёртая по счёту. Довод честнее копии: копию
    видно только тому, кто её откроет.
    """
    return round_slot_due(CHAT_IMPORT_KEY, site_id, 'импорта переписки',
                          unknown=True, every=every)


def _chat_mark(site_id: int, every: int) -> None:
    """Отмечает, что у сайта только что забирали.

    Отметкой с истечением, а не временем в значении: срок и есть настройка, и Redis
    сам погасит ключ, когда придёт пора. Считать разницу дат было бы тем же самым,
    только руками. Прежний риск — что отметка додержит старую настройку до своего
    гашения, — закрыт на слое: `_chat_due` меряет срок от захода (`round_slot.py`).
    """
    round_slot_mark(CHAT_IMPORT_KEY, site_id, every, 'импорта переписки')


async def _error_write(profile_id: int, login: str, what: str, detail: str) -> None:
    """Поломка чата — в общий журнал ошибок браузера.

    Импорт внутри функции: журнал живёт в роутерах, а этот модуль зовут и из
    воркера — тянуть половину FastAPI при загрузке модуля незачем.
    """

    await rhapsody_api_error_write('dating', f'{what}: {detail}'.strip(': '),
                              context={'profile_id': profile_id, 'login': login, 'where': 'держатель чата'})


async def _profile_row(profile_id: int) -> dict | None:
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id, login, site_id, storage_state, ws_url '
                         '  FROM profile WHERE id = %s', (int(profile_id),))
        row = await db.fetchone()

    return dict(row) if row else None


def _answers_quiet() -> bool:
    """Пора ли переставать начинать новые ответы?

    Returns:
        True — круг ответов пропускает тик, побудка пропускает побудку; идущий круг
        при этом разрешено кончить (слив конца смены, `CHAT_HOLD_DRAIN_SEC`).
    """
    quiet = _answers_quiet_from

    return quiet is not None and time.monotonic() >= quiet
