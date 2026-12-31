"""Разговор с собеседником: спросить агента и отправить сказанное в чат.

**Роли не равны.** На этом сайте разговор начинает мужчина — он платит за
сообщения и ведёт беседу; женская анкета отвечает. Поэтому и поводы написать
разные:

| Роль | Когда пишет |
|------|-------------|
| `lady` | пришло сообщение без ответа |
| `man`  | то же **плюс** тишина в диалоге дольше `ANSWER_NUDGE_SEC` |

Второе правило нужно, потому что молчание — законный ответ агента: женская анкета
может промолчать, и для собеседника это выглядит как «не ответила». Инициатор
должен спросить что-то ещё, иначе разговор умрёт на первой же паузе. Знать, что
там было намеренное молчание, ему незачем — он видит только тишину.

Отвечает агент анкеты (`agent`), а не этот модуль: здесь только доставка —
взять неотвеченное, сходить в `/chat/ask`, отправить полученное в чат и проставить
пометку. Что именно сказать, решает workflow агента, и менять это надо там.

**Пустой ответ — это решение, а не сбой.** Агент может намеренно промолчать:
собеседник написал «ок», или разговор окончен, или workflow решил не отвечать.

Молчание отмечается **попыткой** (`message.answer_tried_at`), а не пометкой
«отвечено». Разница важная. «Отвечено» значит «мы отправили ответ», и ставить его
на молчание — обманывать оператора: в панели диалог выглядит закрытым, хотя в нём
нет ни слова от нас. А спрашивать агента про то же сообщение каждую минуту —
сжигать деньги на LLM. Отметка попытки решает и то, и другое: сообщение остаётся
без ответа, но повторно агента спросят не раньше `ANSWER_RETRY_SEC`.

**Кому отвечать — задаётся у анкеты** (`profile_.auto_answer_only`): номера
собеседников через запятую, пусто — всем. Это не украшение: каждый ответ стоит
денег дважды — прогон LLM и платное сообщение на сайте, — а у анкеты с сотнями
диалогов «отвечать всем» превращается в рассылку. Проверено на живой учётке:
включённый без ограничения автоответ за четыре минуты написал шести собеседницам.

**Права берутся у того, кто нажал.** Внутренний вызов идёт с заголовком авторизации
исходного запроса: ответ делается от имени человека, а не от безымянного служебного
токена, который пришлось бы где-то хранить.
"""


from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from logging_.logging_ import logger_info

from src.rhapsody.rhapsody_api import (rhapsody_api_chat_delivered)
from src.dating.log import log_write
from src.dating.answer_ask import ANSWER_LANGUAGE, _agent_ask, _me_name
from src.dating.answer_required import (_missed, _required, _required_release,
                                        _required_trim)
from src.dating.answer_waiting import (ANSWER_NEAR_TRIES, _anyway_first, _late_lift,
                                       _near_tries, _only_parse, _silent_mark,
                                       _tried_lift, _tried_mark, _tried_row,
                                       _waiting_find, _waiting_tail)
from src.dating.chat_quick import chat_quick_bridge
from src.dating.chat_intention import (chat_intention_delivered,
                                       chat_intention_done)
from src.dating.companion_gallery import companion_gallery_sent
from src.dating.photo_gift import (PHOTO_GIFT_DONE_PREFIX, photo_gift_attach,
                                   photo_gift_open)
from src.dating.photo_intim import photo_intim_after_answer
from src.dating.chat_request import CHAT_REQUEST_WAIT_SEC
from src.dating.chat_reply import (chat_reply_drop, chat_reply_expired, chat_reply_failed,
                                   chat_reply_invited, chat_reply_invited_rows,
                                   chat_reply_put, chat_reply_refused, chat_reply_sent,
                                   chat_reply_waiting)
from src.dating.companion_card import (companion_name_known)
from src.dating.companion_ref import companion_ref_foreign, companion_title
from src.dating.invited_seen import invited_seen
from src.dating.block import block_add, block_deny
from src.dating.chat_child import CHAT_CHILD_LINES
from src.dating.chat_history import chat_history_her_line, chat_history_said_before
from src.dating.chat_panel import CHAT_PANEL_PREFIX
from src.dating.online import online_sure, online_wrote_recently
from src.dating.site.site_registry import site_registry_chat
from src.dating.send import send_message

# Сколько диалогов отвечаем за раз. Каждый — прогон workflow, и полсотни разом
# превратили бы кнопку в получасовое ожидание.
ANSWER_LIMIT = 5


# Роль, которая ведёт разговор: пишет первой и возвращается после тишины.
ANSWER_ROLE_LEAD = 'man'


# Сколько ждём решения по ушедшему приглашением ответу, секунд.
#
# ⚠⚠ Берётся **у самого понятия запроса** (`chat_request.py`), а не задаётся
# своим числом: того же срока ждёт инициатива, и три числа на один вопрос
# разошлись бы при первой правке. У круга инициативы его взять нельзя — он сам
# читает этот модуль, и импорт замкнул бы круг.
ANSWER_INVITE_WAIT_SEC = CHAT_REQUEST_WAIT_SEC


