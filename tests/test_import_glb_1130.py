"""11-30 主人手上有做好的、带贴图的 .glb：do="import"（主人 11-29「对，要支持」；小镇 feat/1130-upload-glb 的 own 栏；和 DSH 插件 do=import 同一套话）。
取说明（isle/build_guide）回包的 own_glb.on 是 true 才对她显示 import；关着时盖楼工具的说明、回话、报错和以前一字不差。
import：glb（本机路径）→ 复制进草稿目录 → 插件自带的 recipe_to_blend.py --from-glb 出一版（by: import）→ 预览图和 problems 照旧给主人 →
他说「交吧」→ submit 带 own=1 → own_off / review_refused / review_unavailable / refused 各说各的；报价多出的两行一行不落。"""
import asyncio
import json
import os
import re
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import cobuild as C  # noqa: E402
from astrbot_plugin_fishbowl_town.town_client import TownClient  # noqa: E402

from test_cobuild import FOUND, RECIPE, Clock, FakeBlender, FakeTown, Journal, OWNER, arg  # noqa: E402
from test_town_base import Net, Res  # noqa: E402

MAIN = (ROOT / 'main.py').read_text(encoding='utf-8').replace('\r\n', '\n')


def run(c):
    return asyncio.run(c)


def make_glb(path, images=3, external=0):
    """一个最小的 .glb：头 + JSON 块（里面写了几张贴图；external 张是外链）。"""
    doc = {'asset': {'version': '2.0'}, 'images': [{'mimeType': 'image/png', 'bufferView': k} for k in range(images)] + [{'uri': f'tex{k}.png'} for k in range(external)]}
    js = json.dumps(doc).encode()
    js += b' ' * (-len(js) % 4)
    body = struct.pack('<II', len(js), 0x4E4F534A) + js
    Path(path).write_bytes(b'glTF' + struct.pack('<II', 2, 12 + len(body)) + body)
    return Path(path)


class GlbBlender(FakeBlender):
    """多一个 --from-glb：照 recipe_to_blend.py 的样子写 .blend / .glb / 三张图、回量出来的数（贴图是 [宽, 高] 的清单）。"""

    async def run(self, blender, args, **kw):
        a = [str(x) for x in args]
        if a[0] != '--from-glb':
            return await super().run(blender, args, **kw)
        self.calls.append(('glb', blender, a))
        data = Path(a[1]).read_bytes()
        if b'broken' in data:
            return {'ok': False, 'result': None, 'why': ['这个 .glb 读不进来：Unsupported']}
        Path(arg(a, '--out-blend')).write_text('BLEND from glb', 'utf-8')
        Path(arg(a, '--out-glb')).write_bytes(data)
        self.previews(arg(a, '--previews'))
        n = {'bbox': [-3, -2, 3, 2], 'h': 6.0, 'below': 0, 'footprint_m2': 24, 'tris': 5200, 'kb': 900, 'objects': 4, 'textures': [[1024, 1024], [512, 512], [256, 256]]}
        probs = ['高 6 米，超出这块地的限制'] if b'toohigh' in data else []
        return {'ok': True, 'result': {'cobuild': 1, 'ok': True, 'numbers': n, 'problems': probs, 'notes': ['一张 2048 的贴图缩成了 1024'], 'secs': 2.5}, 'why': []}


