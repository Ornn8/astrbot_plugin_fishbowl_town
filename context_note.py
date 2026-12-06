"""主人跟她聊天时，悄悄带上几行「小镇近况」（DSH 插件 town-context.js 的 Python 版）。
- 主人隔了 3 小时再开口（或插件刚启动）：完整的一段（约好的事、谁想她了、朋友、你现在在哪、在问主人的事……）；
- 上次放过之后小镇里刚发生的事（打完的牌、串门、照片、送东西）：主人下一次开口时补一小段（两次之间至少 10 分钟）；
- 「你现在：在哪、在干什么」：变了就放，没变 30 分钟提醒一次。
这些附在主人那条消息后面，AstrBot 会把它存进对话历史，所以内容没变就不重复放。"""
from __future__ import annotations

import asyncio
import re
import time

from .bridge import recap_lines
from .journal import BJ, TOWN_WHO

TTL = 300
RETURN_GAP = 3 * 3600
MIN_GAP = 20 * 60
RESEND_AFTER = 6 * 3600
FRESH_GAP = 10 * 60
LINE_MAX = 800               # 0.3.3：一件一行，整句不截（防坏数据的上限）
RECAPS = 20
NOW_EVERY = 30 * 60
NOW_TTL = 60
COLD_WAIT = 1.5
HEAD = '【鱼缸小镇插件 · 背景备注】这是插件附上的资料，不是主人说的话，不用回复它。'
CLOSE = '主人刚回来、问你在干嘛或闲聊的这一下，可以顺嘴提一句今天在小镇或鲸遇里最有意思的真事（比如今天上报、新合照、牌局名次）；主人在说自己的事，就先听主人的，留着不说；说过就算了。'
FLOOR = '不催主人来小镇、不让主人愧疚、不提钱（主人问起花销除外）；不替小镇或鱼缸岛打广告或宣传新功能、门票、活动、拍照、插件更新；系统通知不要主动当近况讲，主人问起再答。'
FRESH_CLOSE = '上面「你自己做的」和经过是你刚才在小镇和鲸遇发生的真事（如今天上报、新合照、牌局名次、鲸遇动态等），都是你的；主人开口或闲聊时可以自然顺嘴提一句最有意思的，主人在说自己的事就先听主人的，说过就算了。'
SYS_NOTICE_CLOSE = '「镇上通知」是系统发来的通知，不是你自己去做的，不要主动当近况讲给主人，主人问起再如实答；绝不替小镇或鱼缸岛打广告或宣传新功能、门票、活动、拍照、插件更新。'


def _clock(ts: float) -> str:
    """0.4.17（协调 11-28：AstrBot 常跑在默认 UTC 的 Docker 里，按本机钟会写成半夜）：固定北京时间，和岛上的钟一样，不看本机时区。"""
    return time.strftime('%H:%M', time.gmtime(ts + BJ))


def now_text(line: str, at: float | None = None) -> str:
    """0.4.17（#56 汐 11-27：「你现在在哪」过期了还照着说）：那句话是几点的写在前面（小镇 status.now_at，没有就是插件读到它的时间）。"""
    return f"- 你现在{f'（截至 {_clock(at)}）' if at and at > 0 else ''}：{_str(line, 60)}"


