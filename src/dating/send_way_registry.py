"""Какие пути отправки реплики есть и какой выбрать по слову настройки."""

from src.dating.send_connection import DatingSendConnection
from src.dating.send_http import DatingSendHttp
from src.dating.send_panel_socket import DatingSendPanelSocket
from src.dating.send_scenario import DatingSendScenario
from src.dating.send_socket import DatingSendSocket
from src.dating.send_way import DatingSendWay

SEND_WAYS = {one.name: one for one in (
    DatingSendHttp(), DatingSendSocket(), DatingSendConnection(),
    DatingSendPanelSocket(), DatingSendScenario())}


def send_way(transport: str) -> DatingSendWay:
    """Путь по слову настройки; незнакомое слово — обычная ручка сайта."""
    return SEND_WAYS.get(str(transport or '').strip().lower(), SEND_WAYS['http'])
