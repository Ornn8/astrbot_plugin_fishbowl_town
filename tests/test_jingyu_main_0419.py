"""0.4.19 main.py 里鲸遇那几处，用真的 AstrBot 装饰器跑（要 AstrBot 源码和它的依赖：F:/Olivia/ClaudeWork/astrbot-src + astrbot-venv，
或者环境变量 ASTRBOT_SRC 指到源码；没有就整个文件跳过）：问她不发出去不写对话、一天刷几次告诉小镇和提示、工具和命令。
跑法：F:/Olivia/ClaudeWork/astrbot-venv/Scripts/python.exe -m pytest tests/test_jingyu_main_0419.py（在插件目录里，PYTHONPATH=.）。"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
ASTR = os.environ.get('ASTRBOT_SRC', 'F:/Olivia/ClaudeWork/astrbot-src')
if os.path.isdir(ASTR) and ASTR not in sys.path:
    sys.path.append(ASTR)
os.environ.setdefault('ASTRBOT_ROOT', str(Path(tempfile.gettempdir()) / 'astrbot-root-jy0419'))
try:
    from astrbot_plugin_fishbowl_town import main as M
except Exception as _e:  # noqa: BLE001 - no AstrBot here
    pytest.skip(f'AstrBot is not importable here: {_e!r}', allow_module_level=True)

from astrbot_plugin_fishbowl_town.journal import Journal  # noqa: E402
from astrbot_plugin_fishbowl_town.town_client import TownError  # noqa: E402

UMO = 'qq:FriendMessage:1'
HIST = json.dumps([{'role': 'user', 'content': '今天好累'}, {'role': 'assistant', 'content': '早点睡'}, {'role': 'user', 'content': '我周五要去医院复查'},
                   {'role': 'assistant', 'content': '我陪你'}], ensure_ascii=False)
ANSWER = json.dumps({'jy': [{'do': 'like', 'post': 'm1'}], 'note': '看了一圈'}, ensure_ascii=False)


class Cfg(dict):
    def save_config(self):
        pass


def make(tmp, *, cfg=None, umo=UMO):
    """一条没起任何后台任务的插件实例（不走 __init__）。"""
    sent, asked = [], []
    t = object.__new__(M.FishbowlTown)
    t.config = Cfg({'owner_umo': umo, 'provider_id': 'p1', 'bridge_chat': True, **(cfg or {})})
    Path(tmp).mkdir(parents=True, exist_ok=True)
    t.journal = Journal(Path(tmp) / 'town.json')
    conv = SimpleNamespace(history=HIST, updated_at=time.time())

    class CM:
        async def get_curr_conversation_id(self, umo):
            return 'c1'

        async def get_conversation(self, umo, cid):
            return conv

        def __getattr__(self, name):          # anything that writes the conversation must not be reached
            raise AssertionError(f'a hidden ask touched the conversation: {name}')

    class PM:
        def get_persona_v3_by_id(self, pid):
            return None

        async def get_default_persona_v3(self, umo):
            return {'prompt': '我是小圆子'}

    async def llm_generate(**kw):
        asked.append(kw)
        return SimpleNamespace(completion_text=ANSWER)

    async def send_message(umo, chain):
        sent.append((umo, chain))

    t.context = SimpleNamespace(conversation_manager=CM(), persona_manager=PM(), llm_generate=llm_generate, send_message=send_message)
    return t, asked, sent, conv


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def test_the_hidden_ask_carries_the_chat_sends_nothing_and_leaves_the_conversation_alone(tmp_path):
    t, asked, sent, conv = make(tmp_path)
    t.journal.set_rules('别跟谁较劲')
    before = conv.history
    assert run(t._ask_jingyu('PROMPT')) == ANSWER
    kw = asked[0]
    assert kw['prompt'] == 'PROMPT', "her rules are in the jingyu prompt already: not added a second time"
    assert [m['content'] for m in kw['contexts']] == ['今天好累', '早点睡', '我周五要去医院复查', '我陪你'] and kw['system_prompt'] == '我是小圆子'
    assert sent == [] and conv.history == before, 'nothing was sent to him and the history is untouched'
    run(t._ask_main('另一问'))                                         # the away question as before: it adds her rules
    assert asked[1]['prompt'].endswith('「别跟谁较劲」')


def test_with_his_switch_off_nothing_of_the_chat_goes_and_without_a_bound_chat_it_is_none(tmp_path):
    t, asked, sent, _c = make(tmp_path / 'a', cfg={'bridge_chat': False})
    assert run(t._ask_jingyu('PROMPT')) == ANSWER and asked[0]['contexts'] == [] and sent == []
    assert run(t._owner_secret_wide()) == []
    t, asked, sent, _c = make(tmp_path / 'b', umo='')
    assert run(t._ask_jingyu('PROMPT')) is None and asked == [] and sent == []
    t, asked, _s, _c = make(tmp_path / 'c')
    t.journal.s['echo_off_until'] = time.time() + 3600                       # 「说漏三次」停用期：一条对话都不带
    run(t._ask_jingyu('PROMPT'))
    assert asked[0]['contexts'] == []
    wide = run(t._owner_secret_wide())                                       # …但回声检查照样比
    assert wide == ['主人：今天好累', '你：早点睡', '主人：我周五要去医院复查', '你：我陪你']


class Client:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    async def settings(self, body):
        self.calls.append(('settings', body))
        if self.fail:
            raise self.fail
        return {}

    async def jingyu(self, section=''):
        self.calls.append(('jingyu', section))
        return {'ok': True, 'on': True, 'text': '消息：阿鲸：晚上来码头吗'}

    async def jingyu_do(self, jy, ref=''):
        self.calls.append(('jingyu_do', jy, ref))
        return {'ok': True, 'receipts': [{'do': jy[0]['do'], 'ok': True, 'text': '赞了'}], 'text': '办了 1 件'}


def test_the_count_a_day_is_told_to_the_town_and_zero_is_fixed_and_said_once(tmp_path):
    t, _a, sent, _c = make(tmp_path / 'a', cfg={'jingyu_per_day': 0})
    t.client = Client()
    run(t._push_jingyu())
    assert t.client.calls == [('settings', {'jingyu_per_day': 1})]
    assert len(sent) == 1 and sent[0][0] == UMO and '「一天刷几次鲸遇」最少是 1，你填的是 0，已经按 1 算。' in str(sent[0][1].chain[0].text)
    run(t._push_jingyu())
    assert len(sent) == 1, 'the same value is told once'
    t, _a, sent, _c = make(tmp_path / 'b', cfg={'jingyu_per_day': 500})
    t.client = Client()
    run(t._push_jingyu())
    assert t.client.calls == [('settings', {'jingyu_per_day': 500})] and sent == []
    t, _a, sent, _c = make(tmp_path / 'c')                                    # not set: ten
    t.client = Client()
    run(t._push_jingyu())
    assert t.client.calls == [('settings', {'jingyu_per_day': 10})]
    t, _a, sent, _c = make(tmp_path / 'd')                                    # an old town does not know it: asked once, quietly
    t.client = Client(fail=TownError('TOWN_BAD_REQUEST', 400))
    run(t._push_jingyu())
    assert len(t.client.calls) == 1 and sent == []


def event(umo=UMO):
    return SimpleNamespace(unified_msg_origin=umo, is_private_chat=lambda: True, is_admin=lambda: True)


def test_the_tool_looks_writes_and_only_listens_to_his_private_chat(tmp_path):
    t, _a, _s, _c = make(tmp_path)
    t.client = Client()
    assert run(M.FishbowlTown.tool_jingyu(t, event('qq:Group:9'), 'feed', '')) == M.NOT_OWNER and t.client.calls == []
    assert run(M.FishbowlTown.tool_jingyu(t, event(), 'feed', '')) == '消息：阿鲸：晚上来码头吗' and t.client.calls == [('jingyu', 'feed')]
    out = run(M.FishbowlTown.tool_jingyu(t, event(), '', '[{"do":"like","post":"m1"}]'))
    assert out.startswith('赞了') and t.client.calls[1][:2] == ('jingyu_do', [{'do': 'like', 'post': 'm1'}]) and t.client.calls[1][2].startswith('jy_')
    assert 'JSON 数组' in run(M.FishbowlTown.tool_jingyu(t, event(), '', '点个赞')) and len(t.client.calls) == 2


def test_an_old_town_without_jingyu_is_told_so_not_an_error(tmp_path):
    t, _a, _s, _c = make(tmp_path)

    class Old(Client):
        async def jingyu(self, section=''):
            raise TownError('HTTP_404', 404)
    t.client = Old()
    assert run(M.FishbowlTown.tool_jingyu(t, event(), '', '')) == '这个小镇还没有鲸遇（等小镇更新）。'
    text = run(t._jingyu_text())
    assert text.startswith('一天刷 10 次鲸遇（默认 10 次，最少 1 次，没有上限；') and text.endswith('这个小镇还没有鲸遇（等小镇更新）。')
    t.client = Client()
    assert run(t._jingyu_text()).endswith('消息：阿鲸：晚上来码头吗')
    t.client = None
    assert run(t._jingyu_text()).startswith(M.OFF_DUTY)
