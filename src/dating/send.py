"""Отправка сообщения в чат — тем же путём, каким его шлёт страница сайта.

Отдельным модулем, а не внутри проверки: отправку зовут и из проверки, и из
цепочек ответов, и правило у неё одно — писать по настройке сайта
(`browser_site.presence.send`), а не по зашитому в код адресу.

**Транспорт задаётся настройкой.** У одних сайтов чат живёт вебсокетом: страница
шлёт кадр в то же соединение, откуда читает входящие, и HTTP-ручки отправки у
сайта нет вовсе. Другие шлют обычным POST. Третьи не дают ни того ни другого — там
отправляет **сценарий у соседа**, живым браузером, как это сделал бы человек.
Отсюда три пути: `transport: "ws"`, `"http"` и `"scenario"`.

⚠ **Сценарий — самый дорогой из трёх и выбирается не от хорошей жизни.** Он стоит
десятков секунд и занимает вкладку в общем пуле соседа, тогда как кадр в сокет
уходит за миллисекунды. Но у Ladadate отправка живёт внутри страницы
(`onclick="SendMessage()"`), своей ручки нет, а сокет чата поднимается скриптом —
и повторить это HTTP-запросом не выходит. Браузер там единственный способ.

Отказ сайта («нет средств», «нужно приглашение») ошибкой **не считается**:
механика цела, просто действие платное. Отличить одно от другого умеет только
вызывающий, поэтому здесь возвращается причина, а решение — на нём.

**Как выглядят кадры и что считать доставкой — знает драйвер сайта**
(`src/dating/site/`). Здесь остаётся порядок разговора: дождаться приветствия,
открыть диалог, послать, дождаться ответа. Порядок один на все сайты, а имена
методов и форма кадра — свои у каждого.
"""

import re
import asyncio
import json
import secrets
import time

import httpx
import websockets

from http_.http_pool import http_pool_transport
from http_.http_proxy import http_proxy_ws_url
from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.chat_panel import CHAT_PANEL_PREFIX
from src.dating.message_twin import message_twin_skip
from src.dating.online import online_check, online_wrote_recently
from src.dating.ready import password_pick
from src.dating.scenario import scenario_run
from src.dating.scenario_field import scenario_field
from src.dating.site_setting import site_setting
from src.rhapsody.rhapsody_api import (RhapsodyError, rhapsody_api_scenario_find,
                                       rhapsody_api_site_variable)

from src.dating.gallery import (GALLERY_PREVIEW_SRC_W, GALLERY_PREVIEW_THUMB_W,
                                gallery_img_url)
from src.dating.presence import DATING_PRESENCE_TIMEOUT, DATING_PRESENCE_UA
from src.dating.proxy import proxy_url
from src.dating.send_connection import send_connection_run
from src.dating.send_panel_socket import send_panel_socket_run
from src.dating.site.site_base import site_base_encode, site_base_render
from src.dating.site.site_registry import site_registry_chat

# Сколько ждать ответного кадра после отправки. Сайт отвечает за доли секунды,
# а молчание — обычное дело: подтверждения шлют не все.
SEND_ACK_SEC = 6.0

# Сколько ждать приветствия. Оно приходит за доли секунды; дольше ждать значит,
# что соединение не поднялось.
SEND_HELLO_SEC = 15.0

# Пауза между кадрами прелюдии: страница шлёт их не залпом, и сервер успевает
# обработать каждый.
SEND_BEFORE_PAUSE = 0.4


# Имя сценария отправки у соседа. По имени, а не по номеру: номера у разных
# установок свои, а имя — то же правило, что у прочих сценариев.
SEND_SCENARIO = 'чат: отправить сообщение'

# Переменные сайта у соседа, из которых собирается прогон.
#
# ⚠ Они **у него**, а не у нас, и это осознанно: это свойства самого сайта (как
# выглядит его чат, где страница входа), а не нашей работы с ним. Своя копия
# разошлась бы с оригиналом в день, когда сайт переверстает адреса.
SEND_CHAT_URL_VAR = 'chat_companion_url_pattern'
SEND_LOGIN_URL_VAR = 'login_url'

# Метка номера собеседника в шаблоне адреса: `https://site/chat#{ID}`.
SEND_UID_MARK = '{ID}'

# Настройка сайта с общим паролем анкет — та же, что у списков собеседников.
SEND_PASSWORD_SETTING = 'api_password'

