"""Ручное письмо из «Фавориты → Диалоги» — ответом на его письмо, если оно ждёт.

## ⚠⚠ Что чинится

Кнопка «Отправить» под разговором уносила текст **новым письмом** ручкой API, а
его письмо оставалось в панели агентства «Unanswered»: панель считает отвеченным
только ответ своей формой «Reply» — так отвечает агент (`mail_reply_panel.py`).
Правило владельца 28.11.2026: сперва неотвеченное письмо в панели, и только если
его нет — прежняя дорога.

⚠ Ни одно письмо наружу не уходит: панель подменена, отправка — тоже.
"""
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating import mail_reply_manual as manual
from src.dating.mail_send import DatingMailSendError

pytestmark = pytest.mark.mail


def _page(message_id: int) -> str:
    """Страница письма в панели с открытой формой ответа."""
    return (f'<form><input type="hidden" name="MessageId" value="{message_id}">'
            '<textarea name="ToBody"></textarea>'
            '<button name="buttonReply" value="Reply">Reply</button></form>')


async def _incoming(profile_id: int, uid: str, message_id: int,
                    days_ago: int = 0) -> int:
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO mail_in (site_id, profile_id, message_id, uid, name, body,'
            ' date_post) VALUES ((SELECT site_id FROM profile WHERE id = %s),'
            " %s, %s, %s, 'Loren', 'Hi beautiful', NOW() - INTERVAL %s DAY)",
            (profile_id, profile_id, message_id, uid, days_ago))
        await db.connection.commit()
        await db.execute('SELECT LAST_INSERT_ID() AS id')

        return int((await db.fetchone())['id'])


async def _site(profile_id: int) -> int:
    async with mysql_get_db_async() as db:
        await db.execute('SELECT site_id FROM profile WHERE id = %s', (profile_id,))

        return int((await db.fetchone())['site_id'])


@pytest.fixture
def panel(monkeypatch):
    """Панель: `open` — номера писем, на которые форма ответа ещё открыта."""
    state = {'due': True, 'open': set(), 'asked': [], 'down': False}

    async def due(site_id, profile_id, uid):
        return state['due']

    async def fetch(site_id, path, *args, **kwargs):
        if state['down']:
            raise manual.DatingPanelFetchError('панель не отвечает')
        number = int(str(path).rsplit('/', 1)[-1])
        state['asked'].append(number)

        return _page(number) if number in state['open'] else '<p>answered</p>'

    monkeypatch.setattr(manual, 'mail_reply_panel_due', due)
    monkeypatch.setattr(manual, 'panel_fetch_html', fetch)

    return state


class TestTheTargetIsAskedFromThePanel:
    async def test_an_open_letter_is_the_target(self, girl, panel):
        uid = f'm{uuid.uuid4().hex[:8]}'
        number = int(uuid.uuid4().int % 900_000_000) + 1
        letter = await _incoming(girl, uid, number)
        panel['open'].add(number)

        got = await manual.mail_reply_manual_target(await _site(girl), girl, uid)

        assert got and int(got['id']) == letter

    async def test_the_newest_open_letter_wins(self, girl, panel):
        uid = f'm{uuid.uuid4().hex[:8]}'
        old_no, new_no = (int(uuid.uuid4().int % 900_000_000) + 1 for _ in range(2))
        await _incoming(girl, uid, old_no, days_ago=3)
        fresh = await _incoming(girl, uid, new_no)
        panel['open'] |= {old_no, new_no}

        got = await manual.mail_reply_manual_target(await _site(girl), girl, uid)

        assert int(got['id']) == fresh

    async def test_answered_in_the_panel_means_no_target(self, girl, panel):
        """Форма закрыта — панель считает письмо отвеченным: ручной текст
        уходит прежней дорогой, письмом избранному."""
        uid = f'm{uuid.uuid4().hex[:8]}'
        number = int(uuid.uuid4().int % 900_000_000) + 1
        await _incoming(girl, uid, number)

        assert await manual.mail_reply_manual_target(await _site(girl), girl, uid) is None
        assert panel['asked'] == [number], 'панель не спросили — решили по флагу базы'

    async def test_a_site_without_panel_replies_keeps_the_old_road(self, girl, panel):
        uid = f'm{uuid.uuid4().hex[:8]}'
        number = int(uuid.uuid4().int % 900_000_000) + 1
        await _incoming(girl, uid, number)
        panel['open'].add(number)
        panel['due'] = False

        assert await manual.mail_reply_manual_target(await _site(girl), girl, uid) is None
        assert panel['asked'] == []

    async def test_a_silent_panel_stops_rather_than_guesses(self, girl, panel):
        """Панель не открылась — новым письмом наугад не шлём: это и есть беда."""
        uid = f'm{uuid.uuid4().hex[:8]}'
        await _incoming(girl, uid, int(uuid.uuid4().int % 900_000_000) + 1)
        panel['down'] = True

        with pytest.raises(DatingMailSendError):
            await manual.mail_reply_manual_target(await _site(girl), girl, uid)


