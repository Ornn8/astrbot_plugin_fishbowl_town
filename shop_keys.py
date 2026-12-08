"""店程序钥匙（own 模式回执的 detail.key，isk_…）本机单独存放，不进模型上下文、不进 town.json、不进日志、不发进聊天。

文件放在插件数据目录里（town.json 旁边：keys.json），按店号保存，只留最新一把。
外部运行器（POST /town/api/outside/isle/shop/poll|reply）可直接读取 keys.json，或调用 read_shop_key(path, spot)。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

KEY_RE = re.compile(r'^isk_[A-Za-z0-9_-]{5,}$')
KEY_IN_TEXT_RE = re.compile(r'\bisk_[A-Za-z0-9_-]{5,}')
SPOT_RE = re.compile(r'^(?:s_[A-Za-z0-9_-]{4,40}|_unknown)$')
SPOT_IN_TEXT_RE = re.compile(r'(?<![A-Za-z0-9_])(s_[0-9a-z]{6,40})(?![A-Za-z0-9_])', re.I)


def is_shop_key(v) -> bool:
    return isinstance(v, str) and bool(KEY_RE.fullmatch(v))


def is_valid_spot(v) -> bool:
    return isinstance(v, str) and bool(SPOT_RE.fullmatch(v.strip()))


def mask_shop_key(v) -> str:
    if not is_shop_key(v):
        return 'isk_…'
    return f'isk_…{v[-4:]}'


def scrub_shop_keys(text) -> str:
    """把文本里可能出现的真实 isk_… 钥匙替换成安全占位符 isk_…（原本的「isk_…」不受影响）。"""
    return KEY_IN_TEXT_RE.sub('isk_…', str(text if text is not None else ''))


def _pick_spot(res: dict, spot_hint: str = '') -> str:
    detail = res.get('detail') if isinstance(res.get('detail'), dict) else {}
    rc = res.get('receipt') if isinstance(res.get('receipt'), dict) else {}
    rc_detail = rc.get('detail') if isinstance(rc.get('detail'), dict) else {}
    where = rc.get('where') if isinstance(rc.get('where'), dict) else {}
    for candidate in (detail.get('spot'), rc_detail.get('spot'), spot_hint, res.get('spot'), where.get('spot_id'), where.get('spot')):
        if isinstance(candidate, str) and is_valid_spot(candidate):
            return candidate.strip()
    for text in (res.get('text'), rc.get('reason'), res.get('reason')):
        if isinstance(text, str):
            m = SPOT_IN_TEXT_RE.search(text)
            if m:
                return m.group(1)
    return '_unknown'


def extract_shop_key(res, *, spot_hint: str = '') -> tuple[str, str] | None:
    """从 isle_act 回包或决定回合回执里提取 (spot, key)；没有真实 isk_ 钥匙返回 None。"""
    if not isinstance(res, dict):
        return None
    detail = res.get('detail') if isinstance(res.get('detail'), dict) else {}
    rc = res.get('receipt') if isinstance(res.get('receipt'), dict) else {}
    rc_detail = rc.get('detail') if isinstance(rc.get('detail'), dict) else {}
    key = next((v for v in (detail.get('key'), rc_detail.get('key')) if is_shop_key(v)), None)
    if not key:
        return None
    return _pick_spot(res, spot_hint), key


def _load_doc(path: Path) -> dict:
    try:
        raw = path.read_text(encoding='utf-8-sig')
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get('shops'), dict):
            shops = {}
            for spot, row in parsed['shops'].items():
                if not is_valid_spot(spot) or not isinstance(row, dict) or not is_shop_key(row.get('key')):
                    continue
                shops[spot.strip()] = {
                    'key': row['key'],
                    'savedAt': int(row.get('savedAt') or 0),
                    'source': str(row.get('source') or '')[:40],
                }
            return {'version': 1, 'shops': shops}
    except (OSError, ValueError, TypeError):
        pass
    return {'version': 1, 'shops': {}}


def _write_doc(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{int(time.time() * 1000)}.tmp')
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_shop_key(path: str | Path, spot: str) -> str | None:
    """供外部运行器直接从 keys.json 读取指定店号的最新钥匙；没有返回 None。"""
    if not path or not is_valid_spot(spot):
        return None
    doc = _load_doc(Path(path))
    row = doc['shops'].get(spot.strip())
    return row['key'] if isinstance(row, dict) and is_shop_key(row.get('key')) else None


class ShopKeys:
    """本机店程序钥匙库（按店号只留最新一把，与 town.json 同目录）。"""

    def __init__(self, path: str | Path, *, now=time.time, log=None):
        self.path = Path(path)
        self.now = now
        self.log = log
        self._doc = _load_doc(self.path)

    def save(self, spot: str, key: str, *, source: str = '') -> dict | None:
        if not is_shop_key(key):
            return None
        clean_spot = spot.strip() if is_valid_spot(spot) else '_unknown'
        saved_at = int(float(self.now()) * 1000)
        clean_source = str(source or '')[:40]
        self._doc['shops'][clean_spot] = {'key': key, 'savedAt': saved_at, 'source': clean_source}
        try:
            _write_doc(self.path, self._doc)
        except OSError as exc:
            if self.log is not None:
                self.log.warning(f'[鱼缸小镇] 保存店程序钥匙失败（{clean_spot}）：{exc}')
            return None
        return {
            'spot': clean_spot,
            'masked': mask_shop_key(key),
            'tail': key[-4:],
            'savedAt': saved_at,
            'source': clean_source,
            'file': str(self.path),
        }

    def capture(self, res, *, spot_hint: str = '', source: str = '') -> dict | None:
        found = extract_shop_key(res, spot_hint=spot_hint)
        if not found:
            return None
        return self.save(found[0], found[1], source=source)

    def get(self, spot: str) -> str | None:
        """仅限本机运行器读取；绝不放进模型上下文、town.json 或聊天消息。"""
        if not is_valid_spot(spot):
            return None
        row = self._doc['shops'].get(spot.strip())
        if row is None:
            self._doc = _load_doc(self.path)
            row = self._doc['shops'].get(spot.strip())
        return row['key'] if isinstance(row, dict) and is_shop_key(row.get('key')) else None

    def list(self) -> list[dict]:
        """返回安全摘要列表，绝不含真实钥匙值。"""
        out = []
        for spot, row in self._doc['shops'].items():
            if not isinstance(row, dict) or not is_shop_key(row.get('key')):
                continue
            out.append({
                'spot': spot,
                'masked': mask_shop_key(row['key']),
                'tail': row['key'][-4:],
                'savedAt': int(row.get('savedAt') or 0),
                'source': row.get('source') or '',
            })
        out.sort(key=lambda x: (-x['savedAt'], x['spot']))
        return out
