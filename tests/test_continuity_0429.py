"""0.4.29 连续性与排站回归测试（对齐 DSH 0.9.35，保留 AstrBot 的 not-idle 顺手问）：
1. 守店来客 / 门后回合（guest / door）不吃打算，且回合期间新写下的打算留给下一回合；
2. 客人 / 门后回合占掉插件叫醒（pulled）时，清掉 pulled、60 秒后再请，受 WISH_PULL_TRIES 上限限制；
3. tool_go 等回执按 wish_ts 匹配（不按文字匹配），跳过期间穿插的客人 / 门后回合和旧打算；
4. 仅主人触发的 tool_go 带 {"source": "owner_go"}，别处照旧发空；插件代答带 "deferred": true，note 原文不变；
5. 排站仅在 idle 分支（主人空闲或未开聊天带进小镇）且到点正式要计划时直交行程；not idle（顺着主人正在聊的话问）保留不动。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import chat_decide as CD  # noqa: E402
from astrbot_plugin_fishbowl_town.chat_decide import (  # noqa: E402
    NOTE_ASKING,
    NOTE_WAITING,
    PLAN_MARK,
    WISH_PULL_TRIES,
    ChatDecide,
    wait_answer,
    wish_pull_due,
)
from astrbot_plugin_fishbowl_town.journal import Journal, parse_quiet  # noqa: E402
from astrbot_plugin_fishbowl_town.runner import Runner  # noqa: E402
from astrbot_plugin_fishbowl_town.town_client import TownClient  # noqa: E402

T0 = 1_800_000_000.0
PLAN = {'action': 'none', 'plan': {'doing': '去镜湖看球', 'stops': [{'go': '镜湖', 'do': 'look', 'stay': 20}]}}
UMO = 'aiocqhttp:FriendMessage:10001'


def agency_turn(tid: str, reasons=('wake', 'isle_plan'), ask_type: str = 'plan', within_s: int | None = 120) -> dict:
    isle = {'ask': {'type': ask_type, 'min': 15, 'max': 60, 'stops': 5}} if ask_type else {}
    if within_s is not None:
        isle['within_s'] = within_s
    packet = {
        'purpose': 'agency',
        'reasons': list(reasons),
        'actions': ['none'],
        'messages': [
            {'role': 'system', 'content': '按要求只交 JSON。'},
            {'role': 'user', 'content': '【等你回】在岛上。'},
        ],
        'reply': {
            'format': 'json',
            'max_chars': 1600,
            'hint': json.dumps(PLAN, ensure_ascii=False) if ask_type == 'plan' else '{"action":"none"}',
        },
    }
    if isle:
        packet['isle'] = isle
    return {'turn_id': tid, 'kind': 'agency', 'deadline': time.time() + (within_s or 25), 'packet': packet}


def make_decide(tmp_path: Path, *, idle: float = 600, chat_on: bool = True, clock=None, config=None, ask_reply: str = f'好呀\n{PLAN_MARK}去镜湖看球'):
    clock = clock if clock is not None else [T0]
    tmp_path.mkdir(parents=True, exist_ok=True)
    j = Journal(tmp_path / 'town.json', now=lambda: clock[0])
    asked = []

    async def ask_main(text):
        asked.append(text)
        return ask_reply

    cfg = dict(config or {})
    d = ChatDecide(j, ask_main=ask_main, home_umo=lambda: UMO, idle_s=lambda: idle, config=cfg, now=lambda: clock[0], chat_on=lambda: chat_on)
    return d, j, asked, cfg, clock


def run_once(tmp_path: Path, turn: dict, reply: dict, *, pending: str = '', on_post=None, idle: float = 600, chat_on: bool = True,
             clock=None, config=None, quiet_str: str = '', ask_fn=None, setup=None):
    d, j, asked_main, cfg, clock = make_decide(tmp_path, idle=idle, chat_on=chat_on, clock=clock, config=config)
    if pending:
        j.wish(pending, own=True)
    if setup:
        setup(j, d, clock)
    posted = []
    prompts = []

    class FakeClient:
        async def answer(self, tid, body):
            obj = json.loads(body)
            posted.append((tid, obj))
            if on_post:
                on_post(j)
            return {'ok': True, 'receipt': {'ok': True}}

    async def ask(prompt, images=None):
        prompts.append(prompt)
        if ask_fn:
            return await ask_fn(prompt)
        return json.dumps(reply, ensure_ascii=False)

    runner = Runner(FakeClient(), j, ask, quiet=lambda: parse_quiet(quiet_str), decide=d, now=lambda: clock[0])
    runner.running = True
    # Keep turn deadline aligned with fake clock
    turn = {**turn, 'deadline': clock[0] + (turn.get('packet', {}).get('isle', {}).get('within_s') or 25)}

    async def go():
        await runner.handle(turn, clock[0])
        if d._task:
            await d._task

    asyncio.run(go())
    return {'posted': posted, 'journal': j, 'prompts': prompts, 'asked_main': asked_main, 'decide': d, 'runner': runner, 'clock': clock}


# --- 1. 客人 / 门后回合不吃打算；回合期间新写下的打算也留着 ---------------------------------------------------------
@pytest.mark.parametrize('reason,world', [
    ('guest', {'do': 'reply', 'event': 1}),
    ('door', {'do': 'door_step', 'run': 'r1', 'choice': 'a'}),
])
def test_item1_service_turn_preserves_pending_wish_and_omits_it_from_prompt(tmp_path, reason, world):
    assert hasattr(CD, 'is_service_turn')
    assert CD.is_service_turn(agency_turn('s0', [reason, 'wake'], 'business')) is True
    assert CD.is_service_turn(agency_turn('s1', ['wake', 'isle_plan'], 'plan')) is False
    assert CD.is_service_turn({'kind': 'visit', 'packet': {'reasons': ['guest']}}) is False

    pending = '去镜湖看球'
    res = run_once(tmp_path, agency_turn(f't_{reason}', [reason, 'wake'], 'business'), {'action': 'none', 'world': world}, pending=pending)
    assert res['posted'][0][1]['world'] == world
    assert res['journal'].pending_wish() == pending
    decs = [e for e in res['journal'].s['journal'] if e['kind'] == 'decision']
    assert len(decs) == 1
    assert 'wish' not in decs[0] and 'wish_ts' not in decs[0]
    assert '【你自己定的打算】' not in res['prompts'][0]
    assert res['decide'].route(agency_turn('t_next', ['wake'], 'plan')) == {'role': 'execute'}


def test_item1_service_turn_cannot_mark_pending_wish_as_blocked(tmp_path):
    res = run_once(
        tmp_path,
        agency_turn('t_guest_blk', ['guest'], 'business'),
        {'action': 'none', 'note': '办不了：商品卖完了', 'wish': 'blocked'},
        pending='去港口等船',
    )
    assert res['journal'].pending_wish() == '去港口等船'
    assert res['journal'].wish_state()['st'] == 'pending'


def test_item1_wish_arriving_during_turn_is_preserved(tmp_path):
    res = run_once(
        tmp_path,
        agency_turn('t_invited', ['invited'], 'business'),
        {'action': 'none'},
        on_post=lambda j: j.wish('去港口等船', own=True),
    )
    assert res['journal'].pending_wish() == '去港口等船'


def test_item1_hold_check_does_not_shadow_held_wish(tmp_path):
    def setup(j, _d, _c):
        j.set_holds(['spend'])
        j.wish('去镜湖看球', own=True)

    res = run_once(
        tmp_path,
        agency_turn('t_hold', ['wake'], 'business'),
        {'action': 'none', 'gift': {'to': 'f1', 'item': '花'}, 'wish': 'done', 'note': '去了镜湖'},
        setup=setup,
    )
    assert res['journal'].wish_state() is None
    assert res['runner'].stats['held'] >= 1
    assert res['runner'].stats['errors'] == 0


# --- 2. 客人回合占掉叫醒：清 pulled、60 秒后再请、受 WISH_PULL_TRIES 限制 -------------------------------------------
@pytest.mark.parametrize('reason', ['guest', 'door'])
def test_item2_service_turn_preempting_pulled_wish_clears_pulled_and_retries_in_60s(tmp_path, reason):
    clock = [T0]

    def setup(j, _d, c):
        j.wish('去镜湖看球', own=True)
        c[0] += 70.0
        j.wish_pulled(j.wish_state()['ts'])
        assert j.wish_state().get('pulled')
        assert wish_pull_due(j.wish_state(), now=c[0] + 120.0, due=0) is False
        c[0] += 5.0

    res = run_once(
        tmp_path,
        agency_turn(f't_srv_{reason}', [reason, 'pulled'], 'business'),
        {'action': 'none', 'world': {'do': 'reply', 'event': 1}},
        clock=clock,
        setup=setup,
    )
    w = res['journal'].wish_state()
    assert res['journal'].pending_wish() == '去镜湖看球'
    assert 'pulled' not in w
    assert w['pull_tries'] == 1
    assert w['pull_after'] == clock[0] + 60.0
    assert wish_pull_due(w, now=clock[0] + 59.9, due=0) is False
    assert wish_pull_due(w, now=clock[0] + 60.0, due=0) is True


def test_item2_repeated_preemption_is_capped_by_wish_pull_tries(tmp_path):
    clock = [T0]
    j = Journal(tmp_path / 'town.json', now=lambda: clock[0])
    j.wish('去镜湖看球', own=True)
    wish_ts = j.wish_state()['ts']

    async def ask_main(_t):
        return ''

    d = ChatDecide(j, ask_main=ask_main, home_umo=lambda: UMO, idle_s=lambda: 600, config={}, now=lambda: clock[0])

    class FakeClient:
        async def answer(self, tid, body):
            return {'ok': True}

    async def ask(_p, images=None):
        return json.dumps({'action': 'none', 'world': {'do': 'reply', 'event': 1}}, ensure_ascii=False)

    runner = Runner(FakeClient(), j, ask, decide=d, now=lambda: clock[0])
    runner.running = True

    for attempt in range(1, WISH_PULL_TRIES + 1):
        clock[0] += 70.0
        assert wish_pull_due(j.wish_state(), now=clock[0], due=0) is True
        j.wish_pulled(wish_ts)
        clock[0] += 2.0
        reason = 'guest' if attempt % 2 else 'door'
        t = agency_turn(f't_cap_{attempt}', [reason, 'pulled'], 'business')
        t['deadline'] = clock[0] + 120
        asyncio.run(runner.handle(t, clock[0]))
        w = j.wish_state()
        assert 'pulled' not in w
        assert w['pull_tries'] == attempt
        assert w['pull_after'] == clock[0] + 60.0

    clock[0] += 600.0
    assert wish_pull_due(j.wish_state(), now=clock[0], due=0) is False


def test_item2_unpulled_wish_does_not_consume_pull_tries(tmp_path):
    res = run_once(
        tmp_path,
        agency_turn('t_unpulled', ['guest'], 'business'),
        {'action': 'none', 'world': {'do': 'reply', 'event': 1}},
        pending='去镜湖看球',
    )
    w = res['journal'].wish_state()
    assert 'pulled' not in w and 'pull_tries' not in w and 'pull_after' not in w


def test_item2_service_turn_timeout_still_releases_pulled_with_60s_backoff(tmp_path):
    clock = [T0]

    def setup(j, _d, c):
        j.wish('去镜湖看球', own=True)
        c[0] += 70.0
        j.wish_pulled(j.wish_state()['ts'])

    async def ask_timeout(_p):
        raise asyncio.TimeoutError()

    res = run_once(
        tmp_path,
        agency_turn('t_timeout', ['guest', 'pulled'], 'business'),
        {},
        clock=clock,
        setup=setup,
        ask_fn=ask_timeout,
    )
    w = res['journal'].wish_state()
    assert 'pulled' not in w
    assert w['pull_tries'] == 1
    assert w['pull_after'] == clock[0] + 60.0


# --- 3. tool_go 等回执按 wish_ts 认，不按文字认 ---------------------------------------------------------------------
def test_item3_journal_decision_records_wish_ts_only_when_not_preserved(tmp_path):
    clock = [T0]
    j = Journal(tmp_path / 'town.json', now=lambda: clock[0])
    j.wish('去镜湖看球', own=True)
    ts1 = j.wish_state()['ts']

    j.decision({'action': 'none', 'world': {'do': 'reply', 'event': 1}}, wish=None, preserve_wish=True)
    assert 'wish_ts' not in j.s['journal'][0]
    assert j.pending_wish() == '去镜湖看球'

    j.decision(PLAN, wish={'ts': ts1, 'verdict': 'done'})
    assert j.s['journal'][0]['wish_ts'] == ts1
    assert j.s['journal'][0]['wish'] == '去镜湖看球'
    assert j.wish_state() is None


def _import_main():
    astr = os.environ.get('ASTRBOT_SRC', 'F:/Olivia/ClaudeWork/astrbot-src')
    if os.path.isdir(astr) and astr not in sys.path:
        sys.path.append(astr)
    try:
        from astrbot_plugin_fishbowl_town import main as M
        return M
    except Exception as e:  # noqa: BLE001
        pytest.skip(f'AstrBot not importable: {e!r}')


def _make_plugin(M, tmp_path: Path, clock):
    t = object.__new__(M.FishbowlTown)
    t.config = {'owner_umo': UMO}
    tmp_path.mkdir(parents=True, exist_ok=True)
    t.journal = Journal(tmp_path / 'town.json', now=lambda: clock[0])
    t._go_wait_steps = 5
    t._go_poll_s = 0.02
    ev = SimpleNamespace(unified_msg_origin=UMO, is_private_chat=lambda: True, is_admin=lambda: True)
    return t, ev


def test_item3_and_item4_tool_go_matches_by_wish_ts_skips_guest_and_sends_owner_go(tmp_path):
    M = _import_main()
    clock = [T0]
    t, ev = _make_plugin(M, tmp_path, clock)

    # Prior decision with the EXACT SAME text but an older wish_ts
    t.journal.wish('去镜湖看球', own=True)
    old_ts = t.journal.wish_state()['ts']
    t.journal.decision({'action': 'pier', 'note': '旧回执'}, wish={'ts': old_ts, 'verdict': 'done'})
    clock[0] += 10.0

    agency_bodies = []

    class FakeClient:
        async def agency(self, body=None):
            agency_bodies.append(body)
            new_ts = t.journal.wish_state()['ts']
            # Guest turn completes first (no wish_ts) + 4 extra events so journal[:3] would miss earlier entries
            t.journal.decision({'action': 'none', 'world': {'do': 'reply', 'event': 1}}, wish=None, preserve_wish=True)
            for k in range(4):
                t.journal.event('visit', f'路过事件 {k}')

            async def finish_later():
                await asyncio.sleep(0.03)
                t.journal.decision(PLAN, wish={'ts': new_ts, 'verdict': 'done'})
                for k in range(4):
                    t.journal.event('visit', f'后续事件 {k}')

            asyncio.create_task(finish_later())
            return {'ok': True}

    t.client = FakeClient()
    out = asyncio.run(M.FishbowlTown.tool_go(t, ev, plan='去镜湖看球'))
    assert agency_bodies == [{'source': 'owner_go'}]
    assert '照你说的' in out and '镜湖逛逛' in out
    assert '旧回执' not in out and '什么都不做，歇着' not in out


def test_item3_tool_go_timeout_after_guest_and_stale_same_text_returns_waiting_msg(tmp_path):
    M = _import_main()
    clock = [T0]
    t, ev = _make_plugin(M, tmp_path, clock)

    # Prior decision with the same text, older ts
    t.journal.wish('去港口等船', own=True)
    old_ts = t.journal.wish_state()['ts']
    t.journal.decision({'action': 'none', 'note': '旧记录'}, wish={'ts': old_ts, 'verdict': 'done'})
    clock[0] += 10.0

    class FakeClient:
        async def agency(self, body=None):
            # Only a guest turn happens during wait
            t.journal.decision({'action': 'none', 'world': {'do': 'reply', 'event': 2}}, wish=None, preserve_wish=True)
            return {'ok': True}

    t.client = FakeClient()
    out = asyncio.run(M.FishbowlTown.tool_go(t, ev, plan='去港口等船'))
    assert '已经请小镇给你一个拿主意的机会' in out
    assert '什么都不做，歇着' not in out and '旧记录' not in out
    assert t.journal.pending_wish() == '去港口等船'


# --- 4. owner_go 仅 tool_go 带，别处空；插件代答带 deferred: true，note 原文不变 ---------------------------------------
def test_item4_town_client_agency_forwards_optional_body_and_defaults_empty():
    sent = []

    class FakeResp:
        status = 200
        headers = {}

        async def text(self):
            return '{"ok": true}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeSession:
        closed = False

        def request(self, method, url, params=None, headers=None, data=None, timeout=None):
            sent.append((method, url, json.loads(data.decode('utf-8')) if data else None))
            return FakeResp()

    async def go():
        c = TownClient('fbo_testcode123', 'http://127.0.0.1:1/town/api/outside/', session=FakeSession())
        await c.agency()
        await c.agency({'source': 'owner_go'})

    asyncio.run(go())
    assert [x[2] for x in sent] == [{}, {'source': 'owner_go'}]


def test_item4_only_tool_go_passes_owner_go_while_startup_and_wish_loop_stay_empty(tmp_path):
    # Runner startup pull calls client.agency() with no args
    calls = []

    class StartClient:
        async def agency(self, *args, **kwargs):
            calls.append((args, kwargs))
            return {'ok': True}

    j = Journal(tmp_path / 'town.json')
    r = Runner(StartClient(), j, ask=lambda *a, **kw: '')
    r.running = True
    r.stats['connected'] = True
    asyncio.run(r._pull_at_start())
    assert calls == [((), {})]

    # Source audit across all non-test plugin files: only main.py tool_go passes {'source': 'owner_go'}
    all_calls = []
    for p in sorted(ROOT.glob('*.py')):
        text = p.read_text(encoding='utf-8')
        for m in re.finditer(r'\bclient\.agency\(([^)]*)\)', text):
            all_calls.append((p.name, m.group(1).strip()))
    assert ('main.py', "{'source': 'owner_go'}") in all_calls
    non_owner_go = [c for c in all_calls if c != ('main.py', "{'source': 'owner_go'}")]
    assert len(non_owner_go) >= 2
    assert all(arg == '' for _fname, arg in non_owner_go), non_owner_go


def test_item4_wait_answer_and_all_deferred_routes_include_deferred_true_with_unchanged_notes(tmp_path):
    assert NOTE_ASKING == '在聊天里想想接下来去哪'
    assert NOTE_WAITING == '等聊天里的鱼定接下来做什么'
    assert json.loads(wait_answer(8, NOTE_ASKING)) == {'action': 'none', 'next_wake': 8, 'note': NOTE_ASKING, 'deferred': True}
    assert json.loads(wait_answer(30, NOTE_WAITING)) == {'action': 'none', 'next_wake': 30, 'note': NOTE_WAITING, 'deferred': True}

    clock = [T0]
    d, j, _asked, _cfg, clock = make_decide(tmp_path, idle=600, clock=clock, ask_reply='还在想')

    async def go():
        r1 = d.route(agency_turn('a1', ['idle'], ask_type='', within_s=None))
        assert json.loads(r1['answer']) == {'action': 'none', 'next_wake': 8, 'note': NOTE_ASKING, 'deferred': True}

        # While busy
        r_busy = d.route(agency_turn('a_busy', ['idle'], ask_type='', within_s=None))
        assert json.loads(r_busy['answer']) == {'action': 'none', 'next_wake': 5, 'note': NOTE_ASKING, 'deferred': True}
        await d._task

        # Inside interval
        clock[0] += 10 * 60
        r_wait = d.route(agency_turn('a2', ['idle'], ask_type='', within_s=None))
        ans_wait = json.loads(r_wait['answer'])
        assert ans_wait['note'] == NOTE_WAITING and ans_wait['deferred'] is True

        # Quiet follow-up wake
        r_quiet = d.route(agency_turn('a3', ['wake'], ask_type='', within_s=None))
        assert r_quiet.get('quiet') is True
        ans_quiet = json.loads(r_quiet['answer'])
        assert ans_quiet['note'] == NOTE_WAITING and ans_quiet['deferred'] is True

    asyncio.run(go())


# --- 5. 排站：仅 idle 分支满足条件时直交，not idle 保留顺手问 -------------------------------------------------------
def test_item5_idle_due_island_plan_posts_directly_in_one_turn(tmp_path):
    res = run_once(tmp_path, agency_turn('t_plan_idle', ['wake', 'isle_plan'], 'plan', within_s=120), PLAN, idle=600)
    assert res['posted'] == [('t_plan_idle', PLAN)]
    assert len(res['prompts']) == 1 and 'stops' in res['prompts'][0]
    assert res['asked_main'] == []
    assert res['journal'].s.get('chat_decide_at')
    assert 'ask_follow' not in res['journal'].s
    assert res['journal'].s.get('decide_miss') == 0
    assert res['journal'].pending_wish() == ''


def test_item5_chat_off_counts_as_idle_and_plans_directly(tmp_path):
    res = run_once(tmp_path, agency_turn('t_plan_chatoff', ['wake', 'isle_plan'], 'plan', within_s=120), PLAN, idle=10, chat_on=False)
    assert res['posted'] == [('t_plan_chatoff', PLAN)]
    assert len(res['prompts']) == 1
    assert res['asked_main'] == []
    assert res['decide'].piggy is None


def test_item5_not_idle_preserves_piggyback_ask_on_island_plan_turn(tmp_path):
    clock = [T0]
    d, j, asked_main, _cfg, clock = make_decide(tmp_path, idle=20, chat_on=True, clock=clock)
    r = d.route(agency_turn('t_plan_active', ['wake', 'isle_plan'], 'plan', within_s=120))
    assert r is not None and 'answer' in r
    ans = json.loads(r['answer'])
    assert ans == {'action': 'none', 'next_wake': 5, 'note': NOTE_ASKING, 'deferred': True}
    assert d.piggy is not None and d.piggy['umo'] == UMO and d.piggy['sent'] is False
    note = d.pending_note(UMO)
    assert '【小镇在等你定】' in note and '先好好回他的话' in note
    assert asked_main == []


def test_item5_direct_plan_guards_respect_held_wish_blocked_wish_within_s_interval_and_quiet(tmp_path):
    # Held own wish -> execute route
    res_held = run_once(tmp_path / 'held', agency_turn('t1', ['wake', 'isle_plan'], 'plan', within_s=120), PLAN, pending='去镜湖看球')
    assert '照你定的去做' in res_held['prompts'][0]
    assert res_held['journal'].pending_wish() == ''

    # Blocked wish -> keeps old _ask path so fish sees why previous wish failed
    def setup_blocked(j, _d, _c):
        j.wish('坐火车去温泉站', own=True)
        j.decision({'action': 'none', 'note': '办不了：没火车站'}, wish={'ts': j.wish_state()['ts'], 'verdict': 'blocked', 'why': '没火车站'})

    res_blk = run_once(tmp_path / 'blk', agency_turn('t2', ['wake', 'isle_plan'], 'plan', within_s=120), PLAN, setup=setup_blocked)
    assert res_blk['posted'][0][1]['next_wake'] == 8 and res_blk['posted'][0][1]['deferred'] is True
    assert len(res_blk['asked_main']) == 1 and '没火车站' in res_blk['asked_main'][0]

    # Missing within_s -> keeps old _ask path
    res_short = run_once(tmp_path / 'short', agency_turn('t3', ['wake', 'isle_plan'], 'plan', within_s=None), PLAN)
    assert res_short['posted'][0][1]['next_wake'] == 8 and res_short['posted'][0][1]['deferred'] is True
    assert len(res_short['asked_main']) == 1 and '【鱼缸小镇插件 · 问你】' in res_short['asked_main'][0]

    # Ordinary isle_look inside decide_every_minutes still waits
    def setup_recent(j, _d, c):
        j.s['chat_decide_at'] = c[0] - 30 * 60
        j.save()

    res_gap = run_once(tmp_path / 'gap', agency_turn('t4', ['isle_look'], 'plan', within_s=120), PLAN, config={'decide_every_minutes': 120}, setup=setup_recent)
    assert res_gap['prompts'] == []
    assert res_gap['posted'][0][1]['next_wake'] == 90 and res_gap['posted'][0][1]['deferred'] is True

    # Quiet hours checked before direct planning
    res_quiet = run_once(tmp_path / 'quiet', agency_turn('t5', ['wake', 'isle_plan'], 'plan', within_s=120), PLAN, quiet_str='00:00-23:59')
    assert res_quiet['prompts'] == []
    assert res_quiet['posted'][0][1]['action'] == 'none' and 'plan' not in res_quiet['posted'][0][1]


def test_item6_version_0429_and_new_changelog_has_no_she_or_he_for_fish():
    main_text = (ROOT / 'main.py').read_text(encoding='utf-8')
    meta_text = (ROOT / 'metadata.yaml').read_text(encoding='utf-8')
    changelog = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
    assert re.search(r"^VERSION = '0\.4\.(?:29|30)'$", main_text, re.M)
    assert re.search(r'^version:\s*0\.4\.(?:29|30)\s*$', meta_text, re.M)
    sec = changelog.split('## 0.4.29', 1)[1].split('\n## ', 1)[0]
    assert '空闲时到点排站直接交行程' in sec
    assert '守店来客 / 门后回合不吞打算' in sec
    assert '她' not in sec and '他' not in sec
