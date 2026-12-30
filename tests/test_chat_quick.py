"""Быстрый ответ: шаблон в паузу, агент — по-своему.

## ⚠⚠ Зачем сюжет и почему тестов много

Правило: его реплика висит без ответа `chat_quick_after` секунд — в чат уходит
случайный шаблон («hi», смайлик). Это **не ответ**: агент продолжает сочинять
своим кругом, и два ответа на одно входящее — законный исход. Соседу-агенту о
быстрой строке не сообщается никогда.

Тест держит две половины правила, и вторая важнее первой:

1. **отбор** — кому шаблон уходит и кому не вправе (`chat_quick._waiting_pairs`:
   окно `[N, N + 300]` по `received_at` — по нашей минуте приёма, плюс отсечка
   свежести по времени сайта; никаких наших строк после повода — в том числе
   быстрых); в сеть — тем же порогом, что у автоответа (`online_sure` с
   поблажкой мессенджеру), и «не в сети» не сжигает попытку;
2. **агент не сломан** — быстрая строка лежит в `message` той же таблицей, что
   ответы, и если отбор автоответа её увидит, пара перестанет ждать настоящего
   ответа: «последняя реплика наша» скроет повод от `_waiting_find`. Именно за
   этим сторожем (`TestAgentStillAnswers`) затевалась вся правка источников
   (`source = 'quick'` + `source <> 'quick'` в отборах агента).

Наружу не ходит ничего: `send_message`, Redis и выключатели подменены, к базе
тест говорит своими запросами (`testing.md`).
"""

import inspect
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from round_ import round_slot as slot

from src.dating import answer as answer_mod
from src.dating import chat_quick as quick
from src.dating import chat_quick_round as quick_round
from src.dating import answer_required, answer_waiting

pytestmark = pytest.mark.chat

STAND_SITE = 999_343

# Интервал настройки в тестах отбора: 60 с, реплики кладём на 90 — в окне.
AFTER = 60


async def _said(profile_id: int, uid: str, direction: str = 'in',
                source: str = 'socket', age_sec: int = 0,
                text: str = 'привет', recv_sec=None) -> int:
    """Строка переписки с возрастом в секундах. Отдает её номер.

    ⚠ Входящая — `is_answered = 0` по умолчанию: она и есть «ждёт ответа».

    ⚠ `age_sec` — время **сайта** (`created_at`), `recv_sec` — минута приёма к
    нам (`received_at`). Без `recv_sec` они равны: так реплика приходит сокетом,
    живо. Разные — сюжет импорта: вчерашнюю реплику привезли сегодня.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            '  message_uid, direction, source, by_agent,'
            '  created_at, received_at)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, %s,'
            '         NOW() - INTERVAL %s SECOND,'
            '         NOW() - INTERVAL %s SECOND)',
            (int(profile_id), uid, 'Brian' if direction == 'in' else 'Girl',
             text, f'zq-{uuid.uuid4().hex[:12]}', direction, source,
             1 if source == 'socket' and direction == 'out' else 0,
             int(age_sec), int(age_sec if recv_sec is None else recv_sec)))
        await db.connection.commit()

        return int(db.lastrowid)


async def _no_receipt(message_id: int) -> None:
    """Строка старше миграции: `received_at = NULL`, минуты приёма не знаем."""
    async with mysql_get_db_async() as db:
        await db.execute('UPDATE message SET received_at = NULL WHERE id = %s',
                         (int(message_id),))
        await db.connection.commit()


async def _site_minute(message_id: int):
    """Время сайта этой реплики — то, что обязано уехать в `since` отправки."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT created_at FROM message WHERE id = %s',
                         (int(message_id),))

        return (await db.fetchone())['created_at']