# ── Долей жребия здесь больше нет, и возвращать их сюда не надо ─────────────
#
# Три доли — имя в письме, вопрос в конце, рассказ о себе — ехали отсюда
# переменными `dice_mail_name_percent`, `dice_mail_question_percent`,
# `dice_mail_story_percent`, а их значения крутились настройками сайта
# (`favorite_mail_*_percent`). 22.10.2026 они **целиком переехали к соседу**:
# доли стоят числами в описании шага «Жребий» (`dating_talk`), настройки сняты с
# реестра, объявления входящих — с workflow.
#
# ⚠⚠ Довод прежнего разделения («сколько писем с именем — дело сайта») не
# подтвердился ни разу: ни один из трёх живых сайтов эти ручки не крутил, и на
# проде все три стояли умолчаниями. Цена же была постоянной — грань разнообразия
# стоила четырёх мест (реестр, код панели, объявление переменной, промпт), и
# расходиться они могли молча. Теперь доля лежит там же, где варианты, которые
# она делит.
#
# ⚠⚠ Умолчания переехали **числами**, а не заново придуманными: 10, 25 и 40 —
# ровно то, что панель слала с прода, где настройки не задавал никто.
#
# ⚠ Снятие стоит прода при обратном порядке: сторож соседа
# (`chat.py:_variables_allowed`) считает **имена** присланного, и любое
# необъявленное роняет `/chat/ask` целиком — все четыре ветки `dating_talk`,
# включая обычный ответ в чат. Сперва эта правка, потом объявления у соседа.


@dataclass
class DatingAnswerRun:
    """Один заход ответов анкеты: что известно заранее и что вышло."""

    profile: dict
    presence: dict
    agent_id: int
    # Собеседники, чьё задание висит в очереди панели (Catch Up).
    queued: set
    asked: int = 0
    sent: int = 0
    silent: int = 0
    offline: int = 0
    invited: int = 0
    drafted: int = 0
    retry: bool = False
    errors: list = field(default_factory=list)

    @property
    def profile_id(self) -> int:
        return int(self.profile['id'])

    @property
    def me(self) -> str:
        # Имя анкеты для журнала: строки всех анкет там вперемешку, и «→ Semen» без
        # отправителя не говорит, кто ответил.
        return _me_name(self.profile)

    @property
    def language(self) -> str:
        return str(self.presence.get('answer_language') or ANSWER_LANGUAGE)


@dataclass
class DatingAnswerTurn:
    """Один повод на пути через шаги: каждый шаг дописывает своё."""

    run: DatingAnswerRun
    row: dict
    uid: str
    name: str
    who: str
    ready: dict | None = None
    message_id: int = 0
    answer: str = ''
    gift: dict = field(default_factory=dict)
    photo: dict | None = None
    near_ok: bool = False
    upto: int = 0
    result: dict = field(default_factory=dict)


async def answer_run(profile: dict, presence: dict, agent_id: int,
                            limit: int = ANSWER_LIMIT) -> dict:
    """Отвечает тем, чьё сообщение осталось без ответа.

    Args:
        profile: строка `profile`.
        presence: настройка сайта — из неё берётся отправка.
        agent_id: агент анкеты, который сочиняет ответ.
        limit: сколько диалогов обработать за раз.

    Returns:
        dict: `asked` — сколько раз спросили агента, `sent` — сколько ответов
        ушло, `silent` — сколько раз агент промолчал, `offline` — сколько
        собеседников вышли из чата, `invited` — сколько ушло приглашением и
        ждёт согласия, `drafted` — сколько ответов написано впрок, `errors` —
        что не вышло.

    ⚠ `asked` и `sent` больше не равны даже в удачном заходе: ответ пишется
    одним кругом, а уходит другим — тем, что застал собеседника в сети.
    """
    profile_id = int(profile['id'])
    only = _only_parse(profile.get('auto_answer_only'))
    lead = str(profile.get('role') or '') == ANSWER_ROLE_LEAD
    # ⚠⚠ **Судьбу ждущих приглашений разбираем до отбора, а не после.**
    # Принявший согласие собеседник открыл чат — значит пара снова живая, и
    # следующий повод к ней придёт обычной репликой. Разбери мы это после, пара
    # простояла бы лишний заход «позванной».
    await _invited_check(profile, presence)

    # ⚠ Порог обязательности спрашиваем **до** отбора: он в нём и участвует —
    # «отвечать всегда» не должно упираться в порог свежести.
    anyway_first = await _anyway_first(int(profile.get('site_id') or 0))
    # ⚠⚠ Обязательные ответы сайта — задания Catch Up у Luxee: пока одно висит,
    # панель запирает отправку во все прочие диалоги (код 485). Они идут первыми,
    # и молчать в них судье нельзя (решение владельца 19.11.2026).
    required = await _required(profile, presence)
    required = await _required_trim(profile, presence, required)
    queued = set(required)
    # ⚠ Пропущенные чаты сайта («No reply», `chat_missed.py`) — тоже обязательные,
    # но **после** обрезки повторов: та про очередь Catch Up и пары, где
    # последней сказала она; должный ответ — только где последним остаётся он.
    required = required | await _missed(profile)
    waiting = await _waiting_find(profile_id, limit, only, lead, required)
    if not waiting:
        await log_write(profile_id, 'info',
                               'Продолжать разговор пока не нужно' if lead
                               else 'Неотвеченных сообщений нет')
        return {'asked': 0, 'sent': 0, 'silent': 0, 'offline': 0,
                'invited': 0, 'drafted': 0, 'errors': []}

    await log_write(profile_id, 'info', f'Поводов написать: {len(waiting)}')

    run = DatingAnswerRun(profile, presence, agent_id, queued)

    for row in waiting:
        turn = await _turn(run, row)
        # Шаги по порядку; любой вправе остановить повод — тогда он ждёт следующего круга.
        if await _written(turn) and await _reachable(turn) and await _shot_ready(turn):
            await _carry(turn)
            await _settle(turn)

    await log_write(
        profile_id, 'ok',
        f'Ответы: спрошено {run.asked}, написано {run.drafted}, отправлено {run.sent}, '
        f'промолчал {run.silent}, нет в чате {run.offline}'
        + (f', приглашением {run.invited}' if run.invited else '')
        + f', ошибок {len(run.errors)}')

    return {'asked': run.asked, 'sent': run.sent, 'silent': run.silent, 'offline': run.offline,
            'invited': run.invited, 'retry': run.retry,
            'drafted': run.drafted, 'errors': run.errors}


