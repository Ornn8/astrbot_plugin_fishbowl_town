"""0.4.18（#56 下一轮，汐、灯 11-27 第 3、7、8 条；协调 11-28；和 DSH 0.9.22 test/plugin56b-0922.test.mjs 同一套用例）：
3  小镇代打的那几手（下一步回合的 packet.missed）记进这一局，标成「小镇代打」，不算她出的；
7  小镇替她定的事（事件 decided：source default / plan / auto）只记日志，不叫她开口；
8  盖楼出错带 searched_paths 和要找的文件名（Blender、recipe_to_blend.py、lot.json）；
另：小手机约见面 11-28 09:04 起对所有鱼开放，她看到的那句照小镇 phone.py _meet_at（in_hours 或 at "HH:MM"）。"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import cobuild as C  # noqa: E402
from astrbot_plugin_fishbowl_town import events as E  # noqa: E402
from astrbot_plugin_fishbowl_town import prompts  # noqa: E402
from astrbot_plugin_fishbowl_town.bridge import recap_game  # noqa: E402
from astrbot_plugin_fishbowl_town.journal import Journal  # noqa: E402
from astrbot_plugin_fishbowl_town.runner import Runner  # noqa: E402


def turn(tid, missed=None):
    return {'turn_id': tid, 'kind': 'game', 'deadline': time.time() + 25,
            'packet': {'ref': 'g_7', 'game': 'ddz', 'purpose': 'play', 'seat': 2, 'as': '小雫',
                       'messages': [{'role': 'system', 'content': '只输出JSON'}, {'role': 'user', 'content': 'A. 33\nB. 过'}],
                       'reply': {'format': 'json', 'hint': '{"pick":"A","say":"…"}', 'max_chars': 140}, **({'missed': missed} if missed else {})}}


class Client:
    def __init__(self, items=()):
        self.posted, self.items = [], list(items)

    async def answer(self, tid, body):
        self.posted.append((tid, body))
        return {'ok': True}

    async def events(self, after, n):
        return {'next': len(self.items), 'items': self.items}


def test_3_the_moves_the_town_played_go_into_the_record_as_town_played_before_her_own_and_are_not_hers(tmp_path):
    async def ask(prompt):
        return json.dumps({'pick': 'A', 'say': '压'}, ensure_ascii=False)
    j = Journal(tmp_path / 'j.json')
    r = Runner(Client(), j, ask)
    r.running = True
    asyncio.run(r.handle(turn('ot_1', [{'cause': 'timeout', 'purpose': 'play', 'seq': 4, 'move': 'pass'}, {'cause': 'invalid', 'purpose': 'play', 'seq': 6, 'move': ''}]), time.time()))
    g = j.table_raw('g_7')
    assert [(m['play'], bool(m.get('auto'))) for m in g['moves']] == [('小镇代打：pass', True), ('小镇代打', True), ('33', False)]
    t = j.table('g_7')
    assert '你自己出了 1 手' in t['note']                                          # only her own move
    assert '小镇代打：pass、小镇代打、33「压」' in t['moves']
    recap = recap_game({'title': '斗地主', 'moves': g['moves']})
    assert '你出了 1 手（33）' in recap and '小镇代打了 2 手' in recap


def test_3_no_missed_field_nothing_new(tmp_path):
    j = Journal(tmp_path / 'j.json')
    j.auto_moves('g_1', None)
    j.auto_moves('g_1', [])
    j.auto_moves('', [{'move': 'pass'}])
    assert j.table_raw('g_1') is None
    j.auto_moves('g_1', [{'cause': 'timeout', 'move': 'pass'}] * 9)
    assert len(j.table_raw('g_1')['moves']) == 4                              # at most 4 per packet (the town keeps 4)


def item(source, what, facts):
    return {'id': 9, 'kind': 'decided', 'ts': 1, 'data': {'source': source, 'what': what, 'facts': facts, 'ref': 'g_1', 'hour': 10}}


def test_7_decided_is_quiet_with_how_it_was_decided_and_the_facts():
    assert 'decided' in E.QUIET
    assert E.describe(item('auto', '饭票换鲸币', '鲸币不够，小镇从饭票替你换了 13 鲸币：每枚 ¥0.0045，扣饭票 ¥0.0585')) == \
        '· 小镇替她定的事（小镇自动办的·饭票换鲸币）：鲸币不够，小镇从饭票替你换了 13 鲸币：每枚 ¥0.0045，扣饭票 ¥0.0585'
    assert E.describe(item('default', '牌桌一步', '25 秒内没答，小镇按默认替你走了一步（斗地主）')) == \
        '· 小镇替她定的事（按默认·牌桌一步）：25 秒内没答，小镇按默认替你走了一步（斗地主）'
    assert '（照她的计划·计划里的一站）' in E.describe(item('plan', '计划里的一站', '照你计划里写的，小镇在小镇饭馆替你买了「一碗热汤面」'))
    assert E.describe(item('nope', '', '')) == '· 小镇替她定的事（小镇定的）'


def test_7_the_runner_logs_it_and_does_not_wake_her_or_write_it_in_her_notebook(tmp_path):
    told, logged = [], []

    class Log:
        def info(self, m, *a):
            logged.append(str(m))

        def warning(self, *a):
            pass
        debug = error = warning

    async def ask(prompt):
        return '{}'

    async def tell(prompt):
        told.append(prompt)
    j = Journal(tmp_path / 'j.json')
    r = Runner(Client([item('auto', '饭票换鲸币', '换了 13 鲸币')]), j, ask, tell=tell, log=Log())
    r.running = True
    asyncio.run(r.events_once())
    assert told == []
    assert any('小镇替她定的事：（小镇自动办的·饭票换鲸币）：换了 13 鲸币' in m for m in logged), logged
    assert '换了 13 鲸币' not in json.dumps(json.loads((tmp_path / 'j.json').read_text('utf-8')) if (tmp_path / 'j.json').exists() else {}, ensure_ascii=False)


def test_8_blender_not_found_says_every_place_it_looked_and_the_file_it_looks_for():
    async def version(p):
        return None
    none = asyncio.run(C.find_blender('/nowhere/blender', platform='linux', env={'PATH': '/a:/b:/c:/d:/e:/f'}, home='', listdir=lambda d: [],
                                      exists=lambda p: False, version=version))
    assert '/nowhere/blender' in none['searched'] and '/usr/bin/blender' in none['searched'] and '/f/blender' in none['searched']
    line = C.blender_text(none, '/nowhere/blender', platform='linux').split('\n')[-1]
    assert line.startswith('searched_paths: ["/nowhere/blender",')
    assert line.endswith('；要找的文件：blender（Blender 4.2 或更新）；没找到：blender')
    assert '个没列）' in line                                                     # capped at 12

    async def v5(p):
        return (5, 2, 0)
    ok = asyncio.run(C.find_blender('', platform='linux', env={'PATH': '/b'}, home='', listdir=lambda d: [], exists=lambda p: p == '/b/blender', version=v5))
    assert 'searched_paths' not in C.blender_text(ok, platform='linux')
    assert C.blender_text({'ok': False, 'why': 'none'}).endswith('别的照常。')     # old callers: as before
    assert C.searched_line([], []) == ''
    assert C.searched_line(['C:\\B\\blender.exe'], ['blender.exe'], ['blender.exe']) == 'searched_paths: ["C:\\\\B\\\\blender.exe"]；要找的文件：blender.exe；没找到：blender.exe'


def test_8_the_plugins_own_script_missing_is_said_plainly_blender_is_not_started():
    spawned = []
    r = asyncio.run(C.run_blender('B', [], script=ROOT / 'cobuild_scripts' / 'gone.py', spawn=lambda cmd, t: spawned.append(cmd)))
    assert spawned == [] and r['ok'] is False
    assert r['why'][0].startswith('插件自带的脚本 gone.py 不在 ') and r['why'][0].endswith('cobuild_scripts（插件装得不全，重新装一次插件）')


def test_8_a_make_that_fails_carries_the_blender_the_script_and_lot_json_it_used_and_which_one_is_missing(tmp_path):
    blender = tmp_path / 'blender.exe'
    blender.write_text('')

    class Town:
        async def isle_build_guide(self, lot):
            return {'ok': True, 'lot': lot, 'lot_name': '海边小屋地', 'text': '【建模说明】……', 'limits': {}, 'lot_json': {'w': 12, 'd': 10}}

    async def find(_conf):
        return {'ok': True, 'path': str(blender), 'version': (5, 2, 4), 'why': '', 'searched': [str(blender)]}

    async def run(b, args, **kw):
        return {'ok': False, 'result': None, 'why': ['第 1 个形状没有 type']}

    async def tell(text, files, kind='edit'):
        return True
    cb = C.Cobuild(tmp_path / 'build', town=lambda: Town(), find=find, run=run, layer_run=run, tell=tell, settle_s=0.01)

    async def go():
        await cb.start(lot='L-0107')
        d = cb.active()
        lot_json = cb.draft_dir(d) / 'lot.json'
        os.remove(lot_json)                                                     # say the island's lot.json went missing
        return lot_json, await cb.make(recipe={'shapes': [{'type': 'box', 'pos': [0, 0, 0], 'size': [1, 1, 1]}]})
    lot_json, r = asyncio.run(go())
    assert '第 1 个形状没有 type' in r['text']
    want = f"searched_paths: {json.dumps([str(blender), str(C.SCRIPT_FILE), str(lot_json)], ensure_ascii=False, separators=(',', ':'))}" \
           '；要找的文件：blender.exe、recipe_to_blend.py、lot.json；没找到：lot.json'
    assert r['text'].split('\n')[-1] == want


def test_phone_meet_wording_follows_the_towns_meet_at_and_drops_the_old_quiet_line():
    note = prompts.SOCIAL_NOTE
    assert '新的见面先不约' not in note
    for w in ('in_hours', '"HH:MM"', '北京时间', '不到半小时挪到明天', '都不写约不成'):
        assert w in note, w
    for f in ROOT.glob('*.py'):
        assert '新的见面先不约了' not in f.read_text('utf-8'), f.name
