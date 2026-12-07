"""0.4.25（反馈 12-08 00:4x）：fishbowl_town_go 同时填了 plan 和 wish，plan 整个丢了（main.py tool_go 只留 wish）。
真数据：plan「去鲸喜游戏城（s_443222a6）玩，先打气球，再玩一局赛车」+ wish「嗯~你喜欢玩什么就玩什么 你开心最重要」，小镇把她带去了窗边海味铺。
现在 plan 一律留着当她自己的打算（照着办），主人的话另记一格、单独一块。"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town.chat_decide import ChatDecide  # noqa: E402
from astrbot_plugin_fishbowl_town.journal import Journal, go_args  # noqa: E402
from astrbot_plugin_fishbowl_town.prompts import build_turn_prompt  # noqa: E402

T0 = 1_800_000_000.0
PLAN = '去鲸喜游戏城（s_443222a6）玩，先打气球，再玩一局赛车'
OWNER = '嗯~你喜欢玩什么就玩什么 你开心最重要'


def agency(tid, reasons=('idle',)):
    return {'turn_id': tid, 'kind': 'agency', 'deadline': time.time() + 25,
            'packet': {'purpose': 'agency', 'reasons': list(reasons), 'reply': {'format': 'json', 'hint': '{"action":"none"}', 'max_chars': 400},
                       'messages': [{'role': 'system', 'content': '拿主意的规则'},
                                    {'role': 'user', 'content': '附近：s_9a1b2c3d「窗边海味铺」20 米；s_443222a6「鲸喜游戏城」300 米'}]}}


def store(tmp_path, plan='', wish=''):
    tmp_path.mkdir(parents=True, exist_ok=True)
    j = Journal(tmp_path / 'j.json', now=lambda: T0)
    text, own, owner = go_args(plan, wish)
    j.wish(text, own=own, owner=owner)
    return j


def test_plan_only(tmp_path):
    j = store(tmp_path, plan='去镜湖边走走')
    w = j.wish_state()
    assert (w['text'], w['own'], w.get('owner'), j.wish_owner()) == ('去镜湖边走走', True, None, '')


def test_wish_only_unchanged(tmp_path):
    j = store(tmp_path, wish='去镜湖边走走吧')
    w = j.wish_state()
    assert (w['text'], w['own'], j.wish_owner()) == ('去镜湖边走走吧', False, '')


def test_both_keep_plan_and_owner_words_apart(tmp_path):
    j = store(tmp_path, plan=PLAN, wish=OWNER)
    w = j.wish_state()
    assert w['text'] == PLAN and w['own'] is True and w['owner'] == OWNER and j.wish_owner() == OWNER
    rep = j.report()
    assert '你跟主人说想：「去鲸喜游戏城（s_443222a6）' in rep and '主人也说：「嗯~你喜欢玩什么' in rep
    hist = '\n'.join(j.history())
    assert '（你说：「嗯~' in hist


def test_both_identical(tmp_path):
    j = store(tmp_path, plan='去镜湖', wish='去镜湖')
    w = j.wish_state()
    assert w['text'] == '去镜湖' and w['own'] is True and 'owner' not in w


def test_prompt_plan_first_owner_words_in_their_own_block():
    p = build_turn_prompt(agency('a'), seconds_left=60, wish=PLAN, wish_own=True, wish_owner=OWNER, role='execute')
    i, k = p.index('【你自己定的打算】'), p.index('【主人也在聊天里跟你说】')
    assert i < k and f'「{PLAN}」' in p and f'「{OWNER}」——是主人的提议' in p
    assert '【主人刚才在聊天里跟你说】' not in p
    assert '【主人也在聊天里跟你说】' not in build_turn_prompt(agency('b'), seconds_left=60, wish=PLAN, wish_own=True, role='execute')


def test_real_case_routes_to_execute_with_the_shop_number(tmp_path):
    j = store(tmp_path, plan=PLAN, wish=OWNER)

    async def ask_main(*_a, **_k):
        return ''
    d = ChatDecide(j, ask_main=ask_main, home_umo=lambda: 'qq:FriendMessage:1', idle_s=lambda: 600, config={}, now=lambda: T0)
    assert d.route(agency('a1', ('wake',))) == {'role': 'execute'}
    p = build_turn_prompt(agency('a1', ('wake',)), seconds_left=60, wish=j.wish_state()['text'], wish_own=True, wish_owner=j.wish_owner(), role='execute')
    assert 's_443222a6' in p.split('【你自己定的打算】')[1].split('【主人也在聊天里跟你说】')[0]
