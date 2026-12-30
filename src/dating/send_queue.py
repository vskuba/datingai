"""Очередь отправки писем: какое письмо пула следующее и почему сейчас ни одного.

Скелет один на все пулы — `DatingSendQueue`: самое давнее письмо без ошибки, мимо
остывших адресатов и анкет на паузе. Чем пул отличается, говорит его наследник: свои
столбцы, свои склейки, свои условия и свой порядок. Что это за пулы — `mail_pool.py`.

⚠⚠ **Все условия — в запросе, а не отсевом после.** Круг берёт из пула **одно** письмо за
заход; отсей мы негодное после выборки — заход кончился бы ничем, и сайт молчал бы, имея
сорок девять писем другим людям.
"""

from logging_.logging_ import logger_info
from mysql_.mysql_ import mysql_get_db_async

from src.dating.favorite_mail import (_pairs_busy, favorite_mail_gap_range,
                                      favorite_mail_gap_words,
                                      favorite_mail_pairs_busy_sql)
from src.dating.mail_pool import DatingMailPool, mail_pool, mail_pool_tables
from src.dating.mail_wait import (MAIL_WAIT_GIRL_HEADER, mail_wait_fresh_uids,
                                  mail_wait_girls, mail_wait_girls_left,
                                  mail_wait_uids, mail_wait_when)
from src.dating.pool_pair import pool_mail_answered_where
from src.dating.reply_delay import (reply_delay_hold, reply_delay_hold_sql,
                                    reply_delay_why)
from src.dating.schedule_overtime import schedule_overtime_sql

# Пулы, где остуда адресата держит только **пробованную** карточку: пишут
# контакту (избранному или ответившему), и предел входящих, выбранный письмом
# **другой** анкеты, к этой не относится (правило владельца 29.11.2026).
# Рассылка — холодное обращение: там чужой отказ честно предупреждает.
SEND_COOL_OWN_TRY = mail_pool_tables('own_try')


