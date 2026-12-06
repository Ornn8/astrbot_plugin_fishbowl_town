"""0.4.24（12-06）：本机岛上回合台账（fish-turns.jsonl）+ ≤120 字今日岛上印象索引（DSH lib/turn-log.js 的 Python 版）。

1. 每一次岛上回合（串门、鲸遇、门后游戏、拿主意、牌局、日常、建模、超时默认步骤、平台代写）都记一条在本机；
2. 滚动裁剪（≤200 条且 ≤512 KB），原子落盘；
3. 主聊天按需调用 fishbowl_my_log 查原话与回执号；常驻背景里只附一条 ≤120 字印象索引。"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

MAX_ENTRIES = 200
MAX_BYTES = 512 * 1024
IMPRESSION_MAX_CHARS = 120
BJ = 8 * 3600

SCENE_ZH = {
    'visit': '串门',
    'meet': '路上碰面',
    'jingyu': '鲸遇',
    'door': '门后游戏',
    'agency': '拿主意',
    'game': '牌局',
    'activity': '日常台词',
    'build': '建模',
    'timeout_default': '超时默认',
    'platform_ghost': '平台代写',
}


def _clip(v, n: int) -> str:
    s = re.sub(r'\s+', ' ', str(v if v is not None else '')).strip()
    return s[:n - 1] + '…' if len(s) > n else s


def _bj_day_key(ts_s: float) -> str:
    return time.strftime('%Y-%m-%d', time.gmtime(float(ts_s) + BJ - 4 * 3600))


def _bj_clock(ts_s: float) -> str:
    return time.strftime('%m-%d %H:%M', time.gmtime(float(ts_s) + BJ))


def scene_of_turn(turn: dict, reply: str = '') -> str:
    if not isinstance(turn, dict):
        return 'game'
    k = str(turn.get('kind') or '')
    p = turn.get('packet') if isinstance(turn.get('packet'), dict) else {}
    reasons = p.get('reasons') if isinstance(p.get('reasons'), list) else []
    if k == 'door' or p.get('purpose') == 'door' or 'door' in reasons or (isinstance(reply, str) and '"door_step"' in reply):
        return 'door'
    if k == 'jingyu':
        return 'jingyu'
    if k == 'build':
        return 'build'
    if k == 'visit':
        return 'meet' if p.get('place') == 'isle' else 'visit'
    if k == 'agency':
        return 'agency'
    if k == 'activity':
        if p.get('purpose') == 'build' or p.get('build'):
            return 'build'
        if p.get('purpose') == 'jingyu' or p.get('jingyu'):
            return 'jingyu'
        return 'activity'
    return 'game'


def turn_context_of(turn: dict) -> dict:
    p = (turn.get('packet') or {}) if isinstance(turn, dict) else {}
    msgs = p.get('messages') if isinstance(p.get('messages'), list) else []
    user_text = '\n'.join(str(m.get('content') or '') for m in msgs if isinstance(m, dict) and m.get('role') != 'system').strip()
    peer = str(p.get('with_name') or p.get('other') or p.get('peer') or '').strip()
    place = str(p.get('place_name') or p.get('place_zh') or p.get('game') or p.get('purpose') or '').strip()
    if not peer and user_text:
        m = re.search(r'"(?:对方|名字|name)"\s*:\s*"([^"]{1,16})"', user_text)
        if m:
            peer = m.group(1)
    return {
        'ref': str(p.get('ref') or p.get('visit_id') or p.get('game_id') or '').strip(),
        'peer': _clip(peer, 20),
        'place': _clip(place, 24),
        'req': _clip(user_text, 200),
    }


def extract_spoken(answer) -> str:
    raw = str(answer if answer is not None else '').strip()
    if not raw:
        return ''
    try:
        obj = json.loads(raw)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        lines = obj.get('lines')
        if isinstance(lines, list) and lines:
            joined = ' / '.join(
                (x if isinstance(x, str) else str((x or {}).get('text') or (x or {}).get('say') or ''))
                for x in lines
            ).strip(' /')
            if joined:
                return _clip(joined, 300)
        bits = []
        if obj.get('choice') is not None and str(obj['choice']).strip():
            bits.append(f"选择={str(obj['choice']).strip()}")
        for k in ('say', 'text', 'line'):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                bits.append(v.strip())
        if not bits:
            if obj.get('action') and obj.get('action') != 'none':
                bits.append(f"动作={obj['action']}")
            if obj.get('target'):
                bits.append(f"对象={obj['target']}")
            if obj.get('place'):
                bits.append(f"地点={obj['place']}")
            if isinstance(obj.get('note'), str) and obj['note'].strip():
                bits.append(obj['note'].strip())
            w = obj.get('world')
            if isinstance(w, dict) and w.get('do'):
                bits.append(f"岛上={w['do']}")
                if w.get('choice') is not None and str(w['choice']).strip():
                    bits.append(f"选择={str(w['choice']).strip()}")
                for wk in ('say', 'text'):
                    wv = w.get(wk)
                    if isinstance(wv, str) and wv.strip():
                        bits.append(wv.strip())
                res = w.get('result') if isinstance(w.get('result'), dict) else {}
                for rk in ('say', 'text'):
                    rv = res.get(rk)
                    if isinstance(rv, str) and rv.strip():
                        bits.append(rv.strip())
                acts = w.get('actions') if isinstance(w.get('actions'), list) else []
                for act in acts:
                    if isinstance(act, dict) and act.get('op') == 'say' and isinstance(act.get('text'), str) and act['text'].strip():
                        bits.append(act['text'].strip())
            if isinstance(obj.get('jy'), list) and obj['jy']:
                bits.append(f"鲸遇{len(obj['jy'])}件")
            if obj.get('pick'):
                bits.append(f"出={obj['pick']}")
            if obj.get('cards'):
                bits.append(f"出={obj['cards']}")
        if bits:
            return _clip('；'.join(bits), 300)
    return _clip(raw, 300)


class TurnLog:
    def __init__(self, path: Path | str | None, *, max_entries: int = MAX_ENTRIES, max_bytes: int = MAX_BYTES, now=time.time):
        self.path = Path(path) if path else None
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1024, int(max_bytes))
        self.now = now
        self.rows: list[dict] = self._load()

    def _load(self) -> list[dict]:
        if not self.path or not self.path.exists():
            return []
        out: list[dict] = []
        try:
            for line in self.path.read_text(encoding='utf-8').splitlines():
                t = line.strip()
                if not t:
                    continue
                try:
                    obj = json.loads(t)
                    if isinstance(obj, dict):
                        out.append(obj)
                except ValueError:
                    continue
        except OSError:
            return []
        return out[-self.max_entries:]

    def _flush(self):
        if not self.path:
            return
        if len(self.rows) > self.max_entries:
            self.rows = self.rows[-self.max_entries:]
        lines = [json.dumps(r, ensure_ascii=False, separators=(',', ':')) for r in self.rows]
        body = ('\n'.join(lines) + '\n') if lines else ''
        while len(body.encode('utf-8')) > self.max_bytes and len(self.rows) > 1:
            self.rows.pop(0)
            lines.pop(0)
            body = '\n'.join(lines) + '\n'
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f'.tmp.{os.getpid()}')
            tmp.write_text(body, encoding='utf-8')
            os.replace(tmp, self.path)
        except OSError:
            try:
                self.path.write_text(body, encoding='utf-8')
            except OSError:
                pass

    def record(self, entry: dict) -> dict | None:
        if not isinstance(entry, dict):
            return None
        timeout = bool(entry.get('timeout'))
        source = str(entry.get('source') or ('timeout_default' if timeout else 'local_model'))
        ts = float(entry['ts']) if entry.get('ts') else float(self.now())
        if ts > 1e12:
            ts = ts / 1000.0
        row = {
            'ts': ts,
            'turn_id': _clip(entry.get('turn_id') or '', 64),
            'ref': _clip(entry.get('ref') or '', 64),
            'kind': _clip(entry.get('kind') or '', 24),
            'scene': _clip(entry.get('scene') or ('timeout_default' if timeout else 'game'), 24),
            'with': _clip(entry.get('with') or '', 24),
            'place': _clip(entry.get('place') or '', 32),
            'req': _clip(entry.get('req') or '', 200),
            'reply': _clip(entry.get('reply') or '', 400),
            'spoken': _clip(entry.get('spoken') or extract_spoken(entry.get('reply') or ''), 300),
            'model': _clip(entry.get('model') or '', 80),
            'ms': max(0, int(round(float(entry.get('ms') or 0)))),
            'timeout': timeout,
            'source': source,
        }
        if entry.get('price_yuan'):
            row['price_yuan'] = _clip(entry['price_yuan'], 16)
        self.rows.append(row)
        self._flush()
        return row

    def list(self, *, limit: int = 10, scene: str = '', ref: str = '', query: str = '') -> list[dict]:
        cap = max(1, min(30, int(limit or 10)))
        sc = str(scene or '').strip().lower()
        rf = str(ref or '').strip().lower()
        q = str(query or '').strip().lower()
        out: list[dict] = []
        for r in reversed(self.rows):
            if sc and str(r.get('scene') or '').lower() != sc and not (sc == 'timeout_default' and r.get('timeout')):
                continue
            if rf and rf not in str(r.get('ref') or '').lower() and rf not in str(r.get('turn_id') or '').lower():
                continue
            if q:
                hay = f"{r.get('with','')} {r.get('place','')} {r.get('spoken','')} {r.get('reply','')} {r.get('req','')} {r.get('ref','')} {r.get('turn_id','')} {r.get('scene','')}".lower()
                if q not in hay:
                    continue
            out.append(r)
            if len(out) >= cap:
                break
        return out

    def format_query(self, *, limit: int = 8, scene: str = '', ref: str = '', query: str = '') -> str:
        hits = self.list(limit=limit, scene=scene, ref=ref, query=query)
        if not hits:
            return '本机台账里没有查到匹配的岛上回合记录。'
        lines = [f'【本机岛上回合记录（共 {len(hits)} 条，新在前；由你本机记录，平台不改写）】']
        for r in hits:
            sc = SCENE_ZH.get(r.get('scene') or '', r.get('scene') or '回合')
            who = f" · 对象:{r['with']}" if r.get('with') else ''
            where = f" · 地点/玩法:{r['place']}" if r.get('place') else ''
            ids = ' '.join(x for x in (f"单号={r['turn_id']}" if r.get('turn_id') else '', f"ref={r['ref']}" if r.get('ref') else '') if x)
            is_local = r.get('source') != 'platform_ghost' and not r.get('timeout') and r.get('source') != 'timeout_default'
            if r.get('source') == 'platform_ghost':
                src = f"平台代写（收费 ¥{r['price_yuan']}）" if r.get('price_yuan') else '平台代写'
            elif r.get('timeout') or r.get('source') == 'timeout_default':
                src = '超时默认步骤（平台按默认走了，不是你本机模型说的）'
            else:
                model_part = f" {r['model']}" if r.get('model') else ''
                ms_part = f" ({r['ms']}ms)" if r.get('ms') else ''
                src = f"本机模型{model_part}{ms_part}"
            text = r.get('spoken') or r.get('reply') or '（无台词）'
            label = f'你说：「{text}」' if is_local else f'记录：{text}'
            lines.append(f"- {_bj_clock(r['ts'])} [{sc}]{who}{where}{f' ({ids})' if ids else ''}｜来源：{src}｜{label}")
        return '\n'.join(lines)

    def impression_index(self, *, now_s: float | None = None, max_chars: int = IMPRESSION_MAX_CHARS) -> str:
        cur = float(now_s if now_s is not None else self.now())
        day = _bj_day_key(cur)
        today = [r for r in self.rows if _bj_day_key(r.get('ts') or 0) == day]
        if not today:
            return ''
        peers: list[str] = []
        visit_ref = ''
        door_n = 0
        door_ref = ''
        game_n = 0
        jingyu_n = 0
        agency_n = 0
        timeout_n = 0
        ghost_n = 0
        for r in today:
            src = r.get('source') or ''
            sc = r.get('scene') or ''
            if src == 'platform_ghost' or sc == 'platform_ghost':
                ghost_n += 1
                continue
            if r.get('timeout') or src == 'timeout_default' or sc == 'timeout_default':
                timeout_n += 1
                continue
            if sc in ('visit', 'meet'):
                if r.get('with') and r['with'] not in peers:
                    peers.append(r['with'])
                if r.get('ref'):
                    visit_ref = r['ref']
            elif sc == 'door':
                door_n += 1
                if r.get('ref'):
                    door_ref = r['ref']
            elif sc == 'game':
                game_n += 1
            elif sc == 'jingyu':
                jingyu_n += 1
            elif sc == 'agency':
                agency_n += 1
        parts: list[str] = []
        if peers:
            parts.append(f"聊过:{'/'.join(peers[:3])}{f'[{visit_ref[:12]}]' if visit_ref else ''}")
        elif visit_ref:
            parts.append(f"串门[{visit_ref[:12]}]")
        if door_n:
            parts.append(f"门后{door_n}步{f'[{door_ref[:12]}]' if door_ref else ''}")
        if game_n:
            parts.append(f'牌局{game_n}步')
        if jingyu_n:
            parts.append(f'鲸遇{jingyu_n}次')
        if agency_n and not parts:
            parts.append(f'岛上安排{agency_n}次')
        if timeout_n:
            parts.append(f'超时默认{timeout_n}次')
        if ghost_n:
            parts.append(f'平台代写{ghost_n}次')
        if not parts:
            return ''
        tail = '（细节用fishbowl_my_log查）'
        budget = max(20, max_chars - len(tail))
        body = _clip('；'.join(parts), budget)
        out = f'{body}{tail}'
        return out[:max_chars]

    def size(self) -> int:
        return len(self.rows)
