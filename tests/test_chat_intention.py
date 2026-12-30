"""Намерения разговора: что агент пообещал и исполнено ли это.

Исполнителя ещё нет — круга, который берёт открытые намерения и делает дело.
Поэтому здесь проверяется **дверь**: ляжет ли метка, не ляжет ли вторая, пока
первая открыта, отпустит ли ключ выполненная, и не отметят ли одну строку
дважды два исполнителя.
"""
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating import answer as answer_module
from src.dating import chat_intention as intention_module
from src.dating.answer_ask import _agent_ask
from src.dating.json_column import json_column_load
from src.dating.chat_intention import (chat_intention_delivered,
                                       chat_intention_do_allowed,
                                       chat_intention_drop,
                                       chat_intention_done, chat_intention_pairs,
                                       chat_intention_put, chat_intention_row,
                                       chat_intention_rows)
from tests.conftest import TEST_STAND_SITE, intention_said
from src.dating import answer_ask

pytestmark = pytest.mark.chat

PROMISE = 'she_promised_send_photo'


def _uid() -> str:
    """Свой собеседник каждому тесту: ключ таблицы — на пару, а не на анкету."""
    return f'ci-{uuid.uuid4().hex[:8]}'


async def _rows(profile_id: int) -> list:
    """Строки намерений этой анкеты, старые первыми."""
    async with mysql_get_db_async() as db:
        await db.execute(
            # ⚠ Колонки перечислены явно, и новую надо дописывать сюда же:
            # не выбрал запрос — тест читает `KeyError`, а не «поля нет».
            'SELECT id, uid, intention, context, status, done_at'
            '  FROM chat_intention WHERE profile_id = %s ORDER BY id',
            (int(profile_id),))

        return [dict(row) for row in (await db.fetchall() or [])]


async def _open(profile_id: int) -> list:
    """Открытые намерения анкеты — тем же чтением, что у вкладки.

    ⚠ Своей двери «дай открытые» у домена больше нет: она повторяла этот отбор
    и не имела ни одного вызывающего в бою.
    """
    got = await chat_intention_rows(TEST_STAND_SITE, profile_id=int(profile_id),
                                    status='open', per=1000)

    return got['rows']


async def _profile_row(profile_id: int) -> dict:
    """Настоящая строка `profile` — её и получает `_agent_ask` в бою."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT * FROM profile WHERE id = %s',
                         (int(profile_id),))

        return dict(await db.fetchone())


class TestThePut:
    """Запись намерения."""

    async def test_it_lands(self, girl):
        uid = _uid()

        assert await intention_said(girl, TEST_STAND_SITE, uid,
                                        {PROMISE: {}}) == 1

        rows = await _rows(girl)
        assert len(rows) == 1
        assert rows[0]['intention'] == PROMISE
        assert rows[0]['status'] == 'open'
        assert rows[0]['done_at'] is None

    async def test_twice_while_open_does_not_land(self, girl):
        """⚠ Одна открытая на пару и метку: повтор новой строки не заводит."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})

        assert await intention_said(girl, TEST_STAND_SITE, uid,
                                        {PROMISE: {}}) == 0
        assert len(await _rows(girl)) == 1

    async def test_the_same_label_twice_in_one_batch_lands_once(self, girl):
        """Повторы внутри пачки схлопывает ключ базы, а не разбор."""
        uid = _uid()

        assert await intention_said(girl, TEST_STAND_SITE, uid,
                                        {PROMISE: {}, PROMISE: {}}) == 1

    async def test_another_label_lands_beside_it(self, girl):
        """Ключ — на метку: другое обещание той же паре законно."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})

        assert await intention_said(girl, TEST_STAND_SITE, uid,
                                        {'he_asked_not_to_write': {}}) == 1
        assert len(await _rows(girl)) == 2

    async def test_another_companion_lands_beside_it(self, girl):
        """Ключ — на пару: та же метка другому человеку законна."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        assert await intention_said(girl, TEST_STAND_SITE, _uid(),
                                        {PROMISE: {}}) == 1
        assert len(await _rows(girl)) == 2


class TestWhatIsNotWritten:
    """Чего в таблицу не попадает."""

    async def test_a_long_label_is_dropped(self, girl):
        """⚠ Длиннее 100 знаков — пересказ разговора, а не метка."""
        assert await intention_said(girl, TEST_STAND_SITE, _uid(),
                                        ['x' * 101]) == 0
        assert await _rows(girl) == []

    async def test_a_label_of_exactly_the_limit_lands(self, girl):
        """Граница включительная: сто знаков — ещё метка."""
        assert await intention_said(girl, TEST_STAND_SITE, _uid(),
                                        {'x' * 100: {}}) == 1

    async def test_blank_labels_are_dropped(self, girl):
        assert await intention_said(girl, TEST_STAND_SITE, _uid(),
                                        {'': {}, '   ': {}}) == 0
        assert await _rows(girl) == []

    async def test_an_empty_list_writes_nothing(self, girl):
        assert await intention_said(girl, TEST_STAND_SITE, _uid(), {}) == 0

    async def test_without_a_companion_writes_nothing(self, girl):
        """⚠ Пустой `uid` — намерению не к кому принадлежать."""
        assert await intention_said(girl, TEST_STAND_SITE, '',
                                        {PROMISE: {}}) == 0
        assert await _rows(girl) == []

    async def test_without_a_profile_writes_nothing(self, girl):
        assert await intention_said(0, TEST_STAND_SITE, _uid(),
                                        {PROMISE: {}}) == 0