class DatingSendQueue:
    """Очередь одного пула: общий запрос и точки, где пулы расходятся."""

    def __init__(self, pool: DatingMailPool) -> None:
        self.pool = pool

    def select(self) -> str:
        """Столбцы сверх общих — с ведущей запятой."""
        # ⚠⚠ **Номер обмена разговора — у пулов `dating_talk` обязателен.**
        #
        # `mail_send_mark` отмечает им доставку у соседа (`companion_session`), и
        # читает ровно это поле из строки письма. Не выбери его запрос — грабля та
        # же, что с `reply_to` строкой выше: отметка не уйдёт никогда, и узнать об
        # этом можно только через сутки, случайно. У `mailing` колонки нет вовсе —
        # ей и выбирать нечего.
        talk = ', m.message_id' if self.pool.talk else ''
        # ⚠⚠ **Столбцы исполнения — той же дорогой, и по той же причине.** После
        # отправки `mail_send_mark` зовёт `intention_mail_done`, а та читает из
        # строки `intention_id` и `gallery_file_id`: закрыть обещание и запомнить
        # снимок. Не выбери их запрос — обе отметки лягут на нули и **молча не
        # сделают ничего**: письмо ушло, обещание осталось открытым, снимок числится
        # непоказанным — и следующее обещание отправит его второй раз.
        #
        # Так и было на проде 31.10.2026: письмо ушло кругом в 09:49, обещание
        # висело открытым, `companion_gallery_file` пустовала. Кнопка человека при
        # этом отмечала верно — она берёт строку целиком (`_mail_row`), и беда жила
        # только у круга. Третий раз та же грабля: `reply_to`, `message_id`, эта.
        #
        # ⚠⚠ **Номер снимка выбирают три пула, а номер обещания — один.** Снимок
        # выпадает жребием и ответу, и приставанию (`mail_shot.py`); не выбери его
        # запрос у них, письмо ушло бы текстом при назначенном кадре — и ровно так
        # же молча. Обещание же есть только у своего пула.
        return talk + (', m.gallery_file_id' if self.pool.shot else '')

    def join(self) -> str:
        """Склейки сверх анкеты."""
        return ''

    def join_args(self, site_id: int) -> tuple:
        """Значения склеек: в запросе они идут первыми."""
        return ()

    async def where(self, site_id: int) -> str:
        """Условия сверх общих — с ведущим `AND`."""
        return ''

    def order(self) -> str:
        """Порядок **до** общего — с хвостовой запятой."""
        return ''

    def cooling(self, site_id: int) -> list[str]:
        """Кому сейчас писать нельзя."""
        # ⚠⚠ **Остывшие получатели выпадают из очереди, а не отсеиваются после.**
        #
        # Круг берёт из пула **одно** письмо за заход. Отсей мы остывшего после
        # выборки — заход кончился бы ничем, и сайт молчал бы всю минуту, имея
        # сорок девять писем другим людям. Тот же довод и то же решение, что у паузы
        # пары строкой выше.
        #
        # ⚠ Список берём у `mail_wait`, а не считаем здесь: его же читает набор пула,
        # и две копии правила разошлись бы на первой правке.
        # ⚠⚠ Остуда — **своего пула** (`mail_wait._cool_key`): рассылка не имеет
        # отношения к письмам фаворитам (владелец 29.11.2026).
        return mail_wait_uids(site_id, self.pool.table)

    async def idle(self, site_id: int) -> str:
        """Своя причина простоя, если общие не подошли."""
        return ''

    async def cards(self, site_id: int, rows: list[dict]) -> dict[int, str]:
        """Своя причина ожидания у карточек страницы: `{номер письма: причина}`."""
        return {}

    async def next(self, site_id: int) -> dict | None:
        """Самое давнее неотправленное письмо. Порядок — очередь, а не стопка."""
        table = self.pool.table
        # ⚠⚠⚠ **`m.name` выбирается безусловно и прямо в списке — это четвёртый раз
        # той же грабли.** Имя адресата читает `_history_write`: из него собирается
        # правая половина ключа собеседника у соседа (`companion_name`). Нет имени —
        # `companion_name` законно скатывается на номер, ключ выходит `207556_207556`
        # вместо `207556_christopher_buchas`, и сосед **заводит новую пару**: письмо
        # ушло, строка в истории есть, а разговор у агента остался без неё.
        #
        # Так и было на проде 01.11.2026, Diana → Christopher Buchas: письмо уехало
        # в 11:19:07, история легла записью `207556_207556` рядом с живой
        # `207556_christopher_buchas`. Ни ошибки, ни пустой строки — ровно то же
        # молчание, что у трёх прежних случаев в таблице сторожа.
        #
        # ⚠ Безусловно, а не куском под свою таблицу: `name` есть у **всех шести**
        # пулов (сверено со схемой), и условная добавка ждала бы пятого читателя.
        #
        # ⚠⚠ Отметки свои столбцы носят кусками (`select`) потому, что у прочих
        # пулов их нет вовсе и запрос упал бы «Unknown column». С именем наоборот:
        # условие здесь было бы лишним различением там, где различия нет.

        # ⚠⚠ Отметки свои столбцы носят кусками (`select`) потому, что у прочих
        # пулов их нет вовсе и запрос упал бы «Unknown column». С именем наоборот:
        # условие здесь было бы лишним различением там, где различия нет.
        where = await self.where(site_id)
        cooling = self.cooling(site_id)
        # ⚠ Анкета, выбравшая свой суточный предел писем не-контактам, выпадает из
        # очереди до конца суток (`mail_wait.MAIL_WAIT_GIRL_KEY`): иначе жгла бы
        # попытку за попыткой. Числа — свои, в запрос текстом безопасно.
        #
        # ⚠⚠ **Пауза — этого пула, а не общая** (решение владельца 26.11.2026).
        # Отказ рассылки держит рассылку; письма избранным пробуют сами и встают на
        # паузу только на своём отказе (`mail_wait._girl_key`). До того отметка была
        # одна, и 21 анкета, выбравшая предел рассылкой к 08:00 UTC, не предложила
        # сайту ни одного письма избранным до полуночи. Читается для **всех** пулов:
        # ответу и обещанию такой отказ не приходит (они пишут контактам), а придёт —
        # пул не будет долбить сайт тем же письмом каждые пять секунд.
        #
        # ⚠⚠ **Пауза держит только пробованное** (правило владельца 28.11.2026):
        # каждая карточка хоть раз предлагается сайту сама. Отказ пришёл другому
        # письму той же анкеты, а это — например, контакту, которому предел
        # не-контактов не мешает; «сайт не принимает» без единой своей попытки
        # было бы неправдой. Непробованное (`try_at IS NULL`) идёт мимо паузы,
        # своим отказом получает отметку попытки и встаёт под паузу дальше.
        #
        # ⚠⚠ **Только у фаворитов и ответов** (`SEND_COOL_OWN_TRY`). Обход пускал
        # и рассылку: 21 тысяча черновиков незнакомым шла к сайту по разу каждый,
        # и после выкладки 27.11.2026 отказов «не-контакт» стало 200–530 в час
        # против 0–7 — сайт видит сотни заведомо отказанных писем от анкеты.
        # Рассылке чужая пауза анкеты честно говорит «не пройдёт».
        paused = mail_wait_girls(site_id, table)
        if paused:
            where += self._held('m.profile_id', ', '.join(str(int(one)) for one in paused))
        # ⚠⚠ **Фаворитам остуда — только пробованному** (правило владельца
        # 29.11.2026): пределы входящих у сайта считаются для холодных писем, а
        # контакту — избранному, ответившему — анкета пишет сколько угодно. Отказ,
        # полученный **другой** анкетой, этой ничего не говорит: непробованная
        # карточка идёт к сайту сама хоть раз и встаёт под остуду на своём отказе.
        if cooling:
            where += self._held('m.uid', ', '.join(['%s'] * len(cooling)))

        # ⚠⚠ **Непробованное — прежде пробованного, пробованное — по давности
        # попытки.** `m.id` первым делал очередь очередью на одну карточку: письмо,
        # которое временной причиной (не сведённой в паузу) не уходит, оставалось
        # первым и билось в него каждый тик, не пуская соседей. Замер прода
        # 26.11.2026: `favorite_mail` #2276 — повтор каждые 6 секунд. Отметку
        # попытки ставит одна дверь `mail_send.mail_send_try`; `NULL` — не
        # пробовали — идёт первым, как шло до правки.
        try:
            async with mysql_get_db_async() as db:
                await db.execute(
                    f'SELECT m.id, m.site_id, m.profile_id, m.uid, m.name, m.body,'
                    f' m.status, p.login, p.password, p.password_source{self.select()}'
                    f'  FROM {table} m'
                    f'  JOIN profile p ON p.id = m.profile_id{self.join()}'
                    f" WHERE m.site_id = %s AND m.status = 'draft' AND m.error = ''"
                    f'   AND p.enabled = 1{where}'
                    f' ORDER BY {self.order()}m.try_at IS NOT NULL, m.try_at, m.id LIMIT 1',
                    (*self.join_args(site_id), int(site_id), *cooling))
                row = await db.fetchone()
        except Exception as e:
            logger_info(f'[dating] очередь отправки {table} не спросилась: {e}')

            return None

        return dict(row) if row else None

    def _held(self, column: str, holes: str) -> str:
        """Кого держит пауза: всех либо, у пулов со своей пробой, только пробованных."""
        if self.pool.own_try:
            return f' AND (m.try_at IS NULL OR {column} NOT IN ({holes}))'

        return f' AND {column} NOT IN ({holes})'


