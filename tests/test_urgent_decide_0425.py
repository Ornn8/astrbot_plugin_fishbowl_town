"""0.4.25（12-06 B11）：
1. treat_ask、带着请客邀请的 world 或 pulled 唤醒统一进急事（role='rules'），不被 120 分钟思考锁推迟，也不误说「你刚才说要去小镇」；
2. 有明确目标的 pulled（仅待办打算或主人托话，与 DSH 一致不认 pins）直接走 role='pull'；无目标启动空拉照旧；
3. 版本号同步升至 0.4.25。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from astrbot_plugin_fishbowl_town.chat_decide import ChatDecide, decided_line, has_pull_target
from astrbot_plugin_fishbowl_town.journal import Journal, has_treat_ask

ROOT = Path(__file__).resolve().parent.parent


def _turn(tid: str, reasons: list[str], user_text: str = '码头上有人在泡水。') -> dict:
    return {
        'turn_id': tid,
        'kind': 'agency',
        'deadline': time.time() + 25,
        'packet': {
            'purpose': 'agency',
            'reasons': list(reasons),
            'reply': {'format': 'json', 'hint': '{"action":"none"}', 'max_chars': 400},
            'messages': [
                {'role': 'system', 'content': '拿主意的规则'},
                {'role': 'user', 'content': user_text},
            ],
        },
    }


def _make_decide(tmp_path):
    now = [1_800_000_000.0]
    j = Journal(tmp_path / 'j.json', now=lambda: now[0])
    j.s['chat_decide_at'] = now[0] - 600.0   # 刚问过 10 分钟（在 120 分钟思考锁内）
    j.save()

    async def ask_main(_text):
        return '嗯'

    d = ChatDecide(j, ask_main=ask_main, home_umo=lambda: 'qq:FriendMessage:1', idle_s=lambda: 600, config={}, now=lambda: now[0])
    return d, j, now


def test_version_0425():
    assert re.search(r"VERSION = '0\.4\.(?:25|26|27|28|29|30)'", (ROOT / 'main.py').read_text(encoding='utf-8'))
    assert re.search(r'^version:\s*0\.4\.(?:25|26|27|28|29|30)\s*$', (ROOT / 'metadata.yaml').read_text(encoding='utf-8'), re.M)


def test_treat_ask_and_world_treat_bypass_120m_lock(tmp_path):
    d, _j, _now = _make_decide(tmp_path)
    assert d.route(_turn('t1', ['treat_ask'])) == {'role': 'rules'}

    treat_msg = json.dumps({'等你回': ['阿鲸请你去「热饭铺」吃热饭（去写 {"do":"treat_ok","from":"阿鲸"}）']}, ensure_ascii=False)
    t2 = _turn('t2', ['world', 'wake'], treat_msg)
    assert has_treat_ask(t2) is True
    assert d.route(t2) == {'role': 'rules'}

    plain_world = _turn('t3', ['world'], json.dumps({'主题镇': {'附近': ['广场']}}, ensure_ascii=False))
    assert has_treat_ask(plain_world) is False
    assert d.route(plain_world).get('answer')


def test_journal_skip_wakes_resting_fish_for_treat_ask_and_world_treat(tmp_path):
    now = 1_800_000_000.0
    j = Journal(tmp_path / 'j.json', now=lambda: now)
    j.s['wake'] = {'at': now + 3600.0, 'minutes': 60, 'doing': '歇一会儿'}
    assert j.skip(_turn('s1', ['treat_ask'])) is None
    assert j.skip(_turn('s2', ['world'], '有鱼请你去「茶铺」喝茶')) is None
    assert j.skip(_turn('s3', ['world'], '码头上很安静')) is not None


def test_pulled_treat_routes_to_rules_and_pull_stays_for_wish_or_errand(tmp_path):
    d, j, _now = _make_decide(tmp_path)
    bare = _turn('p0', ['pulled', 'table'], '码头上有人在泡水。')
    assert has_pull_target(bare, j) is False
    assert d.route(bare).get('answer')

    # pulled 带请客：排在 pull 之前走 rules，不误报「你刚才说要去小镇」
    treat_pull = _turn('p1', ['pulled', 'wake'], '小柒请你去「面馆」吃面（treat_ok）')
    assert has_pull_target(treat_pull, j) is False
    r_treat = d.route(treat_pull)
    assert r_treat == {'role': 'rules'}
    line = decided_line(r_treat['role'], {'action': 'none', 'plan': {'doing': '应约去面馆'}})
    assert '有件事要马上回' in line and '你刚才说要去小镇' not in line

    # 仅有 pins 但无待办打算、无主人托话的 pulled：与 DSH 一致不触发 pull
    j.pin('刚给热饭铺补了面粉', eta_min=10)
    assert has_pull_target(bare, j) is False
    assert d.route(bare).get('answer')

    # 包里带主人托话/答应主人的事的 pulled：走 pull
    errand_pull = _turn('p2', ['pulled'], '你答应主人的事：去看看面铺')
    assert has_pull_target(errand_pull, j) is True
    assert d.route(errand_pull) == {'role': 'pull'}

    # 手上有待办打算（非 own）的 pulled：走 pull
    j.wish('去河边转转', own=False)
    assert has_pull_target(bare, j) is True
    assert d.route(bare) == {'role': 'pull'}
