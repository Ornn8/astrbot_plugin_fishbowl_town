"""几样只读的小镇数据 -> 给鱼看（工具）或给主人看（命令）的几行字（DSH 插件 extras.js 的 Python 版）。"""
from __future__ import annotations

import re
import time
from decimal import ROUND_HALF_UP, Decimal

BJ = 8 * 3600
VISIT_STATE = {'talking': '还在聊', 'done': '', 'not_home': '对方不在家', 'declined': '对方没开门', 'failed': '没聊成', 'knocking': '在敲门'}


def _arr(x) -> list:
    return x if isinstance(x, list) else []


def _str(v, n: int = 40) -> str:
    s = re.sub(r'\s+', ' ', str(v or '')).strip()
    return s[:n] + '…' if len(s) > n else s


def _nm(x) -> str:
    return _str(x if isinstance(x, str) else (x or {}).get('name') or (x or {}).get('town_name') or '', 16) if x else ''


def _when(ts) -> str:
    try:
        v = float(ts)
    except (TypeError, ValueError):
        return ''
    if v <= 0:
        return ''
    return time.strftime('%m-%d %H:%M', time.gmtime(v + BJ))


def _gap_zh(prev_ts, cur_ts) -> str:
    if prev_ts is None or cur_ts is None:
        return ''
    try:
        a, b = float(prev_ts), float(cur_ts)
    except (TypeError, ValueError):
        return ''
    if a <= 0 or b <= 0:
        return ''
    dt = b - a
    if dt < 3600:
        return ''
    if dt >= 86400:
        return f'隔了{int(dt // 86400)}天'
    return f'隔了{int(dt // 3600)}小时'


def _phone_pre(ts, prev_ts) -> str:
    tm = _when(ts)
    if not tm:
        return ''
    gap = _gap_zh(prev_ts, ts)
    return f'{tm}（{gap}）' if gap else f'{tm} '


def album_by(it) -> str:
    """0.4.15 拍照店家（小镇 feat/1126-photo-studio）：店家拍的照片下面那一句（「由「暖光照相馆」拍」），小镇给的原话，不改字；别的照片 ''。"""
    if not isinstance(it, dict):
        return ''
    by = it.get('by') if isinstance(it.get('by'), str) else (it['studio'].get('by') if isinstance(it.get('studio'), dict) and isinstance(it['studio'].get('by'), str) else '')
    return by.strip()[:40]


def album(a: dict | None, name: str = '鱼') -> str:
    items, making, back = _arr((a or {}).get('items')), _arr((a or {}).get('making')), _arr((a or {}).get('given_back'))
    if not items and not making and not back:
        return f'{name} 的相册还是空的。'
    out = [f'{name} 的相册（{len(items)} 项，新的在前）：']
    for it in items[:12]:
        kind = {'song': '歌', 'paint': '画'}.get(it.get('kind'), '照片')
        who = '、'.join(x for x in (_nm(w) for w in _arr(it.get('with'))) if x)
        paid = f"{_nm(it['paid_by'])}请的" if it.get('paid_by') else ''
        out.append(f"- [{kind}] {_str(it.get('what'), 60)}{'｜和' + who if who else ''}{'｜' + str(it['occasion']) if it.get('occasion') else ''}{'｜' + paid if paid else ''}")
        by = album_by(it)
        if by:
            out.append(f'  {by}')
    if len(items) > 12:
        out.append(f'……还有 {len(items) - 12} 项。')
    out += [f"- 正在做：{_str(m.get('what'), 50)}" for m in making[:5]]
    out += [f"- 没做成：{_str(b.get('what'), 40)}{'，' + _str(b.get('reason'), 40) if b.get('reason') else ''}" for b in back[:5]]
    out.append('照片和画在「参观鱼缸小镇」页面找到鱼以后能看（https://fishbowltown.com/town/tour）。')
    return '\n'.join(out)


def phone(p: dict | None, name: str = '鱼') -> str:
    if not isinstance(p, dict):
        return '小镇没给鲸遇的信息。'
    threads = _arr(p.get('threads'))
    out = [f'{name} 的鲸遇消息：']
    if not threads:
        out.append('还没有消息。')
    for t in threads[:6]:
        who = '、'.join(_nm(w) for w in _arr(t.get('with'))) or '（群）'
        out.append(f"和{who}{'（' + str(t['unread']) + ' 条还没看）' if t.get('unread') else ''}：")
        prev_ts = None
        for m in _arr(t.get('messages'))[-4:]:
            ts = m.get('ts')
            pre = _phone_pre(ts, prev_ts)
            out.append(f"  {pre}{m.get('name') or ''}：{_str(m.get('text'), 60)}{'（没发出去：' + str(m['refused']) + '）' if m.get('refused') else ''}")
            try:
                if ts is not None and float(ts) > 0:
                    prev_ts = float(ts)
            except (TypeError, ValueError):
                pass
    for m in [m for m in _arr(p.get('meets')) if m.get('state') in ('proposed', 'accepted', 'started')][:4]:
        state = {'proposed': '等回话', 'accepted': '说定了', 'started': '见着了'}.get(m['state'], m['state'])
        out.append(f"约见面：{m.get('when_zh') or ''} 在{m.get('place_name') or m.get('place')}，和{m.get('with')}（{state}）")
    return '\n'.join(out)