class DatingSendQueueReply(DatingSendQueue):
    """Ответы на письма."""

    def select(self) -> str:
        # ⚠⚠⚠ **Номер письма, на которое отвечаем, — у ответов обязателен.**
        #
        # Он уезжает в `ReplyForMessageId`, и без него сайт показывает наш ответ
        # **отдельным письмом**: собеседник не понимает, на что ему отвечают. Кнопка
        # человека (`mail_reply_send`) его передавала всегда, а этот запрос поля не
        # выбирал вовсе — то есть **всё, что уходило кругом, шло не ответом**. Найдено
        # 26.09.2026 при разведке панели: она числила неотвеченными письма, на которые
        # ответ ушёл сутки назад.
        #
        # ⚠ Он же нужен и панельному пути: `MessageId` формы — это тот самый номер.
        return ', i.message_id AS reply_to' + super().select()

    def join(self) -> str:
        return '  LEFT JOIN mail_in i ON i.id = m.mail_in_id'

    async def where(self, site_id: int) -> str:
        # ⚠⚠ **Ответ ждёт столько, сколько его писал бы человек.**
        #
        # Собеседник видит два времени рядом — своё письмо и наш ответ, — и четыреста
        # слов через четыре минуты выдают автомат вернее любого текста. Срок считает
        # `reply_delay.py` по длине письма и отсчитывает его **от входящего**.
        #
        # ⚠ Условием в запросе, а не отсевом после: круг берёт **одно** письмо за
        # заход, и отсев после выборки оставил бы сайт молчать всю задержку, хотя
        # следующий ответ давно готов. Тот же довод, что у паузы строкой выше.
        #
        # ⚠ Два пула из четырёх: рассылка и приставание пишутся первыми, входящего
        # у них нет, и сравнивать собеседнику нечего. У обещания сравнивать есть —
        # оно само сказало «напишу скоро» (`reply_delay.py`).
        return await reply_delay_hold_sql(site_id, table=self.pool.table)

    async def idle(self, site_id: int) -> str:
        # ⚠ **Причина: письмо ещё «пишется».** Задержка по длине текста
        # держит готовое письмо, пока не наберётся время, которое человек потратил
        # бы на эти слова. Пул при этом полон и без ошибок — то есть снова
        # состояние, неотличимое от поломки, пока оно не названо.
        #
        # ⚠ Пулов здесь два, как и у самой задержки: ответ и обещание агента. Без
        # второго человек видел бы полный пул обещаний и молчащую отправку без
        # всякого объяснения — ровно та беда, ради которой строка и писалась.
        return await _replies_wait(site_id, self.pool.table)


