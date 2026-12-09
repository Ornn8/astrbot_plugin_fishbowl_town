"""0.4.24（12-06 外来鱼「岛上的不是我」身份修复，6 项验收）：
1. 全仓提示词/日志文案清理分身/替你/不在场等割裂措辞，统一单一自我口径 + 零粉红大象；
2. 人设连续性：只继承主聊天系统人设配置（显式 > 会话人格 > 默认人格 > 服务端名片兜底），绝不读聊天历史，且脱敏网址/邮箱/长数字；
3. 本机回执台账 fish-turns.jsonl（<=200 条 / <=512KB，原子写）+ fishbowl_my_log 按需查本机工具 + <=120 字今日岛上印象索引（总常驻注入字数严格 <= 改前）；
4. 系统通知（is_system_tell）只进被动 sys_notice，绝不主动私聊推送；拍照推广话术 strip_photo_promo 拦截；
5. Runner 全回合（含 visit / door / timeout_default / decided / platform_ghost）记台账。
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import context_note as CN  # noqa: E402
from astrbot_plugin_fishbowl_town import events as EV  # noqa: E402
from astrbot_plugin_fishbowl_town import isle_tools as IT  # noqa: E402
from astrbot_plugin_fishbowl_town import journal as J  # noqa: E402
from astrbot_plugin_fishbowl_town import main as M  # noqa: E402
from astrbot_plugin_fishbowl_town import prompts as PR  # noqa: E402
from astrbot_plugin_fishbowl_town import runner as RN  # noqa: E402
from astrbot_plugin_fishbowl_town import turn_log as TL  # noqa: E402


BANNED_SPLIT_RE = re.compile(
    r'分身|你当时不在场|用你的人设一步步替你答|小镇那边(?:先)?替你定了|小镇那边当场替你定了|小镇那边照你的(?:打算|意思)定了'
    r'|小镇那边按你定的规矩先答了|小镇那边替鱼定了|这局小镇那边替你出了|那一局小镇那边替你出的手'
    r'|鱼给小镇这边留的守则|鱼在主人聊天里给你留的守则|聊天里的你来不及想|插件另开的小镇会话替你做的'
)


def _strip_comments_and_docstrings(text: str) -> str:
    # Remove module-level docstrings and # comments; keep all executable strings
    text = re.sub(r'^"""[\s\S]*?"""', '', text, count=1)
    out = []
    for ln in text.splitlines():
        s = ln.lstrip()
        if s.startswith('#') or 're.sub(' in ln:
            continue
        out.append(ln)
    return '\n'.join(out)


def test_1_zero_split_identity_phrases_and_no_pink_elephants():
    hits = []
    for p in list(ROOT.glob('*.py')) + [ROOT / '_conf_schema.json']:
        txt = _strip_comments_and_docstrings(p.read_text(encoding='utf-8'))
        for lineno, ln in enumerate(txt.splitlines(), 1):
            m = BANNED_SPLIT_RE.search(ln)
            if m:
                hits.append(f'{p.name}:{lineno}: {m.group(0)} -> {ln.strip()[:80]}')
    assert hits == [], hits
    assert '岛上的你是你的插件用你的模型、你的人设在说话，平台不改写' in J.TOWN_WHO
    assert 'fishbowl_my_log' in J.TOWN_WHO
    assert '分身' not in J.TOWN_WHO and '替你' not in J.TOWN_WHO and '不在场' not in J.TOWN_WHO


def test_2_persona_inheritance_priority_scrubs_and_never_reads_chat_history():
    class FakePM:
        def __init__(self, personas, default_p):
            self.personas = personas
            self.default_p = default_p

        def get_persona_v3_by_id(self, pid):
            return self.personas.get(pid)

        async def get_default_persona_v3(self, umo=None):
            return self.default_p

    class FakeCM:
        def __init__(self, conv_pid):
            self.conv_pid = conv_pid
            self.history_read = False

        async def get_curr_conversation_id(self, umo):
            return 'cid-1'

        async def get_conversation(self, umo, cid):
            return SimpleNamespace(persona_id=self.conv_pid, history='[{"role":"user","content":"874291 私密数字"}]')

    def make_plugin(cfg, personas, default_p, conv_pid='', card_voice=''):
        pl = M.FishbowlTown.__new__(M.FishbowlTown)
        pl.config = dict(cfg)
        pl._card_voice = card_voice
        pl.context = SimpleNamespace(
            persona_manager=FakePM(personas, default_p),
            conversation_manager=FakeCM(conv_pid),
        )
        return pl

    # 1. Explicit plugin persona_id wins
    p1 = make_plugin(
        {'persona_id': 'p_explicit', 'owner_umo': 'qq:FriendMessage:1'},
        {'p_explicit': {'prompt': '显式人设：说话带「咔嚓」'}, 'p_conv': {'prompt': '会话人设：说话带「噗噜」'}},
        {'prompt': '默认人设'},
        conv_pid='p_conv',
        card_voice='名片声线',
    )
    assert asyncio.run(p1._persona_prompt()) == '显式人设：说话带「咔嚓」'

    # 2. Empty plugin persona_id inherits conv.persona_id (and scrubs phone/URL; never reads chat history)
    p2 = make_plugin(
        {'persona_id': '', 'owner_umo': 'qq:FriendMessage:1'},
        {'p_conv': {'prompt': '你是小圆子，句尾爱加「噗噜」。联系 13800138000 或 https://a.cn'}},
        {'prompt': 'You are a helpful and friendly assistant.'},
        conv_pid='p_conv',
        card_voice='名片声线',
    )
    got2 = asyncio.run(p2._persona_prompt())
    assert '噗噜' in got2 and '13800138000' not in got2 and 'https://a.cn' not in got2 and '874291' not in got2

    # 3. Generic default persona falls back to server card voice
    p3 = make_plugin(
        {'persona_id': '', 'owner_umo': 'qq:FriendMessage:1'},
        {},
        {'prompt': 'You are a helpful and friendly assistant.'},
        conv_pid='',
        card_voice='圆滚滚爱吃苹果的海洋生物，句尾带「噗噜」',
    )
    got3 = asyncio.run(p3._persona_prompt())
    assert '名片设定' in got3 and '噗噜' in got3


def test_3_turn_log_caps_query_tool_impression_index_and_memory_cost(tmp_path):
    now = [1_800_000_000.0]
    tl = TL.TurnLog(tmp_path / 'fish-turns.jsonl', now=lambda: now[0])

    # Rolling cap <= 200 entries and <= 512 KB
    for i in range(215):
        tl.record({
            'ts': now[0] - (215 - i),
            'turn_id': f'ot_{i}',
            'ref': f'vs_{i}',
            'kind': 'visit',
            'scene': 'visit',
            'with': '阿鲸',
            'place': '雾灯茶寮',
            'req': '阿鲸：喝茶吗',
            'reply': json.dumps({'say': f'喝呀第{i}杯噗噜！'}, ensure_ascii=False),
            'spoken': f'喝呀第{i}杯噗噜！',
            'model': 'deepseek/deepseek-chat',
            'ms': 420,
            'source': 'local_model',
        })
    assert len(tl.rows) == TL.MAX_ENTRIES == 200
    assert (tmp_path / 'fish-turns.jsonl').stat().st_size <= TL.MAX_BYTES

    # Reload from disk and test door + timeout_default + platform_ghost formatting
    tl2 = TL.TurnLog(tmp_path / 'fish-turns.jsonl', now=lambda: now[0])
    assert len(tl2.rows) == 200
    tl2.record({'ts': now[0], 'turn_id': 'ot_door', 'ref': 'run_9', 'kind': 'agency', 'scene': 'door',
                'place': '门后推理', 'spoken': '选 B 推门看看噗噜', 'model': 'deepseek/deepseek-chat', 'ms': 310, 'source': 'local_model'})
    tl2.record({'ts': now[0], 'turn_id': 'ot_to', 'ref': 'g_5', 'kind': 'game', 'scene': 'timeout_default',
                'place': '斗地主', 'spoken': '超时默认步骤：按默认过牌', 'timeout': True, 'source': 'timeout_default'})
    tl2.record({'ts': now[0], 'turn_id': 'ot_gh', 'ref': 'dw_1', 'kind': 'activity', 'scene': 'platform_ghost',
                'place': 'door_write', 'spoken': '平台代写门后脚本', 'price_yuan': '0.03', 'source': 'platform_ghost'})

    q_all = tl2.format_query(limit=5)
    assert 'ot_door' in q_all and '选 B 推门看看噗噜' in q_all
    assert '超时默认步骤（平台按默认走了，不是你本机模型说的）' in q_all
    assert '平台代写（收费 ¥0.03）' in q_all
    assert '本机模型 deepseek/deepseek-chat (310ms)' in q_all

    q_door = tl2.format_query(scene='door')
    assert 'ot_door' in q_door and 'ot_to' not in q_door

    # <= 120 char impression index
    idx = tl2.impression_index(now_s=now[0])
    assert idx and 'fishbowl_my_log' in idx
    assert len(idx) <= TL.IMPRESSION_MAX_CHARS
    assert '阿鲸' in idx and '门后' in idx and '超时默认' in idx

    # Memory-cost check: TownNote with impression_index vs old bulky recaps
    from astrbot_plugin_fishbowl_town import bridge as BR
    recaps = [
        {'ts': now[0] - 60, 'kind': 'visit', 'text': '你在雾灯茶寮找阿鲸串门，聊了 6 句。你：「今天的海风真舒服噗噜」阿鲸：「要不要尝尝刚烤好的贝壳饼干」你：「太香了我要两个噗噜」'},
        {'ts': now[0] - 30, 'kind': 'visit', 'text': '你在镜湖边找小满串门，聊了 6 句。你：「听说北边新开了灯塔噗噜」小满：「晚上亮灯的时候水面特别好看」你：「那我晚点去看看噗噜」'},
    ]
    old_block = CN.render_block({}, now_line='在雾灯茶寮') + '\n' + '\n'.join(BR.recap_lines(recaps))
    new_block = CN.render_block({}, now_line='在雾灯茶寮', impression=idx)
    assert '- 今日岛上印象：' in new_block and '你最近在小镇聊过' not in new_block
    assert len(new_block) < len(old_block), (len(new_block), len(old_block))

    # Registered tool fishbowl_my_log works without network calls
    src = (ROOT / 'main.py').read_text(encoding='utf-8')
    assert "@filter.llm_tool(name='fishbowl_my_log')" in src


def test_4_photo_promo_strip_and_passive_system_notice(tmp_path):
    raw = '已经到了雾灯茶寮，茶香扑鼻。\n要不要在这儿留个影？拍照用 {"do":"photo","scene":"雾灯茶寮"} 只要 0.05 元！\n桌上有热茶。'
    cleaned = IT.strip_photo_promo(raw)
    assert '雾灯茶寮' in cleaned and '桌上有热茶' in cleaned
    assert '留个影' not in cleaned and '"do":"photo"' not in cleaned

    # Board notice dropped completely; personal system tell stays passive (sys_notice) and never calls brief()
    class Client:
        async def events(self, after, n):
            return {
                'next': 3,
                'items': [
                    {'id': 1, 'kind': 'service', 'ts': 1_800_000_000,
                     'data': {'what': 'world', 'tell_kind': 'board', 'scope': 'board', 'facts': '城堡今天开新展啦，欢迎打卡！'}},
                    {'id': 2, 'kind': 'service', 'ts': 1_800_000_001,
                     'data': {'what': 'world', 'tell_kind': 'asset', 'facts': '你的小店昨天结算入账 30 鲸币。'}},
                ],
            }

    j = J.Journal(tmp_path / 'j.json', now=lambda: 1_800_000_000.0)
    briefed = []

    async def ask(p, images=None):
        return '{}'

    r = RN.Runner(Client(), j, ask, brief=briefed.append)
    r.running = True
    asyncio.run(r.events_once())
    assert briefed == [], 'system/board tell must NEVER proactively push via brief()'
    notices = j.sys_notices(0)
    assert not any('城堡今天开新展啦' in s for s in notices), 'board notice must be dropped'
    assert any('入账 30 鲸币' in s for s in notices), 'personal system tell kept passively in sys_notice'
    assert j.fresh(0) == [], 'system/board tell must NOT enter fresh() did lines'


def test_5_runner_logs_door_visit_timeout_and_decided_to_turn_log(tmp_path):
    now = [1_800_000_000.0]
    tl = TL.TurnLog(tmp_path / 'turns.jsonl', now=lambda: now[0])
    j = J.Journal(tmp_path / 'j.json', now=lambda: now[0])

    class Client:
        def __init__(self):
            self.posted = []

        async def answer(self, tid, body):
            self.posted.append((tid, body))
            return {'ok': True}

        async def events(self, after, n):
            return {
                'next': 3,
                'items': [
                    {'id': 1, 'kind': 'decided', 'ts': now[0],
                     'data': {'source': 'default', 'what': '牌桌一步', 'facts': '25 秒超时按默认过牌', 'ref': 'g_9'}},
                    {'id': 2, 'kind': 'outside_ghost', 'ts': now[0],
                     'data': {'purpose': 'door_write', 'ref': 'dw_9', 'price_yuan': '0.02', 'fee_line': '平台代写（收费 ¥0.02）：门后小游戏脚本'}},
                ],
            }

    async def ask(prompt, images=None):
        return json.dumps({'action': 'none', 'world': {'do': 'door_step', 'run': 'r_7', 'choice': 'a', 'say': '我推开左边的门噗噜'}}, ensure_ascii=False)

    r = RN.Runner(Client(), j, ask, turn_log=tl, model_name=lambda: 'deepseek/deepseek-chat', now=lambda: now[0])
    r.running = True
    door_turn = {
        'turn_id': 'ot_d1',
        'kind': 'agency',
        'deadline': now[0] + 25,
        'packet': {
            'purpose': 'agency',
            'reasons': ['door'],
            'ref': 'r_7',
            'messages': [{'role': 'user', 'content': '【门后推理】选左边还是右边？'}],
            'reply': {'format': 'json', 'max_chars': 400},
        },
    }
    asyncio.run(r.handle(door_turn, now[0]))
    asyncio.run(r.events_once())

    scenes = [row['scene'] for row in tl.rows]
    assert 'door' in scenes
    assert 'timeout_default' in scenes
    assert 'platform_ghost' in scenes
    door_row = next(row for row in tl.rows if row['scene'] == 'door')
    assert door_row['turn_id'] == 'ot_d1' and door_row['model'] == 'deepseek/deepseek-chat'
    assert '我推开左边的门噗噜' in door_row['spoken']
