"""0.4.23（12-06 P0-4）：
1. 去掉「别在主聊天提鲸遇」类禁令（jingyu.JY_INTRO、tool_jingyu、tool_phone）。
2. 把「今天上报 / 新合照 / 牌局名次」等真事放进现有近况槽（context_note.TownNote），主人下次主动开口那一轮可顺嘴提一句。
3. 不新增主动推送（NEEDS_HER 不扩）、不加回合、严守 AstrBot 市场禁 stdlib logging 规矩。
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from astrbot_plugin_fishbowl_town import context_note as CN, events as EV, jingyu as JY, journal as J, runner as R

ROOT = Path(__file__).resolve().parent.parent


def test_version_and_no_jingyu_prohibition():
    main_text = (ROOT / 'main.py').read_text(encoding='utf-8')
    meta_text = (ROOT / 'metadata.yaml').read_text(encoding='utf-8')
    assert re.search(r"VERSION = '0\.4\.(?:23|24|25|26|27|28|29|30)'", main_text)
    assert re.search(r'^version:\s*0\.4\.(?:23|24|25|26|27|28|29|30)\s*$', meta_text, re.M)

    assert '主人在聊天里自己说起鲸遇，你照常说' not in JY.JY_INTRO
    assert '不会出现在你和主人的聊天里；主人想看' not in JY.JY_INTRO
    assert '顺嘴提一句' in JY.JY_INTRO
    assert '主人没提鲸遇时不用调用' not in main_text
    assert '那一来一回不在你们的聊天里' not in main_text


def test_paper_group_photo_and_game_rank_enter_existing_context_note_without_proactive_push(tmp_path):
    now = [10_000.0]
    journal = J.Journal(tmp_path / 'town.json', now=lambda: now[0])
    pushed = []

    class FakeClient:
        async def events(self, after=None, limit=50):
            return {
                'next': 3,
                'items': [
                    {'id': 1, 'kind': 'paper', 'data': {'facts': '《肥鱼日报》写到贝壳码头的新茶摊'}},
                    {'id': 2, 'kind': 'media', 'data': {'what': 'photo_done', 'facts': '你和小栗的合照洗出来了（1张），放进了相册。你付了58鲸币。'}},
                    {'id': 3, 'kind': 'digest', 'data': {'game_zh': '默契电波', 'result': '赢了', 'rank': 1}},
                ],
            }

    async def tell(prompt):
        pushed.append(prompt)

    runner = R.Runner(FakeClient(), journal, ask=lambda *a, **kw: None, tell=tell, now=lambda: now[0])
    asyncio.run(runner.events_once())

    # 不新增主动推送
    assert pushed == []
    assert 'paper' not in EV.NEEDS_HER
    assert 'media' not in EV.NEEDS_HER
    assert 'digest' not in EV.NEEDS_HER

    # 三件真事都已进入现有近况槽（journal.fresh -> TownNote.for_turn）
    fresh = journal.fresh(0)
    joined = '\n'.join(fresh)
    assert '今天上了日报' in joined
    assert '合照洗出来了' in joined
    assert '58鲸币' not in joined
    assert '第 1 名' in joined

    async def fetch_bonds():
        return {}

    async def fetch_now():
        return {'line': '在贝壳码头逛街', 'at': now[0]}

    note = CN.TownNote(fetch_bonds=fetch_bonds, fetch_now=fetch_now, journal=journal, now=lambda: now[0])
    # 主人第一次主动开口：在现有近况槽中附带这三件真事和顺嘴提一句的引导
    out = asyncio.run(note.for_turn('owner:private:1'))
    assert '今天上了日报' in out
    assert '合照洗出来了' in out
    assert '第 1 名' in out
    assert '顺嘴提一句' in out
    assert re.search(r'不催(?:他|主人)来小镇', out)
