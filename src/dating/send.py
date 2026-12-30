"""Отправка сообщения в чат — тем же путём, каким его шлёт страница сайта.

Отдельным модулем, а не внутри проверки: отправку зовут и из проверки, и из
цепочек ответов, и правило у неё одно — писать по настройке сайта
(`browser_site.presence.send`), а не по зашитому в код адресу.

**Путь задаётся настройкой.** У одних сайтов чат живёт вебсокетом, другие шлют
обычным POST, третьи не дают ни того ни другого — там отправляет сценарий у соседа.
Здесь — только общее: проверки до отправки, журнал и запись в переписку. Сами пути
лежат по файлам, договор у них один (`send_way.py`), выбирает `send_way_registry.py`.

Отказ сайта («нет средств», «нужно приглашение») ошибкой **не считается**:
механика цела, просто действие платное. Отличить одно от другого умеет только
вызывающий, поэтому здесь возвращается причина, а решение — на нём.
"""

import re
import json
import time


from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.chat_panel import CHAT_PANEL_PREFIX
from src.dating.message_twin import message_twin_skip
from src.dating.online import online_check, online_wrote_recently
from src.dating.site_setting import site_setting

from src.dating.send_way import DatingSendLine, DatingSendWay, send_way_fail
from src.dating.send_way_registry import send_way
from src.dating.site.site_registry import site_registry_chat


# Наша настройка сайта, которой выбирают транспорт. Ключ — в `SITE_KNOWN`.
SEND_TRANSPORT_SETTING = 'send_transport'


# Источник быстрой строки — **не транспорт, а занятие**: чем именно её слали,
# читается по тому же `presence`. Отдельное слово столбцу нужно затем, чтобы
# «последняя реплика пары» в автоответе и инициативе умела её не видеть
# (`chat_quick.py`). Значение enum заводит миграция `20261122120000_chat_quick.sql`.
QUICK_SOURCE = 'quick'


# Сколько наших последних реплик пары сверяет защита от дубля и за какой срок.
# ⚠⚠ Не одна последняя, как было: 02.12.2026 инициатива Diana → Henry повторила
# слово в слово ответ восьмиминутной давности («i'd let you feed me pieces…»),
# а между ними легла его реплика — «последняя» была его, и повтор ушёл.
SAID_ALREADY_LOOKBACK = 10
SAID_ALREADY_WINDOW_SEC = 24 * 3600

# Короче этого скелета реплика сверяется только с последней: «haha», «hi»,
# «mmm» люди законно повторяют за вечер, а дубль подряд — всё равно поломка.
SAID_ALREADY_SHORT = 15

# ⚠⚠ Почти повтор — общая «формула» из стольких слов подряд с недавней нашей
# репликой. 02.12.2026 Yana → Henry трижды за вечер кончила реплику «…then pull
# you close and whisper thank you», а Diana той же формулой писала ему же
# параллельно: точная сверка разное начало пропускает. Шесть слов, а не меньше:
# «what about you, henry» — законная связка, четыре слова.
SAID_FORMULA_WORDS = 6

# Сверка формулы идёт ещё и **по всем анкетам сайта этому же человеку** — он
# пишет двум нашим девушкам сразу и видит одни слова у обеих (Henry ↔ Diana и
# Yana, 02.12.2026). Сколько их реплик ему за сутки берём.
SAID_FORMULA_ACROSS = 30


