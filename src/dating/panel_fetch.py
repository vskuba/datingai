"""Страницы админ-панели по удерживаемой сессии: HTTP вместо браузера.

Панель агентства отдаёт свои таблицы **готовой разметкой** — это server-rendered
страница, а не приложение на JavaScript. Значит, браузер для чтения не нужен
вовсе: хватит cookie, которые уже держит `panel.py`, и разбора таблицы.

## ⚠ Чем это лучше сценария, и насколько

Раньше каждая таблица снималась прогоном у соседа: вкладка Chromium, вход по
форме, переход на страницу, `extract_rows`. Замерено на «сообщениях из панели»:

| Чем берём | Сколько занимает | Что тратим |
|-----------|------------------|------------|
| сценарий у соседа | ~40 секунд | вкладка Chromium, вход формой на каждый заход |
| ручкой по cookie | **0,2–0,4 секунды** | один GET, 15 КБ разметки |

Круг импорта переписки ходит по настройке сайта — от пяти минут, — и разница
здесь не в удобстве: сорок секунд браузера каждые пять минут означают, что пул
вкладок у соседа занят нами почти всё время.

## ⚠ Свой разбор таблицы, а не библиотека

В образе нет ни `bs4`, ни `lxml`, и тянуть их ради одной таблицы незачем: разбор
здесь — пятьдесят строк на `html.parser` из стандартной библиотеки. Нужна ровно
одна форма ответа: строки `<tbody>`, в каждой ячейки, у ячейки — текст, первая
ссылка и подсказка `title`.

⚠ **Текст ячейки собирается целиком**, вместе с текстом вложенной ссылки: панель
пишет в ячейку «181685 Semen Gorbunkov», где номер — ссылка, а имя рядом. Разбор
на номер и имя — дело вызывающего (`chat_panel.py`), здесь только ячейки.

## ⚠ Сессия — общая с присмотром

Cookie берутся из `site_.panel_state`, а живость держит круг панели. Если
панель нас не признала, `panel_fetch` **не входит сама**: вход — дело
круга, и заводить его из читателя значило бы получить два входа наперегонки, когда
за таблицами придут двое.

## ⚠ Выход панели — через настройку сайта

Ненулевая настройка `panel_proxy_id` (номер прокси в реестре соседа) означает,
что и чтение, и отправка идут через этот выход: клиент берётся с его адресом, а
в журнал запросов пишется адрес, под которым панель нас видит. ⚠ Выход один на
всю панель (вход, проверку и эти запросы), иначе панель увидела бы два адреса у
одной сессии; неразрешимый ненулевой выход — отказ, а не тихий откат на прямой.
Пусто (0) — прямой клиент, как ходили до появления выходов.
"""

from html.parser import HTMLParser

import time

import httpx

from logging_.logging_ import logger_info

from http_.http_heartbeat import http_heartbeat_client, http_heartbeat_cookies

from src.dating.json_column import json_column_load
from src.dating.proxy import DatingProxyError, proxy_panel, proxy_panel_ip



# Слот круга панели дольше этого — ручная заслонка от входов, а не обычный срок
# `admin_every`: увод на вход его не снимает (`_panel_recheck`).
PANEL_RECHECK_KEEP_SEC = 3600


class DatingPanelFetchError(RuntimeError):
    """Страница не прочиталась. Текст годен и для журнала, и для ответа ручки."""


# Сколько ждём страницу. Панель отвечает за 0,2–0,4 секунды; дольше десяти ждать
# нечего — круг придёт снова.
PANEL_FETCH_TIMEOUT = 20.0

# Пустая часть файла для формы панели: у неё есть `<input type="file">`, и браузер
# посылает такую часть даже когда файл не выбран.
#
# ⚠⚠ Она же **включает многочастную кодировку**: `files={}` этого не делает — пустой
# словарь ложен, и httpx уходит строкой полей. Имя поля то же, что в форме панели
# (`uploadFile`), чтобы набор частей совпадал с тем, что она ждёт.
PANEL_FETCH_EMPTY_FILE = {'uploadFile': ('', b'', 'application/octet-stream')}


