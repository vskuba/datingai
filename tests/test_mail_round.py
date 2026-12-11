"""Круг шаблонов: заготовки пишутся сами каждой анкете, и старые уходят сами.

⚠ **Наружу сюита не ходит** (`testing.md`): написание заготовки — это вызов LLM у
соседа. Поэтому подменяется `mail_write` — единственная дорогая часть; всё
остальное работает по-настоящему, с живой базой.

⚠ **Сайт и анкеты выдуманные.** Своей таблицы сайтов здесь нет, `site_id` — просто
ключ, и живые шаблоны задеть невозможно в принципе. Это здесь важнее обычного:
круг **удаляет шаблоны**, и промах в одну цифру стоил бы чужих текстов.

## Что здесь ловится

**Анкета.** С 2026-10-16 круг пишет **каждой включённой анкете своей рукой**, и
норма из настройки действует на анкету, а не на сайт: два списка в сутки не должны
съесть норму друг друга.

**Имя.** Заготовку не зовут — её считают: `template_1`, `template_2`, `template_3`.
Владелицу строки показывает аватарка в списке, а не буква в имени. Ответ агента —
только текст, и в имя он не просится вовсе.

**Порядок.** Уборка живёт в шлюзе, **до** проверки смен (тот же порядок, что у
круга инвайтов): шаблоны стареют круглые сутки, а смены и `template_every`
говорят только о том, когда писать. Сторож `_clean` — свой фьюз в Redis на десять
минут, чтобы не читать настройку каждый тик.

**Предохранитель.** Уборка никогда не оставляет анкету без текстов: самые свежие
**каждой** числом в дневную норму не трогаются даже старыми. Без него первое же
включение срока снесло бы список недельной давности целиком — у живого сайта
пять шаблонов накопилось за неделю при норме в три.

**Дневная норма.** Считается по базе, а не в памяти: **по строкам самой анкеты** за
сегодня, и перезапуск смены держателя не должен давать вторую норму за день.
"""

import json
import uuid

import pytest

from src.dating import mail_round as round_
from round_ import round_slot as slot
from round_.round_slot import round_slot_key
from src.dating import round as engine
from src.dating.mail_round import (MAIL_ROUND_KEY,
                                          mail_round_run, _made_today, _write,
                                          _clean, _gate)

pytestmark = pytest.mark.mail

# Выдуманный сайт: у соседа его нет, живые шаблоны задеть невозможно.
SITE = 999_777

# Смена во все сутки — чтобы проверка «идёт ли смена» не зависела от часа прогона.
# ⚠ **`24:00`, а не `23:45`.** Смена задумана «во все сутки», чтобы проверка
# «идёт ли смена» не зависела от часа прогона, — но `23:45` оставляла дыру в
# четверть часа, и сюита честно краснела каждый вечер между 23:45 и полуночью.
# Поймано живьём: двадцать три теста в трёх файлах разом, и все по этой причине.
#
# `24:00` — законный конец суток и здесь, и на проде: правая граница смены
# строгая (`from <= minutes < to`), так что 1440 включает и последнюю минуту.
ALWAYS = [{'from': '00:00', 'to': '24:00'}]


@pytest.fixture
async def clean():
    """Пустые списки шаблонов и анкет выдуманного сайта до и после теста.

    ⚠ Убираем **и до**: прошлый прогон мог упасть на середине, и его заготовки
    испортили бы счёт этому.

    ⚠ **Анкеты тоже.** С 2026-10-16 норма считается на анкету, и чужая строка
    `profile` с прошлого теста была бы чужой нормой в этом.

    ⚠⚠ **И реестр переменных — он сайту нужен.** С 20.10.2026 круг проверяет
    заготовку тем же `mail_check`, что и правка руками, а тот отвергает метку,
    которой нет в реестре. Сайт без единой переменной — условие, в котором
    годной заготовки с меткой не бывает вовсе: у живого сайта реестр есть, и
    стенд обязан его повторять, иначе проверяется небывалое.
    """
    from mysql_.mysql_ import mysql_get_db_async

    async def wipe():
        async with mysql_get_db_async() as db:
            await db.execute('DELETE FROM mail WHERE site_id = %s', (SITE,))
            await db.execute('DELETE FROM profile WHERE site_id = %s', (SITE,))
            await db.execute('DELETE FROM mail_var WHERE site_id = %s', (SITE,))
            await db.connection.commit()

    async def registry():
        async with mysql_get_db_async() as db:
            for name, source in (('girl_name', 'profile'),
                                 ('companion_name', 'companion'),
                                 ('question_to_companion', 'live')):
                await db.execute(
                    'INSERT INTO mail_var (site_id, name, source, title)'
                    ' VALUES (%s, %s, %s, %s)', (SITE, name, source, name))
            await db.connection.commit()

    await wipe()
    await registry()

    yield

    await wipe()


