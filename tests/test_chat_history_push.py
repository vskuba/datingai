"""⚠⚠ Входящая реплика едет к соседу сразу, а не когда агент решит ответить.

Путь в `companion_session` был один — прогон workflow из `answer.py`, — а он
проходим только при **ответе**. Сказанное, на что мы смолчали, у соседа не
появлялось вовсе: ни ошибки, ни следа. Замерено на проде 02.10.2026 —
двенадцать таких реплик за восемь дней, среди потерянного «how did you
sleep???» и «sent you photo».

⚠⚠ **Дорог две, и правило у них одно.** Прежде доклад жил приватной функцией
внутри `chat.py`, и импорт из панели не докладывал **ничего** — а у сайта без
сокета это единственная дорога реплики. У Step2Love агент видел только ту
реплику, на которую отвечал прямо сейчас: ни своего зачина, ни прежних его
слов. Поймано живьём на паре Anastasiya ↔ Semen 02.11.2026 — агент ответил
«I'm glad you wrote» человеку, которому написали первыми мы.

Поэтому доклад теперь общая дверь `chat_history_incoming`, и здесь проверяются
**обе** дороги: сокет кладёт реплику сразу, импорт — со своим потолком на
заход.

⚠⚠ Своей бедой приём сообщения не роняется: оно к этому моменту уже лежит в
`message`, и исключение отменило бы запись. Это здесь и проверяется отдельно.

Наружу не ходит ничего: ручка соседа подменена.
"""

import json
import uuid
from datetime import datetime, timezone

import pytest

from mysql_.mysql_ import mysql_get_db_async
from src.dating import chat
from src.dating.chat import _message_save
from src.dating.chat_history import chat_history_heard, chat_history_said
from src.dating.message_twin import MESSAGE_TWIN_PHOTO_TEXTS
from src.uvicorn.routers.dating.profile_ import (DatingProfileSave,
                                                 profile_create,
                                                 profile_delete)

pytestmark = pytest.mark.chat

SITE = 999_343
UID = '329110'


@pytest.fixture
async def girl(rhapsody):
    """Анкета с именем и номером на сайте — из них собирается ключ."""
    made = await profile_create(
        DatingProfileSave(site_id=SITE, login=f'push-{uuid.uuid4().hex[:8]}',
                          password='x'), user=None)
    profile_id = int(made['result'])

    async with mysql_get_db_async() as db:
        await db.execute('UPDATE profile SET profile = %s WHERE id = %s',
                         (json.dumps({'name': 'Elena', 'id': '599939'}),
                          profile_id))
        await db.connection.commit()

    yield profile_id

    try:
        await profile_delete(profile_id, user=None)
    except Exception:
        pass


@pytest.fixture
def put(monkeypatch):
    """Общая дверь соседа: запоминает, что ей отдали.

    ⚠ Стороны запоминаются **частями**, как и уезжают: склейку делает сосед
    своим правилом, и собирать ключ здесь значило бы завести правилу третий
    дом.
    """
    seen = []

    async def _put(owner_id, owner_name, companion_id, companion_name,
                   question='', answer='', kind='chat', source_uid='',
                   delivered=False, said_at=''):
        # ⚠ `said_at` запоминается наравне с прочим: без него лента у соседа
        # встаёт временем доклада, а не временем реплики, и привезённая
        # переписка выглядит случившейся в одну минуту.
        seen.append({'owner': (owner_id, owner_name),
                     'companion': (companion_id, companion_name),
                     'question': question, 'answer': answer, 'kind': kind,
                     'source_uid': source_uid, 'delivered': delivered,
                     'said_at': said_at})

        return 4242

    monkeypatch.setattr('src.rhapsody.rhapsody_api.rhapsody_api_chat_add', _put)

    return seen


def _message(text: str = 'how did you sleep???') -> dict:
    return {'sender_uid': UID, 'sender_name': 'Brian Ritter', 'text': text,
            'message_uid': f'push-{uuid.uuid4().hex[:12]}'}


