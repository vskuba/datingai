"""Круг инициативы: кого берём, чем пишем и когда отправляем.

## Зачем занятие

Разговор кончается не словом «пока», а молчанием: мы ответили, он не ответил.
Автоответ такую пару не видит — он отвечает на входящее, а входящего нет.

## ⚠⚠ Приём выбирает панель, а не модель

Соблазн написать агенту «будь разной» уже проверен на инвайтах: три шаблона из
трёх начинались с «you're trouble». Модель держит один тон и возвращается к нему
всегда. Поэтому приём приходит готовым — жребием по весам, — а шаг у соседа
получает одну задачу.

⚠ **Наружу сюита не ходит** (`testing.md`): агент и отправка подменяются.
"""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating import initiative as initiative_mod
from src.dating import initiative_round as round_mod
from src.dating.block import block_add, block_pairs
from src.dating.chat_initiative import chat_initiative_put, chat_initiative_waiting
from src.dating import answer_ask

pytestmark = pytest.mark.chat

STAND_SITE = 999_343


@pytest.fixture
async def girl(auth_client):
    profile_id = int((await auth_client.post('/api/dating/profile', json={
        'site_id': STAND_SITE,
        'login': f'init-round-{uuid.uuid4().hex[:8]}@example.com',
        'password': 'x'})).json()['result'])

    async with mysql_get_db_async() as db:
        await db.execute("UPDATE profile SET status = 'online' WHERE id = %s",
                         (profile_id,))
        await db.connection.commit()

    yield profile_id

    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM chat_initiative WHERE profile_id = %s',
                         (profile_id,))
        await db.execute('DELETE FROM message WHERE profile_id = %s', (profile_id,))
        await db.execute('DELETE FROM profile WHERE id = %s', (profile_id,))
        await db.connection.commit()


async def _said(profile_id: int, uid: str, direction: str = 'out',
                minutes_ago: int = 0, human: bool = False,
                source: str = 'socket') -> int:
    """Реплика в переписке.

    ⚠ Время считает **база** (`NOW() - INTERVAL`): MySQL живёт по UTC, и
    `datetime.now()` положил бы строку в будущее.

    ⚠⚠ Исходящая по умолчанию — **агентская** (`by_agent = 1`): «мы ответили» в
    этих тестах значит автоответ. Реплика, набранная человеком руками, сама
    считается заходом инициативы (`initiative_human_said_sql`) — её заводят
    доводом `human=True`.
    """
    by_agent = int(direction == 'out' and not human)
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            '  message_uid, direction, source, by_agent, created_at)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, %s,'
            '         NOW() - INTERVAL %s MINUTE)',
            (int(profile_id), uid, 'Brian', 'текст',
             f'zz-{uuid.uuid4().hex[:12]}', direction, source, by_agent,
             int(minutes_ago)))
        await db.connection.commit()

        return int(db.lastrowid)


async def _card_sent(profile_id: int, uid: str, minutes_ago: int) -> None:
    """Ушедшая карточка инициативы — тем же счётом, каким её видит отбор.

    ⚠ Время считает база: дневной предел мерится её `NOW()`.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO chat_initiative (site_id, profile_id, uid, name, body,'
            "  try_no, status, sent_at)"
            " VALUES (%s, %s, %s, 'Brian', 'заход', 1, 'sent',"
            '  NOW() - INTERVAL %s MINUTE)',
            (STAND_SITE, int(profile_id), uid, int(minutes_ago)))
        await db.connection.commit()


async def _last_at(profile_id: int, uid: str):
    """Время последней реплики пары — ключ жребия срока."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT MAX(created_at) AS last_at FROM message'
            ' WHERE profile_id = %s AND sender_uid = %s',
            (int(profile_id), uid))

        return ((await db.fetchone()) or {}).get('last_at')


class TestWhoIsQuiet:
    """⚠⚠ Что считается затихшим разговором."""

    async def test_our_last_word_and_long_ago(self, girl):
        """Мы ответили, он молчит дольше срока — берём."""
        await _said(girl, 'u-1', direction='in', minutes_ago=200)
        await _said(girl, 'u-1', direction='out', minutes_ago=180)

        got = await initiative_mod._quiet(girl, 3600, 3600, 2)

        assert [one['uid'] for one in got] == ['u-1']

    async def test_his_word_waiting_for_an_answer_is_not_ours(self, girl):
        """⚠ Последним говорил он и ответа ещё ждёт — это работа автоответа.

        Влезь сюда инициатива, вышли бы два наших сообщения подряд на одну реплику.
        """
        await _said(girl, 'u-1', direction='out', minutes_ago=200)
        await _said(girl, 'u-1', direction='in', minutes_ago=180)

        assert await initiative_mod._quiet(girl, 3600, 3600, 2) == []

    async def test_deliberate_silence_is_silence(self, girl):
        """⚠⚠ Последним говорил он, но агент **решил промолчать** — это тишина.

        Без этого случая пара выпадала из обоих занятий сразу: автоответ такую
        реплику не берёт (решение молчать держит его отбор), а инициатива не брала,
        потому что последним говорил он. Разговор оставался мёртвым навсегда.

        Поймано на проде: Nadezhda ↔ Semen, тридцать три часа тишины после
        намеренного молчания.
        """
        await _said(girl, 'u-1', direction='out', minutes_ago=200)
        message_id = await _said(girl, 'u-1', direction='in', minutes_ago=180)

        async with mysql_get_db_async() as db:
            await db.execute(
                'UPDATE message SET answer_silent_at = NOW() - INTERVAL 179 MINUTE'
                ' WHERE id = %s', (message_id,))
            await db.connection.commit()

        got = await initiative_mod._quiet(girl, 3600, 3600, 2)

        assert [one['uid'] for one in got] == ['u-1'], \
            'пара после намеренного молчания осталась мёртвой'

    async def test_the_silence_must_be_on_the_last_word(self, girl):
        """⚠ Метка смотрится у **последней** реплики, а не у любой.

        Он промолчал вчера, а сегодня написал снова — сегодняшнее ждёт ответа, и
        это снова работа автоответа.
        """
        old = await _said(girl, 'u-1', direction='in', minutes_ago=400)
        async with mysql_get_db_async() as db:
            await db.execute('UPDATE message SET answer_silent_at = NOW()'
                             ' WHERE id = %s', (old,))
            await db.connection.commit()

        await _said(girl, 'u-1', direction='in', minutes_ago=180)

        assert await initiative_mod._quiet(girl, 3600, 3600, 2) == []

    async def test_fresh_silence_waits(self, girl):
        """Срок не вышел — ждём: час тишины это ещё не конец разговора."""
        await _said(girl, 'u-1', direction='in', minutes_ago=30)
        await _said(girl, 'u-1', direction='out', minutes_ago=20)

        assert await initiative_mod._quiet(girl, 3600, 3600, 2) == []

    async def test_a_silent_invite_is_not_ours(self, girl):
        """⚠ Он не сказал ни слова — это неотвеченный инвайт.

        Возвращаться к нему — работа инвайтов (`invite_repeat_after`), и делать это
        вдвоём значило бы звать человека дважды из двух мест.
        """
        await _said(girl, 'u-1', direction='out', minutes_ago=300)

        assert await initiative_mod._quiet(girl, 3600, 3600, 2) == []

    async def test_the_repeat_limit_stops_it(self, girl):
        """⚠⚠ Молчание — тоже ответ.

        Три подряд «ты тут?» выдают автомат надёжнее любого текста, поэтому предел
        заходов важнее срока.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=300)

        async with mysql_get_db_async() as db:
            for n in (1, 2):
                await db.execute(
                    'INSERT INTO chat_initiative (site_id, profile_id, uid, name,'
                    "  body, try_no, status, sent_at)"
                    " VALUES (%s, %s, 'u-1', 'Brian', 'заход', %s, 'sent',"
                    '  NOW() - INTERVAL %s MINUTE)',
                    (STAND_SITE, girl, n, 200 - n))
            await db.connection.commit()

        assert await initiative_mod._quiet(girl, 3600, 3600, 2) == [], \
            'третий заход при пределе два'

    async def test_his_answer_resets_the_count(self, girl):
        """⚠⚠ Его ответ счёт «подряд» **обнуляет** — живой разговор не замирает.

        Это тот самый случай, ради которого правило менялось: инициатива ушла, он
        ответил, мы ответили ему в чате, разговор затих снова. Наша очередь
        проявить инициативу — и при пределе «один подряд» она **уходит**, потому
        что прошлый заход закрыт его ответом.

        ⚠⚠ Прежде тест стоял с обратным знаком: предел был дневным и ответом не
        обнулялся, то есть пара замирала до завтра при живом разговоре. Довод за
        дневной («отвечающий через раз получит инициативу двадцать раз в сутки»)
        верен буквально, но описывает не беду: двадцать раз ответивший человек —
        это разговор, а не писание в пустоту. От выливания реплик в молчание
        защищает сам счёт: новый заход требует **его реплики**, а сколько из
        заходов уместится в сутки, говорит дневной предел (`TestTheDailyWindow`).
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _card_sent(girl, 'u-1', minutes_ago=350)

        # Он ответил после того захода, мы ответили ему, и всё снова затихло.
        await _said(girl, 'u-1', direction='in', minutes_ago=300)
        await _said(girl, 'u-1', direction='out', minutes_ago=250)

        got = await initiative_mod._quiet(girl, 3600, 3600, 1)

        assert [one['uid'] for one in got] == ['u-1'], \
            'его ответ не обнулил счёт — живой разговор замер до завтра'
        assert [one['try_no'] for one in got] == [1], \
            'номер захода считается по счёту «подряд», а тот обнулён ответом'

    async def test_silence_after_our_call_is_not_reset(self, girl):
        """⚠ А вот молчание счёт **не** обнуляет — иначе предела не было бы вовсе.

        Отличие от соседнего теста ровно одно: после нашего захода он не сказал
        ничего. Значит промежуток тишины тот же, и второй раз звать нельзя.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=350)
        await _card_sent(girl, 'u-1', minutes_ago=300)

        assert await initiative_mod._quiet(girl, 3600, 3600, 1) == [], \
            'позвали дважды в одну тишину — предел «подряд» не держит'

    async def test_an_old_silence_is_still_one_silence(self, girl):
        """⚠⚠ У счёта «подряд» **нет окна по времени**, и это намеренно.

        Заход позапрошлых суток, после которого он так и не ответил, — часть
        того же промежутка тишины. Ограничь счёт сутками, и трёхдневное молчание
        обнуляло бы его само, без всякого ответа: девушка звала бы молчащего
        каждый день по разу вечно.

        ⚠⚠ Это по-прежнему верно для счёта самого по себе: окна у него нет, и
        сутки его не обнуляют. «Звать молчащего каждый день по разу» теперь
        возможно, но только когда человек **явно** задал срок повторного захода
        (`chat_initiative_reset_after`), и не больше, чем разрешает потолок
        `chat_initiative_repeat`. Без настройки — ровно как здесь: не зовём.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=4000)
        await _said(girl, 'u-1', direction='out', minutes_ago=3900)
        await _card_sent(girl, 'u-1', minutes_ago=50 * 60)

        assert await initiative_mod._quiet(girl, 3600, 3600, 1) == [], \
            'сутки обнулили счёт «подряд» — молчащего зовут бесконечно'