# ── Шаги одного повода ───────────────────────────────────────────────────────


async def _turn(run: DatingAnswerRun, row: dict) -> DatingAnswerTurn:
    """Кому отвечаем: номер и имя собеседника."""
    uid = str(row['sender_uid'])
    # Имя **с номером**: имена собеседников повторяются десятками («три Natalia
    # в списке — обычное дело»), и по одному имени в журнале не понять, с кем
    # разговор.
    # ⚠⚠⚠ Имя спрашиваем **у карточки**, а реплику берём запасным путём:
    # `sender_name` приходит пустым почти всегда (42110 входящих из 42520 на
    # проде 01.11.2026), а карточка знает имя у **всех** собеседников. Пока
    # имя бралось отсюда, слепли трое разом: ключ собеседника у соседа
    # вырождался в `207556_207556` и расщеплял разговор надвое, сторож чужих
    # имён не узнавал настоящего адресата, а журнал писал `#207556`.
    name = await companion_name_known(run.profile.get('site_id'), uid,
                                      row['sender_name'])
    who = f'{name} {uid}' if name else f'#{uid}'

    return DatingAnswerTurn(run, row, uid, name, who)


async def _written(turn: DatingAnswerTurn) -> bool:
    """Есть ли текст ответа: готовый черновик либо новый вопрос агенту."""
    run, row, uid, name, who = turn.run, turn.row, turn.uid, turn.name, turn.who
    profile, presence = run.profile, run.presence
    profile_id, me = run.profile_id, run.me

    # ⚠⚠ **Черновик уже есть — значит текст написан, и платить снова не за
    # что.** В этом вся затея: собеседник появился, а ответ ему уже лежит.
    # Прежде он ждал ещё круг и десяток секунд на LLM.
    #
    # Спрашиваем **по поводу** (`row['id']`), а не по паре: написал он снова —
    # повод другой, черновика по нему нет, и мы сочиним свежий ответ, а не
    # отправим заготовленный на позавчерашнее.
    ready = await chat_reply_waiting(profile_id, int(row['id']))
    # ⚠⚠ Умолчание — защита от **прошлой** строки цикла (это обычная
    # переменная функции, а не цикла): без него переменная осталась бы от
    # предыдущего собеседника и отметила бы доставку чужим номером обмена.
    #
    # Готовый черновик берёт номер из строки пула — туда его положил
    # предыдущий заход, когда спрашивал агента (`chat_reply_put`,
    # `talk_message_id`). Второй раз агента не спрашиваем, и другого
    # источника у номера нет. Пусто в столбце (строка родилась до этой
    # правки либо агент тогда промолчал) — остаётся умолчание, и отметка
    # уйдёт в холостой ход `rhapsody_api_chat_delivered(0)`.
    message_id = int(ready.get('talk_message_id') or 0) if ready else 0

    if not ready:
        # ⚠⚠ **Вопрос — это слова собеседника, и только они.** Промпт у
        # соседа так и объявляет: «=== %companion_title% пишет ===
        # %prompt_user%». Клади мы туда задание («Продолжи разговор…»),
        # модель прочла бы нашу инструкцию как сказанное человеком, а шаг
        # записи положил бы её в переписку от его имени.
        #
        # Пусто — законный исход: последним говорили мы, он молчит.
        #
        # ⚠⚠⚠ **Берём ВЕСЬ хвост неотвеченного, а не одну последнюю
        # реплику.** Повод («последняя реплика диалога») — это про то, кому
        # писать; что именно он сказал — другой вопрос, и ответ на него
        # шире одной строки.
        #
        # Цена прежнего поведения измерена на проде: собеседник пишет
        # очередями, и `_answered_mark` закрывает **все** его реплики разом,
        # хотя агент видел только последнюю. Diana ↔ Mike, 27.09:
        #
        #     07:07 in  mmmmmm
        #     07:07 in  good and you??? how was your coffee???
        #     07:08 in  how did you sleep???      ← только это видел агент
        #     07:09 out coffee was perfect…
        #
        # Два вопроса из трёх не дошли ни до модели, ни в переписку — и
        # больше не дойдут никогда: строки помечены отвеченными. Таких пар
        # на установке восемь, в одной накопилось семнадцать реплик.
        question = await _waiting_tail(profile_id, uid, row)

        # ⚠ Молчит — значит заговариваем первыми, и сказать об этом надо
        # **флагом**, а не текстом вопроса. Флаг уводит заход веткой
        # «Инициатива», у которой задание «заговори» написано в промпте;
        # прежде ветку выбирал текст, и потому он был обязателен.
        first = not question

        # ⚠⚠ Сказанное оператором в панели до его реплики — соседу **до**
        # вопроса: иначе оно ждёт выдержку `chat_history_said` (10 минут),
        # и агент отвечает, не видя, на что тот отвечал (Luxee 65 ↔ 3146537,
        # 15.12.2026: «Idk i dont think so» → «what am I not thinking so
        # about?»).
        if question and row.get('created_at'):
            await chat_history_said_before(profile_id, uid, row['created_at'])

        # Попытку отмечаем до вопроса, а не после: прогон длится минуты, и
        # круг успел бы начаться заново, спросив агента о том же во второй раз.
        await _tried_mark(profile_id, uid)
        if row.get('direction') == 'out':
            await _tried_row(int(row['id']))

        # ⚠ Историю разговора спрашивать тут не нужно: обе — чат и письма —
        # берёт сам `_agent_ask`. Прежде её добывали три места перед вызовом,
        # и с появлением второго канала они разошлись бы.
        # ⚠ Чату решения прогона не нужны: снимок прикладывают к
        # **письму**, а реплика в чат вложений не носит вовсе.
        answer, error, message_id, _ = await _agent_ask(
            run.agent_id, question, run.language, profile,
            uid=uid, name=name,
            initiative=first)
        run.asked += 1
        if error:
            run.errors.append(f'{who}: {error}')
            await log_write(profile_id, 'fail',
                            f'Агент не ответил для {who}: {error}')
            return False

        if not answer and question:
            # ⚠⚠⚠ **На его реплику пустой ответ — сбой, а не молчание**
            # (владелец 09.12.2026: пропускать чаты нельзя). `answer_anyway`
            # всегда '1', судье путь молчания закрыт, и пустота значит, что
            # прогон не довёл дело. Отметку молчания **не ставим**: она
            # закрыла бы реплику навсегда. Повод остаётся в работе, и круг
            # спросит агента снова после выдержки попытки (`_tried_mark`).
            run.errors.append(f'{who}: агент вернул пустой ответ')
            await log_write(profile_id, 'fail',
                            f'{me} → {who}: агент вернул пустой ответ — '
                            f'спрошу снова')
            return False

        if not answer:
            # ⚠ Пусто бывает только у ветки «Инициатива» (вопроса нет):
            # заговорить первыми — не ответить, и тут молчание законно.
            #
            # ⚠ **Молчание — решение, и его надо запомнить.**
            #
            # Прежде ставилась только отметка попытки, а `is_answered`
            # оставался нулём: значок «нужен ответ» мигал вечно, а круг
            # спрашивал агента снова каждые пять минут — тот снова молчал, и
            # молчание стоило денег на LLM в цикле.
            #
            # `is_answered` для этого не годится: он означает «мы отправили
            # ответ», и диалог выглядел бы закрытым без единого нашего слова.
            # Поэтому своя метка — она же и время, для показа в переписке.
            run.silent += 1
            await _silent_mark(profile_id, uid)
            await log_write(profile_id, 'info',
                            f'{me} → {who}: агент решил не отвечать')
            if uid in run.queued:
                await _required_release(profile, presence, uid, 'агент промолчал')
            return False

        # ⚠⚠ **Сторож чужого имени, и стоит он до укладки в пул.**
        #
        # Беда, ради которой он заведён, была тихой: ответ грамотный, к месту,
        # по-английски — и с обращением «ok vadim» к человеку по имени Gerard.
        # Ни код ответа, ни журнал о ней не сказали; заметил её человек,
        # прочитав текст. Имя приходило из справочника соседа, потому что
        # своего мы не передавали.
        #
        # Передача имени дыру закрыла, но следующая правка промптов или
        # справочника на той стороне откроет её снова — и узнаем мы тем же
        # способом, случайно. Поэтому текст с чужим именем не уходит вовсе:
        # лучше промолчать, чем написать живому человеку не его именем.
        alien = companion_ref_foreign(answer, companion_title(name, uid))
        if alien:
            run.errors.append(f'{who}: в ответе чужое имя «{alien}»')
            await log_write(
                profile_id, 'fail',
                f'Не отправлено {me} → {who}: в ответе чужое имя «{alien}» — '
                f'«{answer[:120]}»')
            return False

        reply_id = await chat_reply_put(int(profile.get('site_id') or 0),
                                        profile_id, int(row['id']), uid,
                                        name, answer, message_id)
        run.drafted += 1
        ready = {'id': reply_id, 'body': answer}

    turn.ready, turn.message_id = ready, message_id
    turn.answer = str(ready['body'])

    return True


