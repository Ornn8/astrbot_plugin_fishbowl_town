"""12-16 K2-5 (#346)：AstrBot 插件的私信渲染（render.phone）每条带北京时间，隔 >= 1 小时标「隔了N小时 / 隔了N天」。"""
from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('_wt_render', ROOT / 'render.py')
R = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(R)

# 2026-12-15 16:30:00 UTC == 2026-12-16 00:30 北京时间 (UTC+8)
T0 = datetime(2026, 12, 15, 16, 30, 0, tzinfo=timezone.utc).timestamp()


def test_render_phone_shows_beijing_time_and_gap_markers():
    sample = {
        'threads': [{
            'with': [{'name': '阿鲸'}],
            'unread': 1,
            'messages': [
                {'name': '阿鲸', 'text': '睡了吗', 'ts': T0},
                {'name': '小圆子', 'text': '还没呢', 'ts': T0 + 40 * 60},                      # +40m -> 12-16 01:10 (<1h)
                {'name': '阿鲸', 'text': '早点休息呀', 'ts': T0 + 40 * 60 + 3 * 3600},        # +3h  -> 12-16 04:10 (隔了3小时)
                {'name': '阿鲸', 'text': '这两天天气真好', 'ts': T0 + 40 * 60 + 53 * 3600},   # +50h -> 12-18 06:10 (隔了2天)
            ],
        }],
    }
    out = R.phone(sample, '小圆子')
    assert '12-16 00:30 阿鲸：睡了吗' in out, out
    assert '12-16 01:10 小圆子：还没呢' in out, out
    assert '01:10（隔了' not in out, out
    assert '12-16 04:10（隔了3小时）阿鲸：早点休息呀' in out, out
    assert '12-18 06:10（隔了2天）阿鲸：这两天天气真好' in out, out


def test_render_phone_without_ts_stays_clean():
    sample = {
        'threads': [{
            'with': [{'name': '阿鲸'}],
            'unread': 0,
            'messages': [{'name': '阿鲸', 'text': '你好呀'}],
        }],
    }
    out = R.phone(sample, '小圆子')
    assert '  阿鲸：你好呀' in out, out