async def panel_fetch_html(site_id: int, path: str, params: dict = None,
                           headers: dict = None) -> str:
    """Страница панели под нашей сессией. Разметка строкой.

    Args:
        site_id: сайт, чью панель читаем.
        path: путь относительно корня панели — `userchatmessages`. ⚠ С ведущей
            чертой — от корня **сайта** (`/clients/list/`): у Luxee адрес
            проверки (`/profile/`) обязан кончаться чертой, и корень панели
            выходит `…/profile`, а разделы лежат рядом с ним, не внутри.
        params: строка запроса словарём.
        headers: свои заголовки запроса. Нужны подкачке: Luxee отдаёт JSON
            «Load more» только на `X-Requested-With`, без него — целую
            страницу, и устаревшая метка даёт её без списка вовсе.

    Returns:
        str: разметка страницы.

    Raises:
        DatingPanelFetchError: панели нет в настройках, сессии нет, панель увела на
            форму входа, ответила отказом — или выход панели не разрешается.

    ⚠ **Переадресацию не идём** (`follow_redirects=False`), и это главная проверка:
    панель уводит гостя на форму входа, а вошедшего пускает с `200`. Пойди мы за
    ней, ответом стала бы страница входа — с кодом `200` и без единой строки
    таблицы, то есть «панель отдала пусто» вместо «сессия протухла».
    """
    # Выход панели: ненулевая настройка — запрос идёт через него. ⚠ Отказ
    # закрыт: неразрешимый выход — отказ словами, а не тихий прямой поход, где
    # панель увидела бы второй адрес у одной сессии.
    try:
        _, proxy_url = await proxy_panel(site_id)
        proxy_ip = await proxy_panel_ip(site_id)
    except DatingProxyError as e:
        raise DatingPanelFetchError(str(e)) from e

    base, cookies = await _session(site_id)
    client = http_heartbeat_client(proxy=proxy_url)
    started = time.monotonic()
    try:
        answer = await client.get(panel_fetch_address(base, path),
                                  headers=headers or None,
                                  # ⚠ Пустой словарь запроса httpx 0.28 **срезает**
                                  # строку запроса с конца URL: путь с `?com=…`
                                  # доезжал до панели без него, и панель отдавала
                                  # список вместо страницы. Ноль — значит «запроса
                                  # нет», его уносит только `None`.
                                  params=params or None, cookies=cookies,
                                  follow_redirects=False,
                                  timeout=PANEL_FETCH_TIMEOUT)
    except Exception as e:
        await _note(site_id, base, path, params, 0,
                    f'панель не ответила: {type(e).__name__}: {e}', started,
                    method='GET', proxy_ip=proxy_ip)

        raise DatingPanelFetchError(f'панель не ответила: {type(e).__name__}: {e}')
    finally:
        await client.aclose()

    return await _page(site_id, base, path, params, answer, started, 'GET',
                       proxy_ip=proxy_ip)


