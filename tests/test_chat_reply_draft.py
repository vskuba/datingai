"""Ответ в чате пишется заранее и ждёт собеседника в сети.

## ⚠⚠ Зачем

Ответ сочинялся и уходил одним движением: нет собеседника в сети — круг уходил, не
спросив агента. По деньгам верно, но у этого две цены.

Первая: в панели пусто. «Ответ готовится» ничем не отличалось от «ничего не
происходит» — с этого вопроса всё и началось.

Вторая: собеседник вернулся и ждёт ещё круг плюс десяток секунд на LLM.

Теперь текст пишется сразу, ложится строкой в `chat_reply` и уходит первым же
кругом, который застал человека в сети. Механизм тот же, что у писем
(`mail_reply`): строка со `status = 'draft'`, показ последней репликой разговора,
отправка отдельно от сочинения.

⚠ **Наружу сюита не ходит** (`testing.md`): агент и отправка подменяются.
"""

import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating import answer as answer_mod
from src.dating.chat_reply import (chat_reply_failed, chat_reply_pending,
                                   chat_reply_put, chat_reply_sent,
                                   chat_reply_waiting)
from src.dating.site_setting import SITE_KNOWN
from src.dating import answer_waiting

pytestmark = pytest.mark.chat

STAND_SITE = 999_343


