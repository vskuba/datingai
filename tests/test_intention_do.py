"""Исполнение намерений: обещанный снимок уходит письмом.

## ⚠⚠ Что здесь стережётся и почему именно это

Занятие замыкает цепочку, у которой **три молчаливых способа сломаться**, и
каждый оставляет панель зелёной:

* письмо уходит **без снимка** — собеседник читает «вот моё фото» без фото, а
  обещание при этом закрыто исполненным, и повода проверить нет;
* снимок уходит **второй раз** — отметка легла раньше отправки либо не легла
  вовсе, и человек получает ту же карточку от той же девушки;
* письмо уходит, но **не считается** — пул не в `MAIL_SEND_TABLES`, и пределы
  получателя с паузой отправительницы молча расходятся с правдой.

Наружу при этом не уходит ничего: Диск и API сайта — заглушки
(`drive_fake.py`, `site_api_fake.py`), подменяющие транспорт.
"""

import base64
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating.chat_intention import (chat_intention_rows,
                                       intention_letter_text)
from src.dating.intention_round import intention_round_run
from src.dating.companion_gallery import companion_gallery_seen
from src.dating.gallery_index import GALLERY_INTIM_FOLDERS_KEY
from src.dating.intention_do import (INTENTION_DO_PAGE, INTENTION_DO_PHOTO,
                                     INTENTION_DO_STORY, DatingIntentionError,
                                     intention_chat_send, intention_mail_done,
                                     intention_mail_draft,
                                     intention_mail_make, intention_photo_intim,
                                     intention_photo_pick,
                                     )
from src.dating.mail_attach import DatingMailAttachError, mail_attach_photo
from src.dating.mail_shot import DatingMailShotError, mail_shot_ready
from tests.conftest import intention_said, TEST_STAND_SITE
from tests.site_api_fake import SITE_API_FAKE_BASE, SITE_API_FAKE_PASSWORD

pytestmark = pytest.mark.chat

PROMISE = 'she_promised_send_photo'


def _uid() -> str:
    return f'id-{uuid.uuid4().hex[:8]}'


@pytest.fixture
async def ready(girl, drive):
    """Анкета с размеченной галереей и открытым намерением с контекстом.

    Yields:
        `{'girl': номер анкеты, 'uid': собеседник, 'intention': строка пула,
        'files': {имя: номер строки gallery_file}}`.

    ⚠ Файлы заводятся **прямо в индексе**, без обхода Диска: обход — работа
    соседнего занятия, и гонять его здесь значило бы проверять чужое.
    """
    uid = _uid()
    files = {}

    async with mysql_get_db_async() as db:
        for name, path, tags in (
                ('evening', 'public/evening.png',
                 '["outdoor", "evening", "smiling"]'),
                ('studio', 'public/studio.png',
                 '["indoor", "studio", "serious"]')):
            await db.execute(
                'INSERT INTO gallery_file (profile_id, file_id, path, name,'
                '  mime, kind, is_gone, tags)'
                " VALUES (%s, %s, %s, %s, 'image/png', 'image', 0, %s)",
                (girl, f'{name}-{uuid.uuid4().hex[:8]}', path, name, tags))
            files[name] = int(db.lastrowid)
        await db.connection.commit()

    await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {
        'letter': 'here is the photo i promised you',
        'tags': 'outdoor, evening, smiling'}})

    got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                    status='open')

    yield {'girl': girl, 'uid': uid, 'intention': got['rows'][0],
           'files': files}

    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM gallery_file WHERE profile_id = %s', (girl,))
        await db.execute('DELETE FROM intention_mail WHERE profile_id = %s', (girl,))
        await db.connection.commit()