class TestTheDoneMark:
    """Отметка «исполнено»."""

    async def test_it_lands(self, girl):
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        assert await chat_intention_done(one['id']) is True

        rows = await _rows(girl)
        assert rows[0]['status'] == 'done'
        assert rows[0]['done_at'] is not None

    async def test_the_second_mark_is_not_ours(self, girl):
        """⚠ Условный UPDATE: два исполнителя не отметят одну строку дважды."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'])

        assert await chat_intention_done(one['id']) is False

    async def test_a_done_one_releases_the_key(self, girl):
        """⚠⚠ Второе обещание фото законно — но только после первого."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'])

        assert await intention_said(girl, TEST_STAND_SITE, uid,
                                        {PROMISE: {}}) == 1
        assert [row['status'] for row in await _rows(girl)] == ['done', 'open']

    async def test_a_missing_row_is_not_ours(self):
        assert await chat_intention_done(0) is False


class TestTheDrop:
    """Удаление карточки руками: намерение уходит вместе с черновиком письма."""

    async def test_it_takes_the_row(self, girl):
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        got = await chat_intention_drop(one['id'])

        assert got['dropped'] == 1
        assert await _rows(girl) == []

    async def test_it_takes_the_draft_with_it(self, girl):
        """⚠⚠ У `intention_mail.intention_id` нет внешнего ключа, и черновик
        остался бы сиротой: `uq_intention_mail_once` держит его номер навсегда,
        то есть следующее такое же обещание той же паре собрать было бы нечем.
        Молча.
        """
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO intention_mail (site_id, profile_id, intention_id,'
                " uid, name, body, status)"
                " VALUES (%s, %s, %s, 'u1', 'Кто-то', 'текст', 'draft')",
                (TEST_STAND_SITE, girl, one['id']))
            await db.connection.commit()

        got = await chat_intention_drop(one['id'])

        assert got['mail'] == 1, 'черновик остался сиротой'

        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) n FROM intention_mail'
                             ' WHERE intention_id = %s', (one['id'],))
            assert (await db.fetchall())[0]['n'] == 0

    async def test_a_sent_letter_stays(self, girl):
        """⚠ Удаление значит «этой работы не будет», а `sent` — работа уже
        сделанная: собеседник письмо получил, и след в журнале доставки
        принадлежит истории, а не пулу."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT INTO intention_mail (site_id, profile_id, intention_id,'
                " uid, name, body, status, sent_at)"
                " VALUES (%s, %s, %s, 'u2', 'Кто-то', 'текст', 'sent', NOW())",
                (TEST_STAND_SITE, girl, one['id']))
            await db.connection.commit()

        got = await chat_intention_drop(one['id'])

        assert got['mail'] == 0, 'ушедшее письмо унесли вместе с намерением'

        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) n FROM intention_mail'
                             ' WHERE intention_id = %s', (one['id'],))
            assert (await db.fetchall())[0]['n'] == 1

            await db.execute('DELETE FROM intention_mail WHERE intention_id = %s',
                             (one['id'],))
            await db.connection.commit()

    async def test_a_missing_row_is_not_an_error(self):
        """⚠ Карточку могли закрыть исполнением, пока человек смотрел на
        список: это рассинхрон, а не отказ."""
        assert await chat_intention_drop(0) == {'dropped': 0, 'mail': 0}
        assert await chat_intention_drop(99999999) == {'dropped': 0, 'mail': 0}

    async def test_the_key_is_released(self, girl):
        """⚠ Убранное намерение отпускает ключ: та же пара вправе пообещать
        снова, и строка ляжет заново."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})
        one = (await _open(girl))[0]
        await chat_intention_drop(one['id'])

        assert await intention_said(girl, TEST_STAND_SITE, uid,
                                        {PROMISE: {}}) == 1