# Наша настройка сайта, которой выбирают транспорт. Ключ — в `SITE_KNOWN`.
SEND_TRANSPORT_SETTING = 'send_transport'

# Транспорт → что записать в `message.source`.
#
# ⚠ **Не украшение, а первый вопрос разбора**: сообщение не дошло — смотрят, чем
# его отправляли. Сокет молчит иначе, чем отказывает ручка, а сценарий падает на
# шаге вёрстки: три разных места, куда идти смотреть.
#
# Раньше здесь стояло `'scenario' if transport == 'scenario' else 'socket'`, и это
# было верно, пока HTTP-путь никем не был настроен. С переводом LadaDate на
# `/chat-send` каждое исходящее стало писаться как `socket` — у сайта, у которого
# сокета нет вовсе, то есть ровно та путаница, от которой столбец и заводился.
#
# ⚠ `connection` пишется как `socket`, и это не небрежность: кадры там те же, что
# у вебсокета, и чинить такую отправку идут туда же, куда с сокетом
# (`send_connection.py`). Своё слово в столбце обещало бы третье место.
SEND_SOURCE = {'scenario': 'scenario', 'http': 'http', 'ws': 'socket',
               'connection': 'socket', 'panel_socket': 'socket'}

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
        return _fail('у сайта не настроена отправка: ни `presence.send` у соседа, '
                     'ни «Чем отправляем сообщения» на странице «Сайты»')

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
    if since and transport != 'panel_socket':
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
    if photo and transport != 'panel_socket' \
            and not (transport == 'http' and str(send.get('photo_path') or '').strip()):
        return {'ok': False, 'error': 'этот путь отправки снимков не умеет',
                'offline': False, 'response': '', 'message_uid': '', 'no_media': True}

    if transport == 'scenario':
        result = await _send_scenario(profile, to_uid, text, message_uid)
    elif transport == 'ws':
        result = await _send_ws(profile, site, to_uid, text, message_uid)
    elif transport == 'connection':
        # ⚠ Cookie здесь берёт **сам транспорт**, а не `_cookies` рядом: чат
        # живёт на поддомене (`chat.сайт`), а та отбирает по домену из
        # `presence.base` простым вхождением — поддомен ей не подходит, и
        # отправка получила бы пустую сессию при живом входе.
        result = await send_connection_run(profile, presence, send, to_uid, text,
                                           message_uid, await proxy_url(profile),
                                           may_invite)
    elif transport == 'panel_socket':
        # Сокет чата панели агентства — у сайта без кабинета девушки (Luxee).
        result = await send_panel_socket_run(profile, presence, to_uid, text,
                                             message_uid, since, photo)
    else:
        result = await _send_http(profile, presence, send, to_uid, text, message_uid, photo)

    await _note_send(profile, presence, send, transport, to_uid, text, result, started)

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
                QUICK_SOURCE if quick else SEND_SOURCE.get(transport, 'socket'),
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

    `source` — каким путём ушло (`SEND_SOURCE`). ⚠ Не украшение: у Ladadate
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


def _fail(error: str) -> dict:
    return {'ok': False, 'error': error, 'offline': False,
            'response': '', 'message_uid': ''}


async def _note_send(profile: dict, presence: dict, send: dict, transport: str,
                     to_uid: str, text: str, got: dict, started: float) -> None:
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

    if transport == 'ws':
        # Адрес сокета без параметров: в строке у некоторых сайтов едет токен
        # сессии, а журнал читают глазами и копируют в переписку.
        where = str(profile.get('ws_url') or '').split('?')[0]
        method = 'WS'
    elif transport == 'scenario':
        where = 'сценарий у соседа'
        method = 'RUN'
    elif transport == 'panel_socket':
        where = 'сокет чата панели'
        method = 'WS'
    else:
        where = str(send.get('path') or '')
        method = 'POST'

    await request_write(
        door=REQUEST_SEND, profile_id=int(profile.get('id') or 0),
        site_id=int(profile.get('site_id') or 0), method=method,
        path=f'{where} → {to_uid} ({len(str(text or ""))} зн.)',
        status=int(got.get('status') or 0), ok=bool(got.get('ok')),
        error=str(got.get('error') or ''), ms=request_ms(started),
        proxy_ip=str(profile.get('proxy_ip') or ''),
        body=str(got.get('response') or ''))


