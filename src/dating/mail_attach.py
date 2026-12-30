"""Снимок с Диска — вложением письма: байты готового JPEG и имя файла."""

import os

from ai.vision.ai_vision import ai_vision_normalize
from google_drive_.google_drive_bytes import google_drive_bytes

# Снимок режем до этой стороны перед отправкой. ⚠⚠ 1600 — самое крупное превью
# Диска (`GOOGLE_DRIVE_THUMB_SIZES`), и оригинал вместо него был бы ошибкой:
# на Диске лежат PNG по 8 МБ, а base64 добавляет треть — такое письмо сайт
# отвергнет, и узнаем мы об этом уже потратив поход.
MAIL_ATTACH_WIDTH = 1600


class DatingMailAttachError(Exception):
    """Диск не отдал кадр либо отдал не изображение."""


async def mail_attach_photo(file_id: str, name: str) -> dict:
    """Снимок с Диска → вложение письма: имя и байты готового JPEG.

    Args:
        file_id: номер файла на Диске (`gallery_file.file_id`).
        name: имя файла из индекса — оно и уедет в `AttachmentName`.

    Returns:
        dict: `{'name': str, 'data': bytes}` — то, что принимает `mail_send_one`.

    Raises:
        DatingMailAttachError: Диск не отдал кадр либо отдал не изображение.

    ## ⚠⚠ Приводим к JPEG, а не шлём как есть

    На Диске лежат PNG, и крупный весит мегабайты; base64 добавляет треть.
    Письмо с таким вложением сайт отвергнет — и узнаем мы это, уже потратив
    поход и сожжённое разрешение на отправку.

    ⚠ Зовём `ai_vision_normalize`, хотя зрение тут ни при чём: операция у неё
    общая — «любой формат → RGB-JPEG с ограниченной стороной», — и в общем слое
    она уже служит не только моделям (`adb_/adb_.py` снимает ею экран
    устройства). Второй такой функции рядом заводить незачем.

    ⚠ Имя приводим к `.jpg`: содержимое после приведения — JPEG, и `photo.png`
    в `AttachmentName` соврал бы почтовому клиенту собеседника.
    """
    if not str(file_id or '').strip():
        raise DatingMailAttachError('у снимка нет номера файла на Диске')

    try:
        raw, _ = await google_drive_bytes(str(file_id), MAIL_ATTACH_WIDTH)
    except (RuntimeError, OSError) as e:
        raise DatingMailAttachError(f'Диск не отдал снимок: {e}') from e

    try:
        frame = ai_vision_normalize(raw)
    except Exception as e:
        raise DatingMailAttachError(f'снимок не читается как изображение: {e}') from e

    return {'name': _jpeg_name(name), 'data': frame}


def _jpeg_name(name: str) -> str:
    """Имя файла с расширением `.jpg` — содержимое после приведения именно оно."""
    stem = os.path.splitext(str(name or '').strip())[0].strip()

    return f'{stem or "photo"}.jpg'
