"""Какой драйвер разговаривает с этим сайтом.

Выбор идёт по ключу `driver` в настройке сайта (`browser_site.presence`) — то есть
по явному решению человека, заводившего закладку. Не по домену: он меняется, и у
одного сайта их бывает несколько. Не по `site_id`: это номер строки в чужой базе,
он ничего не говорит о протоколе и разъедется при переносе данных.

Нового сайта достаточно, чтобы появился новый файл рядом с этим и строка в
`DATING_SITE_DRIVERS`. Сайту, чья форма кадра укладывается в настройку, не нужно и
файла — хватит разделов `chat` и `send` в `presence` (см. `site_base.py`).
"""

from src.dating.site.site_about import (DatingSiteAbout,
                                        DatingSiteAboutLadadate)
from src.dating.site.site_about_step2love import DatingSiteAboutStep2Love
from src.dating.site.site_chat_ladadate import DatingSiteChatLadadate
from src.dating.site.site_chat_luxee import DatingSiteChatLuxee
from src.dating.site.site_chat_step2love import DatingSiteChatStep2Love
from src.dating.site.site_base import DatingSiteChat
from src.dating.site.site_goldenbride import (DatingSiteChatGoldenbride,
                                              DatingSiteProfileGoldenbride)
from src.dating.site.site_guests import DatingSiteGuests
from src.dating.site.site_favorite import DatingSiteFavorite
from src.dating.site.site_favorite_luxee import DatingSiteFavoriteLuxee
from src.dating.site.site_favorite_step2love import DatingSiteFavoriteStep2Love
from src.dating.site.site_feed import DatingSiteFeed
from src.dating.site.site_feed_step2love import DatingSiteFeedStep2Love
from src.dating.site.site_guests_step2love import DatingSiteGuestsStep2Love
from src.dating.site.site_import import DatingSiteImport
from src.dating.site.site_import_goldenbride import DatingSiteImportGoldenbride
from src.dating.site.site_import_luxee import DatingSiteImportLuxee
from src.dating.site.site_import_step2love import DatingSiteImportStep2Love
from src.dating.site.site_panel import DatingSitePanel
from src.dating.site.site_panel_ladadate import DatingSitePanelLadadate
from src.dating.site.site_panel_luxee import DatingSitePanelLuxee
from src.dating.site.site_panel_step2love import DatingSitePanelStep2Love
from src.dating.site.site_profile import DatingSiteProfile

# Известные драйверы чата: имя из `presence.driver` → класс.
DATING_SITE_DRIVERS = {
    DatingSiteChatGoldenbride.name: DatingSiteChatGoldenbride,
    # ⚠⚠ Наследник goldenbride, а не базы: до его появления Step2Love брал
    # драйвер чата **по умолчанию**, и класс от `DatingSiteChat` молча сменил
    # бы сайту кадры и разбор — вместе с одним новым ответом про доставку.
    DatingSiteChatStep2Love.name: DatingSiteChatStep2Love,
    # Мессенджер: реплика ждёт собеседника и не в сети (`reaches_offline`).
    DatingSiteChatLuxee.name: DatingSiteChatLuxee,
    # Сеть Goldenbride: кадры те же, что у умолчания, — но снимок в чат умеет
    # (`POST /chat-photo`, `send_http_run` в `send.py`). Умолчание снимка не знает,
    # поэтому фото-подарку нужен именно этот драйвер: `presence.driver = 'ladadate'`.
    DatingSiteChatLadadate.name: DatingSiteChatLadadate,
    DatingSiteChat.name: DatingSiteChat,
}

# Драйверы анкеты — по тем же именам. Две таблицы, а не одна с парами: сайт
# может отличаться только чатом либо только анкетой, и заводить пустой класс
# ради симметрии незачем — недостающую половину закрывает базовая.
DATING_SITE_PROFILE_DRIVERS = {
    DatingSiteProfileGoldenbride.name: DatingSiteProfileGoldenbride,
    DatingSiteProfile.name: DatingSiteProfile,
}