async def send_message(profile: dict, presence: dict, to_uid: str, text: str,
                              to_history: bool = True,
                              may_invite: bool = False, since=None,
                              by_agent: bool = False,
                              photo: dict | None = None,
                              quick: bool = False,
                              allow_near: bool = False,
                              answered_upto: int = 0) -> dict:
    """Шлёт сообщение собеседнику и записывает его в переписку.

    Args:
        profile: строка `profile`; для вебсокета нужен непустой `ws_url`.
        presence: настройка сайта, раздел `send`.
        to_uid: кому — идентификатор на сайте.
        text: что отправляем.
        to_history: писать ли ушедшее в переписку. ⚠ `False` у инвайтов:
            приглашение не разговор, и до первого ответа человека его в
            диалоге быть не должно.
        may_invite: можно ли звать приглашением, если разговора ещё нет. ⚠⚠ У
            сайтов, где чат открывается запросом (Step2Love), первая реплика и
            приглашение — **одно событие**: запрос несёт текст, и собеседник
            читает его прямо в списке. Ставит довод **вызывающий**, а не
            состояние: «чата нет» одинаково у инвайта и у ответа, а приглашать
            вправе только первый (`send_connection.py`).
        since: время повода — его реплики (у «напиши повторно» — нашей). Транспорт,
            который видит диалог перед отправкой (`panel_socket`), не шлёт, если
            её сторона ответила новее: девушку ведёт ещё и живой человек. Ответ
            тогда несёт `skipped: True`. Прочим транспортам не нужен.
        by_agent: реплику сочинил агент — уезжает в `message.by_agent`
            (`send_message_remember`). Кнопка оператора его не ставит.
        photo: снимок к реплике `{raw, kind}` — уходит вместе с текстом. Умеют
            `panel_socket` (Luxee: снимок в том же сообщении) и `http` с
            `presence.send.photo_path` (LadaDate: текст, затем снимок отдельным
            multipart-POST-ом). Прочим снимок не идёт — отвечают `no_media`,
            ничего не отправив, — решает вызывающий. ⚠ Удача несёт `media` —
            элементы снимка (подпись ложит `_media_about`); у `http` непринявшийся
            снимок **не ломает реплику**: текст уже ушёл, а причина лежит в
            результате (`photo_error`).
        allow_near: пропустить **почти повтор** (общую формулу), но не точный
            дубль. Ставит ответ после `ANSWER_NEAR_TRIES` неудачных пересочинений:
            ответ на его реплику обязан уйти (владелец 02.12.2026).
        quick: это **быстрый ответ** по шаблону, а не реплика разговора
            (`chat_quick.py`). Удача записывается иначе трёх обычных мест:
            строка с `source='quick'`, `by_agent=0`, и **без** `_answered_mark`
            — входящее остаётся неотвеченным, чтобы круг ответов написал в ту
            же пару своим кругом. Соседу реплика не сообщается никогда: два
            ответа на одно входящее — штатный исход, а не ошибка.

    Returns:
        dict: `ok` — **принял ли сайт кадр**, а не «дошло до адресата»: это разные
        вещи, и путать их дорого. Проверено на живых учётках: сообщение от женской
        анкеты сайт принимает и показывает в её же переписке, но мужчине оно не
        приходит даже когда тот сидит в чате и получает в это же время письма от
        других. Доставку открывает приглашение с его стороны (`needInvite`).
        Ещё `error` — причина отказа, `offline` — собеседника нет в чате (это
        состояние, а не поломка), `response` — ответ сайта, `message_uid` — под
        каким номером ушло. Есть и третий случай, помеченный флагом: `no_dialog`
        — у анкеты нет диалога с этим собеседником и не будет, пока он сам его
        не откроет (у сайта-мессенджера сокетом панели, `send_panel_socket`);
        отказ до его появления принёс бы то же самое, и повторять такую попытку
        нечем, кроме стука в панель.

        **Ключи все пять и всегда**, каким бы путём ни шла отправка и чем бы ни
        кончилась. Читателю не приходится помнить, какая ветка что кладёт, а
        `offline` со значением `False` отличается от `offline`, которого нет.
    """
    # ⚠ **Выключенная анкета не пишет никому и ничем.**
    #
    # Проверка стоит первой — раньше транспорта, раньше онлайна, раньше всего: она
    # самая дешёвая и самая безусловная. «Анкету не ведём» значит не ведём совсем, а
    # не «ведём, но осторожно».
    #
    # Запрет здесь один на все пути сразу — автоответ, круг воркера, кнопка в окне
    # переписки, — потому что все они идут через эту функцию. Расставь его по
    # вызывающим, и первый забытый писал бы от выключенной анкеты молча.
    #
    # ⚠ **Входящие при этом принимаются.** Держатель сокета выключенную анкету не
    # бросает: переписка копится, и включив её обратно, человек видит, что писали
    # без него. Молчание наружу — не то же, что слепота.
    if not int(profile.get('enabled', 1) or 0):
        return {'ok': False, 'error': 'анкета выключена', 'offline': False,
                'response': '', 'message_uid': ''}

    # ⚠ **Транспорт спрашиваем у себя, а `presence` — у соседа, и порядок такой.**
    #
    # `presence.send` описывает сайт: какие у него ручки, какие кадры. Но правит
    # его только сосед (ручки для этого у него нет вовсе — правят прямо в базе), а
    # «чем отправлять» — решение **нашей** стороны: у одного и того же сайта путь
    # может смениться, когда он переверстает чат.
    #
    # Поэтому наша настройка (`send_transport`) старше: сказали «сценарием» —
    # шлём сценарием, даже если `presence.send` пуст. Умолчание — `presence`,
    # то есть всё, что настроено у соседа, работает как работало.
    site_id = int(profile.get('site_id') or 0)
    chosen = str(await site_setting(site_id, SEND_TRANSPORT_SETTING)).strip() \
        if site_id else ''

    send = presence.get('send') or {}
    transport = chosen if chosen and chosen != 'presence' \
        else str(send.get('transport') or '').lower()

    if not transport:
        return send_way_fail('у сайта не настроена отправка: ни `presence.send` у соседа, '
                     'ни «Чем отправляем сообщения» на странице «Сайты»')

    way = send_way(transport)

    # ⚠ **Тот же текст тому же собеседнику подряд не отправляется.**
    #
    # Смотрим последнюю реплику диалога: если она наша и с этим же текстом, значит
    # мы это уже сказали, и собеседник ещё не ответил. Повтор ему ничего не
    # добавит, а в диалоге выглядит поломкой — так и вышло: человек увидел десять
    # «привет» подряд и решил, что автоответ сломался.
    #
    # ⚠⚠ Сверка — суть текста с последними нашими репликами пары за сутки, а не
    # с одной последней (`_said_already`): 02.12.2026 инициатива повторила ответ
    # восьмиминутной давности, между ними легла его реплика. Короткие («haha»)
    # сверяются только с последней — люди законно повторяют их за вечер.
    # Отказ несёт `duplicate: True` — вызывающий не повторяет тот же текст, а
    # снимает его: следующий круг спросит агента заново.
    #
    # Стоит после запрета выключенной анкеты (тот дешевле — не ходит в базу) и
    # **до** проверки онлайна: незачем спрашивать снимок ради сообщения, которое
    # мы всё равно не отправим.
    said = await _said_already(int(profile['id']), to_uid, text,
                               int(profile.get('site_id') or 0))
    if said == 'exact' or (said == 'near' and not allow_near):
        return {'ok': False,
                'error': ('это сообщение уже отправлено (дубль)' if said == 'exact'
                          else 'почти повтор уже сказанного (та же формула)'),
                'offline': False, 'response': '', 'message_uid': '',
                'duplicate': True, 'near': said == 'near'}

    # ⚠ **Собеседника нет в сети — не шлём вовсе.**
    #
    # У сценария это особенно дорого: прогон стоит десятков секунд живого браузера
    # и вкладки в общем пуле соседа — платить их за сообщение, которое уйдёт в
    # пустоту, незачем. У прочих путей дешевле, но исход тот же.
    #
    # `offline: True` — **состояние, а не ошибка**: собеседник вернётся, и тогда
    # сообщение уйдёт. Вызывающий поступает с этим по-своему: автоответ оставляет
    # сообщение неотвеченным, страница гасит поле ввода.
    # ⚠ Кроме сайта-мессенджера: там реплика ждёт его в диалоге
    # (`reaches_offline`), а лента «Все онлайн» знает только сидящих сейчас.
    # ⚠⚠ И кроме того, кто сам написал нам только что (`online_wrote_recently`):
    # лента «Все онлайн» показывает не всех — 09.12.2026 Jon писал анкете 41
    # на LadaDate, в свежем снимке его не было, и ответ стоял, хотя сайт его
    # принимает. Правило общее с кругом ответов: открой его одна дверь, а
    # другая нет, — ответ не уходит всё равно.
    away = online_check(site_id, to_uid)
    if not away['online'] and not site_registry_chat(presence).reaches_offline() \
            and not await online_wrote_recently(int(profile['id']), to_uid):
        return {'ok': False, 'error': 'собеседника нет в сети', 'offline': True,
                'response': '', 'message_uid': ''}

    # ⚠⚠ **Её сторона уже ответила — наш ответ не уходит** (решение владельца
    # 19.11.2026: двух ответов не бывать). Сокет панели (Luxee) видит это сам в
    # диалоге перед отправкой; прочие пути — по базе: живой оператор пишет прямо
    # в панели сайта, импорт привозит его строку за секунды, а агент сочиняет
    # минуту. LadaDate 15.12.2026, анкета 82 ↔ 604366: оператор ответил в
    # 22:13:59, ответ агента поверх ушёл в 22:15:07 — и ещё раз в 22:17:25.
    if since and not way.sees_dialog:
        theirs = await _her_side_newer(int(profile['id']), to_uid, since)
        if theirs:
            return {'ok': False, 'skipped': True, 'theirs': theirs,
                    'error': 'её сторона уже ответила в панели сайта',
                    'offline': False, 'response': '', 'message_uid': ''}

    site = site_registry_chat(presence)
    message_uid = site.message_uid()

    # ⚠⚠ **Засекаем время до развилки, а строку журнала пишем после.**
    #
    # Здесь, а не внутри каждого пути: иначе занятие «отправка» оставалось бы
    # без журнала ровно там, где его забыли дописать. Так и было — до этой
    # правки в журнал попадала только отправка сокетом, а ручкой
    # и сценарием не попадала вовсе. Человек смотрел вкладку «Запросы», видел
    # присутствие, письма и списки — и ни одной реплики чата.
    started = time.monotonic()

    # ⚠ Снимок к реплике умеют сокет панели (одним сообщением с текстом) и ручка
    # `http` с `presence.send.photo_path` (текст, затем снимок — отдельный POST;
    # LadaDate). Прочим — отказ без отправки: уйди реплика текстом молча,
    # вызывающий счёл бы подарок врученным.
    if photo and not way.takes_photo(send):
        return {'ok': False, 'error': 'этот путь отправки снимков не умеет',
                'offline': False, 'response': '', 'message_uid': '', 'no_media': True}

    result = await way.run(DatingSendLine(
        profile, presence, send, site, to_uid, text, message_uid,
        since=since, photo=photo, may_invite=may_invite))

    await _note_send(profile, send, way, to_uid, text, result, started)

    # Записываем только принятое: строка в переписке означает «это мы сказали», и
    # непринятый сайтом текст показывать в диалоге нельзя.
    if result['ok']:
        # ⚠⚠ **Инвайт в переписку не идёт** (`to_history=False`), и это не мелочь.
        # Приглашение — не разговор: пока человек не ответил, разговора нет
        # вовсе, а приглашений ему уходит до двадцати за разные дни. Записанные
        # сразу, они давали диалог из двадцати наших реплик и ни одной его — и
        # портили ровно то, ради чего их хранят: понять, **на что** он ответил.
        #
        # Историю держит своя таблица (`invite`), а в переписку последние из
        # приглашений переносятся в момент **первого ответа** (`chat.py`).
        #
        # ⚠⚠⚠ **То же правило — и когда приглашением ушла обычная реплика.**
        # У сайта, где разговор открывается запросом, текст лежит у
        # собеседника в списке приглашений и ждёт галочки; до неё он его не
        # читал, то есть разговора по-прежнему нет. Записанная сразу, такая
        # реплика висит в окне как сказанная — а истекшее приглашение сайт
        # стирает, и в переписке остаётся то, чего собеседник не видел
        # (замер 03.11.2026: две висящие строки у пары Anastasiya ↔ Semen).
        #
        # ⚠ Записать её надо **при принятии**: чат открылся — значит прочитал.
        # Это делает круг инициативы (`initiative_round._invited`) через
        # `send_message_remember`.
        if to_history and site_registry_chat(presence).delivered(result):
            await send_message_remember(
                int(profile['id']), to_uid, text, message_uid,
                QUICK_SOURCE if quick else way.source,
                by_agent=by_agent,
                media=_media_about(result.get('media'), photo) or None)

        # ⚠⚠ Быстрый ответ **не ставит пометку «отвечено»**, и в этом весь смысл
        # занятия: входящее остаётся висеть неотвеченным, и круг ответов
        # (`auto.answer_run`) приходит к той же строке своим кругом — настоящий
        # ответ пишется параллельно паузе, а не вместо неё. Поставить метку —
        # значит украсть у пары её ответ (`chat_quick.py`).
        if not quick:
            await _answered_mark(int(profile['id']), to_uid, answered_upto)

    return result