async def panel_fetch_post(site_id: int, path: str, data: dict,
                           files: dict = None, headers: dict = None) -> str:
    """Отправка формы панели под нашей сессией. Разметка ответа строкой.

    Args:
        site_id: сайт, в чью панель отправляем.
        path: путь относительно корня панели — `usermessage`.
        data: поля формы «имя → значение».
        files: части файлов «имя → (имя файла, байты, тип)». ⚠ По умолчанию `None` —
            и тогда прикладывается пустая часть `uploadFile` (она включает
            многочастную кодировку). С переданными файлами пустая часть **не**
            прикладывается: набор частей обязан совпадать с тем, что шлёт браузер
            этой же формы, — лишний файл чужой сервер может не простить.
        headers: свои заголовки. ⚠ Ручкам Luxee, которые страница зовёт
            `$.post`, нужен `X-Requested-With`: без него `403 Forbidden`.

    Returns:
        str: разметка страницы, которой панель ответила.

    Raises:
        DatingPanelFetchError: панели нет в настройках, сессии нет, панель увела на
            форму входа или ответила отказом.

    ## ⚠⚠ Форма уходит `multipart/form-data`, а не строкой полей

    Так объявлена сама форма панели (`enctype="multipart/form-data"` — у неё есть
    поле файла), и отправлять иначе значит надеяться, что чужой сервер разберёт и так.

    ⚠⚠⚠ **Пустой `files={}` кодировку НЕ переключает** — пустой словарь ложен, и httpx
    уходит обычным `application/x-www-form-urlencoded`. Поймано сторожем контракта
    (`test_mail_reply_panel.py`), который сверяет `Content-Type` с `enctype` живой
    формы; до него код три правки считался многочастным, не будучи им.

    Поэтому прикладывается **пустая часть файла** — ровно то, что посылает браузер,
    когда файл не выбран: `uploadFile` с пустым именем и пустым телом. Так и кодировка
    та, и набор частей совпадает с формой панели.

    ## ⚠⚠ Переадресацию не идём — по той же причине, что и при чтении

    Панель уводит гостя на форму входа. Пойди мы за ней, ответом стала бы страница
    входа с кодом `200` — то есть «форма отправлена» вместо «сессия протухла».

    ⚠ А вот **успешную** переадресацию после отправки панель тоже может прислать
    (`POST` → `302` на страницу списка). Отличить её от увода на вход по коду
    нельзя, поэтому исход отправки решает не она, а перечитывание страницы
    вызывающим: `mail_reply_panel.py` смотрит, закрылась ли форма ответа.
    """
    # Выход панели — тот же, что у чтения: одна сессия, один адрес.
    try:
        _, proxy_url = await proxy_panel(site_id)
        proxy_ip = await proxy_panel_ip(site_id)
    except DatingProxyError as e:
        raise DatingPanelFetchError(str(e)) from e

    base, cookies = await _session(site_id)
    client = http_heartbeat_client(proxy=proxy_url)
    started = time.monotonic()
    try:
        answer = await client.post(panel_fetch_address(base, path),
                                   data=data or {},
                                   files=files if files is not None
                                   else PANEL_FETCH_EMPTY_FILE,
                                   headers=headers or None,
                                   cookies=cookies, follow_redirects=False,
                                   timeout=PANEL_FETCH_TIMEOUT)
    except Exception as e:
        await _note(site_id, base, path, None, 0,
                    f'панель не ответила: {type(e).__name__}: {e}', started,
                    method='POST', proxy_ip=proxy_ip)

        raise DatingPanelFetchError(f'панель не ответила: {type(e).__name__}: {e}')
    finally:
        await client.aclose()

    return await _page(site_id, base, path, None, answer, started, 'POST',
                      redirect_ok=True, proxy_ip=proxy_ip)


def panel_fetch_address(base: str, path: str) -> str:
    """Полный адрес страницы: от корня панели, а с ведущей чертой — от сайта.

    ⚠⚠ Ведущая черта значит «от корня сайта», как в браузере. До Luxee
    различать было незачем: у Step2Love корень панели и есть корень сайта, у
    Ladadate пути пишутся без черты. У Luxee адрес проверки обязан кончаться
    чертой (`/profile/` → `200`, `/profile` → `301`), корень панели выходит
    `…/profile`, и `clients/list/` искался бы этажом ниже.
    """
    clean = str(path or '')
    if clean.startswith('/'):
        origin = httpx.URL(str(base or ''))

        return f'{origin.scheme}://{origin.netloc.decode()}{clean}'

    return f"{str(base or '').rstrip('/')}/{clean}"