# Тело заготовки длиной с настоящее письмо: короче `MAIL_ROUND_WORDS_MIN` круг
# заготовку не записывает.
_BODY = ' '.join(['word'] * round_.MAIL_ROUND_WORDS_MIN)


@pytest.fixture
def agent(monkeypatch):
    """Подменяет агента: считает вызовы вместо походов к LLM.

    ⚠ Возвращает **только текст**, как настоящий: с 2026-10-17 ответ агента
    имени не несёт вовсе. Имя строит круг из ключа владелицы — заглушка это
    честно переживает.
    """
    calls = []

    async def fake(site_id, variables, girl=None):
        calls.append(int(site_id))

        return f'Hi [[companion_name]]! Draft #{len(calls)} {_BODY}'

    monkeypatch.setattr(round_, 'mail_write', fake)

    return calls


async def _girl(name: str, enabled: int = 1) -> int:
    """Заводит выдуманную анкету и возвращает её номер.

    Имя ложится в JSON-колонку `profile` — оно нужно анкете для её карточки;
    заготовку круга оно больше не зовёт (имя только считает номер).
    """
    from mysql_.mysql_ import mysql_get_db_async

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO profile (site_id, login, password, note, role, enabled,'
            ' profile) VALUES (%s, %s, %s, %s, %s, %s, %s)',
            (SITE, f'{uuid.uuid4().hex[:8]}@example.com', 'x', 'сюита', 'lady',
             int(enabled), json.dumps({'name': name}, ensure_ascii=False)))
        await db.connection.commit()
        await db.execute('SELECT LAST_INSERT_ID() AS id')

        return int((await db.fetchone())['id'])


async def _put(name: str, days_ago: int = 0, hours_ago: int = 0, enabled: int = 1,
               profile_id: int = None) -> int:
    """Кладёт шаблон с заданным возрастом (и владелицей). Возвращает номер.

    ⚠ Возраст считает **база** (`NOW() - INTERVAL`), а не Python: MySQL живёт по
    UTC, и `datetime.now()` положил бы строку в будущее. Часы — отдельным
    слагаемым: срок жизни меряется часами, и сутки для него слишком крупная линейка.
    """
    from mysql_.mysql_ import mysql_get_db_async

    async with mysql_get_db_async() as db:
        await db.execute(
            'INSERT INTO mail (site_id, profile_id, name, body, enabled, created_at)'
            ' VALUES (%s, %s, %s, %s, %s, NOW() - INTERVAL (%s * 24 + %s) HOUR)',
            (SITE, int(profile_id) if profile_id else None,
             f'{name}-{uuid.uuid4().hex[:6]}', 'Текст', int(enabled),
             int(days_ago), int(hours_ago)))
        await db.connection.commit()
        await db.execute('SELECT LAST_INSERT_ID() AS id')

        return int((await db.fetchone())['id'])


async def _alive(mail_id: int) -> bool:
    from mysql_.mysql_ import mysql_get_db_async

    async with mysql_get_db_async() as db:
        await db.execute('SELECT id FROM mail WHERE id = %s', (int(mail_id),))

        return bool(await db.fetchone())


async def _names(gid: int = None) -> list[str]:
    """Что осталось в списке (или у одной анкеты), свежие сверху."""
    from mysql_.mysql_ import mysql_get_db_async

    sql = ('SELECT name FROM mail'
           ' WHERE site_id = %s'
           + (' AND profile_id = %s' if gid else '')
           + ' ORDER BY created_at DESC, id DESC')

    async with mysql_get_db_async() as db:
        await db.execute(sql, (SITE, gid) if gid else (SITE,))

        return [str(row['name']) for row in await db.fetchall() or []]


async def _revive():
    """Снимает у выдуманного сайта метку «ушёл»: фоновая сверка ставит её честно —
    такого сайта у соседа нет, — а круг ушедшие пропускает."""
    from mysql_.mysql_ import mysql_get_db_async

    async with mysql_get_db_async() as db:
        await db.execute('UPDATE site SET is_gone = 0 WHERE site_id = %s', (SITE,))
        await db.connection.commit()


async def _settings(auth_client, **values):
    """Ставит настройки выдуманного сайта, возвращает прежние — для отката."""
    was = (await auth_client.get(f'/api/dating/site/{SITE}')).json()['result']['settings']
    await auth_client.put(f'/api/dating/site/{SITE}',
                          json={'settings': {**was, **values}})

    return was