LIMITS = {'images': 16, 'image_mb': 12.0, 'nodes': 2000, 'materials': 48, 'formats': ['png', 'jpeg']}
FEES = {'upload': 12.5, 'review_per_texture': 3.0}
OWN_LINES = ['自己的模型：收件、存档 12.5 鲸币', '贴图审核 3 张：每张 3 鲸币，共 9 鲸币']
QUOTE = ['起步 62.5 鲸币（12 米、1000 立方米、20000 面、512 KB 以内）', '高度 14 米（起步含 12）：多出来的 2 米 25.0 鲸币', '体积 1200 立方米（起步含 1000）：多出来的 200 立方米 50.0 鲸币',
         '面数 80000 面（起步含 20000）：多出来的 60000 面 1500.0 鲸币', '文件 3072 KB（起步含 512）：多出来的 2560 KB 2250.0 鲸币',
         '每天物业 72.5 鲸币（起步 2.5；文件超出起步的每 MB 每天 20、面数超出起步的每一万面每天 10）', *OWN_LINES,
         '这块地上已经有楼：起步按重建费 62.5 鲸币算', '这是重建 L-0107：换掉原来那栋，不是再盖一栋']


class OwnTown(FakeTown):
    """on=None：旧小镇（回包里没有 own_glb 这一栏）；True / False：岛上对这条鱼开着 / 关着。"""

    def __init__(self, on=True, **kw):
        super().__init__(**kw)
        self.on, self.builds, self.reply, self.guides = on, [], None, 0

    async def isle_build_guide(self, lot):
        self.guides += 1
        g = await super().isle_build_guide(lot)
        if self.on is not None:
            g['own_glb'] = {'on': self.on, 'limits': LIMITS, 'fee_coin': FEES}
        return g

    async def isle_build(self, lot, idea, owner_words, glb, door=None, door_high=None, addnew=False, at=None, own=False):
        self.builds.append({'lot': lot, 'own': own, 'glb': glb, 'addnew': addnew, 'owner_words': owner_words})
        if self.reply:
            return self.reply.pop(0) if len(self.reply) > 1 else self.reply[0]
        return {'ok': True, 'build_id': 'b-own', 'quote': {'coin': 140, 'upkeep_day_coin': 2, 'lines': QUOTE}, 'review': {'state': 'ok', 'textures': 3, 'sheets': 1, 'cached': 0}}


def make_cb(tmp_path, town=None, blender=None, found=FOUND):
    clock, told, j = Clock(), [], Journal()
    b, town = blender or GlbBlender(), town or OwnTown()

    async def find(_conf):
        return found

    async def tell(text, files, kind='edit'):
        told.append((text, files))
        return True

    cb = C.Cobuild(tmp_path / 'build', now=clock, journal=j, town=lambda: town, find=find, run=b.run, layer_run=b.layer_run, tell=tell,
                   is_owner_chat=lambda key: key == OWNER, settle_s=0.01)
    return cb, b, town, told, j


class Tool:
    """AstrBot 注册的那个 FuncTool 的样子：description + parameters（JSON schema）。"""

    def __init__(self, description, parameters):
        self.description, self.parameters = description, parameters


def real_tool():
    """照 main.py 里 fishbowl_town_build 的 docstring 读出 AstrBot 会注册的 description 和参数（和 AstrBot 的 docstring 解析同一个样子：Args 之前是说明）。"""
    m = re.search(r"@filter\.llm_tool\(name='fishbowl_town_build'\)\n    async def tool_build\(self, event: AstrMessageEvent([^)]*)\):\n        \"\"\"([\s\S]*?)\"\"\"", MAIN)
    params, doc = m.groups()
    desc, _, args = doc.partition('Args:')
    props = {}
    for ln in args.strip().splitlines():
        mm = re.match(r'\s*(\w+)\((\w+)\): (.*)', ln)
        props[mm.group(1)] = {'type': mm.group(2), 'description': mm.group(3)}
    return Tool(desc.strip(), {'type': 'object', 'properties': props}), params, doc