class DatingSendQueueFavorite(DatingSendQueue):
    """Письма избранным."""

    def select(self) -> str:
        return super().select() + ', m.template_id, m.author'

    async def where(self, site_id: int) -> str:
        # ⚠ **Письма избранным уходят только от анкеты, которая сейчас в сети.**
        #
        # Это возобновление затихшего разговора: человек видит письмо, пока сидит на
        # сайте, и отвечает сразу — а отвечает он девушке, которой там нет. Хуже того,
        # набор пула уже отобрал тех, кто **сейчас** онлайн (`favorite_mail`), и
        # отправка в её отсутствие рассылала бы вчерашний отбор случайным людям.
        #
        # ⚠ **У рассылки и ответов этого условия нет, и это не недосмотр.** Письмо
        # рассылки уходит незнакомому, ответ — тому, кто написал сам и ждёт; ни то, ни
        # другое не обещает, что девушка на сайте прямо сейчас. Здесь обещает: письмо
        # написано под сиюминутный разговор.
        # ⚠ И не сверх смены: там анкета только отвечает (`schedule_overtime.py`).
        online = " AND p.status = 'online'" + schedule_overtime_sql('p')

        # ⚠⚠ **Пауза между письмами пары — здесь, а не только в наборе.**
        #
        # Настройки `favorite_mail_gap` и `favorite_mail_gap_max` говорят: одной
        # анкете одному человеку не писать чаще, чем раз в срок, а сам срок паре
        # бросается жребием между ними (решение владельца 26.11.2026; до того срок
        # висел на отправительнице, и было это не от бедности — 21 сентября Елена
        # отправила четыре письма четверым за восемь минут, 18:29–18:37. Плату за
        # возврат к ключу-паре — ту же прыть одной анкеты по разным мужчинам —
        # владелец принял).
        #
        # Проверяй срок только набором пула — правило осталось бы на
        # бумаге: черновики лежат готовыми, а уносит их этот круг по письму за раз.
        #
        # ⚠ Приезжает оно **списком занятых пар**, а не сроком в условии: жребий
        # бросается в одном месте и на Python, второй его записи на языке MySQL быть
        # не должно (`favorite_mail_pairs_busy_sql`).
        #
        # ⚠ **Условием в запросе, а не отсевом после.** Круг берёт из пула **одно**
        # письмо за заход; отсей мы пару в паузе после выборки, заход кончился бы
        # ничем — и сайт молчал бы всю паузу, хотя писать готовы двенадцать других.
        # Условие же просто отдаёт следующее письмо следующей свободной паре.
        #
        # ⚠ Правило живёт в `favorite_mail.py` и отсюда только спрашивается: там же
        # его читает набор пула, и две копии разошлись бы на первой правке.
        return online + await favorite_mail_pairs_busy_sql(site_id)

    async def idle(self, site_id: int) -> str:
        # ⚠ **Причина простоя: пауза пары.** Пул полон,
        # ошибок нет, а круг уходит ни с чем: у каждого черновика ещё висит срок
        # его пары. Без этой строки человек видел бы полный пул и молчащую отправку
        # — состояние, которое читается как поломка, а на деле работает ровно так,
        # как настроено.
        return await _pairs_wait(site_id)

    async def cards(self, site_id: int, rows: list[dict]) -> dict[int, str]:
        busy = await _pairs_busy(site_id)
        offline = await _cards_offline(rows)

        wait = {}
        for row in rows:
            profile_id = int(row.get('profile_id') or 0)
            held = busy.get((profile_id, str(row.get('uid') or '')))
            if held:
                wait[int(row.get('id') or 0)] = f'пауза пары ещё {mail_wait_when(int(held["left"]))}'
            elif profile_id in offline:
                wait[int(row.get('id') or 0)] = 'анкета не в сети'

        return wait


