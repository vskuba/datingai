"""Одна реплика, записанная двумя дорогами, показывается один раз.

## ⚠⚠ Что было сломано

Наше исходящее сообщение попадает в `message` дважды: своей строкой в момент
отправки (ULID в `message_uid`) и строкой из панели агентства (`panel:52447706`).
Защита импорта от повторов — `INSERT IGNORE` по паре анкета + `message_uid` —
здесь бессильна: **ключи разные**, и своя собственная реплика, вернувшаяся из
журнала сайта, повтором не считается.

Живой случай: Elena → Henry, четыре пары строк за полчаса.

## ⚠ Собеседнику при этом уходит ОДНО сообщение

Проверено на проде: у журнала самого сайта нет ни одного случая, где один наш
текст записан дважды. Двоится только наша таблица — поэтому чиним показ, а не
отправку.
"""

import json
import uuid

import pytest

from mysql_.mysql_ import mysql_get_db_async

from src.dating.chat_panel import chat_panel_save
from src.dating.message_twin import MESSAGE_TWIN_PHOTO_TEXTS, message_twin_skip

pytestmark = pytest.mark.chat


# Сайт-пустышка под тесты. ⚠ Свой, а не живой: строки заводим настоящие, и
# попасть ими в рабочую анкету нельзя.
TWIN_SITE = 999_343


@pytest.fixture
async def pair():
    """Анкета-пустышка и собеседник: строки заводим сами, чтобы не трогать живые.

    ⚠ Анкета **настоящая**, а не выдуманный номер: у `message.profile_id` есть
    внешний ключ на `profile`, и вставка под несуществующую анкету отвергается
    (1452). Убирается она сама — `ON DELETE CASCADE` унесёт и сообщения.
    """
    profile_id = 900_000 + int(uuid.uuid4().int % 90_000)
    uid = str(uuid.uuid4().int % 10 ** 9)

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO profile (id, site_id, login, password, role, status, enabled)'
            " VALUES (%s, %s, %s, 'x', 'lady', 'online', 1)"
            ' ON DUPLICATE KEY UPDATE status = VALUES(status)',
            (profile_id, TWIN_SITE, f'twin{profile_id}@test'))
        await db.connection.commit()

    yield profile_id, uid

    async with mysql_get_db_async() as db:
        await db.execute('DELETE FROM message WHERE profile_id = %s', (profile_id,))
        await db.execute('DELETE FROM profile WHERE id = %s', (profile_id,))
        await db.connection.commit()


async def _put(profile_id, uid, text, uid_key, source, at, direction='out', media=None):
    """Строка в `message`. `media` — список, как его пишет `send.py`; пусто — NULL.

    ⚠ Колонка `media` **JSON**: список уходит `json.dumps`, иначе вставка
    отвергается (невалидный JSON), а `JSON_LENGTH` на строке ведёт себя иначе.
    """
    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO message (profile_id, sender_uid, sender_name, text,'
            ' message_uid, direction, is_read, source, created_at, media)'
            " VALUES (%s, %s, '', %s, %s, %s, 1, %s, %s, %s)",
            (profile_id, uid, text, uid_key, direction, source, at,
             json.dumps(media) if media else None))
        await db.connection.commit()

        return db.lastrowid