class TestTheDraft:
    """Черновик письма по намерению."""

    async def test_it_takes_the_photo_the_tags_point_at(self, ready):
        """Приметы выбирают снимок, а не первый попавшийся."""
        made = await intention_mail_draft(ready['intention'])

        row = await _letter(made)

        assert row['gallery_file_id'] == ready['files']['evening']
        assert row['body'] == 'here is the photo i promised you'
        assert row['status'] == 'draft'

    async def test_the_promise_stays_open_until_it_is_sent(self, ready):
        """⚠ Черновик — ещё не исполнение: обещание закрывает отправка."""
        await intention_mail_draft(ready['intention'])

        got = await chat_intention_rows(TEST_STAND_SITE,
                                        profile_id=ready['girl'], status='open')

        assert len(got['rows']) == 1, 'намерение закрылось раньше отправки'

    async def test_twice_is_the_same_row_not_a_second_letter(self, ready):
        """⚠⚠ Круг просыпается часто, а черновик ждёт человека.

        Без ключа `uq_intention_mail_once` занятие сочиняло бы письмо на каждом
        тике, и к нажатию «отправить» их накопились бы десятки — все одному
        человеку.
        """
        first = await intention_mail_draft(ready['intention'])
        second = await intention_mail_draft(ready['intention'])

        assert first == second

        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) AS n FROM intention_mail'
                             ' WHERE profile_id = %s', (ready['girl'],))
            assert int((await db.fetchone())['n']) == 1

    async def test_a_mark_without_a_doer_waits_it_does_not_count_as_done(self):
        """⚠⚠ Неизвестная метка **ждёт в пуле**, а не считается сделанной.

        Метки присылает workflow у соседа, и новая появится раньше своего
        исполнителя. Сочти мы её исполненной — обещание закрылось бы, не будучи
        выполненным, и узнать об этом было бы неоткуда.
        """
        with pytest.raises(DatingIntentionError, match='исполнять нечем'):
            await intention_mail_draft({'id': 1, 'site_id': TEST_STAND_SITE,
                                        'profile_id': 1, 'uid': 'u',
                                        'intention': 'he_promised_to_call',
                                        'context': {'letter': 'hi'}})

    async def test_no_letter_in_the_context_is_refused(self, girl):
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {'tags': 'outdoor'}})
        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')

        with pytest.raises(DatingIntentionError, match='нет текста письма'):
            await intention_mail_draft(got['rows'][0])

    async def test_no_photo_leaves_the_promise_and_says_why(self, girl):
        """⚠ Галереи нет — черновика тоже: письмо «вот моё фото» без фото хуже
        молчания, и причина обязана быть названа словами."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {
            'letter': 'here it is', 'tags': 'outdoor'}})
        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')

        with pytest.raises(DatingIntentionError, match='галереи у анкеты нет'):
            await intention_mail_draft(got['rows'][0])


class TestTheBatch:
    """Заход по сайту: собрать черновики всем, кому есть что."""

    async def test_it_makes_what_it_can_and_counts_the_rest(self, ready):
        got = await intention_mail_make(TEST_STAND_SITE,
                                        profile_id=ready['girl'])

        assert got['made'] == 1
        assert got['skipped'] == 0

    async def test_drafts_waiting_for_a_human_do_not_hide_new_promises(
            self, ready, girl_make, drive):
        """⚠⚠ Полная страница уже собранных **не прячет** работу за собой.

        Отсев идёт после страницы, а `LIMIT` — до него: страница целиком из
        собранных дала бы пустой ответ при живой работе дальше. Случай не
        выдуманный — черновики ждут человека и копятся, пока он не нажмёт
        «Отправить». Та же грабля, что уже была у инициативы, где негодные пары
        съедали окно в двадцать строк.
        """
        # Пятьдесят намерений с готовыми черновиками — ровно страница отбора.
        for _ in range(INTENTION_DO_PAGE):
            await intention_said(ready['girl'], TEST_STAND_SITE, _uid(),
                                     {PROMISE: {'letter': 'older one',
                                                'tags': 'outdoor, evening'}})
        older = await chat_intention_rows(TEST_STAND_SITE,
                                          profile_id=ready['girl'],
                                          status='open', per=1000)
        async with mysql_get_db_async() as db:
            for one in older['rows'][:INTENTION_DO_PAGE]:
                await db.execute(
                    'INSERT IGNORE INTO intention_mail (site_id, profile_id,'
                    '  intention_id, uid, body) VALUES (%s, %s, %s, %s, %s)',
                    (TEST_STAND_SITE, ready['girl'], int(one['id']),
                     str(one['uid']), 'older one'))
            await db.connection.commit()

        got = await intention_mail_make(TEST_STAND_SITE,
                                        profile_id=ready['girl'])

        assert got['made'] >= 1, \
            'страница собранных спрятала работу за собой — занятие заглохло'

    async def test_the_second_pass_finds_nothing_to_do(self, ready):
        """⚠ Уже собранное второй раз не берётся — иначе круг крутился бы на
        одном намерении, пока человек не нажмёт «отправить»."""
        await intention_mail_make(TEST_STAND_SITE, profile_id=ready['girl'])

        again = await intention_mail_make(TEST_STAND_SITE,
                                          profile_id=ready['girl'])

        assert again['made'] == 0

    async def test_unfillable_promises_do_not_block_the_queue(self, ready,
                                                              girl_make, drive):
        """⚠⚠ Обещание, которое исполнить нечем, **не занимает заход навсегда**.

        У открытых намерений порядок по возрасту, и негодное на следующем
        заходе снова окажется первым. Бери круг ровно `INTENTION_DO_BATCH`
        кандидатов — пять таких обещаний заняли бы его целиком, и годные за
        ними не собрались бы никогда. Ни одной ошибки при этом: панель
        докладывает «пропущено 5», и это выглядит работой.
        """
        # Шесть обещаний у анкет без галереи — больше, чем берётся за заход.
        for _ in range(6):
            other = await girl_make()
            await intention_said(other, TEST_STAND_SITE, _uid(),
                                     {PROMISE: {'letter': 'here it is',
                                                'tags': 'outdoor'}})

        got = await intention_mail_make(TEST_STAND_SITE)

        assert got['made'] >= 1, \
            'годное обещание не собралось из-за негодных впереди'

    async def test_a_refusal_names_the_pair_not_just_the_reason(self, girl):
        """⚠ «Снимок не выбрался» без имени пары не говорит ничего: намерений
        в пуле десятки."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {
            'letter': 'here it is', 'tags': 'outdoor'}})

        got = await intention_mail_make(TEST_STAND_SITE, profile_id=girl)

        assert got['made'] == 0 and got['skipped'] == 1
        assert uid in got['why'][0], 'в причине нет пары'


class TestTheAttachment:
    """Снимок с Диска → байты письма."""

    async def test_it_comes_back_as_jpeg(self, ready, drive):
        """⚠⚠ Приводим к JPEG: на Диске лежат PNG по мегабайтам, а base64
        добавляет треть — такое письмо сайт отвергнет."""
        async with mysql_get_db_async() as db:
            await db.execute('SELECT file_id, name FROM gallery_file WHERE id = %s',
                             (ready['files']['evening'],))
            file = dict(await db.fetchone())

        got = await mail_attach_photo(file['file_id'], file['name'])

        assert got['data'][:3] == b'\xff\xd8\xff', 'это не JPEG'
        assert got['name'].endswith('.jpg')

    async def test_the_name_loses_the_png_extension(self, ready, drive):
        """⚠ Содержимое после приведения — JPEG, и `evening.png` в имени
        соврал бы почтовому клиенту собеседника."""
        got = await mail_attach_photo(
            (await _file(ready['files']['evening']))['file_id'], 'evening.png')

        assert got['name'] == 'evening.jpg'

    async def test_a_missing_photo_is_told_in_words(self, ready, drive):
        with pytest.raises(DatingMailAttachError, match='нет номера файла'):
            await mail_attach_photo('', 'a.png')


