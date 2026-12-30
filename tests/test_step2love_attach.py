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
    assert bool(log.lines[0].get('attach')) == ('[photo]' in text)
    assert 'attach' not in log.lines[1]


class TestTheShotGetsItsLink:
    """⚠⚠ Kerry → Yana, 30.12.2026: снимок оплачен, а агент ответил «I can't see it here»."""

    INFO = {'ID': 5429332, 'upload_path': '/uploades/a/1.jpeg',
            'thumb_photo': '/uploades/a/thumb_1.jpeg', 'video': []}

    def _frames(self, info):
        return [{'method': 'auth', 'data': {'chatObjectList': [
            {'messageList': {'5': {'attachID': 5429332, 'attachInfo': info},
                             '6': {'attachID': 0, 'attachInfo': []}}}]}}]

    def test_the_link_is_found_in_the_frame(self):
        from src.dating.chat_attach import chat_attach_links

        assert chat_attach_links(self._frames(self.INFO), 'https://s') == {
            '5429332': {'src': 'https://s/uploades/a/1.jpeg',
                        'thumb': 'https://s/uploades/a/thumb_1.jpeg'}}
        assert chat_attach_links(self._frames({**self.INFO, 'video': [{'x': 1}]}), 'https://s') == {}

    async def test_a_missing_shot_is_not_asked_forever(self, monkeypatch):
        from src.dating import chat_attach as mod

        calls = []

        async def ask(site_id, girl):
            calls.append(girl)
            if len(calls) > 1:
                raise RuntimeError('чат закрыт')
            return {}

        monkeypatch.setattr(mod, '_ask', ask)
        monkeypatch.setattr(mod, '_KNOWN', {})
        for _ in range(5):
            assert await mod.chat_attach_media(1, '77', ['9']) == {}

        assert len(calls) == mod.CHAT_ATTACH_TRIES

    async def test_only_a_fresh_shot_goes_to_the_socket(self, monkeypatch):
        from datetime import timedelta

        from datetime_.datetime_ import datetime_utc_now
        from src.dating.site import site_import_step2love as mod

        asked = []

        async def media(site_id, girl, numbers):
            asked.append((girl, numbers))
            return {'9': {'src': 'https://s/9.jpeg', 'thumb': 'https://s/9.jpeg'}}

        monkeypatch.setattr(mod, 'chat_attach_media', media)

        def line(minutes, number):
            when = datetime_utc_now() - timedelta(minutes=minutes)
            return {'when': f'{when:%Y-%m-%d %H:%M:%S}', 'from_uid': '5', 'to_uid': '77',
                    'text': '[photo]', 'attach': number}

        old, new, talk = line(600, '8'), line(1, '9'), line(1, '')
        await mod.DatingSiteImportStep2Love._shots(1, {'77': 1}, [old, new, talk])

        assert asked == [('77', ['9'])]
        assert new['media'] == [{'src': 'https://s/9.jpeg', 'thumb': 'https://s/9.jpeg'}]
        assert 'media' not in old and 'media' not in talk