class TestIncomingGoesToHistory:
    async def test_reply_is_pushed_with_keys(self, girl, put):
        """⚠⚠ Ради этого всё: реплика уехала, ключи собраны верно."""
        assert await _message_save(girl, _message())
        assert len(put) == 1

        got = put[0]

        assert got['owner'] == ('599939', 'elena'), 'части анкеты собраны не так'
        assert got['companion'] == ('329110', 'brian_ritter')
        assert got['question'] == 'how did you sleep???'
        assert got['kind'] == 'chat'
        assert got['source_uid'], 'без ключа источника повтор задвоит строку'

    async def test_duplicate_message_is_not_pushed(self, girl, put):
        """Повтор того же `message_uid` не записался — и не уехал."""
        one = _message()

        assert await _message_save(girl, one)
        assert not await _message_save(girl, one), 'повтор не должен записаться'
        assert len(put) == 1, 'уехало дважды то, что записалось один раз'

    async def test_push_failure_does_not_break_saving(self, girl, monkeypatch):
        """⚠⚠ Сосед недоступен — сообщение всё равно записано.

        Оно к этому моменту уже лежит в `message`: исключение отсюда отменило
        бы запись живого сообщения ради строки в чужой истории.
        """
        async def _boom(*a, **kw):
            raise RuntimeError('сосед недоступен')

        monkeypatch.setattr(
            'src.rhapsody.rhapsody_api.rhapsody_api_chat_add', _boom)

        assert await _message_save(girl, _message()), \
            'приём сообщения упал из-за чужой истории'

    async def test_key_falls_back_like_the_agent_call(self, girl, put):
        """⚠⚠ У анкеты без номера сайта ключ тот же, что при вызове агента.

        `agent_site_uid` пусто не возвращает никогда — последней ступенью
        берётся наш внутренний номер. Это не недосмотр: ключ у приёма и у
        вызова агента обязан быть ОДИН, иначе реплика ляжет под одну запись
        собеседника, а ответ — под другую, и разговор разъедется надвое.
        """
        from src.dating.agent import agent_vars

        async with mysql_get_db_async() as db:
            await db.execute('UPDATE profile SET profile = %s WHERE id = %s',
                             (json.dumps({'name': 'Elena'}), girl))
            await db.connection.commit()
            await db.execute('SELECT * FROM profile WHERE id = %s', (girl,))
            profile = await db.fetchone()

        assert await _message_save(girl, _message())

        want = agent_vars(profile, {'name': 'Elena'})

        assert put[0]['owner'] == (str(want['girl_id']), str(want['girl_name']))

    async def test_companion_without_number_is_skipped(self, girl, put):
        """Номера собеседника нет — класть реплику некуда, соседа не зовём."""
        assert await _message_save(girl, {**_message(), 'sender_uid': ''})
        assert put == [], 'уехал ключ без номера собеседника'