class TestTheLetterIsReady:
    """Строка пула → письмо, готовое к отправке."""

    async def test_the_photo_rides_with_it(self, ready, drive):
        made = await intention_mail_draft(ready['intention'])

        letter = await mail_shot_ready(await _letter(made))

        assert letter['attach']['data'][:3] == b'\xff\xd8\xff'
        assert letter['body'] == ready['intention']['context']['letter']

    async def test_a_vanished_photo_is_refused_not_sent_as_text(self, ready, drive):
        """⚠⚠ Снимок исчез из индекса — **отказ**, а не письмо текстом.

        Тихая отправка закрыла бы обещание исполненным, оставив собеседника с
        «вот моё фото» без фото.
        """
        made = await intention_mail_draft(ready['intention'])
        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM gallery_file WHERE id = %s',
                             (ready['files']['evening'],))
            await db.connection.commit()

        with pytest.raises(DatingMailShotError, match='больше нет в индексе'):
            await mail_shot_ready(await _letter(made))


class TestTheMarksAfterSending:
    """Что отмечается, когда письмо ушло.

    ⚠⚠ **Отметки ставит `mail_send_mark`, а не `intention_mail_done`**, и
    проверяются они через неё. Память о показанном снимке общая на все пулы:
    кадр может уйти не только по обещанию, но и жребием к ответу
    (`mail_shot.py`), и «этот человек снимок видел» — правило одно на всех.
    Здешняя дверь закрывает только обещание.
    """

    async def test_the_photo_is_remembered_and_the_promise_closed(self, ready):
        made = await intention_mail_draft(ready['intention'])
        letter = await _letter(made)

        await _sent(letter)

        seen = await companion_gallery_seen(ready['girl'], ready['uid'])
        assert {one['name'] for one in seen} == {'evening'}

        left = await chat_intention_rows(TEST_STAND_SITE,
                                         profile_id=ready['girl'], status='open')
        assert left['rows'] == [], 'обещание осталось открытым'

    async def test_the_next_promise_takes_another_photo(self, ready):
        """⚠⚠ Ради этого память и ведётся: второе обещание той же паре не
        должно принести тот же снимок."""
        made = await intention_mail_draft(ready['intention'])
        await _sent(await _letter(made))

        await intention_said(ready['girl'], TEST_STAND_SITE, ready['uid'],
                                 {PROMISE: {'letter': 'one more',
                                            'tags': 'outdoor, studio'}})
        got = await chat_intention_rows(TEST_STAND_SITE,
                                        profile_id=ready['girl'], status='open')
        second = await intention_mail_draft(got['rows'][0])

        assert (await _letter(second))['gallery_file_id'] \
            == ready['files']['studio'], 'тот же снимок ушёл второй раз'

    async def test_a_failed_mark_does_not_claim_the_send_failed(self, ready):
        """⚠ Письмо **уже ушло**, и исключение отсюда заставило бы вызывающего
        считать отправку несостоявшейся."""
        await intention_mail_done({'id': 0, 'intention_id': 0, 'profile_id': 0,
                                   'site_id': 0, 'uid': '',
                                   'gallery_file_id': 0})


class TestTheWholeChain:
    """Путь целиком: обещание → черновик → отправка → отметки.

    ## ⚠⚠ Ради этого теста всё и писалось

    Каждое звено проверено порознь выше, а ломается стык: письмо уходит, а
    отметки не ложатся — и тогда обещание висит открытым (круг соберёт второе
    письмо), либо снимок числится непоказанным (следующее обещание пришлёт
    его же). Обе беды молчаливые: панель зелёная, сайт доволен, человек
    получает два одинаковых фото.
    """

    async def test_the_letter_goes_with_the_photo_and_both_marks_land(
            self, ready, drive, site_api):
        from src.dating.mail_send import mail_send_one

        made = await intention_mail_draft(ready['intention'])
        letter = await mail_shot_ready(await _letter(made))

        await mail_send_one(letter, await _profile(ready['girl']),
                            SITE_API_FAKE_BASE, SITE_API_FAKE_PASSWORD,
                            'intention_mail')

        # 1. Снимок доехал до сайта — вложением, а не словами.
        sent = site_api.payloads[-1]
        assert base64.b64decode(sent['AttachmentFile'])[:3] == b'\xff\xd8\xff'
        assert sent['AttachmentHash'], 'хэш вложения пуст'

        # 2. Письмо отмечено ушедшим.
        assert (await _letter(made))['status'] == 'sent'

        # 3. Обещание закрыто — круг не соберёт второго письма.
        left = await chat_intention_rows(TEST_STAND_SITE,
                                         profile_id=ready['girl'],
                                         status='open')
        assert left['rows'] == [], 'обещание осталось открытым после отправки'

        # 4. Снимок запомнен — следующее обещание возьмёт другой.
        seen = await companion_gallery_seen(ready['girl'], ready['uid'])
        assert {one['name'] for one in seen} == {'evening'}

    async def test_a_refused_letter_keeps_the_promise_open(self, ready, drive,
                                                           site_api):
        """⚠⚠ Сайт отказал — обещание **остаётся**, и снимок не считается
        показанным: иначе отказ стоил бы и письма, и кадра разом."""
        from src.dating.mail_send import DatingMailSendError, mail_send_one

        made = await intention_mail_draft(ready['intention'])
        letter = await mail_shot_ready(await _letter(made))
        site_api.forbid_send(ready['uid'])

        with pytest.raises(DatingMailSendError):
            await mail_send_one(letter, await _profile(ready['girl']),
                                SITE_API_FAKE_BASE, SITE_API_FAKE_PASSWORD,
                                'intention_mail')

        left = await chat_intention_rows(TEST_STAND_SITE,
                                         profile_id=ready['girl'],
                                         status='open')
        assert len(left['rows']) == 1, 'обещание закрылось при отказе сайта'
        assert await companion_gallery_seen(ready['girl'], ready['uid']) == []