# Драйверы разбора страницы собеседника — по тем же именам, третья таблица.
#
# ⚠ **Своя таблица, а не поле в прежних.** Разбор HTML отвечает на третий вопрос:
# чат — про кадры сокета, анкета девушки — про имена полей JSON, этот — про классы
# в вёрстке. Сайт может совпасть с соседом в двух и разойтись в третьем, и общая
# таблица заставляла бы заводить класс ради того, что не менялось.
DATING_SITE_ABOUT_DRIVERS = {
    DatingSiteAboutLadadate.name: DatingSiteAboutLadadate,
    DatingSiteAboutStep2Love.name: DatingSiteAboutStep2Love,
    DatingSiteAbout.name: DatingSiteAbout,
}

# Драйверы админ-панели агентства — по тем же именам, четвёртая таблица.
#
# ⚠ **Своя таблица, а не поле в прежних.** Панель отвечает на четвёртый вопрос: чат
# — про кадры сокета, анкета девушки — про имена полей JSON, разбор страницы
# собеседника — про классы вёрстки, эта — про имена полей формы панели. Сайт может
# совпасть с соседом в трёх и разойтись в четвёртом.
DATING_SITE_PANEL_DRIVERS = {
    DatingSitePanelLadadate.name: DatingSitePanelLadadate,
    DatingSitePanelLuxee.name: DatingSitePanelLuxee,
    DatingSitePanelStep2Love.name: DatingSitePanelStep2Love,
    DatingSitePanel.name: DatingSitePanel,
}

# Драйверы забора переписки — по тем же именам, пятая таблица.
#
# ⚠ **Своя таблица, а не поле в прежних.** Забор отвечает на пятый вопрос: где у
# этого сайта лежит журнал переписки и каким форматом дат он говорит. У панелей
# сети Goldenbride это одна страница `userchatmessages`; у Step2Love такой страницы
# нет вовсе (запрос к ней отвечает `404` живой панели), и журнал разложен
# ссылками на странице задач. Прежнее зашитое чтение одной страницы и породило
# сотню 404 за день на пустом месте.
DATING_SITE_IMPORT_DRIVERS = {
    DatingSiteImportGoldenbride.name: DatingSiteImportGoldenbride,
    DatingSiteImportStep2Love.name: DatingSiteImportStep2Love,
    # Чат панели сокетом: страницы журнала у Luxee нет, умолчание goldenbride
    # ходило за `userchatmessages` и получало «панель увела на вход».
    DatingSiteImportLuxee.name: DatingSiteImportLuxee,
    DatingSiteImport.name: DatingSiteImport,
}

# Драйверы ленты гостей — по тем же именам, шестая таблица.
#
# ⚠ **Своя таблица, а не поле в прежних.** Шестой вопрос: какой сценарий несёт
# список визитов и как из его ответа вынуть дату визита. По составу ответов сайты
# здесь расходятся впервые: у Step2Love карточка отдаёт всё, кроме даты — она
# лежит в ячейке голым текстом и приезжает только текстом страницы; остальным
# сайтам хватит общего разбора.
DATING_SITE_GUESTS_DRIVERS = {
    DatingSiteGuestsStep2Love.name: DatingSiteGuestsStep2Love,
    DatingSiteGuests.name: DatingSiteGuests,
}

