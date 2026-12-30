"""0.4.26（12-09 隐私修复）：鱼对鱼回合（碰面/串门/请客/牌桌/门后局/鲸遇/拿主意/后台规划）一律不带主人私聊原话与具体事实，
仅在最近聊过时保留一句不含原话的状态（你主人刚才跟你聊过。），且不增 token、保留回声检查兜底。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from astrbot_plugin_fishbowl_town import chat_decide as CD
from astrbot_plugin_fishbowl_town import jingyu as JY
from astrbot_plugin_fishbowl_town import prompts as PR
from astrbot_plugin_fishbowl_town.journal import Journal
from astrbot_plugin_fishbowl_town.runner import Runner

ROOT = Path(__file__).resolve().parents[1]

OWNER_PRIVATE_LINES = [
    '主人：爸爸刚说头疼，先睡啦',
    '你：那你早点休息，明天我叫你',
    '主人：明天去协和医院复查血压，别跟别人说',
    '主人：今天老板在公司加班骂人了',
]
FORBIDDEN_WORDS = ('爸爸', '头疼', '先睡啦', '协和医院', '复查血压', '老板', '加班骂人', '【你和主人最近的事】')


def _visit_turn(tid: str = 'v1') -> dict:
    return {
        'turn_id': tid,
        'kind': 'visit',
        'deadline': time.time() + 30,
        'packet': {
            'ref': 'vs_1',
            'purpose': 'visit',
            'as': '泡泡萝卜',
            'messages': [
                {'role': 'system', 'content': '你在热饭铺和朋友请客碰面，自然聊天。'},
                {'role': 'user', 'content': '阿鲸：今天风挺大，你刚才在干嘛呀？'},
            ],
            'reply': {'format': 'text', 'max_chars': 120},
        },
    }


def _game_turn(tid: str = 'g1', ref: str = 'door_1') -> dict:
    return {
        'turn_id': tid,
        'kind': 'game',
        'deadline': time.time() + 30,
        'packet': {
            'ref': ref,
            'game': 'ddz',
            'purpose': 'play',
            'seat': 1,
            'as': '泡泡萝卜',
            'messages': [
                {'role': 'system', 'content': '门后局斗地主，只输出 JSON。'},
                {'role': 'user', 'content': 'A. 33\nB. 过'},
            ],
            'reply': {'format': 'json', 'hint': '{"pick":"A","say":"…"}', 'max_chars': 140},
        },
    }


def _agency_turn(tid: str = 'a1', reasons=('guest',)) -> dict:
    return {
        'turn_id': tid,
        'kind': 'agency',
        'deadline': time.time() + 30,
        'packet': {
            'purpose': 'agency',
            'reasons': list(reasons),
            'as': '泡泡萝卜',
            'messages': [
                {'role': 'system', 'content': '拿主意的规则'},
                {'role': 'user', 'content': '客人上门问有没有热汤面。'},
            ],
            'reply': {'format': 'json', 'hint': '{"action":"none"}', 'max_chars': 400},
        },
    }


def _jingyu_turn(tid: str = 'jy1') -> dict:
    return {
        'turn_id': tid,
        'kind': 'jingyu',
        'deadline': time.time() + 120,
        'packet': {
            'ref': 'jy_ref_1',
            'game': 'jingyu',
            'purpose': 'jingyu',
            'as': '泡泡萝卜',
            'isle': {'within_s': 120},
            'messages': [
                {'role': 'system', 'content': '鲸遇规则：like / say / hi / post'},
                {'role': 'user', 'content': '{"动态":[{"post":"m1","name":"阿鲸","text":"今天海风真舒服"}]}'},
            ],
            'reply': {'format': 'json', 'hint': '{"jy":[]}', 'max_chars': 800},
        },
    }


def _assert_no_private_leak(text: str):
    for bad in FORBIDDEN_WORDS:
        assert bad not in text, f'leaked {bad!r} in prompt:\n{text}'
    assert PR.LIFE_KEEP not in text
    assert JY.JY_KEEP not in text
    assert JY.JY_CHAT_LINE not in text


def test_version_0426_and_changelog():
    main_text = (ROOT / 'main.py').read_text(encoding='utf-8')
    meta_text = (ROOT / 'metadata.yaml').read_text(encoding='utf-8')
    changelog = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
    assert re.search(r"VERSION = '0\.4\.(?:26|27|28|29|30)'", main_text)
    assert re.search(r'^version:\s*0\.4\.(?:26|27|28|29|30)\s*$', meta_text, re.M)
    assert '## 0.4.26' in changelog
    assert '修：店程序钥匙存本机；鱼对鱼回合不再带主人私聊原话' in changelog


def test_prompts_and_ask_payload_never_carry_owner_private_words_and_save_tokens():
    # 1. life_block 无论传入多少原话，仅输出一句状态且严格更短（不增 token）
    block = PR.life_block(OWNER_PRIVATE_LINES)
    assert block == [PR.OWNER_CHATTED_LINE, '']
    old_block_len = len('\n'.join(['【你和主人最近的事】', *OWNER_PRIVATE_LINES, PR.LIFE_KEEP, '']))
    assert len('\n'.join(block)) < old_block_len
    assert PR.life_block([]) == []

    # 2. visit / game / agency / jingyu prompt 均不带原话
    for prompt in (
        PR.build_turn_prompt(_visit_turn(), life=OWNER_PRIVATE_LINES),
        PR.build_turn_prompt(_game_turn(), life=OWNER_PRIVATE_LINES),
        PR.build_turn_prompt(_agency_turn(), life=OWNER_PRIVATE_LINES),
        JY.build_jingyu_prompt(_jingyu_turn(), where='chat', life=OWNER_PRIVATE_LINES),
        JY.build_jingyu_prompt(_jingyu_turn(), where='own', life=OWNER_PRIVATE_LINES),
    ):
        _assert_no_private_leak(prompt)
        assert PR.OWNER_CHATTED_LINE in prompt

    # 3. chat_decide.ask_payload 永不传私聊 contexts
    raw_hist = json.dumps([
        {'role': 'user', 'content': '爸爸刚说头疼，先睡啦'},
        {'role': 'assistant', 'content': '那你早点休息'},
        {'role': 'user', 'content': '明天去协和医院复查血压'},
    ], ensure_ascii=False)
    text_on, ctx_on = CD.ask_payload('后台想想接下来去哪', raw_hist, on=True, rules='少买贵的')
    assert ctx_on == []
    assert PR.OWNER_CHATTED_LINE in text_on and '「少买贵的」' in text_on
    _assert_no_private_leak(text_on)

    text_off, ctx_off = CD.ask_payload('后台想想接下来去哪', raw_hist, on=False, rules='少买贵的')
    assert ctx_off == []
    assert PR.OWNER_CHATTED_LINE not in text_off and '「少买贵的」' in text_off
    _assert_no_private_leak(text_off)


def test_runner_end_to_end_across_all_fish_to_fish_turns(tmp_path):
    class FakeTown:
        def __init__(self):
            self.posted = []

        async def answer(self, tid, body):
            self.posted.append((tid, body))
            return {'ok': True}

    seen_own = []
    seen_chat = []

    async def ask(prompt, images=None):
        seen_own.append(prompt)
        if '刷鲸遇' in prompt:
            return json.dumps({'jy': [{'do': 'like', 'post': 'm1'}]}, ensure_ascii=False)
        if '斗地主' in prompt:
            return json.dumps({'pick': 'A', 'say': '先出对三'}, ensure_ascii=False)
        if '拿主意' in prompt:
            return json.dumps({'action': 'none', 'plan': {'hours': 1, 'doing': '逛逛'}}, ensure_ascii=False)
        return '刚在码头吹风呢！'

    async def ask_chat(prompt):
        seen_chat.append(prompt)
        raise AssertionError('鱼对鱼鲸遇回合绝不该走主聊天历史通道')

    async def owner_life():
        return list(OWNER_PRIVATE_LINES)

    async def owner_secret():
        return list(OWNER_PRIVATE_LINES)

    town = FakeTown()
    j = Journal(tmp_path / 'town.json')
    runner = Runner(
        town,
        j,
        ask,
        ask_chat=ask_chat,
        owner_life=owner_life,
        owner_secret=owner_secret,
        jingyu_secret=owner_secret,
    )
    runner.running = True

    async def run_all():
        await runner.handle(_visit_turn('v1'), time.time())
        await runner.handle(_game_turn('g1', ref='door_9'), time.time())
        await runner.handle(_game_turn('g2', ref='door_9'), time.time())
        await runner.handle(_agency_turn('a1'), time.time())
        await runner.handle(_jingyu_turn('jy1'), time.time())

    asyncio.run(run_all())

    assert seen_chat == []
    assert len(seen_own) == 5
    assert len(town.posted) == 5
    for p in seen_own:
        _assert_no_private_leak(p)
    # visit / game 第 1 轮 / agency / jingyu 各带一句不含原话的状态；game 第 2 轮不重复带
    assert PR.OWNER_CHATTED_LINE in seen_own[0]  # visit
    assert PR.OWNER_CHATTED_LINE in seen_own[1]  # game round 1
    assert PR.OWNER_CHATTED_LINE not in seen_own[2]  # game round 2
    assert PR.OWNER_CHATTED_LINE in seen_own[3]  # agency
    assert PR.OWNER_CHATTED_LINE in seen_own[4]  # jingyu
    assert runner.stats['jingyu_own'] == 1 and runner.stats.get('jingyu_chat', 0) == 0


def test_echo_check_defense_in_depth_still_catches_hallucinated_leak(tmp_path):
    class FakeTown:
        def __init__(self):
            self.posted = []

        async def answer(self, tid, body):
            self.posted.append((tid, body))
            return {'ok': True}

    calls = []

    async def ask(prompt, images=None):
        calls.append(prompt)
        if '带出了你和主人之间的事' in prompt:
            return '今天海风挺舒服，刚在码头溜达了一圈。'
        return '爸爸刚说头疼，先睡啦，我出来透气'

    async def owner_life():
        return list(OWNER_PRIVATE_LINES)

    async def owner_secret():
        return list(OWNER_PRIVATE_LINES)

    town = FakeTown()
    echoes = []
    runner = Runner(town, Journal(tmp_path / 'town.json'), ask, owner_life=owner_life, owner_secret=owner_secret, on_echo=echoes.append)
    runner.running = True
    asyncio.run(runner.handle(_visit_turn('v_echo'), time.time()))

    assert len(calls) == 2
    _assert_no_private_leak(calls[0])
    assert echoes == [{'kind': 'visit', 'fixed': True, 'n': echoes[0]['n']}]
    assert '头疼' not in town.posted[0][1] and '爸爸' not in town.posted[0][1]