class TestThePanelRoadTellsToo:
    """⚠⚠⚠ Вторая дорога: импорт из панели. У сайта без сокета — единственная.

    Пока доклад жил внутри `chat.py`, привезённое из панели к соседу не
    попадало вовсе, и агент вёл разговор, не зная ни одной прежней реплики.
    """

    async def test_an_imported_reply_reaches_the_neighbour(self, girl, put):
        """Реплика, привезённая импортом, едет в историю той же дверью."""
        from src.dating.chat_panel import chat_panel_save

        out = await chat_panel_save([{
            'profile_id': girl, 'sender_uid': UID, 'sender_name': 'Brian Ritter',
            'text': 'я писал тебе вчера', 'direction': 'in',
            'message_uid': f'panel:{uuid.uuid4().hex[:10]}',
            'sent_at': '2026-11-02 11:56:56'}])

        assert out['added'] == 1
        assert len(put) == 1 and put[0]['question'] == 'я писал тебе вчера'

    async def test_the_reply_keeps_its_own_time(self, girl, put):
        """⚠⚠ Едет **время реплики**, а не время доклада.

        Без него сосед ставит своё «сейчас», и привезённая переписка легла бы в
        ленту одним числом: агент увидел бы недельный разговор случившимся в
        одну минуту.
        """
        from src.dating.chat_panel import chat_panel_save

        await chat_panel_save([{
            'profile_id': girl, 'sender_uid': UID, 'sender_name': 'Brian Ritter',
            'text': 'когда-то давно', 'direction': 'in',
            'message_uid': f'panel:{uuid.uuid4().hex[:10]}',
            'sent_at': '2026-10-20 08:15:00'}])

        assert put[0]['said_at'] == '2026-10-20 08:15:00'

    async def test_our_own_lines_are_not_told(self, girl, put):
        """⚠ Исходящее не докладываем: у соседа его пишет та дорога, что сочинила.

        Привезённая из панели копия — близнец, и доклад завёл бы второй
        экземпляр сказанного.
        """
        from src.dating.chat_panel import chat_panel_save

        out = await chat_panel_save([{
            'profile_id': girl, 'sender_uid': UID, 'sender_name': 'Brian Ritter',
            'text': 'это сказали мы', 'direction': 'out',
            'message_uid': f'panel:{uuid.uuid4().hex[:10]}',
            'sent_at': '2026-11-02 12:00:00'}])

        assert out['added'] == 1, 'в переписку исходящее лечь обязано'
        assert put == [], 'а соседу его докладывать нельзя'

    async def test_what_did_not_land_is_not_told(self, girl, put):
        """Строка уже была — не легла, значит и у соседа она есть."""
        from src.dating.chat_panel import chat_panel_save

        row = {'profile_id': girl, 'sender_uid': UID, 'sender_name': 'Brian Ritter',
               'text': 'дважды привезённое', 'direction': 'in',
               'message_uid': f'panel:{uuid.uuid4().hex[:10]}',
               'sent_at': '2026-11-02 13:00:00'}

        await chat_panel_save([row])
        await chat_panel_save([row])

        assert len(put) == 1, 'повтор импорта задвоил историю у соседа'

    async def test_the_batch_has_a_ceiling(self, girl, put, monkeypatch):
        """⚠ Ручной импорт берёт до шестидесяти дней — доклад идёт с потолком.

        Берутся **самые свежие**: лента агента и так показывает последние
        реплики, и месячный хвост в неё не попадёт, сколько его ни вози.
        """
        from src.dating import chat_panel

        monkeypatch.setattr(chat_panel, 'CHAT_PANEL_HISTORY_MAX', 2)

        await chat_panel.chat_panel_save([
            {'profile_id': girl, 'sender_uid': UID, 'sender_name': 'Brian Ritter',
             'text': f'реплика {n}', 'direction': 'in',
             'message_uid': f'panel:{uuid.uuid4().hex[:10]}',
             'sent_at': f'2026-11-02 1{n}:00:00'} for n in range(5)])

        assert len(put) == 2
        assert [one['question'] for one in put] == ['реплика 3', 'реплика 4'], \
            'докладывать надо свежие и по порядку времени'


