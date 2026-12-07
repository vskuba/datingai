"""LadaDate: чат — ручка сайта, снимок — тот же multipart, что у страницы.

Отправка текстом уже живёт в `presence` сайта (`transport: http`, `POST
/chat-send`) — драйверу чата от неё не нужно ничего. От снимка нужны два ответа:

* `chat_photo()` — **умеет** ли наша отправка класть снимок в реплику. У LadaDate
  умеет: `POST /chat-photo` multipart-ом (`_send_http` в `send.py`), под той же
  сессией, что и текст.
* `chat_photo_open()` — открыта ли отправка снимков в диалоге **прямо сейчас**.
  Проверять нечего: страница шлёт снимок всегда, когда разговор идёт, отдельного
  переключателя у сайта нет (замер 07.12.2026, `chat-app.js?v=140`). Порядок
  «сначала текст, потом снимок» сам держит условие «работает в активном чате»:
  без текста диалога снимок не уйдёт — и это ровно то, что нужно.

Наследник goldenbride, а не базы: LadaDate — сайт сети Goldenbride, кадры и
формат идентификатора сообщения у него те же, и класс от базы молча сменил бы им
всё. До появления этого файла LadaDate брал умолчание goldenbride — снимок в чат
был единственным, чего ему не хватало.
"""

from src.dating.site.site_goldenbride import DatingSiteChatGoldenbride


class DatingSiteChatLadadate(DatingSiteChatGoldenbride):
    """LadaDate: всё как у умолчания, плюс снимок в чат по ручке `/chat-photo`."""

    name = 'ladadate'

    def chat_photo(self) -> bool:
        return True

    async def chat_photo_open(self, site_id: int, presence: dict, girl: str,
                              uid: str) -> bool:
        """Отправка снимков не переключается — спросить нечего, всегда «открыто».

        ⚠ У Luxee здесь опрос сокета (`cl_m_is_available_media`), потому что его
        панель открывает медиа не сразу. У LadaDate такого состояния нет вовсе, и
        живой запрос только стоил бы нам похода на сайт.
        """
        return True