async def _reachable(turn: DatingAnswerTurn) -> bool:
    """Застанет ли реплика собеседника прямо сейчас."""
    run, uid = turn.run, turn.uid
    profile, presence = run.profile, run.presence
    profile_id = run.profile_id

    # ⚠ **Отправляем только тому, кто в сети.** Сайт либо отклонит сообщение,
    # либо примет его в пустоту, а повод написать никуда не денется: черновик
    # лежит и уйдёт, как только человек вернётся.
    #
    # Проверка стоит **после** сочинения, а не до, и это перемена: прежде
    # офлайн означал «даже не спрашиваем агента». Текст теперь готовится
    # заранее — ради этого всё и делалось.
    #
    # ⚠⚠⚠ Спрашиваем **`online_sure`**, а не `online_check`: здесь незнание
    # значит «не шлём». Мягкое правило соседней двери («не знаем — не
    # мешаем») написано для писем, а реплике в чат оно стоило вечного
    # стука: 08.11.2026 собеседник закрыл анкету сразу после первой
    # реплики, ленты «Все онлайн» у сайта в те часы не было, и круг
    # постучался к нему **199 раз за четыре часа**, получая «нет открытого
    # чата». Закрытая анкета не вернётся, и конца у этого не было бы.
    #
    # ⚠ Сайт-мессенджер (Luxee) — исключение: реплика ждёт его в диалоге,
    # а лента «Все онлайн» знает только сидящих сейчас (`reaches_offline`).
    #
    # ⚠⚠ Третья проверка — его собственная свежая реплика
    # (`online_wrote_recently`, довод и срок — у `ONLINE_WROTE_SEC`). Та же
    # проверка стоит и в самой отправке (`send.py`): одна без другой не
    # работает — 09.12.2026 первая дверь открылась, а вторая закрыла.
    if not site_registry_chat(presence).reaches_offline() \
            and not online_sure(int(profile.get('site_id') or 0), uid) \
            and not await online_wrote_recently(profile_id, uid):
        # ⚠ В журнал — молча. Повод тот же, текст тот же, круг ходит раз в
        # минуту: за ночь это тысяча одинаковых строк, в которых утонуло бы
        # всё остальное. Ждущий черновик и так виден в разговоре.
        run.offline += 1
        return False

    return True