async def _seen(profile_id, uid):
    """Что увидит страница — тем же условием, что и она."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, text, source FROM message'
            ' WHERE profile_id = %s AND sender_uid = %s'
            + message_twin_skip() +
            ' ORDER BY created_at, id', (profile_id, uid))

        return [dict(row) for row in (await db.fetchall() or [])]


class TestTheTwinIsHidden:
    """⚠⚠ Главное: две записи одного события — одна строка на экране."""

    async def test_our_row_and_the_panel_row_show_once(self, pair):
        profile_id, uid = pair
        at = '2026-09-21 14:30:30'

        ours = await _put(profile_id, uid, 'glitch lol', '01M32609Q1K2A0MXW21PWYQ58Q',
                          'http', at)
        await _put(profile_id, uid, 'glitch lol', 'panel:52447706', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'реплика показана дважды: {seen}'
        assert seen[0]['id'] == ours, 'показали панельную вместо своей'

    async def test_the_earlier_row_wins(self, pair):
        """⚠ Остаётся запись с наименьшим `id` — наша, сделанная при отправке.

        Импорт из панели приходит позже, и его строка всегда старше номером.
        """
        profile_id, uid = pair
        at = '2026-09-21 14:24:11'

        first = await _put(profile_id, uid, 'oh wow', 'ulid-1', 'http', at)
        await _put(profile_id, uid, 'oh wow', 'panel:1', 'panel', at)
        await _put(profile_id, uid, 'oh wow', 'panel:2', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert [one['id'] for one in seen] == [first]


class TestItHidesOnlyTwins:
    """⚠⚠ Обратная сторона, и она важнее: отсев не должен съедать разговор."""

    async def test_the_same_words_at_another_time_stay(self, pair):
        """⚠ Секунда входит в ключ нарочно: без неё «ok» вчера и «ok» сегодня
        слились бы в одну реплику. Люди повторяются, короткими ответами —
        особенно."""
        profile_id, uid = pair

        await _put(profile_id, uid, 'ok', 'ulid-1', 'http', '2026-09-20 10:00:00')
        await _put(profile_id, uid, 'ok', 'ulid-2', 'http', '2026-09-21 10:00:00')

        assert len(await _seen(profile_id, uid)) == 2, 'съели законный повтор'

    async def test_different_directions_stay(self, pair):
        """Он сказал «ok», и мы ответили «ok» — это два разных события."""
        profile_id, uid = pair
        at = '2026-09-21 12:00:00'

        await _put(profile_id, uid, 'ok', 'ulid-in', 'panel', at, direction='in')
        await _put(profile_id, uid, 'ok', 'ulid-out', 'http', at, direction='out')

        assert len(await _seen(profile_id, uid)) == 2

    async def test_other_companions_are_untouched(self, pair):
        """⚠ Один и тот же текст двум людям в одну секунду — это рассылка, а не
        близнец: пишем-то мы разным людям."""
        profile_id, uid = pair
        other = uid + '9'
        at = '2026-09-21 12:00:00'

        await _put(profile_id, uid, 'hi there', 'ulid-1', 'http', at)
        await _put(profile_id, other, 'hi there', 'ulid-2', 'http', at)

        assert len(await _seen(profile_id, uid)) == 1
        assert len(await _seen(profile_id, other)) == 1

    async def test_a_lone_panel_row_stays(self, pair):
        """⚠⚠ Привезённая история остаётся видимой целиком.

        Переписка за прошлые недели существует **только** панельными строками:
        нашей записи у неё нет и быть не может. Отсев обязан оставить их все,
        иначе импорт из панели стал бы бессмысленным.
        """
        profile_id, uid = pair

        await _put(profile_id, uid, 'старое письмо', 'panel:100', 'panel',
                   '2026-09-01 10:00:00')
        await _put(profile_id, uid, 'и ещё одно', 'panel:101', 'panel',
                   '2026-09-01 10:00:05')

        assert len(await _seen(profile_id, uid)) == 2


class TestBothPagesUseIt:
    """⚠ Оба места показа зовут общий отсев, а не свою копию условия.

    ⚠⚠ **Этого сторожа мало, и он уже промолчал.** Он смотрит, встречается ли имя
    `message_twin_skip` **в модуле**, а запросов в модуле несколько: правило
    стояло у показа реплик и не стояло у счётчика на карточке — сторож был
    зелёным, а значок говорил 61 при шестидесяти видимых репликах. Поведение
    стережёт `TestTheCounterAgreesWithTheWindow` ниже; эти два остаются дешёвой
    проверкой «имя не выпало из файла целиком».
    """

    def test_the_dialog_window_uses_it(self):
        import inspect

        import src.uvicorn.routers.dating.profile_view as mod

        assert 'message_twin_skip' in inspect.getsource(mod), \
            'окно переписки снова показывает близнецов'

    def test_the_preview_uses_it(self):
        import inspect

        import src.uvicorn.routers.dating.chat as mod

        assert 'message_twin_skip' in inspect.getsource(mod), \
            'предпросмотр в списке диалогов показывает близнецов'


class TestTheCounterAgreesWithTheWindow:
    """⚠⚠ Значок на карточке диалога и число видимых реплик — одно число.

    Окно прятало близнеца, а `COUNT(*)` считал его: на проде у пары Diana ↔ Bruce
    карточка говорила **61** при шестидесяти видимых строках. Разойтись они могут
    на сколько угодно — близнецы копятся, пока идёт импорт из панели, — и человек
    не может ни проверить число, ни объяснить разницу.

    ⚠ Счёт здесь сверяется **с показом**, а не с ожидаемым числом: разъехаться
    они могут в обе стороны, и тест, знающий только «должно быть два», не заметил
    бы, если спрячется лишнее.
    """

    async def _said_with_a_twin(self, profile_id: str, uid: str) -> None:
        """Входящая, наш ответ и его отражение из панели — то же, что на проде."""
        await _put(profile_id, uid, 'how are you?', 'panel:900001', 'panel',
                   '2026-09-21 14:30:00', direction='in')
        await _put(profile_id, uid, 'glitch lol', '01M32609Q1K2A0MXW21PWYQ58Q',
                   'http', '2026-09-21 14:30:30')
        await _put(profile_id, uid, 'glitch lol', 'panel:900002', 'panel',
                   '2026-09-21 14:30:30')

    async def test_the_profile_card_counts_what_is_visible(self, pair):
        from src.uvicorn.routers.dating.profile_view import profile_view_card

        profile_id, uid = pair
        await self._said_with_a_twin(profile_id, uid)

        card = (await profile_view_card(profile_id, user=None))['result']
        row = [one for one in card['contacts'] if one['uid'] == uid]

        assert row, 'пара пропала из карточки анкеты'
        assert row[0]['messages'] == len(await _seen(profile_id, uid)), \
            'значок на карточке считает не то, что видно в окне'
        assert row[0]['messages'] == 2, 'близнец сосчитан отдельной репликой'

    async def test_the_site_dialogs_count_what_is_visible(self, pair):
        """⚠ Второй список — по всему сайту, и запрос у него свой."""
        from src.uvicorn.routers.dating.chat import chat_dialogs

        profile_id, uid = pair
        await self._said_with_a_twin(profile_id, uid)

        got = await chat_dialogs(site_id=TWIN_SITE, profile_id=profile_id,
                                        user=None)
        row = [one for one in got['result']['contacts'] if one['uid'] == uid]

        assert row, 'пара пропала из диалогов сайта'
        assert row[0]['messages'] == len(await _seen(profile_id, uid)), \
            'значок в диалогах сайта считает не то, что видно в окне'
        assert row[0]['messages'] == 2, 'близнец сосчитан отдельной репликой'

    async def test_the_last_message_is_not_the_hidden_twin(self, pair):
        """⚠⚠ «Последняя реплика» тоже обязана быть видимой.

        Отсева в группировке для этого мало: время у близнеца и у нашей строки
        совпадает секунда в секунду сплошь и рядом, а `MAX(id)` выбирает из них
        больший — то есть привезённый из панели позже. Строка списка указывала бы
        на реплику, которой в окне нет; поймано этим тестом при первой редакции
        правки.
        """
        from src.uvicorn.routers.dating.chat import chat_dialogs
        from src.uvicorn.routers.dating.profile_view import profile_view_card

        profile_id, uid = pair
        await self._said_with_a_twin(profile_id, uid)
        seen = await _seen(profile_id, uid)

        got = await chat_dialogs(site_id=TWIN_SITE, profile_id=profile_id,
                                        user=None)
        site_row = [one for one in got['result']['contacts'] if one['uid'] == uid][0]

        card = (await profile_view_card(profile_id, user=None))['result']
        card_row = [one for one in card['contacts'] if one['uid'] == uid][0]

        assert site_row['last_id'] == seen[-1]['id'], \
            'строка диалогов сайта указывает на спрятанную реплику'
        assert card_row['last_id'] == seen[-1]['id'], \
            'строка карточки анкеты указывает на спрятанную реплику'


def _row(profile_id, uid, text, uid_key, at, direction='out', name='Henry'):
    """Запись в том виде, в каком её отдаёт разбор панели."""
    return {'profile_id': profile_id, 'sender_uid': uid, 'sender_name': name,
            'text': text, 'message_uid': uid_key, 'direction': direction,
            'sent_at': at}


async def _all(profile_id, uid):
    """Что реально лежит в таблице — без отсева показа."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT id, text, source, message_uid FROM message'
            ' WHERE profile_id = %s AND sender_uid = %s ORDER BY id',
            (profile_id, uid))

        return [dict(row) for row in (await db.fetchall() or [])]