class TestTheDailyWindow:
    """⚠⚠ Дневной предел — **окно у того же счёта**, а не второй предел об одном.

    Считает он те же ушедшие карточки, что «подряд», и от той же границы — его
    последней реплики (`_since_sql`). Значит предел не отнимает
    заходы, а растягивает их по дням: при «подряд 5» и «в сутки 1» молчащего
    позовут пять раз, но по разу в сутки.
    """

    @staticmethod
    async def _answered_twice(girl: int) -> None:
        """Две ушедшие инициативы, и на каждую он ответил. Затем снова тишина."""
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _card_sent(girl, 'u-1', minutes_ago=300)
        await _said(girl, 'u-1', direction='in', minutes_ago=250)
        await _card_sent(girl, 'u-1', minutes_ago=200)
        await _said(girl, 'u-1', direction='in', minutes_ago=150)
        # Мы ответили ему в чате, и разговор затих на нашей реплике.
        await _said(girl, 'u-1', direction='out', minutes_ago=100)

    async def test_his_answer_clears_the_day_too(self, girl):
        """⚠⚠ Он ответил — обнулились **оба** счёта, и пара снова годна.

        Прежде дневной мерился просто от «сутки назад» и его ответа не замечал:
        Diana ↔ Bruce — заход в 08:02, его ответ в 11:02, а отбор молчал, потому
        что «за сутки 1 из 1». Живой разговор замирал до завтра.

        ⚠ Потолок здесь единица, то есть самый тесный: пару пропустил не запас,
        а именно обнуление.
        """
        await self._answered_twice(girl)

        got = await initiative_mod._quiet(girl, 3600, 3600, 5, 1)

        assert [one['uid'] for one in got] == ['u-1'], \
            'его ответ не обнулил дневной счёт — пара ждёт суток'
        assert [one['try_no'] for one in got] == [1], \
            'номер захода идёт от счёта «подряд», а он обнулён его ответом'

    async def test_it_spreads_the_repeats_over_days(self, girl):
        """⚠ Внутри одной тишины предел держит: заход был, суток не прошло.

        Отличие от соседнего теста ровно одно — он не ответил, и потому заход
        считается. При «подряд 5» и «в сутки 1» второй уйдёт завтра.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=300)
        await _card_sent(girl, 'u-1', minutes_ago=200)

        assert await initiative_mod._quiet(girl, 3600, 3600, 5, 1) == [], \
            'дневной предел не держит — заходы уйдут пачкой в один день'

    async def test_yesterdays_card_falls_out_of_the_day(self, girl):
        """⚠ Сутки **скользящие**: вчерашний заход место в сутках освободил.

        Он так и не ответил — счёт «подряд» заход помнит, а дневной уже нет.
        Мерка та же, что у инвайтов (`invite_repeat_max_day`): полночь ничего не
        значит для того, кто читает сообщения, а 24 часа значат.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=2000)
        await _said(girl, 'u-1', direction='out', minutes_ago=1900)
        await _card_sent(girl, 'u-1', minutes_ago=30 * 60)

        got = await initiative_mod._quiet(girl, 3600, 3600, 5, 1)

        assert [one['uid'] for one in got] == ['u-1'], \
            'заход тридцатичасовой давности держит пару вечно'
        assert [one['try_no'] for one in got] == [2], \
            'счёт «подряд» потерял вчерашний заход вместе с дневным'

    async def test_a_cap_above_the_row_limit_does_nothing(self, girl):
        """⚠ Число выше «подряд» не участвует: первым упирается «подряд».

        Счёт за сутки — часть счёта «подряд», и такое число означает «не
        вмешиваться». Данные те же, что у соседнего теста, — различает их
        только расстановка пределов.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=300)
        await _card_sent(girl, 'u-1', minutes_ago=200)

        assert await initiative_mod._quiet(girl, 3600, 3600, 1, 5) == [], \
            'пару остановил не «подряд» — тест проверяет не то, что думает'


class TestTheTermIsDrawnPerPair:
    """⚠⚠ Срок тишины — интервал «от … до», и жребий внутри него устойчив.

    Одно число на сайт означало бы, что все затихшие пары оживают через
    одинаковое время после последней реплики — ряд сообщений по линейке.
    """

    def test_the_draw_stays_within_the_bounds(self):
        drawn = {initiative_mod._due_sec(7, f'u-{n}', '2026-10-03 19:00:00',
                                         3600, 7200)
                 for n in range(300)}

        assert min(drawn) >= 3600 and max(drawn) <= 7200
        assert len(drawn) > 100, 'разброса нет — жребий выдаёт одно и то же'

    def test_the_same_silence_keeps_the_same_term(self):
        """⚠⚠ Круг просыпается раз в минуту, и срок пары обязан не меняться.

        Свежий случай на каждом тике уносил бы пару в работу на первом низком
        выпадении — то есть почти сразу после «от», и «до» не значила бы ничего.
        """
        first = initiative_mod._due_sec(7, 'u-1', '2026-10-03 19:00:00',
                                        3600, 7200)
        again = initiative_mod._due_sec(7, 'u-1', '2026-10-03 19:00:00',
                                        3600, 7200)

        assert first == again

    def test_a_new_silence_gets_a_new_term(self):
        """Он ответил или ушла наша инициатива — время сдвинулось, срок другой."""
        before = initiative_mod._due_sec(7, 'u-1', '2026-10-03 19:00:00',
                                         3600, 7200)
        after = initiative_mod._due_sec(7, 'u-1', '2026-10-03 21:17:00',
                                        3600, 7200)

        assert before != after

    def test_the_upper_bound_below_the_lower_means_no_spread(self):
        """⚠ «До» ниже «от» или ноль — работаем ровно по «от», а не раньше."""
        assert initiative_mod._due_sec(7, 'u-1', 'x', 3600, 0) == 3600
        assert initiative_mod._due_sec(7, 'u-1', 'x', 3600, 1800) == 3600

    async def test_each_pair_waits_out_its_own_term(self, girl):
        """⚠⚠ Тишина прошла «от», но у каждой пары свой срок — ждёт своего.

        Восемь пар молчат **одинаково**, 61 минуту, при границах 60 и 600. Со
        старым одним числом ушли бы все восемь разом; с жребием уходят только те,
        кому он выпал ниже их тишины, — а их почти не бывает.

        ⚠ Ожидаемое считаем тем же `_due_sec`, которым считает отбор: жребий
        выводится из пары и времени её последней реплики, и обе стороны обязаны
        получить одно и то же число. Своя копия правила здесь означала бы тест,
        проверяющий сам себя.
        """
        uids = [f'u-{n}' for n in range(1, 9)]
        for uid in uids:
            await _said(girl, uid, direction='in', minutes_ago=200)
            await _said(girl, uid, direction='out', minutes_ago=61)

        due = {uid: initiative_mod._due_sec(girl, uid,
                                            await _last_at(girl, uid),
                                            3600, 36000)
               for uid in uids}
        ready = {uid for uid, term in due.items() if term <= 61 * 60}

        got = {one['uid'] for one in
               await initiative_mod._quiet(girl, 3600, 36000, 2)}

        assert got <= ready, \
            f'взяли раньше жребия: {sorted(got - ready)} при сроках {due}'
        assert len(got) == min(len(ready), initiative_mod.INITIATIVE_PER_PROFILE)

    async def test_silence_past_the_upper_bound_always_goes(self, girl):
        """Тишина длиннее «до» — берём при любом выпадении жребия."""
        await _said(girl, 'u-1', direction='in', minutes_ago=600)
        await _said(girl, 'u-1', direction='out', minutes_ago=500)

        got = await initiative_mod._quiet(girl, 3600, 7200, 2)

        assert [one['uid'] for one in got] == ['u-1']


class TestTheKindIsNotOursAnymore:
    """⚠⚠ Приём бросает сосед, и здесь его быть не должно.

    Двенадцать приёмов с весами жили тут константой и жребием, а панель слала
    готовое. Теперь их бросает шаг «Жребий» у соседа: список приёмов — часть
    задания модели, и лежать он должен рядом с промптом, который его исполняет.

    ⚠ Тест сторожит **не отсутствие кода**, а то, что копия не вернётся. Вернись
    она — разойтись с промптом у неё займёт одну правку, и узнать об этом будет
    неоткуда: приём приедет разумный, просто не тот, о котором просит промпт.
    """

    def test_the_panel_does_not_draw_it(self):
        assert not hasattr(initiative_mod, 'initiative_kind'), \
            'жребий приёма вернулся в панель — он живёт у соседа'
        assert not hasattr(initiative_mod, 'INITIATIVE_KINDS'), \
            'список приёмов вернулся в панель — он живёт у соседа'

    def test_the_question_carries_no_task(self):
        """⚠⚠ Вопрос агенту **пуст**, и задания в нём больше нет.

        `prompt_user` у соседа означает «что сказал собеседник» — так и написано
        в промпте: «=== %companion_title% пишет === %prompt_user%». Здесь он не
        сказал ничего, потому мы и пишем первыми.

        Задание («заговори сама, приёмом из жребия») целиком лежит в промпте
        ветки «Инициатива», а ветку выбирает флаг `initiative`. Положи мы задание
        в вопрос — модель прочла бы его как слова человека, а шаг записи у соседа
        сохранил бы нашу инструкцию в переписку от его имени.
        """
        import inspect

        assert not hasattr(initiative_mod, 'INITIATIVE_PROMPT'), \
            'задание вернулось в вопрос — оно живёт в промпте ветки у соседа'

        code = inspect.getsource(initiative_mod)

        assert 'initiative=True' in code, \
            'ветку больше нечем выбрать: без флага заход уйдёт в ответ на реплику'


class TestTheDiceSharesAreNotOursToSend:
    """⚠⚠ Доли разнообразия уехали к соседу целиком, и слать их нам больше нельзя.

    Три доли — имя, вопрос, рассказ — жили настройками сайта
    (`favorite_mail_*_percent`) и ехали переменными `dice_mail_*_percent`, а
    подставлял их в описание жребия движок соседа. 22.10.2026 числа переехали в
    сам шаг «Жребий», а настройки сняты с реестра.

    ⚠ Класс стережёт не жребий, а **молчание**: объявления входящих у соседа
    сняты, и его сторож (`chat.py:_variables_allowed`) отвечает `400` на любое
    необъявленное имя. Один раз это уже стоило прода — 91 отказ за 35 минут,
    встали все четыре ветки `dating_talk`, включая обычный ответ в чат.
    """

    # Имена, которых в запросе быть не должно ни с каким значением.
    GONE = ('dice_mail_name_percent', 'dice_mail_question_percent',
            'dice_mail_story_percent')

    async def test_the_panel_sends_no_shares(self, monkeypatch, girl):
        """⚠⚠ Проверяем живой вызов, а не исходник: доли уезжали россыпью
        (`**await _dice_percents(...)`), и по тексту такую отправку не видно."""
        from src.dating import answer as answer_mod

        got = {}

        async def _chat_talk(agent_id, question, variables=None):
            got.update(variables or {})

            return {'text': 'ответ', 'message_id': 0}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _chat_talk)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        await answer_ask._agent_ask(7, 'вопрос', 'en', profile)

        for name in self.GONE:
            assert name not in got, \
                f'доля «{name}» снова уехала соседу — это `400` на весь вызов'

    def test_the_settings_are_gone_from_the_registry(self):
        """⚠ Ручка без читателя — хуже отсутствующей: человек крутит её и ждёт
        перемен. Ровно это и было, пока переезд писем на `dating_talk` унёс код,
        а три настройки остались на странице сайта."""
        from src.dating.site_setting import SITE_KNOWN

        for key in ('favorite_mail_name_percent', 'favorite_mail_question_percent',
                    'favorite_mail_story_percent'):
            assert key not in SITE_KNOWN, \
                f'настройка «{key}» вернулась в реестр, а читать её некому'


class TestItReachesTheAgent:
    """Переменные вызова: повод заговорить первой."""

    async def test_the_variables_are_sent(self, monkeypatch, girl):
        from src.dating import answer as answer_mod

        got = {}

        async def _chat_talk(agent_id, question, variables=None):
            got.update(variables or {})

            return {'text': 'ответ', 'message_id': 0}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _chat_talk)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        await answer_ask._agent_ask(7, 'вопрос', 'en', profile,
                                    initiative=True)

        assert got['make_initiative'] == '1'
        # ⚠ Приёма среди переменных вызова быть не должно: его бросает сосед.
        assert 'initiative_kind' not in got, \
            'панель всё ещё шлёт приём — у соседа он больше не объявлен, будет 400'

    async def test_without_initiative_the_flag_is_zero(self, monkeypatch, girl):
        """⚠ Строкой `'0'`, а не `False`: у соседа `%if%` ложно для `'0'`, а
        `'False'` было бы истиной."""
        from src.dating import answer as answer_mod

        got = {}

        async def _chat_talk(agent_id, question, variables=None):
            got.update(variables or {})

            return {'text': 'ответ', 'message_id': 0}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _chat_talk)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        await answer_ask._agent_ask(7, 'вопрос', 'en', profile)

        assert got['make_initiative'] == '0'
        assert 'initiative_kind' not in got


class TestTheWholeTripSurvivesTheExchangeNumber:
    """⚠⚠ Задача 7б: живая поломка на двойной распаковке `_agent_ask`.

    `_agent_ask` когда-то отдавала пару `(текст, ошибка)`, потом переехала на
    тройку `(текст, ошибка, номер обмена)` — номер нужен, чтобы позже отметить
    доставку. Все вызывающие переписали на тройку, кроме одного: `initiative.py`
    остался на `text, error = await _agent_ask(...)`, и круг инициативы падал на
    первом же заходе `ValueError: too many values to unpack (expected 2)`.

    Починка это исправила, но её саму ни один тест не трогал: сочинение
    инициативы целиком (`_one`) в сюите не прогонялось. Следующий откат —
    например, правка `answer.py`, вернувшая старую пару, — всплыл бы снова
    только в бою, тем же `ValueError`, а не здесь.

    Тест гонит `_one` как её гонит `initiative_make`: с живым профилем, живым
    пулом и подменённым агентом. Падение на распаковке он ловит самим фактом
    прогона; а то, что номер обмена действительно доезжает до строки пула
    (`chat_initiative.talk_message_id`), проверяет прямым запросом — именно он
    нужен круга отправки, чтобы потом отметить доставку у соседа.
    """

    async def test_one_card_carries_the_exchange_number_to_the_pool(
            self, monkeypatch, girl):
        from src.dating import answer as answer_mod

        async def _chat_talk(agent_id, question, variables=None):
            # ⚠ Ключи — **все, что отдаёт дверь**: `_agent_ask` разбирает её
            # ответ целиком, и подмена без `extra` роняла бы разбор там, где
            # живой клиент его не роняет.
            return {'text': 'как прошли выходные?', 'message_id': 555111,
                    'intentions': {}, 'extra': {}}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _chat_talk)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        # Без четвёрки здесь уже упало бы `ValueError: too many values to
        # unpack` — ровно то, что случилось на проде.
        got = await initiative_mod._one(
            profile, 7, {'uid': 'u-1', 'name': 'Brian', 'try_no': 1})

        assert got == 'made', f'карточка не сложилась: {got}'

        async with mysql_get_db_async() as db:
            await db.execute(
                "SELECT talk_message_id FROM chat_initiative"
                " WHERE profile_id = %s AND uid = 'u-1'", (girl,))
            row = await db.fetchone()

        assert row is not None, 'карточка не легла в пул'
        assert int(row['talk_message_id'] or 0) == 555111, \
            'номер обмена потерялся по дороге от агента до строки пула'


class TestHeWroteWhileItWasComposed:
    async def test_the_card_is_not_laid(self, monkeypatch, girl):
        """Анкета 48 → Tommy, 01.01.2027: сочиняли 70 секунд, он написал сам."""
        async def _chat_talk(agent_id, question, variables=None):
            async with mysql_get_db_async() as db:
                await db.execute(
                    'INSERT INTO message (profile_id, message_uid,'
                    ' sender_uid, direction, text, source, created_at, received_at)'
                    " VALUES (%s, 'in-mid-1', 'u-mid', 'in', 'hi sweetie',"
                    " 'panel', NOW(), NOW())", (girl,))

            return {'text': 'how was your day?', 'message_id': 1,
                    'intentions': {}, 'extra': {}}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _chat_talk)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        got = await initiative_mod._one(
            profile, 7, {'uid': 'u-mid', 'name': 'Brian', 'try_no': 1})

        assert got == 'написал сам'
        assert not await initiative_mod.chat_initiative_waiting(girl, 'u-mid')


class TestTheTwoSwitches:
    """⚠⚠ Флага два: набор и отправка."""

    async def test_both_are_off_by_default(self, auth_client):
        got = (await auth_client.get(
            f'/api/dating/site/{STAND_SITE}/chat-initiative')).json()['result']

        assert got['chat_initiative_on'] is False
        assert got['chat_initiative_send_on'] is False

    async def test_they_switch_apart(self, auth_client):
        """Набор можно поднять, не поднимая отправку, — это и есть рабочий порядок."""
        try:
            await auth_client.put(
                f'/api/dating/site/{STAND_SITE}/chat-initiative-on',
                json={'chat_initiative_on': True})

            got = (await auth_client.get(
                f'/api/dating/site/{STAND_SITE}/chat-initiative')).json()['result']

            assert got['chat_initiative_on'] is True
            assert got['chat_initiative_send_on'] is False, \
                'набор потянул за собой отправку — пул некому прочитать'
        finally:
            await auth_client.put(
                f'/api/dating/site/{STAND_SITE}/chat-initiative-on',
                json={'chat_initiative_on': False})

    async def test_a_silent_site_is_skipped(self, monkeypatch):
        """Оба флага сняты — круг про сайт не вспоминает."""
        got = await round_mod.initiative_round_run()

        assert got['made'] == 0 and got['sent'] == 0


class TestStaleCards:
    """⚠⚠ Он ответил — карточка стала вредна."""

    async def test_an_answered_pair_loses_its_card(self, girl):
        """Текст сочинялся под тишину: уйдя после его реплики, он прозвучит мимо
        разговора — он спросил о другом, а девушка будто не прочитала."""
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')
        # Он ответил уже после того, как карточка легла.
        await _said(girl, 'u-1', direction='in', minutes_ago=0)

        gone = await round_mod._stale_clean(STAND_SITE)

        assert gone >= 1
        assert await chat_initiative_waiting(girl, 'u-1') == {}

    async def test_a_blocked_pair_loses_its_card(self, girl):
        """Закрылся, пока карточка ждала, — она не уйдёт никогда."""
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')
        await block_add(STAND_SITE, girl, 'u-1', 'Brian')

        assert await round_mod._stale_clean(STAND_SITE) >= 1
        assert await chat_initiative_waiting(girl, 'u-1') == {}

    async def test_a_silent_pair_keeps_its_card(self, girl):
        """Молчит — карточка ждёт своего часа."""
        await _said(girl, 'u-1', direction='in', minutes_ago=300)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')

        await round_mod._stale_clean(STAND_SITE)

        assert await chat_initiative_waiting(girl, 'u-1'), 'карточку сняли зря'


class TestAHumanWriterCountsAsACall:
    """⚠⚠⚠ Реплика, набранная **живым человеком** от имени анкеты, — тоже заход.

    Анкету ведут параллельно человек и агент. Yekaterina → Joe, 24.11.2026: он
    подмигнул, агент ответил, оператор дважды написал ему руками в панели (13:43,
    14:14), а в 16:04 поверх ушла инициатива агента — будто девушка молчала.
    """

    async def test_human_lines_use_up_the_in_row_limit(self, girl):
        """Две реплики оператора при пределе «два подряд» — звать больше нельзя."""
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=399)
        await _said(girl, 'u-1', direction='out', minutes_ago=380, human=True,
                    source='panel')
        await _said(girl, 'u-1', direction='out', minutes_ago=350, human=True,
                    source='panel')

        assert await initiative_mod._quiet(girl, 3600, 3600, 2) == [], \
            'реплики человека не засчитались — инициатива легла поверх них'

    async def test_one_human_line_is_one_call(self, girl):
        """Одна реплика человека — один заход из двух; второй ещё можно."""
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=350, human=True,
                    source='http')

        got = await initiative_mod._quiet(girl, 3600, 3600, 2)

        assert [one['try_no'] for one in got] == [2], \
            'реплика человека должна считаться первым заходом'

    async def test_human_lines_use_up_the_day_limit(self, girl):
        """Дневной предел считает их тем же счётом."""
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=350, human=True,
                    source='panel')

        assert await initiative_mod._quiet(girl, 3600, 3600, 5, 1) == [], \
            'дневной предел не увидел реплики человека'

    async def test_his_answer_resets_human_lines_too(self, girl):
        """Его ответ обнуляет счёт — и человеческие заходы в нём тоже."""
        await _said(girl, 'u-1', direction='out', minutes_ago=500, human=True,
                    source='panel')
        await _said(girl, 'u-1', direction='out', minutes_ago=450, human=True,
                    source='panel')
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=350)

        got = await initiative_mod._quiet(girl, 3600, 3600, 2)

        assert [one['uid'] for one in got] == ['u-1']

    async def test_a_panel_twin_of_ours_is_not_a_human(self, girl):
        """⚠⚠ Отражение нашей реплики из панели — не человек: иначе каждая
        реплика агента считалась бы дважды."""
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=350)
        # Та же реплика (текст «текст»), привезённая импортом панели.
        await _said(girl, 'u-1', direction='out', minutes_ago=350, human=True,
                    source='panel')

        got = await initiative_mod._quiet(girl, 3600, 3600, 1)

        assert [one['uid'] for one in got] == ['u-1'], \
            'близнец из панели засчитан заходом человека'

    async def test_a_human_line_removes_the_waiting_card(self, girl):
        """Карточка, легшая до реплики человека, снимается, а не уходит."""
        await _said(girl, 'u-1', direction='in', minutes_ago=300)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')
        await _said(girl, 'u-1', direction='out', minutes_ago=0, human=True,
                    source='panel')

        gone = await round_mod._stale_clean(STAND_SITE)

        assert gone >= 1
        assert await chat_initiative_waiting(girl, 'u-1') == {}

    async def test_an_agent_line_drops_the_card_too(self, girl):
        """Агентская реплика после карточки её тоже снимает: тишина, под которую
        писался текст, нарушена нами же. ⚠⚠ Olena → 3164202, 12.12.2026: повтор
        Catch Up в 20:55:57, карточка от 16:28 следом в 20:57:37 — две реплики
        подряд, и снова про йогу."""
        await _said(girl, 'u-1', direction='in', minutes_ago=300)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')
        await _said(girl, 'u-1', direction='out', minutes_ago=0)

        assert await round_mod._stale_clean(STAND_SITE) >= 1
        assert await chat_initiative_waiting(girl, 'u-1') == {}

    async def test_a_quick_line_keeps_the_card(self, girl):
        """Быстрый шаблон тишины не нарушает — карточка ждёт."""
        await _said(girl, 'u-1', direction='in', minutes_ago=300)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')
        await _said(girl, 'u-1', direction='out', minutes_ago=0, source='quick')

        await round_mod._stale_clean(STAND_SITE)

        assert await chat_initiative_waiting(girl, 'u-1'), 'карточку сняли зря'


class TestOfflineGirlLosesHerCards:
    """⚠⚠ Девушка ушла из сети — её карточки уходят из пула.

    То же правило, что у рассылки, инвайтов и приставаний (`pool.py`): черновик от
    анкеты не в сети отправить некому, а место в пуле он занимает.

    ⚠ Инициативе это нужнее прочих: её тексты привязаны ко времени сильнее всего —
    «расскажи про свой день», «спроси про планы на вечер», «у нас третий день
    дождь». Пролежав до завтра, такая карточка врёт не тоном, а содержанием.
    """

    def test_the_pool_is_in_the_cleaner_list(self):
        from src.dating.pool import POOL_TABLES

        assert 'chat_initiative' in POOL_TABLES, \
            'карточки инициативы переживут уход анкеты'

    def test_chat_reply_is_not(self):
        """⚠ А черновик ответа — нет, и это не забывчивость.

        Он отвечает **конкретной реплике** и ждёт собеседника, а не свежести:
        вопрос, заданный вчера, ответа не теряет.
        """
        from src.dating.pool import POOL_TABLES

        assert 'chat_reply' not in POOL_TABLES

    async def test_leaving_drops_the_card(self, girl):
        """Уход по концу смены (`pool_drop`) уносит карточку."""
        from src.dating.pool import pool_drop

        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')
        got = await pool_drop(girl, 'смена кончилась')

        assert got.get('chat_initiative') == 1
        assert await chat_initiative_waiting(girl, 'u-1') == {}

    async def test_the_sweeper_catches_the_rest(self, girl):
        """⚠ Страховка на выходы, о которых мы не узнали: сайт выбросил сессию,
        вход не признали, статус сбился в `error`."""
        from src.dating.pool import pool_sweep

        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'как выходные?')

        async with mysql_get_db_async() as db:
            await db.execute("UPDATE profile SET status = 'error' WHERE id = %s",
                             (girl,))
            await db.connection.commit()

        await pool_sweep(STAND_SITE)

        assert await chat_initiative_waiting(girl, 'u-1') == {}

    async def test_sent_cards_survive(self, girl):
        """⚠ Ушедшее — история: по ней считаются заходы. Сотри мы её, вернувшаяся
        анкета начала бы счёт заново и написала бы третий раз при пределе два."""
        from src.dating.pool import pool_drop

        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO chat_initiative (site_id, profile_id, uid, name, body,'
                " try_no, status, sent_at) VALUES (%s, %s, 'u-1', 'Brian', 'ушло',"
                " 1, 'sent', NOW())", (STAND_SITE, girl))
            await db.connection.commit()

        await pool_drop(girl, 'смена кончилась')

        async with mysql_get_db_async() as db:
            await db.execute("SELECT COUNT(*) AS n FROM chat_initiative"
                             " WHERE profile_id = %s AND status = 'sent'", (girl,))
            row = await db.fetchone()

        assert int(row['n']) == 1, 'чистка унесла историю заходов'


class TestBothMustBeOnline:
    """⚠⚠ Отправка идёт, только когда в сети **оба**."""

    async def test_a_sleeping_girl_sends_nothing(self, girl):
        """Девушка не в сети — карточку даже не берут в работу.

        Проверка стоит **в запросе** (`chat_initiative_ready`), а не после: иначе
        круг набирал бы карточки спящих и каждый раз откладывал их, не доходя до
        тех, что можно отправить.
        """
        from src.dating.chat_initiative import chat_initiative_ready

        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'текст')

        async with mysql_get_db_async() as db:
            await db.execute("UPDATE profile SET status = 'offline' WHERE id = %s",
                             (girl,))
            await db.connection.commit()

        ready = await chat_initiative_ready(STAND_SITE)

        assert not [one for one in ready if int(one['profile_id']) == girl]

    async def test_a_sleeping_companion_keeps_the_card(self, monkeypatch, girl):
        """⚠ Собеседник не в сети — карточка **ждёт**, а не гибнет.

        Он вернётся, и она уйдёт: ровно как черновик ответа. Пометки о неудаче
        тоже не ставим — неудачи не было.
        """
        round_mod._sent_at.clear()
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'текст')
        monkeypatch.setattr(round_mod, 'online_check',
                            lambda site_id, uid: {'online': False, 'known': True})

        sent = await round_mod._send(STAND_SITE)

        assert sent == 0
        assert await chat_initiative_waiting(girl, 'u-1'), 'карточку потеряли'

    async def test_both_online_sends(self, monkeypatch, girl):
        """Оба в сети — реплика уходит."""
        outbox = []

        async def _send(profile, presence, uid, text, may_invite=False, **kwargs):
            outbox.append(text)

            return {'ok': True, 'error': ''}

        round_mod._sent_at.clear()
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'текст')
        monkeypatch.setattr(round_mod, 'online_check',
                            lambda site_id, uid: {'online': True, 'known': True})
        monkeypatch.setattr(round_mod, 'send_message', _send)

        sent = await round_mod._send(STAND_SITE)

        assert sent == 1 and outbox == ['текст']
        assert await chat_initiative_waiting(girl, 'u-1') == {}, 'карточка не ушла'


class TestThePauseBetweenSends:
    """⚠⚠ По одной карточке за паузу, и пауза общая на весь сайт.

    Беда, ради которой написано: пул набирается сразу **всем анкетам сайта**, а
    круг уносил по три карточки за тик, не выжидая ничего. Включённая инициатива
    выглядела залпом — десяток девушек пишет первыми в одну минуту, нередко одним
    и тем же людям, сидящим в ленте. Со стороны это не «разговоры
    возобновились», а рассылка.

    ⚠⚠ **Речь только об инициативе в чате** — продолжении затихшего разговора с
    тем, кто девушке уже отвечал. Прочие занятия меряются своими сроками, и эта
    пауза их не касается: она живёт в своём словаре и читается из своей
    настройки.
    """

    @staticmethod
    def _outbox(monkeypatch, online: bool = True) -> list:
        """Отправка и лента — заглушками; наружу сюита не ходит."""
        outbox = []

        async def _send(profile, presence, uid, text, may_invite=False, **kwargs):
            outbox.append(text)

            return {'ok': True, 'error': ''}

        monkeypatch.setattr(round_mod, 'online_check',
                            lambda site_id, uid: {'online': online,
                                                  'known': True})
        monkeypatch.setattr(round_mod, 'send_message', _send)
        round_mod._sent_at.clear()
        round_mod._refused_at.clear()

        return outbox

    async def test_only_one_card_leaves_per_pause(self, monkeypatch, girl):
        """Два готовых черновика — уходит один, второй ждёт своей паузы."""
        outbox = self._outbox(monkeypatch)

        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'первый')
        await chat_initiative_put(STAND_SITE, girl, 'u-2', 'Colin', 'второй')

        assert await round_mod._send(STAND_SITE) == 1
        assert await round_mod._send(STAND_SITE) == 0, \
            'вторая карточка ушла сразу — паузы нет'
        assert outbox == ['первый'], 'очередь не от старой карточки к свежей'
        assert await chat_initiative_waiting(girl, 'u-2'), 'вторую потеряли'

    async def test_a_man_who_closed_does_not_hold_the_others(self, monkeypatch, girl):
        """Он закрылся — пара в «Не пишем», а заход идёт к следующей карточке."""
        self._outbox(monkeypatch)
        sent = []

        async def _send(profile, presence, uid, text, **kwargs):
            sent.append(uid)
            if uid == 'u-1':
                return {'ok': False, 'response': '', 'error':
                        'сайт ответил 200: {"Reason":"ERROR_MESSAGE_USER_DENY"}'}
            return {'ok': True, 'error': ''}

        monkeypatch.setattr(round_mod, 'send_message', _send)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'первый')
        await chat_initiative_put(STAND_SITE, girl, 'u-2', 'Colin', 'второй')

        assert await round_mod._send(STAND_SITE) == 1
        assert sent == ['u-1', 'u-2']
        assert (girl, 'u-1') in await block_pairs(STAND_SITE, 'chat')

    async def test_a_man_the_site_calls_absent_yields_the_next_slot(
            self, monkeypatch, girl):
        """«Его нет» — следующая пауза достаётся другой карточке, он ждёт час."""
        self._outbox(monkeypatch)
        tried = []

        async def _send(profile, presence, uid, text, **kwargs):
            tried.append(uid)
            if uid == 'u-1':
                return {'ok': False, 'offline': True,
                        'error': 'сайт не принял кадр: target'}
            return {'ok': True, 'error': ''}

        monkeypatch.setattr(round_mod, 'send_message', _send)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'первый')
        await chat_initiative_put(STAND_SITE, girl, 'u-2', 'Colin', 'второй')

        assert await round_mod._send(STAND_SITE) == 0
        round_mod._sent_at.clear()
        assert await round_mod._send(STAND_SITE) == 1
        assert tried == ['u-1', 'u-2'], 'отказавший снова занял паузу'
        assert await chat_initiative_waiting(girl, 'u-1'), 'карточку потеряли'

        # Час прошёл — пробуем его снова.
        round_mod._sent_at.clear()
        round_mod._refused_at[(STAND_SITE, 'u-1')] -= \
            round_mod.INITIATIVE_REFUSED_REST_SEC + 1
        await round_mod._send(STAND_SITE)
        assert tried == ['u-1', 'u-2', 'u-1']

    async def test_the_waiting_card_goes_when_the_pause_runs_out(self, monkeypatch,
                                                                 girl):
        """Пауза вышла — ждавшая карточка уходит следующим заходом."""
        import time

        outbox = self._outbox(monkeypatch)

        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'первый')
        await chat_initiative_put(STAND_SITE, girl, 'u-2', 'Colin', 'второй')

        await round_mod._send(STAND_SITE)
        # Отодвигаем отметку на умолчание (три минуты) с запасом.
        round_mod._sent_at[STAND_SITE] = time.time() - 200

        assert await round_mod._send(STAND_SITE) == 1
        assert outbox == ['первый', 'второй']

    async def test_the_pause_covers_the_whole_site(self, monkeypatch, girl,
                                                   auth_client):
        """⚠⚠ Пауза **на сайт**, а не на анкету: залп и получается из того, что
        пишут все разом.

        Предел на каждую девушку его не разредил бы — двенадцать анкет дали бы
        двенадцать реплик в одну минуту, каждая «в рамках своей паузы».
        """
        outbox = self._outbox(monkeypatch)

        other = int((await auth_client.post('/api/dating/profile', json={
            'site_id': STAND_SITE,
            'login': f'init-pause-{uuid.uuid4().hex[:8]}@example.com',
            'password': 'x'})).json()['result'])

        try:
            async with mysql_get_db_async() as db:
                await db.execute("UPDATE profile SET status = 'online'"
                                 ' WHERE id = %s', (other,))
                await db.connection.commit()

            await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'её')
            await chat_initiative_put(STAND_SITE, other, 'u-2', 'Colin', 'соседки')

            assert await round_mod._send(STAND_SITE) == 1
            assert await round_mod._send(STAND_SITE) == 0, \
                'вторая девушка написала в ту же минуту — пауза считается по анкете'
            assert len(outbox) == 1
        finally:
            async with mysql_get_db_async() as db:
                await db.execute('DELETE FROM chat_initiative WHERE profile_id = %s',
                                 (other,))
                await db.execute('DELETE FROM profile WHERE id = %s', (other,))
                await db.connection.commit()

    async def test_nobody_online_does_not_spend_the_pause(self, monkeypatch, girl):
        """⚠⚠ Отправлять некому — пауза не тратится.

        Она мерит промежутки между **ушедшими** репликами, а не между заходами
        круга: отметь мы заход впустую, первая же тихая минута отодвинула бы
        готовую карточку на целую паузу.
        """
        self._outbox(monkeypatch, online=False)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'текст')

        assert await round_mod._send(STAND_SITE) == 0
        assert STAND_SITE not in round_mod._sent_at, \
            'пустой заход съел паузу'

    async def test_a_site_refusal_ends_the_run(self, monkeypatch, girl):
        """⚠ Отказ сайта кончает заход, а не ведёт ко второй карточке.

        Причина у него почти всегда общая — сессия протухла, сайт попросил
        подождать, — и дослать вторую значило бы собрать тот же отказ, кормя
        счётчик обращений сайта.
        """
        tries = []

        async def _send(profile, presence, uid, text, may_invite=False, **kwargs):
            tries.append(text)

            return {'ok': False, 'error': 'сайт отказал'}

        monkeypatch.setattr(round_mod, 'online_check',
                            lambda site_id, uid: {'online': True, 'known': True})
        monkeypatch.setattr(round_mod, 'send_message', _send)
        round_mod._sent_at.clear()

        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'первый')
        await chat_initiative_put(STAND_SITE, girl, 'u-2', 'Colin', 'второй')

        assert await round_mod._send(STAND_SITE) == 0
        assert tries == ['первый'], 'заход пошёл за второй карточкой после отказа'
        assert (await chat_initiative_waiting(girl, 'u-1'))['error'], \
            'причина отказа не записана — круг возьмётся за ту же строку снова'

    async def test_the_pause_is_a_site_setting(self, auth_client):
        """⚠ Срок берётся из настройки сайта и считается в **минутах**.

        Умолчание — три минуты: инициатива возвращается к **начатому** разговору,
        и спешить ей некуда — человек уже знаком с девушкой и зайдёт в чат ещё.
        """
        assert await round_mod._send_every(STAND_SITE) == 3 * 60, \
            'умолчание разошлось с реестром'

        before = (await auth_client.get(
            f'/api/dating/site/{STAND_SITE}')).json()['result']['settings']
        try:
            await auth_client.put(
                f'/api/dating/site/{STAND_SITE}',
                json={'settings': {**before,
                                   'chat_initiative_send_every': '7'}})

            assert await round_mod._send_every(STAND_SITE) == 7 * 60, \
                'круг не видит паузу, поставленную на странице'
        finally:
            await auth_client.put(f'/api/dating/site/{STAND_SITE}',
                                  json={'settings': before})

    async def test_zero_means_no_pause(self, monkeypatch, auth_client, girl):
        """⚠ Ноль — законное «без паузы», а не «не отправлять».

        Выключатель у занятия свой (`chat_initiative_send_on`), и отменять
        отправку сроком значило бы два выключателя об одном. На деле ноль значит
        «по карточке в минуту»: чаще круг не просыпается.
        """
        outbox = self._outbox(monkeypatch)

        before = (await auth_client.get(
            f'/api/dating/site/{STAND_SITE}')).json()['result']['settings']
        try:
            await auth_client.put(
                f'/api/dating/site/{STAND_SITE}',
                json={'settings': {**before,
                                   'chat_initiative_send_every': '0'}})

            assert await round_mod._send_every(STAND_SITE) == 0

            await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'первый')
            await chat_initiative_put(STAND_SITE, girl, 'u-2', 'Colin', 'второй')

            assert await round_mod._send(STAND_SITE) == 1
            assert await round_mod._send(STAND_SITE) == 1, \
                'при нулевой паузе круг всё равно выжидает'
            assert outbox == ['первый', 'второй']
        finally:
            await auth_client.put(f'/api/dating/site/{STAND_SITE}',
                                  json={'settings': before})

    def test_the_old_constant_is_gone(self):
        """⚠⚠ Константа «три карточки за тик» не должна вернуться.

        Она отвечала на тот же вопрос, что настройка, — «сколько реплик уходит
        разом», — и вернись она, частота считалась бы в двух местах: круг выжидал
        бы паузу и всё равно отправлял тройку.
        """
        assert not hasattr(round_mod, 'INITIATIVE_ROUND_SEND'), \
            'частота отправки снова в коде — её задаёт настройка сайта'


class TestTheRepeatCallWaitsItsOwnTerm:
    """⚠⚠ Первый заход меряется минутами, повторные — своим сроком в часах."""

    async def test_the_first_call_ignores_the_reset_term(self, girl):
        """⚠ Первому заходу новый срок не указ: его срок — минутный.

        Иначе настройка превратилась бы в «через сколько вообще заговаривать», и
        минутный срок перестал бы значить что-либо.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=200)
        await _said(girl, 'u-1', direction='out', minutes_ago=180)

        got = await initiative_mod._quiet(girl, 3600, 3600, 2,
                                          reset_sec=24 * 3600)

        assert [one['uid'] for one in got] == ['u-1'], \
            'первый заход стал ждать суточный срок'

    async def test_the_second_call_waits_the_hours(self, girl):
        """⚠⚠ Заход уже был, он молчит — ждём суточный срок, а не минутный.

        Тишина здесь три часа: минутный срок (час) вышел, суточный — нет.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=180)
        await _card_sent(girl, 'u-1', minutes_ago=180)

        assert await initiative_mod._quiet(girl, 3600, 3600, 2,
                                           reset_sec=24 * 3600) == [], \
            'повторный заход ушёл по минутному сроку'

    async def test_the_second_call_goes_when_the_hours_run_out(self, girl):
        """⚠ Суточный срок вышел — заход уходит, и это заход номер два."""
        await _said(girl, 'u-1', direction='in', minutes_ago=4000)
        await _said(girl, 'u-1', direction='out', minutes_ago=3000)
        await _card_sent(girl, 'u-1', minutes_ago=3000)

        got = await initiative_mod._quiet(girl, 3600, 3600, 2,
                                          reset_sec=24 * 3600)

        assert [one['uid'] for one in got] == ['u-1']
        assert [one['try_no'] for one in got] == [2], \
            'номер захода не вырос — счёт «подряд» не считает прошлый заход'

    async def test_the_ceiling_still_holds(self, girl):
        """⚠⚠ Срок говорит «когда», потолок — «сколько»; второго счётчика нет.

        Два захода при пределе два: суточный срок вышел давно, и всё равно не
        зовём. Иначе сброс стал бы способом обойти потолок.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=9000)
        await _said(girl, 'u-1', direction='out', minutes_ago=8000)
        await _card_sent(girl, 'u-1', minutes_ago=8000)
        await _card_sent(girl, 'u-1', minutes_ago=4000)

        assert await initiative_mod._quiet(girl, 3600, 3600, 2,
                                           reset_sec=24 * 3600) == [], \
            'третий заход при пределе два — потолок перестал держать'

    async def test_zero_keeps_todays_behaviour(self, girl):
        """⚠ Ноль — «сброса нет»: повторы идут по минутному сроку, как прежде."""
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=180)
        await _card_sent(girl, 'u-1', minutes_ago=180)

        got = await initiative_mod._quiet(girl, 3600, 3600, 2, reset_sec=0)

        assert [one['uid'] for one in got] == ['u-1'], \
            'ноль в сроке изменил прежнее поведение'

    async def test_his_answer_returns_the_pair_to_the_minute_term(self, girl):
        """⚠⚠ Ответил — счёт обнулён, и следующий заход снова **первый**.

        То есть меряется минутами, а не сутками: разговор жив, и ждать сутки,
        чтобы вернуться к затихшей беседе, значило бы её потерять.
        """
        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _card_sent(girl, 'u-1', minutes_ago=350)
        await _said(girl, 'u-1', direction='in', minutes_ago=300)
        await _said(girl, 'u-1', direction='out', minutes_ago=180)

        got = await initiative_mod._quiet(girl, 3600, 3600, 2,
                                          reset_sec=24 * 3600)

        assert [one['uid'] for one in got] == ['u-1'], \
            'его ответ не вернул пару на минутный срок'
        assert [one['try_no'] for one in got] == [1]