async def _setting(site_id: int, seconds) -> None:
    """Значение настройки прямо в `site.settings` — тот же вход, что у формы."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'UPDATE site SET settings = JSON_SET(COALESCE(settings, JSON_OBJECT()),'
            " '$.chat_quick_after', %s) WHERE site_id = %s",
            (str(seconds), int(site_id)))
        await db.connection.commit()


class _FakeRedis:
    """Redis ровно на два вкуса: замок отметки (`set(nx, ex)`) и слой круга
    (`get`/`setex`/`ttl`) — больше от него никто в сюжете не просит."""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.expires: dict[str, int] = {}
        self.broken = False

    def _down(self):
        if self.broken:
            raise RuntimeError('redis лёг')

    def set(self, key, value, ex=None, nx=False):
        self._down()

        if nx and key in self.store:
            return None

        self.store[key] = value

        return True

    def get(self, key):
        self._down()

        return self.store.get(key)

    def setex(self, key, seconds, value):
        self._down()

        self.store[key] = value
        self.expires[key] = int(seconds)

    def ttl(self, key):
        self._down()

        return int(self.expires.get(key, -2))

    def delete(self, key):
        self._down()

        self.store.pop(key, None)
        self.expires.pop(key, None)


@pytest.fixture
async def clean():
    """Стендовый сайт без шаблонов и без настройки — до теста и после."""
    async def _wipe():
        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM chat_quick WHERE site_id = %s',
                             (STAND_SITE,))
            await db.execute(
                "UPDATE site SET settings = JSON_REMOVE("
                " COALESCE(settings, JSON_OBJECT()), '$.chat_quick_after')"
                ' WHERE site_id = %s', (STAND_SITE,))
            await db.connection.commit()

    await _wipe()

    yield

    await _wipe()


@pytest.fixture
def env(monkeypatch, clean):
    """Мир без наружных вызовов. Возвращает, до чего дошло.

    Подменный `send_message` кладёт в базу исходящую строку так, как это делает
    настоящий быстрый путь (`source = 'quick'`, `by_agent = 0`), но **не трогает**
    `is_answered` — именно в этом смысл занятия: ответ не засчитан.

    ⚠ `online_sure` подменён сознательно: в сюите снимка «кто в сети» нет, а без
    подмены проверялось бы не «тишина закрыта шаблоном», а «без снимка не уходит
    ничего». Состояние — `state['online']`; `state['presence']` — описание сайта,
    им дают мессенджер, который достучен и офлайн.
    """
    state = {'calls': [], 'sent_ok': True, 'blocked': [], 'answer_on': True,
             'online': True, 'wrote': False, 'presence': {}, 'redis': _FakeRedis(),
             'pick': None, 'history': []}

    async def _pick(row, presence, templates):
        # Выбор агента (`chat_quick_pick.py`) — свой файл тестов; здесь он
        # отдаёт первый шаблон, а `state['pick'] = ''` значит «ни один не подошёл».
        if state['pick'] is not None:
            return state['pick']

        return str(templates[0]['body']) if templates else ''

    async def _her_line(profile_id, uid, name, text, message_uid, said_at):
        state['history'].append(str(text))

        return True

    async def _send(profile, presence, to_uid, text, to_history=True,
                    may_invite=False, since=None, by_agent=False, photo=None,
                    quick: bool = False):
        state['calls'].append({'uid': str(to_uid), 'text': str(text),
                               'quick': bool(quick), 'since': since,
                               'may_invite': bool(may_invite),
                               'by_agent': bool(by_agent)})

        if not state['sent_ok']:
            return {'ok': False, 'error': 'сайт молчит', 'status': 'error'}

        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO message (profile_id, sender_uid, sender_name,'
                '  text, message_uid, direction, source, by_agent)'
                " VALUES (%s, %s, '', %s, %s, 'out', 'quick', 0)",
                (int(profile['id']), str(to_uid), str(text),
                 f'zqs-{uuid.uuid4().hex[:12]}'))
            await db.connection.commit()

        return {'ok': True, 'status': 'sent', 'error': ''}

    async def _on(site_id):
        return bool(state['answer_on'])

    async def _blocked(site_id, channel):
        return list(state['blocked'])

    async def _presence(site_id):
        return dict(state['presence'])

    monkeypatch.setattr(quick, 'send_message', _send)
    monkeypatch.setattr(quick, 'answer_on', _on)
    monkeypatch.setattr(quick, 'block_pairs', _blocked)
    monkeypatch.setattr(quick, 'site_presence', _presence)
    monkeypatch.setattr(quick, 'feed_write', lambda *a, **kw: None)
    # Снимка «кто в сети» в тестовой базе нет: без подмены проверка сети значила
    # бы «никогда», и проверялся бы снимок, а не правило. Спрос — тот же
    # `online_sure`, что у автоответа.
    monkeypatch.setattr(quick, 'online_sure', lambda site_id, uid: bool(state['online']))

    async def _wrote(profile_id, uid):
        return bool(state['wrote'])

    monkeypatch.setattr(quick, 'online_wrote_recently', _wrote)
    monkeypatch.setattr(quick, 'redis_conn_get', lambda: state['redis'])
    monkeypatch.setattr(quick, 'chat_quick_pick', _pick)
    monkeypatch.setattr(quick, 'chat_history_her_line', _her_line)

    async def run(profile_uid: str = 'u-quick'):
        """Шаблон заведён, настройка стоит — заход по стендовому сайту."""
        await _setting(STAND_SITE, AFTER)

        return await quick.chat_quick_run(STAND_SITE)

    state['run'] = run

    return state


class TestSelection:
    """Кому шаблон уходит, а кому нет."""

    async def test_the_silence_sends_a_template(self, env, girl_make):
        """Его реплика старше интервала — уходит шаблон, ответ не засчитан."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        message_id = await _said(girl, 'u-quick', age_sec=90)

        got = await env['run']()

        assert got['sent'] == 1
        assert len(env['calls']) == 1
        assert env['calls'][0]['quick'] is True
        assert env['calls'][0]['by_agent'] is False

        async with mysql_get_db_async() as db:
            await db.execute('SELECT is_answered FROM message WHERE id = %s',
                             (message_id,))
            assert (await db.fetchone())['is_answered'] == 0, \
                'быстрая строка не имеет права закрывать входящее'

        # ⚠ Ушедшая строка уехала в историю агента — иначе он повторится.
        assert env['history'] == ['hi']

    async def test_agent_answer_during_the_choice_cancels_quick(self, env, girl_make,
                                                                monkeypatch):
        """⚠⚠ Агент ответил, пока выбиралась строка, — быстрый не уходит."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)

        async def _pick_while_agent_answers(row, presence, templates):
            await _said(girl, 'u-quick', direction='out', source='http', age_sec=0)

            return 'hi'

        monkeypatch.setattr(quick, 'chat_quick_pick', _pick_while_agent_answers)

        assert (await env['run']())['sent'] == 0
        assert env['calls'] == []

    async def test_agent_silence_during_the_choice_cancels_quick(self, env, girl_make,
                                                                 monkeypatch):
        """⚠⚠ Судья решил промолчать, пока выбиралась строка, — быстрый не уходит:
        «one second» без ответа хуже молчания."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        message_id = await _said(girl, 'u-quick', age_sec=90)

        async def _pick_while_judge_silences(row, presence, templates):
            async with mysql_get_db_async() as db:
                await db.execute('UPDATE message SET answer_silent_at = NOW()'
                                 ' WHERE id = %s', (message_id,))
                await db.connection.commit()

            return 'hi'

        monkeypatch.setattr(quick, 'chat_quick_pick', _pick_while_judge_silences)

        assert (await env['run']())['sent'] == 0
        assert env['calls'] == []

    async def test_mid_conversation_gets_no_quick(self, env, girl_make):
        """⚠⚠ Наша реплика за 15 минут до его — сессия идёт, быстрого нет: пропуск
        сайт считает по первой реплике сессии, а посреди разговора шаблон только
        двоит (Henry: «are you sure you are not an AI bot?»)."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', direction='out', source='socket', age_sec=400)
        await _said(girl, 'u-quick', age_sec=90)

        assert (await env['run']())['sent'] == 0

    async def test_our_invite_before_does_not_block(self, env, girl_make):
        """Ответ на инвайт — начало сессии: инвайт нашей репликой сессии не считается."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', direction='out', source='invite', age_sec=200)
        await _said(girl, 'u-quick', age_sec=90)

        assert (await env['run']())['sent'] == 1

    async def test_agent_found_nothing_fitting_sends_nothing(self, env, girl_make):
        """⚠⚠ Агент не выбрал ни одной строки — не уходит ничего: невпопад хуже
        опоздания. Попытка при этом сожжена — второго опроса по той же реплике нет."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['pick'] = ''

        assert (await env['run']())['sent'] == 0
        assert env['calls'] == []
        assert env['history'] == []

    async def test_before_the_interval_nothing(self, env, girl_make):
        """Моложе интервала — ждём: обещание звучит «через N секунд»."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=20)

        assert (await env['run']())['sent'] == 0

    async def test_past_the_window_nothing(self, env, girl_make):
        """Старше интервала + окна — поздно: «hi» вчерашнему вопросу не ответ."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=AFTER + quick.QUICK_WINDOW_SEC + 60)

        assert (await env['run']())['sent'] == 0

    async def test_second_tick_does_not_repeat(self, env, girl_make):
        """⚠ Не больше одной попытки на входящее — чем бы она ни кончилась."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)

        assert (await env['run']())['sent'] == 1

        assert (await env['run']())['sent'] == 0
        assert len(env['calls']) == 1

    async def test_failure_consumes_the_attempt_too(self, env, girl_make):
        """⚠ Отправка отказала — повторного стука нет: отметка снята **до** неё.

        Долбить сайт отказом каждые пять секунд — ровно то, чего правило
        бережёт; отказ — строка в журнал.
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['sent_ok'] = False

        assert (await env['run']())['sent'] == 0
        assert (await env['run']())['sent'] == 0
        assert len(env['calls']) == 1

    async def test_broken_redis_does_not_send(self, env, girl_make):
        """⚠ Сбой Redis — **не слать**: без отметки стучались бы каждым тиком.

        Агент от Redis не зависит — его путь этот сбой не трогает вовсе.
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['redis'].broken = True

        assert (await env['run']())['sent'] == 0
        assert env['calls'] == []

    async def test_our_answer_after_it_silences_quick(self, env, girl_make):
        """Наш ответ (agent) после его реплики — тишины нет, шаблон не нужен."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        await _said(girl, 'u-quick', direction='out', source='socket', age_sec=10)

        assert (await env['run']())['sent'] == 0

    async def test_our_quick_row_after_it_too(self, env, girl_make):
        """⚠ И наша **быстрая** строка после повода гасит занятие.

        «Последняя реплика» считается по всем строкам, quick в этом отборе
        участвует: ушли «hi» минуту назад — второй «hi» не нужен.
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=40)

        assert (await env['run']())['sent'] == 0

    async def test_no_templates_nothing(self, env, girl_make):
        """Пустой список — выключено молча: слать нечего, журнал молчит."""
        girl = await girl_make(online=True)
        await _said(girl, 'u-quick', age_sec=90)

        assert (await env['run']())['sent'] == 0

    async def test_zero_interval_is_off(self, env, girl_make):
        """Настройка 0 — занятие выключено, каким бы ни был список."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        await _setting(STAND_SITE, 0)

        assert (await quick.chat_quick_run(STAND_SITE))['sent'] == 0

    async def test_agent_switch_off_stops_it(self, env, girl_make):
        """⚠ Снятая «отправка ответов» гасит и быстрый: он тень ответа."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['answer_on'] = False

        assert (await env['run']())['sent'] == 0

    async def test_blocked_pair_gets_nothing(self, env, girl_make):
        """Запрет «не пишем» держит и шаблон: «hi» закрышемуся — повод для жалобы."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['blocked'] = [(girl, 'u-quick')]

        assert (await env['run']())['sent'] == 0

    async def test_offline_profile_gets_nothing(self, env, girl_make):
        """Анкета не в сети — и тишину считать не должна: транспорт мёртв."""
        girl = await girl_make(online=False)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)

        assert (await env['run']())['sent'] == 0

    async def test_answered_line_gets_nothing(self, env, girl_make):
        """Входящее с ответом (или с решением молчать) — не повод."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        message_id = await _said(girl, 'u-quick', age_sec=90)

        async with mysql_get_db_async() as db:
            await db.execute('UPDATE message SET is_answered = 1 WHERE id = %s',
                             (message_id,))
            await db.connection.commit()

        assert (await env['run']())['sent'] == 0


