"""12-09：own 模式店程序钥匙（detail.key）落盘到 keys.json，不进模型上下文 / town.json / 日志 / 聊天，且无 stdlib logging。"""
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town import isle_tools as T  # noqa: E402
from astrbot_plugin_fishbowl_town.journal import Journal  # noqa: E402
from astrbot_plugin_fishbowl_town.runner import Runner  # noqa: E402
from astrbot_plugin_fishbowl_town.shop_keys import (  # noqa: E402
    ShopKeys,
    extract_shop_key,
    is_shop_key,
    mask_shop_key,
    read_shop_key,
    scrub_shop_keys,
)
from astrbot_plugin_fishbowl_town.town_client import redact  # noqa: E402


def test_shop_keys_store_and_redaction(tmp_path):
    keys_file = tmp_path / 'keys.json'
    k1 = 'isk_test_first_11111111'
    k2 = 'isk_test_second_22222222'
    k3 = 'isk_test_other_33333333'
    t = [1_700_000_000.0]
    store = ShopKeys(keys_file, now=lambda: t[0])

    assert is_shop_key(k1) is True
    assert is_shop_key('isk_…') is False
    assert mask_shop_key(k1) == 'isk_…1111'
    assert scrub_shop_keys(f'钥匙 {k1} 和占位 isk_…') == '钥匙 isk_… 和占位 isk_…'
    assert k1 not in redact(f'err {k1} isk_…')
    assert 'isk_…' in redact(f'err {k1} isk_…')

    s1 = store.capture({
        'ok': True,
        'text': 's_e9ee9787 换了做法（钥匙 isk_… 在 detail.key 里）',
        'detail': {'key': k1},
        'receipt': {'ok': True, 'code': 'OK', 'detail': {'key': k1}},
    }, spot_hint='s_e9ee9787', source='isle_act:switch')
    assert s1['spot'] == 's_e9ee9787'
    assert s1['tail'] == '1111'
    assert read_shop_key(keys_file, 's_e9ee9787') == k1

    # Second switch overwrites the previous key for the same shop
    t[0] += 60
    store.capture({'ok': True, 'text': 's_e9ee9787 换了做法', 'receipt': {'ok': True, 'detail': {'key': k2}}}, source='isle_act:switch')
    assert read_shop_key(keys_file, 's_e9ee9787') == k2

    # Another shop via detail.spot
    t[0] += 60
    store.capture({'ok': True, 'detail': {'spot': 's_abcdef12', 'key': k3}}, source='isle_act:open')
    assert read_shop_key(keys_file, 's_abcdef12') == k3

    # Safe summary list never contains raw keys
    rows = store.list()
    assert [r['spot'] for r in rows] == ['s_abcdef12', 's_e9ee9787']
    assert rows[1]['masked'] == 'isk_…2222'
    dumped = json.dumps(rows, ensure_ascii=False)
    assert k1 not in dumped and k2 not in dumped and k3 not in dumped
    assert extract_shop_key({'detail': {'key': k1}}) == ('_unknown', k1)


def test_isle_act_saves_key_and_never_leaks(tmp_path):
    journal = Journal(tmp_path / 'town.json')
    keys_file = tmp_path / 'keys.json'
    shop_keys = ShopKeys(keys_file)
    real_key = 'isk_test_switch_987654321'

    class FakeClient:
        async def isle_act(self, world, ref=''):
            return {
                'ok': True,
                'do': 'switch',
                'code': 'done',
                'text': f's_e9ee9787 换了做法（钥匙 isk_… 在 detail.key 里；测试回显 {real_key}）',
                'detail': {'key': real_key},
                'receipt': {
                    'ok': True,
                    'code': 'OK',
                    'where': {'kind': 'place', 'place_id': 'world'},
                    'spent_yuan': '0.00',
                    'piggy_yuan': '0.01',
                    'who': '噗噗酱',
                    'detail': {'key': real_key},
                },
            }

    reply = asyncio.run(T.act(
        FakeClient(),
        {'do': 'switch', 'spot': 's_e9ee9787', 'mode': 'own', 'code': 'const manifest = {};'},
        journal=journal,
        shop_keys=shop_keys,
    ))
    assert read_shop_key(keys_file, 's_e9ee9787') == real_key
    assert real_key not in reply
    assert 'keys.json' in reply
    assert '/town keys' in reply
    assert reply.endswith('\n回执 {"ok":true,"code":"OK","where":"鱼缸岛","spent_yuan":"0.00","piggy_yuan":"0.01","who":"噗噗酱"}')
    assert real_key not in (tmp_path / 'town.json').read_text(encoding='utf-8')


def test_runner_agency_turn_saves_key_and_never_leaks(tmp_path):
    journal = Journal(tmp_path / 'town.json')
    keys_file = tmp_path / 'keys.json'
    shop_keys = ShopKeys(keys_file)
    real_key = 'isk_test_agency_55556666'
    logs = []

    class FakeLog:
        def info(self, msg):
            logs.append(str(msg))

        def warning(self, msg):
            logs.append(str(msg))

        def debug(self, msg):
            logs.append(str(msg))

    class FakeClient:
        async def answer(self, tid, ans):
            return {
                'ok': True,
                'turn_kind': 'agency',
                'receipt': {
                    'ok': True,
                    'code': 'OK',
                    'reason': f's_e9ee9787 换了做法（测试回显 {real_key}）',
                    'detail': {'spot': 's_e9ee9787', 'key': real_key},
                },
            }

    async def fake_ask(_prompt, images=None):
        return json.dumps({'action': 'world', 'world': {'do': 'switch', 'spot': 's_e9ee9787', 'mode': 'own'}, 'note': '换做法'})

    runner = Runner(FakeClient(), journal, fake_ask, log=FakeLog(), shop_keys=shop_keys)
    turn = {
        'turn_id': 't_key_1',
        'kind': 'agency',
        'deadline': time.time() + 30,
        'within_s': 30,
        'packet': {'actions': ['world'], 'situation': {}},
    }
    asyncio.run(runner.handle(turn, time.time()))
    assert read_shop_key(keys_file, 's_e9ee9787') == real_key
    assert real_key not in '\n'.join(logs)
    assert real_key not in (tmp_path / 'town.json').read_text(encoding='utf-8')


def test_no_stdlib_logging_in_production_files():
    for py in ROOT.glob('*.py'):
        src = py.read_text(encoding='utf-8')
        assert '\nimport logging' not in '\n' + src, f'{py.name} must not import stdlib logging'
        assert '\nfrom logging ' not in '\n' + src, f'{py.name} must not import stdlib logging'