class TestWhatTheOperatorWroteInThePanel:
    """⚠⚠⚠ Текст, набранный оператором руками в панели сайта.

    Его не сочинял никто из наших дорог: человек написал в панели агентства,
    сайт отправил, собеседник прочёл — а у соседа этого нет, и агент
    продолжает разговор, будто сказанного не было.

    Отбор здесь **не** «докладываем то, что легло»: исходящая строка из панели
    ложится и когда она наша (инвайт переносится в переписку позже; наша
    отправка бывает в полёте в момент захода). Пара появится, но **после**
    вставки — поэтому три признака: выдержка, отсутствие близнеца и наличие
    разговора.
    """

    @staticmethod
    async def _panel_out(girl: int, text: str, ago_min: int = 60,
                         uid: str = UID) -> int:
        """Кладёт исходящую строку из панели — как её кладёт импорт.

        ⚠ С именем собеседника: разбор панели его заполняет (`chat_panel_rows`),
        и без него ключ выродился бы в «номер_номер» — беда, на которую здесь
        уже стоит отдельный класс сторожей.
        """
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, created_at)"
                " VALUES (%s, %s, 'Brian Ritter', %s, %s, 'out', 1, 'panel',"
                "         NOW() - INTERVAL %s MINUTE)",
                (girl, uid, text, f'panel:{uuid.uuid4().hex[:10]}', ago_min))
            made = db.lastrowid
            await db.connection.commit()

        return int(made)

    @staticmethod
    async def _his_reply(girl: int, uid: str = UID) -> None:
        """Его реплика — без неё разговора нет, и докладывать нечего."""
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, created_at)"
                " VALUES (%s, %s, 'Brian', 'hi there', %s, 'in', 1, 'panel',"
                "         NOW() - INTERVAL 90 MINUTE)",
                (girl, uid, f'panel:{uuid.uuid4().hex[:10]}'))
            await db.connection.commit()

    @staticmethod
    async def _ours(girl: int, text: str, ago_min: int) -> None:
        """Наша собственная запись той же реплики — та самая пара-близнец."""
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, created_at)"
                " VALUES (%s, %s, '', %s, %s, 'out', 1, 'http',"
                "         NOW() - INTERVAL %s MINUTE)",
                (girl, UID, text, uuid.uuid4().hex[:20], ago_min))
            await db.connection.commit()

    @staticmethod
    async def _marked(row_id: int):
        async with mysql_get_db_async() as db:
            await db.execute('SELECT history_at FROM message WHERE id = %s',
                             (row_id,))

            return (await db.fetchone())['history_at']

    async def test_it_reaches_the_neighbour(self, girl, put):
        """Ради этого всё: операторская реплика уехала в историю."""
        await self._his_reply(girl)
        row = await self._panel_out(girl, 'это написал оператор руками')

        assert await chat_history_said(SITE) == 1
        assert len(put) == 1

        got = put[0]

        assert got['answer'] == 'это написал оператор руками'
        assert got['question'] == '', 'оператор писал, а не собеседник'
        assert got['owner'] == ('599939', 'elena'), 'ключ анкеты собран не так'
        assert got['companion'] == ('329110', 'brian_ritter')
        assert got['delivered'] is True, 'строка из журнала сайта — сайт её принял'
        assert await self._marked(row) is not None, 'доложенное не отмечено'

    async def test_the_moment_is_the_replys_own(self, put, girl):
        """⚠⚠ Едет время реплики, а не время доклада.

        Без него вся привезённая переписка легла бы у соседа одним числом.
        """
        await self._his_reply(girl)
        await self._panel_out(girl, 'написано час назад', ago_min=60)

        await chat_history_said(SITE)

        assert put[0]['said_at'], 'время не уехало вовсе'
        assert ':' in put[0]['said_at'] and put[0]['said_at'][:2] == '20'

    async def test_told_once_and_never_again(self, put, girl):
        """Отметка закрывает строку: второй заход её не возьмёт."""
        await self._his_reply(girl)
        await self._panel_out(girl, 'однажды сказанное')

        assert await chat_history_said(SITE) == 1
        assert await chat_history_said(SITE) == 0
        assert len(put) == 1

    async def test_a_failure_leaves_it_in_the_queue(self, girl, monkeypatch):
        """⚠ Не ушло — отметки нет: реплика уедет следующим заходом.

        Пометь мы её заранее, молчание соседа стоило бы реплики навсегда.
        """
        async def _nope(*a, **kw):
            return 0

        monkeypatch.setattr('src.rhapsody.rhapsody_api.rhapsody_api_chat_add',
                            _nope)

        await self._his_reply(girl)
        row = await self._panel_out(girl, 'соседа нет дома')

        assert await chat_history_said(SITE) == 0
        assert await self._marked(row) is None, 'непривезённое отмечено доложенным'

    async def test_our_own_reply_is_not_told_twice(self, put, girl):
        """⚠ У нашей отправки есть своя запись — её пишет та дорога, что
        сочинила. Доклад завёл бы у соседа второй экземпляр сказанного."""
        await self._his_reply(girl)
        await self._ours(girl, 'это сказали мы сами', ago_min=60)
        await self._panel_out(girl, 'это сказали мы сами', ago_min=60)

        assert await chat_history_said(SITE) == 0
        assert put == []

    async def test_a_fresh_line_waits_out_the_race(self, put, girl):
        """⚠⚠ Выдержка — это **окно гонки**, а не вежливость.

        Между «сайт принял кадр» и нашей записью проходят секунды, и заход
        импорта в этот промежуток помещается. Молодую строку не трогаем.

        ⚠ Возраст строки берётся **заметно меньше выдержки**, а не нулевым:
        с нулём обе отметки времени попадают в одну секунду, `<` отвечает
        ложью сам по себе, и сторож проходил бы даже со снятой выдержкой —
        проверено порчей кода.
        """
        from src.dating import chat_history

        young = max(1, chat_history.CHAT_HISTORY_SAID_WAIT_SEC // 60 // 2)
        await self._his_reply(girl)
        await self._panel_out(girl, 'отправлено только что', ago_min=young)

        assert await chat_history_said(SITE) == 0
        assert put == []

    async def test_without_a_conversation_nothing_is_told(self, put, girl):
        """⚠⚠ Инвайт, на который не ответили, разговором не считается.

        Лента из одних наших слов — монолог, а не история; у соседа ему места
        нет. Это же правило отсекает приглашения, которые импорт привозит
        исходящими строками раньше, чем их переносит первый ответ.
        """
        await self._panel_out(girl, 'I might be bad for your health')

        assert await chat_history_said(SITE) == 0
        assert put == []

    async def test_the_batch_has_a_ceiling(self, put, girl, monkeypatch):
        """Потолок на заход — предохранитель от неожиданности."""
        from src.dating import chat_history

        monkeypatch.setattr(chat_history, 'CHAT_HISTORY_SAID_MAX', 2)
        await self._his_reply(girl)
        for n in range(4):
            await self._panel_out(girl, f'реплика оператора {n}')

        assert await chat_history_said(SITE) == 2


class TestTheOperatorLineGoesBeforeTheAnswer:
    """⚠⚠ Он ответил на реплику оператора — она уходит соседу до вопроса агенту.

    Luxee 65 ↔ 3146537, 15.12.2026: вопрос оператора лежал в десятиминутной
    выдержке, и на «Idk i dont think so» агент ответил «what am I not thinking
    so about?» — не видя вопроса.
    """

    _op = TestWhatTheOperatorWroteInThePanel

    @staticmethod
    async def _his_time(girl: int, ago_sec: int) -> str:
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, created_at)"
                " VALUES (%s, %s, 'Brian', 'Idk i dont think so', %s, 'in', 1,"
                "         'panel', NOW() - INTERVAL %s SECOND)",
                (girl, UID, f'panel:{uuid.uuid4().hex[:10]}', ago_sec))
            await db.execute('SELECT created_at FROM message WHERE id = %s',
                             (db.lastrowid,))
            got = (await db.fetchone())['created_at']
            await db.connection.commit()

        return got

    async def test_told_before_the_answer_without_the_wait(self, girl, put):
        from src.dating.chat_history import chat_history_said_before

        row = await self._op._panel_out(girl, 'Would you pursue someone taken?',
                                        ago_min=2)
        his = await self._his_time(girl, 10)

        assert await chat_history_said(SITE) == 0, 'общий заход ждёт выдержку'
        assert await chat_history_said_before(girl, UID, his) == 1
        assert put[0]['answer'] == 'Would you pursue someone taken?'
        assert await self._op._marked(row) is not None
        assert await chat_history_said_before(girl, UID, his) == 0, 'дважды'

    def test_the_answer_calls_it_before_asking(self):
        import inspect

        from src.dating import answer

        code = inspect.getsource(answer._written)
        assert 'chat_history_said_before(' in code
        assert code.index('chat_history_said_before(') < code.index('_agent_ask('), \
            'доклад после вопроса агенту бесполезен'

    async def test_our_own_line_is_not_told(self, girl, put):
        from src.dating.chat_history import chat_history_said_before

        await self._op._ours(girl, 'это сказали мы сами', ago_min=2)
        await self._op._panel_out(girl, 'это сказали мы сами', ago_min=2)
        his = await self._his_time(girl, 10)

        assert await chat_history_said_before(girl, UID, his) == 0
        assert put == []

    async def test_a_line_newer_than_his_waits(self, girl, put):
        from src.dating.chat_history import chat_history_said_before

        his = await self._his_time(girl, 300)
        await self._op._panel_out(girl, 'написано после него', ago_min=2)

        assert await chat_history_said_before(girl, UID, his) == 0

    async def test_our_invite_nearby_is_not_told(self, girl, put):
        """Инвайт ещё не перенесён в переписку — его копия не оператор."""
        from src.dating.chat_history import chat_history_said_before

        await self._op._panel_out(girl, 'I might be bad for your health', ago_min=2)
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO invite (site_id, profile_id, uid, name, body, status,"
                " sent_at) VALUES (%s, %s, %s, 'Brian', 'I might be bad for your"
                " health', 'sent', NOW() - INTERVAL 2 MINUTE)", (SITE, girl, UID))
            await db.connection.commit()
        his = await self._his_time(girl, 10)

        assert await chat_history_said_before(girl, UID, his) == 0