async def _shot_ready(turn: DatingAnswerTurn) -> bool:
    """Снимок к ответу: взять подарок и проверить, что его ещё примут."""
    run, row, uid, name, who = turn.run, turn.row, turn.uid, turn.name, turn.who
    profile, presence = run.profile, run.presence
    profile_id, me = run.profile_id, run.me

    # ⚠⚠ Фото-подарок едет **с этим же ответом**, одним сообщением: прогон
    # пометил `she_just_send_photo`, и снимок — подпись к его строке о
    # снимке (`photo_gift.py`). Медиа закрыто — уходит один текст.
    gift = await _gift(profile, turn.message_id, uid)
    # ⚠ `'file'` в фото — из него драйвер строит превью `message.media`
    # (`_http_photo_media`): тот же ключ, что у пути обещанного снимка
    # (`intention_do.intention_chat_send`), форма одна на все три двери.
    photo = ({'raw': gift['raw'], 'kind': gift['kind'],
              'about': (gift.get('file') or {}).get('description') or '',
              'file': gift.get('file') or {}}
             if gift.get('raw') else None)
    near_ok = _near_tries(int(row['id'])) >= ANSWER_NEAR_TRIES
    # ⚠⚠ **Снимки могли закрыться, пока агент писал.** Подарок решается при
    # вопросе агенту, а ответ сочиняется минуту; у LadaDate снимок берут
    # только в платной сессии, и та за минуту гаснет: текст «как я на этом
    # фото?» уходил без фото (за 07–11.12.2026 одиннадцать раз из
    # восемнадцати; Olena → Michał, 11.12 23:08). Перед отправкой — свежий
    # вопрос сайту; закрыто — ответ снимается и агент пишет заново **сразу**
    # (память «закрыто» уже легла — подарка в новом вопросе не будет).
    # Попытки — общим счётом с почти повтором; кончились — уходит текст.
    if photo and not await photo_gift_open(site_registry_chat(presence),
                                           int(profile.get('site_id') or 0),
                                           presence, profile, uid, fresh=True):
        if _near_tries(int(row['id']), add=True) <= ANSWER_NEAR_TRIES:
            await chat_reply_drop(int(turn.ready['id']))
            await _gift_close(profile, uid,
                              {**gift, 'raw': None,
                               'why': 'снимки закрылись, пока агент писал — '
                                      'ответ переписан'})
            await _tried_lift(profile_id, uid, int(row['id']))
            run.retry = True
            await log_write(profile_id, 'info',
                            f'{me} → {who}: снимки закрылись, пока агент писал — '
                            f'спрошу агента заново без снимка')
            await _rewrite_bridge(profile, presence, uid, name, row)
            return False
        photo = None
        gift = {**gift, 'raw': None, 'why': 'снимки закрылись, пока агент писал'}

    turn.gift, turn.photo, turn.near_ok = gift, photo, near_ok

    return True


async def _carry(turn: DatingAnswerTurn) -> None:
    """Отправить ответ сайту, со снимком или без."""
    run, row, uid, who = turn.run, turn.row, turn.uid, turn.who
    profile, presence = run.profile, run.presence
    profile_id = run.profile_id
    gift, photo, near_ok = turn.gift, turn.photo, turn.near_ok

    # ⚠⚠ Граница отметки «отвечено» — сам повод (`answered_upto`): его
    # реплика, пришедшая, пока агент писал, ответом не охвачена и остаётся
    # открытой (`_late_lift` ниже).
    upto = int(row['id']) if row.get('direction') == 'in' else 0
    # ⚠⚠⚠ **`may_invite=True`, и прежде его тут намеренно не было.**
    #
    # Довод был такой: ответ отвечает на свежую реплику, то есть на живой
    # разговор; закрылся тот между его словами и нашими — человек ушёл, и
    # ответ дождётся возвращения. Довод оказался неверен, и цена измерена:
    # у Step2Love чат живёт, пока собеседник сидит в окне, а ответ готов
    # через десятки секунд (замер 09.11.2026: реплика 19:49:17, ответ
    # 19:50:32 — и уже некуда). Дождаться нечего: пара Vironika → Lance
    # дала 56 попыток за час, накануне другая — 249 за сутки.
    #
    # Выбор не между «репликой» и «стуком в список запросов», а между
    # «стуком» и «ничем»: при закрытом разговоре строки в ленте не будет
    # вовсе. Тот же вывод, к которому раньше пришла инициатива.
    result = await send_message(profile, presence, uid, turn.answer,
                                may_invite=True, since=row.get('created_at'),
                                by_agent=True, photo=photo, allow_near=near_ok,
                                answered_upto=upto)
    if photo and result.get('no_media'):
        gift = {**gift, 'raw': None, 'why': result.get('error') or 'медиа закрыто'}
        result = await send_message(profile, presence, uid, turn.answer,
                                    may_invite=True, since=row.get('created_at'),
                                    by_agent=True, allow_near=near_ok,
                                    answered_upto=upto)
    # ⚠⚠ **Текст ушёл, снимок сайт не принял** (LadaDate: `photo_error` у
    # результата `http`-пути). Реплика не переотправляется — она принята; а
    # подарок закрывается с причиной, и файл галереи **не** помечается
    # отправленным: снимок обещан, но в чат не дошёл, и следующий круг вправе
    # попробовать другой.
    if photo and result['ok'] and result.get('photo_error'):
        gift = {**gift, 'raw': None,
                'why': f"снимок не принят: {result['photo_error']}"}
        await log_write(profile_id, 'info',
                        f'{who}: текст ушёл, снимок не принят — {result["photo_error"]}')

    turn.gift, turn.upto, turn.result = gift, upto, result