class TestWrite:
    """Написание дневной нормы **каждой включённой анкете**."""

    async def test_daily_norm_at_once(self, auth_client, clean, agent):
        """Заход пишет **всю** норму анкеты, а не по одной."""
        await _girl('Елена')
        was = await _settings(auth_client, template_per_day='3')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 3
        assert len(agent) == 3, 'агента позвали не столько раз'
        assert set(await _names()) == {'template_1', 'template_2', 'template_3'}, \
            'имя заготовки не считает место в её норме'

    async def test_every_girl_gets_her_own_norm(self, auth_client, clean, agent):
        """⚠ **Норма на анкету, а не на сайт.** Две анкеты при норме «по две»
        получают четыре заготовки, а не две на двоих.

        Прежний счёт на весь сайт здесь краснеет сразу: первая анкета съедала бы
        норму второй, и та оставалась бы без текстов вовсе.
        """
        first = await _girl('Дина')
        second = await _girl('Зоя')

        was = await _settings(auth_client, template_per_day='2')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 4, 'норма оказалась общей на сайт'
        assert sorted(await _names(first)) == sorted(await _names(second)) \
            == ['template_1', 'template_2'], 'норма одной легла на счёт другой'

    async def test_namesakes_share_the_name_apart(self, auth_client, clean, agent):
        """Две однофамилицы — не беда: имя у обеих одно и то же (`template_1`), а
        строки различаются по `profile_id`. Номер — место в ЕЁ норме, а не в чужой."""
        first = await _girl('Ирина')
        second = await _girl('Ирина')

        was = await _settings(auth_client, template_per_day='1')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 2
        assert sorted(await _names()) == ['template_1', 'template_1']
        assert len(await _names(first)) == 1
        assert len(await _names(second)) == 1

    async def test_disabled_girl_is_skipped(self, auth_client, clean, agent):
        """Снятая анкета не ждёт заготовок: круг пишет живым, а не всем подряд."""
        gid = await _girl('Нина', enabled=0)

        was = await _settings(auth_client, template_per_day='3')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 0
        assert await _names(gid) == []

    async def test_second_pass_does_nothing(self, auth_client, clean, agent):
        """⚠ Норма — про сутки, и повторный заход в тот же день молчит."""
        await _girl('Елена')
        was = await _settings(auth_client, template_per_day='3')
        try:
            await _write(SITE, 0)
            again = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert again == 0, 'за день написали две нормы'
        assert len(agent) == 3

    async def test_partial_day_is_topped_up(self, auth_client, clean, agent):
        """Из трёх вышла одна — следующий заход добирает две, а не пишет три."""
        gid = await _girl('Елена')
        await _put('уже-есть', days_ago=0, profile_id=gid)

        was = await _settings(auth_client, template_per_day='3')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 2, 'дневная норма посчитана без уже заведённых'
        assert 'template_1' not in await _names(gid), \
            'нумерация не продолжилась за уже заведённым'

    async def test_new_template_is_enabled(self, auth_client, clean, agent):
        """⚠ Заготовка ложится **включённой** — иначе цепочка не замыкается:
        рассылка берёт только включённые шаблоны своей анкеты.

        Безопасно это потому, что круга отправки нет: текст доходит до пула, а из
        пула письма уходят по одному, кнопкой.
        """
        from mysql_.mysql_ import mysql_get_db_async

        await _girl('Елена')
        was = await _settings(auth_client, template_per_day='3')
        try:
            await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        async with mysql_get_db_async() as db:
            await db.execute('SELECT enabled FROM mail WHERE site_id = %s', (SITE,))
            rows = await db.fetchall()

        assert all(int(row['enabled']) for row in rows), 'заготовка пришла выключенной'

    async def test_agent_refusal_stops_the_pass(self, auth_client, clean, monkeypatch):
        """Отказ агента обрывает заход целиком, а не одну заготовку: сосед занят
        для всех одинаково, а недостающие доберутся через час."""
        from src.dating.mail_agent import DatingMailAgentError

        gid = await _girl('Елена')
        calls = []

        async def broken(site_id, variables, girl=None):
            calls.append(1)
            raise DatingMailAgentError('браузер соседа занят')

        monkeypatch.setattr(round_, 'mail_write', broken)

        was = await _settings(auth_client, template_per_day='3')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 0
        assert len(calls) == 1, 'после отказа продолжили дёргать агента'
        assert await _names(gid) == [], 'обрванный заход наполовину оставил след'

    async def test_empty_answer_is_not_saved(self, auth_client, clean, monkeypatch):
        """Агент ответил пусто — пустой шаблон в список не кладём."""
        async def empty(site_id, variables, girl=None):
            return ''

        await _girl('Вера')
        monkeypatch.setattr(round_, 'mail_write', empty)

        made = await _write(SITE, 0)

        assert made == 0
        assert await _names() == []

    async def test_norm_is_counted_in_the_database(self, auth_client, clean):
        """⚠ Норма считается **по базе своей анкеты**, а не в памяти: перезапуск
        смены держателя не должен давать вторую норму за день — и чужие строки
        её норму не съедают."""
        gid = await _girl('Елена')
        other = await _girl('Инна')
        await _put('свой', days_ago=0, profile_id=gid)
        await _put('чужой', days_ago=0, profile_id=other)

        assert await _made_today(SITE, gid, 0) == 1, \
            'норма посчитана по всему сайту, а не по анкете'
        # ⚠ метка лежит в UTC, сутки местные: без сдвига на пояс строка ночи
        # (21:00–23:59 UTC) осталась бы вчерашним местным днём, и норму писалось
        # бы заново каждый час. Проверка в тёмном окне живая, вне него — тоже
        # истина, но ровно потому, что сдвиг нечего было показать.
        assert await _made_today(SITE, gid, 3) == 1, \
            'сутки считаются без часового пояса анкеты'


