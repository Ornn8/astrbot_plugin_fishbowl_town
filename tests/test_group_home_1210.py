"""0.4.28（12-10 查 Aurabot 那次顺带查 AstrBot）：AstrBot 的工具全靠「这个会话是不是鱼的家」（owner_umo）把关。
家正常是主人的私聊，陌生人碰不到；但 /town bind 以前在群里也能绑（只要求管理员），配置页也能填群，绑在群里以后群里谁说话都算
「和主人的私聊」：能让鱼花鲸币（fishbowl_isle_act）、替主人拍板（fishbowl_town_owner）、替鱼定打算（fishbowl_town_go）、
取消「先停住」（fishbowl_town_rules hold=[]），简报也发进群。现在：家只能是私聊；这几件事还要私聊里的管理员（主人）说。
用真的 AstrBot 装饰器跑（要 AstrBot 源码，同 test_jingyu_main_0419.py；没有就整个文件跳过）。"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
ASTR = os.environ.get('ASTRBOT_SRC', 'F:/Olivia/ClaudeWork/astrbot-src')
if os.path.isdir(ASTR) and ASTR not in sys.path:
    sys.path.append(ASTR)
os.environ.setdefault('ASTRBOT_ROOT', str(Path(tempfile.gettempdir()) / 'astrbot-root-group1210'))
try:
    from astrbot_plugin_fishbowl_town import main as M
except Exception as _e:  # noqa: BLE001 - no AstrBot here
    pytest.skip(f'AstrBot is not importable here: {_e!r}', allow_module_level=True)

from astrbot_plugin_fishbowl_town.journal import Journal  # noqa: E402

DM = 'aiocqhttp:FriendMessage:10001'
GROUP = 'aiocqhttp:GroupMessage:30003'


class Cfg(dict):
    saved = 0

    def save_config(self):
        self.saved += 1


def make(tmp, umo):
    t = object.__new__(M.FishbowlTown)
    t.config = Cfg({'owner_umo': umo})
    Path(tmp).mkdir(parents=True, exist_ok=True)
    t.journal = Journal(Path(tmp) / 'town.json')
    t.client = None       # 过了把关就回「没在值班」：说明这一步办了，没被拦
    return t


def event(umo, *, private=True, admin=True):
    return SimpleNamespace(unified_msg_origin=umo, is_private_chat=lambda: private, is_admin=lambda: admin, message_str='', plain_result=lambda s: s)


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def bind(t, ev):
    async def go():
        return [r async for r in M.FishbowlTown.town_bind(t, ev)]
    return run(go())


def test_a_group_home_counts_as_unbound(tmp_path):
    t = make(tmp_path, GROUP)
    assert t.owner_umo() == ''
    g = event(GROUP, private=False, admin=False)
    assert run(M.FishbowlTown.tool_isle_act(t, g, '{"do":"fx_buy","yuan":0.2}')) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_owner(t, g, 'yes')) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_go(t, g, '去买花')) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_rules(t, g, '', False, [])) == M.NOT_OWNER_READ
    assert run(M.FishbowlTown.tool_isle_look(t, g, '我的')) == M.NOT_OWNER_READ


def test_bind_refuses_a_group_and_works_in_his_private_chat(tmp_path):
    t = make(tmp_path, '')
    assert bind(t, event(GROUP, private=False, admin=True)) == [M.BIND_PRIVATE_ONLY]
    assert t.config['owner_umo'] == '' and t.config.saved == 0
    out = bind(t, event(DM))
    assert out and out[0].startswith('好了：这个聊天就是你和鱼的私聊')
    assert t.config['owner_umo'] == DM


def test_spend_decide_and_rule_changes_need_the_admin_in_the_private_home(tmp_path):
    t = make(tmp_path, DM)
    owner = event(DM)
    assert run(M.FishbowlTown.tool_isle_act(t, owner, '{"do":"fx_buy","yuan":0.01}')) == M.OFF_DUTY
    assert run(M.FishbowlTown.tool_owner(t, owner, 'yes')) == M.OFF_DUTY
    assert run(M.FishbowlTown.tool_go(t, owner, '去买花')) != M.NOT_OWNER
    assert run(M.FishbowlTown.tool_rules(t, owner, '', False, ['spend'])) != M.NOT_OWNER
    # 家的那个私聊，说话的却不是管理员（配置页填错了人）：花钱、拍板、改守则不办；看守则照常
    other = event(DM, admin=False)
    assert run(M.FishbowlTown.tool_isle_act(t, other, '{"do":"fx_buy","yuan":0.01}')) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_owner(t, other, 'yes')) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_go(t, other, '去买花')) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_rules(t, other, '', False, [])) == M.NOT_OWNER
    assert run(M.FishbowlTown.tool_rules(t, other)) != M.NOT_OWNER
    assert t.journal.holds() == ['spend']


READS = [('tool_isle_look', ('我的',)), ('tool_rules', ()), ('tool_my_log', ()), ('tool_chats', ()), ('tool_album', ()), ('tool_phone', ()), ('tool_jingyu', ())]
COMMANDS = [('town_status', ()), ('town_history', ()), ('town_shop', ()), ('town_jingyu', ()), ('town_spend', ()), ('town_chats', ()), ('town_build', ())]


def cmd(t, name, ev, *a):
    async def go():
        return [r async for r in getattr(M.FishbowlTown, name)(t, ev, *a)]
    return run(go())


def test_private_things_are_not_shown_outside_the_owners_private_chat(tmp_path):
    """协调 12-10：钱、住处、私信、鲸遇、守则、记下的事，群里、别人的私聊里看也不给看（工具和 /town 查看命令都是）。"""
    t = make(tmp_path, DM)
    places = {'group': event(GROUP, private=False, admin=False), 'group admin': event(GROUP, private=False, admin=True),
              'stranger DM': event('aiocqhttp:FriendMessage:20002', admin=False),
              'home id but not private': event(DM, private=False)}
    for where, ev in places.items():
        for name, a in READS:
            assert run(getattr(M.FishbowlTown, name)(t, ev, *a)) == M.NOT_OWNER_READ, (where, name)
    for where in ('group', 'group admin', 'stranger DM', 'home id but not private'):
        for name, a in COMMANDS:
            assert cmd(t, name, places[where], *a) == [M.CMD_PRIVATE], (where, name)
    owner = event(DM)
    for name, a in READS + COMMANDS:     # 主人的私聊：过了把关（这个半成品对象缺的东西报 AttributeError = 已经往下办了）
        try:
            out = cmd(t, name, owner, *a) if name.startswith('town_') else run(getattr(M.FishbowlTown, name)(t, owner, *a))
        except AttributeError:
            continue
        assert out not in (M.NOT_OWNER_READ, [M.CMD_PRIVATE]), name
    assert '你' in M.NOT_OWNER_READ and '她' not in M.NOT_OWNER_READ + M.CMD_PRIVATE