class DatingSendQueueMailing(DatingSendQueue):
    """Рассылка незнакомым."""

    # ⚠⚠ **Рассылка идёт по девушкам по очереди, а не по номеру письма.**
    #
    # Пул набирается пачками на анкету, и `ORDER BY m.id` уносил подряд письма
    # той, чьи черновики легли раньше: за 12 часов 23.11.2026 у Nadezhda ушло 17,
    # у Natalia 5 при полном пуле у обеих. Первой теперь идёт анкета, чья
    # последняя рассылка самая давняя (не писавшая за сутки — раньше всех), и
    # внутри неё — самое старое письмо.
    #
    # ⚠ Отметка берётся **одной выборкой на сайт** за сутки (индекс
    # `idx_dating_mailing_pool`), а не подзапросом на каждый черновик: круг
    # спрашивает очередь каждые несколько секунд.
    def join(self) -> str:
        return ('  LEFT JOIN (SELECT profile_id, MAX(sent_at) AS last_at'
                "    FROM mailing WHERE site_id = %s AND status = 'sent'"
                '     AND sent_at > NOW() - INTERVAL 1 DAY'
                '   GROUP BY profile_id) turn ON turn.profile_id = m.profile_id')

    def join_args(self, site_id: int) -> tuple:
        return (int(site_id),)

    def order(self) -> str:
        return 'turn.last_at IS NOT NULL, turn.last_at, '

    async def where(self, site_id: int) -> str:
        # ⚠⚠ **Рассылка не уходит тому, кто за это время ответил письмом.**
        #
        # Холодное обращение кончается его письмом: дальше разговор ведёт
        # «приставание» (`favorite_mail`), которое пишет по переписке, а рассылка
        # пишет как незнакомой. Набор пула это правило уже знает — и его одного мало
        # **по устройству**: между сочинением и отправкой у рассылки проходят часы.
        #
        # Живой случай 04.10.2026, Yulia ↔ Riano: письмо сочинено в 13:21:33, его
        # письмо пришло в 13:25:41, ответ на него ушёл в 13:30:54 — а рассылка уехала
        # в 14:10:04, следом за ответом и в ту же нить.
        #
        # ⚠ **Условием в запросе, а не отсевом после.** Круг берёт из пула **одно**
        # письмо за заход; отсей мы такое после выборки — заход кончился бы ничем, и
        # сайт молчал бы весь срок, имея сорок девять писем незнакомым. Тот же довод и
        # то же решение, что у остуды выше и паузы пары.
        #
        # ⚠ Правило живёт в `pool_pair.py` и отсюда только спрашивается: его же читают
        # набор пула, уборка и кнопка, и четыре копии разошлись бы на первой правке.
        return pool_mail_answered_where('m')

    def cooling(self, site_id: int) -> list[str]:
        # ⚠ Рассылке — ещё и те, кому письмо дошло за последний час: удача выбирает
        # его часовую норму, и следующая анкета упиралась бы в отказ
        # (`mail_wait.MAIL_WAIT_FRESH_KEY`). Прочим пулам — нет: там ждут ответа.
        return sorted({*super().cooling(site_id), *mail_wait_fresh_uids(site_id)})

    async def idle(self, site_id: int) -> str:
        # ⚠ **Причина простоя: все письма пула — тем, кто уже ответил письмом.**
        # Такие рассылка не уносит вовсе (`where`), а подметает их круг набора — то
        # есть раз в свой срок, не раньше. До уборки пул выглядит полным и живым, и без
        # этой строки молчание читалось бы как поломка.
        return await _answered_wait(site_id)


