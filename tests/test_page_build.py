"""Отпечаток страницы: вкладка со старым JS узнаёт, что устарела (`page_build.py`).

⚠⚠ 12.12.2026 разметка работы приехала новая (с галочкой «Отправить
немедленно»), а JS вкладки был старый и галочку не читал — письма фаворитам
ложились в очередь, хотя человек её поставил.
"""

import jinja2
import pytest

from src.uvicorn.page_build import PAGE_BUILD_HEADER, page_build

pytestmark = pytest.mark.page


def _env(text):
    return jinja2.Environment(loader=jinja2.DictLoader({'admin/dating/profile.html': text}))


def test_stamp_follows_the_page_source():
    one, same, other = page_build(_env('a')), page_build(_env('a')), page_build(_env('b'))

    assert one and one == same and one != other


def test_missing_page_gives_empty_stamp():
    assert page_build(jinja2.Environment(loader=jinja2.DictLoader({}))) == ''


async def test_work_template_and_page_carry_the_same_stamp(auth_client):
    page = await auth_client.get('/admin/dating/profile')
    assert page.status_code == 200
    import re
    stamp = re.search(r"const PAGE_BUILD = '([0-9a-f]*)'", page.text).group(1)
    assert stamp

    site_id = 343
    work = await auth_client.get(f'/admin/dating/profile/work?site_id={site_id}')
    assert work.status_code == 200, work.text
    assert work.headers.get(PAGE_BUILD_HEADER) == stamp