class TestTheInviteHeAnsweredIsTold:
    """⚠⚠ Он ответил на инвайт — агент обязан видеть, на что именно.

    LadaDate 83 → 496847, 30.12.2026: «Why did he that?» на наш инвайт про
    начальника, а агент рассказал про одеяло.
    """

    @staticmethod
    async def _invite(girl: int, text: str, ago: str) -> int:
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, by_agent, created_at)"
                " VALUES (%s, %s, '', %s, %s, 'out', 1, 'invite', 1,"
                f"         NOW() - INTERVAL {ago})",
                (girl, UID, text, f'invite-{uuid.uuid4().hex[:10]}'))
            row = db.lastrowid
            await db.connection.commit()

        return row

    async def test_told_once_and_in_the_order_of_time(self, girl, put):
        from src.dating.chat_history import chat_history_said_before

        newer = await self._invite(girl, 'My boss made me redo it', '1 MINUTE')
        await self._invite(girl, 'I crave your quiet confidence', '40 MINUTE')
        his = await TestTheOperatorLineGoesBeforeTheAnswer._his_time(girl, 10)

        assert await chat_history_said_before(girl, UID, his) == 2
        assert [one['answer'] for one in put] == [
            'I crave your quiet confidence', 'My boss made me redo it']
        assert await TestWhatTheOperatorWroteInThePanel._marked(newer) is not None
        assert await chat_history_said_before(girl, UID, his) == 0, 'дважды'

    async def test_an_old_one_or_a_later_one_is_not_told(self, girl, put):
        from src.dating.chat_history import chat_history_said_before

        await self._invite(girl, 'давний', '9 DAY')
        his = await TestTheOperatorLineGoesBeforeTheAnswer._his_time(girl, 300)
        await self._invite(girl, 'после него', '1 MINUTE')

        assert await chat_history_said_before(girl, UID, his) == 0