class TestTheManualReset:
    """⚠⚠ Сброс руками: пара, упёршаяся в потолок, отпускается щелчком."""

    async def test_a_capped_pair_is_released(self, girl):
        """Заход был, он молчит, потолок один — сброс возвращает пару в отбор."""
        from src.dating.chat_initiative import chat_initiative_reset

        await _said(girl, 'u-1', direction='in', minutes_ago=4000)
        await _said(girl, 'u-1', direction='out', minutes_ago=3900)
        await _card_sent(girl, 'u-1', minutes_ago=3800)

        assert await initiative_mod._quiet(girl, 3600, 3600, 1) == [], \
            'пара не упёрлась в потолок — тест проверяет не то, что думает'

        assert await chat_initiative_reset(girl, 'u-1') is True

        got = await initiative_mod._quiet(girl, 3600, 3600, 1)

        assert [one['uid'] for one in got] == ['u-1'], \
            'сброс не вернул пару в отбор'
        assert [one['try_no'] for one in got] == [1], \
            'номер захода не начался заново'

    async def test_a_pair_without_sent_cards_answers_false(self, girl):
        """⚠ Обнулять нечего — это не ошибка, а ответ «нечего»."""
        from src.dating.chat_initiative import chat_initiative_reset

        await _said(girl, 'u-1', direction='in', minutes_ago=400)

        assert await chat_initiative_reset(girl, 'u-1') is False

    async def test_cards_after_the_reset_are_counted_again(self, girl):
        """⚠⚠ Сброс сдвигает границу счёта, а не выключает его.

        Иначе один щелчок снимал бы потолок с пары навсегда, и девушка звала бы
        молчащего без конца.
        """
        from src.dating.chat_initiative import chat_initiative_reset

        await _said(girl, 'u-1', direction='in', minutes_ago=4000)
        await _said(girl, 'u-1', direction='out', minutes_ago=3900)
        await _card_sent(girl, 'u-1', minutes_ago=3800)
        await chat_initiative_reset(girl, 'u-1')

        # ⚠ Отметка ложится на `NOW()`, а карточка ниже — тоже на «сейчас»;
        # сдвигаем отметку в прошлое, чтобы порядок событий был настоящим:
        # сперва человек нажал, потом круг отправил. Без сдвига обе встают в одну
        # секунду, и строгое сравнение счёта их не различает — то есть тест
        # проверял бы не то, что думает.
        async with mysql_get_db_async() as db:
            await db.execute(
                'UPDATE chat_initiative SET reset_at = NOW() - INTERVAL 5 MINUTE'
                ' WHERE profile_id = %s AND uid = %s AND reset_at IS NOT NULL',
                (int(girl), 'u-1'))
            await db.connection.commit()

        # После сброса ушла ещё одна карточка — счёт обязан её увидеть.
        await _card_sent(girl, 'u-1', minutes_ago=0)

        assert await initiative_mod._quiet(girl, 3600, 3600, 1) == [], \
            'карточка после сброса не посчитана — потолок снят навсегда'

    async def test_the_reset_clears_the_day_too(self, girl):
        """⚠⚠ Сброс двигает границу **обоих** счётов — отпущено, так отпущено.

        Прежде дневной мерился от «сутки назад» и отметки не видел: человек
        нажимал «отпустить пару», счёт «подряд» обнулялся, а пара стояла дальше
        — «за сутки 1 из 1». Кнопка, которая не отпускает, хуже отсутствующей.
        """
        from src.dating.chat_initiative import chat_initiative_reset

        await _said(girl, 'u-1', direction='in', minutes_ago=400)
        await _said(girl, 'u-1', direction='out', minutes_ago=300)
        for minutes in (200, 150):
            await _card_sent(girl, 'u-1', minutes_ago=minutes)

        assert await initiative_mod._quiet(girl, 3600, 3600, 5,
                                           max_day=2) == [], \
            'пара не упёрлась в дневной предел — проверять нечего'

        await chat_initiative_reset(girl, 'u-1')

        got = await initiative_mod._quiet(girl, 3600, 3600, 5, max_day=2)

        assert [one['uid'] for one in got] == ['u-1'], \
            'сброс не снял дневной предел — пара стоит до завтра'