class TestThePoolIsCounted:
    """⚠⚠ Пул обязан входить в списки отправки, иначе пределы врут."""

    def test_it_is_a_letter_that_went_to_a_person(self):
        """`MAIL_SEND_TABLES` — это «что ушло живому человеку»: по нему считают
        паузу отправительницы и «сколько мы ему написали»."""
        from src.dating.mail_send import MAIL_SEND_TABLES

        assert 'intention_mail' in MAIL_SEND_TABLES

    def test_it_is_not_cold_outreach(self):
        """⚠ О снимке просили. Войди пул в холодные, письмо по обещанию съедало
        бы дневной предел настоящего приставания — за вежливость наказали бы
        дважды, та же беда, из-за которой там нет `mail_reply`."""
        from src.dating.favorite_mail import FAVORITE_MAIL_DAY_TABLES

        assert 'intention_mail' not in FAVORITE_MAIL_DAY_TABLES

    def test_a_ban_sweeps_its_drafts(self):
        """⚠ Запрет писать — ни одно письмо паре больше не уйдёт, и неубранный
        черновик держал бы намерение открытым вечно."""
        from src.dating.block import BLOCK_POOLS, BLOCK_POOLS_MAIL

        assert 'intention_mail' in BLOCK_POOLS
        assert 'intention_mail' in BLOCK_POOLS_MAIL

    def test_the_send_round_knows_it(self):
        """⚠ Свой круг отправки ему не заводили: пауза между письмами одной
        учётки общая, и два круга дали бы `ERROR_TOO_MANY_REQUESTS`."""
        from src.dating.send_queue import send_queue

        assert send_queue('intention_mail').pool.flag == 'chat_intention_do_on'


class TestTheHandles:
    """Ручки вкладки: пул, сбор, отправка, уборка."""

    async def test_the_pool_carries_the_photo_it_will_send(self, ready,
                                                           auth_client):
        """⚠ Страница показывает снимок **из строки пула**, а не свежий отбор:
        уйдёт тот кадр, который лежит, и обещать другой нельзя."""
        await intention_mail_draft(ready['intention'])

        got = (await auth_client.get('/api/dating/chat-intention/mail'
                                     f'?site_id={TEST_STAND_SITE}')).json()

        mine = [one for one in got['result']
                if one['profile_id'] == ready['girl']]
        assert len(mine) == 1
        assert mine[0]['gallery_path'] == 'public/evening.png'
        assert mine[0]['gallery_file'], 'номер файла на Диске не отдан'

        # ⚠ Карточка показывает теги ушедшего снимка рядом с приметами;
        # JSON-колонка обязана приезжать **разобранной** — страница не
        # должна догадываться о форме колонки (тот же приём, что у контекста).
        assert mine[0]['gallery_tags'] == ['outdoor', 'evening', 'smiling'], \
            'теги ушедшего снимка не доехали разобранными'

    async def test_the_button_collects_like_the_round(self, ready, auth_client):
        got = (await auth_client.post(
            '/api/dating/chat-intention/mail/make'
            f'?site_id={TEST_STAND_SITE}&profile_id={ready["girl"]}')).json()

        assert got['result']['made'] == 1

    async def test_a_site_is_required_to_collect(self, auth_client):
        answer = await auth_client.post(
            '/api/dating/chat-intention/mail/make?site_id=0')

        assert answer.status_code == 400

    async def test_a_sent_letter_is_not_sent_twice(self, ready, auth_client):
        """⚠ Два щелчка по кнопке — одно письмо: второй получает отказ словами,
        а не второе письмо живому человеку."""
        made = await intention_mail_draft(ready['intention'])
        async with mysql_get_db_async() as db:
            await db.execute("UPDATE intention_mail SET status = 'sent'"
                             ' WHERE id = %s', (made,))
            await db.connection.commit()

        answer = await auth_client.post(
            f'/api/dating/chat-intention/mail/{made}/send')

        assert answer.status_code == 409
        assert 'уже ушло' in answer.json()['detail']

    async def test_a_missing_letter_is_404(self, auth_client):
        answer = await auth_client.post(
            '/api/dating/chat-intention/mail/9000000/send')

        assert answer.status_code == 404

    async def test_dropping_keeps_the_promise_open(self, ready, auth_client):
        """⚠⚠ Человек убрал **письмо**, а не отменил обещание: круг соберёт
        его заново, возможно с другим снимком. Закрыть намерение можно только
        исполнив его."""
        made = await intention_mail_draft(ready['intention'])

        answer = await auth_client.delete(
            f'/api/dating/chat-intention/mail/{made}')

        assert answer.status_code == 200

        left = await chat_intention_rows(TEST_STAND_SITE,
                                         profile_id=ready['girl'],
                                         status='open')
        assert len(left['rows']) == 1, 'обещание закрылось вместе с письмом'


async def _sent(letter: dict) -> None:
    """Письмо ушло — ставит отметки **той же дверью**, что и живая отправка.

    ⚠ Звать `intention_mail_done` напрямую здесь больше нельзя: память о
    снимке живёт в `mail_send_mark`, и проба мимо неё проверяла бы половину
    правила.
    """
    from src.dating.mail_send import mail_send_mark

    await mail_send_mark(letter, sent=True, table='intention_mail')


async def _letter(letter_id: int) -> dict:
    """Строка пула целиком."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT * FROM intention_mail WHERE id = %s',
                         (int(letter_id),))

        return dict(await db.fetchone())


async def _profile(profile_id: int) -> dict:
    """Анкета-отправительница в том виде, в каком её получает отправка."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT id, site_id, login, password, password_source'
                         ' FROM profile WHERE id = %s', (int(profile_id),))

        return dict(await db.fetchone())