# Чем разговаривать, когда сайт не назвал драйвер.
#
# ⚠ Это **переходная мера**, а не архитектурное решение. Правильное умолчание —
# базовый драйвер, работающий по настройке. Но на день переноса в закладках был
# один сайт, Goldenbride, и его `presence` не содержал ни `driver`, ни разделов
# `chat`/`send` с описанием кадров: весь протокол жил константами в коде. Возьми
# мы базовый — приём и отправка замолчали бы молча, ровно тем способом, каким этот
# протокол ломался всегда.
#
# Убирается так: проставить `driver` каждой закладке в RhapsodyAi, после чего
# заменить эту строку на `DatingSiteChat.name`. До тех пор она держит прод.
# Седьмая таблица: избранные. ⚠ Умолчание — базовый драйвер, то есть «звезда
# ставится сценарием»; в таблице только те, у кого своя дорога.
DATING_SITE_FAVORITE_DRIVERS = {
    DatingSiteFavoriteStep2Love.name: DatingSiteFavoriteStep2Love,
    # Luxee: звезда диалога событием сокета панели, без сценария и без входа.
    DatingSiteFavoriteLuxee.name: DatingSiteFavoriteLuxee,
}

# Восьмая таблица: ленты «Все онлайн» и «Гости» под сессией анкеты. ⚠ Умолчание
# — базовый драйвер, то есть «ленты сняет сценарий»; в таблице только те сайты,
# кому сценарный вход в панель агентству дорог (Step2Love: блокировка
# 26.11.2026 — см. `site_feed.py`).
DATING_SITE_FEED_DRIVERS = {
    DatingSiteFeedStep2Love.name: DatingSiteFeedStep2Love,
}

DATING_SITE_DRIVER_DEFAULT = DatingSiteChatGoldenbride.name


def site_registry_chat(presence: dict | None = None) -> DatingSiteChat:
    """Класс драйвера чата по ключу `presence.driver`: кадры сокета, подтверждения.

    Search: choose the site driver class by presence.driver.

    Args:
        presence: настройка сайта (`browser_site.presence`).

    Returns:
        DatingSiteChat: драйвер. Неизвестное имя — не отказ: берётся умолчание, а
        разбираться с опечаткой в закладке посреди живого чата поздно.
    """
    return _driver_of(DATING_SITE_DRIVERS, presence)


def site_registry_profile(presence: dict | None = None) -> DatingSiteProfile:
    """Драйвер анкеты для этого сайта: имена полей анкеты и собеседниц.

    Отдельно от чата, потому что это разные разговоры: чат различается формой
    кадра, анкета — именами полей. Сайту, у которого своё только одно из двух,
    вторую половину закрывает базовый драйвер.
    """
    return _driver_of(DATING_SITE_PROFILE_DRIVERS, presence)


def site_registry_about(presence: dict | None = None) -> DatingSiteAbout:
    """Чем разбирать страницу собеседника у этого сайта.

    Третья половина драйвера: чат — кадрами, анкета девушки — именами полей, эта —
    классами в вёрстке. Сайту, чья разметка укладывается в базовую, класса не нужно
    вовсе: хватит раздела `about` в `presence` (см. `site_about.py`).

    ⚠ **Умолчание здесь — базовый драйвер, а не первый попавшийся.** У чата
    умолчанием стоит Goldenbride, и это переходная мера: его протокол жил
    константами раньше, чем появилась настройка. У разбора страницы такой истории
    нет — базовый работает у всякого сайта с постоянными классами.
    """
    if not isinstance(presence, dict):
        return DatingSiteAbout()

    name = str(presence.get('driver') or '').strip()

    return DATING_SITE_ABOUT_DRIVERS.get(name, DatingSiteAbout)(presence)


def site_registry_panel(presence: dict | None = None) -> DatingSitePanel:
    """Класс драйвера формы анкеты по ключу `presence.driver`; сам никуда не ходит.

    Четвёртая половина драйвера: панель отвечает на свой вопрос — как зовутся поля
    её формы и в каком виде она пишет рост, вес и дату рождения.

    ⚠ **Умолчание — базовый драйвер с пустым путём**, то есть «панель этого сайта
    читать нечем», и ручка говорит это словами. Подставлять сюда чужой разбор
    нельзя: имена полей у панелей свои, и чужая карта дала бы пустые параметры,
    неотличимые от «анкета не заполнена».
    """
    if not isinstance(presence, dict):
        return DatingSitePanel()

    name = str(presence.get('driver') or '').strip()

    return DATING_SITE_PANEL_DRIVERS.get(name, DatingSitePanel)(presence)