class TestSweep:
    """⚠⚠ Чистка по сроку жизни `template_keep_hours` — единственное удаление круга.

    Срок уже был (`template_keep`, в сутках) и был снят 20.10.2026; вернул его
    владелец 23.10.2026 — в часах и **с умолчанием «не удалять»**. На повтор при
    этом по-прежнему отвечает ключ `(profile_id, uid, mail_id)` таблицы `mailing`:
    срок — про размер списка, а не про уникальность.

    ⚠ Сторожим два края: что включённая чистка **унесла** истёкшее и что
    выключенная — **не тронула** ничего. Верни кто умолчание на «включено»,
    первая же настройка сайта снесла бы списки молча.
    """

    @pytest.fixture
    def no_fuse(self, monkeypatch):
        """Снимает фьюз чистки: отметка живёт в Redis и переживала бы тест.

        Здесь зовём `_clean` напрямую, а не кругом, — фьюз проверяется отдельно,
        `test_the_fuse_lets_once`.
        """
        monkeypatch.setattr(round_, 'round_slot_due',
                            lambda key, site_id, what: True)
        monkeypatch.setattr(round_, 'round_slot_mark', lambda *a: None)

    def test_the_setting_is_off_by_default(self):
        """Умолчание — ноль: настройка, сама стирающая тексты, была бы худшим
        из сюрпризов. Цифровой инпут с нулём внутри вкладки «Рассылка писем»."""
        from src.dating import site_setting

        spec = site_setting.SITE_KNOWN['template_keep_hours']

        assert spec['group'] == 'mail', 'настройка ушла с вкладки рассылки'
        assert spec['kind'] == 'number', 'значение должно быть цифровым инпутом'
        assert spec['min'] == 0 and str(spec['default']) == '0', \
            'выключатель «не удалять» снялся'

    async def test_the_fuse_lets_once(self, auth_client, clean, agent, monkeypatch):
        """Свой фьюз в Redis: второй зход в те же десять минут не ходит к базе.

        ⚠ Redis подменяется **в модуле слоя**: отметку ставит `round_.round_slot`,
        а `src/dating/round.py` её лишь ре-экспортирует.
        """
        class _Redis:
            def __init__(self):
                self.store = {}

            def get(self, key):
                return self.store.get(key)

            def setex(self, key, seconds, value):
                self.store[key] = value

        monkeypatch.setattr(slot, 'redis_conn_get', lambda: _Redis())

        gid = await _girl('Вера')
        was = await _settings(auth_client, template_keep_hours='1',
                              template_per_day='1')
        try:
            for n in range(4):
                await _put(f'старый{n}', days_ago=3, profile_id=gid)

            assert await _clean(SITE) == 3, 'первый заход не почистил'
            assert await _clean(SITE) == 0, 'фьюз пропустил второй заход'
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

    async def test_expired_gone_fresh_stays(self, auth_client, clean, agent,
                                            no_fuse):
        """Старше срока уходит, свежее — на месте; уходит ровно истёкшее."""
        gid = await _girl('Ольга')
        was = await _settings(auth_client, template_keep_hours='24',
                              template_per_day='1')
        try:
            old = await _put('старый', hours_ago=30, profile_id=gid)
            fresh = await _put('свежий', hours_ago=2, profile_id=gid)

            assert await _clean(SITE) == 1, 'ушёл не только истёкший'
            assert not await _alive(old), 'истёкший шаблон остался'
            assert await _alive(fresh), 'свежий шаблон ушёл'
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

    async def test_zero_deletes_nothing(self, auth_client, clean, agent, no_fuse):
        """⚠ Ноль в настройке — ни одна строка не уходит, даже девяностодневная."""
        gid = await _girl('Ирина')
        was = await _settings(auth_client, template_keep_hours='0')
        try:
            ancient = await _put('вечный', days_ago=99, profile_id=gid)

            assert await _clean(SITE) == 0
            assert await _alive(ancient), 'ноль удаляет — он значит «не удалять»'
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

    async def test_guard_keeps_the_norm(self, auth_client, clean, agent, no_fuse):
        """⚠⚠ Ни одна анкета не пустеет: даже при сроке в час каждой остаётся
        свежие тексты числом в её норму — и окно это **своё у каждой**.
        """
        first = await _girl('Дина')
        second = await _girl('Зоя')
        was = await _settings(auth_client, template_keep_hours='1',
                              template_per_day='1')
        try:
            for n in range(2):
                await _put(f'своё{n}', days_ago=9, profile_id=first)
                await _put(f'чужое{n}', days_ago=9, profile_id=second)

            gone = await _clean(SITE)

            # Из четырёх древних ушли два: по одному у каждой, запас при каждой свой.
            assert gone == 2, 'окно запаса посчитано не по каждой анкете'
            assert len(await _names(first)) == 1, 'первая анкета осталась без запаса'
            assert len(await _names(second)) == 1, 'запас второй съеден общей выборкой'
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

    async def test_clean_runs_outside_shift(self, auth_client, clean, agent,
                                            no_fuse):
        """⚠ Чистка идёт **до проверки смен** (как у инвайтов): строки стареют
        круглые сутки, а смены говорят только о написании.
        """
        gid = await _girl('Нина')
        was = await _settings(auth_client, template_keep_hours='1',
                              template_per_day='1')
        try:
            for n in range(2):
                await _put(f'старый{n}', days_ago=5, profile_id=gid)

            # Смен нет вовсе — шлюз честно говорит «не пишем», а почистил.
            assert await _gate({'site_id': SITE, 'schedule': []}, 600) is False
            assert len(await _names(gid)) == 1, 'вне смены чистка не пошла'
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

    async def test_old_drafts_survive_when_unset(self, auth_client, clean, agent):
        """Настройка не выставлена (умолчание — ноль): заход написания не трогает
        девятидневные заготовки — заход круга их тоже."""
        gid = await _girl('Ольга')
        for n in range(4):
            await _put(f'древний{n}', days_ago=9, profile_id=gid)

        was = await _settings(auth_client, template_per_day='1')
        try:
            await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        # Четыре старых на месте, плюс одна свежая.
        assert len(await _names(gid)) == 5, 'старые заготовки исчезли'