class TestTheImportDoesNotCreateTwins:
    """⚠⚠ Чиним причину, а не только показ: таблица не должна расти мусором."""

    async def test_our_sent_message_is_not_imported_again(self, pair):
        """Главный случай: панель возвращает реплику, которую мы сами отправили."""
        profile_id, uid = pair
        at = '2026-09-21 14:30:30'

        await _put(profile_id, uid, 'glitch lol', '01M32609Q1K2A0MXW21PWYQ58Q',
                   'http', at)

        got = await chat_panel_save([_row(profile_id, uid, 'glitch lol',
                                          'panel:52447706', at)])

        assert got['added'] == 0, 'импорт снова завёл близнеца'
        assert len(await _all(profile_id, uid)) == 1

    async def test_a_message_we_never_saw_is_imported(self, pair):
        """⚠ Обратная сторона: привезённая история обязана доехать целиком."""
        profile_id, uid = pair

        got = await chat_panel_save([
            _row(profile_id, uid, 'старое письмо', 'panel:100',
                 '2026-09-01 10:00:00', direction='in'),
            _row(profile_id, uid, 'и ещё одно', 'panel:101',
                 '2026-09-01 10:00:05', direction='in')])

        assert got['added'] == 2
        assert len(await _all(profile_id, uid)) == 2

    async def test_the_same_panel_row_twice_is_still_ignored(self, pair):
        """⚠ Прежняя защита цела: тот же номер панели из пересекающихся
        диапазонов по-прежнему пропускается молча."""
        profile_id, uid = pair
        row = _row(profile_id, uid, 'привет', 'panel:7', '2026-09-10 12:00:00',
                   direction='in')

        first = await chat_panel_save([row])
        second = await chat_panel_save([row])

        assert first['added'] == 1
        assert second['added'] == 0
        assert len(await _all(profile_id, uid)) == 1

    async def test_the_same_words_at_another_time_are_imported(self, pair):
        """⚠ Он написал «ok» вчера и «ok» сегодня — это две реплики."""
        profile_id, uid = pair

        got = await chat_panel_save([
            _row(profile_id, uid, 'ok', 'panel:1', '2026-09-20 10:00:00',
                 direction='in'),
            _row(profile_id, uid, 'ok', 'panel:2', '2026-09-21 10:00:00',
                 direction='in')])

        assert got['added'] == 2

    async def test_his_reply_is_not_eaten_by_our_message(self, pair):
        """⚠⚠ Наше «ok» не должно съедать его «ok» той же секунды: направление
        входит в ключ."""
        profile_id, uid = pair
        at = '2026-09-21 13:00:00'

        await _put(profile_id, uid, 'ok', 'ulid-out', 'http', at, direction='out')

        got = await chat_panel_save([_row(profile_id, uid, 'ok', 'panel:9', at,
                                          direction='in')])

        assert got['added'] == 1, 'входящую приняли за нашу'
        assert len(await _all(profile_id, uid)) == 2


class TestBothSidesShareOneRule:
    """⚠⚠ Показ и импорт понимают близнеца одинаково.

    Разойдись эти правила — импорт считал бы строку новой, а страница прятала бы
    её как двойника, и реплика пропала бы с экрана совсем.
    """

    def test_the_import_uses_the_shared_condition(self):
        import inspect

        import src.dating.message_repository as mod

        assert 'message_twin_absent' in inspect.getsource(mod), \
            'импорт снова судит о дублях по-своему'

    def test_both_conditions_name_the_same_fields(self):
        from src.dating.message_twin import (message_twin_absent,
                                             message_twin_skip)

        show, put = message_twin_skip(), message_twin_absent('out')

        for field in ('profile_id', 'sender_uid', 'text', 'created_at'):
            assert f'twin.{field}' in show, field
            assert f'twin.{field}' in put, field

    def test_both_keep_our_row_not_the_panel_one(self):
        """⚠⚠ Источник в правиле у обеих сторон: прячется отражение, а не
        «строка с бо́льшим номером»."""
        from src.dating.message_twin import (message_twin_absent,
                                             message_twin_skip)

        for one in (message_twin_skip(), message_twin_absent('out')):
            assert "twin.source <> 'panel'" in one

    def test_the_window_matches_on_both_sides(self):
        """⚠ Допуск по времени одинаков у показа и у импорта."""
        from src.dating.message_twin import (MESSAGE_TWIN_WINDOW_OUT,
                                             message_twin_absent,
                                             message_twin_skip)

        assert f'{MESSAGE_TWIN_WINDOW_OUT}' in message_twin_skip()
        assert (f'INTERVAL {MESSAGE_TWIN_WINDOW_OUT} SECOND'
                in message_twin_absent('out'))