class TestThePutReplacesTheAgentDraft:
    async def test_the_manual_reply_takes_the_letter(self, girl, panel):
        uid = f'm{uuid.uuid4().hex[:8]}'
        number = int(uuid.uuid4().int % 900_000_000) + 1
        letter = await _incoming(girl, uid, number)
        site_id = await _site(girl)
        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO mail_reply (site_id, profile_id, mail_in_id, uid, name,'
                " body, status, message_id) VALUES (%s, %s, %s, %s, 'Loren',"
                " 'agent text', 'draft', 777)", (site_id, girl, letter, uid))
            await db.connection.commit()
        panel['open'].add(number)

        target = await manual.mail_reply_manual_target(site_id, girl, uid)
        got = await manual.mail_reply_manual_put(site_id, girl, target, 'my own words')

        assert got['reply_to'] == number, 'ответ уйдёт не на то письмо панели'
        assert got['message_id'] is None, 'ручному тексту приписан обмен агента'
        async with mysql_get_db_async() as db:
            await db.execute('SELECT body, status, author FROM mail_reply'
                             ' WHERE mail_in_id = %s', (letter,))
            rows = await db.fetchall()
        assert [(r['body'], r['status']) for r in rows] == [('my own words', 'draft')]
        # ⚠ Ручной ответ метится `human`: по метке собирают письма живых людей.
        assert rows[0]['author'] == 'human', 'ручной ответ записан как письмо агента'


class TestTheButtonTakesTheReplyRoad:
    """Кнопка «Отправить»: есть ждущее письмо — уходит **ответом** (`mail_reply`)."""

    async def _call(self, monkeypatch, girl, target, gallery=0):
        from fastapi import HTTPException  # noqa: F401
        from src.uvicorn.routers.dating import favorite_mail as route

        sent, history = [], []
        self.attaches = []

        async def fake_target(site_id, profile_id, uid):
            return target

        async def fake_send(letter, profile, base, password, table='mailing'):
            sent.append((table, letter['reply_to'], letter['body']))
            self.attaches.append(letter.get('attach'))
            return {'sent': True}

        async def fake_history(letter, table):
            history.append(table)

        monkeypatch.setattr(route, 'mail_reply_manual_target', fake_target)
        monkeypatch.setattr(route, 'mail_send_one', fake_send)
        monkeypatch.setattr(route, 'mail_send_history', fake_history)

        payload = route.DatingFavoriteMailReply(profile_id=girl, uid=target['uid'] if target else 'x',
                                                body='my own words', gallery_file_id=gallery)

        return await route.favorite_mail_reply(payload, {'login': 'test'}), sent, history

    async def test_an_unanswered_letter_gets_a_reply(self, girl, monkeypatch):
        uid = f'm{uuid.uuid4().hex[:8]}'
        number = int(uuid.uuid4().int % 900_000_000) + 1
        letter = await _incoming(girl, uid, number)

        got, sent, history = await self._call(
            monkeypatch, girl,
            {'id': letter, 'uid': uid, 'name': 'Loren', 'message_id': number, 'reply_id': None})

        assert got['status'] == 'sent' and got['kind'] == 'reply', got
        assert sent == [('mail_reply', number, 'my own words')], \
            'ручной текст ушёл не ответом на его письмо'
        assert history == ['mail_reply'], 'агент не узнает, что ему ответили руками'

    async def test_a_photo_goes_with_the_reply(self, girl, monkeypatch):
        """⚠⚠ Форма панели берёт файл (`uploadFile`): выбранный снимок уходит
        вместе с ответом, а не отказом «только текст»."""
        from src.uvicorn.routers.dating import favorite_mail as route

        async def ready(letter):
            return {**letter, 'attach': {'name': 'p.jpg', 'data': b'JPEG'}}

        monkeypatch.setattr(route, 'mail_shot_ready', ready)

        uid = f'm{uuid.uuid4().hex[:8]}'
        number = int(uuid.uuid4().int % 900_000_000) + 1
        letter = await _incoming(girl, uid, number)
        got, _sent, _history = await self._call(
            monkeypatch, girl,
            {'id': letter, 'uid': uid, 'name': 'Loren', 'message_id': number,
             'reply_id': None}, gallery=5)
        assert got['status'] == 'sent', got
        assert self.attaches == [{'name': 'p.jpg', 'data': b'JPEG'}], \
            'выбранный снимок не доехал до отправки'