class DatingSendQueueIntention(DatingSendQueue):
    """Письма по обещаниям агента."""

    def select(self) -> str:
        return ', m.intention_id' + super().select()

    async def where(self, site_id: int) -> str:
        # ⚠ Обещание само сказало «напишу скоро» — задержка у него та же, что у ответа.
        return await reply_delay_hold_sql(site_id, table=self.pool.table)

    async def idle(self, site_id: int) -> str:
        return await _replies_wait(site_id, self.pool.table)


_QUEUES = {
    'mail_reply': DatingSendQueueReply,
    'favorite_mail': DatingSendQueueFavorite,
    'mailing': DatingSendQueueMailing,
    'intention_mail': DatingSendQueueIntention,
}


def send_queue(table: str) -> DatingSendQueue | None:
    """Очередь пула; `None` — такого пула писем нет."""
    pool = mail_pool(table)

    return _QUEUES[pool.table](pool) if pool else None


async def send_queue_next(site_id: int, table: str) -> dict | None:
    """Следующее письмо пула или `None`: пул неизвестен, пуст либо всё ждёт."""
    queue = send_queue(table)

    return await queue.next(site_id) if queue else None


async def send_queue_idle(site_id: int, table: str) -> str:
    """Почему очередь пуста: черновиков нет вовсе или все с прежней ошибкой."""
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f"SELECT COUNT(*) AS total, SUM(error <> '') AS failed"
                f'  FROM {table} WHERE site_id = %s AND status = %s',
                (int(site_id), 'draft'))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] разбор простоя отправки не удался: {e}')

        return ''

    total = int(row.get('total') or 0)
    if not total:
        return 'пул пуст: отправлять нечего'

    if int(row.get('failed') or 0) >= total:
        return ('все письма с ошибкой — круг такие не берёт, '
                'их досылают кнопкой')

    # ⚠ **Четвёртая причина простоя, и она появилась вместе с остудой.** Пул полон,
    # ошибок нет, девушки свободны — а получателям сайт сейчас писать не даёт. Без
    # этой строки человек видел бы полный пул и молчащую отправку, то есть то же
    # самое состояние, которое прежде означало поломку.
    left = await _cooling_wait(site_id, table)
    if left:
        return left

    left = await _girls_limit_wait(site_id, table)
    if left:
        return left

    return await send_queue(table).idle(site_id)


