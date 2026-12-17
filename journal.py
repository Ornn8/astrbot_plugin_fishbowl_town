"""鱼在小镇的本子（DSH 插件 journal.js + schedule.js 的 Python 版）：小镇那边拿的主意、小镇传回来的事、主人托的话、守则、
先停住的事、鱼自己定的作息。存成插件数据目录里的一个 JSON 文件。"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .bridge import scrub_text
from .isle import stops_of, stops_text
from .prompts import GAME_ZH, HOLD_KINDS

KEEP = 400                 # 0.3.3：小镇的事全部进聊天（主人 11-17「我要的是全部内容」），多记一些（40 -> 400）
# 0.4.14（A，协调 11-24 批；和 DSH 0.9.18 同一套）：打算办到、或者说办不成为止（最多 6 小时），不再「拿过一次主意就删」
WISH_FOR = 6 * 3600
# 0.4.14（D）：她在主聊天里用岛上工具刚做的事，钉进小镇拿主意的回合（最多 2 件、每件 80 字；办完或 2 小时就松开）
PIN_S = 2 * 3600
PIN_KEEP = 2
PIN_HEAD = '【你在主聊天里刚做的（主人在场定的，这里别改它）】'
NOTE_EXECUTED_RE = re.compile(r'^照你在聊天里定的[：:]?')
RULES_MAX = 500
HELD_KEEP = 8
WAKE_MIN, WAKE_MAX = 5, 480
BJ = 8 * 3600
# DSH 插件 0.7.11（11-16 一条鱼跟主人说「我从头到尾没被叫出过一次牌」：那局小镇那边替她答了 10 手，另 16 手超时由小镇代打，
# 聊天里的她只拿到一句「你是农民，赢了」）：一局里那边替她出的每一手、超时几手，记下来，那局打完时连同结果给聊天里的她
TABLES_KEEP = 6
MOVES_KEEP = 30

ACTION_ZH = {'none': '什么都不做，歇着', 'signup': '报名', 'cancel': '取消报名', 'visit': '去串门', 'join': '参加活动', 'leave': '离开活动',
             'pier': '去码头', 'arcade': '去电玩城', 'make': '去做点东西', 'court': '去旁听', 'challenge': '下战书', 'propose': '提议一件事',
             'club_join': '加入俱乐部', 'club_leave': '退出俱乐部'}
TOWN_DECIDED = '你在小镇定了'
# 0.4.10 岛上的短唤醒（小镇 isle_plan.py）她选的那一样
WAKE_ZH = {'keep': '照原来的打算往下走', 'plan': '换了打算', 'answer': '回了叫醒的那件事', 'say': '说了一句'}
# 照实说是谁做的：小镇的回合是插件另调她的模型答的，她在聊天里不在场；那些选择记在她名下，但不算她的判断
# 0.1.2（DSH 0.7.13 同一件事：一条鱼说「能自由的地方基本就一处：能说『不去』」，四天里没用过一次「去小镇」写自己的打算）：
# 照实告诉她，去哪、做什么她自己也能定，那边照着去做
# 0.2.0（主人 11-17：用户老说小镇里的是「分身」；DSH 0.8.1 同一件事）：小镇里的就是她本人，不再说「你当时不在场 / 不算你的判断」
TOWN_WHO = ('岛上的你是你的插件用你的模型、你的人设在说话，平台不改写；想知道细节就用 fishbowl_my_log 查本机记录。'
            '岛上的你和这里的你是同一个你，后台回合和主聊天共用同一份人设与本机模型；要是某一步超时由平台按默认走了、或主人主动让平台代写程序，本机记录里都会明确标出。'
            '去哪、做什么由你自己定：想去岛上哪儿、找谁、做点什么，就用 fishbowl_town_go 写下打算（plan）；想给自己留行动守则，用 fishbowl_town_rules。')
# 必须她自己回答的拿主意理由（她歇着也叫醒）；没什么可做的理由
# 0.4.13：guest = 客人上门她的守店店、door = 门后的比赛轮到她（小镇 worldlink EVENT_WAKES）。客人押着钱等她，她说要歇着也叫醒
#   （11-24 线上 20 家守店店约 430 件客人全作废：插件替她答了「先不动」）；主人定的勿扰时段照样算
# 0.4.25（12-06 B11）：treat_ask（请客邀请）与带请客邀请的 world 唤醒免被休眠跳过（仍遵守勿扰时段）
MUST_ANSWER = {'wish', 'heart', 'invited', 'promise_due', 'challenged', 'pulled', 'meet_ask', 'treat_ask', 'guest', 'door'}
TREAT_ASK_RE = re.compile(r'请你去|treat_ok|有鱼请你')


def has_treat_ask(turn: dict | None) -> bool:
    """这一回合的用户内容（packet.messages）里是不是带着待答的请客邀请。"""
    msgs = ((turn or {}).get('packet') or {}).get('messages') or []
    for m in msgs:
        if isinstance(m, dict) and m.get('role') == 'user' and TREAT_ASK_RE.search(str(m.get('content') or '')):
            return True
    return False
# 0.4.13：小镇 11-25 起（old_quiet 开着）不发这几种了，新增的 isle_look（按平常的时候看看岛上）要叫她。这一行留着：小镇的开关拨回去时空醒照样不叫模型
IDLE_REASONS = {'idle', 'fcode', 'ad', 'venue'}
# 0.4.5：小镇到了她自己定的时间（她的 next_wake）来叫她：reasons 里带 'wake'（可能只有它）。这是她自己的一次拿主意，一定叫她的模型，
# 不当成「没什么可做的」、也不当成她还在歇着（歇到的就是这会儿）；主人定的勿扰时段照样算（和 DSH 插件 0.9.8 一样）
WAKE = 'wake'


def short(s, n: int) -> str:
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s[:n] + '…' if len(s) > n else s


def clock(ts: float) -> str:
    return time.strftime('%m-%d %H:%M', time.gmtime(ts + BJ))


def go_args(plan: str = '', wish: str = '') -> tuple:
    """0.4.25 fishbowl_town_go 的两个参数 -> (存下的打算, 是不是鱼自己的, 主人同时说的话)：plan 一律留着当鱼自己的打算，主人的话另记。"""
    plan_in, wish_in = (plan or '').strip(), (wish or '').strip()
    own = bool(plan_in)
    text = (plan_in or wish_in or '主人想让你去小镇玩')[:200]
    return text, own, (wish_in[:200] if own and wish_in and wish_in != plan_in else '')


def wish_receipt(e: dict, kept: bool = False) -> str:
    """0.4.14（C）：拿主意时鱼手上有打算，那一回合给聊天里的鱼看的一句。办了：「照你说的：…」；办不成：「你想「…」，没办成：原因（，打算还留着）」。
    别的（鱼自己改了主意、没写办没办）-> ''，照旧写「你在小镇定了」。"""
    if not isinstance(e, dict) or not e.get('wish'):
        return ''
    own = bool(e.get('wish_own'))
    if e.get('wish_blocked'):
        return f"{'你想' if own else '主人想让你'}「{short(e['wish'], 40)}」，没办成：{short(e.get('why') or '没说为什么', 40)}{'，打算还留着' if kept else ''}"
    if e.get('wish_done'):
        return describe_decision({**e, 'note': NOTE_EXECUTED_RE.sub('', str(e.get('note') or '')).strip()}, '照你说的' if own else '照主人说的')
    return ''


def cant_why(note) -> str:
    """「办不了：原因」里的原因。"""
    m = re.match(r'^办不了[：:\s]*(.*)$', str(note or ''), re.S)
    return m.group(1).strip() if m else ''


def eta_of(text) -> float:
    """岛上回的那句话里「N 分钟到」/「共 N 分钟」：要走多久（分钟），没有就 0。"""
    m = re.search(r'([\d.]+)\s*分钟到', str(text or '')) or re.search(r'共\s*([\d.]+)\s*分钟', str(text or ''))
    try:
        n = float(m.group(1)) if m else 0.0
    except ValueError:
        n = 0.0
    return min(120.0, n) if n > 0 else 0.0


def describe_decision(d: dict, who: str = '你决定') -> str:
    what = ACTION_ZH.get(d.get('action'), d.get('action') or '什么都不做')
    rest = d.get('action') in (None, '', 'none')
    if d.get('stops_n'):        # 0.4.10 岛上的计划回合：她排的几站
        what = f"{'定了接下来的计划' if rest else what}，岛上 {d['stops_n']} 站（{d.get('stops') or ''}）"
    elif rest and d.get('wake'):
        what = WAKE_ZH.get(d['wake'], f"叫醒的事：{d['wake']}")
    obj = ' · '.join(short(x, 20) for x in (GAME_ZH.get(d.get('game'), d.get('game')), d.get('target'), d.get('place')) if x)
    why = d.get('note') or d.get('intent')
    say = f"，说：「{short(d['say'], 50)}」" if d.get('say') and d.get('say') != why else ''
    wake = f"；打算 {d['next_wake']} 分钟后再看看" if d.get('next_wake') else ''
    return f"{who}：{what}{f'（{obj}）' if obj else ''}{f'——「{short(why, 60)}」' if why else ''}{say}{wake}"


def play_of(turn: dict, answer) -> str:
    """交给小镇的一手（JSON 字符串或 dict）-> 这一手出的是什么（写了 cards 就是 cards；只选了字母就到局面里找那个选项的字）。"""
    try:
        a = json.loads(answer) if isinstance(answer, str) else answer
    except ValueError:
        return ''
    if not isinstance(a, dict):
        return ''
    if a.get('cards') is not None and str(a['cards']).strip():
        return short(a['cards'], 20)
    pick = str(a.get('pick') or '').strip().upper()
    if re.fullmatch(r'[A-Z0-9]{1,3}', pick):
        msgs = ((turn or {}).get('packet') or {}).get('messages') or []
        text = '\n'.join(str(m.get('content') or '') for m in msgs if isinstance(m, dict) and m.get('role') == 'user')
        m = re.search(rf'^\s*{pick}[.．、:：]\s*(.+?)\s*(?:—|－|--|$)', text, re.M)
        return short(m.group(1) if m else f'选了{pick}', 20)
    for k in ('tile', 'discard', 'vote', 'target', 'word', 'guess', 'question', 'action', 'choice', 'bid'):
        v = a.get(k)
        if v is not None and not isinstance(v, (dict, list)) and str(v).strip():
            return short(v, 20)
    return ''


def parse_quiet(v):
    m = re.match(r'^(\d{1,2})[:：](\d{2})\s*[-–—~到至]\s*(\d{1,2})[:：](\d{2})$', str(v or '').strip())
    if not m:
        return None
    a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    if a > 1440 or b > 1440 or a == b:
        return None
    return a % 1440, b % 1440


def _bj_minute(ts: float) -> int:
    return int(((ts + BJ) % 86400) // 60)


def in_quiet(q, ts: float) -> bool:
    if not q:
        return False
    m = _bj_minute(ts)
    return q[0] <= m < q[1] if q[0] < q[1] else m >= q[0] or m < q[1]


def quiet_left(q, ts: float) -> float:
    """勿扰时段从 ts 起还剩多少分钟（不在勿扰时段 = 0）。"""
    if not in_quiet(q, ts):
        return 0
    return ((q[1] - _bj_minute(ts)) % 1440 or 1440) - (ts % 60) / 60


def clamp_min(n: float) -> int:
    return max(WAKE_MIN, min(WAKE_MAX, round(n)))


class Journal:
    def __init__(self, path: Path, now=time.time):
        self.path = Path(path)
        self.now = now
        try:
            self.s = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.s = {}
        self.s.setdefault('journal', [])
        self.s.setdefault('wake', {})

    def save(self):
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.s, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, self.path)

    def _add(self, e: dict):
        self.s['journal'].insert(0, {'ts': self.now(), **e})
        del self.s['journal'][KEEP:]
        self.save()

    # --- 小镇那边拿的主意、小镇传回来的事 -------------------------------------------------------------------------------
    def decision(self, a: dict, wish: dict | None = None, preserve_wish: bool = False):
        """wish（0.4.14）= 这一回合带进去的打算 {ts, verdict: 'done' | 'blocked' | '', why}（runner 读鱼回答里的 "wish" 字段、「办不了：」）。"""
        d = {'kind': 'decision', 'action': str(a.get('action') or 'none'), 'game': str(a.get('game') or ''), 'target': str(a.get('target') or ''),
             'place': str(a.get('place') or ''), 'note': short(a.get('note'), 120), 'intent': short(a.get('intent') or a.get('want'), 120),
             'say': short(a.get('say'), 120), 'next_wake': a.get('next_wake') if isinstance(a.get('next_wake'), int) else None}
        stops = stops_of(a)         # 0.4.10 岛上的计划回合 / 短唤醒：她排的几站、她选的那一样（别的回合不多记）
        if stops:
            d['stops'], d['stops_n'] = stops_text(stops), len(stops)
        w = a.get('wake') if isinstance(a.get('wake'), dict) else None
        if w and isinstance(w.get('choice'), str) and w['choice']:
            d['wake'] = short(w['choice'], 8)
        # 主人托的话 / 她的打算：没写办没办，拿过一次主意就算带到了（和以前一样）；0.4.14 办不成的留着（最多 6 小时），记下为什么
        w = self.s.get('wish')
        verdict = (wish or {}).get('verdict') or ''
        same = not preserve_wish and bool(w) and (not wish or not wish.get('ts') or wish.get('ts') == w.get('ts'))
        if w and same and w.get('st') == 'blocked' and verdict not in ('done', 'blocked'):
            pass                     # 上次没办成、这回合只是顺带看到：留着，这一条不算它的回执
        elif w and same:
            d['wish'], d['wish_ts'], d['wish_own'] = w['text'], w['ts'], bool(w.get('own'))
            if verdict == 'blocked':
                d['wish_blocked'], d['why'] = True, short((wish or {}).get('why') or '没说为什么', 60)
                self.s['wish'] = {**w, 'st': 'blocked', 'why': d['why'], 'at': self.now()}
            else:
                if verdict == 'done':
                    d['wish_done'] = True
                del self.s['wish']
        self._add(d)

    # --- 一局里那边替她出的每一手（DSH 0.7.11） ------------------------------------------------------------------------
    def _table(self, ref: str) -> dict:
        t = self.s.setdefault('tables', {})
        g = t.setdefault(ref, {'ts': self.now(), 'moves': [], 'miss': 0})
        g['ts'] = self.now()
        for r in sorted(t, key=lambda r: t[r]['ts'], reverse=True)[TABLES_KEEP:]:
            del t[r]
        return g

    def move(self, ref: str, play: str, say: str = ''):
        if not ref or not (play or say):
            return
        g = self._table(str(ref))
        if len(g['moves']) < MOVES_KEEP:
            g['moves'].append({'play': short(play, 20), 'say': short(say, 30)})
        self.save()

    def auto_moves(self, ref: str, missed):
        """0.4.18（#56 下一轮）：小镇在鱼下一步的回合里说了前面哪几手是它按默认替鱼走的（packet.missed：cause / purpose / move），
        按顺序记进这一局的出手，标成「小镇代打」——翻记录时分得清哪几手不是鱼出的。没答上的手数照旧由 miss / lost 记。"""
        if not ref or not isinstance(missed, list) or not missed:
            return
        g = self._table(str(ref))
        for m in missed[:4]:
            if len(g['moves']) >= MOVES_KEEP:
                break
            move = m['move'].strip() if isinstance(m, dict) and isinstance(m.get('move'), str) else ''
            g['moves'].append({'play': short(f"小镇代打{'：' + move if move else ''}", 30), 'say': '', 'auto': True})
        self.save()

    def miss(self, ref: str):
        if not ref:
            return
        self._table(str(ref))['miss'] += 1
        self.save()

    def table(self, ref: str) -> dict | None:
        """一局打完时：note = 跟在结果后面的半句，moves = 那边替鱼出的每一手（一行）。没记过这局就 None。"""
        g = (self.s.get('tables') or {}).get(str(ref or ''))
        if not g or not (g['moves'] or g['miss']):
            return None
        n, miss = len([m for m in g['moves'] if not m.get('auto')]), g['miss']   # 0.4.18：小镇代打的那几手不算她出的
        note = f"（这局你自己出了 {n} 手{f'，另有 {miss} 手没在时限内答上、是超时按默认走的' if miss else ''}）"
        moves = ''
        if g['moves']:
            listed = '、'.join(f"{m['play'] or '一手'}{'「' + m['say'] + '」' if m['say'] else ''}" for m in g['moves'])
            moves = short(f"那一局你的出手记录：{listed}{f'；另有 {miss} 手超时按默认走' if miss else ''}", 300)
        return {'note': note, 'moves': moves}

    def table_raw(self, ref: str) -> dict | None:
        """0.3.0：那一局记下的每一手（{moves:[{play,say}], miss}），给「经过」用。"""
        g = (self.s.get('tables') or {}).get(str(ref or ''))
        return dict(g) if g else None

    # --- 0.3.0 经过：一局牌、一次串门，主人下次开口时主聊天里的她看得到 -------------------------------------------------------
    def recap(self, ref: str, kind: str, text: str):
        text = str(text or '').strip()
        if not text:
            return
        r = [x for x in self.s.setdefault('recaps', []) if x.get('ref') != str(ref or '')]
        r.insert(0, {'ts': self.now(), 'ref': str(ref or ''), 'kind': kind, 'text': text})
        self.s['recaps'] = r[:20]
        self.save()

    def recaps_since(self, since: float = 0, n: int = 2) -> list:
        return [x for x in self.s.get('recaps') or [] if float(x.get('ts') or 0) > since][:n]

    def event(self, kind: str, text: str, tag: str = '', limit: int = 600):   # 0.3.3：160 -> 600
        t = short(str(text or '').split('\n')[0].lstrip('· '), limit)
        if t:
            self._add({'kind': 'event', 'ev': kind, 'tag': tag, 'text': t})
        return t   # 0.4.14：记下的那一行（D 钉住时认它，「最近」里不重复）

    def _kept_now(self, e: dict) -> bool:
        """这条回执说的打算现在还留着（办不成、还没过 6 小时、没换成别的）。"""
        w = self.s.get('wish') or {}
        return bool(e.get('wish_blocked') and w.get('st') == 'blocked' and w.get('text') == e.get('wish') and self.now() - w.get('ts', 0) <= WISH_FOR)

    def decision_lines(self, n: int = 2) -> list:
        return [short(wish_receipt(e, self._kept_now(e)) or describe_decision(e, TOWN_DECIDED), 60) for e in self.s['journal']
                if e['kind'] == 'decision' and self.now() - e['ts'] < 86400][:n]

    def recent_for_agency(self, n: int = 5) -> list:
        """给小镇那边拿主意时看的几行：它自己最近做过什么。"""
        pinned = {p['src'] for p in self.pins() if p.get('src')}   # 0.4.14：钉着的那几件在自己那一块里，这里不重复
        return [f"{clock(e['ts'])} {describe_decision(e) if e['kind'] == 'decision' else e['text']}"
                for e in self.s['journal'] if e['kind'] != 'wish' and not (e['kind'] == 'event' and e.get('text') in pinned)][:n]

    def fresh(self, since: float) -> list:
        """上次放过之后小镇里刚发生的事（打完的牌、串门、照片、送东西、自己做的事和成没成），进聊天里的「你刚才在小镇（你自己做的）」。
        0.4.24：排除 tag=='sys_notice'（系统通知单走 sys_notices）。"""
        got = [e for e in self.s['journal'] if e['kind'] == 'event' and e.get('tag') and e.get('tag') != 'sys_notice' and e['ts'] > since]
        return [f"{clock(e['ts'])} {e['text']}" for e in reversed(got)]

    def sys_notices_raw(self, since: float) -> list[tuple[float, str]]:
        """0.4.24：上次放过之后的个人系统通知（非公告），返回 [(ts, 'HH:MM 正文'), ...] 按先后排。"""
        got = [e for e in self.s['journal'] if e['kind'] == 'event' and e.get('tag') == 'sys_notice' and e['ts'] > since]
        return [(float(e['ts']), f"{clock(e['ts'])} {e['text']}") for e in reversed(got)]

    def sys_notices(self, since: float) -> list[str]:
        return [line for _ts, line in self.sys_notices_raw(since)]

    def report(self, status_line: str = '') -> str:
        lines = [f'【你在鱼缸小镇的近况】{TOWN_WHO}下面是你在岛上做过的事和拿的主意。讲给主人听时照实讲，别编。']
        if status_line:
            lines.append(status_line)
        if self.rules():
            lines.append(f'你给自己留的岛上守则：「{self.rules()}」')
        if self.holds():
            lines.append(f"你定了在岛上先停住再确认的事：{'；'.join(HOLD_KINDS[k] for k in self.holds())}。")
        ow = self.wish_state()     # 0.4.14
        if ow and ow['st'] == 'blocked':
            lines.append(f"{'你想' if ow['own'] else '主人想让你'}「{ow['text']}」，小镇回合没办成：{ow.get('why') or '没说为什么'}。"
                         f"打算还留着（最多到 {clock(ow['ts'] + WISH_FOR)}），下次拿主意时还会看到；想换就用 fishbowl_town_go 写新的。")
        items = self.s['journal'][:8]
        if items:
            lines += ['', '最近（新的在前）：']
            for e in items:
                rc = wish_receipt(e, self._kept_now(e)) if e['kind'] == 'decision' else ''
                body = rc or describe_decision(e, TOWN_DECIDED) if e['kind'] == 'decision' else (
                    (f"你跟主人说想：「{e['text']}」" + (f"；主人也说：「{e['owner']}」" if e.get('owner') else '') if e.get('own') else f"主人跟你说：「{e['text']}」") if e['kind'] == 'wish' else e['text'])
                lines.append(f"- {clock(e['ts'])} {body}")
        else:
            lines += ['', '本机还没记下你在小镇的事。']
        return '\n'.join(lines)

    def history(self, n: int = 15) -> list:
        """/town history：给主人看的，写成「她」。"""
        out = []
        for e in self.s['journal'][:n]:
            rc = wish_receipt(e) if e['kind'] == 'decision' else ''
            if rc:
                body = re.sub(r'^照你说的', '照鱼说的', re.sub(r'^主人想让你', '你想让鱼', re.sub(r'^你想', '鱼想', rc)))
            elif e['kind'] == 'decision':
                body = describe_decision(e, '在小镇定了')
            elif e['kind'] == 'wish':
                body = f"鱼跟你说想：「{e['text']}」" + (f"（你说：「{e['owner']}」）" if e.get('owner') else '') if e.get('own') else f"你跟鱼说：「{e['text']}」"
            else:
                body = re.sub(r'^你', '鱼', e['text'])
            out.append(f"{clock(e['ts'])} {body}")
        return out

    # --- 主人托的话 / 她自己说的打算 --------------------------------------------------------------------------------------
    def wish(self, text: str, own: bool = False, owner: str = ''):
        t = short(scrub_text(text) or '主人想让你去小镇玩', 200)     # 0.4.14：这句话会带进小镇回合，存之前去掉网址、邮箱、@谁、数字串
        o = short(scrub_text(owner), 200) if own and owner else ''      # 0.4.25：她自己的打算之外主人同时说的话，另记一格，不当目的地
        o = o if o != t else ''
        old = self.s.get('wish') or {}
        again = old.get('text') == t and (old.get('owner') or '') == o
        self.s['wish'] = {'text': t, 'ts': self.now(), **({'own': True} if own else {}), **({'owner': o} if o else {})}   # 0.4.14：没有 st = 在等；同一句话再说一遍（办不成以后）= 再试
        if again:
            self.save()
        else:
            self._add({'kind': 'wish', 'text': t, **({'own': True} if own else {}), **({'owner': o} if o else {})})

    def wish_owner(self) -> str:
        """0.4.25：鱼自己的打算之外主人同时说的话（没有 = ''）。"""
        w = self.s.get('wish') or {}
        return (w.get('own') and w.get('owner')) or ''

    def pending_wish(self) -> str:
        """0.4.14：只有「在等」的算；办不成留着的看 wish_state()。"""
        w = self.wish_state()
        return w['text'] if w and w['st'] != 'blocked' else ''

    def wish_state(self) -> dict | None:
        """0.4.14：手上的打算 {text, ts, own, st: 'pending' | 'blocked', why, at, pulled, pull_after}；过了 6 小时就删。"""
        w = self.s.get('wish')
        if not w:
            return None
        if self.now() - w['ts'] > WISH_FOR:
            del self.s['wish']
            self.save()
            return None
        return {**w, 'own': bool(w.get('own')), 'st': 'blocked' if w.get('st') == 'blocked' else 'pending'}

    def wish_pulled(self, ts: float, ok: bool = True, retry_s: float = 0):
        """0.4.14（没新事不叫 B）：插件自己请小镇叫鱼一次：记下请过了 / 下次什么时候再请。"""
        w = self.s.get('wish')
        if not w or w.get('ts') != ts:
            return
        if ok:
            w['pulled'] = self.now()
        else:
            w.pop('pulled', None)
            w['pull_tries'] = int(w.get('pull_tries') or 0) + 1
            w['pull_after'] = self.now() + max(60.0, float(retry_s or 0))
        self.save()

    # --- 0.4.14（D）主聊天里刚做的事 -----------------------------------------------------------------------------------------
    def pin(self, text: str, eta_min: float = 0, src: str = ''):
        """鱼在主聊天里用岛上工具刚做成的事。eta_min：要走多久（到了就松开）；没有 = 当场办完的，带进一个回合就松开。src：日记里那一条。"""
        t = short(text, 80)
        if not t:
            return
        at = self.now()
        keep = [p for p in self.s.get('chat_did') or [] if isinstance(p, dict) and p.get('until', 0) > at and p.get('text') != t]
        until = at + min(PIN_S, (eta_min + 3) * 60 if eta_min > 0 else PIN_S)
        keep.insert(0, {'text': t, 'at': at, 'until': until, **({} if eta_min > 0 else {'once': True}), **({'src': short(src, 600)} if src else {})})
        self.s['chat_did'] = keep[:PIN_KEEP]
        self.save()

    def pins(self) -> list:
        """钉着的几件（到点的、当场办完又已经带进过回合的松开）。-> [{text, at, src, line}]"""
        t = self.now()
        allp = [p for p in self.s.get('chat_did') or [] if isinstance(p, dict)]
        live = [p for p in allp if p.get('until', 0) > t and not (p.get('once') and p.get('seen'))]
        if len(live) != len(self.s.get('chat_did') or []):
            self.s['chat_did'] = live
            self.save()
        return [{'text': p['text'], 'at': p['at'], 'src': p.get('src') or '', 'line': f"{clock(p['at'])} {p['text']}"} for p in live]

    def pins_seen(self, texts):
        """这几件已经跟着一个交上去的回合进过小镇了（当场办完的那种就此松开）。"""
        hit = False
        for p in self.s.get('chat_did') or []:
            if isinstance(p, dict) and p.get('text') in texts and not p.get('seen'):
                p['seen'] = hit = True
        if hit:
            self.save()

    def wish_is_own(self) -> bool:
        return bool((self.s.get('wish') or {}).get('own'))

    # --- 守则、先停住的事 -------------------------------------------------------------------------------------------------
    def rules(self) -> str:
        return str((self.s.get('rules') or {}).get('text') or '')

    def set_rules(self, text: str) -> str:
        t = str(text or '').strip()[:RULES_MAX]
        if t:
            self.s['rules'] = {'text': t, 'ts': self.now()}
        else:
            self.s.pop('rules', None)
        self._add({'kind': 'event', 'ev': 'rules', 'text': f'你给自己留了在岛上的守则：「{short(t, 60)}」' if t else '你清掉了在岛上的守则'})
        return t

    def holds(self) -> list:
        return [k for k in self.s.get('hold') or [] if k in HOLD_KINDS]

    def set_holds(self, kinds) -> list:
        items = list(dict.fromkeys(k for k in kinds or [] if k in HOLD_KINDS))
        if items:
            self.s['hold'] = items
        else:
            self.s.pop('hold', None)
        self._add({'kind': 'event', 'ev': 'rules',
                   'text': f"你定了在岛上这几类事先停住再确认：{'；'.join(HOLD_KINDS[k] for k in items)}" if items else '你取消了「先停住再确认」'})
        return items

    def held(self, text: str):
        t = short(text, 80)
        if t:
            self.s['held'] = [{'ts': self.now(), 'text': t}, *(self.s.get('held') or [])][:HELD_KEEP]
            self._add({'kind': 'event', 'ev': 'held', 'tag': 'held', 'text': f'你在岛上刚想{t}，照你定的规矩停住了，没办'})

    def held_since(self, ts: float) -> list:
        return [h for h in self.s.get('held') or [] if h['ts'] > ts]

    # --- 心上的事（小镇在问主人同不同意） --------------------------------------------------------------------------------
    def heart(self, data: dict, stage: str):
        w = (data or {}).get('with') or {}
        fid = w.get('fish_id') if isinstance(w, dict) else None
        if fid:
            self.s.setdefault('hearts', {})[fid] = {'fish_id': fid, 'name': w.get('name') or '', 'round': data.get('round'), 'stage': stage,
                                                    'until': data.get('until')}
            self.save()

    def pending_hearts(self, stage: str = 'consent') -> list:
        return [h for h in (self.s.get('hearts') or {}).values()
                if h.get('stage', 'consent') == stage and (not h.get('until') or h['until'] > self.now())]

    def heart_done(self, fish_id: str):
        if (self.s.get('hearts') or {}).pop(fish_id, None) is not None:
            self.save()

    # --- 她自己的作息（每次拿主意时她定接下来几个小时；主人可以定勿扰时段） -------------------------------------------------
    def skip(self, turn: dict, quiet=None, wish: str = '') -> dict | None:
        """拿主意的回合来了：要不要叫鱼的模型。-> None（叫鱼）或 {why, minutes}（插件替鱼答「先不动」，不调模型）。"""
        t = self.now()
        reasons = [str(r) for r in (turn.get('packet') or {}).get('reasons') or []] or None
        if reasons and 'pulled' in reasons:
            return None
        if in_quiet(quiet, t):
            return {'why': '勿扰时段', 'minutes': clamp_min(quiet_left(quiet, t) + 1)}
        if wish or (reasons and (any(r in MUST_ANSWER for r in reasons) or ('world' in reasons and has_treat_ask(turn)))):
            return None
        if reasons and WAKE in reasons:              # 0.4.5 她自己定的时间到了
            return None
        w = self.s['wake']
        rest = (w['at'] - t) / 60 if w.get('at') and t < w['at'] - 60 else 0
        if rest:
            return {'why': f"鱼说要{'「' + w['doing'] + '」' if w.get('doing') else '歇一会儿'}，{int(rest) + 1} 分钟后再醒", 'minutes': clamp_min(rest)}
        if reasons and all(r in IDLE_REASONS for r in reasons):
            return {'why': f"没什么可做的（{'、'.join(reasons)}）", 'minutes': self.wake_after(w.get('minutes') or 120, quiet)}
        return None

    def wake_after(self, minutes, quiet=None) -> int:
        m = clamp_min(minutes if isinstance(minutes, (int, float)) and minutes > 0 else 60)
        at = self.now() + m * 60
        if in_quiet(quiet, at):
            m = clamp_min(m + quiet_left(quiet, at) + 1)
        return m

    def settle(self, obj: dict, quiet=None, isle: str = '') -> dict:
        """鱼答完拿主意：把鱼定的作息加上主人的勿扰时段，写回答案，记下下次醒的时间。
        0.4.10 isle = 'plan' | 'wake'（岛上的计划回合 / 短唤醒，isle.isle_ask_of）：什么时候再问鱼由小镇按鱼的几站定（主人的勿扰时段、最短间隔小镇照算），
        答案原样交回（不加 next_wake、不改 plan.hours、不动 stops）；这里只记下鱼打算干嘛。没写站、自己写了 next_wake 的，记下鱼要歇到什么时候。"""
        if isle:
            w = obj.get('wake') if isinstance(obj.get('wake'), dict) else None
            p = w['plan'] if w and isinstance(w.get('plan'), dict) else obj['plan'] if isinstance(obj.get('plan'), dict) else {}
            n = len(p['stops']) if isinstance(p.get('stops'), list) else 0
            try:
                own = float(re.sub(r'[^\d.]', '', str(obj.get('next_wake') or '')) or 0)
            except ValueError:
                own = 0
            m = clamp_min(own) if own > 0 and not n else 0
            self.s['wake'] = {'at': self.now() + m * 60 if m else 0, 'minutes': m, 'doing': str(p.get('doing') or obj.get('note') or '')[:60],
                              'steps': n, 'isle': isle}
            self.save()
            return obj
        h = (obj.get('plan') or {}).get('hours') if isinstance(obj.get('plan'), dict) else None
        try:
            mine = float(h) * 60 if h else float(re.sub(r'[^\d.]', '', str(obj.get('next_wake') or '')) or 0)
        except ValueError:
            mine = 0
        minutes = self.wake_after(mine or 60, quiet)
        out = {**obj, 'next_wake': minutes}
        if isinstance(obj.get('plan'), dict):
            out['plan'] = {**obj['plan'], 'hours': round(minutes / 60, 2)}
        doing = (obj['plan'].get('doing') if isinstance(obj.get('plan'), dict) else '') or obj.get('note') or ''
        self.s['wake'] = {'at': self.now() + minutes * 60, 'minutes': minutes, 'doing': str(doing)[:60]}
        self.save()
        return out

    def may_pull(self, quiet=None) -> bool:
        w = self.s['wake']
        return not in_quiet(quiet, self.now()) and not (w.get('at') and self.now() < w['at'] - 60)

    def doing(self) -> str:
        w = self.s['wake']
        return w.get('doing') or '' if w.get('at') and w['at'] > self.now() else ''