async def send_message_forget(profile_id: int, to_uid: str, text: str,
                              at, window_sec: int = 300) -> int:
    """Убирает из переписки реплику, которую собеседник так и не прочитал.

    Args:
        profile_id: анкета.
        to_uid: собеседник на сайте.
        text: текст реплики — он и опознаёт строку.
        at: когда она была отправлена.
        window_sec: допуск по времени вокруг `at`, секунды.

    Returns:
        int: сколько строк убрано (обычно ноль или одна).

    ⚠⚠⚠ **Это уборка за истекшим приглашением.** Текст лежал у собеседника в
    списке запросов, сайт стёр запрос по своему сроку — значит реплики он не
    видел, и в окне диалога ей не место: оператор читает её как сказанную и
    строит на ней следующий ход.

    ⚠⚠ Условий три, и каждое нужно: пара, **текст** и окно времени вокруг
    отправки. По одной паре снесло бы разговор; без времени — ту же фразу,
    сказанную неделю назад и прочитанную; без текста — чужую реплику той же
    минуты.

    ⚠ С правилом «не писать недоставленное» (выше) это не спор, а страховка:
    записанное прежним кодом надо убрать, и делает это круг, а не человек
    руками.
    """
    if not int(profile_id or 0) or not str(text or '').strip() or not at:
        return 0

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'DELETE FROM message'
                ' WHERE profile_id = %s AND sender_uid = %s'
                "   AND direction = 'out' AND text = %s"
                '   AND created_at BETWEEN %s - INTERVAL %s SECOND'
                '                      AND %s + INTERVAL %s SECOND',
                (int(profile_id), str(to_uid)[:32], str(text)[:2000],
                 at, int(window_sec), at, int(window_sec)))
            gone = int(db.rowcount or 0)
            await db.connection.commit()
    except Exception as e:
        logger_info(f'[dating] непрочитанная реплика не убралась: {e}')

        return 0

    return gone