class TestWhatDidNotFitIsSentLater:
    """⚠⚠ Его реплики, не влезшие в потолок захода, досылаются следующими.

    Первый импорт Luxee 19.11.2026 привёз 76 его реплик и доложил 49: доклад при
    записи — одна попытка с потолком, и остальное агент не увидел бы никогда.
    Очередь держит отметка `history_at`.
    """

    @staticmethod
    def _rows(girl: int, count: int) -> list:
        return [{'profile_id': girl, 'sender_uid': UID, 'sender_name': 'Brian Ritter',
                 'text': f'реплика {n}', 'direction': 'in',
                 'message_uid': f'panel:{uuid.uuid4().hex[:10]}',
                 'sent_at': f'{datetime.now(timezone.utc):%Y-%m-%d} 0{n}:00:00'}
                for n in range(count)]

    async def test_the_rest_follows_oldest_first(self, girl, put, monkeypatch):
        from src.dating import chat_panel

        monkeypatch.setattr(chat_panel, 'CHAT_PANEL_HISTORY_MAX', 2)
        await chat_panel.chat_panel_save(self._rows(girl, 5))
        assert [one['question'] for one in put] == ['реплика 3', 'реплика 4']

        assert await chat_history_heard(SITE) == 3
        assert [one['question'] for one in put[2:]] == \
            ['реплика 0', 'реплика 1', 'реплика 2']
        assert await chat_history_heard(SITE) == 0, 'доложенное ушло дважды'

    async def test_silence_of_the_neighbour_keeps_it_queued(self, girl, monkeypatch):
        from src.dating import chat_panel

        async def _zero(*args, **kwargs):
            return 0

        monkeypatch.setattr('src.rhapsody.rhapsody_api.rhapsody_api_chat_add', _zero)
        await chat_panel.chat_panel_save(self._rows(girl, 1))
        assert await chat_history_heard(SITE) == 0

        async def _ok(*args, **kwargs):
            return 7

        monkeypatch.setattr('src.rhapsody.rhapsody_api.rhapsody_api_chat_add', _ok)
        assert await chat_history_heard(SITE) == 1

    async def test_older_than_the_window_stays(self, girl, put):
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, created_at)"
                " VALUES (%s, %s, 'Brian', 'давнее', %s, 'in', 1, 'panel',"
                "         NOW() - INTERVAL 40 DAY)",
                (girl, UID, f'panel:{uuid.uuid4().hex[:10]}'))
            await db.connection.commit()

        assert await chat_history_heard(SITE) == 0 and put == []