async def _send_scenario(profile: dict, to_uid: str, text: str, message_uid: str) -> dict:
    """Отправка сценарием у соседа: живой браузер входит под анкетой и пишет в чат.

    Дороже прочих путей — десятки секунд и вкладка в общем пуле, — но там, где
    отправка живёт внутри страницы, другого способа нет.

    ⚠ **Адрес чата собирается здесь, а не в сценарии.** Шаблон лежит переменной
    сайта у соседа (`chat_companion_url_pattern`, например
    `https://ladadate.com/chat#{ID}`), и подставить в него номер сценарий не может:
    подстановки у соседа только двойными скобками, одинарные `{ID}` он не трогает.

    Пароль уходит **секретом**: в журнал прогонов он не попадёт, там останется
    `{{girl_password}}`. Логин анкеты — обычной подстановкой: он и так виден в
    панели.
    """
    site_id = int(profile.get('site_id') or 0)
    if not site_id:
        return _fail('у анкеты нет сайта')

    pattern = await rhapsody_api_site_variable(site_id, SEND_CHAT_URL_VAR)
    if not pattern or SEND_UID_MARK not in pattern:
        return _fail(f'у сайта нет переменной «{SEND_CHAT_URL_VAR}» '
                     f'с меткой {SEND_UID_MARK}')

    login_url = await rhapsody_api_site_variable(site_id, SEND_LOGIN_URL_VAR)
    if not login_url:
        return _fail(f'у сайта нет переменной «{SEND_LOGIN_URL_VAR}»')

    # Откуда пароль — решает сама анкета (`password_source`). ⚠ Правило одно на
    # всех путях: `password_pick`. Две копии выбора разошлись бы в день,
    # когда правило поменяют, и половина системы ходила бы под другим паролем.
    password = password_pick(
        profile, str(await site_setting(site_id, SEND_PASSWORD_SETTING)))
    if not password:
        return _fail('нечем войти на сайт: пароль не задан — проверьте блок «Пароль» '
                     'у анкеты')

    try:
        scenario = await rhapsody_api_scenario_find(site_id, SEND_SCENARIO)
    except RhapsodyError as e:
        return _fail(str(e))

    if not scenario:
        return _fail(f'у сайта нет сценария «{SEND_SCENARIO}» — '
                     f'заведите его в RhapsodyAi на вкладке «Сценарии»')

    try:
        run = await scenario_run(
            scenario, site_id, int(profile['id']), '',
            {'login_url': login_url,
             'profile_login': str(profile.get('login') or ''),
             'chat_url': pattern.replace(SEND_UID_MARK, str(to_uid)),
             'message': text},
            {'girl_password': password},
            keep_session=False,
            proxy_id=int(profile.get('proxy_id') or 0))
    except RhapsodyError as e:
        return _fail(str(e))

    if str(run.get('status')) == 'error':
        # ⚠ Сценарий падает и тогда, когда сообщение **не появилось в ленте** —
        # сайт принимает нажатие, но реплики нет. Считаем это неудачей: показать
        # в панели то, чего у собеседника нет, хуже, чем сказать «не ушло».
        return _fail(f"сценарий встал на шаге {run.get('step_no')}: {run.get('error')}")

    return {'ok': True, 'error': '', 'offline': False,
            'response': str(scenario_field(run.get('extract'), 'sent') or ''),
            'message_uid': message_uid}


async def _send_ws(profile: dict, site, to_uid: str, text: str, message_uid: str) -> dict:
    """Кадр в чат-сокет — так шлёт сама страница сайта.

    Порядок разговора здесь, форма кадров — у драйвера сайта (`site`).

    ⚠ **В журнал запросов пишется весь разговор целиком, одной строкой.** Сокет —
    не запрос: открылся, поздоровался, отдал кадр, дождался подтверждения. Строка
    на каждый кадр отвечала бы на вопрос, которого никто не задаёт, а строка на
    отправку отвечает на тот, который задают всегда: ушло ли сообщение и за
    сколько.
    """
    # ⚠⚠ **Наружу не пошли — строки в журнале нет.** Адрес сокета не снят: до
    # сайта мы не дотянулись ни разу, и запись об этом означала бы, что журнал
    # запросов врёт о походе, которого не было. Такую беду показывает журнал
    # анкеты — она про неё, а не про сайт.
    url = str(profile.get('ws_url') or '').strip()
    if not url:
        return _fail('адрес чат-сокета не снят: сначала «Залогиниться»')

    started = time.monotonic()
    got = await _send_ws_run(profile, site, to_uid, text, message_uid)

    return got


