"""Снимок в журнале чата Step2Love — «[photo]», а не номер с датой оплаты."""

import pytest

from src.dating.site.site_import_step2love import _ChatLog

pytestmark = pytest.mark.chat

ROW = ('<div class="oneChatText2 "><span class="chatDate">2026-12-26 12:55:39'
       '</span> <b><span class="chatMsgTo">Kerry</span></b>: {}</div>')
PAID = ('<span class="chatAttachPaymentDate" title="за отправку">'
        'дата оплаты: 2026-12-26 12:55:39</span>')


@pytest.mark.parametrize('body, text', [
    ('<span class="chatAttachImg" title="изображение">ID:8197658</span> ' + PAID,
     '[photo]'),
    ('look at me <span class="chatAttachImg" title="изображение">ID:1</span>'
     ' ' + PAID + ' nice?', 'look at me [photo] nice?'),
    ('<span class="chatAttachFile" title="файл">ID:2</span>', '[attachment]'),
    ('we are cuddle', 'we are cuddle'),
])
def test_what_he_sent(body, text):
    log = _ChatLog()
    log.feed(ROW.format(body) + ROW.format('next line'))

    assert [line['text'] for line in log.lines] == [text, 'next line']
    assert log.lines[0]['when'] == '2026-12-26 12:55:39'
    assert log.lines[0]['who'] == 'to'