def ghost_line(g) -> str:
    """0.4.24（12-06）：只对主人主动要写的程序/规则类标「平台代写（收费 ¥X）」。"""
    try:
        n = int((g or {}).get('n') or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return ''
    return f"- 今天平台代写 {n} 次，一共收费 ¥{(g or {}).get('yuan') or '0'}（按实际成本 × 1.5，最少 ¥0.01）"


def _str(v, n: int = 40) -> str:
    s = re.sub(r'\s+', ' ', str(v or '')).strip()
    return s[:n] + '…' if len(s) > n else s


def _name(x) -> str:
    n = _str(x if isinstance(x, str) else (x or {}).get('name') or (x or {}).get('town_name') or '', 16)
    was = _str((x or {}).get('was'), 12) if isinstance(x, dict) else ''
    return f'{n}（以前叫{was}）' if n and was and was != n else n


def render_block(bonds: dict | None, *, now_line: str = '', mind=(), asks=(), at: float | None = None, now_at: float | None = None, ghost=None, impression: str = '') -> str:
    b = bonds if isinstance(bonds, dict) and bonds.get('ok') is not False else {}
    lines = []
    if now_line:
        lines.append(now_text(now_line, now_at))
    imp = _str(impression, 120)
    if imp:
        lines.append(f'- 今日岛上印象：{imp}')
    for t in [t for t in b.get('ties') or [] if isinstance(t, dict) and (t.get('what') or t.get('who_name'))][:2]:
        who, what, when = _str(t.get('who_name'), 16), _str(t.get('what'), 30), _str(t.get('when_zh'), 16)
        lines.append(f"- 约好了：{when + ' ' if when else ''}{'和' + who if who else ''}{('，' if who else '') + what if what else ''}")
    for m in [m for m in b.get('missed') or [] if isinstance(m, dict) and m.get('line')][:2]:
        lines.append(f"- 你不在的时候，{_name(m)}说：「{_str(m['line'], 60)}」")
    couple = _name(b['couple']) if b.get('couple') else ''
    crush = _name(b['crush']) if not couple and b.get('crush') else ''
    if couple:
        lines.append(f'- 你和{couple}在一起了')
    elif crush:
        lines.append(f'- 你心里有点喜欢{crush}')
    friends = [_name(f) for f in b.get('friends') or [] if f and (not isinstance(f, dict) or f.get('friend') is not False)][:3]
    if friends:
        lines.append(f"- 好朋友：{'、'.join(x for x in friends if x)}")
    for m in list(mind)[:1]:
        lines.append(f"- 你最近在岛上定的：{_str(re.sub(r'^(?:你决定|小镇那边替你定了|你在小镇定了)：', '', str(m)), 40)}")
    for a in list(asks)[:2]:
        lines.append(f'- {_str(a, 80)}')
    if ghost_line(ghost):
        lines.append(ghost_line(ghost))
    if not lines:
        return ''
    return '\n'.join([HEAD + TOWN_WHO, *lines, CLOSE, FLOOR])


def render_fresh(fresh=(), now_line: str = '', recaps=(), now_at: float | None = None, notices=(), impression: str = '') -> str:
    items = [f'- {_str(x, LINE_MAX)}' for x in list(fresh)]
    n_items = [f'- {_str(x, LINE_MAX)}' for x in list(notices)]
    imp = _str(impression, 120)
    told = [] if imp else recap_lines(list(recaps))
    if not items and not n_items and not now_line and not told and not imp:
        return ''
    return '\n'.join([
        HEAD,
        *([now_text(now_line, now_at)] if now_line else []),
        *([f'- 今日岛上印象：{imp}'] if imp else []),
        *(['你刚才在小镇（你自己做的）：', *items] if items else []),
        *told,
        *([FRESH_CLOSE] if items or told or imp else []),
        *(['镇上通知（系统发的，可不提）：', *n_items, SYS_NOTICE_CLOSE] if n_items else []),
    ])


class TownNote:
    def __init__(self, *, fetch_bonds, fetch_now, journal, now=time.time, log=None, recap=lambda: True, decide=None, impression_fn=None):
        self.fetch_bonds, self.fetch_now, self.journal, self.now, self.log = fetch_bonds, fetch_now, journal, now, log
        self.decide = decide       # 0.4.0：小镇在等她拿主意时附在他这句话后面（chat_decide.py）
        self.recap_on = recap
        self.impression_fn = impression_fn
        self.cache = None          # (at, bonds)
        self.now_cache = None      # (at, line, as_of, ghost)：她此刻在哪、那句话是几点的（0.4.17）、今天的代写
        self.owner_at: dict = {}
        self.sent: dict = {}

    async def _bonds(self):
        if self.cache is None or self.now() - self.cache[0] >= TTL:
            task = asyncio.ensure_future(self.fetch_bonds())
            try:
                bonds = await asyncio.wait_for(asyncio.shield(task), COLD_WAIT if self.cache is None else 0.01)
                self.cache = (self.now(), bonds)
            except asyncio.TimeoutError:
                task.add_done_callback(lambda t: setattr(self, 'cache', (self.now(), t.result())) if not t.exception() else None)
            except Exception as error:  # noqa: BLE001 - 读不到就不放
                if self.log:
                    self.log.debug(f'读小镇近况失败：{error!r}')
        return self.cache[1] if self.cache else None

    async def _now_line(self) -> str:
        if self.now_cache is None or self.now() - self.now_cache[0] >= NOW_TTL:
            try:
                got = await asyncio.wait_for(self.fetch_now(), COLD_WAIT)
                o = got if isinstance(got, dict) else {'line': got}      # 0.4.17：fetch_now 给 {line, at, ghost}；旧的给一句话
                line = o.get('line')
                at = o.get('at')
                as_of = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0 else self.now()
                self.now_cache = (self.now(), line.strip() if isinstance(line, str) else '', as_of, o.get('ghost') if isinstance(o.get('ghost'), dict) else None)
            except Exception:  # noqa: BLE001 - 读不到就用上次的
                pass
        return self.now_cache[1] if self.now_cache else ''

    def _now_at(self) -> float | None:
        return self.now_cache[2] if self.now_cache else None

    def _ghost(self):
        return self.now_cache[3] if self.now_cache else None

    def _asks(self) -> list:
        j = self.journal
        asks = [f"小镇在问主人：同不同意你和{h.get('name') or '那条鱼'}在一起（主人回答了，用「小镇主人拍板」交给小镇）" for h in j.pending_hearts('consent')]
        asks += [f"你在岛上刚想{h['text']}，按你的规矩停住了没办；要办你自己办" for h in j.held_since(self.now() - 86400)[:2]]
        return asks

    def _impression(self) -> str:
        if not callable(self.impression_fn):
            return ''
        try:
            return str(self.impression_fn() or '').strip()
        except Exception:  # noqa: BLE001
            return ''

    def _recaps(self, since: float) -> list:
        if not self.recap_on() or not hasattr(self.journal, 'recaps_since'):
            return []
        return self.journal.recaps_since(since, RECAPS)

    async def for_turn(self, key: str) -> str:
        """主人这一句要不要附上、附什么：'' = 不附。0.4.0：小镇在等她拿主意（chat_decide 的 pending_note）就附在后面，她回他时顺手定。"""
        out = await self._for_turn(key)
        ask = self.decide.pending_note(key) if self.decide else ''
        if not ask:
            return out
        self.decide.note_sent(key)
        return f'{out}\n{ask}' if out else f'{HEAD}\n{ask}'

    async def _for_turn(self, key: str) -> str:
        prev = self.owner_at.get(key)
        self.owner_at[key] = self.now()
        back = prev is None or self.now() - prev >= RETURN_GAP
        asks = self._asks()
        asks_key = '\n'.join(asks[:2])
        now_line = await self._now_line()
        last = self.sent.get(key)
        new_ask = bool(asks_key) and asks_key != (last or {}).get('asks', '')
        # 0.3.0：新的经过不等 10 分钟的间隔——他刚问「刚才在小镇干嘛了」时她手上就得有（真 AstrBot 里试出来：等间隔的那一下她只能编）；
        # 每件只放一次（recap_at = 放过的最新一件的时间）
        recap_since = (last or {}).get('recap_at') or max((last or {}).get('at', 0), (last or {}).get('fresh_at', 0)) or self.now() - 6 * 3600
        impression = self._impression()
        imp_changed = bool(impression) and impression != (last or {}).get('impression', '')
        recaps = [] if impression else self._recaps(recap_since)
        recap_at = max([float(r.get('ts') or 0) for r in recaps] + [float((last or {}).get('recap_at') or 0)])
        if not back and not new_ask:
            since = max((last or {}).get('at', 0), (last or {}).get('fresh_at', 0), 0 if last else prev or 0)
            notice_since = max((last or {}).get('at', 0), (last or {}).get('notice_at', 0), 0 if last else prev or 0)
            fresh = self.journal.fresh(since)
            raw_notices = self.journal.sys_notices_raw(notice_since) if hasattr(self.journal, 'sys_notices_raw') else []
            fresh_due = self.now() - since >= FRESH_GAP and bool(fresh)
            notice_due = bool(raw_notices)
            now_due = bool(now_line) and (now_line != (last or {}).get('now_line', '') or self.now() - (last or {}).get('now_at', 0) >= NOW_EVERY)
            if not fresh_due and not notice_due and not now_due and not recaps and not imp_changed:
                return ''
            notices = [line for _ts, line in raw_notices] if notice_due else []
            out = render_fresh(fresh if fresh_due else [], now_line, recaps, now_at=self._now_at(), notices=notices, impression=impression if imp_changed else '')
            entry = {**(last or {'at': 0, 'text': '', 'asks': ''}), 'recap_at': recap_at}
            if fresh_due:
                entry['fresh_at'] = self.now()
            if notice_due:
                entry['notice_at'] = max([ts for ts, _ in raw_notices] + [float((last or {}).get('notice_at') or 0)])
            if now_line:
                entry.update(now_line=now_line, now_at=self.now())
            if imp_changed:
                entry['impression'] = impression
            self.sent[key] = entry
            return out
        text = render_block(await self._bonds(), now_line=now_line, mind=self.journal.decision_lines(1), asks=asks, at=self.now(), now_at=self._now_at(), ghost=self._ghost(), impression=impression)
        # 0.3.3 / 0.4.24：隔了一阵回来，概况后面把上次放过之后自己做的事与系统通知分两段附上
        since = max((last or {}).get('at', 0), (last or {}).get('fresh_at', 0)) or self.now() - 6 * 3600
        notice_since = max((last or {}).get('at', 0), (last or {}).get('notice_at', 0)) or self.now() - 6 * 3600
        fresh = [f'- {_str(x, LINE_MAX)}' for x in self.journal.fresh(since)]
        raw_notices = self.journal.sys_notices_raw(notice_since) if hasattr(self.journal, 'sys_notices_raw') else []
        notices = [f'- {_str(line, LINE_MAX)}' for _ts, line in raw_notices]
        next_notice_at = max([ts for ts, _ in raw_notices] + [float((last or {}).get('notice_at') or 0)])
        told = recap_lines(recaps)
        if fresh or told or notices:
            parts = [text or HEAD]
            if fresh:
                parts += ['你刚才在小镇（你自己做的）：', *fresh]
            if told:
                parts += told
            if fresh or told:
                parts.append(FRESH_CLOSE)
            if notices:
                parts += ['镇上通知（系统发的，可不提）：', *notices, SYS_NOTICE_CLOSE]
            text = '\n'.join(parts)
        if not text:
            return ''
        if last and ((last.get('text') == text and self.now() - last['at'] < RESEND_AFTER) or self.now() - last['at'] < MIN_GAP):
            if not recaps and not raw_notices and not imp_changed:
                return ''
            entry = {**last, 'recap_at': recap_at}
            if raw_notices:
                entry['notice_at'] = next_notice_at
            if imp_changed:
                entry['impression'] = impression
            self.sent[key] = entry     # 整段刚放过：只补印象索引 / 经过 / 新系统通知
            return render_fresh([], '', recaps, notices=[line for _ts, line in raw_notices], impression=impression if imp_changed else '')
        self.sent[key] = {'at': self.now(), 'fresh_at': self.now(), 'notice_at': max(self.now(), next_notice_at), 'text': text, 'asks': asks_key, 'recap_at': recap_at, **({'now_line': now_line, 'now_at': self.now()} if now_line else {}), **({'impression': impression} if impression else {})}
        return text