async def send_message_remember(profile_id: int, to_uid: str, text: str,
                                message_uid: str,
                                source: str = 'socket',
                                by_agent: bool = False,
                                media: list | None = None) -> None:
    """Кладёт отправленное в переписку — иначе в диалоге видна только их половина.

    ⚠⚠ Дверь **публичная**, потому что зовущих двое: сама отправка и круг
    инициативы — он записывает реплику, ушедшую приглашением, в тот момент,
    когда собеседник его принял. Своя вставка у круга разошлась бы с этой
    первой же правкой колонок, молча.

    `source` — каким путём ушло (`DatingSendWay.source`). ⚠ Не украшение: у Ladadate
    сокета нет вовсе, и запись со `socket` заставила бы искать поломку там, где её
    нет. Это уже случалось дважды — сперва со сценарием, потом с HTTP-ручкой, — и
    оба раза столбец приходилось учить новому значению, а не подгонять под старое.

    `by_agent` — реплику сочинил агент (ответ, инициатива, инвайт), а не человек
    кнопкой «Отправить». ⚠ По `source` этого не различить: кнопка оператора шлёт
    той же дорогой. Окно разговора метит такую реплику значком агента — анкету
    ведут параллельно человек и агент, и по ленте должно быть видно, кто сказал.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'INSERT IGNORE INTO message '
                '(profile_id, sender_uid, sender_name, text, message_uid, direction,'
                ' is_answered, source, by_agent, media) '
                "VALUES (%s, %s, %s, %s, %s, 'out', 1, %s, %s, %s)",
                (profile_id, str(to_uid)[:32], '', str(text)[:2000], str(message_uid)[:64],
                 str(source), 1 if by_agent else 0,
                 json.dumps(media) if media else None))
            await db.connection.commit()
    except Exception as e:
        logger_info(f'[dating] отправленное не записалось: {e}')


def _media_about(media, photo: dict | None) -> list:
    """Снимки реплики с описанием из галереи (`photo['about']`).

    ⚠ Наш снимок уже описан у файла (`gallery_file.description`): подпись в
    окне и строка агенту берут его отсюда, и зрение второй раз не зовётся
    (`message_vision.py`).
    """
    about = str((photo or {}).get('about') or '').strip()
    items = [dict(x) for x in (media or []) if isinstance(x, dict)]

    return [{**x, 'about': about} for x in items] if about else items


async def _her_side_newer(profile_id: int, to_uid: str, since) -> list[dict]:
    """Реплики её стороны из панели сайта новее повода — их написал живой человек.

    Returns:
        Строки `{text, uid, when}` — форма та же, что у сокета панели
        (`theirs`), и `uid` **без** приставки `panel:`: вызывающий докладывает их
        соседу ключом импорта сам (`chat_history_her_line`). Пусто — никто не
        ответил. Не бросает: сбой базы не должен топить ответ.

    ⚠ Отражения **наших** реплик не в счёт — их прячет общее правило близнецов
    (`message_twin_skip`); инвайт в переписку не пишется, и его отражение
    отсекается по окну отправки, как у `chat_history_said_before`.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT m.text, m.message_uid, m.created_at'
                '  FROM message m'
                ' WHERE m.profile_id = %s AND m.sender_uid = %s'
                "   AND m.source = 'panel' AND m.direction = 'out'"
                '   AND m.by_agent = 0 AND m.created_at > %s'
                '   AND NOT EXISTS (SELECT 1 FROM invite i'
                '                    WHERE i.profile_id = m.profile_id'
                '                      AND i.uid = m.sender_uid'
                '                      AND i.sent_at BETWEEN'
                '                          m.created_at - INTERVAL 15 MINUTE'
                '                          AND m.created_at + INTERVAL 15 MINUTE)'
                + message_twin_skip('m') +
                ' ORDER BY m.created_at LIMIT 5',
                (int(profile_id), str(to_uid), since))
            rows = await db.fetchall() or []
    except Exception as e:
        logger_info(f'[dating] анкета #{profile_id} → {to_uid}: '
                    f'проверка ответа её стороны не прошла: {e}')
        return []

    return [{'text': str(row['text'] or ''),
             'uid': str(row['message_uid'] or '').removeprefix(CHAT_PANEL_PREFIX),
             'when': str(row['created_at'])} for row in rows]