class TestSitesFilter:
    """Кого круг берёт в работу — проверяется **чтением**, без запуска круга."""

    async def test_only_sites_with_schedule_on(self, auth_client):
        """Отбор идёт по `template_schedule_on`, а не по наличию смен: смены правят
        ползунком, и промежуточные состояния законны."""
        from src.dating.mail_round import _sites

        before = (await auth_client.get(
            f'/api/dating/site/{SITE}/template-schedule')).json()['result']
        try:
            await auth_client.put(f'/api/dating/site/{SITE}/template-schedule-on',
                                  json={'template_schedule_on': False})

            assert SITE not in [one['site_id'] for one in await _sites()]

            await auth_client.put(f'/api/dating/site/{SITE}/template-schedule-on',
                                  json={'template_schedule_on': True})
            # ⚠ Метку «ушёл» снимаем: сайта с выдуманным номером у соседа нет,
            # фоновая сверка честно ставит `is_gone`, а круг такие пропускает.
            await _revive()

            assert SITE in [one['site_id'] for one in await _sites()]
        finally:
            await auth_client.put(
                f'/api/dating/site/{SITE}/template-schedule-on',
                json={'template_schedule_on': before['template_schedule_on']})


class TestWhoIsTaken:
    """Кого круг берёт в работу — с запуском самого круга.

    ⚠⚠ **Список сайтов подменяется, и это не удобство, а защита.**

    Круг обходит **все** сайты с включённым расписанием — включая живые. А делает он
    среди прочего чистку `_clean`, то есть **удаляет шаблоны**, когда у сайта включён
    срок жизни. На живом прогоне так и вышло: у сайта, где человек включил расписание,
    круг снёс пять написанных руками текстов и положил на их место три поддельных,
    которые вернул подменённый агент. Восстанавливать пришлось из binlog.

    Подмена агента от этого не спасает: она отвечает за то, что **пишется**, а чистка
    не спрашивает агента вовсе. Значит ограничивать надо не то, что круг делает, а то,
    **над чем** он это делает.
    """

    @pytest.fixture
    async def site(self, auth_client, monkeypatch):
        """Круг видит **только выдуманный сайт** — и ничего больше."""
        await auth_client.put(f'/api/dating/site/{SITE}/template-schedule',
                              json={'schedule': ALWAYS})

        async def only_ours():
            return [{'site_id': SITE, 'schedule': ALWAYS}]

        monkeypatch.setattr(round_, '_sites', only_ours)

        yield SITE

        await auth_client.put(f'/api/dating/site/{SITE}/template-schedule',
                              json={'schedule': []})

    @pytest.fixture
    def clean_mark(self, monkeypatch):
        """Пустая память отметок на каждый тест."""
        class _Redis:
            def __init__(self):
                self.store = {}

            def get(self, key):
                return self.store.get(key)

            def setex(self, key, seconds, value):
                self.store[key] = value

        fake = _Redis()
        # ⚠ Redis подменяется **в модуле слоя**: отметка захода переехала в
        # `.clacoto/core/tools/system/round_/round_slot.py`, а `src/dating/round.py` её лишь
        # ре-экспортирует. Подмена в двери переставила бы её ссылку, оставив код
        # слоя при своей, — и тест зеленел бы, ничего не проверяя.
        monkeypatch.setattr(slot, 'redis_conn_get', lambda: fake)

        return fake

    async def test_site_with_schedule_is_taken(self, site, clean, agent, clean_mark):
        await _girl('Аня')
        result = await mail_round_run(0)

        assert result['made'] >= 1, 'сайт со сменой пропущен'

    async def test_empty_schedule_is_skipped(self, auth_client, clean, agent,
                                             clean_mark, monkeypatch):
        """Пустое расписание — это «нет», а не «всегда»: правило общее с расписанием
        анкеты и рассылки."""
        async def no_shifts():
            return [{'site_id': SITE, 'schedule': []}]

        monkeypatch.setattr(round_, '_sites', no_shifts)

        assert (await mail_round_run(0))['made'] == 0
        assert not agent, 'агента позвали при пустом расписании'

    async def test_mark_stops_the_second_pass(self, site, clean, agent, clean_mark):
        """Второй заход в тот же срок ничего не делает: отметка на месте."""
        await _girl('Аня')
        await mail_round_run(0)
        before = len(agent)
        await mail_round_run(0)

        assert len(agent) == before, 'заход пошёл второй раз, не дождавшись срока'

    async def test_mark_is_set_before_work(self, site, clean, agent, clean_mark):
        """⚠ Отметка ставится **до** работы: заготовки пишутся минутами, и
        следующий тик завёл бы вторую пачку поверх первой."""
        await mail_round_run(0)

        assert clean_mark.get(round_slot_key(MAIL_ROUND_KEY, SITE))

    async def test_broken_redis_stops_the_round(self, monkeypatch, site, clean, agent):
        """⚠ Сбой Redis решается в сторону бездействия: лишний заход — это вызовы
        LLM и лишние тексты в списке."""
        def broken():
            raise RuntimeError('redis лежит')

        # ⚠ Redis подменяется **в модуле слоя**: отметка захода переехала в

        # `.clacoto/core/tools/system/round_/round_slot.py`, а `src/dating/round.py` её лишь

        # ре-экспортирует. Подмена в двери переставила бы её ссылку, оставив код

        # слоя при своей, — и тест зеленел бы, ничего не проверяя.

        monkeypatch.setattr(slot, 'redis_conn_get', broken)

        assert (await mail_round_run(0))['made'] == 0
        assert not agent