async def _settle(turn: DatingAnswerTurn) -> None:
    """Разобрать исход: у каждого свой обработчик, первый подошедший — единственный."""
    result = turn.result
    if result['ok'] and not result.get('offline'):
        await _out_sent(turn)
    elif result['ok']:
        await _out_invited(turn)
    elif result.get('offline'):
        await _out_offline(turn)
    elif result.get('skipped'):
        await _out_skipped(turn)
    elif result.get('duplicate'):
        await _out_duplicate(turn)
    elif result.get('no_dialog'):
        await _out_no_dialog(turn)
    elif await block_deny(int(turn.run.profile.get('site_id') or 0),
                          f"{result['error']} {result.get('response') or ''}"):
        await _out_denied(turn)
    else:
        await _out_failed(turn)


async def _out_sent(turn: DatingAnswerTurn) -> None:
    """Дошло: доставка, обещания, подарок, журнал."""
    run, uid, name, who = turn.run, turn.uid, turn.name, turn.who
    profile, presence = run.profile, run.presence
    profile_id, me = run.profile_id, run.me
    answer, ready = turn.answer, turn.ready
    message_id, gift, upto = turn.message_id, turn.gift, turn.upto

    # ⚠⚠ Доставку отмечаем **только у ушедшего**, и это вся суть правки.
    # Сосед записал обмен внутри прогона — до того, как мы постучались к
    # сайту. Не отметь мы её отдельно, агент увидел бы в истории реплику,
    # которой собеседник не получал.
    await rhapsody_api_chat_delivered(message_id)
    # ⚠ Рядом, а не внутри двери к соседу: та про наши намерения знать
    # не должна. Вопрос один — «реплика дошла», — и ответов на него
    # два: отметка у соседа и открытие обещания у нас.
    await chat_intention_delivered(message_id)
    # Готовая строка вместо текста агента: обмена у соседа за ней нет, и без
    # доклада агент не знал бы, что сказано.
    if answer in CHAT_CHILD_LINES:
        await chat_history_her_line(
            profile_id, uid, name, answer, f"guard:{int(ready['id'])}",
            datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'))
    await _gift_close(profile, uid, gift)
    run.sent += 1
    await chat_reply_sent(int(ready['id']))
    await log_write(profile_id, 'out', f'{me} → {who}: «{answer[:300]}»')
    # ⚠ Интимное фото — **после** ушедшего ответа на его реплику и фоном:
    # строка к снимку стоит вызова агента (`photo_intim.py`).
    # Повод — **его** реплика (`upto`), а не «был ли вопрос»: ответ
    # готовым черновиком вопроса в этом заходе не спрашивает вовсе.
    if upto:
        photo_intim_after_answer(profile, presence, run.agent_id, uid, name, run.language)
    if upto and await _late_lift(profile_id, uid, upto):
        await log_write(profile_id, 'info',
                        f'{who}: написал, пока агент отвечал — отвечу '
                        f'и на это')


async def _out_invited(turn: DatingAnswerTurn) -> None:
    """Ушло приглашением: сайт принял, но собеседник ещё не согласился."""
    run, who = turn.run, turn.who
    profile_id = run.profile_id
    ready = turn.ready

    # ⚠⚠ Ушло **приглашением**: сайт принял, но текст ещё не у
    # собеседника — он лежит в списке запросов и ждёт галочки. Отметку
    # доставки здесь не ставим и обещаний не открываем: прочитанным
    # это станет, когда он примет (`_invited_check`).
    run.invited += 1
    await chat_reply_invited(int(ready['id']))
    await log_write(profile_id, 'info',
                    f'{who}: чат закрыт — позвала приглашением')


async def _out_offline(turn: DatingAnswerTurn) -> None:
    """Собеседник вышел из чата между проверкой и отправкой."""
    run, who = turn.run, turn.who
    profile_id = run.profile_id

    # Собеседник вышел из чата между проверкой и отправкой. Ошибкой это не
    # считаем: он вернётся, и черновик уйдёт — теперь уже без нового
    # вызова LLM.
    run.offline += 1
    await log_write(profile_id, 'info', f'{who}: нет в чате, отвечу когда вернётся')


async def _out_skipped(turn: DatingAnswerTurn) -> None:
    """Её сторона ответила раньше — двух ответов не бывать."""
    run, uid, name, who = turn.run, turn.uid, turn.name, turn.who
    profile_id, me = run.profile_id, run.me
    ready, result = turn.ready, turn.result

    # ⚠⚠ Её сторона ответила, пока агент сочинял: девушку ведёт и живой
    # человек (решение владельца 19.11.2026 — двух ответов не бывать).
    # Черновик закрывается с причиной и не повторяется; её реплика
    # приедет импортом и станет последней — повода у пары больше нет.
    await chat_reply_refused(int(ready['id']), result['error'])
    # Её реплики — соседу сразу и доставленными, тем же ключом, что
    # привезёт импорт: агент не должен ждать выдержки, чтобы узнать,
    # что разговор уже продолжили за него.
    for line in result.get('theirs') or []:
        await chat_history_her_line(profile_id, uid, name, line['text'],
                                    CHAT_PANEL_PREFIX + line['uid'],
                                    line['when'])
    await log_write(profile_id, 'info',
                    f"{me} → {who}: не отправлено — {result['error']}")


async def _out_duplicate(turn: DatingAnswerTurn) -> None:
    """Агент повторил уже сказанное — спросим заново."""
    run, row, uid, name, who = turn.run, turn.row, turn.uid, turn.name, turn.who
    profile, presence = run.profile, run.presence
    profile_id, me = run.profile_id, run.me
    answer, ready, result = turn.answer, turn.ready, turn.result

    # ⚠⚠ Агент повторил уже сказанное (владелец 03.12.2026: «дубликаты
    # не отправляем»). Черновик снимается, а не повторяется: следующий
    # круг спросит агента заново, и ответ на его реплику всё равно уйдёт.
    await chat_reply_drop(int(ready['id']))
    # ⚠⚠ И спросит **сейчас**, а не через `ANSWER_RETRY_SEC`: отметка
    # попытки стоит с момента вопроса, и «спрошу заново» значило пять
    # минут тишины посреди живого разговора (Olena → Michał, 10.12.2026:
    # ответы через 6:50 и 6:39). Попыток — `ANSWER_NEAR_TRIES`, дальше
    # прежняя выдержка: точный дубль иначе крутил бы агента без конца.
    if _near_tries(int(row['id']), add=True) <= ANSWER_NEAR_TRIES:
        await _tried_lift(profile_id, uid, int(row['id']))
        run.retry = True
    await log_write(profile_id, 'info',
                    f"{me} → {who}: не отправлено — {result['error']} "
                    f"«{answer[:120]}», спрошу агента заново")
    if run.retry:
        await _rewrite_bridge(profile, presence, uid, name, row)


async def _out_no_dialog(turn: DatingAnswerTurn) -> None:
    """Диалога у анкеты нет: писать первым сайт не даёт."""
    run, uid, who = turn.run, turn.uid, turn.who
    profile, presence = run.profile, run.presence
    profile_id, me = run.profile_id, run.me
    ready, result = turn.ready, turn.result

    # ⚠⚠ **«Диалога с этим собеседником у анкеты нет» — отказ навсегда,
    # а не до следующего круга.** У сайта-мессенджера (Luxee, сокет
    # панели) реплика принимается только в уже существующий диалог, а
    # открывает его мужчина сам: заводить его от имени девушки ответ не
    # вправе — это холодное обращение. Значит до его первого слова ответ
    # не уйдёт никак, а общий провал здесь означал бы «вернуть в пул и
    # повторить кругом»: 09.12.2026 на проде круг принёс один и тот же
    # черновик 532 раза за 11 часов, каждый раз дёргая панель.
    #
    # Черновик закрывается отказом (причина видна в «Доставке»), а повод
    # отмечается молчанием: без отметки круг, не найдя черновика, стал бы
    # спрашивать LLM про то же сообщение каждые `ANSWER_RETRY_SEC`.
    #
    # ⚠ Правило владельца «в чате мы не молчим, когда можем ответить» не
    # нарушен: здесь отвечать не даёт сайт. Откроет диалог — его новая
    # строка придёт свежим поводом, отметки на ней не будет, и ответим
    # как обычно.
    run.errors.append(f"{who}: {result['error']}")
    await chat_reply_refused(int(ready['id']), result['error'])
    await _silent_mark(profile_id, uid)
    await log_write(profile_id, 'info',
                    f'{me} → {who}: диалога нет — ждём, пока он откроет '
                    f'диалог ({result["error"]})')
    if uid in run.queued:
        await _required_release(profile, presence, uid, 'диалога нет')


async def _out_denied(turn: DatingAnswerTurn) -> None:
    """Собеседник закрылся от анкеты навсегда."""
    run, uid, name, who = turn.run, turn.uid, turn.name, turn.who
    profile, presence = run.profile, run.presence
    profile_id, me = run.profile_id, run.me
    ready, result = turn.ready, turn.result

    # ⚠⚠ **«Он закрылся от неё» — навсегда, а не до следующего круга.**
    # Прежде так разбирал отказ только инвайт: автоответ возвращал
    # черновик в пул и стучался каждую минуту, а сброшенный черновик
    # стоил бы нового вызова агента. Luxee отвечает так кодом 412 «User
    # has blocked this profile» — замер 19.11.2026, Edwin Garber → Stela
    # и Valentina; фраза — в настройке сайта `block_deny_mark`. Запрет уносит черновики пары, молчание закрывает
    # повод: агента про эти реплики больше не спросят, а черновик
    # уходит в `failed` — попытку видно в «Доставке».
    run.errors.append(f"{who}: {result['error']}")
    await block_add(int(profile.get('site_id') or 0), profile_id, uid, name,
                    f"{result['error']} {result.get('response') or ''}".strip(),
                    source='chat')
    await chat_reply_refused(int(ready['id']), result['error'])
    await _silent_mark(profile_id, uid)
    await log_write(profile_id, 'fail',
                    f"{me} → {who}: закрылся от анкеты — больше не пишем "
                    f"({result['error']})")
    if uid in run.queued:
        await _required_release(profile, presence, uid, 'он закрылся от анкеты')


async def _out_failed(turn: DatingAnswerTurn) -> None:
    """Не ушло: черновик ждёт следующей попытки с причиной."""
    run, who = turn.run, turn.who
    profile_id, me = run.profile_id, run.me
    answer, ready, result = turn.answer, turn.ready, turn.result

    run.errors.append(f"{who}: {result['error']}")
    # ⚠ Черновик остаётся в пуле с причиной, а не хоронится: повод написать
    # жив, и следующий круг повторит попытку тем же текстом.
    await chat_reply_failed(int(ready['id']), result['error'])
    # ⚠ Текст и при отказе: без него не видно, что именно не ушло, и
    # нельзя решить — повторять или сообщение всё-таки дошло.
    await log_write(
        profile_id, 'fail',
        f"Не ушло: {me} → {who} «{answer[:120]}» — {result['error']}")


async def _invited_check(profile: dict, presence: dict) -> int:
    """Разбирает ответы, ушедшие приглашением. Отдаёт — сколько доставлено.

    ## ⚠⚠⚠ Чем это кончается

    Ушедшее приглашением лежит у собеседника в списке запросов. Исходов четыре,
    и у них разная судьба:

    | Что случилось | Что делаем |
    |---------------|------------|
    | текст уже в журнале сайта | доставка сразу, без ожидания срока (`invited_seen`) |
    | нажал галочку — чат открылся | доставка: `sent`, запись в переписку, отметки соседу |
    | не нажал, сайт стёр запрос | `failed` с причиной — реплику не прочитали |
    | спросить не удалось | ничего: строка ждёт следующего захода |

    ⚠⚠ Третий исход обязателен и отличается от второго по существу: «чата нет»
    значит «приглашение не приняли», а «не удалось спросить» — что мы ничего не
    знаем. Схлопни их — одно моргание сайта хоронило бы готовый ответ.

    ⚠⚠ В переписку реплика ложится **только при принятии**, и там же — отметки
    соседу: до галочки её не читал никто, и сказать агенту «реплика была»
    значило бы продолжать разговор от непрочитанного. То же правило и тем же
    приёмом, что у инициативы (`initiative_round._invited`).

    ⚠ Сайта без приглашений это не касается: строк в таком состоянии у него не
    бывает, и запрос к базе не делается.
    """
    from src.dating.chat_request import chat_request_talk_open
    from src.dating.send import send_message_remember

    if not site_registry_chat(presence).invites():
        return 0

    profile_id = int(profile['id'])
    rows = await chat_reply_invited_rows(profile_id, 0)
    if not rows:
        return 0

    due = {int(row['id']) for row in
           await chat_reply_invited_rows(profile_id, ANSWER_INVITE_WAIT_SEC)}
    done = 0
    for card in rows:
        uid = str(card['uid'])
        who = f"{card.get('name') or ''} {uid}".strip()

        # ⚠⚠ Журнал сайта — раньше вопроса об открытом чате: разговор мог
        # состояться и закрыться. В переписку не пишем — копия там уже лежит.
        if await invited_seen('chat_reply', card):
            await chat_reply_sent(int(card['id']))
            done += 1
            await log_write(profile_id, 'out',
                            f'{who}: приглашение принято, реплика в журнале '
                            f"сайта — «{str(card['body'])[:300]}»")
            continue

        if int(card['id']) not in due:
            continue

        open_ = await chat_request_talk_open(profile, presence, uid,
                                             str(profile.get('proxy_url') or ''))

        if open_ is None:
            # Спросить не удалось — ждём следующего захода. Убери мы строку по
            # молчанию сайта, готовый ответ пропал бы из-за одного моргания.
            continue

        if open_:
            # ⚠ Чат открыт — приглашение приняли, и текст он прочитал. Теперь
            # это доставка, и агенту о ней можно говорить.
            await send_message_remember(profile_id, uid, str(card['body']),
                                        str(uuid4()), by_agent=True)
            await chat_reply_sent(int(card['id']))
            said = int(card.get('talk_message_id') or 0)
            await rhapsody_api_chat_delivered(said)
            await chat_intention_delivered(said)
            done += 1
            await log_write(profile_id, 'out',
                            f'{who}: приглашение принято — '
                            f"«{str(card['body'])[:300]}»")
            continue

        await chat_reply_expired(int(card['id']))
        await log_write(profile_id, 'info',
                        f'{who}: приглашение не приняли — реплику не прочитали')

    return done


async def _gift(profile: dict, message_id: int, uid: str) -> dict:
    """Подарок этого обмена, готовый к отправке. Сбой — без подарка, не без ответа."""
    try:
        return await photo_gift_attach(profile, message_id, uid)
    except Exception as e:
        logger_info(f'[dating] фото-подарок обмена #{message_id} не собрался: {e}')

        return {}


async def _rewrite_bridge(profile: dict, presence: dict, uid: str, name: str,
                          row: dict) -> None:
    """Агент переписывает ответ — паузу закрывает случайная строка продолжения.

    ⚠ Только когда повод — **его** реплика: у инициативы паузы нет, никто не ждёт.
    """
    if row.get('direction') != 'in':
        return

    if await chat_quick_bridge(profile, presence, uid, name, int(row['id']),
                               row.get('created_at')):
        await log_write(int(profile['id']), 'info',
                        f'{_me_name(profile)} → {name or uid}: пока агент переписывает — '
                        f'ушёл быстрый ответ')


async def _gift_close(profile: dict, uid: str, gift: dict) -> None:
    """Ответ ушёл — подарок закрыт: со снимком или с причиной, почему без него.

    ⚠ Закрывается **всегда**: подарок не обещание, и ждать в пуле ему нечего —
    оставленный открытым, он висел бы вечно (исполнителя у круга нет).

    ⚠ Префикс записки со снимком — `PHOTO_GIFT_DONE_PREFIX`: по нему `photo_gift._due`
    считает пределы подарка (владелец 08.12.2026, письма в счёт не входят).

    ⚠ Номер снимка уходит третьим аргументом в контекст намерения — той же
    дверью, что у двух других исполнителей: колонка «Сделано» показывает им
    ушедший кадр. У отказа номер нулевой, и контекст остаётся нетронутым.
    """
    if not gift.get('intention_id'):
        return

    if gift.get('raw'):
        file = gift.get('file') or {}
        await companion_gallery_sent(int(profile['id']), int(profile['site_id']),
                                     str(uid), int(file.get('id') or 0))
        await chat_intention_done(int(gift['intention_id']),
                                  f"{PHOTO_GIFT_DONE_PREFIX}: {file.get('name') or ''}",
                                  int(file.get('id') or 0))
        await log_write(int(profile['id']), 'out',
                        f"Фото-подарок → {uid}: {file.get('name') or ''}")
    else:
        await chat_intention_done(int(gift['intention_id']),
                                  f"без снимка: {gift.get('why') or 'не вышло'}")