async def _send_ws_run(profile: dict, site, to_uid: str, text: str,
                       message_uid: str) -> dict:
    """Сам разговор по сокету. Вынесен, чтобы исход писался в журнал одним местом.

    Адрес сокета проверен вызывающим: без него сюда не заходят вовсе.
    """
    url = str(profile.get('ws_url') or '').strip()
    frame = site.send_frame(to_uid, text, message_uid)

    try:
        # ⚠ **Сокет идёт тем же выходом, что и вход.** Сайт считает учётки по
        # внешнему адресу, и сокет с другого IP для него — вторая учётка на ту же
        # анкету. `proxy=None` (выхода нет) значит прямой выход: разбираться, можно
        # ли так, — дело вызывающего, здесь мы лишь не подменяем адрес молча.
        async with websockets.connect(url, open_timeout=DATING_PRESENCE_TIMEOUT,
                                      proxy=http_proxy_ws_url(await proxy_url(profile)) or None,
                                      subprotocols=[site.subprotocol()]) as socket:
            # Сначала дожидаемся приветствия сервера. До него он присланное молча
            # игнорирует — без ошибки, без отказа, просто в никуда. Именно так
            # уходили все наши сообщения: сайт принимал кадр, показывал его в
            # переписке отправителя, а адресату не доставлял ничего.
            if not await _hello_wait(socket, site):
                return _fail('чат не поздоровался: сообщение слать некуда')

            await _open_dialog(socket, to_uid, site)
            await socket.send(json.dumps(frame, ensure_ascii=False))
            answer = await _ack_wait(socket, site, message_uid)
    except Exception as e:
        return _fail(f'{type(e).__name__}: {e}')

    # Что означает ответ — решает драйвер: у каждого сайта свои метки отказа,
    # свой признак «нет в чате» и своё подтверждение доставки.
    read = site.ack_read(answer, message_uid)

    return {**read, 'response': answer, 'message_uid': message_uid}