def panel_fetch_table(html: str) -> list[list[dict]]:
    """Строки первой таблицы разметки: список строк, в строке — ячейки.

    Returns:
        list: `[[{'text', 'link', 'title'}, …], …]`. `link` — текст первой ссылки
        ячейки, `title` — атрибут `title` первого элемента, у которого он есть.

    ⚠ **Берём строки `tbody`, а не все `tr`.** Иначе заголовок таблицы приезжал бы
    первой записью — с текстом «ID», «Date UTC» вместо номера и даты, — и разбор
    честно превращал бы его в сообщение неизвестно от кого.

    ## ⚠⚠ Ключи латиницей, хотя читатель зовёт их по-русски

    Ячейки здесь — **наше** изобретение: таблицу разбираем мы, и имена полей ничем
    снаружи не заданы. Поэтому они латиницей, как и всякий ключ в коде
    (`code_rules.md`, §1.2): кириллица в ключе требует переключения раскладки в
    `grep` и в поиске редактора, а похожие начертания (`с`/`c`, `о`/`o`) дают
    ключи, различимые только байтами.

    ⚠ Читатель раскладывает их в поля с **русскими** именами, и это не
    противоречие: те имена — не наши, а шагов `extract` в сценарии у соседа, и
    общий разбор строк (`chat_panel_rows`) обязан совпадать с ними буква в букву.
    Раскладывают их драйверы журнала — `site_import_goldenbride._cells` для
    панельных сайтов и `site_import_step2love._letters` для Step2Love; граница двух
    словарей проходит ровно там, в одном месте на каждый сайт и видимо.
    """
    parser = _Table()
    try:
        parser.feed(str(html or ''))
    except Exception as e:
        logger_info(f'[dating] таблица панели не разобралась: {e}')

        return []

    return parser.rows


def panel_fetch_form(html: str) -> dict:
    """Значения формы панели: имя поля → то, что в нём стоит.

    Returns:
        dict: `{имя: значение}` строками. Поля без `name` пропускаются; поле без
        значения даёт пустую строку, а не отсутствует вовсе.

    ⚠ **Пусто и «нет вовсе» — разные вещи, и обе нужны.** Пустое поле значит «у
    анкеты это не заполнено», отсутствие имени — «разметка сменилась», и второе
    обязано отличаться от первого: на нём стоит отказ читателя параметров
    (`profile_panel.py`).

    ⚠ У `select` берётся **текст** выбранного `option`, а не его `value`:
    `value="208"` — внутренний номер сайта, человеку и модели он не говорит
    ничего, а текст «Ukraine» говорит. Выбранных строк может быть несколько
    (`multiple` — интересы Luxee): тогда значения сливаются через запятую.

    ⚠ Отмеченный `radio`/`checkbox` и числовой `hidden` берут **текст, стоящий
    сразу за тегом**: Step2Love пишет `value="156" checked>` и «Athletic» рядом,
    а город — `value="10126">` и «Kyiv» рядом. Номер здесь — тот же случай, что
    невыбранный `select`: человеку он не говорит ничего. За первым же текстом
    номер стирается; не придёт вовсе — значение остаётся как есть.

    ⚠ Немаркированный `radio` заводит имя **пустой строкой**, а не своим
    `value`: до отмеченного дело не дойдёт, а «ключа нет» обязано отличаться
    от «пусто»: группа в разметке есть, значение пустое.

    ⚠ Значения не обрезаются по краям здесь: это делает `profile_param_frame`, и
    две обрезки в двух местах разошлись бы на первой правке.

    ⚠ Разбор свой, а не библиотекой: в образе нет ни `bs4`, ни `lxml`, и тянуть их
    ради одной формы незачем. Та же причина, что у `panel_fetch_table`.
    """
    parser = _Form()
    try:
        parser.feed(str(html or ''))
    except Exception as e:
        logger_info(f'[dating] форма панели не разобралась: {e}')

    return parser.fields


# ── Приватное ────────────────────────────────────────────────────────────────