async def _answered_mark(profile_id: int, to_uid: str, upto: int = 0) -> None:
    """Помечает входящие этого собеседника отвеченными: мы только что ответили.

    Args:
        upto: номер его реплики, на которую отвечали (повод круга ответов). Ноль —
            закрыть все его входящие (кнопка оператора, инвайт, инициатива).

    ⚠⚠⚠ **Закрываем только то, что агент видел** (владелец 09.12.2026: пропускать
    реплики нельзя). Ответ сочиняется десятки секунд, и реплика, пришедшая за это
    время, ответом не охвачена: анкета 57 ↔ 283331, «Do you have any toys?»
    легло в 15:15:26, ответ на прошлую реплику ушёл в 15:15:37 — и метка без
    границы закрыла вопрос навсегда. С границей закрывается повод (по номеру) и
    всё строго старше его по времени сайта — старая история, привезённая позже; пришедшее позже остаётся открытым, и круг ответов
    поднимает его сам (`answer._late_lift`).
    """
    try:
        async with mysql_get_db_async() as db:
            if int(upto or 0):
                await db.execute('SELECT created_at FROM message WHERE id = %s',
                                 (int(upto),))
                row = await db.fetchone()
                at = (row or {}).get('created_at')
                await db.execute(
                    'UPDATE message SET is_answered = 1 '
                    " WHERE profile_id = %s AND sender_uid = %s AND direction = 'in'"
                    '   AND is_answered = 0 AND (id <= %s OR created_at < %s)',
                    (profile_id, str(to_uid)[:32], int(upto), at))
            else:
                await db.execute(
                    'UPDATE message SET is_answered = 1 '
                    " WHERE profile_id = %s AND sender_uid = %s AND direction = 'in' AND is_answered = 0",
                    (profile_id, str(to_uid)[:32]))
            await db.connection.commit()
    except Exception as e:
        logger_info(f'[dating] пометка «отвечено» не проставилась: {e}')