class TestNameCounts:
    """⚠ Имя заготовки только считает место в норме — и не зовёт владелицу.

    Прежнее правило (с 2026-10-16) звало анкету (`elena_template_2`) — и в списке
    однофамилиц имена не различали ровно ничего, только сбивали: владелицу
    показывает аватарка строки. С 2026-10-17 ответ агента и вовсе только текст:
    в имя не просится ни одна его строчка.
    """

    async def test_response_text_is_all_the_round_counts(self, auth_client, clean,
                                                         monkeypatch):
        """Ответ — только текст: имя остаётся числом, каким бы ни был ответ."""
        gid = await _girl('Соня')

        async def named(site_id, variables, girl=None):
            return f'Hi [[companion_name]]! {_BODY}'

        monkeypatch.setattr(round_, 'mail_write', named)

        was = await _settings(auth_client, template_per_day='1')
        try:
            await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert await _names(gid) == ['template_1']


class TestRoundState:
    """Что круг сделает дальше — отвечает **он сам**, а не страница.

    ⚠⚠ Заведено по живому разбору 20.10.2026. Заготовки удалили сразу после
    захода, и час до следующего читался как поломка: список пуст, к соседу
    ничего не идёт, и никакого способа узнать, что круг просто держит паузу.
    Разбор занял час и кончился тем, что всё работало.

    ⚠ Сторожим главное — что считает **сервер теми же выражениями**, какими
    работает круг. Повтори страница этот расчёт, он разошёлся бы с кругом на
    первой правке: грабля, которая здесь уже случалась дважды (причина пустого
    пула и значок потолка инициативы).
    """

    async def test_the_state_comes_from_the_round_itself(self):
        """Счёт суток, смену и срок берём у круга, а не считаем заново."""
        import inspect

        from src.dating.mail_round import mail_round_state

        code = inspect.getsource(mail_round_state)

        for mark in ('round_sites(', 'schedule_now(', 'round_slot_left(',
                     'round_day_count('):
            assert mark in code, f'состояние считает своё, а не круговое: {mark}'

    async def test_schedule_off_is_not_a_breakage(self, auth_client, clean):
        """Расписание выключено — это `on: False`, а не отказ и не пустота.

        Отбор тот же самый, которым круг берёт сайты в работу (`_sites`), и
        «сайта в списке нет» значит ровно «не работаем», а не «что-то сломалось».
        """
        from src.dating.mail_round import mail_round_state

        before = (await auth_client.get(
            f'/api/dating/site/{SITE}/template-schedule')).json()['result']
        try:
            await auth_client.put(f'/api/dating/site/{SITE}/template-schedule-on',
                                  json={'template_schedule_on': False})

            got = await mail_round_state(SITE)

            assert got['on'] is False
            assert got['made'] == 0 and got['norm'] == 0
        finally:
            await auth_client.put(
                f'/api/dating/site/{SITE}/template-schedule-on',
                json={'template_schedule_on': before['template_schedule_on']})

    async def test_the_norm_counts_every_enabled_girl(self, auth_client, clean):
        """Норма сайта — дневная норма анкеты, умноженная на число включённых.

        ⚠ Круг обходит **каждую своей рукой**, и норма сайта без этого множителя
        показывала бы три там, где он напишет пятьдесят семь.
        """
        from src.dating.mail_round import mail_round_state

        await _girl('Аня')
        await _girl('Вера')
        await _girl('Зоя', enabled=0)
        await _revive()

        was = await _settings(auth_client, template_per_day='3')
        try:
            await auth_client.put(f'/api/dating/site/{SITE}/template-schedule-on',
                                  json={'template_schedule_on': True})
            await _revive()

            got = await mail_round_state(SITE)

            # Выключенная в норму не идёт: круг её не берёт вовсе.
            assert got['norm'] == 6, got
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

    async def test_the_handle_carries_the_state(self, auth_client, clean):
        """Состояние приезжает **тем же ответом**, что расписание: страница
        рисует их одной строкой, и второй запрос ради трёх чисел был бы лишним."""
        got = (await auth_client.get(
            f'/api/dating/site/{SITE}/template-schedule')).json()['result']

        assert 'round' in got, 'ручка расписания больше не несёт состояние круга'
        for key in ('on', 'shift', 'next_in', 'made', 'norm'):
            assert key in got['round'], f'в состоянии нет {key}'