class TestThePanelFormCarriesTheFile:
    """Форма ответа панели: снимок — частью `uploadFile`, текст — `ToBody`."""

    async def _send(self, monkeypatch, attach):
        from src.dating import mail_reply_panel as mrp

        posted = {}
        calls = {'n': 0}

        async def fetch(site_id, path, *a, **k):
            calls['n'] += 1
            # Первое чтение — форма открыта, второе (после отправки) — закрыта.
            return _page(777) if calls['n'] == 1 else '<p>answered</p>'

        async def post(site_id, path, data, files=None, headers=None):
            posted.update(data=data, files=files)
            return '<p>ok</p>'

        monkeypatch.setattr(mrp, 'panel_fetch_html', fetch)
        monkeypatch.setattr(mrp, 'panel_fetch_post', post)
        await mrp.mail_reply_panel_send(1, 777, 'hello', attach=attach)

        return posted

    async def test_the_photo_rides_in_upload_file(self, monkeypatch):
        posted = await self._send(monkeypatch, {'name': 'me.png', 'data': b'PNG'})

        assert posted['files'] == {'uploadFile': ('me.png', b'PNG', 'image/png')}
        assert posted['data']['ToBody'] == 'hello'
        assert 'buttonIgnore' not in posted['data'], 'нажата кнопка «игнорировать»'

    async def test_no_photo_sends_no_file_part(self, monkeypatch):
        """Без снимка `files` не передаём: пустую часть дверь кладёт сама."""
        assert (await self._send(monkeypatch, None))['files'] is None


class TestTheAgentReplyKeepsItsPhoto:
    """Ответ агента панелью: снимок строки (`attach`) уезжает в форму."""

    async def test_by_panel_passes_the_attach(self, monkeypatch):
        from src.dating import mail_reply_panel as mrp
        from src.dating import mail_send

        got = {}

        async def due(site_id, profile_id, uid):
            return True

        async def send(site_id, message_id, body, attach=None):
            got['attach'] = attach
            return {'sent': True, 'answer': 'ok'}

        async def mark(*a, **k):
            return None

        monkeypatch.setattr(mrp, 'mail_reply_panel_due', due)
        monkeypatch.setattr(mrp, 'mail_reply_panel_send', send)
        monkeypatch.setattr(mail_send, 'mail_send_mark', mark)

        photo = {'name': 'a.jpg', 'data': b'JPEG'}
        await mail_send._by_panel({'id': 1, 'site_id': 343, 'uid': 'u', 'reply_to': 5,
                                   'body': 'hi', 'attach': photo}, 'mail_reply', 9)

        assert got['attach'] == photo, 'снимок ответа агента снова теряется'