class TestTheSelectionWindow:
    """⚠⚠ Окно отбора: `LIMIT` применяется **после** отбора, а не до него."""

    async def test_an_old_pair_is_found_behind_a_crowd_of_unfit_ones(self, girl):
        """⚠⚠ Негодные пары не должны съедать окно.

        `_quiet` берёт пары порядком «свежая тишина сверху» и ограничивает их
        числом. Пока счёт заходов стоил запроса на строку, окно наполнялось
        **до** отбора — и годная пара, молчащая дольше всех, в него не попадала,
        если свежих было больше окна. Со суточным сроком повторного захода это
        ломало бы занятие молча: годные при нём — как раз самые старые пары.

        Негодных здесь делаем неотвеченными инвайтами (ни одной входящей): они
        проходят срок, но отбор их не берёт — ровно тот случай, что съедал окно.
        """
        for n in range(30):
            await _said(girl, f'inv-{n}', direction='out', minutes_ago=10)

        await _said(girl, 'u-old', direction='in', minutes_ago=4000)
        await _said(girl, 'u-old', direction='out', minutes_ago=3900)

        got = await initiative_mod._quiet(girl, 300, 300, 2)

        assert [one['uid'] for one in got] == ['u-old'], \
            'годная пара потерялась за толпой негодных — окно наполняется до отбора'