def test_the_tool_text_never_mentions_import_so_off_is_what_it_was_and_on_adds_one_sentence_one_word_one_param():
    tool, params, doc = real_tool()
    assert "glb: str = ''" in params and 'import' not in doc and 'do=\"import\"' not in doc     # 关着：说明里没有 import（0.4.20 起 docstring 里有 do=car 和它的 glb 参数）
    base_desc, base_params = tool.description, json.loads(json.dumps(tool.parameters))
    it = C.ImportTool(lambda: tool)
    assert it.sync(False) and tool.description == base_desc and tool.parameters == base_params          # 关着：原样
    assert it.sync(True)
    assert tool.description == base_desc + '\n' + C.OWN_TOOL_NOTE and 'do="import"' in tool.description and '「交吧」' in tool.description
    assert tool.parameters['properties']['glb'] == {'type': 'string', 'description': base_params['properties']['glb']['description'] + '；' + C.OWN_TOOL_GLB}
    assert tool.parameters['properties']['do']['description'] == base_params['properties']['do']['description'] + ' / import'
    assert {k: v for k, v in tool.parameters['properties'].items() if k not in ('glb', 'do')} == {k: v for k, v in base_params['properties'].items() if k not in ('glb', 'do')}
    on_desc, on_params = tool.description, json.loads(json.dumps(tool.parameters))
    assert it.sync(True) and tool.description == on_desc and tool.parameters == on_params               # 再叫一次不叠加
    assert it.sync(False) and tool.description == base_desc and tool.parameters == base_params          # 关回来：一字不差
    assert it.sync(True) and it.sync(False) and tool.description == base_desc and tool.parameters == base_params
    extra = len(on_desc) - len(base_desc) + len(json.dumps(on_params, ensure_ascii=False)) - len(json.dumps(base_params, ensure_ascii=False))
    assert 0 < extra < 330, extra                                                                      # 开着才多的字数（说明 + do 一个词 + glb 一个参数）：账单上写
    assert not C.ImportTool(lambda: None).sync(True) and not C.ImportTool(lambda: object()).sync(True)   # 取不到工具 / 不是工具：什么都不做，不报错


def test_a_reloaded_plugin_is_a_new_tool_and_starts_from_its_own_text():
    first, _, _ = real_tool()
    base = first.description
    it = C.ImportTool(lambda: first)
    it.sync(True)
    second, _, _ = real_tool()                               # 插件重载：AstrBot 重新注册了一个干净的工具
    it.get_tool = lambda: second
    assert it.sync(False) and second.description == base and 'import' not in second.parameters['properties']['glb']['description']
    assert it.sync(True) and second.description.endswith(C.OWN_TOOL_NOTE)


def test_start_says_nothing_about_import_unless_the_island_says_on_and_it_is_remembered_for_three_days(tmp_path):
    old, off, on = OwnTown(on=None), OwnTown(on=False), OwnTown(on=True)
    texts, cbs = {}, {}
    for name, town in (('old', old), ('off', off), ('on', on)):
        cbs[name], *_ = make_cb(tmp_path / name, town=town)
        texts[name] = run(cbs[name].start('L-0107', '小木屋'))['text'].replace(str(tmp_path / name), '<dir>')       # 草稿目录不同，别的字都要一样
        assert cbs[name].own_glb_on() is (name == 'on')
    assert texts['old'] == texts['off'] and 'import' not in texts['off'] and '.glb' not in texts['off']        # 关着 / 旧小镇：回话一字不差
    assert texts['on'].replace(cbs['on'].own_line() + '\n', '') == texts['off']
    line = next(x for x in texts['on'].split('\n') if 'do="import"' in x)
    assert '收件费和每张贴图的审核费' in line and '贴图最多 16 张' in line and '图片加起来不超过 12 MB' in line and '节点不超过 2000 个' in line and '材质不超过 48 个' in line
    assert '贴图只收 PNG / JPEG' in line and '「交吧」' in line and '¥' not in line and '元' not in line
    # 记下来了：重开插件还在；三天以后不再算开着（再取一次说明才续）
    clock = Clock()
    again = C.Cobuild(tmp_path / 'on' / 'build', now=clock)
    assert again.own_glb_on()
    again.now = lambda: time.time() + C.OWN_FRESH_S + 100
    assert not again.own_glb_on()