async def _said(profile_id: int, uid: str, text: str = 'привет',
                direction: str = 'in') -> int:
    """Реплика в переписке. Возвращает её номер — он же повод написать."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            '  message_uid, direction) VALUES (%s, %s, %s, %s, %s, %s)',
            (int(profile_id), uid, 'Someone', text,
             f'zz-{uuid.uuid4().hex[:12]}', direction))
        await db.connection.commit()

        return int(db.lastrowid)


class TestTheDraftLives:
    """Черновик кладётся, находится и снимается."""

    async def test_it_is_found_by_its_reason(self, girl):
        message_id = await _said(girl, 'u-1')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')

        got = await chat_reply_waiting(girl, message_id)

        assert got['body'] == 'ответ'

    async def test_a_new_reason_has_no_draft(self, girl):
        """⚠⚠ Протухание даром: написал он снова — повод другой.

        Ключ стоит на реплике, а не на паре. Иначе пришлось бы сверять времена
        руками и однажды отправить ответ на позавчерашнее.
        """
        first = await _said(girl, 'u-1', 'первое')
        await chat_reply_put(STAND_SITE, girl, first, 'u-1', 'Brian', 'ответ')
        second = await _said(girl, 'u-1', 'второе')

        assert await chat_reply_waiting(girl, second) == {}, \
            'к новой реплике подошёл старый черновик'

    async def test_twice_is_one_draft(self, girl):
        """⚠ Круг ходит раз в минуту и запросто зайдёт дважды на ту же реплику."""
        message_id = await _said(girl, 'u-1')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'первый')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'второй')

        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) AS n, MIN(body) AS body'
                             ' FROM chat_reply WHERE message_id = %s', (message_id,))
            row = await db.fetchone()

        assert int(row['n']) == 1, 'второй заход завёл второй ответ тому же человеку'
        assert row['body'] == 'первый', 'повтор перетёр уже написанное'

    async def test_sent_leaves_the_pool(self, girl):
        message_id = await _said(girl, 'u-1')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')
        got = await chat_reply_waiting(girl, message_id)
        await chat_reply_sent(int(got['id']))

        assert await chat_reply_waiting(girl, message_id) == {}

    async def test_failure_keeps_it_waiting(self, girl):
        """⚠ Неудача оставляет черновик в пуле с причиной, а не хоронит его.

        `failed` похоронил бы ответ на живую реплику, и оживить его можно было бы
        только правкой базы руками.
        """
        message_id = await _said(girl, 'u-1')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')
        got = await chat_reply_waiting(girl, message_id)
        await chat_reply_failed(int(got['id']), 'сайт отказал')

        again = await chat_reply_waiting(girl, message_id)

        assert again, 'черновик пропал после неудачи'
        assert again['error'] == 'сайт отказал'


class TestItShowsInTheTalk:
    """Черновик виден в разговоре — иначе всё это незачем."""

    async def test_the_pending_reply_is_returned(self, girl):
        message_id = await _said(girl, 'u-1')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')

        got = await chat_reply_pending(girl, 'u-1')

        assert [one['body'] for one in got] == ['ответ']

    async def test_a_stale_draft_is_hidden(self, girl):
        """⚠⚠ Показываем только тот, чей повод всё ещё последний.

        Иначе рядом со свежей репликой висел бы ответ на предыдущую — человек
        прочитал бы его как наш следующий ход, хотя круг его уже не отправит.
        """
        first = await _said(girl, 'u-1', 'первое')
        await chat_reply_put(STAND_SITE, girl, first, 'u-1', 'Brian', 'старый ответ')
        await _said(girl, 'u-1', 'второе')

        assert await chat_reply_pending(girl, 'u-1') == []

    async def test_the_endpoint_puts_it_last(self, auth_client, girl):
        """⚠ В ленте он **последний** и **без времени**.

        Поставь мы `created_at`, строка встала бы между репликами и читалась бы
        как отправленная: будто ответ ушёл, а собеседник продолжил, не заметив.
        """
        message_id = await _said(girl, 'u-1', 'вопрос')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')

        got = (await auth_client.get(
            f'/api/dating/profile/{girl}/message?uid=u-1')).json()['result']

        # Ручка отдаёт свежими сверху — ждущее идёт первым.
        assert got[0]['pending'] is True
        assert got[0]['text'] == 'ответ'
        assert got[0]['created_at'] is None, 'у черновика появилось время'
        assert got[0]['direction'] == 'out'

    async def test_the_draft_says_when_it_was_written(self, auth_client, girl):
        """⚠⚠ Время черновика едет **своим** полем, а не в `created_at`.

        «За сколько мы готовили ответ» — вопрос, с которым в это окно и
        приходят: у Step2Love разговор живёт минутами, и 08.11.2026 ответ
        Марины опоздал к Lance на сорок секунд. Без времени черновика с экрана
        это не читается никак.

        А `created_at` остаётся пустым: с ним карточка встала бы между
        репликами и читалась бы как отправленная.
        """
        message_id = await _said(girl, 'u-1', 'вопрос')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')
        row = (await chat_reply_pending(girl, 'u-1'))[0]

        got = (await auth_client.get(
            f'/api/dating/profile/{girl}/message?uid=u-1')).json()['result']

        assert got[0]['created_at'] is None, 'у черновика появилось время реплики'
        assert got[0]['made_at'], 'черновик не сказал, когда он написан'
        assert str(got[0]['made_at']).replace('T', ' ')[:19] \
            == str(row['created_at'])[:19], 'время черновика не его собственное'

    async def test_the_list_preview_stays_clean(self, auth_client, girl):
        """⚠ В предпросмотр списка черновик **не** идёт.

        Страница берёт оттуда одну последнюю реплику в строку: черновик в ней
        читался бы как «уже ответили» про разговор, который ждёт отправки.
        """
        message_id = await _said(girl, 'u-1', 'вопрос')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')

        got = (await auth_client.get(
            f'/api/dating/chat/dialogs?site_id={STAND_SITE}&profile_id={girl}')
        ).json()['result']
        row = next(one for one in got['contacts'] if one['uid'] == 'u-1')

        assert [one['text'] for one in row['messages_last']] == ['вопрос']


async def _never(*args, **kwargs):
    return False


class TestTheRoundWritesAhead:
    """⚠⚠ Главное: офлайн больше не значит «не спрашиваем агента»."""

    @pytest.fixture
    def quiet(self, monkeypatch):
        """Агент отвечает, отправка считается; «в сети» задаётся тестом."""
        sent = []

        # ⚠ Подпись повторяет живую целиком, включая `anyway`: заглушка без него
        # ловила бы `TypeError` вместо проверки правила.
        async def _ask(agent_id, question, language, profile, history='', uid='',
                       anyway=False, name='', **_):
            return 'готовый ответ', '', 0, {}

        async def _send(profile, presence, uid, text, **_):
            sent.append(text)

            return {'ok': True, 'error': ''}

        monkeypatch.setattr(answer_mod, '_agent_ask', _ask)
        monkeypatch.setattr(answer_mod, 'send_message', _send)

        return sent

    def _offline(self, monkeypatch):
        monkeypatch.setattr(answer_mod, 'online_sure',
                            lambda site_id, uid: False)
        # ⚠ И свежая реплика не отпирает дверь (`online_wrote_recently`): строка
        # сюиты легла только что, а тест изображает ушедшего.
        monkeypatch.setattr(answer_mod, 'online_wrote_recently', _never)

    def _online(self, monkeypatch):
        monkeypatch.setattr(answer_mod, 'online_sure',
                            lambda site_id, uid: True)

    async def _run(self, girl):
        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        return await answer_mod.answer_run(profile, {}, 7)

    async def test_offline_still_writes_the_answer(self, monkeypatch, quiet, girl):
        message_id = await _said(girl, 'u-1', 'вопрос')
        self._offline(monkeypatch)

        got = await self._run(girl)

        assert got['asked'] == 1, 'агента не спросили — черновика не будет'
        assert got['drafted'] == 1
        assert quiet == [], 'ответ ушёл человеку, которого нет в сети'
        assert (await chat_reply_waiting(girl, message_id))['body'] == 'готовый ответ'

    async def test_the_waiting_draft_goes_out(self, monkeypatch, quiet, girl):
        """Собеседник вернулся — ответ уходит, и агента не спрашивают снова."""
        message_id = await _said(girl, 'u-1', 'вопрос')
        self._offline(monkeypatch)
        await self._run(girl)

        self._online(monkeypatch)
        got = await self._run(girl)

        assert quiet == ['готовый ответ']
        assert got['asked'] == 0, 'за готовый текст заплатили второй раз'
        assert got['sent'] == 1
        assert await chat_reply_waiting(girl, message_id) == {}

    async def test_online_writes_and_sends_at_once(self, monkeypatch, quiet, girl):
        """Человек в сети — ничего не ждём: пишем и тут же отправляем."""
        await _said(girl, 'u-1', 'вопрос')
        self._online(monkeypatch)

        got = await self._run(girl)

        assert got['drafted'] == 1 and got['sent'] == 1
        assert quiet == ['готовый ответ']

    async def test_a_failed_send_keeps_the_draft(self, monkeypatch, quiet, girl):
        """Отказ сайта не стоит нового вызова LLM: текст остаётся."""
        message_id = await _said(girl, 'u-1', 'вопрос')

        async def _send(profile, presence, uid, text, **_):
            return {'ok': False, 'error': 'сайт отказал'}

        monkeypatch.setattr(answer_mod, 'send_message', _send)
        self._online(monkeypatch)
        await self._run(girl)

        again = await chat_reply_waiting(girl, message_id)

        assert again['body'] == 'готовый ответ'
        assert again['error'] == 'сайт отказал'

    async def test_the_retry_pause_does_not_hold_a_draft(self, monkeypatch, quiet, girl):
        """⚠⚠ Выдержка повтора сторожит вызовы LLM, а не отправку.

        После сочинения ставится `answer_tried_at`, и пара выпадала бы из выборки
        на `ANSWER_RETRY_SEC`. Готовый текст пролежал бы эти пять минут при
        собеседнике в сети — ровно та задержка, ради которой всё делалось.
        """
        await _said(girl, 'u-1', 'вопрос')
        self._offline(monkeypatch)
        await self._run(girl)

        # Выдержку не двигаем: попытка отмечена только что, и без послабления
        # пара в выборку не попала бы.
        self._online(monkeypatch)
        got = await self._run(girl)

        assert got['sent'] == 1, 'готовый ответ ждал выдержки повтора'


class TestAReadyDraftOverridesTheRetryGate:
    """⚠ Готовый черновик снимает выдержку повтора.

    Выдержка (`answer_tried_at`) сторожит **вызовы LLM**: агента про то же
    сообщение не спрашивают чаще, чем раз в `ANSWER_RETRY_SEC`. У пары с готовым
    текстом спрашивать нечего — осталась отправка, и она бесплатна.

    ⚠ Порога свежести здесь больше нет: его убрали целиком, и вместе с ним отпало
    послабление, которое его обходило.
    """

    async def test_a_draft_beats_the_retry_pause(self, girl):
        """Попытка отмечена только что, но текст уже есть — пара в работе."""
        message_id = await _said(girl, 'u-1')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')

        async with mysql_get_db_async() as db:
            await db.execute('UPDATE message SET answer_tried_at = NOW()'
                             ' WHERE id = %s', (message_id,))
            await db.connection.commit()

        got = await answer_waiting._waiting_find(girl, 10, [], False)

        assert [one['id'] for one in got if one['sender_uid'] == 'u-1'] \
            == [message_id]

    async def test_without_a_draft_the_pause_holds(self, girl):
        """⚠ Без черновика выдержка работает: агента не спрашивают дважды подряд."""
        message_id = await _said(girl, 'u-1')

        async with mysql_get_db_async() as db:
            await db.execute('UPDATE message SET answer_tried_at = NOW()'
                             ' WHERE id = %s', (message_id,))
            await db.connection.commit()

        got = await answer_waiting._waiting_find(girl, 10, [], False)

        assert [one for one in got if one['sender_uid'] == 'u-1'] == []


class TestDraftsWaitAsLongAsNeeded:
    """⚠⚠ Срока жизни у черновика нет: он висит, пока адресат не появится.

    Сперва я завёл такой срок — и сущность оказалась лишней. Порог свежести
    сторожит **не опоздание, а массовый импорт**: панель приносит переписку за
    большой срок разом, и без порога первый же заход разослал бы ответы на всё
    подряд. Черновик эту проверку уже прошёл — в тот момент, когда его писали,
    повод был свежим.

    Раз текст сочинён законно, он имеет право дойти. Второй срок понадобился бы
    только затем, чтобы ограничить это право: число ради ограничения числа.
    """

    async def test_an_old_draft_still_goes_out(self, monkeypatch, girl):
        """Черновику двое суток, адресат появился — ответ уходит."""
        sent = []

        async def _ask(agent_id, question, language, profile, history='', uid='',
                       anyway=False, name='', initiative='', **_):
            return 'не должны спрашивать', '', 0, {}

        async def _send(profile, presence, uid, text, **_):
            sent.append(text)

            return {'ok': True, 'error': ''}

        message_id = await _said(girl, 'u-1', 'вопрос')
        await chat_reply_put(STAND_SITE, girl, message_id, 'u-1', 'Brian', 'ответ')

        async with mysql_get_db_async() as db:
            await db.execute(
                'UPDATE chat_reply SET created_at = NOW() - INTERVAL 48 HOUR'
                ' WHERE message_id = %s', (message_id,))
            await db.connection.commit()

        monkeypatch.setattr(answer_mod, '_agent_ask', _ask)
        monkeypatch.setattr(answer_mod, 'send_message', _send)
        monkeypatch.setattr(answer_mod, 'online_sure',
                            lambda site_id, uid: True)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = dict(await db.fetchone())

        got = await answer_mod.answer_run(profile, {}, 7)

        assert sent == ['ответ'], 'двухдневный черновик не ушёл'
        assert got['asked'] == 0, 'за готовый текст заплатили второй раз'

    def test_there_is_no_lifetime_setting(self):
        """⚠ Настройки срока нет — её убрали как лишнюю сущность."""
        assert 'chat_reply_stale_hours' not in SITE_KNOWN

    def test_there_is_no_sweeper(self):
        import src.dating.chat_reply as mod

        assert not hasattr(mod, 'chat_reply_expire'), \
            'уборка вернулась — вместе с ней вернулось и второе число'