def site_registry_import(presence: dict | None = None) -> DatingSiteImport:
    """Класс драйвера импорта по ключу `presence.driver`; сам ничего не забирает.

    Пятая половина драйвера: панель анкеты знает имена её **формы**, эта знает, где
    в той же панели лежат **строки переписки**. Разведены потому, что у Step2Love
    панель анкеты читается отлично (четвёртая таблица его знает), а журнала чата в
    панельном смысле нет — ходили бы за ним той же картой, ходили бы в 404.

    ⚠ **Умолчание то же переходное, что у чата** (`_driver_of`): сайт без ключа
    `driver` читает goldenbride-образную страницу, как читал всегда. Сайту с
    другой раскладкой нужен ключ — как остальным граням.
    """
    return _driver_of(DATING_SITE_IMPORT_DRIVERS, presence)


def site_registry_guests(presence: dict | None = None) -> DatingSiteGuests:
    """Чем снимать и разбирать список гостей этого сайта.

    Шестая половина драйвера: чат — кадрами, анкета — именами полей, вёрстка —
    классами, панель и переписка — страницами кабинета, эта — сценарием ленты
    визитов и способом вынуть из его ответа дату.

    ⚠ **Умолчание — базовый драйвер, а не переходный goldenbride.** У гостей нет
    истории с константами: занятие заведено вместе с драйверами, и базовый —
    честный ответ «сценарий + общий разбор», а не страховка от старого кода.
    """
    if not isinstance(presence, dict):
        return DatingSiteGuests()

    name = str(presence.get('driver') or '').strip()

    return DATING_SITE_GUESTS_DRIVERS.get(name, DatingSiteGuests)(presence)


def site_registry_favorite(presence: dict | None = None):
    """Чем сайт зажигает звезду избранного: ручкой или сценарием.

    Седьмая грань драйвера. ⚠⚠ Базовый отвечает «ручкой не умею»
    (`by_handle() is False`), и `favorite.py` идёт прежней дорогой — прогоном
    сценария у соседа. Так работали все сайты до Step2Love, и ломать это ради
    единообразия незачем: у них сценарии есть и работают.

    ⚠ У Step2Love сценариев избранных нет вовсе, зато есть ручка его же
    страницы чата — поэтому драйвер, а не развилка внутри занятия.
    """
    if not isinstance(presence, dict):
        return DatingSiteFavorite()

    name = str(presence.get('driver') or '').strip()

    return DATING_SITE_FAVORITE_DRIVERS.get(name, DatingSiteFavorite)(presence)


def site_registry_feed(presence: dict | None = None) -> DatingSiteFeed:
    """Класс драйвера лент по ключу `presence.driver`; сам ничего не снимает.

    Восьмая грань драйвера. ⚠⚠ Базовый отвечает «по HTTP не умею»
    (`by_http() is False`), и обе ленты идут прежней дорогой — прогоном сценария
    у соседа. Так работают все сайты до Step2Love, и ломать это ради
    единообразия незачем: у них сценарии есть и работают.

    ⚠ У Step2Love каждый такой прогон — вход в панель агентства, которым 26.11.2026
    оно нас и заблокировало; его ленты читаются под cookie анкеты, и сценарий для
    них не находится и не гонится вовсе (`site_feed.py`).
    """
    if not isinstance(presence, dict):
        return DatingSiteFeed()

    name = str(presence.get('driver') or '').strip()

    return DATING_SITE_FEED_DRIVERS.get(name, DatingSiteFeed)(presence)


def _driver_of(drivers: dict, presence: dict | None):
    """Драйвер из таблицы по ключу `driver`, с общим умолчанием."""
    presence = presence or {}
    name = str(presence.get('driver') or '').strip() or DATING_SITE_DRIVER_DEFAULT

    return drivers.get(name, drivers[DATING_SITE_DRIVER_DEFAULT])(presence)