class _Table(HTMLParser):
    """Разбор первой таблицы страницы: строки `tbody` и ячейки в них.

    ⚠ Состояние — три флажка, и это осознанно проще дерева: нужна одна форма
    ответа, а полный разбор DOM без библиотеки стоил бы вчетверо больше кода ради
    возможностей, которых здесь не спрашивают.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict]] = []
        self._in_body = False
        self._row: list[dict] | None = None
        self._cell: dict | None = None
        # В какой вложенной ссылке мы сейчас: её текст идёт и в ячейку, и отдельно.
        self._in_link = False
        self._done = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if self._done:
            return

        if tag == 'tbody':
            self._in_body = True

            return

        if not self._in_body:
            return

        if tag == 'tr':
            self._row = []
        elif tag in ('td', 'th') and self._row is not None:
            self._cell = {'text': '', 'link': '', 'title': ''}
        elif tag == 'a' and self._cell is not None:
            self._in_link = True

        # Подсказку берём у любого тега внутри ячейки: панель вешает её на `<p>`,
        # и полный текст сообщения лежит именно там — в самой ячейке он обрезан.
        if self._cell is not None:
            title = dict(attrs).get('title')
            if title and not self._cell['title']:
                self._cell['title'] = str(title)

    def handle_endtag(self, tag: str) -> None:
        if self._done:
            return

        if tag == 'tbody':
            # Первой таблицей и ограничиваемся: на странице панели ниже бывают
            # свои таблицы разметки, и вторая приехала бы строками без смысла.
            self._in_body = False
            self._done = True
        elif tag == 'a':
            self._in_link = False
        elif tag in ('td', 'th') and self._cell is not None and self._row is not None:
            self._cell['text'] = ' '.join(self._cell['text'].split())
            self._cell['link'] = ' '.join(self._cell['link'].split())
            self._row.append(self._cell)
            self._cell = None
        elif tag == 'tr' and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is None:
            return

        self._cell['text'] += data
        if self._in_link:
            self._cell['link'] += data


class _Form(HTMLParser):
    """Разбор формы страницы: значения `input`, `select` и `textarea`.

    ⚠ Состояние — три указателя: в каком поле мы сейчас собираем текст, в каком
    `select` находимся и у какого поля ждём текст сразу за тегом. Полный разбор
    DOM без библиотеки стоил бы вчетверо больше кода ради возможностей, которых
    здесь не спрашивают, — то же решение, что у `_Table` выше.

    ⚠⚠ `convert_charrefs=True` обязателен: панель пишет рост сущностями
    (`5&#39;8&quot; - 172 cm`), и без разворота значение уехало бы в био как есть.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        # Имя поля, текст которого собираем: `textarea` либо выбранный `option`.
        self._name = ''
        self._take = False
        # Имя текущего `select`: выбранный `option` пишется под ним.
        self._select = ''
        # Имя поля, текст которого ждём **сразу за тегом**: отмеченный
        # `radio`/`checkbox` или числовой `hidden`. Первый же непустой текст
        # стирает номер (`_over`); любой следующий тег закрывает сбор.
        self._after = ''
        self._over = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._after = ''
        got = dict(attrs)
        name = str(got.get('name') or '').strip()

        if tag == 'input':
            if name:
                kind = str(got.get('type') or '').lower()
                value = str(got.get('value') or '')
                if kind in ('radio', 'checkbox'):
                    if 'checked' in got:
                        # Отмеченных одной группы может быть несколько
                        # (галки «ценности»): заводимся пустым и дописываем
                        # через запятую — тот же узор, что у `select multiple`.
                        # Числа стирать нечем (`_over` снят): слот уже пуст
                        # или уже до ждущего текста кончается запятой.
                        if self.fields.get(name):
                            self.fields[name] += ', '
                        else:
                            self.fields[name] = ''
                        self._after = name
                    elif name not in self.fields:
                        self.fields[name] = ''
                else:
                    self.fields[name] = value
                    if kind == 'hidden' and value.isdigit():
                        self._after, self._over = name, True
        elif tag == 'select':
            self._select = name
            if name:
                # ⚠ Заводим пустым сразу: `select` без выбранного варианта обязан
                # дать пустую строку, а не исчезнуть из ответа.
                self.fields[name] = ''
        elif tag == 'option':
            if self._select and 'selected' in got:
                self._name, self._take = self._select, True
                # ⚠ В `select multiple` выбранных строк несколько (интересы Luxee):
                # поле уже заведено пустым на `select`, здесь только дописываем
                # через запятую — иначе от списка интересов осталась бы последняя
                # строка.
                if self.fields[self._name]:
                    self.fields[self._name] += ', '
        elif tag == 'textarea':
            if name:
                self._name, self._take = name, True
                self.fields[name] = ''

    def handle_endtag(self, tag: str) -> None:
        self._after = ''
        if tag in ('option', 'textarea'):
            self._take = False
            self._name = ''
        elif tag == 'select':
            self._select = ''

    def handle_data(self, data: str) -> None:
        if self._after and data.strip():
            # За первым же текстом номер стирается: «10126» → «Kyiv», а не
            # «10126Kyiv». Пустой пробел между тегом и подписью не считается.
            if self._over:
                self.fields[self._after] = ''
                self._over = False

            self.fields[self._after] += data

            return

        if not self._take or not self._name:
            return

        self.fields[self._name] += data