class TestTheResetTermIsRead:
    """Срок повторного захода: часы настройки → секунды кода."""

    async def test_zero_by_default(self):
        """⚠ У стендового сайта настройка не стоит — значит «сброса нет»."""
        assert await initiative_mod._reset_after(STAND_SITE) == 0

    async def test_hours_become_seconds(self, auth_client):
        """⚠ Настройка в часах, код считает в секундах: 24 → 86400."""
        before = (await auth_client.get(
            f'/api/dating/site/{STAND_SITE}')).json()['result']['settings']
        try:
            await auth_client.put(
                f'/api/dating/site/{STAND_SITE}',
                json={'settings': {**before,
                                   'chat_initiative_reset_after': '24'}})

            assert await initiative_mod._reset_after(STAND_SITE) == 24 * 3600, \
                'код не видит срок, поставленный на странице'
        finally:
            await auth_client.put(f'/api/dating/site/{STAND_SITE}',
                                  json={'settings': before})


class TestTheCardGetsOld:
    """⚠⚠ Карточка старше срока не уходит — её сочиняют заново.

    Живой случай: Anastasiya → Semen (Step2Love, 20.11.2026) — карточка
    сочинена утром под тишину того часа, а уйти могла, когда он появится, хоть
    через сутки. ⚠ Проверка стоит у отправки: пока его нет, пересочинять
    незачем — каждая карточка стоит вызова агента.
    """

    @staticmethod
    async def _age(profile_id: int, hours: int) -> None:
        async with mysql_get_db_async() as db:
            await db.execute(
                'UPDATE chat_initiative SET created_at = NOW() - INTERVAL %s HOUR'
                " WHERE profile_id = %s AND status = 'draft'",
                (int(hours), int(profile_id)))
            await db.connection.commit()

    @staticmethod
    def _outbox(monkeypatch, online: bool) -> list:
        outbox = []

        async def _send(profile, presence, uid, text, may_invite=False, **kwargs):
            outbox.append(text)

            return {'ok': True, 'error': ''}

        async def _keep(site_id):
            return 6 * 3600

        monkeypatch.setattr(round_mod, 'online_check',
                            lambda site_id, uid: {'online': online, 'known': True})
        monkeypatch.setattr(round_mod, 'send_message', _send)
        monkeypatch.setattr(round_mod, '_card_keep_sec', _keep)
        round_mod._sent_at.clear()

        return outbox

    async def test_an_old_card_is_dropped_when_he_comes(self, monkeypatch, girl):
        outbox = self._outbox(monkeypatch, online=True)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'утренний текст')
        await self._age(girl, 7)

        sent = await round_mod._send(STAND_SITE)

        assert sent == 0 and outbox == [], 'протухший текст ушёл'
        assert await chat_initiative_waiting(girl, 'u-1') == {}, 'карточка осталась'
        assert round_mod.round_mem_due(round_mod._sent_at, STAND_SITE, 60), \
            'пауза потрачена, хотя ничего не ушло'

    async def test_an_old_card_waits_while_he_is_away(self, monkeypatch, girl):
        """Его нет — карточку не трогаем: пересочинять впустую незачем."""
        self._outbox(monkeypatch, online=False)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'утренний текст')
        await self._age(girl, 30)

        await round_mod._send(STAND_SITE)

        assert await chat_initiative_waiting(girl, 'u-1'), 'карточку убрали зря'

    async def test_a_fresh_card_goes(self, monkeypatch, girl):
        outbox = self._outbox(monkeypatch, online=True)
        await chat_initiative_put(STAND_SITE, girl, 'u-1', 'Brian', 'свежий текст')
        await self._age(girl, 5)

        assert await round_mod._send(STAND_SITE) == 1
        assert outbox == ['свежий текст']

    def test_the_setting_is_in_hours_and_zero_means_never(self):
        from src.dating.site_setting import SITE_KNOWN

        one = SITE_KNOWN['chat_initiative_card_hours']

        assert one['kind'] == 'number' and one['min'] == 0
        assert 'час' in one['title']