class TestTheWritingPoint:
    """`_agent_ask` — одна точка записи на чат, инициативу и оба письма."""

    async def test_it_writes_what_the_run_returned(self, girl, monkeypatch):
        uid = _uid()

        async def _talk(*args, **kwargs):
            return {'text': 'ок', 'message_id': 7, 'intentions': {PROMISE: {}}}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _talk)

        text, error, message_id, _ = await _agent_ask(
            1, 'вопрос', 'en', await _profile_row(girl), uid=uid, name='Bob')

        assert (text, error, message_id) == ('ок', '', 7)

        # ⚠⚠ Строка ложится **ждущей**: обещание даётся в реплике, и пока та
        # не ушла, его не существует. Прежде она была открытой — и круг
        # собирал письмо по обещанию, которого собеседник не слышал
        # (`TestThePromiseNeedsDelivery`).
        assert not await _open(girl), (
            'намерение открыто до отправки реплики')

        from src.dating.chat_intention import chat_intention_delivered

        assert await chat_intention_delivered(7) == 1, (
            'доставка не открыла намерение этого обмена')
        assert [one['intention'] for one
                in await _open(girl)] == [PROMISE]

    async def test_an_empty_list_writes_nothing(self, girl, monkeypatch):
        async def _talk(*args, **kwargs):
            return {'text': 'ок', 'message_id': 7, 'intentions': {}}

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _talk)

        await _agent_ask(1, 'вопрос', 'en', await _profile_row(girl),
                         uid=_uid(), name='Bob')

        assert await _rows(girl) == []

    async def test_a_broken_write_does_not_break_the_answer(self, girl,
                                                            monkeypatch):
        """⚠⚠ Реплика уже сочинена и сейчас уйдёт человеку: уронить её из-за
        ненаписавшейся отметки значит отменить дорогую работу ради дешёвой."""
        async def _talk(*args, **kwargs):
            return {'text': 'ок', 'message_id': 7, 'intentions': {PROMISE: {}}}

        async def _boom(*args, **kwargs):
            raise RuntimeError('база легла')

        monkeypatch.setattr(answer_ask, 'rhapsody_api_chat_talk', _talk)
        monkeypatch.setattr(answer_ask, 'chat_intention_put', _boom)

        text, error, message_id, _ = await _agent_ask(
            1, 'вопрос', 'en', await _profile_row(girl), uid=_uid(),
            name='Bob')

        assert (text, error, message_id) == ('ок', '', 7)


async def _note(intention_id: int) -> str:
    """Заметка об исполнении у этой строки."""
    async with mysql_get_db_async() as db:
        await db.execute('SELECT done_note FROM chat_intention WHERE id = %s',
                         (int(intention_id),))

        return str(dict(await db.fetchone())['done_note'])


class TestTheDoneNote:
    """Чем намерение исполнили — словами, в той же строке."""

    async def test_the_note_lands(self, girl):
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        assert await chat_intention_done(
            one['id'], note='отправлено фото public/a.png') is True
        assert await _note(one['id']) == 'отправлено фото public/a.png'

    async def test_without_a_note_the_old_contract_holds(self, girl):
        """⚠ Довод необязательный: прежние вызовы и их тесты целы."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        assert await chat_intention_done(one['id']) is True
        assert await _note(one['id']) == ''

    async def test_a_long_note_is_cut_to_the_column(self, girl):
        """⚠ Пятьсот знаков — предел столбца. Обрезаем **мы**, а не база: в
        строгом режиме MySQL такая вставка падает ошибкой, и закрытие намерения
        сорвалось бы из-за длинного текста исполнителя."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]

        assert await chat_intention_done(one['id'], note='x' * 600) is True
        assert len(await _note(one['id'])) == 500

    async def test_the_second_mark_leaves_the_first_note(self, girl):
        """Закрыли дважды — вторая отметка не наша, и заметку она не трогает."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'], note='первое')

        assert await chat_intention_done(one['id'], note='второе') is False
        assert await _note(one['id']) == 'первое'


async def _companion(uid: str, name: str, photo: str = '') -> None:
    """Карточка собеседника на стендовом сайте: её заводят по требованию."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO companion (site_id, uid, name, photo)'
            ' VALUES (%s, %s, %s, %s)',
            (TEST_STAND_SITE, uid, name, photo))
        await db.connection.commit()