async def _note_send(profile: dict, send: dict, way: DatingSendWay, to_uid: str, text: str, got: dict, started: float) -> None:
    """Строка журнала об отправке реплики — любым путём.

    ⚠ **Одна строка на одну отправку, включая неудачную.** Журнал отвечает на
    вопрос «сколько раз мы постучались к сайту», и отказ — такой же стук, как
    удача. Неотправленное сообщение в переписку не ложится (`result['ok']`), и
    без этой строки его след пропадал бы совсем.

    ⚠ **Текста реплики здесь нет, только длина.** Журнал читают в консоли и
    копируют в переписку; сам разговор живёт в `message`, и второй его копии в
    таблице на 52 тысячи строк в сутки не нужно. Длина же отвечает на живой
    вопрос «не обрезал ли сайт сообщение».

    ⚠ `ok` берётся из разбора ответа, **а не из кода HTTP**: у LadaDate признак
    удачи это поле `IsSuccess` в теле, и `200` с отказом внутри — обычное дело.
    """
    from src.dating.request import (REQUEST_SEND, request_ms, request_write)

    await request_write(
        door=REQUEST_SEND, profile_id=int(profile.get('id') or 0),
        site_id=int(profile.get('site_id') or 0), method=way.method,
        path=f'{way.where(profile, send)} → {to_uid} ({len(str(text or ""))} зн.)',
        status=int(got.get('status') or 0), ok=bool(got.get('ok')),
        error=str(got.get('error') or ''), ms=request_ms(started),
        proxy_ip=str(profile.get('proxy_ip') or ''),
        body=str(got.get('response') or ''))