def test_import_copies_into_the_draft_runs_from_glb_and_makes_version_one_by_import(tmp_path):
    cb, b, town, told, j = make_cb(tmp_path)
    src = make_glb(tmp_path / 'my house.glb', images=3)

    async def flow():
        await cb.start('L-0107', '小木屋')
        r = await cb.import_glb(f'  "{src}"  ')            # Windows「复制为路径」带引号
        d = cb.active()
        v = cb.current(d)
        assert v['n'] == 1 and v['by'] == 'import' and v['own'] is True and v['layer'] is None and v['glb']['name'] == 'my house.glb'
        call = next(c for c in b.calls if c[0] == 'glb')
        a = call[2]
        vd = cb.vdir(d, 1)
        assert a[:2] == ['--from-glb', str(vd / 'own.glb')] and (vd / 'own.glb').read_bytes() == src.read_bytes()
        assert arg(a, '--out-blend') == str(vd / 'house.blend') and arg(a, '--out-glb') == str(vd / 'house.glb') and arg(a, '--previews') == str(vd)
        assert arg(a, '--lot') == str(cb.lot_json(d)) and arg(a, '--json-out') == str(vd / 'result.json') and '--room' not in a and '--recipe' not in a
        assert (vd / 'house.glb').exists() and Path(cb.work_file(d)).read_text('utf-8') == 'BLEND from glb'    # 他可以在 Blender 里接着改这一份
        assert len(r['previews']) == 3 and d['shownAt']['1'] > 0
        t = r['text']
        assert '第 1 版做好了（收拾主人给的 .glb 做的，Blender 用了 2.5 秒）' in t and '3 张贴图' in t and '占地 6 × 4 米' in t and '一张 2048 的贴图缩成了 1024' in t
        assert '收件费 12.5 鲸币、贴图审核每张 3 鲸币（这个 3 张）' in t and '贴图没过审核就不报价、不扣' in t and C.ASK_OWNER in t
        assert '¥' not in t and '元' not in t
        assert any('收拾成了' in x for _, x in j.j)
        # 记着这一版是主人自己的模型：status / use 里也这么叫
        assert '第 1 版（主人给的 .glb）' in (await cb.status())['text']
        assert '换回第 1 版了（主人给的 .glb）' in (await cb.use(1))['text']
        return d

    d = run(flow())
    assert town.guides == 2 and json.loads(Path(cb.index).read_text('utf-8'))['drafts'][d['id']]['versions'][0]['own'] is True      # 每次 import 先问岛上；记录存了


def test_import_problems_are_shown_and_submit_waits(tmp_path):
    cb, _, town, _, _ = make_cb(tmp_path)
    src = make_glb(tmp_path / 'tall.glb')
    src.write_bytes(src.read_bytes() + b'toohigh')

    async def flow():
        await cb.start('L-0107')
        r = await cb.import_glb(str(src))
        assert '不合这块地的规矩，现在交不了' in r['text'] and '- 高 6 米，超出这块地的限制' in r['text'] and '改好了再交。' in r['text']
        cb.observe_owner(OWNER, '交吧')
        s = await cb.submit(OWNER)
        assert '还有不合规矩的地方' in s['text'] and town.builds == []

    run(flow())


