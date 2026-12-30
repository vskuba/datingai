"""Отправка реплики сценарием у соседа — живым браузером.

⚠ **Самый дорогой путь, и выбирается он не от хорошей жизни.** Он стоит десятков
секунд и занимает вкладку в общем пуле соседа, тогда как кадр в сокет уходит за
миллисекунды. Нужен там, где отправка живёт внутри страницы и своей ручки у неё нет.
"""

from src.dating.ready import password_pick
from src.dating.scenario import scenario_run
from src.dating.scenario_field import scenario_field
from src.dating.send_way import (DatingSendLine, DatingSendWay, send_way_fail)
from src.dating.site_setting import site_setting
from src.rhapsody.rhapsody_api import (RhapsodyError, rhapsody_api_scenario_find,
                                       rhapsody_api_site_variable)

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


class DatingSendScenario(DatingSendWay):
    """Сценарий у соседа."""

    name = 'scenario'
    source = 'scenario'
    method = 'RUN'

    def where(self, profile: dict, send: dict) -> str:
        return 'сценарий у соседа'

    async def run(self, line: DatingSendLine) -> dict:
        return await send_scenario_run(line.profile, line.to_uid, line.text, line.message_uid)


async def send_scenario_run(profile: dict, to_uid: str, text: str, message_uid: str) -> dict:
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
        return send_way_fail('у анкеты нет сайта')

    pattern = await rhapsody_api_site_variable(site_id, SEND_CHAT_URL_VAR)
    if not pattern or SEND_UID_MARK not in pattern:
        return send_way_fail(f'у сайта нет переменной «{SEND_CHAT_URL_VAR}» '
                     f'с меткой {SEND_UID_MARK}')

    login_url = await rhapsody_api_site_variable(site_id, SEND_LOGIN_URL_VAR)
    if not login_url:
        return send_way_fail(f'у сайта нет переменной «{SEND_LOGIN_URL_VAR}»')

    # Откуда пароль — решает сама анкета (`password_source`). ⚠ Правило одно на
    # всех путях: `password_pick`. Две копии выбора разошлись бы в день,
    # когда правило поменяют, и половина системы ходила бы под другим паролем.
    password = password_pick(
        profile, str(await site_setting(site_id, SEND_PASSWORD_SETTING)))
    if not password:
        return send_way_fail('нечем войти на сайт: пароль не задан — проверьте блок «Пароль» '
                     'у анкеты')

    try:
        scenario = await rhapsody_api_scenario_find(site_id, SEND_SCENARIO)
    except RhapsodyError as e:
        return send_way_fail(str(e))

    if not scenario:
        return send_way_fail(f'у сайта нет сценария «{SEND_SCENARIO}» — '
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
        return send_way_fail(str(e))

    if str(run.get('status')) == 'error':
        # ⚠ Сценарий падает и тогда, когда сообщение **не появилось в ленте** —
        # сайт принимает нажатие, но реплики нет. Считаем это неудачей: показать
        # в панели то, чего у собеседника нет, хуже, чем сказать «не ушло».
        return send_way_fail(f"сценарий встал на шаге {run.get('step_no')}: {run.get('error')}")

    return {'ok': True, 'error': '', 'offline': False,
            'response': str(scenario_field(run.get('extract'), 'sent') or ''),
            'message_uid': message_uid}
