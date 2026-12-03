"""插件代码只用 ``astrbot.api`` 的 logger（AstrBot 插件市场的审查要求）。跑测试时：有 AstrBot 源码（``ASTRBOT_SRC``，默认本机那份）就用真的；
没装 AstrBot 的环境补一个假的 ``astrbot.api``。"""
import importlib.util
import logging
import os
import sys
import tempfile
import types
from pathlib import Path

ASTR = os.environ.get('ASTRBOT_SRC', 'F:/Olivia/ClaudeWork/astrbot-src')
if os.path.isdir(ASTR) and ASTR not in sys.path:
    sys.path.append(ASTR)
    os.environ.setdefault('ASTRBOT_ROOT', str(Path(tempfile.gettempdir()) / 'astrbot-root-tests'))

if 'astrbot' not in sys.modules and importlib.util.find_spec('astrbot') is None:
    api = types.ModuleType('astrbot.api')
    api.logger = logging.getLogger('fishbowl_town')
    pkg = types.ModuleType('astrbot')
    pkg.__path__ = []
    pkg.api = api
    sys.modules['astrbot'], sys.modules['astrbot.api'] = pkg, api