class TestReceiptWindow:
    """⚠⚠ Срок меряется **по часам сайта** (01.12.2026), а не по нашей минуте приёма.

    Пропущенный чат сайт считает от **своего** времени реплики, и забор с тиками
    к сроку прибавлялись молча: при «35 от приёма» шаблон уходил на 45–56 с, то
    есть после срока сайта. `received_at` остаётся признаком «доехала», а от
    импорта вчерашнего держит отсечка `QUICK_FRESH_SEC`.
    """

    async def test_window_is_by_site_time(self, env, girl_make):
        """Сайту реплике полторы минуты, к нам доехала 10 с назад: срок вышел — идёт."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        message_id = await _said(girl, 'u-quick', age_sec=90, recv_sec=10)

        assert (await env['run']())['sent'] == 1

        # ⚠ А сайту повод всё равно зовётся его же временем: `since` сравнивают
        # с репликами собеседника, пришедшими с сайта.
        assert env['calls'][0]['since'] == await _site_minute(message_id)

    async def test_yesterday_imported_today_gets_nothing(self, env, girl_make):
        """⚠ Импорт истории: реплику привезли сейчас, написана она вчера.

        Окно по `received_at` здесь сходилось бы идеально — и это ровно та дыра,
        которую закрывает отсечка `QUICK_FRESH_SEC` по времени сайта.
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=quick.QUICK_FRESH_SEC + 300,
                    recv_sec=90)

        assert (await env['run']())['sent'] == 0

    async def test_row_without_our_minute_gets_nothing(self, env, girl_make):
        """Строка старше миграции: `received_at` пуст, мерить паузу нечем.

        ⚠ Колонку заводят двумя шагами именно поэтому — одним `ALTER` с
        `DEFAULT CURRENT_TIMESTAMP` база расставила бы вчерашним строкам время
        миграции, и первый круг осыпал бы шаблонами всю накопленную тишину.
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        message_id = await _said(girl, 'u-quick', age_sec=90)
        await _no_receipt(message_id)

        assert (await env['run']())['sent'] == 0


class TestOnlineGate:
    """⚠ «В сети» — тем же порогом, что у автоответа, и попытку не сжигает.

    Порог тот же, что в `answer.answer_run`: `online_sure` (незнание = «не
    шлём») плюс поблажка сайту, который доставляет не в сети. Мягкий
    `online_check` из `send.py` сюда не зовётся: две дороги к одному
    собеседнику разошлись бы порогами.
    """

    async def test_offline_gets_nothing(self, env, girl_make):
        """Собеседник не в сети — шаблона нет, и отправки не было."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['online'] = False

        assert (await env['run']())['sent'] == 0
        assert env['calls'] == []

    async def test_attempt_survives_the_silence_offline(self, env, girl_make):
        """⚠⚠ Офлайн — **не** сожжённая попытка: вернулся в сеть — получит.

        Отметку снимают **после** проверки сети; порядок здесь — весь смысл.
        Сожги её на «его нет» — и разговор, где человек появился через минуту,
        остался бы без быстрого ответа до конца окна.
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['online'] = False

        assert (await env['run']())['sent'] == 0

        env['online'] = True

        assert (await env['run']())['sent'] == 1
        assert len(env['calls']) == 1

    async def test_his_fresh_line_opens_the_gate(self, env, girl_make):
        """⚠⚠ Нет в ленте «Все онлайн», но сам только что написал — шаблон уходит.

        Третий ключ автоответа (`online_wrote_recently`): без него быстрый
        молчал, а ответ агента уходил (Yana → 106882, 20.12.2026).
        """
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['online'] = False
        env['wrote'] = True

        assert (await env['run']())['sent'] == 1

    async def test_messenger_sends_though_offline(self, env, girl_make):
        """Сайт-мессенджер достучен и офлайн: то же `reaches_offline`, что у агента."""
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', age_sec=90)
        env['online'] = False
        env['presence'] = {'driver': 'luxee'}

        assert (await env['run']())['sent'] == 1


class TestAgentStillAnswers:
    """⚠⚠ Главный сторож: быстрая строка не ломает отбор автоответа.

    `message` общая, и без `source <> 'quick'` в запросах агента «последняя
    реплика» стала бы нашей, пара перестала бы ждать настоящего ответа — и
    ничего бы не вспухло ошибкой: просто тишина вместо ответа.
    """

    async def test_pair_still_waits_after_quick(self, girl_make):
        """Его реплика + ушедший «hi» — `_waiting_find` берёт пару как брал."""
        girl = await girl_make(online=True)
        message_id = await _said(girl, 'u-quick', age_sec=90)
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=40)

        got = await answer_waiting._waiting_find(girl, 10, [], False)

        assert [one['id'] for one in got if one['sender_uid'] == 'u-quick'] \
            == [message_id]

    async def test_quick_is_not_our_last_word(self, girl_make):
        """`_followup_state`: шаблонное «hi» не выдаёт тишину за наш реплик."""
        girl = await girl_make(online=True)
        await _said(girl, 'u-quick', age_sec=90)
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=40)

        state = await answer_required._followup_state(girl, 'u-quick')

        assert state['ours_last'] is False
        assert state['followups'] == 0

    async def test_real_answer_is_our_last_word(self, girl_make):
        """Та же проверка в зеркале: настоящий ответ — «наше последнее слово»."""
        girl = await girl_make(online=True)
        await _said(girl, 'u-quick', age_sec=90)
        await _said(girl, 'u-quick', direction='out', source='socket', age_sec=40)

        assert (await answer_required._followup_state(girl, 'u-quick'))['ours_last'] \
            is True


class TestRound:
    """Круг: темп свой, заход не бросает ничего."""

    async def test_round_does_not_throw(self, monkeypatch):
        """Первый тест круга — «не бросает»: слот, шлюз, обход сайтов."""
        seen = []

        async def _sites(**kwargs):
            return [{'site_id': STAND_SITE}]

        async def _work(site_id, minutes=0):
            seen.append(int(site_id))

            return {'checked': 0, 'sent': 0}

        monkeypatch.setattr(quick_round, 'round_sites', _sites)
        monkeypatch.setattr(quick_round, 'chat_quick_run', _work)
        monkeypatch.setattr(slot, 'redis_conn_get', lambda: _FakeRedis())

        got = await quick_round.chat_quick_round_run()

        assert seen == [STAND_SITE]
        assert got['sent'] == 0


class TestDoor:
    """Ручка: список, добавление, удаление. Наружу — только наш же API."""

    async def test_add_list_drop(self, auth_client, clean):
        got = await auth_client.post('/api/dating/chat-quick',
                                     json={'site_id': STAND_SITE,
                                           'body': '  hi   there  '})

        assert got.status_code == 200, got.text
        row = got.json()
        assert row['body'] == 'hi there', 'шаблон обязан быть одной репликой'

        got = await auth_client.get(f'/api/dating/chat-quick?site_id={STAND_SITE}')
        assert got.status_code == 200

        body = got.json()
        assert [r['id'] for r in body['result']] == [row['id']]
        assert body['after_sec'] == 50, 'умолчание реестра видно в той же ручке'

        got = await auth_client.delete(f"/api/dating/chat-quick/{row['id']}")
        assert got.status_code == 200

        got = await auth_client.get(f'/api/dating/chat-quick?site_id={STAND_SITE}')
        assert got.json()['result'] == []

    async def test_drop_twice_is_404(self, auth_client, clean):
        got = await auth_client.post('/api/dating/chat-quick',
                                     json={'site_id': STAND_SITE, 'body': 'hi'})
        row_id = got.json()['id']

        assert (await auth_client.delete(f'/api/dating/chat-quick/{row_id}')).status_code == 200
        assert (await auth_client.delete(f'/api/dating/chat-quick/{row_id}')).status_code == 404

    async def test_empty_body_refused(self, auth_client, clean):
        """Пробелы — не шаблон: 409 из домена, а не пустая строка в списке."""
        got = await auth_client.post('/api/dating/chat-quick',
                                     json={'site_id': STAND_SITE,
                                           'body': '   '})

        assert got.status_code == 409

    async def test_site_zero_is_empty(self, auth_client, clean):
        """Без сайта — пустой список, а не шаблоны всех сайтов разом."""
        got = await auth_client.get('/api/dating/chat-quick?site_id=0')

        assert got.json() == {'result': [], 'after_sec': 0, 'gap_sec': 0}


class TestTheRewriteBridge:
    """Владелец 17.12.2026: агент переписывает ответ — паузу закрывает случайная строка.

    Посреди разговора, мимо правила «только начало сессии» и мимо выбора агентом
    (`chat_quick_bridge`); одна попытка на входящее — общая с кругом.
    """

    async def _bridge(self, girl, message_id):
        return await quick.chat_quick_bridge(
            {'id': girl, 'site_id': STAND_SITE}, {}, 'u-quick', 'Bob', message_id,
            await _site_minute(message_id))

    async def test_a_continue_line_goes_mid_conversation(self, env, girl_make):
        girl = await girl_make(online=True)
        await _setting(STAND_SITE, AFTER)
        await quick.chat_quick_add(STAND_SITE, 'hello there', kind='start')
        await quick.chat_quick_add(STAND_SITE, 'one sec 😊', kind='continue')
        message_id = await _said(girl, 'u-quick', age_sec=5)

        assert await self._bridge(girl, message_id) is True
        assert [c['text'] for c in env['calls']] == ['one sec 😊'], (
            'ушло приветствие вместо продолжения')
        assert env['calls'][0]['quick'] is True
        assert env['history'] == ['one sec 😊']

    async def test_the_round_burnt_try_does_not_stop_the_bridge(self, env, girl_make):
        """⚠⚠ Круг сжёг попытку, но строки не послал (агент выбрал «ни одной») — мост идёт."""
        girl = await girl_make(online=True)
        await _setting(STAND_SITE, AFTER)
        await quick.chat_quick_add(STAND_SITE, 'one sec', kind='continue')
        message_id = await _said(girl, 'u-quick', age_sec=5)
        assert quick._tried(message_id)

        assert await self._bridge(girl, message_id) is True

    async def test_a_sent_quick_line_stops_the_bridge(self, env, girl_make):
        """Круг уже послал быструю строку на эту реплику — моста нет."""
        girl = await girl_make(online=True)
        await _setting(STAND_SITE, AFTER)
        await quick.chat_quick_add(STAND_SITE, 'one sec', kind='continue')
        await quick.chat_quick_add(STAND_SITE, 'mm, wait', kind='continue')
        message_id = await _said(girl, 'u-quick', age_sec=5)
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=1,
                    text='hi')

        assert await quick.chat_quick_bridge(
            {'id': girl, 'site_id': STAND_SITE}, {}, 'u-quick', 'Bob', message_id,
            await _site_minute(message_id)) is False

    async def test_one_line_per_incoming(self, env, girl_make):
        """Мост уже ушёл на эту реплику — второй строки нет."""
        girl = await girl_make(online=True)
        await _setting(STAND_SITE, AFTER)
        await quick.chat_quick_add(STAND_SITE, 'one sec', kind='continue')
        await quick.chat_quick_add(STAND_SITE, 'mm, wait', kind='continue')
        message_id = await _said(girl, 'u-quick', age_sec=5)

        await self._bridge(girl, message_id)
        assert await self._bridge(girl, message_id) is False
        assert len(env['calls']) == 1

    async def test_the_last_lines_are_not_repeated(self, env, girl_make):
        girl = await girl_make(online=True)
        await _setting(STAND_SITE, AFTER)
        await quick.chat_quick_add(STAND_SITE, 'one sec', kind='continue')
        await quick.chat_quick_add(STAND_SITE, 'mm, wait', kind='continue')

        first = await _said(girl, 'u-quick', age_sec=60)
        await self._bridge(girl, first)
        # первая строка ушла полминуты назад — до его второй реплики
        async with mysql_get_db_async() as db:
            await db.execute("UPDATE message SET created_at = NOW() - INTERVAL 30 SECOND"
                             " WHERE profile_id = %s AND source = 'quick'", (girl,))
            await db.connection.commit()
        second = await _said(girl, 'u-quick', age_sec=5)
        await self._bridge(girl, second)

        texts = [c['text'] for c in env['calls']]
        assert len(texts) == 2 and len(set(texts)) == 2, 'строка повторилась паре'

    async def test_off_setting_sends_nothing(self, env, girl_make):
        girl = await girl_make(online=True)
        await _setting(STAND_SITE, 0)
        await quick.chat_quick_add(STAND_SITE, 'one sec', kind='continue')
        message_id = await _said(girl, 'u-quick', age_sec=5)

        assert await self._bridge(girl, message_id) is False
        assert env['calls'] == []


class TestNoTwinTemplate:
    """Второе нажатие «Добавить» не заводит дубль (17.12.2026: «💋💋💋» трижды)."""

    async def test_the_same_line_is_refused(self, clean):
        await quick.chat_quick_add(STAND_SITE, '💋💋💋')
        with pytest.raises(ValueError, match='уже есть'):
            await quick.chat_quick_add(STAND_SITE, ' 💋💋💋 ')

    async def test_another_emoji_is_not_a_twin(self, clean):
        """⚠ В `utf8mb4_unicode_ci` любой эмодзи равен любому — сравнение побайтовое."""
        await quick.chat_quick_add(STAND_SITE, '💋')
        await quick.chat_quick_add(STAND_SITE, '😊')

        bodies = [r['body'] for r in await quick.chat_quick_list(STAND_SITE)]
        assert bodies == ['💋', '😊']


async def _setting_key(site_id: int, key: str, value) -> None:
    """Любая настройка сайта прямо в `site.settings`; `None` — снять ключ."""
    async with mysql_get_db_async() as db:
        if value is None:
            await db.execute(
                'UPDATE site SET settings = JSON_REMOVE(COALESCE(settings, JSON_OBJECT()),'
                ' %s) WHERE site_id = %s', (f'$.{key}', int(site_id)))
        else:
            await db.execute(
                'UPDATE site SET settings = JSON_SET(COALESCE(settings, JSON_OBJECT()),'
                ' %s, %s) WHERE site_id = %s', (f'$.{key}', str(value), int(site_id)))
        await db.connection.commit()


class TestOneQuickPerPairGap:
    """Владелец 19.12.2026: не больше одного быстрого паре за `chat_quick_pair_gap`.

    ⚠ «Начало сессии» здесь короткое (60 с): быстрая строка 200 с назад — для него
    уже прошлая сессия, и держать обязана именно новая настройка.
    """

    @pytest.fixture
    async def short_session(self):
        await _setting_key(STAND_SITE, 'chat_quick_session_gap', 60)
        yield
        for key in ('chat_quick_session_gap', 'chat_quick_pair_gap'):
            await _setting_key(STAND_SITE, key, None)

    async def test_recent_quick_holds_the_next(self, env, girl_make, short_session):
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=200)
        await _said(girl, 'u-quick', age_sec=90)
        await _setting_key(STAND_SITE, 'chat_quick_pair_gap', 6)

        assert (await env['run']())['sent'] == 0

    async def test_without_the_limit_it_goes(self, env, girl_make, short_session):
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=200)
        await _said(girl, 'u-quick', age_sec=90)

        assert (await env['run']())['sent'] == 1

    async def test_older_quick_does_not_hold(self, env, girl_make, short_session):
        girl = await girl_make(online=True)
        await quick.chat_quick_add(STAND_SITE, 'hi')
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=500)
        await _said(girl, 'u-quick', age_sec=90)
        await _setting_key(STAND_SITE, 'chat_quick_pair_gap', 6)

        assert (await env['run']())['sent'] == 1

    async def test_bridge_obeys_the_limit_too(self, girl_make, short_session):
        girl = await girl_make(online=True)
        await _said(girl, 'u-quick', direction='out', source='quick', age_sec=200)

        assert await quick._quick_recent(girl, 'u-quick', 360) is True
        assert await quick._quick_recent(girl, 'u-quick', 120) is False
        assert await quick._quick_recent(girl, 'u-quick', 0) is False
        assert '_pair_gap_sec' in inspect.getsource(quick.chat_quick_bridge)

    async def test_setting_is_minutes(self, short_session):
        await _setting_key(STAND_SITE, 'chat_quick_pair_gap', 6)

        assert await quick._pair_gap_sec(STAND_SITE) == 360
