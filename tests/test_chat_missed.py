"""Пропущенные чаты Ladadate: разбор страницы, пары «должен ответ», обязательный ответ.

Страница — сокращённый живой ответ панели от 30.11.2026 (`missedchats`).
"""

import pytest

from src.dating import answer, chat_missed
from src.dating.site.site_panel import DatingSitePanel
from src.dating.site.site_panel_ladadate import DatingSitePanelLadadate
from src.dating import answer_required

PAGE = '''
<table><tbody>
<tr class="missed-row" data-session="4866833">
  <td class="text-nowrap"><span class="missed-arrow">&#9656;</span>2026-11-30 16:06</td>
  <td><a href="/partner/agency/userprofileview/223080" onclick="x">223080</a> <span style="color:red">Inna</span></td>
  <td><a href="/partner/agency/userprofileview/204744" onclick="x">204744</a> Klaus</td>
  <td>1</td>
  <td><p class="m-0"><span class="missed-first-who lady">Inna:</span> My secret?</p></td>
  <td class="text-nowrap"><span class="badge badge-warning">After 65 s</span></td>
</tr>
<tr class="missed-row" data-session="4866448">
  <td class="text-nowrap"><span class="missed-arrow">&#9656;</span>2026-11-30 06:48</td>
  <td><a href="/partner/agency/userprofileview/418024" onclick="x">418024</a> <span style="color:red">Diana</span></td>
  <td><a href="/partner/agency/userprofileview/387717" onclick="x">387717</a> Arnold Kwiatkowski</td>
  <td>1</td>
  <td><p class="m-0"><span class="missed-first-who ">Arnold Kwiatkowski:</span> I learned</p></td>
  <td class="text-nowrap"><span class="badge badge-danger">No reply</span></td>
</tr>
<tr class="missed-row" data-session="1">
  <td>2026-11-30 01:00</td><td>broken</td><td>row</td><td>1</td><td></td><td>?</td>
</tr>
</tbody></table>
'''


class TestThePageReads:
    def test_late_and_no_reply_rows(self):
        rows = DatingSitePanelLadadate().missed_rows(PAGE)

        assert rows == [
            {'session': 4866833, 'at': '2026-11-30 16:06', 'girl': '223080',
             'uid': '204744', 'name': 'Klaus', 'reply': 'late', 'after': 65},
            {'session': 4866448, 'at': '2026-11-30 06:48', 'girl': '418024',
             'uid': '387717', 'name': 'Arnold Kwiatkowski', 'reply': 'none',
             'after': 0},
        ]

    def test_panel_without_the_page_reads_nothing(self):
        assert DatingSitePanel.MISSED_PATH == ''
        assert DatingSitePanel().missed_rows(PAGE) == []


class TestOwedPairsGoThroughRedis:
    def test_put_and_read_back(self, monkeypatch):
        fake = _FakeRedis()
        monkeypatch.setattr(chat_missed, 'redis_conn_get', lambda: fake)

        chat_missed._pairs_put(343, {('418024', '387717')})
        assert chat_missed.chat_missed_pairs(343) == {('418024', '387717')}

        chat_missed._pairs_put(343, set())
        assert chat_missed.chat_missed_pairs(343) == set()

    def test_redis_down_means_nothing_owed(self, monkeypatch):
        def broken():
            raise ConnectionError('down')

        monkeypatch.setattr(chat_missed, 'redis_conn_get', broken)
        assert chat_missed.chat_missed_pairs(343) == set()


class TestOwedAnswerIsMandatoryOnlyWhileHeIsLast:
    @pytest.mark.asyncio
    async def test_only_her_pairs_where_he_spoke_last(self, monkeypatch):
        monkeypatch.setattr(answer_required, 'chat_missed_pairs', lambda site_id: {
            ('418024', '387717'), ('418024', '111'), ('999', '222')})

        async def state(profile_id, uid):
            return {'ours_last': uid == '111'}

        monkeypatch.setattr(answer_required, '_followup_state', state)

        got = await answer_required._missed({'id': 41, 'site_id': 343, 'profile_id': '418024'})

        assert got == {'387717'}

    @pytest.mark.asyncio
    async def test_profile_without_site_number_owes_nothing(self, monkeypatch):
        monkeypatch.setattr(answer_required, 'chat_missed_pairs',
                            lambda site_id: {('418024', '387717')})

        assert await answer_required._missed({'id': 41, 'site_id': 343, 'profile_id': ''}) == set()


class _FakeRedis:
    def __init__(self):
        self.sets = {}

    def smembers(self, key):
        return {v.encode() for v in self.sets.get(key, set())}

    def delete(self, key):
        self.sets.pop(key, None)

    def sadd(self, key, *values):
        self.sets.setdefault(key, set()).update(values)

    def expire(self, key, ttl):
        return True