class TestThePhotoMirrorIsNotTold:
    """⚠⚠⚠ Строка-отражение нашего фото-подарка — не реплика оператора.

    Прод 08.12.2026, LadaDate: журнал вернул снимок отдельной строкой с
    заглушкой сайта (`📷 Photo`) и `by_agent = 0`; доклад считал её
    операторской и уносил соседу, а агент продолжал разговор от её имени.
    Та же пара, что прячет показ: наша строка с `media` в общем окне
    (`message_twin.py`, раздел про фото).
    """

    PHOTO = MESSAGE_TWIN_PHOTO_TEXTS[0]

    @staticmethod
    async def _ours_photo(girl: int, text: str, ago_min: int = 60) -> None:
        """Наш снимок: `send.py` кладёт текст ответа и `media` одной строкой."""
        async with mysql_get_db_async() as db:
            await db.execute(
                "INSERT INTO message (profile_id, sender_uid, sender_name, text,"
                " message_uid, direction, is_read, source, created_at, media,"
                " by_agent)"
                " VALUES (%s, %s, '', %s, %s, 'out', 1, 'http',"
                "         NOW() - INTERVAL %s MINUTE, %s, 1)",
                (girl, UID, text, uuid.uuid4().hex[:20], ago_min,
                 json.dumps([{'thumb': 'https://pics.example/t.jpg',
                              'src': 'https://pics.example/f.jpg'}])))
            await db.connection.commit()

    async def test_the_mirror_never_reaches_the_neighbour(self, girl, put):
        """Ради этого и чинили: техническая строка не должна уезжать вовсе."""
        await TestWhatTheOperatorWroteInThePanel._his_reply(girl)
        await self._ours_photo(girl, 'Happy birthday!')
        row = await TestWhatTheOperatorWroteInThePanel._panel_out(girl, self.PHOTO)

        assert await chat_history_said(SITE) == 0, \
            'отражение нашего снимка доложено как реплика оператора'
        assert put == []
        assert await TestWhatTheOperatorWroteInThePanel._marked(row) is None, \
            'скрытую строку всё равно отметили доложенной'

    async def test_the_operators_photo_is_still_told(self, girl, put):
        """Снимок самого оператора (без нашей строки рядом) — настоящее сообщение."""
        await TestWhatTheOperatorWroteInThePanel._his_reply(girl)
        await TestWhatTheOperatorWroteInThePanel._panel_out(girl, self.PHOTO)

        assert await chat_history_said(SITE) == 1
        assert len(put) == 1 and put[0]['answer'] == self.PHOTO
