"""AstrBot 插件市场 11-16 退回过 0.1.0：logger 必须且只能从 astrbot.api 导入，不能用内置 logging。tests 以外的代码里不能再出现。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_builtin_logging_outside_tests():
    bad = []
    for p in ROOT.rglob('*.py'):
        if 'tests' in p.relative_to(ROOT).parts:
            continue
        for n, line in enumerate(p.read_text(encoding='utf-8').splitlines(), 1):
            if re.search(r'^\s*(import\s+logging|from\s+logging\b)|\blogging\.', line):
                bad.append(f'{p.relative_to(ROOT)}:{n}')
    assert not bad, bad