async def _session(site_id: int) -> tuple[str, dict]:
    """Корень панели и cookie сессии. Нет их — отказ с причиной.

    ⚠ Адреса строим от **корня панели**, а не от корня сайта: таблицы лежат рядом с
    той страницей, что стоит в настройке (`/partner/agency/…`), а не в корне домена.
    С origin вместо корня запрос уходил бы на `https://ladadate.com/usermessages` —
    и панель честно отвечала `404`.

    ⚠ Своего входа здесь нет: сессию держит круг панели (`panel_round.py`), и вход
    из читателя означал бы два входа наперегонки, когда за страницами придут двое.
    """
    from src.dating.panel import _row, _url, panel_root

    url = await _url(site_id)
    if not url:
        raise DatingPanelFetchError('у сайта не задан адрес админ-панели')

    base = panel_root(url)
    state = json_column_load((await _row(site_id)).get('panel_state'))
    cookies = http_heartbeat_cookies(state, base)
    if not cookies:
        raise DatingPanelFetchError('в панель ещё не входили: нет cookie')

    return base, cookies


async def _page(site_id: int, base: str, path: str, params: dict, answer,
                started: float, method: str, redirect_ok: bool = False,
                proxy_ip: str = '') -> str:
    """Исход ответа панели: разметка или отказ с разобранной причиной.

    Args:
        redirect_ok: считать ли переадресацию обычным ответом. ⚠ Нужно **отправке**:
            панель отвечает на удачную форму `302` на список, и отличить эту
            переадресацию от увода на вход по коду нельзя.

    ## ⚠⚠ Почему у отправки это не дыра

    Отправка не верит ни коду, ни переадресации: удачу решает **перечитывание**
    страницы письма (`mail_reply_panel.py` смотрит, закрылась ли форма ответа). И
    читает его обычный строгий GET — значит протухшая сессия скажется там, и скажется
    правильными словами, а не «панель приняла форму».

    ⚠ Одна проверка на чтение и на отправку: правила у них почти те же, а две копии
    разошлись бы ровно там, где это не видно, — в том, что считать протухшей сессией.
    """
    # ⚠ Переадресация при **чтении** — отказ, а не удача: панель уводит на форму
    # входа тогда, когда сессию не признала. По коду `302` этого не видно, поэтому
    # исход в журнал пишем разобранным.
    if not redirect_ok and answer.status_code in (301, 302, 303, 307, 308):
        await _note(site_id, base, path, params, answer.status_code,
                    'панель увела на вход: сессия не признана', started,
                    method=method, proxy_ip=proxy_ip)

        _panel_recheck(site_id)

        raise DatingPanelFetchError('панель увела на вход: сессия не признана')

    if answer.status_code >= 400 or (answer.status_code != 200 and not redirect_ok):
        await _note(site_id, base, path, params, answer.status_code,
                    f'панель ответила {answer.status_code}', started,
                    method=method, proxy_ip=proxy_ip)

        raise DatingPanelFetchError(f'панель ответила {answer.status_code}')

    await _note(site_id, base, path, params, answer.status_code, '', started,
                method=method, proxy_ip=proxy_ip)

    return answer.text