def _said_skeleton(text: str) -> str:
    """Суть реплики для сверки: только буквы и цифры, без регистра.

    ⚠ Не точный текст: агент возвращает тот же ответ с другим апострофом
    (`i’d` против `i'd`), пробелом или знаком в конце — для собеседника это одно
    сообщение, а точное сравнение его пропускало (Diana → Henry, 02.12.2026).
    """
    return re.sub(r'[\W_]+', '', str(text or '').casefold())


def _said_words(text: str) -> list[str]:
    """Слова реплики без регистра и знаков: `i’d` и `i'd` — одно слово `id`."""
    return [w for w in (re.sub(r'[\W_]+', '', part)
                        for part in str(text or '').casefold().split()) if w]


def _said_formula(text: str, before: str) -> bool:
    """Делят ли две реплики «формулу» — `SAID_FORMULA_WORDS` слов подряд."""
    n = SAID_FORMULA_WORDS
    mine = _said_words(text)
    if len(mine) < n:
        return False

    grams = {tuple(mine[i:i + n]) for i in range(len(mine) - n + 1)}
    theirs = _said_words(before)

    return any(tuple(theirs[i:i + n]) in grams for i in range(len(theirs) - n + 1))


async def _said_already(profile_id: int, to_uid: str, text: str,
                        site_id: int = 0) -> str:
    """Эта реплика (или её формула) уже уходила недавно — и слать её снова нельзя.

    Returns:
        str: `'exact'` — дубль по сути, не уходит никогда; `'near'` — почти
        повтор (общая формула); `''` — можно. Сбой базы даёт `''`: молча не
        отправить хуже, чем отправить второй раз.

    Правило (владелец 03.12.2026: «дубликаты мы не должны отправлять»):
    * сверяется **суть** (`_said_skeleton`), а не буквы;
    * реплика длиннее `SAID_ALREADY_SHORT` — с последними
      `SAID_ALREADY_LOOKBACK` нашими этой паре за сутки, кто бы ни говорил между;
    * короткая — только с последней репликой диалога, если та наша: «haha» за
      вечер дважды законно, подряд — нет;
    * реплика из одних знаков («:)», эмодзи) — точным текстом с последней;
    * ⚠⚠ **формула** (`_said_formula`) — с теми же репликами пары **и** с
      репликами всех анкет сайта этому же человеку за сутки.

    ⚠ **Порядок по времени, а не по `id`.** Импорт переписки из панели агентства
    кладёт историю за неделю сегодня, то есть с наибольшими `id`.

    ⚠ **Быстрая строка здесь не считается** (`source <> 'quick'`): она — не
    сказанное слово разговора, а жест вежливости в паузе.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute('SELECT text, direction FROM message '
                             ' WHERE profile_id = %s AND sender_uid = %s '
                             "   AND source <> 'quick' "
                             ' ORDER BY created_at DESC, id DESC LIMIT 1',
                             (profile_id, str(to_uid)[:32]))
            last = await db.fetchone()
            await db.execute('SELECT text FROM message '
                             ' WHERE profile_id = %s AND sender_uid = %s '
                             "   AND direction = 'out' AND source <> 'quick' "
                             '   AND created_at >= NOW() - INTERVAL %s SECOND '
                             ' ORDER BY created_at DESC, id DESC LIMIT %s',
                             (profile_id, str(to_uid)[:32],
                              SAID_ALREADY_WINDOW_SEC, SAID_ALREADY_LOOKBACK))
            ours = list(await db.fetchall() or [])
            others = []
            if int(site_id or 0):
                await db.execute('SELECT m.text FROM message m '
                                 '  JOIN profile p ON p.id = m.profile_id '
                                 ' WHERE p.site_id = %s AND m.sender_uid = %s '
                                 '   AND m.profile_id <> %s '
                                 "   AND m.direction = 'out' AND m.source <> 'quick' "
                                 '   AND m.created_at >= NOW() - INTERVAL %s SECOND '
                                 ' ORDER BY m.created_at DESC LIMIT %s',
                                 (int(site_id), str(to_uid)[:32], profile_id,
                                  SAID_ALREADY_WINDOW_SEC, SAID_FORMULA_ACROSS))
                others = list(await db.fetchall() or [])
    except Exception as e:
        logger_info(f'[dating] последние реплики не прочитались: {e}')

        return ''

    mine = _said_skeleton(text)
    if len(mine) >= SAID_ALREADY_SHORT:
        if any(_said_skeleton(row.get('text')) == mine for row in ours):
            return 'exact'
    elif last and str(last.get('direction')) == 'out':
        if not mine:
            if str(last.get('text') or '').strip().casefold() \
                    == str(text or '').strip().casefold():
                return 'exact'
        elif _said_skeleton(last.get('text')) == mine:
            return 'exact'

    if any(_said_formula(text, row.get('text')) for row in ours + others):
        return 'near'

    return ''
