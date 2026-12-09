"""0.4.22 室内光照图（小镇 12-04 feat/1205-inside-bake）：主人说「交吧」以后，插件先在本机后台把要交的那一版烘一遍（recipe_to_blend.py --bake-glb），
烘好自动交、告诉鱼；烘不成交没烘的那一版、说为什么；烘的时候主人说不做了就不交；插件重启了接着烘，两次不成交没烘的；no_bake=true 当场交。"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import cobuild as C  # noqa: E402

from test_cobuild import INSIDE, OWNER, arg  # noqa: E402
from test_cobuild import setup as cb_setup  # noqa: E402

LM = {'px': 512, 'kb': 140, 'secs': 48.2, 'cm': 3.1, 'exposure': 0.7}


def run(c):
    return asyncio.run(c)


def baker(b, mode='ok'):
    """FakeBlender 加上 --bake-glb：ok 写一份带光照图的；late 照原样拷、notes 说没烘完；crash Blender 没给结果。"""
    plain, seen = b.run, []

    async def go(blender, args, **kw):
        a = [str(x) for x in args]
        if a[0] != '--bake-glb':
            return await plain(blender, args, **kw)
        seen.append((a, kw))
        src, out = Path(a[1]), Path(arg(a, '--out-glb'))
        if mode == 'ok':
            out.write_bytes(b'glTF LIT ' + src.read_bytes())
            res = {'cobuild': 1, 'ok': True, 'mode': 'bake', 'inside': True, 'numbers': {'kb': 230, 'floor': 2, 'lightmap': LM}, 'problems': [],
                   'notes': ['烘了光照图：512 × 512 像素、140 KB'], 'secs': 50}
        elif mode == 'late':
            out.write_bytes(src.read_bytes())
            res = {'cobuild': 1, 'ok': True, 'mode': 'bake', 'inside': True, 'numbers': {'kb': 90, 'floor': 2}, 'problems': [],
                   'notes': ['没烘光照图：600 秒内没烘完（这台电脑慢一些），交的是没烘的那一版'], 'secs': 600}
        else:
            return {'ok': False, 'result': None, 'why': ['Blender 超过 690 秒还没做完，停掉了（楼太复杂，或者这台电脑太忙）'], 'code': 1, 'killed': True}
        Path(arg(a, '--json-out')).write_text(json.dumps(res, ensure_ascii=False), 'utf-8')
        return {'ok': True, 'result': res, 'why': []}

    b.run = go
    return seen


async def ready(cb):
    await cb.start('L-0185', '一个柜台', True, 2)
    await cb.make(INSIDE)
    cb.observe_owner(OWNER, '交吧')


def setup(tmp_path, mode='ok'):
    cb, b, town, told, j = cb_setup(tmp_path, bake=True)
    seen = baker(b, mode)
    cb.run = b.run
    return cb, b, town, told, seen


def test_jiao_ba_bakes_in_the_background_then_hands_in_the_lit_floor_and_tells_her(tmp_path):
    cb, b, town, told, seen = setup(tmp_path)

    async def flow():
        await ready(cb)
        sub = await cb.submit(OWNER)
        assert '交之前先在这台电脑上给第 1 版烘光照图' in sub['text'] and '烘好自动交上岛' in sub['text'], sub['text']
        assert cb.active()['baking']['n'] == 1 and cb.active()['baking']['words'] == '交吧'
        assert '正在烘光照图' in (await cb.submit(OWNER))['text']                    # 再说一次交：不重烘、不重交
        assert '正在后台烘光照图' in (await cb.status())['text']
        await cb._bake_task
        a, kw = seen[0]
        assert arg(a, '--bake-glb').endswith('floor2.glb') and arg(a, '--out-glb').endswith('floor2.lit.glb') and arg(a, '--room').endswith('room.json')
        assert arg(a, '--bake-secs') == str(C.BAKE_S) and kw['timeout'] == C.BAKE_S + C.BAKE_GRACE_S and arg(a, '--bake-threads') == str(C.blender_threads())
        sent = [x[1] for x in town.sent if x[0] == 'inside']
        assert len(sent) == 1 and sent[0]['glb'].startswith(b'glTF LIT ') and sent[0]['name'] == 'floor2.glb' and sent[0]['owner_words'] == '交吧'
        d = cb.active()
        assert 'baking' not in d and d['submitted']['iid'] == 'Iabc123456' and d['submitted']['n'] == 1
        assert '带着光照图交的（512 像素、140 KB，烘了 48 秒）' in told[-1][0] and '量好了才报价' in told[-1][0], told[-1]
    run(flow())


def test_a_bake_that_does_not_finish_hands_in_the_unbaked_floor_and_says_why(tmp_path):
    for mode, why in (('late', '600 秒内没烘完'), ('crash', '超过 690 秒还没做完')):
        cb, b, town, told, seen = setup(tmp_path / mode, mode)

        async def flow():
            await ready(cb)
            await cb.submit(OWNER)
            await cb._bake_task
            sent = [x[1] for x in town.sent if x[0] == 'inside']
            assert len(sent) == 1 and sent[0]['glb'][:5] == b'glTF ' and not sent[0]['glb'].startswith(b'glTF LIT')
            assert '光照图没烘成' in told[-1][0] and why in told[-1][0] and '交的是没烘的那一版' in told[-1][0], told[-1]
        run(flow())


def test_stop_while_baking_hands_nothing_in_and_no_bake_hands_in_at_once(tmp_path):
    cb, b, town, told, seen = setup(tmp_path)

    async def flow():
        await ready(cb)
        await cb.submit(OWNER)
        cb.stop()
        await cb._bake_task
        assert not [x for x in town.sent if x[0] == 'inside']
        cb2, b2, town2, told2, seen2 = setup(tmp_path / 'now')
        await ready(cb2)
        sub = await cb2.submit(OWNER, bake=False)
        assert not seen2 and '量好了才报价' in sub['text'] and [x for x in town2.sent if x[0] == 'inside']
    run(flow())


def test_a_restart_mid_bake_bakes_again_then_after_two_tries_hands_in_the_unbaked_floor(tmp_path):
    cb, b, town, told, seen = setup(tmp_path)

    async def flow():
        await ready(cb)
        d = cb.active()
        v = cb.current(d)
        d['baking'] = {'n': v['n'], 'at': cb.now(), 'words': '交吧', 'tries': 1}    # 像插件重启前存下的：没有在跑的任务
        cb.save()
        await cb.tick()
        assert cb._bake_task is not None and d['baking']['tries'] == 2
        await cb._bake_task
        assert [x for x in town.sent if x[0] == 'inside'][0][1]['glb'].startswith(b'glTF LIT ')
        cb2, b2, town2, told2, seen2 = setup(tmp_path / 'twice')
        await ready(cb2)
        d2 = cb2.active()
        d2['baking'] = {'n': cb2.current(d2)['n'], 'at': cb2.now(), 'words': '交吧', 'tries': 2}
        await cb2.tick()
        sent = [x[1] for x in town2.sent if x[0] == 'inside']
        assert not seen2 and len(sent) == 1 and not sent[0]['glb'].startswith(b'glTF LIT') and 'baking' not in d2
        assert '试了两次都没烘完' in told2[-1][0], told2[-1]
    run(flow())


def test_the_tool_has_no_bake_and_the_script_knows_bake_glb():
    main = (ROOT / 'main.py').read_text('utf-8')
    assert 'no_bake: bool = False' in main and 'no_bake(boolean): do=submit 交室内' in main
    script = C.SCRIPT_FILE.read_text('utf-8')
    assert '"--bake-glb"' in script and 'def bake_light(' in script and 'def run_bake_only(' in script
