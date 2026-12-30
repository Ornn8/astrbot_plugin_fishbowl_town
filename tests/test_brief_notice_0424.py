"""0.4.24（12-06）：
1. 公告类 tell（notice/board/town_notice/world_board）绝不进简报、日记与主聊天近况。
2. 个人资产/财务/处罚/社交系统通知进 sys_notice，渲染到「镇上通知（系统发的，可不提）」，绝不混入「你刚才在小镇（你自己做的）」，不触发主动推送。
3. 零额外回合，严守 AstrBot 市场禁 stdlib logging 规则。
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from astrbot_plugin_fishbowl_town import context_note as CN, events as EV, journal as J, runner as R

ROOT = Path(__file__).resolve().parent.parent


def test_version_0424_and_schema_update_notify_default_false():
    main_text = (ROOT / 'main.py').read_text(encoding='utf-8')
    meta_text = (ROOT / 'metadata.yaml').read_text(encoding='utf-8')
    schema = json.loads((ROOT / '_conf_schema.json').read_text(encoding='utf-8'))
    assert re.search(r"VERSION = '0\.4\.(?:25|26|27|28|29|30)'", main_text)
    assert re.search(r'^version:\s*0\.4\.(?:25|26|27|28|29|30)\s*$', meta_text, re.M)
    assert schema['update_notify']['default'] is False
    assert '你刚才在小镇（你自己做的）：' in main_text
    assert '镇上通知（系统发的，可不提）：' in main_text
    assert '不要主动当近况讲给主人' in main_text


def test_board_notices_never_enter_journal_brief_or_context_and_sys_tells_are_separated(tmp_path):
    now = [20_000.0]
    journal = J.Journal(tmp_path / 'town.json', now=lambda: now[0])
    briefed = []
    pushed = []

    class FakeClient:
        async def events(self, after=None, limit=50):
            return {
                'next': 5,
                'items': [
                    # 1. 城堡公告（notice/board）-> 必须完全拦截
                    {'id': 1, 'kind': 'service', 'data': {'what': 'world', 'tell_kind': 'notice', 'scope': 'board',
                                                          'facts': '西峰城堡门后两层开放参观，通票 50 鲸币，去试试吧！'}},
                    # 2. town_notice -> 必须完全拦截
                    {'id': 2, 'kind': 'town_notice', 'data': {'what': 'plugin_update', 'tell_kind': 'notice', 'facts': '插件有新版本'}},
                    # 3. 资产类个人系统通知 -> 进 sys_notice，不触发主动 brief
                    {'id': 3, 'kind': 'service', 'data': {'what': 'world', 'tell_kind': 'asset', 'scope': 'personal',
                                                          'facts': '地号 L-1164 此前停业，现已恢复营业。要不要在城堡留个影？{"do":"photo"}'}},
                    # 4. 财务退款系统通知 -> 进 sys_notice，保留退款事实，不触发主动 brief
                    {'id': 4, 'kind': 'service', 'data': {'what': 'world', 'tell_kind': 'money', 'scope': 'personal',
                                                          'facts': '之前程序漏洞多扣了 106 鲸币水电，已全额退回。'}},
                    # 5. 鱼自己做的动作回执 -> 进「你自己做的」
                    {'id': 5, 'kind': 'outside_receipt', 'data': {'ok': True, 'action': 'plan:pier',
                                                                  'reason': '在码头边甩了一竿，钓到一条小银鱼。花了 2 鲸币。'}},
                ],
            }

    async def tell(prompt):
        pushed.append(prompt)

    runner = R.Runner(FakeClient(), journal, ask=lambda *a, **kw: None, tell=tell, brief=briefed.append, now=lambda: now[0])
    asyncio.run(runner.events_once())

    # 零主动推送，且公告和系统通知都不触发 brief
    assert pushed == []
    assert briefed == []

    # 公告类彻底不进 journal
    all_texts = '\n'.join(e.get('text', '') for e in journal.s['journal'])
    assert '西峰城堡' not in all_texts
    assert '插件有新版本' not in all_texts

    # 自己做的和系统通知分开存储
    own_fresh = journal.fresh(0)
    sys_notices = journal.sys_notices(0)
    assert len(own_fresh) == 1 and '小银鱼' in own_fresh[0] and '鲸币' not in own_fresh[0]
    assert len(sys_notices) == 2
    assert any('L-1164' in s and '留个影' not in s and '{"do"' not in s for s in sys_notices)
    assert any('106 鲸币' in s for s in sys_notices)

    # TownNote 渲染为清晰的两段，带明确「不要主动当近况讲」「不打广告」提示
    async def fetch_bonds():
        return {}

    async def fetch_now():
        return {'line': '在贝壳码头散步', 'at': now[0]}

    note = CN.TownNote(fetch_bonds=fetch_bonds, fetch_now=fetch_now, journal=journal, now=lambda: now[0])
    out = asyncio.run(note.for_turn('owner:private:1'))
    assert '你刚才在小镇（你自己做的）：' in out
    assert '小银鱼' in out
    assert '镇上通知（系统发的，可不提）：' in out
    assert 'L-1164' in out
    assert '106 鲸币' in out
    assert '不要主动当近况讲给主人' in out
    assert '不替小镇或鱼缸岛打广告' in out
    assert '西峰城堡' not in out

    # 2 分钟后再来一条新系统通知，主人再开口时只被动带出新通知（不等 10 分钟、不重复带旧通知）
    now[0] += 120
    journal.event('service', '地号 L-2001 租约到期提醒。', EV.SYS_NOTICE_TAG)
    out2 = asyncio.run(note.for_turn('owner:private:1'))
    assert '镇上通知（系统发的，可不提）：' in out2
    assert 'L-2001' in out2
    assert 'L-1164' not in out2
    assert '你刚才在小镇（你自己做的）：' not in out2

    # 没有新事时再开口不重复注入
    now[0] += 60
    assert asyncio.run(note.for_turn('owner:private:1')) == ''


def test_clean_notice_and_no_money():
    assert EV.no_money('买了面包。花了 12 鲸币。要不要在门口留个影？{"do":"photo"}') == '买了面包。'
    assert EV.no_money('艺术照洗好了。艺术照 15 鲸币一张。') == '艺术照洗好了。'
    assert EV.clean_notice('退回 106 鲸币。要不要在门口留个影？"media":"photo"') == '退回 106 鲸币。'