class TestTheRoundChecksTheDraft:
    """⚠⚠ Круг проверяет заготовку **тем же `mail_check`**, что и правка руками.

    Писал он прямым `INSERT`, то есть мимо проверки, — и это стоило двум анкетам
    всей рассылки. 20.10.2026 агент выдумал метку `[[recipient_name]]` вместо
    `companion_name`; круг записал, а пул по такому шаблону не собирается вовсе
    («не заполнено — recipient_name»), и письма от этих анкет просто перестали
    готовиться.

    ⚠ Судья у соседа на это не опора: у него предел проб, и после него он
    отдаёт что есть. Проверка нужна **на нашей стороне**, у самой записи.
    """

    async def test_an_invented_mark_is_not_saved(self, auth_client, clean,
                                                 monkeypatch):
        """Метки нет в реестре — заготовка не ложится в базу."""
        gid = await _girl('Ника')

        async def invented(site_id, variables, girl=None):
            return 'Good evening, [[recipient_name]]. How was your day?'

        monkeypatch.setattr(round_, 'mail_write', invented)

        was = await _settings(auth_client, template_per_day='2')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 0, 'негодная заготовка всё-таки записана'
        assert await _names(gid) == [], 'в списке анкеты появился брак'

    async def test_a_good_draft_still_passes(self, auth_client, clean, monkeypatch):
        """⚠ Проверка не должна отвергать годное: метка из реестра проходит.

        Сторож нужен в паре с первым — иначе «ничего не сохраняем» выглядело бы
        как исправная проверка.
        """
        gid = await _girl('Злата')

        async def fine(site_id, variables, girl=None):
            return f'Hello! {_BODY}\n\n[[question_to_companion]]'

        monkeypatch.setattr(round_, 'mail_write', fine)

        was = await _settings(auth_client, template_per_day='1')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 1, 'годная заготовка не сохранилась'
        assert await _names(gid) == ['template_1']

    async def test_a_stub_is_not_saved(self, auth_client, clean, monkeypatch):
        """⚠⚠ Пример из промпта вместо письма не ложится в базу.

        17.11.2026 модель вернула «text of the letter», проверки соседа его
        пропустили (меток нет — шаги перескочены), и два письма-заглушки ушли
        живым людям. Предел длины — на нашей стороне, у самой записи.
        """
        gid = await _girl('Лана')

        async def stub(site_id, variables, girl=None):
            return 'text of the letter'

        monkeypatch.setattr(round_, 'mail_write', stub)

        was = await _settings(auth_client, template_per_day='1')
        try:
            made = await _write(SITE, 0)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert made == 0, 'заглушка записана шаблоном'
        assert await _names(gid) == []