class TestTheFavoriteLetterKnowsItsAuthor:
    """`favorite_mail.author`: «Письмо руками» — `human`, письмо агента — `agent`."""

    async def _author(self, mail_id: int) -> str:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT author FROM favorite_mail WHERE id = %s', (mail_id,))
            return str((await db.fetchone())['author'])

    async def test_the_agent_letter_is_agent_and_the_manual_one_human(self, girl):
        from src.dating import favorite_mail as fm

        site_id = await _site(girl)
        pair = {'uid': f'a{uuid.uuid4().hex[:8]}', 'name': 'Him', 'photo': ''}

        agent = await fm._put(site_id, girl, pair, 'agent words', 0, shot=0)
        human = await fm._put(site_id, girl, pair, 'my words', shot=0, author='human')

        assert await self._author(agent) == 'agent'
        assert await self._author(human) == 'human'

    def test_the_manual_door_marks_human(self):
        """«Письмо руками» кладёт строку с `author='human'` — сторож на вызов."""
        import inspect

        from src.dating.favorite_mail import favorite_mail_manual

        assert "author='human'" in inspect.getsource(favorite_mail_manual), \
            '«Письмо руками» снова пишется как письмо агента'



class TestAnEditedMailingDraftIsHuman:
    """Правка черновика рассылки руками — `author = 'human'`; без правки — как было."""

    async def _draft(self, girl) -> int:
        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO mailing (site_id, profile_id, uid, name, body, status, error)'
                " SELECT site_id, id, %s, 'Him', 'agent text', 'draft', '' FROM profile"
                ' WHERE id = %s', (f'e{uuid.uuid4().hex[:8]}', girl))
            await db.connection.commit()
            await db.execute('SELECT LAST_INSERT_ID() AS id')
            return int((await db.fetchone())['id'])

    async def _author(self, mail_id: int) -> str:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT author FROM mailing WHERE id = %s', (mail_id,))
            return str((await db.fetchone())['author'])

    async def test_a_real_edit_marks_human(self, girl, auth_client):
        mail_id = await self._draft(girl)
        assert await self._author(mail_id) == 'agent'

        got = await auth_client.put(f'/api/dating/mailing/{mail_id}',
                                    json={'body': 'my own words'})
        assert got.status_code == 200, got.text[:200]
        assert await self._author(mail_id) == 'human'

    async def test_saving_unchanged_keeps_agent(self, girl, auth_client):
        mail_id = await self._draft(girl)

        got = await auth_client.put(f'/api/dating/mailing/{mail_id}',
                                    json={'body': 'agent text'})
        assert got.status_code == 200, got.text[:200]
        assert await self._author(mail_id) == 'agent', \
            '«открыл и сохранил» записал письмо агента в человеческие'


class TestTheLastManualSend:
    """«Последняя отправка в пул была …» — время последнего ручного письма анкеты."""

    async def test_only_human_letters_count(self, girl, auth_client):
        from src.dating import favorite_mail as fm

        site_id = await _site(girl)
        pair = {'uid': f'l{uuid.uuid4().hex[:8]}', 'name': 'Him', 'photo': ''}

        assert await fm.favorite_mail_manual_last(girl) == '', 'ручных ещё не было'

        await fm._put(site_id, girl, pair, 'agent', 0, shot=0)
        assert await fm.favorite_mail_manual_last(girl) == '', \
            'письмо агента посчитано ручной отправкой'

        await fm._put(site_id, girl, pair, 'mine', shot=0, author='human')
        got = await auth_client.get('/api/dating/favorite-mail/manual-last',
                                    params={'profile_id': girl})
        assert got.status_code == 200, got.text[:200]
        assert len(got.json()['result']['at']) == 19, got.json()

    def test_the_page_has_the_slot(self):
        from pathlib import Path

        base = (Path(__file__).resolve().parent.parent
                / 'data/uvicorn/template/admin/dating/profile/site/_base.html').read_text()
        assert 'data-slot="fav-manual-last"' in base