async def _send_http(profile: dict, presence: dict, send: dict, to_uid: str, text: str,
                     message_uid: str, photo: dict | None = None) -> dict:
    """Обычный POST — путь сайтов, у которых отправка живёт в HTTP-ручке.

    Снимок (`photo`) умеет этот путь, когда у сайта задан `presence.send.photo_path`:
    текст уходит первым, затем снимок — отдельным multipart-POST-ом на `photo_path`,
    под той же сессией и через тот же выход (`_send_http_photo`). ⚠ Отказ снимка
    **не** отменяет реплику: текст уже принят, а причина снимка лежит в результате
    (`photo_error`) — вызывающий закрывает с ней намерение, не пересылая текст.
    """
    if not send.get('path'):
        return _fail('у сайта не задан адрес отправки (presence.send.path)')

    cookies = _cookies(profile, presence)
    if not cookies:
        return _fail('вход не выполнен')

    # ⚠ **Текст кодируем до подстановки.** `site_base_render` — простая замена
    # метки: пробел, `&` или `=` в сообщении порвали бы тело `id={{to}}&body={{text}}`,
    # и оно ушло бы обрезанным по первому пробелу. Как кодировать, знает сайт
    # (`presence.send.encode`) — у LadaDate это двойное кодирование, потому что
    # страница шлёт `escape(mes)` внутри form-urlencode (`site_base_encode`).
    body = site_base_render(str(send.get('body') or ''), to_uid,
                            site_base_encode(text, str(send.get('encode') or '')),
                            message_uid)

    try:
        # Клиент разовый — куки на анкету, — а соединение из общего транспорта
        # (`http_pool.py`): отправка идёт по каждой анкете, и заводить TLS
        # на каждое письмо незачем. Не закрываем: ушёл бы и общий пул.
        # ⚠ `Content-Type` задаёт **запрос**, а не клиент: у снимка тело —
        # multipart, и заголовок-умолчание клиента подменило бы его тип.
        client = httpx.AsyncClient(timeout=DATING_PRESENCE_TIMEOUT, cookies=cookies,
                                   follow_redirects=True,
                                   headers={'User-Agent': DATING_PRESENCE_UA,
                                            **(presence.get('headers') or {})},
                                   # Выход анкеты, а не общий: отправка идёт под
                                   # той же учёткой, что и вход (`proxy.py`).
                                   transport=http_pool_transport(await proxy_url(profile)))
        response = await client.post(str(presence.get('base', '')).rstrip('/') + send['path'],
                                     content=body,
                                     headers={'Content-Type': str(send.get('content_type')
                                                                  or 'application/x-www-form-urlencoded')})
    except Exception as e:
        return _fail(f'{type(e).__name__}: {e}')

    answer = response.text[:500]
    # Признак удачи задаёт сайт: у одних это поле в JSON, у других код ответа.
    mark = str(send.get('ok_mark') or '').strip()
    ok = response.status_code == 200 and (mark in answer if mark else True)

    # `offline` здесь всегда `False`: «нет в чате» — понятие живого сокета, а по
    # HTTP такого ответа не бывает. Ключ всё равно на месте — форма ответа у всех
    # путей отправки одна, и читателю не надо помнить, каким она пришла.
    # `status` — для журнала запросов: по коду отличают «сайт лёг» от «сайт
    # ответил отказом», и без него во вкладке «Запросы» стоял бы ноль.
    result = {'ok': ok, 'offline': False, 'response': answer, 'message_uid': message_uid,
              'status': response.status_code,
              'error': '' if ok else f'сайт ответил {response.status_code}: {answer[:200]}'}

    # ⚠⚠ **Снимок — вторая просьба, а не условие первой.** Текст уже принят:
    # непринявшийся снимок не отменяет реплику и не шлёт её заново — причина
    # снимка ложится в `photo_error`, и вызывающий закрывает с ней намерение
    # подарка. Без `photo_path` снимок молча опускается — путь так и работал до
    # появления снимков в чате.
    if ok and photo and str(send.get('photo_path') or '').strip():
        paid = await _photo_paid(profile, photo)
        why = await _send_http_photo(client,
                                     str(presence.get('base', '')).rstrip('/')
                                     + str(send['photo_path']),
                                     profile, to_uid, photo, paid)
        if not why:
            # Сайт адреса снимка не возвращает — адрес превью наш: прокси панели
            # для файла галереи (`gallery_img_url`), окно рисует снимок так же,
            # как у Luxee. Подпись кладёт поверх `_media_about` из описания файла.
            # ⚠ `paid` — **как ушло** (владелец 18.12.2026): окно метит снимок
            # «платно»/«бесплатно», по превью этого не понять. Нет ключа —
            # неизвестно (старые строки, Luxee): метки нет.
            result['media'] = [{**x, 'paid': paid}
                               for x in _http_photo_media(profile, photo)]
        else:
            result['photo_error'] = why

    return result


def _http_photo_media(profile: dict, photo: dict) -> list:
    """Элемент `media` принятого http-снимка — превью через прокси панели.

    Сайт адреса снимка не возвращает, поэтому адрес превью наш: прокси
    галереи (`/api/dating/gallery/<анкета>/img/<файл>`) сверяет, что файл
    принадлежит этой анкете, и тянет байты с Диска. `thumb` — маленький, плитку
    диалога; `src` — большой, ссылку «полный размер» (обе ширины из закрытого
    набора прокси). Снимка файла галереи нет — элемент остаётся голым: подпись
    всё равно кладёт `_media_about`, превью тогда не обещаем.
    """
    file = (photo or {}).get('file') or {}
    file_id = str(file.get('file_id') or '').strip()
    profile_id = int((profile or {}).get('id') or 0)

    if not (profile_id and file_id):
        return [{}]

    return [{'thumb': gallery_img_url(profile_id, file_id, GALLERY_PREVIEW_THUMB_W),
             'src': gallery_img_url(profile_id, file_id, GALLERY_PREVIEW_SRC_W)}]


async def _photo_paid(profile: dict, photo: dict) -> bool:
    """Платным ли уйдёт снимок: решение вызывающего (`photo['paid']`), иначе
    настройка сайта `chat_photo_paid`; умолчание — бесплатно.

    ⚠ Интимное фото уходит **платным** всегда (`photo_intim.py`, владелец
    15.12.2026), подарок — по настройке сайта.
    """
    if (photo or {}).get('paid') is not None:
        return bool(photo.get('paid'))

    return str(await site_setting(int(profile.get('site_id') or 0),
                                  'chat_photo_paid')).strip() == '1'