class TestTheRows:
    """Строки для показа: с именами, страницами и счётом."""

    async def test_it_gives_the_row_with_names(self, girl):
        uid = _uid()
        await _companion(uid, 'Bruce', 'http://x/b.jpg')
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl)

        assert got['total'] == 1
        assert got['rows'][0]['name'] == 'Bruce'
        assert got['rows'][0]['photo'] == 'http://x/b.jpg'
        assert got['rows'][0]['intention'] == PROMISE

    async def test_a_companion_without_a_card_is_not_empty(self, girl):
        """⚠ Карточка заводится по требованию — её может не быть. Тогда в строке
        остаётся номер, а не пустое место: по пустому собеседника не узнать."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl)

        assert got['rows'][0]['name'] == uid

    async def test_it_filters_by_status(self, girl):
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}, 'he_asked_not_to_write': {}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'], note='сделано')

        done = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                         status='done')
        waiting = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                            status='open')

        assert [row['done_note'] for row in done['rows']] == ['сделано']
        assert done['total'] == 1 and waiting['total'] == 1

    async def test_it_filters_by_companion(self, girl):
        mine = _uid()
        await intention_said(girl, TEST_STAND_SITE, mine, {PROMISE: {}})
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        uid=mine)

        assert got['total'] == 1
        assert got['rows'][0]['uid'] == mine

    async def test_a_profile_of_zero_means_all_of_them(self, girl, girl_make):
        """⚠ Анкета — фильтр, а не условие показа. Общее правило раздела."""
        other = await girl_make()
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        await intention_said(other, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_rows(TEST_STAND_SITE, per=1000)

        assert {row['profile_id'] for row in got['rows']} >= {girl, other}

    async def test_pages_are_counted_by_the_server(self, girl):
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {'a_one': {}, 'a_two': {}, 'a_three': {}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl, per=2)

        assert got['total'] == 3
        assert got['pages'] == 2
        assert len(got['rows']) == 2

    async def test_a_page_past_the_end_is_fixed_not_refused(self, girl):
        """⚠ Строку могли закрыть с последней страницы: отказ вместо предыдущей
        читался бы как поломка. То же правило, что у журнала доставки."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        page=99)

        assert got['page'] == 1
        assert len(got['rows']) == 1

    async def test_without_a_site_it_gives_nothing(self):
        got = await chat_intention_rows(0)

        assert got == {'rows': [], 'page': 1, 'pages': 1, 'total': 0}

    async def test_dates_come_as_strings(self, girl):
        """Страница сдвигает время сама (`time.js`), и ей нужна строка, а не
        объект, который JSON не переживёт."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl)

        assert isinstance(got['rows'][0]['created_at'], str)
        assert got['rows'][0]['created_at']
        assert got['rows'][0]['done_at'] == ''


class TestThePairs:
    """Колонка пар: по строке на пару, со счётчиками."""

    async def test_one_row_per_pair_with_counts(self, girl):
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}, 'he_asked_not_to_write': {}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'], note='сделано')

        got = await chat_intention_pairs(TEST_STAND_SITE, profile_id=girl)

        assert got['total'] == 1
        assert got['rows'][0]['uid'] == uid
        assert got['rows'][0]['open_count'] == 1
        assert got['rows'][0]['done_count'] == 1

    async def test_counts_are_numbers_not_decimals(self, girl):
        """⚠ `SUM()` в MySQL отдаёт `Decimal`, а JSON его не переживёт: ручка
        упала бы на сериализации, а не на запросе."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_pairs(TEST_STAND_SITE, profile_id=girl)

        assert isinstance(got['rows'][0]['open_count'], int)
        assert isinstance(got['rows'][0]['done_count'], int)

    async def test_two_companions_are_two_rows(self, girl):
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_pairs(TEST_STAND_SITE, profile_id=girl)

        assert got['total'] == 2

    async def test_a_pair_without_intentions_is_not_listed(self, girl):
        """Вкладка отвечает на «что агент наобещал». Пары без намерений — шум."""
        got = await chat_intention_pairs(TEST_STAND_SITE, profile_id=girl)

        assert got['rows'] == []
        assert got['total'] == 0

    async def test_a_profile_of_zero_means_all_of_them(self, girl, girl_make):
        other = await girl_make()
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})
        await intention_said(other, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_pairs(TEST_STAND_SITE, per=1000)

        assert {row['profile_id'] for row in got['rows']} >= {girl, other}

    async def test_the_companion_name_comes_through(self, girl):
        uid = _uid()
        await _companion(uid, 'Mike')
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})

        got = await chat_intention_pairs(TEST_STAND_SITE, profile_id=girl)

        assert got['rows'][0]['name'] == 'Mike'

    async def test_pages_are_counted_by_the_server(self, girl):
        for _ in range(3):
            await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        got = await chat_intention_pairs(TEST_STAND_SITE, profile_id=girl, per=2)

        assert got['total'] == 3
        assert got['pages'] == 2
        assert len(got['rows']) == 2

    async def test_without_a_site_it_gives_nothing(self):
        got = await chat_intention_pairs(0)

        assert got == {'rows': [], 'page': 1, 'pages': 1, 'total': 0}