async def _file(file_row_id: int) -> dict:
    """Строка индекса галереи."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT * FROM gallery_file WHERE id = %s',
                         (int(file_row_id),))

        return dict(await db.fetchone())


class TestTheRoundRuns:
    """⚠⚠ Круг исполнения обещаний **проходит целиком**, а не падает молча.

    Он был не покрыт вовсе, и это стоило прода: `_every` звал `site_seconds` с
    третьим доводом, которого та не принимает, круг падал с `TypeError`
    **каждую минуту** — а пул стоял с надписью «соберёт в ближайшую минуту», то
    есть выглядел работающим. Нашлось глазами: карточка висела пять минут.

    ⚠ Отказ круга ловит `except` в воркере и пишет в журнал, наружу он не
    выходит. Поэтому сторож зовёт сам заход, а не смотрит на его следы.
    """

    async def test_it_does_not_raise(self, girl):
        """Главный сторож: заход кончается ответом, а не исключением."""
        got = await intention_round_run(0)

        assert set(got) == {'sites', 'made', 'skipped'}, (
            f'круг ответил не тем: {got}')

    async def test_every_asks_the_registry(self):
        """⚠ Умолчание срока берёт **реестр**, а не вызывающий: два числа на
        одно правило разошлись бы молча, а лишний довод роняет круг."""
        from src.dating import intention_round

        assert await intention_round._every(TEST_STAND_SITE) > 0, (
            'срок захода не спросился — круг не узнает, когда ему ходить')

    async def test_the_countdown_answers(self):
        """⚠ Срок до следующего захода — число секунд либо `-1`. Страница
        показывает его в шапке пула, и `None` там обернулся бы «NaN мин»."""
        from src.dating.intention_round import intention_round_next

        left = intention_round_next(TEST_STAND_SITE)

        assert isinstance(left, int) and left >= -1, (
            f'срок круга не число секунд: {left!r}')


class TestTheParagraphMark:
    """⚠⚠ Абзац приезжает **меткой**, а не живым переносом строки.

    Контекст намерения собирается у соседа склейкой JSON текстом
    (`{"letter": "%intention_letter%"}` шагом workflow), а перенос внутри
    строкового литерала JSON запрещён: разбор падает, и контекст приезжает
    **пустым**. Ровно это и случилось, как только письмо стало многоабзацным —
    модель написала три абзаца, карточка вышла без текста вовсе.
    """

    def test_the_mark_becomes_a_blank_line(self):
        got = intention_letter_text('Первый.[P]Второй.')

        assert got == 'Первый.\n\nВторой.', f'метка не развернулась: {got!r}'

    def test_a_real_break_survives(self):
        """⚠ Правило чинит склейку, а не запрещает переносы: письмо, пришедшее
        другой дорогой (рука человека, другой workflow), страдать не должно."""
        got = intention_letter_text('Первый.\n\nВторой.')

        assert got == 'Первый.\n\nВторой.', f'живой перенос потерялся: {got!r}'

    def test_doubled_marks_collapse(self):
        """⚠ Модель иногда ставит `[P][P]`, и три пустые строки в письме
        выглядят браком вёрстки."""
        got = intention_letter_text('Раз.[P][P][P]Два.')

        assert got == 'Раз.\n\nДва.', f'метки не схлопнулись: {got!r}'

    def test_empty_stays_empty(self):
        assert intention_letter_text('') == ''
        assert intention_letter_text(None) == ''

    async def test_the_mark_never_reaches_the_letter(self, girl, drive):
        """⚠⚠ Главный сторож ветки: метка не должна доехать до собеседника.

        Проверяется **насквозь** — от записи контекста до тела в пуле, через
        настоящую дверь чтения. Разворот стоит в одном месте
        (`_intention_row`), и проверка исходников вместо дороги пропустила бы
        переезд этого места.
        """
        uid = _uid()

        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO gallery_file (profile_id, file_id, path, name,'
                "  mime, kind, is_gone, tags)"
                " VALUES (%s, %s, 'public/a.png', 'a', 'image/png', 'image',"
                '         0, \'["outdoor"]\')',
                (girl, f'f-{uuid.uuid4().hex[:8]}'))
            await db.connection.commit()

        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_PHOTO: {'letter': 'Hi there.[P]Here it is.',
                                 'tags': 'outdoor'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')
        row = got['rows'][0]

        assert '[P]' not in row['context']['letter'], (
            'карточка показывает оператору метку, а собеседнику уйдёт перенос')

        body = (await _letter(await intention_mail_draft(row)))['body']

        assert body == 'Hi there.\n\nHere it is.', (
            f'метка доехала до письма собеседника: {body!r}')

        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM gallery_file WHERE profile_id = %s',
                             (girl,))
            await db.execute('DELETE FROM intention_mail WHERE profile_id = %s',
                             (girl,))
            await db.connection.commit()


class TestTheStory:
    """Обещание рассказать историю: письмо **без** вложения.

    ## ⚠⚠ Зачем эта ветка стережётся отдельно

    Метка вторая, и до неё занятие знало ровно одну. Карта `_DOERS` и строка
    пула были написаны под снимок, и «письмо без снимка» легко выходит одним
    из двух молчаливых способов:

    * исполнителя нет — обещание **вечно ждёт** в пуле, без единой ошибки;
    * исполнитель есть, но зовёт отбор снимка — и история не уходит никогда,
      потому что у анкеты пустая галерея либо приметы ни к чему не подошли.

    Наружу не уходит ничего: ни Диска, ни сайта эта ветка не касается вовсе.
    """

    async def test_the_mark_has_a_doer(self, girl):
        """⚠ Слово метки — то же, что в указаниях темы судьи у соседа.

        Разойдись они на одну букву, обещание ждало бы в пуле вечно: ошибки
        при этом нет — «метку исполнять нечем» законное состояние.
        """
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_STORY: {'letter': 'When I was six, I...',
                                 'story': 'childhood, the dog'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')

        made = await intention_mail_draft(got['rows'][0])

        assert made, 'обещанная история осталась без исполнителя'

        await _drop(girl)

    async def test_it_goes_without_a_photo(self, girl):
        """⚠ Ноль в `gallery_file_id` — законное состояние, а не недоделка:
        отправка такое письмо уносит текстом."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_STORY: {'letter': 'A long one.[P]And the end.'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')
        row = await _letter(await intention_mail_draft(got['rows'][0]))

        assert row['gallery_file_id'] == 0
        assert row['body'] == 'A long one.\n\nAnd the end.'

        await _drop(girl)

    async def test_an_empty_gallery_does_not_stop_it(self, girl):
        """⚠⚠ Отбора снимка здесь нет **вовсе**, и это главное отличие.

        Позови исполнитель `companion_gallery_pick` «на всякий случай» —
        история не ушла бы ни одной анкете с пустой галереей, а у истории со
        снимком связи нет никакой.
        """
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_STORY: {'letter': 'Once, in Lviv...'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')

        assert await intention_mail_draft(got['rows'][0]), (
            'история не собралась из-за пустой галереи')

        await _drop(girl)

    async def test_no_letter_is_still_refused(self, girl):
        """⚠ Пустое письмо — отказ, как и у снимка: отправлять нечего."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {INTENTION_DO_STORY: {'story': 'childhood'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')

        with pytest.raises(DatingIntentionError, match='нет текста письма'):
            await intention_mail_draft(got['rows'][0])

    async def test_it_is_sent_as_text_not_refused(self, girl):
        """⚠⚠ Письмо без снимка обязано **дойти до отправки** готовым.

        `mail_shot_ready` стоит на обеих дорогах — круга и кнопки, — и
        отвергни она строку без `gallery_file_id`, история не ушла бы никогда.
        """
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_STORY: {'letter': 'the story itself'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')
        letter = await _letter(await intention_mail_draft(got['rows'][0]))

        ready = await mail_shot_ready(letter)

        assert 'attach' not in ready, 'к истории прицепилось вложение'
        assert ready['body'] == 'the story itself'

        await _drop(girl)

    async def test_sending_closes_the_promise(self, girl):
        """⚠ Отметка об исполнении ставится и без снимка: обещание выполнено
        письмом, а `companion_gallery_sent` просто нечего запоминать."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_STORY: {'letter': 'the story itself'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')
        letter = await _letter(await intention_mail_draft(got['rows'][0]))

        await intention_mail_done(letter)

        left = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                         status='open')

        assert not left['rows'], 'обещание осталось открытым после отправки'

        await _drop(girl)

    async def test_the_note_does_not_promise_a_photo(self, girl):
        """⚠ Колонка «Сделано» читается человеком: «отправлено фото письмом»
        у письма без фото — враньё в единственном месте, где он проверяет."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {
            INTENTION_DO_STORY: {'letter': 'the story itself'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')
        letter = await _letter(await intention_mail_draft(got['rows'][0]))

        await intention_mail_done(letter)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT done_note FROM chat_intention'
                             ' WHERE profile_id = %s', (girl,))
            note = str((await db.fetchone())['done_note'])

        assert 'фото' not in note, f'заметка обещает снимок: {note!r}'
        assert 'письмо' in note, f'заметка не говорит, чем исполнили: {note!r}'

        await _drop(girl)

    def test_both_doers_write_through_one_door(self):
        """⚠⚠ Строка пула описана **один раз**.

        Свой `INSERT` у каждого исполнителя разошёлся бы на первой же правке
        колонок — и разошёлся бы молча: обе ветки продолжали бы работать,
        каждая по-своему.
        """
        import inspect

        from src.dating import intention_do

        saves = [name for name, fn in vars(intention_do).items()
                 if callable(fn) and 'INSERT' in (inspect.getsource(fn)
                                                  if fn.__module__ ==
                                                  intention_do.__name__ else '')]

        assert saves == ['_draft_save'], (
            f'строку пула пишет не одна функция, а {saves}')


class TestTheChatDoor:
    """Обещанный снимок уходит **репликой в чат** — дверь Luxee, где писем нет.

    ## ⚠⚠ Что здесь стережётся

    У двери чата своя беда, молчаливая: снимок **уходит**, а след его теряется.
    Драйверу отправки фото нужен весь словарь — `raw`, `kind`, `about` и `file`:
    из `file` `_http_photo_media` строит `thumb`/`src` для `message.media`, и
    окно разговора рисуется по этой записи. Без ключа `file` элемент медиа
    остаётся голым: собеседник получает снимок, а в переписке — пустое место.
    Второй след — номер снимка в контексте намерения: колонка «Сделано» читает
    его, чтобы показать **ушедший** кадр. Наружу не уходит ничего: отправка —
    заглушка, Диск — `drive_fake.py`.
    """

    @pytest.fixture(autouse=True)
    def _media_open(self, monkeypatch):
        """Медиа в диалоге открыто — драйвер сайта сюда не ходит."""
        state = {'open': True}

        async def _open(driver, site_id, presence, profile, uid):
            return state['open']

        monkeypatch.setattr('src.dating.photo_gift.photo_gift_open', _open)
        return state

    async def test_closed_media_keeps_the_promise_and_sends_nothing(
            self, ready, monkeypatch, _media_open):
        """⚠⚠ Снимки в диалоге закрыты — **ни текста, ни отметки**: письмо говорит
        «вот я», и без снимка оно ложь (Valentina → Frank, 11.12.2026)."""
        sent = []

        async def _send(profile, presence, to_uid, text, **kw):
            sent.append(text)
            return {'ok': True}

        monkeypatch.setattr('src.dating.send.send_message', _send)
        _media_open['open'] = False

        got = await intention_chat_send(TEST_STAND_SITE, {'driver': 'ladadate'},
                                        limit=1)

        assert sent == [], 'текст ушёл при закрытых снимках'
        assert got['made'] == 0 and got['skipped'] == 1
        assert any('закрыты' in line for line in got['why']), got['why']
        left = await chat_intention_rows(TEST_STAND_SITE, profile_id=ready['girl'],
                                         status='open')
        assert len(left['rows']) == 1, 'обещание закрылось без снимка'

    async def test_a_refused_photo_is_not_called_sent(self, ready, monkeypatch):
        """⚠ Текст принят, снимок нет: намерение закрыто словами о несданном
        снимке, кадр **не** метится показанным."""

        async def _send(profile, presence, to_uid, text, **kw):
            return {'ok': True, 'photo_error': 'сайт ответил IsSuccess=false'}

        marked = []

        async def _sent(*args):
            marked.append(args)

        monkeypatch.setattr('src.dating.send.send_message', _send)
        monkeypatch.setattr('src.dating.companion_gallery.companion_gallery_sent',
                            _sent)

        got = await intention_chat_send(TEST_STAND_SITE, {'driver': 'luxee'},
                                        limit=1)

        assert got['made'] == 1
        assert marked == [], 'неушедший кадр помечен показанным'
        rows = await chat_intention_rows(TEST_STAND_SITE, profile_id=ready['girl'],
                                         status='done')
        note = rows['rows'][0]['done_note']
        assert note.startswith('ушло в чат без снимка'), note
        assert 'IsSuccess' in note

    async def test_the_photo_rides_the_send(self, ready, monkeypatch):
        """⚠ Словарь фото полный: байты, тип, описание и файл галереи — без
        последнего превью в окне разговора не строится."""
        sent = {}

        async def _send(profile, presence, to_uid, text, **kw):
            sent.update({'profile': profile, 'to_uid': to_uid, 'text': text, **kw})
            return {'ok': True}

        marked = []

        async def _sent(profile_id, site_id, uid, file_id):
            marked.append((profile_id, site_id, uid, file_id))

        monkeypatch.setattr('src.dating.send.send_message', _send)
        monkeypatch.setattr('src.dating.companion_gallery.companion_gallery_sent',
                            _sent)

        got = await intention_chat_send(TEST_STAND_SITE, {'driver': 'luxee'},
                                        limit=1)

        assert got['made'] == 1, f'снимок не ушёл: {got["why"]}'
        assert sent['to_uid'] == ready['uid']
        assert sent['text'] == 'here is the photo i promised you'
        photo = sent['photo']
        assert photo['raw'], 'байты снимка не доехали до отправки'
        assert str(photo['kind']).startswith('image/'), 'тип снимка потерян'
        assert photo['about'] == '', 'описание пустой галереи — пустая строка'
        assert photo['file']['id'] == ready['files']['evening'], (
            'файл галереи не доехал — превью в окне не строится')
        assert photo['file']['file_id'], 'номер файла на Диске потерялся'
        assert marked == [(ready['girl'], TEST_STAND_SITE, ready['uid'],
                           ready['files']['evening'])], (
            'отметка об отправке снимка не легла')

    async def test_the_sent_promise_shows_the_shot(self, ready, monkeypatch):
        """⚠ Исполненное намерение несёт номер ушедшего снимка: колонка
        «Сделано» рисует превью именно этого кадра."""

        async def _send(profile, presence, to_uid, text, **kw):
            return {'ok': True}

        monkeypatch.setattr('src.dating.send.send_message', _send)

        got = await intention_chat_send(TEST_STAND_SITE, {'driver': 'luxee'},
                                        limit=1)

        assert got['made'] == 1, f'снимок не ушёл: {got["why"]}'
        rows = await chat_intention_rows(TEST_STAND_SITE, profile_id=ready['girl'],
                                         status='done')

        done = rows['rows'][0]
        assert done['context']['gallery_file_id'] == ready['files']['evening'], (
            'номер ушедшего снимка не дошёл до контекста намерения')
        assert done['photo_thumb'].startswith(
            f'/api/dating/gallery/{ready["girl"]}/img/'), (
            'превью ушедшего кадра нет')
        assert done['photo_thumb'].endswith('?w=200')
        assert done['done_note'] == 'ушло в чат со снимком evening'

    async def test_the_story_goes_as_text(self, girl, monkeypatch):
        """⚠ История уходит текстом: фото у неё нет, и нулевая метка — не
        недоделка, а законное состояние."""
        sent = {}

        async def _send(profile, presence, to_uid, text, **kw):
            sent.update({'text': text, **kw})
            return {'ok': True}

        monkeypatch.setattr('src.dating.send.send_message', _send)

        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {INTENTION_DO_STORY: {'letter': 'Once upon a time'}})

        got = await intention_chat_send(TEST_STAND_SITE, {'driver': 'luxee'})

        assert got['made'] == 1, f'история не ушла: {got["why"]}'
        assert sent['text'] == 'Once upon a time'
        assert sent['photo'] is None, 'у истории прицепился снимок'

        rows = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                         status='done')
        assert rows['rows'][0]['context'] == {'letter': 'Once upon a time'}

    async def test_a_failed_send_leaves_the_promise_open(self, ready, monkeypatch):
        """⚠⚠ Отказ отправки не закрывает намерение: иначе обещание пропало бы
        молча, а круг не проснулся бы повторно."""

        async def _send(profile, presence, to_uid, text, **kw):
            return {'ok': False, 'error': 'сайт спит'}

        monkeypatch.setattr('src.dating.send.send_message', _send)

        got = await intention_chat_send(TEST_STAND_SITE, {'driver': 'luxee'},
                                        limit=1)

        assert got['made'] == 0 and got['skipped'] == 1
        assert any('сайт спит' in line for line in got['why']), got['why']

        left = await chat_intention_rows(TEST_STAND_SITE, profile_id=ready['girl'],
                                         status='open')

        assert len(left['rows']) == 1, 'намерение закрылось при отказе отправки'


async def _drop(profile_id: int) -> None:
    """Убрать черновики анкеты — фикстура галереи сюда не доходит."""
    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM intention_mail WHERE profile_id = %s',
                         (profile_id,))
        await db.connection.commit()



class TestIntimOrPublic:
    """⚠⚠ Обещанное фото — из публичной папки или из интимной (владелец 15.12.2026).

    Отметку `intim` кладёт в контекст подпоток соседа; развилка одна —
    `intention_photo_pick`, её зовут исполнение в чат, черновик письма и превью.
    """

    @pytest.fixture
    async def album(self, girl):
        """Два снимка с одинаковыми приметами: публичный и интимный."""
        files = {}
        async with mysql_get_db_async() as db:
            for name, path in (('pub', 'photo/public/pub.png'),
                               ('int', 'photo/intim/int.png')):
                await db.execute(
                    'INSERT INTO gallery_file (profile_id, file_id, path, name,'
                    '  mime, kind, is_gone, tags)'
                    " VALUES (%s, %s, %s, %s, 'image/png', 'image', 0, %s)",
                    (girl, f'{name}-{uuid.uuid4().hex[:8]}', path, name,
                     '["indoor", "bedroom", "sensual"]'))
                files[name] = int(db.lastrowid)
            await db.connection.commit()

        yield {'girl': girl, 'files': files}

        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM gallery_file WHERE profile_id = %s', (girl,))
            await db.execute('UPDATE site SET settings = JSON_REMOVE(settings, %s)'
                             ' WHERE site_id = %s',
                             (f'$.{GALLERY_INTIM_FOLDERS_KEY}', TEST_STAND_SITE))
            await db.connection.commit()

    @staticmethod
    async def _intim_folders(value: str) -> None:
        async with mysql_get_db_async() as db:
            await db.execute(
                'UPDATE site SET settings = JSON_SET('
                ' COALESCE(settings, JSON_OBJECT()), %s, %s) WHERE site_id = %s',
                (f'$.{GALLERY_INTIM_FOLDERS_KEY}', value, TEST_STAND_SITE))
            await db.connection.commit()

    @staticmethod
    def _row(girl: int, intim: str = '') -> dict:
        context = {'letter': 'here it is', 'tags': 'indoor, bedroom, sensual'}
        if intim:
            context['intim'] = intim
        return {'profile_id': girl, 'site_id': TEST_STAND_SITE, 'uid': _uid(),
                'context': context}

    async def test_an_intim_promise_takes_the_intim_folder(self, album):
        await self._intim_folders('intim')

        got = await intention_photo_pick(self._row(album['girl'], 'yes'))

        assert got['intim'] is True
        assert got['file']['id'] == album['files']['int'], 'ушёл бы публичный снимок'

    async def test_a_plain_promise_takes_the_public_folder(self, album):
        """Он не просил интимного — только публичная папка, как прежде."""
        await self._intim_folders('intim')

        got = await intention_photo_pick(self._row(album['girl'], 'no'))

        assert got['intim'] is False
        assert got['file']['id'] == album['files']['pub'], 'ушёл бы интимный снимок'

    async def test_an_old_promise_without_the_mark_stays_public(self, album):
        """⚠ Обещания до 15.12.2026 отметки не несут — интимный кадр им не положен."""
        await self._intim_folders('intim')

        got = await intention_photo_pick(self._row(album['girl']))

        assert got['file']['id'] == album['files']['pub']

    async def test_no_intim_folders_waits_and_says_why(self, album):
        """Владелец 18.12.2026: интимных папок нет — дальше по цепочке, публичная."""
        got = await intention_photo_pick(self._row(album['girl'], 'yes'))

        assert got['intim'] is False
        assert got['file']['id'] == album['files']['pub']

    async def test_all_intim_seen_falls_back_to_public(self, album):
        """Все интимные он видел — снимок из следующей папки цепочки."""
        from src.dating.companion_gallery import companion_gallery_sent

        await self._intim_folders('intim')
        row = self._row(album['girl'], 'yes')
        await companion_gallery_sent(album['girl'], TEST_STAND_SITE, row['uid'],
                                     album['files']['int'])

        got = await intention_photo_pick(row)

        assert got['intim'] is False and got['file']['id'] == album['files']['pub']

    async def test_in_chat_the_chain_is_intim_chat_public(self, album, monkeypatch):
        """Владелец 18.12.2026: в чате — интимная (если просил), затем `chat`, затем `public`."""
        import src.dating.intention_do as do_mod
        from src.dating.companion_gallery import companion_gallery_sent

        async def _chat(site_id):
            return True

        monkeypatch.setattr(do_mod, '_photo_in_chat', _chat)
        await self._intim_folders('intim')
        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO gallery_file (profile_id, file_id, path, name,'
                '  mime, kind, is_gone, tags)'
                " VALUES (%s, %s, 'photo/chat/ch.png', 'ch', 'image/png', 'image', 0, %s)",
                (album['girl'], f'ch-{uuid.uuid4().hex[:8]}',
                 '["indoor", "bedroom", "sensual"]'))
            chat_id = int(db.lastrowid)
            await db.connection.commit()

        row = self._row(album['girl'], 'yes')
        assert (await intention_photo_pick(row))['file']['id'] == album['files']['int']

        await companion_gallery_sent(album['girl'], TEST_STAND_SITE, row['uid'],
                                     album['files']['int'])
        assert (await intention_photo_pick(row))['file']['id'] == chat_id

        await companion_gallery_sent(album['girl'], TEST_STAND_SITE, row['uid'], chat_id)
        assert (await intention_photo_pick(row))['file']['id'] == album['files']['pub']

    @pytest.mark.parametrize('value, intim', [
        ('yes', True), ('YES', True), (' yes ', True), ('true', True),
        ('no', False), ('', False), ('maybe', False)])
    def test_the_mark_is_read_strictly(self, value, intim):
        assert intention_photo_intim({'intim': value}) is intim
