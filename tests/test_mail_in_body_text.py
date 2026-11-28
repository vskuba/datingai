"""Тело письма с сайта — текстом, а не HTML.

⚠⚠ Ladadate отдаёт `Body` с `<br/>` и сущностями (`&#39;`, `&quot;`): окно
разговора показывало их сырыми, и то же читал агент (Mark → Yana, 28.11.2026).
"""
import pytest

from src.dating.mail_in import mail_in_body_text

pytestmark = pytest.mark.mail


class TestTheBodyIsText:
    def test_breaks_become_newlines(self):
        assert mail_in_body_text('Hi<br/><br/>Bye<BR>end<br />x') == 'Hi\n\nBye\nend\nx'

    def test_entities_become_signs(self):
        assert mail_in_body_text('It&#39;s &quot;Greek&quot; &amp; fine') == \
            'It\'s "Greek" & fine'

    def test_the_mans_own_angle_brackets_stay(self):
        """«<3» — слова человека, а не тег: вырезать их значило бы резать текст."""
        assert mail_in_body_text('love you <3 <_<') == 'love you <3 <_<'

    def test_empty_is_empty(self):
        assert mail_in_body_text(None) == ''