async def _do_flag(site_id: int, on: bool) -> None:
    """Поднять или снять выключатель сайта напрямую — минуя ручку."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO site (site_id, chat_intention_do_on) VALUES (%s, %s)'
            ' ON DUPLICATE KEY UPDATE chat_intention_do_on = VALUES(chat_intention_do_on)',
            (int(site_id), 1 if on else 0))
        await db.connection.commit()


class TestTheDoFlag:
    """Разрешение исполнять намерения — дверь для будущего исполнителя."""

    async def test_it_is_off_by_default(self):
        """⚠ Умолчание снято: поднятая галочка у работы, которой нет, — ложь."""
        await _do_flag(TEST_STAND_SITE, False)

        assert await chat_intention_do_allowed(TEST_STAND_SITE) is False

    async def test_it_is_on_when_raised(self):
        await _do_flag(TEST_STAND_SITE, True)
        try:
            assert await chat_intention_do_allowed(TEST_STAND_SITE) is True
        finally:
            await _do_flag(TEST_STAND_SITE, False)

    async def test_a_site_without_a_row_is_not_allowed(self):
        """Строки сайта может не быть вовсе — это обычное состояние, не поломка."""
        assert await chat_intention_do_allowed(999_111) is False

    async def test_a_zero_site_is_not_allowed(self):
        assert await chat_intention_do_allowed(0) is False

    async def test_a_broken_read_is_not_allowed(self, monkeypatch):
        """⚠⚠ Сбой чтения даёт `False`, а не исключение и не `True`.

        Исполнение уходит живому человеку, и «на всякий случай сделал» отменить
        нельзя. Тем же правилом живёт `chat_answer_on` в `auto.py`.
        """
        def _boom(*args, **kwargs):
            raise RuntimeError('база легла')

        monkeypatch.setattr(intention_module, 'mysql_get_db_async', _boom)

        assert await chat_intention_do_allowed(TEST_STAND_SITE) is False


class TestTheContext:
    """Контекст намерения: с чем его исполнять.

    ## ⚠⚠ Что здесь стережётся

    Контекст собирает **тот же прогон**, что нашёл намерение, — пока история
    разговора под рукой. Потеряйся он при записи, исполнителю пришлось бы
    добывать текст письма заново: по пересказу вместо первоисточника и уже без
    разговора. Беда тихая — намерение на месте, исполнять просто нечем.
    """

    async def test_the_context_lands_with_the_label(self, girl):
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {'letter': 'Hi!', 'tags': ['dress']}})

        rows = await _rows(girl)

        assert len(rows) == 1
        got = json_column_load(rows[0]['context'])
        assert got['letter'] == 'Hi!'
        assert got['tags'] == ['dress']

    async def test_a_label_without_context_is_still_written(self, girl):
        """⚠ Метка важнее контекста: помечено — записано, даже если собрать
        контекст было нечем."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        rows = await _rows(girl)

        assert len(rows) == 1
        assert rows[0]['context'] is None, 'пустой контекст записан как объект'

    async def test_a_fresher_context_wins(self, girl):
        """⚠⚠ Повтор метки ключ отвергает, но контекст догоняет.

        Свежий собран по более полной истории — он точнее. Остановись мы на
        `INSERT IGNORE`, у открытой строки навсегда остался бы контекст первого
        прогона.
        """
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {'letter': 'первый'}})
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {'letter': 'второй'}})

        rows = await _rows(girl)

        assert len(rows) == 1, 'метка задвоилась — ключ перестал держать'
        assert json_column_load(rows[0]['context'])['letter'] == 'второй'

    async def test_an_empty_context_does_not_erase_the_old_one(self, girl):
        """⚠⚠ Прогон, пометивший намерение без контекста, не обнуляет работу
        прошлого: иначе один «пустой» ответ агента стирал бы собранное письмо.
        """
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {'letter': 'цел'}})
        await intention_said(girl, TEST_STAND_SITE, uid, {PROMISE: {}})

        rows = await _rows(girl)

        assert json_column_load(rows[0]['context'])['letter'] == 'цел'

    async def test_a_stranger_context_does_not_lose_the_label(self, girl):
        """⚠ Контекст не той формы становится пустым, а метка остаётся.

        Форму кладёт сосед, и сменить её он может раньше, чем мы узнаем;
        терять из-за этого само намерение нельзя.
        """
        for stranger in ('строка', 42, ['список']):
            await intention_said(girl, TEST_STAND_SITE, _uid(),
                                     {PROMISE: stranger})

        assert len(await _rows(girl)) == 3


