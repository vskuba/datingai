"""LadaDate: чат — ручка сайта, снимок — тот же multipart, что у страницы.

Отправка текстом уже живёт в `presence` сайта (`transport: http`, `POST
/chat-send`) — драйверу чата от неё не нужно ничего. От снимка нужны два ответа:

* `chat_photo()` — **умеет** ли наша отправка класть снимок в реплику. У LadaDate
  умеет: `POST /chat-photo` multipart-ом (`send_http_run` в `send.py`), под той же
  сессией, что и текст.
* `chat_photo_open()` — открыта ли отправка снимков в диалоге **прямо сейчас**.
  Здесь есть что спросить, и с 07.12.2026 мы спрашиваем.

## ⚠⚠ Снимок принимается только в платной сессии текста

`/chat-photo` (и страница, и сервер — одна формулировка отказа «Photos can be
sent during an active chat») принимает файл, лишь пока у него идёт **платная
поминутная текстовая сессия** (`ChatMinutes`; платит он). Реплика же
(`/chat-send`) сторожа не имеет вовсе — потому инцидент 07.12.2026 22:50 и
выглядел странно: текст ушёл, снимок сайт отверг. Сессия живёт минуты: её
продлевает синхронизация его открытой страницы (~12-секундное окно), он мог
ответить через запрос или превью окна, не открывая сессии.

## Как спросить

Истина — `POST {base}/chat-sync` пустым телом под cookie девушки: та же ручка,
которой её страница сверяется каждые ~15 с, побочных эффектов нет (в отличие от
`/chat-select`, который помечает прочитанным и перехватывает состояние
страницы оператора). Активность читается из `ChatSessions[]`:

    {«AccountId» == он и «IsTextChat»: true}  →  снимок сейчас пройдёт

«Открыто» держим 60 с, «закрыто» — тоже 60 с (`photo_open_ttl_yes`/
`photo_open_ttl_no`): при минутной жизни сессии часовой кэш Luxee принёс бы
отказы там, где разговор уже идёт, и наоборот. Сбой (сеть, не-JSON, редирект
на вход) — **закрыто**: ложное «открыто» стоит отказу сайта и обещанного без
снимка жеста, ложное «закрыто» — лишь паузы до следующего жребия.
"""

from logging_.logging_ import logger_info

from src.dating.site.site_goldenbride import DatingSiteChatGoldenbride
from src.dating.site_session import site_session_post

# Ручка живого списка сессий — та, что дёргает сама страница (`chat-app.js`,
# `chatSync`); шаг `beat` присутствия бьёт в неё же, но ответ не читает.
SITE_LADA_CHAT_SYNC = '/chat-sync'


class DatingSiteChatLadadate(DatingSiteChatGoldenbride):
    """LadaDate: всё как у умолчания, плюс снимок в чат по ручке `/chat-photo`."""

    name = 'ladadate'

    # Платная сессия живёт минуты — и ответ про открытость помним секунды.
    photo_open_ttl_yes = 60
    photo_open_ttl_no = 60

    def chat_photo(self) -> bool:
        return True

    async def chat_photo_open(self, site_id: int, presence: dict, profile: dict,
                              uid: str) -> bool:
        """Идёт ли у него сейчас платная текстовая сессия с ней.

        Один `POST /chat-sync` пустым телом под её сессией и её выходом — общей
        дверью `site_session_post`. True — только когда сайт ответил успехом и
        в `ChatSessions` есть его строка с `IsTextChat: true`; всякая неудача —
        «закрыто» (см. шапку файла).
        """
        base = str((presence or {}).get('base') or '').rstrip('/')
        if not base:
            logger_info(f'[dating] LadaDate: снимок к {uid} не спросить — '
                        f'в присутствии нет `base`')
            return False

        try:
            answer = await site_session_post(
                profile, base + SITE_LADA_CHAT_SYNC, content=b'',
                headers={'Content-Type': 'application/json',
                         'Accept': 'application/json',
                         'X-Requested-With': 'XMLHttpRequest',
                         'Referer': f'{base}/chat'})
            said = answer.json()
        except Exception as e:
            # ⚠ Сюда же — редирект на вход и ответ не-JSON: страница логина
            # приходит под кодом успеха, и разобрать её как список не выйдет.
            logger_info(f'[dating] LadaDate: {SITE_LADA_CHAT_SYNC} для {uid} '
                        f'не спросился: {e}')
            return False

        if not isinstance(said, dict) or not said.get('IsSuccess'):
            logger_info(f'[dating] LadaDate: {SITE_LADA_CHAT_SYNC} для {uid} '
                        f'не списком сессий: {str(said)[:120]}')
            return False

        return any(str(session.get('AccountId') or '') == str(uid)
                   and session.get('IsTextChat')
                   for session in said.get('ChatSessions') or []
                   if isinstance(session, dict))