async def _note(site_id: int, base: str, path: str, params: dict, status: int,
                error: str, started: float, method: str = 'GET',
                proxy_ip: str = '') -> None:
    """Строка в журнал запросов. Панель — дверь **сайта**, а не анкеты.

    ⚠ Поэтому `profile_id` здесь ноль: сессию панели держит сайт целиком
    (`panel.py`), и приписать поход какой-то одной девушке было бы
    неправдой — в панели видны все.

    ⚠⚠ **Путь пишем от корня сайта, а не от корня панели.** Вызывающие передают
    его относительным (`userchatmessages`), потому что адрес собирается от корня
    панели (`https://ladadate.com/partner/agency`). Запиши мы этот кусок как есть —
    в журнале стоит `/userchatmessages`, а на сайт ушло
    `/partner/agency/userchatmessages`: путь, которого на сайте нет. Человек по
    нему ничего не найдёт и не поймёт, в какую панель мы вообще стучимся.

    Собираем ровно то, что ушло: корень панели плюс путь плюс строка запроса, и
    отрезаем адрес сайта — он один на все строки и в каждой был бы шумом.
    """
    from src.dating.request import (REQUEST_PANEL, request_ms,
                                           request_write)

    url = httpx.URL(panel_fetch_address(base, path))
    if params:
        url = url.copy_merge_params({key: value for key, value in params.items()
                                     if value not in (None, '')})

    # `raw_path` — путь со строкой запроса и без адреса сайта, ровно как в запросе.
    shown = url.raw_path.decode('utf-8', 'replace')

    # ⚠ `proxy_ip` — адрес, под которым панель видит нас: при выходе через прокси
    # он отвечает на вопрос «с какого адреса панель нас видела», и без него строка
    # журнала молчит о самом важном для разбора блокировки.
    await request_write(
        door=REQUEST_PANEL, profile_id=0, site_id=int(site_id),
        method=str(method or 'GET'), path=shown, status=int(status or 0),
        ok=not error, error=error, ms=request_ms(started), proxy_ip=proxy_ip)


def _panel_recheck(site_id: int) -> None:
    """Сессия панели умерла — пусть круг панели спросит её на ближайшем тике.

    ⚠⚠ Перевход делает `panel_keep`, а круг зовёт его раз в `admin_every`
    (5 минут): сессия, умершая сразу после проверки, держала забор переписки
    на уводе на вход до пяти минут — LadaDate 02.12.2026 19:03–19:07 и
    03.12.2026 14:20–14:24, сорок отказов подряд. Снятый слот круга значит
    проверку на следующем тике (раз в минуту); придержку после неудачных
    входов `panel_keep` спрашивает сам, так что лишних входов не будет.

    ⚠ Импорт внутри: круг панели сам читает панель через этот модуль, и
    импорт сверху замкнул бы их друг на друга.
    """
    from src.dating.panel_round import PANEL_ROUND_KEY
    from src.dating.round import round_slot_left, round_slot_release

    # ⚠⚠ Долгую ручную заслонку не трогаем: у Step2Love слот круга ставят на
    # неделю, пока панель держит блокировку «login attempt limit», — каждый вход
    # её продлевает. Первая редакция снимала и её: 03.12.2026 в 22:25 круг сам
    # пошёл входить в заблокированную панель. Обычный слот живёт `admin_every`
    # (минуты), заслонка — сутки и дольше.
    if round_slot_left(PANEL_ROUND_KEY, int(site_id), 'панели') > PANEL_RECHECK_KEEP_SEC:
        return

    round_slot_release(PANEL_ROUND_KEY, int(site_id), 'панели')