def test_bad_paths_say_why_and_never_start_blender(tmp_path):
    cb, b, town, _, _ = make_cb(tmp_path)
    good = make_glb(tmp_path / 'ok.glb')
    txt = tmp_path / 'house.obj'
    txt.write_text('v 0 0 0')
    fake = tmp_path / 'fake.glb'
    fake.write_bytes(b'PK\x03\x04 not a glb')
    big = make_glb(tmp_path / 'big.glb')

    async def flow():
        assert '还没开始盖' in (await cb.import_glb(str(good)))['text']
        await cb.start('L-0107')
        assert 'glb 要填 .glb 文件在这台电脑上的路径' in (await cb.import_glb(''))['text']
        nf = (await cb.import_glb(str(tmp_path / 'nope.glb')))['text']
        assert '这台电脑上没有这个文件' in nf and 'searched_paths: ' in nf and '要找的文件：nope.glb；没找到：nope.glb' in nf
        assert '不是 .glb' in (await cb.import_glb(str(txt)))['text']
        assert '文件头不对' in (await cb.import_glb(str(fake)))['text']
        big.write_bytes(big.read_bytes() + b'\0' * 1_500_000)
        cb.active()['limits'] = {**(cb.active()['limits'] or {}), 'in_mb': 1}
        assert 'big.glb 有 1.4 MB，岛上最多收 1 MB' in (await cb.import_glb(str(big)))['text']
        cb.active()['limits']['in_mb'] = 64
        broken = tmp_path / 'broken.glb'
        make_glb(broken)
        broken.write_bytes(broken.read_bytes() + b'broken')
        r = await cb.import_glb(Path(broken).as_uri())              # file:// 也认
        assert '这个 .glb 没收拾成' in r['text'] and '- 这个 .glb 读不进来：Unsupported' in r['text'] and 'searched_paths: ' in r['text']
        assert cb.current(cb.active()) is None and not cb.vdir(cb.active(), 1).exists()      # 失败的不留版本、不留目录
        assert '主人给的是 one.glb' in (await cb.import_glb(str(make_glb(tmp_path / 'one.glb', images=1))))['text']      # 好的就收拾

    run(flow())
    assert len([c for c in b.calls if c[0] == 'glb']) == 2 and town.builds == []


def test_external_textures_are_told_before_the_island_swaps_them_for_one_pixel(tmp_path):
    cb, *_ = make_cb(tmp_path)
    src = make_glb(tmp_path / 'ext.glb', images=1, external=2)
    assert C.glb_peek(src) == {'images': 3, 'external': 2} and C.glb_peek(tmp_path / 'nope.glb') == {}

    async def flow():
        await cb.start('L-0107')
        t = (await cb.import_glb(str(src)))['text']
        assert '里面有 2 张贴图是外链（没打进 .glb 里），岛上会换成 1 像素的纯色' in t and 'glTF Binary (.glb)' in t
        ok = (await cb.import_glb(str(make_glb(tmp_path / 'in.glb', images=2))))['text']
        assert '外链' not in ok

    run(flow())


def test_when_the_island_closed_it_after_start_import_does_nothing_and_the_tool_text_goes_back(tmp_path):
    cb, b, town, _, _ = make_cb(tmp_path)
    src = make_glb(tmp_path / 'a.glb')
    tool, _, _ = real_tool()
    base = (tool.description, json.loads(json.dumps(tool.parameters)))
    it = C.ImportTool(lambda: tool)

    async def flow():
        await cb.start('L-0107')
        it.sync(cb.own_glb_on())
        assert tool.description != base[0]
        town.on = False                                              # 主人（协调）关了开关
        r = await cb.import_glb(str(src))
        assert '这条路这会儿没对你开放（什么都没收拾、没交）' in r['text'] and '替进 house.blend' in r['text'] and 'ImportTool' not in r['text']
        assert not cb.own_glb_on()
        it.sync(cb.own_glb_on())
        assert (tool.description, tool.parameters) == base            # 关了：工具说明一字不差回到以前
        town.on = None                                               # 退回旧小镇（没有这一栏）也是关
        assert '没对你开放' in (await cb.import_glb(str(src)))['text']

    run(flow())
    assert not [c for c in b.calls if c[0] == 'glb'] and cb.current(cb.active()) is None