async def _answered_wait(site_id: int) -> str:
    """Все ли письма рассылки — тем, кто уже ответил письмом. Пусто — не все.

    ⚠ Спрашивает **тем же условием**, которым отбирает круг
    (`pool_mail_answered_where`): ответ «почему стоим» обязан считаться тем же
    кодом, что решает за круг, иначе он объяснит не тот простой.
    """
    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT COUNT(*) AS free FROM mailing m'
                "  WHERE m.site_id = %s AND m.status = 'draft' AND m.error = ''"
                + pool_mail_answered_where('m'), (int(site_id),))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] ответившие письмом не спросились: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    return ('все письма пула — тем, кто уже ответил письмом: таким рассылка не '
            'уходит, с ними работает «приставание». Черновики уберёт следующий '
            'заход набора')


async def _pairs_wait(site_id: int) -> str:
    """Все ли пары черновиков пула избранных сейчас в паузе. Пусто — не все.

    ⚠ Спрашивает **тем же условием**, которым отбирает круг
    (`favorite_mail_pairs_busy_sql`): ответ «почему стоим» обязан считаться тем
    же кодом, что решает за круг, иначе он объяснит не тот простой.
    """
    free = await favorite_mail_pairs_busy_sql(site_id)
    if not free:
        return ''

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT COUNT(*) AS free FROM favorite_mail m'
                "  WHERE m.site_id = %s AND m.status = 'draft' AND m.error = ''"
                + free, (int(site_id),))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] пауза пар не спросилась: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    # ⚠ Называем **промежуток**, а не выпавшую кому-то паузу: пар здесь много,
    # и срок у каждой свой. «Пауза 4–6 часов» отвечает на вопрос «долго ли
    # стоим», а чужая выпавшая пятёрка только сбила бы с толку.
    low, high = await favorite_mail_gap_range(site_id)

    return (f'у каждого черновика ещё не прошла пауза между письмами '
            f'{favorite_mail_gap_words(low, high)}')


async def _replies_wait(site_id: int, table: str = 'mail_reply') -> str:
    """Все ли письма пула ещё пишутся. Пусто — не все.

    ⚠ Спрашивает **тем же счётом**, которым отбирает круг (`reply_delay_hold`):
    ответ «почему стоим» обязан считаться тем же кодом, что решает за круг,
    иначе он объяснит не тот простой.

    ⚠ Называет **ближайший** срок, а не самый длинный: человек ждёт первого
    ушедшего ответа, а не последнего.
    """
    hold = await reply_delay_hold(site_id, table)
    if not hold:
        return ''

    try:
        async with mysql_get_db_async() as db:
            # ⚠ Имя пула уезжает в запрос текстом, поэтому берётся **только из
            # списка** `MAIL_SEND_DELAY_TABLES`: вызывающий тут свой, но
            # правило «имя таблицы не из доводов» общее на проект.
            await db.execute(
                f'SELECT COUNT(*) AS ready FROM {table}'
                " WHERE site_id = %s AND status = 'draft' AND error = ''",
                (int(site_id),))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] задержка пула {table} не спросилась: {e}')

        return ''

    # ⚠ Считаем **вычитанием**, а не вторым запросом с `NOT IN`: держащий список
    # уже в руках, и в нём ровно те же черновики, что считает этот `COUNT` —
    # отбор у них один (`reply_delay_hold`). Свободен хоть один — объяснять
    # нечего, круг унесёт его тем же заходом.
    if int(row.get('ready') or 0) > len(hold):
        return ''

    return reply_delay_why(min(hold.values()))