class TestTheContextReachesThePage:
    """Контекст доезжает до страницы — и разобранным.

    ## ⚠⚠ Почему это стерегут отдельно от записи

    Записанный контекст и **показанный** — два разных события, и между ними
    стоит список колонок запроса. Не выбери его запрос, карточка выйдет пустой
    без единого отказа: ни журнала, ни красной строки — просто нечего
    показать. Та же грабля уже стоила отметок `delivered_at` у писем и
    `reply_to` в круге отправки.
    """

    async def test_the_list_carries_it(self, girl):
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {'letter': 'Hi!', 'tags': 'dress'}})

        rows = await _open(girl)

        assert rows[0]['context'] == {'letter': 'Hi!', 'tags': 'dress'}, \
            'контекст обязан быть в списке и разобранным объектом'

    async def test_it_comes_parsed_not_as_a_string(self, girl):
        """⚠ Разбирает **сервер**: столбец приезжает то структурой, то строкой,
        и страница знала бы об этом вторым правилом."""
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                                 {PROMISE: {'letter': 'Hi!'}})

        assert isinstance((await _open(girl))[0]['context'], dict)

    async def test_no_context_is_an_empty_object_not_a_hole(self, girl):
        """⚠ «Контекст не собран» — законное состояние, и выглядеть оно обязано
        пустым объектом: `None` заставил бы каждого читателя проверять дважды."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {}})

        assert (await _open(girl))[0]['context'] == {}

    async def test_one_row_reads_the_same_shape(self, girl):
        """⚠ Форма одной строки та же, что у списка, — её собирает тот же код."""
        uid = _uid()
        await intention_said(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {'letter': 'Hi!'}})
        listed = (await _open(girl))[0]

        one = await chat_intention_row(listed['id'])

        assert one['context'] == listed['context']
        assert one['uid'] == uid and one['intention'] == PROMISE

    async def test_a_missing_row_is_empty_not_a_throw(self):
        assert await chat_intention_row(10_000_000) == {}
        assert await chat_intention_row(0) == {}


class TestThePromiseNeedsDelivery:
    """⚠⚠⚠ Намерение заводится только по **доставленной** реплике.

    ## Что случилось на проде 31.10.2026

    Инициатива Olga → Benoit не ушла — сайт ответил `IsSuccess:false`, — а
    намерение «пришлю фото письмом» записалось и встало в пул. Дальше было бы
    хуже самой потери: круг собрал бы письмо со снимком человеку, который
    обещания **не слышал**. Для него это письмо из ниоткуда.

    Правило теперь одно: обещание есть только у сказанного.

    ⚠ Размен был назван в коде прямо — «строка заводится по ответу прогона,
    лечится позже отметкой доставки», — и лечения не дождался. Отсюда сторожа
    на каждое звено, а не на одно.
    """

    async def test_a_fresh_intention_waits(self, girl):
        """Легло ждущим, а не открытым."""
        uid = _uid()
        await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}}, 7001)

        async with mysql_get_db_async() as db:
            await db.execute("SELECT status, message_id FROM chat_intention"
                             ' WHERE profile_id = %s AND uid = %s', (girl, uid))
            row = await db.fetchone()

        assert row['status'] == 'waiting', (
            'намерение открыто до отправки — круг соберёт письмо по обещанию, '
            'которого собеседник не слышал')
        assert row['message_id'] == 7001, 'номер обмена не записан'

    async def test_the_waiting_one_is_not_in_the_pool(self, girl):
        """⚠ Исполнитель берёт `open`, и ждущего там быть не должно."""
        uid = _uid()
        await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}}, 7002)

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl, status='open')

        assert not got['rows'], 'ждущее намерение попало в пул исполнения'

    async def test_the_waiting_one_is_not_shown_at_all(self, girl):
        """⚠⚠ И человеку тоже: пустой статус значит «открытые и сделанные»."""
        uid = _uid()
        await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}}, 7003)

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl)

        assert not got['rows'], (
            'ждущее намерение показано человеку как обещание')

    async def test_delivery_opens_it(self, girl):
        """Реплика ушла — обещание стало настоящим."""
        uid = _uid()
        await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}}, 7004)

        opened = await chat_intention_delivered(7004)

        assert opened == 1
        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl, status='open')
        assert len(got['rows']) == 1, 'доставка не открыла намерение'

    async def test_delivery_of_another_exchange_opens_nothing(self, girl):
        """⚠⚠ Связь по **номеру обмена**, а не по паре: у пары обменов много, и
        доставка одного не должна открывать обещание из другого."""
        uid = _uid()
        await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}}, 7005)

        assert await chat_intention_delivered(7006) == 0
        assert not (await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                              status='open'))['rows']

    async def test_a_silent_run_never_opens(self, girl):
        """⚠ Ноль значит «обмена нет»: агент промолчал. Такое намерение не
        откроется никогда — и верно, реплики, в которой оно дано, нет."""
        uid = _uid()
        await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                 {PROMISE: {}}, 0)

        assert await chat_intention_delivered(0) == 0

    async def test_doubles_are_swept_on_delivery(self, girl):
        """⚠⚠ Агент метит одно обещание на каждой реплике. Открывается одно,
        прочие ждущие той же пары и метки стираются — иначе следующая доставка
        споткнулась бы о ключ открытых."""
        uid = _uid()
        for said in (7007, 7008, 7009):
            await chat_intention_put(girl, TEST_STAND_SITE, uid,
                                     {PROMISE: {}}, said)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT COUNT(*) AS n FROM chat_intention'
                             ' WHERE profile_id = %s AND uid = %s', (girl, uid))
            assert int((await db.fetchone())['n']) == 3, 'ждущие не легли'

        await chat_intention_delivered(7008)

        async with mysql_get_db_async() as db:
            await db.execute('SELECT status, COUNT(*) AS n FROM chat_intention'
                             ' WHERE profile_id = %s AND uid = %s'
                             ' GROUP BY status', (girl, uid))
            by = {r['status']: int(r['n']) for r in await db.fetchall()}

        assert by == {'open': 1}, f'после доставки осталось {by}'


class TestEveryDeliveryOpensIt:
    """⚠⚠⚠ Дорог доставки три, и каждая обязана открывать намерение.

    Забыть одну — значит оставить её обещания ждущими навсегда: письмо по ним
    не уйдёт, а человек увидит пустой пул. Ровно так жила грабля `delivered_at`,
    где дорог оказалось пять и четвёртую забыли.
    """

    def test_all_three_call_it(self):
        """Чат, инициатива и письма — рядом с отметкой у соседа.

        ⚠⚠ Считаем **вызовы**, а не упоминания: первая запись этого сторожа
        искала имя в тексте модуля и зеленела, когда вызов подменили на `pass`
        — имя оставалось в импорте. Поймано диверсией.
        """
        import inspect
        import re

        from src.dating import answer, initiative_round, mail_send

        for mod, what in ((answer, 'чат'), (initiative_round, 'инициатива'),
                          (mail_send, 'письма')):
            code = inspect.getsource(mod)
            calls = re.findall(r'await chat_intention_delivered\(', code)

            assert calls, (
                f'дорога «{what}» не открывает намерения — они останутся '
                'ждущими навсегда, и письмо по ним не уйдёт никогда')

    def test_it_stands_next_to_the_neighbour_mark(self):
        """⚠ Вопрос один — «реплика дошла», — и ответов на него два: отметка у
        соседа и открытие обещания у нас. Разойдись они, одно без другого
        означало бы либо немое обещание, либо невидимую агенту реплику."""
        import inspect
        import re

        from src.dating import answer, initiative_round, mail_send

        for mod in (answer, initiative_round, mail_send):
            code = inspect.getsource(mod)
            theirs = len(re.findall(r'await rhapsody_api_chat_delivered\(', code))
            ours = len(re.findall(r'await chat_intention_delivered\(', code))

            assert ours == theirs, (
                f'{mod.__name__}: отметок у соседа {theirs}, открытий '
                f'намерений {ours} — какая-то дорога забыта')


@pytest.fixture
async def shot(girl):
    """Фабрика снимков галереи: строка индекса, её номер и адрес возвращает.

    ⚠ Файлы заводятся **прямо в индексе**, без обхода Диска: обход — работа
    соседнего занятия, и гонять его здесь значило бы проверять чужое. После
    теста снимки анкеты удаляются — галерея остаётся чистой для следующих.
    """
    async def _make(name: str, tags: str = '') -> dict:
        stem = name.rsplit('.', 1)[0]
        file_id = f'{stem}-{uuid.uuid4().hex[:8]}'
        async with mysql_get_db_async() as db:
            # ⚠ `tags` — JSON-колонка: пустая строка в неё не встаёт, без меток кладём NULL.
            await db.execute(
                'INSERT INTO gallery_file (profile_id, file_id, path, name,'
                '  mime, kind, is_gone, tags)'
                " VALUES (%s, %s, %s, %s, 'image/png', 'image', 0, %s)",
                (girl, file_id, f'public/{name}', name, tags or None))
            got = {'id': int(db.lastrowid), 'file_id': file_id,
                   'name': name, 'path': f'public/{name}'}
            await db.connection.commit()

        return got

    yield _make

    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM gallery_file WHERE profile_id = %s', (girl,))
        await db.connection.commit()


class TestTheDonePreview:
    """Превью ушедшего снимка в колонке «Сделано».

    ## ⚠⚠ Почему это стерегут отдельно

    Исполненное намерение обязано показывать **ушедший** снимок, а не свежий
    отбор галереи: свежий отбор обещал бы кадр, которого не было. Метка живёт
    в контексте (`gallery_file_id` — то же соглашение, что у `intention_mail`),
    и читатель собирает из неё ссылку-превью — прокси галереи шириной 200.
    Строки, закрытые до появления метки, добираются именем снимка из заметки
    исполнения.
    """

    async def test_the_mark_lands_in_the_context(self, girl, shot):
        """⚠ Номер пишется в контекст вместе с заметкой: колонка читает снимок
        оттуда, а сам контекст (письмо, приметы) остаётся нетронутым."""
        file = await shot('sea.png', '["beach", "smiling"]')
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {PROMISE: {'letter': 'Hi!', 'tags': 'beach'}})
        one = (await _open(girl))[0]

        assert await chat_intention_done(one['id'], note='ушло в чат',
                                         gallery_file_id=file['id']) is True

        got = json_column_load((await _rows(girl))[0]['context'])
        assert got == {'letter': 'Hi!', 'tags': 'beach',
                       'gallery_file_id': file['id']}

    async def test_a_zero_mark_leaves_the_context(self, girl):
        """⚠ Нулевой номер — «снимка не было»: контекст остаётся как был."""
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {PROMISE: {'letter': 'Hi'}})
        one = (await _open(girl))[0]

        await chat_intention_done(one['id'], note='сделано', gallery_file_id=0)

        got = json_column_load((await _rows(girl))[0]['context'])
        assert got == {'letter': 'Hi'}

    async def test_the_list_shows_the_sent_shot(self, girl, shot):
        """Строка «Сделано» несёт `photo_thumb` и `photo_path` ушедшего кадра:
        прокси галереи по номеру файла на Диске и путь снимка."""
        file = await shot('sea.png')
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {PROMISE: {'tags': 'beach'}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'], note='ушло в чат со снимком sea.png',
                                  gallery_file_id=file['id'])

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')

        row = got['rows'][0]
        assert row['photo_thumb'] == (f'/api/dating/gallery/{girl}/img/'
                                      f"{file['file_id']}?w=200")
        assert row['photo_path'] == file['path']

    async def test_a_done_row_without_a_shot_does_not_break_the_list(self, girl,
                                                                     shot):
        """⚠⚠ Исполненное без снимка рядом со снимочным — список не падает.

        Прод 09.12.2026: строка без снимка давала пустой ключ, распаковка
        роняла `ValueError`, и колонка «Сделано» показывала «внутренняя ошибка».
        """
        file = await shot('sea.png')
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {PROMISE: {'tags': 'beach'}})
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {PROMISE: {'letter': 'a story'}})
        first, second = await _open(girl)
        await chat_intention_done(first['id'], note='ушло в чат со снимком sea.png',
                                  gallery_file_id=file['id'])
        await chat_intention_done(second['id'], note='рассказ ушёл письмом')

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')

        assert len(got['rows']) == 2
        assert sum(1 for row in got['rows'] if row.get('photo_thumb')) == 1

    async def test_an_old_row_is_found_by_the_note_name(self, girl, shot):
        """⚠ Строка, закрытая до метки: снимок ищется именем из заметки —
        префикс двери чата «ушло в чат со снимком …»."""
        file = await shot('old.png')
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {'tags': 'a'}})
        one = (await _open(girl))[0]

        await chat_intention_done(one['id'], note='ушло в чат со снимком old.png')

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')
        row = got['rows'][0]
        assert row['photo_thumb'] == (f'/api/dating/gallery/{girl}/img/'
                                      f"{file['file_id']}?w=200")
        assert row['photo_path'] == file['path']

    async def test_the_gift_note_finds_the_shot_too(self, girl, shot):
        """Префикс подарка «снимок ушёл с ответом: …» — вторая дверь, и она
        добирается тем же именем."""
        file = await shot('gift.png')
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {'tags': 'a'}})
        one = (await _open(girl))[0]

        await chat_intention_done(one['id'], note='снимок ушёл с ответом: gift.png')

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')
        assert got['rows'][0]['photo_thumb'] == (f'/api/dating/gallery/{girl}/img/'
                                                 f"{file['file_id']}?w=200")

    async def test_a_story_without_a_shot_has_no_preview(self, girl):
        """⚠ Намерение без снимка (рассказ) превью не имеет: поля `photo_thumb`
        в строке нет вовсе, и страница рисует ленивое гнездо."""
        await intention_said(girl, TEST_STAND_SITE, _uid(),
                             {'she_promise_tell_a_story': {'letter': 'Hi'}})
        one = (await _open(girl))[0]

        await chat_intention_done(one['id'], note='рассказ отправлен')

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')
        assert 'photo_thumb' not in got['rows'][0]

    async def test_an_open_row_has_no_preview_field(self, girl):
        """Открытая строка живёт ленивой ручкой `/{id}/photo` — превью ей не
        нужно, и поля `photo_thumb` в ней нет."""
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {'tags': 'a'}})

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='open')

        assert 'photo_thumb' not in got['rows'][0]

    async def test_one_row_reads_the_same_shape(self, girl, shot):
        """⚠ Форма одной строки та же, что у списка: читатель превью общий."""
        file = await shot('solo.png')
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {'tags': 'a'}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'], note='ушло в чат со снимком solo.png',
                                  gallery_file_id=file['id'])

        got = await chat_intention_row(one['id'])

        assert got['photo_thumb'] == (f'/api/dating/gallery/{girl}/img/'
                                      f"{file['file_id']}?w=200")
        assert got['photo_path'] == file['path']

    async def test_a_vanished_file_does_not_break_the_row(self, girl, shot):
        """⚠ Снимок могли удалить из галереи после исполнения: строка всё равно
        возвращается, просто без превью — отказ был бы дороже пустоты."""
        file = await shot('ghost.png')
        await intention_said(girl, TEST_STAND_SITE, _uid(), {PROMISE: {'tags': 'a'}})
        one = (await _open(girl))[0]
        await chat_intention_done(one['id'], note='ушло в чат со снимком ghost.png',
                                  gallery_file_id=file['id'])

        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM gallery_file WHERE id = %s', (file['id'],))
            await db.connection.commit()

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')

        assert got['rows'][0]['status'] == 'done'
        assert 'photo_thumb' not in got['rows'][0]

    async def test_mixed_marks_and_old_notes_in_one_list(self, girl, shot):
        """⚠ Один список — и метка, и старая заметка: один запрос добирает оба
        вида, и ни одна строка не остаётся без превью."""
        marked = await shot('marked.png')
        old = await shot('old.png')
        uid1, uid2 = _uid(), _uid()
        await intention_said(girl, TEST_STAND_SITE, uid1, {PROMISE: {'tags': 'a'}})
        await intention_said(girl, TEST_STAND_SITE, uid2, {PROMISE: {'tags': 'b'}})
        by_uid = {row['uid']: row for row in await _open(girl)}

        await chat_intention_done(by_uid[uid1]['id'],
                                  note='ушло в чат со снимком marked.png',
                                  gallery_file_id=marked['id'])
        await chat_intention_done(by_uid[uid2]['id'],
                                  note='ушло в чат со снимком old.png')

        got = await chat_intention_rows(TEST_STAND_SITE, profile_id=girl,
                                        status='done')
        thumbs = {row['uid']: row.get('photo_thumb') for row in got['rows']}

        assert thumbs[uid1].endswith(f"{marked['file_id']}?w=200")
        assert thumbs[uid2].endswith(f"{old['file_id']}?w=200")