def test_import_needs_the_town_the_guide_and_blender(tmp_path):
    cb, *_ = make_cb(tmp_path)
    src = make_glb(tmp_path / 'a.glb')

    async def flow():
        await cb.start('L-0107')
        cb.town = lambda: None
        assert (await cb.import_glb(str(src)))['text'] == C.OFF
        town = OwnTown()

        async def down(lot):
            return {'ok': False, 'code': 'world_down', 'text': '岛上在重启'}
        town.isle_build_guide = down
        cb.town = lambda: town
        t = (await cb.import_glb(str(src)))['text']
        assert '查不了自己的 glb 这条路对你还开不开：岛上在重启' in t
        cb._found = {'ok': False, 'path': '', 'version': None, 'configured': False, 'conf_missing': False, 'why': 'none'}
        cb._found_at = cb.now() + 10 ** 9
        town2 = OwnTown()
        cb.town = lambda: town2
        t = (await cb.import_glb(str(src)))['text']
        assert C.NEED_BLENDER in t and '这个 .glb 收拾不了' in t

    run(flow())
    room = make_cb(tmp_path / 'room')[0]

    async def inside():
        await room.start('L-0107', interior=True, floor=2)
        t = (await room.import_glb(str(src)))['text']
        assert '只收楼的外壳' in t

    run(inside())


def test_submit_of_an_import_carries_own_and_shows_every_quote_line_including_the_two_new_ones(tmp_path):
    town = OwnTown()
    cb, _, _, _, j = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        cb.observe_owner(OWNER, '交吧')
        r = await cb.submit(OWNER)
        t = r['text']
        assert town.builds[-1]['own'] is True and town.builds[-1]['owner_words'] == '交吧' and town.builds[-1]['glb'] == (cb.vdir(cb.active(), 1) / 'house.glb').read_bytes()
        assert '140 鲸币，每天物业 2 鲸币' in t
        for x in QUOTE:                                  # 10 行一行不落（含重建那几行）；收件费 12.5、每张审核 3 鲸币原样
            assert C.clip(x, 80) in t, x
        assert '自己的模型：收件、存档 12.5 鲸币' in t and '贴图审核 3 张：每张 3 鲸币，共 9 鲸币' in t
        assert '贴图审核过了（3 张）：上面的价已经算上了收件费和审核费' in t and '¥' not in t and '元' not in t
        assert cb.active()['submitted']['build_id'] == 'b-own' and any('报价 140 鲸币' in x for _, x in j.j)

    run(flow())


def test_a_recipe_version_never_sends_own_and_an_old_town_signature_still_works(tmp_path):
    town = FakeTown()                                    # isle_build 没有 own / addnew 参数：配方的楼不带它们
    cb, *_ = make_cb(tmp_path, town=town)

    async def flow():
        await cb.start('L-0107')
        await cb.make(RECIPE)
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert '交上去了' in t and 'build' == town.sent[-1][0]
        assert cb.current(cb.active()).get('own') is None

    run(flow())


def test_a_recipe_build_that_the_island_charged_a_review_line_for_still_shows_that_line_and_an_old_quote_stays_cut_at_eight(tmp_path):
    town = OwnTown()
    cb, *_ = make_cb(tmp_path, town=town)
    nine = [f'第 {k} 行' for k in range(1, 9)] + ['贴图审核 2 张：每张 3 鲸币，共 6 鲸币']
    old = [f'第 {k} 行' for k in range(1, 10)]
    town.reply = [{'ok': True, 'build_id': 'b-1', 'quote': {'coin': 90, 'upkeep_day_coin': 2, 'lines': nine}}, {'ok': True, 'build_id': 'b-2', 'quote': {'coin': 90, 'upkeep_day_coin': 2, 'lines': old}}]

    async def flow():
        await cb.start('L-0107')
        await cb.make(RECIPE)                                # 配方的楼，不带 own；岛上因为带贴图多算了审核费
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert town.builds[-1]['own'] is False and '贴图审核 2 张：每张 3 鲸币，共 6 鲸币' in t and '第 8 行' in t
        await cb.make(RECIPE)
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert '第 8 行' in t and '第 9 行' not in t          # 没有新的两行：和以前一样只给前 8 行

    run(flow())


