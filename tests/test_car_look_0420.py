"""0.4.20 传车模（do=car）：和 DSH 0.9.25 test/cobuild-car-0925.test.mjs 同一套用例。"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import cobuild as C  # noqa: E402
from astrbot_plugin_fishbowl_town.town_client import TownClient  # noqa: E402

OWNER = 'qq:FriendMessage:42'
MAIN = (ROOT / 'main.py').read_text(encoding='utf-8')
GUIDE = {'on': True, 'keep_days': 7, 'limits': {'in_mb': 1},
         'fees': {'register_coin': 5, 'base_coin': 62.5, 'upload_coin': 12.5, 'review_per_texture_coin': 3, 'included': {'tris': 120000, 'kb': 4096}}}
STAGED = {'ok': True, 'code': 'staged', 'look': 'K3A9F2C', 'text': '车模收下了，外观号 K3A9F2C。'}


def run(c):
    return asyncio.run(c)


def glb(folder, name='car.glb', fill=7, extra=64):
    body = bytearray([fill]) * (12 + extra)
    body[:12] = b'glTF' + (2).to_bytes(4, 'little') + len(body).to_bytes(4, 'little')
    p = folder / name
    p.write_bytes(bytes(body))
    return str(p)


class Town:
    def __init__(self, guide=GUIDE, answer=STAGED):
        self.guide, self.answer, self.sent = guide, answer, []

    async def isle_car_looks(self):
        return {'ok': True, 'looks': [], 'guide': self.guide}

    async def isle_car_look(self, owner_words, data, name='car.glb'):
        self.sent.append((owner_words, data, name))
        return self.answer


def setup(tmp_path, **kw):
    town = Town(**kw)
    t = [1_000_000.0]

    def now():
        t[0] += 1
        return t[0]
    cb = C.Cobuild(tmp_path / 'build', town=lambda: town, now=now, is_owner_chat=lambda k: k == OWNER)

    def say(text):
        t[0] += 1
        cb.observe_owner(OWNER, text)
    return cb, town, say


def test_first_the_file_and_the_price_then_only_his_own_yes_sends_it(tmp_path):
    cb, town, say = setup(tmp_path)
    f = glb(tmp_path)
    say('交吧')
    first = run(cb.car(OWNER, f))['text']
    assert first == ('车模文件看到了：car.glb（0 MB）。传上去不扣钱：岛上量尺寸和面数、审核贴图，过了给一个外观号，7 天内有效。造车用这个外观号时才扣：登记费 5 鲸币，车模起步 62.5 鲸币，收件存档 12.5 鲸币，每张贴图审核 3 鲸币，超过 120000 面或 4 MB 的部分另加。\n'
                     '把这些告诉主人；主人在这里亲口说了「交吧」，再用一次 do="car"（同一个 glb 路径）。')
    assert '还没在这里亲口说话' in run(cb.car(OWNER, f))['text']
    say('等等，我再看看')
    assert '听着不像让你交' in run(cb.car(OWNER, f))['text']
    say('交吧')
    assert run(cb.car('qq:GroupMessage:1', f))['text'].startswith('交车模要主人在你们的私聊里亲口说')
    assert town.sent == []
    assert run(cb.car(OWNER, f))['text'] == '车模收下了，外观号 K3A9F2C。'
    assert [(w, n) for w, _d, n in town.sent] == [('交吧', 'car.glb')]
    assert run(cb.car(OWNER, f))['text'].startswith('车模文件看到了')


def test_a_changed_file_is_shown_again_and_the_islands_refusal_is_said_as_it_is(tmp_path):
    cb, town, say = setup(tmp_path, answer={'ok': False, 'code': 'refused', 'text': '车模不行：面数太多。什么都没扣', 'problems': ['面数太多']})
    f = glb(tmp_path)
    run(cb.car(OWNER, f))
    say('交吧')
    glb(tmp_path, fill=9)
    again = run(cb.car(OWNER, f))['text']
    assert again.startswith(C.CAR_CHANGED_TEXT + '\n车模文件看到了')
    assert '还没在这里亲口说话' in run(cb.car(OWNER, f))['text']
    say('好，交上去')
    assert run(cb.car(OWNER, f))['text'] == '车模不行：面数太多。什么都没扣' and len(town.sent) == 1


def test_what_this_machine_turns_away_and_a_guide_that_is_off_or_has_no_prices(tmp_path):
    cb, town, _say = setup(tmp_path)
    assert run(cb.car(OWNER, ''))['text'] == C.CAR_PATH_TEXT
    assert run(cb.car(OWNER, str(tmp_path / 'none.glb')))['text'].startswith('找不到这个文件：')
    (tmp_path / 'a.fbx').write_bytes(b'x')
    assert run(cb.car(OWNER, str(tmp_path / 'a.fbx')))['text'] == '车模只收 .glb（a.fbx 不是）：请主人在 Blender 里导出成 .glb。'
    (tmp_path / 'bad.glb').write_bytes(b'not a glb at all')
    assert run(cb.car(OWNER, str(tmp_path / 'bad.glb')))['text'] == 'bad.glb 不是一个能读的 .glb（文件头不对）：请主人重新导出一份。'
    assert run(cb.car(OWNER, glb(tmp_path, 'big.glb', extra=2 * 1024 * 1024)))['text'] == '这个车模有 2 MB，岛上最多收 1 MB：请主人减面、减贴图再导出一份。'
    off, t2, _s = setup(tmp_path / 'o', guide={'on': False, 'text': '岛上这会儿没开自己做车模。'})
    (tmp_path / 'o').mkdir(exist_ok=True)
    assert run(off.car(OWNER, glb(tmp_path / 'o')))['text'] == '岛上这会儿没开自己做车模。'
    assert C.car_quote_text('c.glb', 1048576, {'on': True}).split('\n')[0].endswith('过了给一个外观号。造车时按岛上的价扣。')
    assert town.sent == [] and t2.sent == []


def test_the_client_posts_the_words_and_the_file_and_the_tool_text_names_do_car():
    calls = []

    async def request(method, path, **kw):
        calls.append((method, path, kw))
        return {'ok': True}
    c = TownClient.__new__(TownClient)
    c.request = request
    run(c.isle_car_looks())
    run(c.isle_car_look('交吧', b'glTF', 'c.glb'))
    assert calls[0][:2] == ('GET', 'isle/car_looks') and calls[1][:2] == ('POST', 'isle/car_look')
    assert calls[1][2]['form'] == [('owner_words', '交吧', None, None), ('file', b'glTF', 'c.glb', 'model/gltf-binary')]
    assert 'do(string): status / start / make / use / submit / confirm / stop / car' in MAIN and 'glb(string): do=car：车模 .glb 文件在主人电脑上的完整路径' in MAIN
    assert "r = await cb.car(umo, glb)" in MAIN