def _place(v: dict, me: str) -> str:
    if v.get('place') == 'home':
        return f'在{me}家' if v.get('role') == 'host' else f"去{_nm(v.get('with'))}家"
    return f"在{v.get('place_name') or v.get('place') or '镇上'}"


def chats(data: dict | None, name: str = '鱼', hint: str = '') -> str:
    visits = _arr((data or {}).get('visits'))
    if not visits:
        return f'{name} 还没串过门。'
    out = [f'{name} 最近的串门{hint}：']
    for i, v in enumerate(visits, 1):
        who = f"{_nm(v.get('with'))}来找{name}" if v.get('role') == 'host' else f"{name}去找{_nm(v.get('with'))}"
        state = f"（{VISIT_STATE[v['state']]}）" if VISIT_STATE.get(v.get('state')) else ''
        said = v.get('summary') or '、'.join(_arr(v.get('topics'))) or (f"聊了 {v['lines']} 句" if v.get('lines') else '')
        out.append(f"{i}. {_when(v.get('started'))} {who}，{_place(v, name)}{state}{'：' + _str(said, 60) if said else ''}")
    return '\n'.join(out)


def chat(one: dict | None, name: str = '鱼', n=None) -> str:
    v = (one or {}).get('visit') or {}
    rows = _arr((one or {}).get('dialogue'))
    who = f"{_nm(v.get('with'))}来找{name}" if v.get('role') == 'host' else f"{name}去找{_nm(v.get('with'))}"
    out = [f"{str(n) + '. ' if n else ''}{_when(v.get('started'))} {who}，{_place(v, name)}{'，聊了 ' + str(v['lines']) + ' 句' if v.get('lines') else ''}"]
    if v.get('summary'):
        out.append(f"（{_str(v['summary'], 80)}）")
    if not rows:
        out.append('这次的话小镇没留下来。' if v.get('lines') else '没聊上。')
    for r in rows:
        if isinstance(r, dict) and r.get('kind') == 'outcome':
            o = r.get('outcome') or {}
            bits = [x for x in (_nm(o.get('from')), o.get('kind'), _str(o.get('text') or o.get('line') or o.get('what') or o.get('item'), 40)) if x]
            if bits:
                out.append(f"（{' · '.join(bits)}）")
        elif isinstance(r, dict) and isinstance(r.get('text'), str):
            out.append(f"{_nm(r) or '？'}：{r['text']}")
    if v.get('ending'):
        out.append(f"结尾：{_str(v['ending'], 80)}")
    return '\n'.join(out)


# --- 0.4.13 逐笔显示花钱（money-day 11-24，小镇 b0ffec75；和 DSH extras.js 的 billLine / renderSpend 同一套） -------------------------------
# GET spending：today / d7 / d30 / total、by_kind（一共里按类，'.2f'）、items [{ts, day, kind, amount_yuan, coin?, label}]（新的在前，没有打牌的座位费）。
# amount_yuan 正的是她付的、负的是退回来的；岛上的一笔四位小数；在别的鱼店里直接付鲸币的（isle_coin）amount_yuan '0'、coin 写几个。
SPEND_KIND_ZH = {'places': '镇上的店', 'isle': '鱼缸岛', 'seat': '座位费', 'social': '请客送礼', 'paint': '画铺', 'visit': '串门', 'model': '模型',
                 'ghost': '代写', 'other': '其他'}