class TestTheLateCopyIsStillOurs:
    """Журнал сайта может отдать нашу реплику позже минуты: 13.12.2026 LadaDate
    отдал «My nipples already hard…» через 62 с, уже после его «Sure». При окне
    в 60 с копия легла «репликой оператора», пара выглядела отвеченной — и его
    реплика висела без ответа."""

    def test_the_window_covers_a_minute_late_copy(self):
        from src.dating.message_twin import MESSAGE_TWIN_WINDOW_OUT

        assert MESSAGE_TWIN_WINDOW_OUT >= 120


class TestTheClocksMayDisagree:
    """⚠⚠ Время у строк разное по природе, и точная секунда как ключ не годится.

    Своё мы ставим по нашим часам в момент отправки, панель отдаёт отметку сайта.
    Замерено на проде: расхождение 0 секунд у одиннадцати пар, 1 секунда у одной
    и **7 секунд** у одной. Первая редакция требовала совпадения секунда в
    секунду, и дубли Diana → Henry пережили починку именно поэтому.
    """

    async def test_a_seven_second_gap_is_still_a_twin(self, pair):
        profile_id, uid = pair

        ours = await _put(profile_id, uid, 'sounds tempting', 'ulid-1', 'http',
                          '2026-09-21 14:00:08')
        await _put(profile_id, uid, 'sounds tempting', 'panel:9', 'panel',
                   '2026-09-21 14:00:01')

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'пара с расхождением в 7 секунд не узналась: {seen}'
        assert seen[0]['id'] == ours, 'спрятали свою строку вместо панельной'

    async def test_a_far_apart_repeat_stays(self, pair):
        """⚠ Допуск не бесконечен: тот же текст через час — другая реплика."""
        profile_id, uid = pair

        await _put(profile_id, uid, 'ok', 'ulid-1', 'http', '2026-09-21 10:00:00')
        await _put(profile_id, uid, 'ok', 'panel:1', 'panel', '2026-09-21 11:00:00')

        assert len(await _seen(profile_id, uid)) == 2

    async def test_incoming_keeps_the_strict_key(self, pair):
        """⚠⚠ У входящих допуска нет: человек пишет очередью, и реплики в
        соседние секунды — настоящие разные. Съесть чужую реплику хуже, чем
        показать лишнюю строку."""
        profile_id, uid = pair

        await _put(profile_id, uid, 'ok', 'sock-1', 'socket', '2026-09-21 12:00:00',
                   direction='in')
        await _put(profile_id, uid, 'ok', 'panel:1', 'panel', '2026-09-21 12:00:03',
                   direction='in')

        assert len(await _seen(profile_id, uid)) == 2, 'съели входящую реплику'