async def _girls_limit_wait(site_id: int, table: str) -> str:
    """Все ли письма пула — от анкет на суточном пределе сайта. Пусто — не все.

    ⚠ Спрашивает **тем же списком**, которым отбирает круг (`mail_wait_girls`):
    ответ «почему стоим» обязан считаться тем же кодом, что решает за круг.
    Заведено 26.11.2026: 22 ручных письма Diana стояли полным пулом, а шапка
    молчала — причина была видна только в журнале воркера.
    """
    paused = mail_wait_girls(site_id, table)
    if not paused:
        return ''

    holes = ', '.join(['%s'] * len(paused))

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f'SELECT COUNT(*) AS free FROM {table}'
                f" WHERE site_id = %s AND status = 'draft' AND error = ''"
                + (f'   AND (try_at IS NULL OR profile_id NOT IN ({holes}))'
                   if table in SEND_COOL_OWN_TRY else f'   AND profile_id NOT IN ({holes})'),
                (int(site_id), *paused))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] пауза анкет по пределу сайта не спросилась: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    left = mail_wait_girls_left(site_id, table)
    when = f' — ещё {mail_wait_when(left)}' if left else ''

    return (f'{MAIL_WAIT_GIRL_HEADER} до конца суток '
            f'({len(paused)} анк. получили отказ в этом пуле): ждём сброса в 00:00 UTC{when}. '
            f'Письма целы и уйдут сами')


async def _cooling_wait(site_id: int, table: str) -> str:
    """Все ли адресаты пула сейчас остывают. Пусто — не все.

    ⚠ Спрашивает **тем же списком**, которым отбирает круг (`mail_wait_uids`):
    ответ «почему стоим» обязан считаться тем же кодом, что решает за круг.
    """
    cooling = mail_wait_uids(site_id, table)
    if not cooling or not mail_pool(table):
        return ''

    # ⚠ Список подстановок собирается отдельной строкой, а не `%`-форматированием
    # запроса: в запросе есть и свои `%s`, и формат съел бы их первыми.
    holes = ', '.join(['%s'] * len(cooling))

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                f'SELECT COUNT(*) AS free FROM {table}'
                f" WHERE site_id = %s AND status = 'draft' AND error = ''"
                + (f'   AND (try_at IS NULL OR uid NOT IN ({holes}))'
                   if table in SEND_COOL_OWN_TRY else f'   AND uid NOT IN ({holes})'),
                (int(site_id), *cooling))
            row = dict((await db.fetchone()) or {})
    except Exception as e:
        logger_info(f'[dating] остуда адресатов не спросилась: {e}')

        return ''

    if int(row.get('free') or 0):
        return ''

    return (f'сайт сейчас не даёт писать ни одному адресату пула: у них выбран '
            f'предел входящих ({len(cooling)} чел. остывают). Письма целы — '
            f'уйдут, когда предел отпустит')


async def _cards_offline(rows: list[dict]) -> set[int]:
    """Каких анкет из строк нет в сети. То же `p.status = 'online'`, что стоит
    в выборке пула: круг офлайн-анкету не берёт, и ждать ей не у чего."""
    ids = sorted({int(row.get('profile_id') or 0) for row in rows} - {0})
    if not ids:
        return set()

    try:
        async with mysql_get_db_async() as db:
            await db.execute(
                'SELECT id FROM profile WHERE id IN (%s)'
                " AND status <> 'online'" % ', '.join(['%s'] * len(ids)),
                tuple(ids))

            return {int(one['id']) for one in await db.fetchall() or []}
    except Exception as e:
        logger_info(f'[dating] сеть анкет карточек не спросилась: {e}')

        return set()
