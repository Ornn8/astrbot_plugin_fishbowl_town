"""0.4.18 看店（协调 11-28，和 DSH test/shop-0922 同一套）：/town shop 只念小镇写好的几行和要留意的；别人的店、旧小镇各说各的。"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import render  # noqa: E402

BOOK = {'ok': True, 'spot': 's_a1', 'name': '小星的面摊', 'state': 'open', 'at': 1, 'lines': ['今天卖了 3 碗，收 36 鲸币', '面粉还够 2 天'],
        'alerts': [{'kind': 'stopped', 'text': '二号店停电了', 'at': 1, 'spot': 's_b2'}], 'today': {'sold': []},
        'shops': [{'spot': 's_a1', 'name': '小星的面摊', 'state': 'open'}, {'spot': 's_b2', 'name': '二号店', 'state': 'closed'}]}


def test_the_shop_book_is_read_as_the_town_wrote_it():
    assert render.shop(BOOK, '汐') == ('汐的店「小星的面摊」：\n· 今天卖了 3 碗，收 36 鲸币\n· 面粉还够 2 天\n要留意：\n· 二号店停电了\n'
                                      '别的店：\n· 二号店（关着）：/town shop s_b2')
    assert render.shop({'ok': True, 'shops': [], 'text': '鱼名下还没有店'}, '汐') == '鱼名下还没有店'
    assert render.shop({'ok': False, 'code': 'PLUGIN_TOO_OLD', 'text': '你的插件太旧了'}) == '你的插件太旧了'
    assert '第8行' not in render.shop({**BOOK, 'lines': [f'第{i}行' for i in range(20)]})


def test_the_command_asks_the_one_read_route_and_tells_each_404_apart():
    from astrbot_plugin_fishbowl_town.town_client import TownClient, TownError
    seen = []

    class Client(TownClient):
        async def _request(self, method, path, *, query=None, body=None, timeout=15, form=None, raw=None):
            seen.append((method, path, {k: v for k, v in (query or {}).items() if v is not None}))
            if query and query.get('spot') == 's_other':
                raise TownError('HTTP_404', 404, '', 0, {'ok': False, 'code': 'none', 'text': '不是鱼的店（刷新一下再看）'})
            return BOOK

    async def go():
        c = Client.__new__(Client)
        c.shut = {}
        assert (await c.shop_book())['spot'] == 's_a1'
        await c.shop_book('s_a1')
        try:
            await c.shop_book('s_other')
        except TownError as error:
            assert error.status == 404 and error.data['code'] == 'none'
        assert (await c.shop_book())['spot'] == 's_a1'              # a 404 on a shop number never shuts the island routes
    asyncio.run(go())
    assert seen[0] == ('GET', 'isle/shop/book', {}) and seen[1][2] == {'spot': 's_a1'}