class TestThePanelCutsLongText:
    """⚠⚠ Журнал панели режет текст на 256 знаках, и обрезок — тот же близнец.

    Замер на проде 02.11.2026: у всех 512 панельных строк `CHAR_LENGTH(text)`
    не больше 256, тогда как у наших доходит до 1532. Равенство текстов на таких
    парах не срабатывало, и на экране висели две строки одной реплики — вторая
    оборванная на полуслове (Yekaterina → Frank, 02.11 12:18). Таких пар
    накопилось шесть, и все шесть — отражения наших же отправок.
    """

    # Живой текст той самой реплики: 278 знаков, панель привезла 256.
    LONG = ('I like your straightforwardness, Frank. I would choose Vienna, because '
            'it is calm and beautiful. But let us chat a bit more first. What is '
            'your favorite book to read while walking? I prefer quiet places where '
            'we can actually hear each other speak without distractions around us.')

    # Текст, у которого 256-й знак — пробел: 'Vienna, ' кратно восьми.
    SPACED = 'Vienna, ' * 40

    async def test_a_truncated_panel_row_is_still_a_twin(self, pair):
        profile_id, uid = pair
        at = '2026-11-02 10:18:16'

        ours = await _put(profile_id, uid, self.LONG, '01M6DW8MD3ECV67Q1SX0JYZWFX',
                          'http', at)
        await _put(profile_id, uid, self.LONG[:256], 'panel:80287559', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'обрезанный близнец показан отдельной строкой: {seen}'
        assert seen[0]['id'] == ours, 'спрятали свою строку вместо обрезка'
        assert seen[0]['text'] == self.LONG, 'на экране осталась обрезанная реплика'

    async def test_the_cut_landing_on_a_space_is_still_a_twin(self, pair):
        """⚠⚠ Обрезок бывает и **255** знаков, а не ровно 256.

        Разбор панели зовёт `.strip()` (`chat_panel._text`), и когда срез попал на
        пробел, тот пропадает. Живой случай — строка 684180 на проде: 255 знаков
        при нашей в 355. Правило «длина ровно 256» такую пару не узнало бы.
        """
        profile_id, uid = pair
        at = '2026-10-30 11:39:54'
        cut = self.SPACED[:256].strip()

        assert len(cut) == 255, 'текст подобран неверно: срез не попал на пробел'

        ours = await _put(profile_id, uid, self.SPACED, 'ulid-1', 'invite', at)
        await _put(profile_id, uid, cut, 'panel:684180', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'обрезок с потерянным пробелом не узнался: {seen}'
        assert seen[0]['id'] == ours

    async def test_the_import_skips_the_truncated_reflection(self, pair):
        """⚠ Чиним причину, а не только показ: обрезок не должен заводиться."""
        profile_id, uid = pair
        at = '2026-11-02 10:18:16'

        await _put(profile_id, uid, self.LONG, '01M6DW8MD3ECV67Q1SX0JYZWFX',
                   'http', at)

        got = await chat_panel_save([_row(profile_id, uid, self.LONG[:256],
                                          'panel:80287559', at)])

        assert got['added'] == 0, 'импорт снова завёл обрезанного близнеца'
        assert len(await _all(profile_id, uid)) == 1

    async def test_a_short_panel_row_does_not_eat_our_longer_one(self, pair):
        """⚠⚠ Главная опасность правила: начало — это не «та же реплика».

        «Ok» из панели и наше «Ok, let us meet tomorrow» в ту же секунду — два
        разных события, и отсев обязан оставить оба. Поэтому сравнивается не любой
        префикс, а ровно срез панели: начало длиной `MESSAGE_TWIN_PANEL_CUT`.
        """
        profile_id, uid = pair
        at = '2026-11-02 10:18:16'

        await _put(profile_id, uid, 'Ok, let us meet tomorrow', 'ulid-1', 'http', at)
        await _put(profile_id, uid, 'Ok', 'panel:1', 'panel', at)

        assert len(await _seen(profile_id, uid)) == 2, 'съели короткую реплику'

    async def test_another_long_message_stays(self, pair):
        """⚠ Длина у обоих за срез, а текст с самого начала разный — две реплики."""
        profile_id, uid = pair
        at = '2026-11-02 10:18:16'

        await _put(profile_id, uid, self.LONG, 'ulid-1', 'http', at)
        await _put(profile_id, uid, ('So tell me, ' + self.LONG)[:256], 'panel:2',
                   'panel', at)

        assert len(await _seen(profile_id, uid)) == 2, 'съели чужую длинную реплику'

    def test_both_sides_compare_the_same_way(self):
        """⚠ Показ и импорт сравнивают наш текст **одним** выражением — целиком."""
        from src.dating.message_twin import message_twin_absent, message_twin_skip

        for rule in (message_twin_skip(), message_twin_absent('out')):
            assert 'LEFT(twin.text,' not in rule, 'наш текст снова режется'

    async def test_a_whole_long_panel_copy_is_hidden(self, pair):
        """⚠⚠ Панель Luxee отдаёт реплику **целиком**, без среза в 256.

        Irina → Jp, 21.11.2026: наша история в 608 знаков и её полная копия из
        панели — обрезок нашей с полной копией не совпадал, и реплика стояла в
        окне дважды.
        """
        profile_id, uid = pair
        at = '2026-11-21 14:53:58'
        story = (self.LONG + ' ') * 3

        await _put(profile_id, uid, story, 'ulid-1', 'socket', at)
        await _put(profile_id, uid, story, 'panel:3', 'panel', at)

        assert len(await _seen(profile_id, uid)) == 1, 'полная копия из панели не спрятана'


class TestTwoPanelRowsDoNotEatEachOther:
    """⚠⚠ Прячется отражение, а не «строка с бо́льшим номером».

    Первая редакция оставляла наименьший `id`, и человек, написавший одно и то же
    дважды через сайт агентства, увидел бы одну реплику вместо двух: обе строки
    панельные, своей записи у них нет.
    """

    async def test_a_human_double_send_survives(self, pair):
        profile_id, uid = pair

        await _put(profile_id, uid, 'hello', 'panel:1', 'panel',
                   '2026-09-21 12:00:00')
        await _put(profile_id, uid, 'hello', 'panel:2', 'panel',
                   '2026-09-21 12:00:01')

        assert len(await _seen(profile_id, uid)) == 2, 'съели вторую реплику человека'

    async def test_our_own_two_rows_survive(self, pair):
        """Две наши записи подряд друг друга не прячут: панельной среди них нет."""
        profile_id, uid = pair

        await _put(profile_id, uid, 'hi', 'ulid-1', 'http', '2026-09-21 12:00:00')
        await _put(profile_id, uid, 'hi', 'ulid-2', 'http', '2026-09-21 12:00:02')

        assert len(await _seen(profile_id, uid)) == 2


class TestTheSiteEatsCharacters:
    """⚠⚠⚠ Сайт съедает символы, и равенство текстов этого не переживает.

    Живой случай 03.11.2026, Step2Love, пара Anastasiya → Semen. Мы отправили
    63 знака с типографским апострофом, сайт записал 62 — апостроф пропал **у
    него**: кадр его переживает, в сыром HTML панели уже `Hows`, и ровно это
    видит собеседник. Близнец не узнался ни показом, ни вставкой, и в окне
    повисли две реплики одной отправки.

    ⚠ Это второй случай той же беды — первым были эмодзи. Там чинилось на
    входе, потому что символ **искажался**; здесь его **удаляют**, и на входе
    чинить нечего: `Hows` обратно в `How’s` не превратить.
    """

    OURS = 'Hi again! How’s your Tuesday going? What brings you here today?'
    THEIRS = 'Hi again! Hows your Tuesday going? What brings you here today?'

    async def test_the_eaten_apostrophe_is_still_a_twin(self, pair):
        profile_id, uid = pair
        at = '2026-11-03 11:52:24'

        assert len(self.OURS) == 63 and len(self.THEIRS) == 62, \
            'тексты подобраны неверно: съеден должен быть ровно один знак'

        ours = await _put(profile_id, uid, self.OURS, 'ulid-s2l', 'socket', at)
        await _put(profile_id, uid, self.THEIRS, 'panel:769777', 'panel',
                   '2026-11-03 11:52:23')

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'реплика двоится из-за съеденного знака: {seen}'
        assert seen[0]['id'] == ours, 'спрятали свою строку вместо отражения'
        assert seen[0]['text'] == self.OURS, 'на экране осталась порченая реплика'

    async def test_the_import_does_not_create_it(self, pair):
        """⚠ Главное — не завести двойника, а не спрятать заведённого."""
        profile_id, uid = pair

        await _put(profile_id, uid, self.OURS, 'ulid-s2l-2', 'socket',
                   '2026-11-03 11:52:24')

        got = await chat_panel_save([_row(profile_id, uid, self.THEIRS,
                                          'panel:769777',
                                          '2026-11-03 11:52:23')])

        assert got['added'] == 0, 'импорт завёл близнеца с порченым текстом'
        assert len(await _all(profile_id, uid)) == 1

    async def test_the_skeleton_needs_no_list_of_damages(self):
        """⚠⚠⚠ Сравниваются скелеты, а не тексты со списком поправок.

        Список здесь стоял и был отменён **третьим случаем подряд**: сайт
        съедает апостроф, панель меняет эмодзи на `?`, а до них эмодзи
        приезжал искажённым. Каждый раз список дописывали после того, как
        дубль уже висел у человека на экране.

        Замер 04.11.2026 на всей переписке: скелет и список ловят **одни и те
        же 67 пар** — то есть широта не стоила ничего, а узость требовала
        дописывания.
        """
        import inspect

        from src.dating import message_twin

        # ⚠ Смотрим **собранное условие**, а не тело функции: выражение
        # живёт в константе, и проверка по исходнику краснела бы от переноса.
        assert 'alnum' in message_twin.message_twin_clean('m.text'), (
            'сравнение вернулось к списку знаков')
        assert not hasattr(message_twin, 'MESSAGE_TWIN_EATEN'), (
            'список съедаемого вернулся — он требует дописывания после каждой '
            'новой порчи, см. шапку модуля')

    async def test_the_damaged_emoji_is_a_twin_now(self, pair):
        """⚠⚠ Живая пара 04.11.2026: панель заменила `😂` на `?`.

        Мы отправили 267 знаков, панель записала 265 — эмодзи стал `?`, два
        апострофа пропали. Ни один список этого не предусматривал.
        """
        profile_id, uid = pair
        at = '2026-11-04 00:51:13'
        ours = ("yelled 'who added that?!' \U0001F602 i had to explain it was my "
                'feline muse. what’s your favorite snack when you’re scrolling?')
        theirs = ("yelled 'who added that?!' ? i had to explain it was my "
                  'feline muse. whats your favorite snack when youre scrolling?')

        mine = await _put(profile_id, uid, ours, 'ulid-emo2', 'socket', at)
        await _put(profile_id, uid, theirs, 'panel:900', 'panel',
                   '2026-11-04 00:51:12')

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'реплика двоится из-за замены эмодзи: {seen}'
        assert seen[0]['id'] == mine, 'спрятали свою строку вместо отражения'

    async def test_an_empty_remainder_is_not_a_twin(self, pair):
        """⚠⚠ Защита обратной стороны: реплика из одних съедаемых знаков."""
        profile_id, uid = pair
        at = '2026-11-03 12:05:00'

        # ⚠ Знаки без букв и цифр: скелет у обоих пуст.
        await _put(profile_id, uid, '!!!', 'ulid-apo', 'socket', at)
        await _put(profile_id, uid, '???', 'panel:2', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 2, f'пустые остатки слились в один: {seen}'

    async def test_a_signs_only_twin_is_hidden(self, pair):
        """⚠⚠⚠ Реплика из одних знаков сравнивается **точным текстом**.

        Kateryna → Alma Hawker, 25.11.2026: быстрый ответ «:)» стоял в окне
        дважды — скелет у обоих пуст, и правило близнеца молчало.
        """
        profile_id, uid = pair
        at = '2026-11-25 07:49:52'

        mine = await _put(profile_id, uid, ':)', 'ulid-quick', 'quick', at)
        await _put(profile_id, uid, ':)', 'panel:3', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'«:)» двоится: {seen}'
        assert seen[0]['id'] == mine, 'спрятали свою строку вместо отражения'

    async def test_a_signs_only_twin_is_not_imported(self, pair):
        """Та же беда со стороны вставки: импорт не заводит отражение «:)»."""
        profile_id, uid = pair
        at = '2026-11-25 07:49:52'

        await _put(profile_id, uid, ':)', 'ulid-quick', 'quick', at)

        got = await chat_panel_save([_row(profile_id, uid, ':)', 'panel:4', at)])

        assert got['added'] == 0, 'импорт снова завёл близнеца «:)»'

    async def test_a_short_panel_row_is_not_a_prefix_of_ours(self, pair):
        """⚠⚠ Скелет не превращает правило в «любой префикс».

        Панельное «Ok» не должно прятаться под нашим «Ok, let us meet
        tomorrow»: панель не резала (текст короче среза), значит совпасть
        обязано целиком.
        """
        profile_id, uid = pair
        at = '2026-11-03 12:10:00'

        await _put(profile_id, uid, 'Ok, let us meet tomorrow', 'ulid-long',
                   'socket', at)
        await _put(profile_id, uid, 'Ok', 'panel:3', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 2, f'короткая панельная строка съедена: {seen}'

    async def test_punctuation_no_longer_tells_replies_apart(self, pair):
        """⚠⚠⚠ Цена скелета: «Yes!» и «Yes?» он считает одной репликой.

        Это **принятый размен**, а не упущение, и тест стоит здесь затем,
        чтобы следующий читатель увидел цену, а не наткнулся на неё.

        Что взвешивали. Замер 04.11.2026 на всей переписке (1434 исходящих):
        скелет и прежний список съедаемых знаков ловят **одни и те же 67
        пар** — узость не находила ничего сверх широты, зато требовала
        дописывания после каждой новой порчи, и каждый раз уже после того, как
        дубль повисел у человека на экране.

        ⚠ Риск узкий: спрятаться может только **операторская** реплика из
        панели, совпавшая с нашей по всем буквам и отличная одним знаком. На
        живых данных таких пар нет ни одной. На качество ответов агента это не
        влияет: наши тексты лежат у соседа в оригинале — их докладывает та
        дорога, что сочинила, — а панельный уезжает к нему только
        операторскими репликами, которых у него нет вовсе.

        ⚠⚠ Появится такой случай — лечить **не возвратом к списку**, а
        признаком, по которому операторская реплика отличается от нашей.
        """
        profile_id, uid = pair
        at = '2026-11-03 12:15:00'

        ours = await _put(profile_id, uid, 'Yes!', 'ulid-bang', 'socket', at)
        await _put(profile_id, uid, 'Yes?', 'panel:4', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, (
            'скелет перестал считать «Yes!» и «Yes?» одним — проверьте, не '
            'вернулся ли список знаков')
        assert seen[0]['id'] == ours, 'спрятали свою строку вместо панельной'


class TestTheReplacementCharStandsForOneLetter:
    """⚠⚠ Панель LadaDate отдаёт «�» вместо буквы с диакритикой.

    Живой случай 02.12.2026, Yana → Rui: наше «…but I pick the café» вернулось
    из панели как «…the caf�», близнец не узнался — реплика в окне дважды, а
    отражение ушло соседу репликой оператора.
    """

    OURS = "bet you show me Porto's streets, but I pick the café"
    THEIRS = "bet you show me Porto's streets, but I pick the caf\ufffd"

    async def test_the_replaced_letter_is_still_a_twin(self, pair):
        profile_id, uid = pair
        at = '2026-12-02 15:27:28'

        ours = await _put(profile_id, uid, self.OURS, 'ulid-cafe', 'http', at)
        await _put(profile_id, uid, self.THEIRS, 'panel:1502028', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'реплика двоится из-за «�»: {seen}'
        assert seen[0]['id'] == ours, 'спрятали свою строку вместо отражения'

    async def test_the_import_does_not_create_it(self, pair):
        profile_id, uid = pair
        at = '2026-12-02 15:27:28'

        await _put(profile_id, uid, 'about five years now, in düsseldorf. and you?',
                   'ulid-dus', 'http', at)

        got = await chat_panel_save([_row(
            profile_id, uid, 'about five years now, in d\ufffdsseldorf. and you?',
            'panel:1428767', at)])

        assert got['added'] == 0, 'импорт завёл близнеца с «�»'

    async def test_it_stands_for_one_letter_not_many(self, pair):
        """⚠ «�» — одна буква, а не «что угодно»: другой текст остаётся."""
        profile_id, uid = pair
        at = '2026-12-02 15:30:00'

        await _put(profile_id, uid, 'I pick the cafeteria', 'ulid-cafeteria',
                   'http', at)
        await _put(profile_id, uid, 'I pick the caf\ufffd', 'panel:5', 'panel', at)

        assert len(await _seen(profile_id, uid)) == 2, \
            '«�» проглотил хвост чужого текста'


class TestTheValuesComeFromTheRule:
    """⚠⚠ Счёт значений живёт в правиле, а не глазами у вызывающего.

    Текст уходит в условие несколько раз, и при первой же правке условия счёт
    у вызывающего сдвинулся бы молча — запрос упал бы не на тесте, а на проде.
    """

    def test_the_count_matches(self):
        from src.dating.message_twin import (message_twin_absent,
                                             message_twin_absent_args)

        for direction in ('out', 'in'):
            sql = message_twin_absent(direction)
            args = message_twin_absent_args(1, 'u', 'текст', '2026-11-03 00:00:00')

            assert sql.count('%s') == len(args), \
                f'{direction}: условие ждёт {sql.count("%s")}, правило даёт {len(args)}'

    def test_the_import_does_not_count_them_itself(self):
        import inspect

        import src.dating.message_repository as mod

        assert 'message_twin_absent_args' in inspect.getsource(mod), \
            'импорт снова перечисляет значения условия сам'


class TestThePhotoGiftIsTwin:
    """⚠⚠ Наш фото-подарок лежит в журнале **двумя строками** — вторая с
    заглушкой сайта вместо текста, и текстовое правило её не узнаёт.

    Прод 08.12.2026, LadaDate: 1537696 (наша, с `media`) и 1537699 (панель,
    текст `📷 Photo`, та же секунда); 1538971/1538975. Строка-отражение ездила
    в показ и докладывалась операторской. См. шапку `message_twin.py`.
    """

    # Заглушка берётся **из правила**: правка в константе не должна тянуть за
    # собой правку здесь — тот же принцип, что у счёта значений в условии.
    PHOTO = MESSAGE_TWIN_PHOTO_TEXTS[0]

    MEDIA = [{'thumb': 'https://pics.example/t.jpg', 'src': 'https://pics.example/f.jpg',
              'about': 'gift'}]

    @staticmethod
    async def _ours_photo(profile_id, uid, text, at):
        """Наша строка фото-подарка — так её пишет `send.py`: текст ответа и `media`."""
        return await _put(profile_id, uid, text, uuid.uuid4().hex[:26], 'http', at,
                          media=TestThePhotoGiftIsTwin.MEDIA)

    async def test_the_photo_line_shows_once(self, pair):
        profile_id, uid = pair
        at = '2026-12-08 05:35:56'

        ours = await self._ours_photo(profile_id, uid, 'Happy birthday!', at)
        await _put(profile_id, uid, self.PHOTO, 'panel:77', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert [one['id'] for one in seen] == [ours], \
            f'снимок показан второй строкой: {seen}'

    async def test_the_import_does_not_create_the_photo_line(self, pair):
        profile_id, uid = pair
        at = '2026-12-08 05:35:56'

        await self._ours_photo(profile_id, uid, 'Happy birthday!', at)
        got = await chat_panel_save([_row(profile_id, uid, self.PHOTO, 'panel:78', at)])

        assert got['added'] == 0, 'импорт завёл строку-отражение нашего снимка'
        assert len(await _all(profile_id, uid)) == 1

    async def test_the_paid_photo_line_is_a_twin_too(self, pair):
        """⚠⚠ LadaDate 17.12.2026: платный снимок пишется `📷 Paid photo` —
        строка легла репликой оператора, и её сторона отменяла наши ответы."""
        profile_id, uid = pair
        at = '2026-12-17 13:28:59'

        await self._ours_photo(profile_id, uid, 'Kyiv is Ukraine, honey', at)
        got = await chat_panel_save([_row(profile_id, uid, '📷 Paid photo', 'panel:81', at)])

        assert got['added'] == 0, 'отражение платного снимка завелось операторским'

    async def test_the_operators_photo_is_imported(self, pair):
        """⚠ Снимок **оператора** — настоящее сообщение: его прятать нельзя.

        Рядом нет нашей строки с `media` — отражением такая строка не считается.
        """
        profile_id, uid = pair
        at = '2026-12-08 07:10:00'

        await _put(profile_id, uid, 'look at this', uuid.uuid4().hex[:26], 'http', at)
        got = await chat_panel_save([_row(profile_id, uid, self.PHOTO, 'panel:79', at)])

        assert got['added'] == 1, 'операторский снимок спрятали как отражение'
        assert len(await _seen(profile_id, uid)) == 2

    async def test_our_row_without_media_does_not_hide_it(self, pair):
        """Без `media` наша строка — текстовый ответ, а не снимок: не пара."""
        profile_id, uid = pair
        at = '2026-12-08 07:20:00'

        await _put(profile_id, uid, 'Happy birthday!', uuid.uuid4().hex[:26], 'http', at)
        got = await chat_panel_save([_row(profile_id, uid, self.PHOTO, 'panel:80', at)])

        assert got['added'] == 1

    async def test_the_window_is_the_common_one(self, pair):
        """⚠ Допуск тот же, что у текстовых близнецов: ±`MESSAGE_TWIN_WINDOW_OUT`.

        За окном строка **не** отражение и заводится — правило не имеет права
        молча съедать операторские снимки старше окна.
        """
        profile_id, uid = pair

        from datetime import datetime, timedelta

        from src.dating.message_twin import MESSAGE_TWIN_WINDOW_OUT

        base = datetime(2026, 12, 8, 6, 0, 0)

        def at(sec):
            return (base + timedelta(seconds=sec)).strftime('%Y-%m-%d %H:%M:%S')

        await self._ours_photo(profile_id, uid, 'gift', at(0))
        inside = await chat_panel_save(
            [_row(profile_id, uid, self.PHOTO, 'panel:81', at(MESSAGE_TWIN_WINDOW_OUT - 1))])
        assert inside['added'] == 0

        outside = await chat_panel_save(
            [_row(profile_id, uid, self.PHOTO, 'panel:82', at(MESSAGE_TWIN_WINDOW_OUT + 1))])
        assert outside['added'] == 1, 'окно шире общего допуска'

    async def test_the_incoming_photo_line_is_kept(self, pair):
        """Его фото — единственная строка своего снимка; входящие не тронуты."""
        profile_id, uid = pair
        at = '2026-12-08 08:00:00'

        await self._ours_photo(profile_id, uid, 'nice photo', at)
        got = await chat_panel_save(
            [_row(profile_id, uid, self.PHOTO, 'panel:83', at, direction='in')])

        assert got['added'] == 1, 'входящий снимок сайта спрятали за нашим media'

    async def test_the_placeholder_is_compared_exactly(self, pair):
        """⚠ Побайтово: в `utf8mb4_unicode_ci` любой эмодзи равен любому.

        Похожая строка («📸 Photo», «Photo» без эмодзи, без пробела) — не заглушка
        сайта, а живой текст: под наше `media` она не прячется.
        """
        profile_id, uid = pair

        await self._ours_photo(profile_id, uid, 'gift', '2026-12-08 09:00:00')
        got = await chat_panel_save([
            # ⚠ С разницей больше окна: иначе строки панели стали бы близнецами
            # **друг друга** по скелету (`📸 Photo` → «Photo») — про другое правило.
            _row(profile_id, uid, '📸 Photo', 'panel:84', '2026-12-08 09:00:01'),
            _row(profile_id, uid, 'Photo', 'panel:85', '2026-12-08 09:15:00'),
            _row(profile_id, uid, '📷Photo', 'panel:86', '2026-12-08 09:30:00'),
        ])

        assert got['added'] == 3, 'заглушка стала сравниваться по-старому'


class TestThePanelKeepsTheFirstParagraph:
    """⚠⚠ Журнал LadaDate обрывает многоабзацную реплику на первом переносе
    строки, а не на 256 знаках. Elena → Stevador 13.12.2026: наши 382 знака,
    панельные 252 ровно до «\\n\\n» — обещанное фото стояло в окне дважды."""

    FIRST = ("Okay here it is... I've been building up the courage to send this one "
             "and honestly you've got me a little nervous.")
    OURS = FIRST + "\n\n So tell me, what's the first thing that caught your eye?"

    async def test_the_first_paragraph_is_a_twin(self, pair):
        profile_id, uid = pair
        at = '2026-12-13 10:30:45'

        ours = await _put(profile_id, uid, self.OURS, 'ulid-par', 'http', at)
        await _put(profile_id, uid, self.FIRST, 'panel:par1', 'panel', at)

        seen = await _seen(profile_id, uid)

        assert len(seen) == 1, f'первый абзац показан отдельной строкой: {seen}'
        assert seen[0]['id'] == ours

    async def test_the_import_skips_the_first_paragraph(self, pair):
        profile_id, uid = pair
        at = '2026-12-13 10:30:45'

        await _put(profile_id, uid, self.OURS, 'ulid-par', 'http', at)

        got = await chat_panel_save([_row(profile_id, uid, self.FIRST,
                                          'panel:par1', at)])

        assert got['added'] == 0, 'импорт завёл первый абзац близнецом'

    async def test_a_short_start_of_a_single_line_still_stays(self, pair):
        """Без переноса правило прежнее: «Ok» не съедает «Ok, let us meet»."""
        profile_id, uid = pair
        at = '2026-12-13 10:30:45'

        await _put(profile_id, uid, 'Ok, let us meet tomorrow', 'ulid-1', 'http', at)
        await _put(profile_id, uid, 'Ok', 'panel:1', 'panel', at)

        assert len(await _seen(profile_id, uid)) == 2

    async def test_a_partial_first_line_is_not_a_twin(self, pair):
        """Начало первой строки — ещё не первая строка целиком."""
        profile_id, uid = pair
        at = '2026-12-13 10:30:45'

        await _put(profile_id, uid, 'Ok, let us meet tomorrow\n\nsee you', 'ulid-1',
                   'http', at)
        await _put(profile_id, uid, 'Ok', 'panel:1', 'panel', at)

        assert len(await _seen(profile_id, uid)) == 2
