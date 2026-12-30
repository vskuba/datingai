"""Отправка реплики обычным POST — путь сайтов, у которых отправка живёт в ручке.

Снимок этот путь шлёт отдельной просьбой после текста, если сайт её описал
(`presence.send.photo_path`, LadaDate).
"""

import json
import secrets

import httpx

from http_.http_pool import http_pool_transport

from src.dating.gallery import (GALLERY_PREVIEW_SRC_W, GALLERY_PREVIEW_THUMB_W,
                                gallery_img_url)
from src.dating.presence import DATING_PRESENCE_TIMEOUT, DATING_PRESENCE_UA
from src.dating.proxy import proxy_url
from src.dating.send_way import (DatingSendLine, DatingSendWay, send_way_fail)
from src.dating.site.site_base import site_base_encode, site_base_render
from src.dating.site_setting import site_setting


class DatingSendHttp(DatingSendWay):
    """HTTP-ручка сайта."""

    name = 'http'
    source = 'http'

    def takes_photo(self, send: dict) -> bool:
        return bool(str(send.get('photo_path') or '').strip())

    async def run(self, line: DatingSendLine) -> dict:
        return await send_http_run(line.profile, line.presence, line.send, line.to_uid,
                                line.text, line.message_uid, line.photo)


async def send_http_run(profile: dict, presence: dict, send: dict, to_uid: str, text: str,
                     message_uid: str, photo: dict | None = None) -> dict:
    """Обычный POST — путь сайтов, у которых отправка живёт в HTTP-ручке.

    Снимок (`photo`) умеет этот путь, когда у сайта задан `presence.send.photo_path`:
    текст уходит первым, затем снимок — отдельным multipart-POST-ом на `photo_path`,
    под той же сессией и через тот же выход (`_send_http_photo`). ⚠ Отказ снимка
    **не** отменяет реплику: текст уже принят, а причина снимка лежит в результате
    (`photo_error`) — вызывающий закрывает с ней намерение, не пересылая текст.
    """
    if not send.get('path'):
        return send_way_fail('у сайта не задан адрес отправки (presence.send.path)')

    cookies = _cookies(profile, presence)
    if not cookies:
        return send_way_fail('вход не выполнен')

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
        return send_way_fail(f'{type(e).__name__}: {e}')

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