def test_going_back_to_a_recipe_version_sends_without_own_and_back_to_the_import_with_it(tmp_path):
    town = OwnTown()
    cb, *_ = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        await cb.make(RECIPE)                            # 她又照配方做了第 2 版：这是配方，不是他的模型
        assert cb.current(cb.active()).get('own') is None
        cb.observe_owner(OWNER, '交吧')
        await cb.submit(OWNER)
        assert town.builds[-1]['own'] is False
        await cb.use(1)
        cb.observe_owner(OWNER, '交吧')
        await cb.submit(OWNER)
        assert town.builds[-1]['own'] is True

    run(flow())


def test_what_he_edits_in_blender_after_an_import_is_still_his_own_model(tmp_path):
    town = OwnTown()
    cb, b, _, told, _ = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        work = Path(cb.work_file())
        work.write_text('BLEND from glb, owner made it taller', 'utf-8')
        old = time.time() - 10
        os.utime(work, (old, old))
        await cb.tick()
        v = cb.current(cb.active())
        assert len(told) == 1 and v['by'] == 'owner' and v['n'] == 2 and v['own'] is True
        cb.observe_owner(OWNER, '交吧')
        await cb.submit(OWNER)
        assert town.builds[-1]['own'] is True

    run(flow())


def test_own_off_turns_it_off_here_too_and_says_what_else_he_can_do(tmp_path):
    town = OwnTown()
    cb, *_ = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')
    town.reply = [{'ok': False, 'code': 'own_off', 'text': '自己的 glb 这条路还没对你开放'}]

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        assert cb.own_glb_on()
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert '自己的 glb 这条路还没对你开放（什么都没交、没扣）' in t and '替进 house.blend' in t
        assert not cb.own_glb_on() and cb.active().get('submitted') is None

    run(flow())


def test_review_refused_says_which_picture_and_why_and_nothing_was_charged(tmp_path):
    town = OwnTown()
    cb, *_ = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')
    town.reply = [{'ok': False, 'code': 'review_refused', 'text': '第 2 张贴图有二维码', 'problems': ['第 2 张贴图有二维码', '第 3 张贴图是真人的照片', '什么都没扣；改了贴图再交一次']}]

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert '贴图没过岛上的审核（没报价、什么都没扣）' in t and '- 第 2 张贴图有二维码' in t and '- 第 3 张贴图是真人的照片' in t and '- 什么都没扣；改了贴图再交一次' in t
        assert '照实告诉主人是第几张、为什么' in t and 'do="import"' in t
        assert cb.active().get('submitted') is None and cb.own_glb_on()
        assert [x['what'] for x in cb.active().get('requests') or []] == []

    run(flow())
    town.reply = [{'ok': False, 'code': 'review_refused', 'text': '第 1 张贴图有广告'}]    # problems 没带：用 text
    cb2, *_ = make_cb(tmp_path / 'b', town=town)

    async def flow2():
        await cb2.start('L-0107')
        await cb2.import_glb(str(src))
        cb2.observe_owner(OWNER, '交吧')
        assert '- 第 1 张贴图有广告' in (await cb2.submit(OWNER))['text']

    run(flow2())


def test_review_unavailable_means_try_again_in_a_few_minutes_with_the_same_jiao_ba(tmp_path):
    town = OwnTown()
    cb, *_ = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')
    town.reply = [{'ok': False, 'code': 'review_unavailable', 'text': '贴图审核这会儿没做成（不是你的贴图有问题）：过几分钟再交一次，什么都没扣'},
                  {'ok': True, 'build_id': 'b-2', 'quote': {'coin': 140, 'upkeep_day_coin': 2, 'lines': OWN_LINES}, 'review': {'state': 'ok', 'textures': 3, 'sheets': 1, 'cached': 0}}]

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert '贴图审核这会儿没做成（不是主人的贴图有问题；没报价、什么都没扣）' in t and '过几分钟再用 do="submit" 交一次' in t
        assert cb.active().get('submitted') is None
        t2 = (await cb.submit(OWNER))['text']                  # 几分钟后：他最后说的还是「交吧」，不用再问他
        assert '交上去了' in t2 and '收件、存档 12.5 鲸币' in t2 and cb.active()['submitted']['build_id'] == 'b-2'

    run(flow())