class TestTheNormLivesInOnePlace:
    """⚠⚠ Норма заготовок правится **у расписания шаблонов**, а не в двух местах.

    Поле стояло и на «Настройках сайтов», и рядом со списком шаблонов — одно
    значение с двумя полями. Это два места, где его правят, и вечный вопрос,
    какое главное; расходятся такие пары молча.

    ⚠ Запись из реестра при этом **не убрана**: `site_seconds` берёт оттуда
    умолчание, а `_number_check` — границы. Снятая запись сняла бы и проверку,
    и значение стало бы любым.
    """

    def test_the_setting_is_hidden_from_the_settings_page(self):
        """Признак `hidden` стоит, а `kind` остался числовым."""
        from src.dating.site_setting import SITE_KNOWN

        spec = SITE_KNOWN['template_per_day']

        assert spec.get('hidden') is True, 'норма вернулась на страницу настроек'
        assert spec['kind'] == 'number', 'поле перестало быть числовым'
        assert spec['min'] == 1, 'у нормы пропала нижняя граница'

    async def test_the_registry_still_carries_it(self, auth_client):
        """⚠ Странице ключ всё равно отдаётся — с пометкой.

        Не отдай мы его вовсе, страница сочла бы ключ чужим и показала в «Своих
        настройках»: он не исчез бы, а переехал на соседнюю вкладку.
        """
        known = (await auth_client.get('/api/dating/site')).json()['result']['known']
        mine = {row['key']: row for row in known}

        assert 'template_per_day' in mine, 'ключ пропал из реестра страницы'
        assert mine['template_per_day']['hidden'] is True
        # Соседняя настройка рядом — рисуется как обычно.
        assert mine['template_every']['hidden'] is False


class TestTheNormIsAProduct:
    """⚠⚠ Максимум заготовок — **произведение**, и оба множителя видны.

    «Сколько включённых анкет, столько заготовок и пишем»: максимум сайта это
    дневная норма анкеты, умноженная на число включённых. По паре «22 / 57»
    видно, все ли шаблоны на месте; голое «57» не отвечает на вопрос «почему
    столько» и не говорит, что менять, если мало.

    ⚠ Считает **сервер** тем же `_profiles`, которым круг отбирает анкеты в
    работу: выключенная в норму не идёт. Посчитай страница сама — она считала бы
    по своему списку, а он отобран иначе (вкладка, страница, фильтр).
    """

    async def test_the_norm_multiplies_by_enabled_girls(self, auth_client, clean):
        """Норма = «на анкету» × «включённых», и множители приходят рядом."""
        from src.dating.mail_round import mail_round_state

        await _girl('Ада')
        await _girl('Бэлла')
        await _girl('Вита', enabled=0)
        await _revive()

        was = await _settings(auth_client, template_per_day='4')
        try:
            await auth_client.put(f'/api/dating/site/{SITE}/template-schedule-on',
                                  json={'template_schedule_on': True})
            await _revive()

            got = await mail_round_state(SITE)
        finally:
            await auth_client.put(f'/api/dating/site/{SITE}', json={'settings': was})

        assert got['per_day'] == 4, got
        assert got['girls'] == 2, 'выключенная анкета попала в число множителей'
        assert got['norm'] == 8, 'норма перестала быть произведением'

    async def test_the_multipliers_come_with_the_product(self, auth_client, clean):
        """⚠ Множители обязаны приезжать **вместе** с произведением.

        Иначе страница посчитает их сама — и разойдётся с кругом на первой же
        правке отбора анкет.
        """
        got = (await auth_client.get(
            f'/api/dating/site/{SITE}/template-schedule')).json()['result']['round']

        for key in ('per_day', 'girls', 'norm', 'made'):
            assert key in got, f'в состоянии нет {key}'