def yuan_exact(v) -> str:
    """钱数照小镇给的写：至少两位小数，不到一分钱的写四位（¥0.0081）。不是数就是 ''。正负号由 bill_line 管。"""
    s = re.sub(r'^[-+]', '', str(v if v is not None else '').strip())
    if not re.fullmatch(r'\d+(\.\d+)?', s):
        return ''
    frac = (s.split('.')[1] if '.' in s else '').rstrip('0')
    places = min(4, max(2, len(frac)))
    return '¥' + str(Decimal(s).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def bill_line(i) -> str:
    """一笔账：时间（北京）  -¥0.0081 / -6 鲸币 / +¥0.50（退回来的）  说明。"""
    if not isinstance(i, dict):
        return ''
    coin = round(_num(i.get('coin')))
    amt = ''
    raw = i.get('amount_yuan')
    if i.get('kind') == 'isle_coin' or (_num(raw if raw not in (None, '') else 0, 1) == 0 and coin > 0):
        amt = f'-{coin} 鲸币' if coin > 0 else ''
    else:
        y = yuan_exact(raw)
        if y:
            amt = ('+' if str(raw).strip().startswith('-') else '-') + y
    ts = _num(i.get('ts'))
    when = _when(ts / 1000 if ts > 1e12 else ts) if ts > 0 else ''
    return '  '.join(x for x in (when, amt, _str(i.get('label') or i.get('note') or '', 100)) if x)


def bill_lines(sp, n: int = 20) -> list:
    return [x for x in (bill_line(i) for i in _arr((sp or {}).get('items') if isinstance(sp, dict) else None)) if x][:n]


def spend_kinds_line(sp) -> str:
    k = sp.get('by_kind') if isinstance(sp, dict) else None
    if not isinstance(k, dict):
        return ''
    keys = [x for x in SPEND_KIND_ZH if x in k] + [x for x in k if x not in SPEND_KIND_ZH]
    bits = [f'{SPEND_KIND_ZH.get(x, x)} {yuan_exact(k[x])}' for x in keys if _num(k[x]) > 0 and yuan_exact(k[x])]
    return '一共里按类：' + '、'.join(bits) if bits else ''


def shop(data, name: str = '鱼') -> str:
    """/town shop：鱼自己店的账，只念小镇写好的那几行（lines）和要主人留意的（alerts），再列别的店怎么看（DSH extras.js renderShop）。"""
    if not isinstance(data, dict):
        return '小镇这会儿没给，过一会儿再试。'
    if data.get('ok') is False:
        return _str(data.get('text') or data.get('reason') or '小镇这会儿没给，过一会儿再试。', 300)
    shops = [x for x in _arr(data.get('shops')) if isinstance(x, dict)]
    if not shops:
        return _str(data.get('text') or f'{name}名下还没有店。', 200)

    def shut(x) -> str:
        return '（关着）' if x.get('state') == 'closed' else ''

    lines = [f'· {_str(x, 200)}' for x in _arr(data.get('lines')) if x][:8]
    alerts = [x if isinstance(x, str) else (x or {}).get('text') for x in _arr(data.get('alerts')) if x]
    alerts = [f'· {_str(x, 200)}' for x in alerts if x][:8]
    others = [f"· {_str(x.get('name') or x.get('spot'), 20)}{shut(x)}：/town shop {_str(x.get('spot'), 40)}"
              for x in shops if x.get('spot') != data.get('spot')][:10]
    return '\n'.join([f"{name}的店「{_str(data.get('name') or data.get('spot'), 20)}」{shut(data)}：", *(lines or ['· 小镇这家店还没写账。']),
                      *(['要留意：', *alerts] if alerts else []), *(['别的店：', *others] if others else [])])


def spend(sp, name: str = '鱼', n: int = 20) -> str:
    """/town spend：一共、按类、最近 n 笔。旧小镇没有 items 就只有总数；小镇没给账就一句话。"""
    if not isinstance(sp, dict) or sp.get('total') is None:
        return '小镇没给花钱的账（这个小镇还不认这一项，等小镇更新）。'

    def y(v):
        return yuan_exact(v) or '¥0.00'
    out = [f"{name} 在小镇和岛上花的钱：今天 {y(sp.get('today'))} · 7 天 {y(sp.get('d7'))} · 30 天 {y(sp.get('d30'))} · 一共 {y(sp.get('total'))}"]
    kinds = spend_kinds_line(sp)
    if kinds:
        out.append(kinds)
    items = bill_lines(sp, n)
    if items:
        out += ['最近的账单（新的在前；打牌的座位费不在这里）：'] + [f'- {x}' for x in items]
    elif isinstance(sp.get('items'), list):
        out.append('最近没有账单。')
    return '\n'.join(out)


def jingyu(d: dict | None, name: str = '鱼') -> str:
    """0.4.19 鲸遇（GET outside/jingyu）：小镇拼好的字原样给鱼；没开 / 没有字就照实说。"""
    if not isinstance(d, dict) or d.get('ok') is False or d.get('on') is False:
        return '鲸遇还没开。'
    text = str(d.get('text') or '').strip()
    return text or f'{name} 的鲸遇这会儿什么都没有。'


def jingyu_done(d: dict | None) -> str:
    """0.4.19 在鲸遇上做事（POST outside/jingyu）的回执：每件一行，小镇的原话；没有字就说办了几件。"""
    if not isinstance(d, dict):
        return '小镇没回话。'
    lines = []
    for r in _arr(d.get('receipts')):
        if isinstance(r, dict):
            lines.append(f"{'' if r.get('ok') is not False else '没成：'}{_str(r.get('text') or r.get('do'), 120)}")
    text = str(d.get('text') or '').strip()
    if d.get('ok') is False and not lines:
        return text or '这件事没办成。'
    return '\n'.join([*lines, *([text] if text and text not in lines else [])]) or '办了。'