def test_refused_by_the_hard_limits_lists_the_problems_like_always(tmp_path):
    town = OwnTown()
    cb, *_ = make_cb(tmp_path, town=town)
    src = make_glb(tmp_path / 'a.glb')
    town.reply = [{'ok': False, 'code': 'refused', 'text': '贴图 20 张，最多 16 张', 'problems': ['贴图 20 张，最多 16 张', '节点 2500 个，最多 2000 个']}]

    async def flow():
        await cb.start('L-0107')
        await cb.import_glb(str(src))
        cb.observe_owner(OWNER, '交吧')
        t = (await cb.submit(OWNER))['text']
        assert t.startswith('岛上没收（什么都没扣）：贴图 20 张，最多 16 张') and '- 节点 2500 个，最多 2000 个' in t and '告诉主人哪里不行' in t

    run(flow())


def test_the_old_refusals_read_exactly_as_before():
    assert C.Cobuild._refused({'code': 'short', 'text': '鲸币不够'}, '确认').startswith('鲸币不够，没确认：鲸币不够。')
    assert C.Cobuild._refused({'code': 'owner_words', 'text': '要原话'}, '交') == '岛上要主人的原话：要原话'
    assert C.Cobuild._refused({'code': 'weird', 'text': '怪'}, '交') == '岛上没收：怪'


def test_the_client_adds_own_1_to_the_multipart_only_for_own():
    net = Net(lambda m, u: Res(200, '{"ok": true, "build_id": "b-1"}'))
    c = TownClient('fbo_test_code_123456', 'https://t.test/town/api/outside/', session=net)

    def fields():
        return {f[0]['name']: f[2] for f in net.seen[-1]['data']._fields}
    run(c.isle_build('L-0107', '', '交吧', b'glTF'))
    assert 'own' not in fields()
    run(c.isle_build('L-0107', '', '交吧', b'glTF', own=False))
    assert 'own' not in fields()
    run(c.isle_build('L-0107', '', '交吧', b'glTF', own=True))
    assert fields()['own'] == '1' and fields()['owner_words'] == '交吧' and net.seen[-1]['url'].endswith('isle/build')


def test_main_wires_import_only_through_the_cobuild_and_the_tool_text_sync():
    assert "elif what == 'import':" in MAIN and 'await cb.import_glb(glb)' in MAIN
    assert "if what in ('make', 'use', 'import') and r.get('previews'):" in MAIN
    assert "get_func('fishbowl_town_build')" in MAIN and 'self.import_tool.sync(self.cobuild.own_glb_on())' in MAIN
    assert "{'、import' if cb.own_glb_on() else ''}" in MAIN
    assert 'f"do 只能是 status、start、make、use、submit、confirm、stop、car{' in MAIN and "car{'、import' if cb.own_glb_on() else ''}。\"" in MAIN     # 关着：「…、stop、car。」


def test_the_plugin_version_is_written_once_in_code_and_once_in_metadata():
    ver = re.search(r"^VERSION = '([^']+)'", MAIN, re.M).group(1)
    meta = re.search(r'^version: (\S+)', (ROOT / 'metadata.yaml').read_text('utf-8'), re.M).group(1)
    assert ver == meta
    for f in sorted(ROOT.glob('*.py')):
        if f.name == 'main.py':
            continue
        assert f"'{ver}'" not in f.read_text('utf-8') and f'"{ver}"' not in f.read_text('utf-8'), f.name     # 别的文件不再写死这个版本号