async def _send_http_photo(client: httpx.AsyncClient, url: str, profile: dict,
                           to_uid: str, photo: dict, paid: bool) -> str:
    """Снимок к реплике HTTP-ручкой — multipart, слово в слово как со страницы.

    Поля — с живой страницы LadaDate (`chat-app.js`, POST `/chat-photo`): `id` —
    кому, `uid` — ключ загрузки (свежий на каждый снимок), `isPaid` — платная ли
    отправка (`paid` — решил `_photo_paid`), `file` —
    сам файл (страница зовёт его `photo.jpg`, до 10 МБ, сайт сам режет до 1280px).

    Returns:
        str: пусто — снимок принят (`IsSuccess`); иначе причина словами — она
        уезжает в `photo_error` результата отправки.
    """
    try:
        response = await client.post(url,
                                     data={'id': str(to_uid),
                                           'uid': secrets.token_hex(16),
                                           'isPaid': 'true' if paid else 'false'},
                                     files={'file': ('photo.jpg', photo.get('raw') or b'',
                                                     'image/jpeg')},
                                     headers={'X-Requested-With': 'XMLHttpRequest',
                                              'Accept': 'application/json'})
    except Exception as e:
        return f'{type(e).__name__}: {e}'

    try:
        got = json.loads(response.text or '{}')
    except ValueError:
        got = {}
    if response.status_code == 200 and isinstance(got, dict) and got.get('IsSuccess'):
        return ''

    why = str((got or {}).get('Message') or '').strip() if isinstance(got, dict) else ''
    return why or f'сайт ответил {response.status_code} на снимок'


async def _open_dialog(socket, to_uid: str, site) -> None:
    """Повторяет то, что страница делает перед отправкой.

    Снято с живых страниц: сайт может принять кадр сообщения и не доставить его
    никому, если перед этим не открыть диалог. Какими кадрами это делается и куда
    в каждом кладётся номер собеседника — знает драйвер сайта.

    Пауза между кадрами здесь, а не у драйвера: она про то, как мы себя ведём —
    страница шлёт их не залпом, и сервер успевает обработать каждый.
    """
    for frame in site.prelude_frames(to_uid):
        try:
            await socket.send(json.dumps(frame))
            await asyncio.sleep(SEND_BEFORE_PAUSE)
        except Exception as e:
            logger_info(f"[dating] подготовка «{frame.get('method')}» не ушла: {e}")
            return


async def _hello_wait(socket, site) -> bool:
    """Ждёт приветствие сервера — до него отправлять бесполезно.

    Сервер здоровается и только после этого начинает слушать клиента; ровно так
    же ведёт себя страница сайта. Чем именно он здоровается, знает драйвер.
    """
    deadline = time.monotonic() + SEND_HELLO_SEC

    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(socket.recv(), timeout=deadline - time.monotonic())
        except Exception:
            return False

        if site.is_hello(raw):
            return True

    return False


async def _ack_wait(socket, site, message_uid: str) -> str:
    """Ждёт ответный кадр про наше сообщение. Молчание — не ошибка.

    Кадры чата идут потоком: входящие сообщения, статусы камер, пинги. Наш —
    тот, где встретился номер отправленного сообщения либо имя метода ответа,
    если сайт его называет. Всё остальное пропускаем, а не считаем ответом.
    """
    method = site.ack_method()
    mark = site.ack_ok_mark()
    deadline = time.monotonic() + SEND_ACK_SEC
    seen = []

    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(socket.recv(), timeout=deadline - time.monotonic())
        except asyncio.TimeoutError:
            break
        except Exception:
            break

        answer = raw if isinstance(raw, str) else str(raw)
        if message_uid not in answer and not (method and f'"{method}"' in answer):
            continue

        seen.append(answer[:300])
        # На принятое сообщение сервер отвечает двумя кадрами: сначала эхо
        # клиенту, потом собственное подтверждение. Ждём именно второе — на
        # первом останавливаться значит принять эхо за доставку.
        if mark in answer:
            break

    return ' | '.join(seen)


def _cookies(profile: dict, presence: dict) -> dict:
    state = profile.get('storage_state')
    if isinstance(state, str):
        try:
            state = json.loads(state or '{}')
        except Exception:
            return {}
    host = str(presence.get('base', '')).split('//')[-1].split('/')[0].replace('www.', '')

    return {str(c['name']): str(c['value']) for c in (state or {}).get('cookies', [])
            if host in str(c.get('domain') or '')}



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
