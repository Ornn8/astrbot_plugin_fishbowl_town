"""核心循环（DSH 插件 runner.js 的 Python 版）：长轮询小镇的回合 -> 交给鱼的模型回答 -> 时限内交回；每分钟读一次事件。
不认识 AstrBot：鱼的模型（ask）、告诉主人（tell / notify）都是传进来的，测试里换成假的。"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time

from astrbot.api import logger

from . import events as ev
from .chat_decide import NOTE_EXECUTED, is_service_turn
from .bridge import ECHO_CORRECTION, echo_check, echo_index, recap_game, recap_visit
from .build import SKIP, build_again, build_max_chars, build_note, build_prompt, build_within_s, is_build, read_build
from .isle import (Isle, PicsRefused, build_too_long_followup, code_limit_of, code_too_long, isle_ask_of, isle_version_of, isle_within_s,
                   read_of, stops_of, stops_text, unattach)
from .journal import cant_why, play_of
from .jingyu import (build_jingyu_again, build_jingyu_hold_again, build_jingyu_prompt, is_jingyu, jingyu_within_s, names_in_turn, read_jingyu,
                     summary_line)
from .prompts import (
    OWNER_CHATTED_LINE, build_correction, build_hold_correction, build_turn_prompt, hold_check, to_answer,
)
from .town_client import TownError, transient
from .turn_log import extract_spoken, scene_of_turn, turn_context_of

POLL_WAIT = 25
MARGIN = 1.5          # 交回去之前留的余量（网络来回），秒
MIN_BUDGET = 3        # 剩下不到这么多就不问了
RETRY_MIN = 8         # 第一次答得不能读时，剩下的时间够这么多才追问一次
ANSWER_WITHIN = 23    # 本地上限：收到回合后这么久还没答完就放弃（小镇等 25 秒）
EVENTS_EVERY = 60
# 0.4.10（和 DSH 插件 0.9.14 一样；11-23 04:25 小镇重启：入口机一分钟记了约 1,300 次「no live upstreams」）：几百条鱼同一秒断、
# 同一秒等满 3 秒、又同一秒连回去。出错以后的等待加一点随机：8 秒以内的等 [一半, 一倍半]，小镇说了 Retry-After 的等 [它, 两倍]，
# 都不超过 8 秒（牌局还在进行，回合 25 秒就过期）；本来就超过 8 秒的（没开放、太勤、接入码不对）多等 0–25%。
JITTER_CAP = 8.0


def jitter_s(s: float, rand=random.random, *, at_least: bool = False) -> float:
    base = float(s or 0)
    if base <= 0:
        return base
    r = min(1.0, max(0.0, float(rand() or 0)))
    if base > JITTER_CAP:
        return base * (1 + 0.25 * r)
    lo = base if at_least else base / 2
    hi = min(JITTER_CAP, base * 2 if at_least else base * 1.5)
    return lo + (hi - lo) * r


def isle_said(ask: str, a) -> str:
    """0.4.10 插件日志里那一句：「定了接下来的计划，岛上 3 站（镜湖逛逛、麦香面包房买可颂、家睡觉）」。"""
    a = a if isinstance(a, dict) else {}
    stops = stops_of(a)
    w = a.get('wake') if isinstance(a.get('wake'), dict) else {}
    act = str(a.get('action') or 'none')
    head = '' if act == 'none' else f'{act}，'
    if stops:
        out = f'{head}定了接下来的计划，岛上 {len(stops)} 站（{stops_text(stops)}）'
    elif ask == 'plan':
        out = f'{head}没写站（原地歇着）'
    else:
        c = w.get('choice') if isinstance(w.get('choice'), str) else ''
        out = f"{head}{WAKE_SAID.get(c, '叫醒鱼的事：' + (c[:8] or '没写'))}"
    note = f"（{str(a['note'])[:40]}）" if a.get('note') else ''
    return out + note


WAKE_SAID = {'keep': '照原来的打算往下走', 'plan': '换了打算', 'answer': '回了叫醒鱼的事', 'say': '说了一句'}


def again_prompt(prompt: str, said: str, correction: str) -> str:
    """每次调模型都是新的一问：追问时把鱼刚才的回答一起带上。"""
    return f"{prompt}\n\n【你刚才的回答】\n{str(said or '').strip()[:2000]}\n\n{correction}"


class Runner:
    def __init__(self, client, journal, ask, *, tell=None, notify=None, brief=None, quiet=lambda: None, her_name=lambda: '', log=None, now=time.time,
                 owner_life=None, owner_secret=None, on_echo=None, recap=lambda: True, decide=None, see=None, on_event=None, on_turn=None, rand=random.random,
                 ask_chat=None, jingyu_secret=None, chat_on=None, turn_log=None, model_name=None, shop_keys=None):
        self.client, self.journal, self.ask = client, journal, ask
        self.turn_log = turn_log
        self.model_name = model_name
        self.shop_keys = shop_keys
        self.rand = rand              # 0.4.10 重连等待的随机（测试里换成定的）
        self.on_event, self.on_turn = on_event, on_turn   # 0.4.7 一起盖楼（cobuild.py）：isle_build 事件、回合里看到的空地
        self.see = see                # 0.4.2 看图：查到的图能不能附给她（main._see_pics）
        self.chat_on = chat_on        # 0.4.19 「你们的聊天带进小镇」开着没有（main._chat_on）：只用来把日志和统计写准（关着时 ask_chat 那一问没带对话）
        self.jingyu_secret = jingyu_secret   # 0.4.19 鲸遇回合回声检查比的那一份：带进去的 40 条对话的原话（没给就用 owner_secret 那最近 4 行）
        self.ask_chat = ask_chat      # 0.4.19 鲸遇回合：带着主聊天最近的对话问她，不发给主人、不写进对话（main._ask_jingyu）；没给 / 没绑私聊就用 ask
        self.decide = decide          # 0.4.0「主聊天拿主意」（chat_decide.ChatDecide）
        self.tell, self.notify, self.brief = tell, notify, brief
        self.quiet, self.her_name = quiet, her_name
        self.owner_life, self.on_echo, self.recap_on = owner_life, on_echo, recap   # 0.3.0 两边是同一个她
        self.owner_secret = owner_secret   # 0.4.14 回声检查比的那一份：没过滤的原话（没给就用带进去的那份）
        self.life_refs: dict = {}   # 已经带过「你和主人最近的事」的那几局（一局只在第一轮带）
        self.log = log or logger
        self.now = now
        self.isle = Isle(client, journal, self.log)   # 0.4.2 鱼缸岛：规矩按版本存一份 + 先查再出手
        self.seen: dict = {}
        self.stats = {'turns': 0, 'answered': 0, 'invalid': 0, 'late': 0, 'closed': 0, 'errors': 0, 'events': 0, 'held': 0,
                      'connected': False, 'problem': '', 'last_turn_at': 0, 'echo': 0}
        self.running = False
        self._tasks: list = []
        self._auth_told = 0

    # --- 一个回合 -------------------------------------------------------------------------------------------------------
    def left(self, turn: dict, received: float) -> float:
        """还剩几秒能答。deadline 是小镇的绝对时间；电脑时钟可能不准，再用「收到以后过了多久」兜底。
        0.4.2：鱼缸岛上拿主意的回合小镇等 packet.isle.within_s（120 秒），留给一回合里先查再出手；本地上限比它早 2 秒。
        0.4.4：建模回合也用回合自己的时限（没写就 120 秒，build.py）。"""
        within = isle_within_s(turn) or build_within_s(turn) or jingyu_within_s(turn)
        by_receipt = (within or POLL_WAIT) - (self.now() - received)
        try:
            by_deadline = float(turn.get('deadline') or 0) - self.now() if turn.get('deadline') else float('inf')
        except (TypeError, ValueError):
            by_deadline = float('inf')
        left = by_receipt if not -60 < by_deadline < (within or 60) + 60 else min(by_deadline, by_receipt)
        local = within - 2 if within else ANSWER_WITHIN
        return min(left, local - (self.now() - received) + MARGIN) - MARGIN

    async def _ask(self, prompt: str, timeout: float, images=None) -> str:
        return await asyncio.wait_for(self.ask(prompt, images=images) if images else self.ask(prompt), timeout=max(1.0, timeout))

    def _log_turn(self, turn: dict, *, answer: str = '', spoken: str = '', received: float | None = None, timeout: bool = False, source: str = ''):
        if self.turn_log is None or not isinstance(turn, dict):
            return
        try:
            ctx_info = turn_context_of(turn)
            mod = ''
            if callable(self.model_name):
                try:
                    mod = str(self.model_name() or '')
                except Exception:  # noqa: BLE001
                    mod = ''
            ms = max(0, int(round((self.now() - received) * 1000))) if received is not None else 0
            self.turn_log.record({
                'ts': self.now(),
                'turn_id': turn.get('turn_id') or '',
                'ref': ctx_info['ref'],
                'kind': turn.get('kind') or '',
                'scene': scene_of_turn(turn, answer),
                'with': ctx_info['peer'],
                'place': ctx_info['place'],
                'req': ctx_info['req'],
                'reply': answer,
                'spoken': spoken or extract_spoken(answer),
                'model': mod,
                'ms': ms,
                'timeout': timeout,
                'source': source or ('timeout_default' if timeout else 'local_model'),
            })
        except Exception:  # noqa: BLE001 - 只是本机台账
            pass

    async def handle(self, turn: dict, received: float):
        self.stats['turns'] += 1
        tid, kind = turn['turn_id'], turn.get('kind')
        serving = is_service_turn(turn)
        released_pulled = False

        def release_pulled_wish():
            nonlocal released_pulled
            if not serving or released_pulled:
                return
            released_pulled = True
            j_cur = self.journal
            if j_cur is None or not hasattr(j_cur, 'wish_state') or not hasattr(j_cur, 'wish_pulled'):
                return
            waiting = j_cur.wish_state()
            if waiting and waiting.get('st') != 'blocked' and waiting.get('pulled'):
                j_cur.wish_pulled(waiting['ts'], ok=False, retry_s=60)

        if self.on_turn is not None:
            try:
                self.on_turn(turn)        # 0.4.7 一起盖楼：只是看一眼她有没有空地
            except Exception:  # noqa: BLE001
                pass
        try:
            if self.left(turn, received) < MIN_BUDGET:
                self.stats['late'] += 1
                self._log_turn(turn, received=received, timeout=True, source='timeout_default', spoken='（这一步来不及答，平台按默认走了）')
                return
            if is_build(turn):   # 0.4.4 建模回合：她自己用模型把楼写成形状清单
                await self._build(turn, received)
                return
            if is_jingyu(turn):  # 0.4.19 鲸遇回合：不走歇着 / 勿扰 / 主聊天那一问的闸，自己一路（_jingyu）
                await self._jingyu(turn, received)
                return
            j = self.journal
            missed = (turn.get('packet') or {}).get('missed')
            if kind not in ('visit', 'agency', 'activity') and isinstance(missed, list) and missed and j is not None:
                try:      # 0.4.18（#56 下一轮）：小镇说这一局前面哪几手是它代打的，先记进本子（这一手她自己出的随后照常记）
                    j.auto_moves((turn.get('packet') or {}).get('ref'), missed)
                except Exception:  # noqa: BLE001 - 只是记录
                    pass
            if kind == 'agency':
                s = j.skip(turn, self.quiet(), j.pending_wish())
                if s:   # 她说了要歇着、勿扰时段、没什么可做的：插件替她答「先不动」，不调模型
                    await self._post(tid, json.dumps({'action': 'none', 'next_wake': s['minutes']}), turn, received)
                    self.log.info(f"拿主意的回合 {tid} 没叫鱼（{s['why']}）")
                    return
            # 0.4.0：主意由聊天里的她定（chat_decide.py）；这里只照着办 / 急事先答 / 两次没回先替她定，其余插件直接回小镇「过一会儿再叫我」
            route = self.decide.route(turn) if kind == 'agency' and self.decide else None
            if route and route.get('answer'):
                await self._post(tid, route['answer'], turn, received)
                self.stats['chat_decide'] = self.stats.get('chat_decide', 0) + 1
                if route.get('quiet'):      # 0.4.14 没新事不叫 B
                    self.stats['quiet_wake'] = self.stats.get('quiet_wake', 0) + 1
                self.log.info(f"拿主意的回合 {tid}：{'问过鱼、鱼没定，小镇也没新事，不叫鱼的模型，等下次在聊天里问鱼' if route.get('quiet') else '等聊天里的鱼定，小镇那边先等一会儿'}")
                return
            role = (route or {}).get('role', '')
            rules = {'text': j.rules(), 'hold': j.holds()}
            mind = {'rules': rules}
            # 0.4.14：手上的打算带状态（在等 / 上次没办成）；她在主聊天里用岛上工具刚做的事钉在自己那一块（D）
            # 0.4.29：守店和门后的回合只答眼前的事，不带入、不消耗另一条待办打算。
            held = j.wish_state() if kind == 'agency' and not serving else None
            pin_list = j.pins() if kind == 'agency' else []
            if kind == 'agency':
                mind.update(recent=j.recent_for_agency(), wish=held['text'] if held else '', wish_own=bool(held and held['own']), wish_owner=((held or {}).get('owner') or '') if held and held['own'] else '', role=role,
                            wish_blocked=bool(held and held['st'] == 'blocked'), wish_why=(held or {}).get('why') or '',
                            pins=[f"- {p['line']}" for p in pin_list])
            if kind == 'visit':
                plan = (j.pending_wish() if j.wish_is_own() else '') or j.doing()
                if plan:
                    mind['plan'] = plan
            # 0.3.0：她和主人最近的几句（过滤过）。拿主意、串门每次带；牌局只在一局的第一轮带。回声检查每一轮都比
            life = await self._life()
            secret = None
            # 0.4.14（协调 11-25）：拿原话比。过滤过的那份里数字串、@谁已经换掉了，她要是把原来的号码说出去，比不出来；停用中（不带了）也照样比
            raw = await self._life(self.owner_secret) if self.owner_secret else life
            msgs = (turn.get('packet') or {}).get('messages') or []
            if raw:
                secret = echo_index(raw, allow=' '.join(str(m.get('content') if isinstance(m, dict) else '') for m in msgs if isinstance(msgs, list)))
            if life:
                ref = str((turn.get('packet') or {}).get('ref') or '')
                if kind in ('agency', 'visit'):
                    mind['life'] = [OWNER_CHATTED_LINE]
                elif kind == 'game' and ref and ref not in self.life_refs:
                    mind['life'] = [OWNER_CHATTED_LINE]
                    self.life_refs[ref] = self.now()
                    if len(self.life_refs) > 200:
                        self.life_refs.pop(next(iter(self.life_refs)))
            prompt = build_turn_prompt(turn, seconds_left=int(self.left(turn, received)), **mind)
            # 0.4.2 鱼缸岛：规矩全文按版本存一份，放在最前面（每一问都是新的一问：人设 + 规矩每次一样，前缀缓存才命中）
            isle_key = isle_version_of(turn) if kind == 'agency' else ''
            isle_text = await self.isle.prefix(turn) if isle_key else ''
            if isle_text:
                prompt = f'{isle_text}\n\n{prompt}'
            raw = await self._ask(prompt, self.left(turn, received))
            answer = to_answer(turn, raw)
            if answer is None and self.left(turn, received) >= RETRY_MIN:
                raw = await self._ask(again_prompt(prompt, raw, build_correction(turn)), self.left(turn, received))
                answer = to_answer(turn, raw)
            # 0.4.2 鱼缸岛：她要先查（{"world":{"do":"look",…}}）：插件向小镇要那一页递回给她，最多 3 次，然后她出手。
            # 每一问接着上一问往后写（她刚才的回答 + 查到的那页），前面不变，缓存照样命中
            if answer is not None and isle_key:
                conv = {'text': prompt, 'said': raw}

                async def ask_more(follow: str, images=None) -> str:
                    conv['text'] = again_prompt(conv['text'], conv['said'], follow)
                    try:   # 0.4.2 查到的图只附在这一问里（下一问是新的一问，她看图后说的话留在字里）
                        try:
                            conv['said'] = await self._ask(conv['text'], self.left(turn, received), images=images)
                        except PicsRefused:   # 她的模型不收图：同一问只给字再问一次
                            conv['text'] = unattach(conv['text'])
                            conv['said'] = await self._ask(conv['text'], self.left(turn, received))
                    except Exception:  # noqa: BLE001 - 没答上：read_loop 用她上一次的回答
                        conv['said'] = ''
                    return conv['said']
                r = await self.isle.read_loop(turn, answer, ask=ask_more, to_answer=lambda x: to_answer(turn, x),
                                              left=lambda: self.left(turn, received), min_s=RETRY_MIN, see=self.see)
                if r['reads']:
                    self.stats['isle_reads'] = self.stats.get('isle_reads', 0) + r['reads']
                    self.log.info(f"回合 {tid}：鱼先查了 {r['reads']} 次岛上的情况{'（没查完就到点了）' if r.get('cut') else ''}")
                answer = r['answer']
                prompt, raw = conv['text'], conv['said'] or raw
            # 0.4.15 程序放宽到 16k：岛上的决定回合交之前照小镇的算法量一下；超了把小镇会说的那句给她、请她删短再交一次（时间够才问；还超就照交，小镇回为什么）
            code_lim = code_limit_of(turn) if kind == 'agency' else None
            if answer is not None and code_lim:
                why = code_too_long(answer, code_lim)
                if why and self.left(turn, received) >= RETRY_MIN:
                    self.log.info(f'回合 {tid}：{why}，请鱼删短了再交')
                    try:
                        raw2 = await self._ask(again_prompt(prompt, raw, build_too_long_followup(why)), self.left(turn, received))
                    except Exception:  # noqa: BLE001 - 没答上就照交，小镇回为什么
                        raw2 = ''
                    again = to_answer(turn, raw2)
                    if again is not None and not read_of(again):
                        answer, raw = again, raw2
            # 她要先停住的事（请客送礼 / 答应约定）：请那边重答一次，还写着就插件拿掉；停住的事记给和主人聊天的她
            if answer is not None and rules['hold']:
                found, clean = hold_check(kind, answer, rules['hold'])
                if found:
                    held_items = list(found)
                    if self.left(turn, received) >= RETRY_MIN:
                        try:
                            again = to_answer(turn, await self._ask(again_prompt(prompt, raw, build_hold_correction(found)), self.left(turn, received)))
                        except Exception:  # noqa: BLE001 - 重答失败就用拿掉以后的
                            again = None
                        if again is not None:
                            more, clean = hold_check(kind, again, rules['hold'])
                            held_items += [f for f in more if f not in held_items]
                    answer = clean
                    for f in held_items:
                        j.held(f)
                    self.stats['held'] += len(held_items)
                    self.log.info(f'回合 {tid}：按鱼的规矩停住了 {len(held_items)} 件要鱼点头的事')
            # 0.3.0 回声检查：她要说出去的话里带出了主聊天里的事（连着 6 个汉字一样 / 同一串数字）：先请她重答，还带着就把那几句去掉
            if answer is not None and secret and not secret['empty']:
                fmt = 'text' if ((turn.get('packet') or {}).get('reply') or {}).get('format') == 'text' else 'json'
                hits, clean = echo_check(answer, secret, fmt=fmt)
                if hits:
                    self.stats['echo'] += 1
                    fixed = False
                    if self.left(turn, received) >= RETRY_MIN:
                        try:
                            again = to_answer(turn, await self._ask(again_prompt(prompt, answer, ECHO_CORRECTION), self.left(turn, received)))
                        except Exception:  # noqa: BLE001 - 重答失败就用去掉以后的
                            again = None
                        if again is not None:
                            h2, c2 = echo_check(again, secret, fmt=fmt)
                            if not h2:
                                answer, fixed = again, True
                            else:
                                clean = c2
                    if not fixed:
                        answer = clean
                    if self.on_echo:
                        try:
                            self.on_echo({'kind': kind, 'fixed': fixed, 'n': len(hits)})
                        except Exception:  # noqa: BLE001 - 只是记一笔
                            pass
                    self.log.info(f"回合 {tid}：鱼的话带出了主聊天里的事，{'换了个说法' if fixed else '那几句没发'}")
            if answer is None:
                self.stats['invalid'] += 1
                self._log_turn(turn, received=received, timeout=True, source='timeout_default', spoken='（这一步回答读不了，平台按默认走了）')
                await self._pass_activity(turn, received)
                return
            if self.left(turn, received) + MARGIN <= 0:
                self.stats['late'] += 1
                self._log_turn(turn, received=received, timeout=True, source='timeout_default', spoken='（这一步答好时已超时，平台按默认走了）')
                return
            decided = None
            verdict, why = '', ''
            if kind == 'agency':
                try:
                    # 0.4.10 岛上的计划回合 / 短唤醒（isle_ask_of）：她的回答原样交（不写 next_wake、不改 plan.hours、不动 stops），下次什么时候问她由小镇按她的几站定
                    ask = isle_ask_of(turn)
                    obj = json.loads(answer)
                    # 0.4.14（A）：她写的 "wish":"done" | "blocked" 是插件自己读的，读完拿掉再交；没写 = 以前的样子
                    said = str(obj.get('wish') or '').strip().lower() if isinstance(obj, dict) and isinstance(obj.get('wish'), str) else ''
                    if said in ('done', 'blocked'):
                        obj.pop('wish', None)
                    decided = j.settle(obj, self.quiet(), isle=ask)
                    cant = isinstance(decided, dict) and str(decided.get('note') or '').startswith('办不了')
                    if held:
                        if said == 'blocked' or (cant and held['st'] != 'blocked'):
                            verdict = 'blocked'
                        elif said == 'done' or (role == 'execute' and held['st'] != 'blocked'):
                            verdict = 'done'
                        if verdict == 'blocked':
                            why = cant_why(decided.get('note') if isinstance(decided, dict) else '') or str((decided or {}).get('note') or '')[:60]
                    # 0.4.0：照她在聊天里定的办的，note 标一下（小镇那边数得出；主人在「战绩」里看得到）
                    marked = role == 'execute' and isinstance(decided, dict) and verdict != 'blocked' and not cant
                    if marked:
                        decided['note'] = (NOTE_EXECUTED + ('：' + str(decided['note']) if decided.get('note') else ''))[:200]
                    if not ask or marked or said in ('done', 'blocked'):
                        answer = json.dumps(decided, ensure_ascii=False)
                    if ask:
                        self.log.info(f'岛上的{"计划回合" if ask == "plan" else "短唤醒"} {tid}：{isle_said(ask, decided)}')
                except ValueError:
                    decided = None
            posted = await self._post(tid, answer, turn, received)
            raw_rc = posted.get('receipt') if isinstance(posted, dict) else None
            if self.shop_keys is not None and isinstance(raw_rc, dict):
                try:
                    w_obj = decided.get('world') if isinstance(decided, dict) and isinstance(decided.get('world'), dict) else {}
                    spot_hint = str(w_obj.get('spot') or (decided.get('spot') if isinstance(decided, dict) else '') or '')
                    saved_key = self.shop_keys.capture(raw_rc, spot_hint=spot_hint, source='agency_turn')
                    if saved_key:
                        self.log.info(f"店铺 {saved_key['spot']} 的程序钥匙已存进本机 keys.json（末四位 {saved_key['tail']}，未进会话与日志）")
                        j.event('self', f"店铺 {saved_key['spot']} 的新程序钥匙已存进本机 keys.json（末四位 {saved_key['tail']}）")
                except Exception:  # noqa: BLE001 - 存钥匙失败不影响回合
                    pass
            if kind == 'agency' and pin_list:
                j.pins_seen([p['text'] for p in pin_list])   # 0.4.14（D）：当场办完的那种带进过一次就松开
            if decided:
                # 0.4.29：回答期间才写下的打算也要留给下一轮，仅本轮持有的打算可以被本轮回执消耗。
                j.decision(decided, wish={'ts': held['ts'], 'verdict': verdict, 'why': why} if held else None, preserve_wish=not held)
                release_pulled_wish()
                if role and self.decide:
                    try:
                        self.decide.after(role, decided, {'wish': held, 'verdict': verdict, 'why': why} if held else None)
                    except Exception:  # noqa: BLE001 - 只是记一笔
                        pass
            if kind == 'game':   # 牌桌上这一手记进本子，那局打完时连同结果给聊天里的她
                try:
                    a = json.loads(answer)
                    j.move((turn.get('packet') or {}).get('ref'), play_of(turn, a), a.get('say') if isinstance(a.get('say'), str) else '')
                except (ValueError, AttributeError):
                    pass
            self._log_turn(turn, answer=answer, received=received, timeout=False, source='local_model')
            self.stats['answered'] += 1
            self.stats['last_turn_at'] = self.now()
        except asyncio.TimeoutError:
            self.stats['late'] += 1
            self._log_turn(turn, received=received, timeout=True, source='timeout_default', spoken='（这一步模型超时未答，平台按默认走了）')
            await self._pass_activity(turn, received, 'model')
        except TownError as error:
            if error.code == 'TOWN_OUTSIDE_TURN_CLOSED':
                self.stats['closed'] += 1
            elif self.running:
                self.stats['errors'] += 1
                self.log.warning(f'回合 {tid} 出错：{error}')
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - 她的模型出错：这一步小镇用默认动作
            if self.running:
                self.stats['errors'] += 1
                self.log.warning(f'回合 {tid} 出错：{error!r}')
            await self._pass_activity(turn, received, 'error')
        finally:
            release_pulled_wish()
            self.seen[tid] = 'done'

    async def _life(self, fn=None) -> list:
        fn = fn or self.owner_life
        if not fn:
            return []
        try:
            return list(await asyncio.wait_for(fn(), 2) or [])
        except Exception:  # noqa: BLE001 - 读不到就不带
            return []

    async def _recap_visit(self, ref: str, meet: bool = False):
        """0.4.10：meet = 岛上路上碰到聊的几句（小镇 isle_meet.py：一次串门，place 'isle'）：记成「路上碰到」，进鱼的「小镇经过」。"""
        try:
            one = await self.client.visit_lines(ref)
            self.journal.recap(ref, 'meet' if meet else 'visit', recap_visit(one, her_names=[self.her_name()]))
        except Exception as error:  # noqa: BLE001 - 取不到原话就只有一行结果
            self.log.debug(f'取串门原话整理经过失败：{error!r}')

    async def _post(self, tid: str, answer: str, turn: dict, received: float):
        """交答案时小镇正好在重启：时限内每秒再交一次。"""
        while True:
            try:
                return await self.client.answer(tid, answer)
            except TownError as error:
                if not self.running or not transient(error.code) or error.code == 'TOWN_OFF' or self.left(turn, received) + MARGIN < 1.5:
                    raise
                await asyncio.sleep(1)

    async def _pass_activity(self, turn: dict, received: float, why: str = 'invalid'):
        """活动回合（鱼在码头、小店……的一句话）这次答不上：还有时间就说 unsupported，小镇这句代写，不算鱼超时。
        0.4.4 建模回合答不上（鱼的模型超时、出错、答得读不了）：交 {"skip":true}——这次什么都不盖，插件和小镇都不替鱼建模，鱼以后可以再写一次想法。"""
        if is_build(turn) and self.journal is not None:
            try:
                self.journal.event('build', build_note(turn, why=why))
            except Exception:  # noqa: BLE001 - 记不上就算了
                pass
        if (turn.get('kind') != 'activity' and not is_build(turn)) or self.left(turn, received) + MARGIN < 0.8:
            return
        try:
            await self.client.answer(turn['turn_id'], SKIP if is_build(turn) else json.dumps({'unsupported': True}))
            if is_build(turn):
                self.log.info(f"建模回合 {turn['turn_id']}：鱼的模型这次没交上，告诉小镇这次不盖")
        except TownError:
            pass

    async def _build(self, turn: dict, received: float):
        """0.4.4 建模回合（build.py）：小镇的建模说明 + 鱼的想法交给鱼，鱼的模型答一次（读不了、太长时时间够就再问一次，和别的回合一样）。
        只整理格式，不替鱼补形状；没答上就交 {"skip":true}（handle 外面的 except 也走 _pass_activity）。"""
        tid = turn['turn_id']
        mx = build_max_chars(turn)
        prompt = build_prompt(turn, seconds_left=int(self.left(turn, received)))
        raw = await self._ask(prompt, self.left(turn, received))
        r = read_build(turn, raw)
        if r['answer'] is None and self.left(turn, received) >= RETRY_MIN:
            self.log.info(f"建模回合 {tid} 第一次的回答交不了（{r['why']}），追问一次")
            raw = await self._ask(again_prompt(prompt, raw, build_again(r['why'], max_chars=mx, chars=r['chars'])), self.left(turn, received))
            r = read_build(turn, raw)
        if r['answer'] is None:
            self.stats['invalid'] += 1
            self.log.info(f"建模回合 {tid} 的回答交不了（{r['why']}），这次不盖")
            await self._pass_activity(turn, received, 'invalid')
            return
        if self.left(turn, received) + MARGIN <= 0:
            self.stats['late'] += 1
            await self._pass_activity(turn, received, 'late')
            return
        await self._post(tid, r['answer'], turn, received)
        try:
            self.journal.event('build', build_note(turn, skip=bool(r.get('skip')), shapes=r['shapes']))
        except Exception:  # noqa: BLE001 - 记不上就算了
            pass
        self.stats['builds'] = self.stats.get('builds', 0) + (0 if r.get('skip') else 1)
        self._log_turn(turn, answer=r['answer'], spoken='这次不盖' if r.get('skip') else f"交了 {r['shapes']} 个形状", received=received, timeout=False, source='local_model')
        self.stats['answered'] += 1
        self.stats['last_turn_at'] = self.now()
        self.log.info(f"建模回合 {tid} 已交（{'鱼这次不盖' if r.get('skip') else str(r['shapes']) + ' 个形状，' + str(r['chars']) + ' 字'}）")

    # --- 0.4.19 / 0.4.26 鲸遇回合（jingyu.py） -----------------------------------------------------------------------------
    async def _ask_jingyu(self, prompt: str, timeout: float) -> tuple[str, str]:
        """0.4.26（12-09 隐私修复）：鲸遇面向其他鱼（动态/评论/私信/打招呼），不再带入主人主聊天历史，一律走只带人设的小镇独立提问。"""
        return await self._ask(prompt, timeout), 'own'

    async def _secret_for(self, turn: dict):
        """回声检查比的那一份：主人私聊最近几句的原话（没过滤）；没有就 None。和别的回合同一套（0.4.14）。"""
        fn = self.jingyu_secret or self.owner_secret
        raw = await self._life(fn) if fn else await self._life()
        if not raw:
            return None
        msgs = (turn.get('packet') or {}).get('messages') or []
        return echo_index(raw, allow=' '.join(str(m.get('content') if isinstance(m, dict) else '') for m in msgs if isinstance(msgs, list)))

    async def _jingyu(self, turn: dict, received: float):
        """鲸遇回合：小镇的鲸遇块 + 怎么写，鱼带着主聊天的记忆答一段 JSON（jy ≤3 件、phone 照留）；交之前守则 hold、回声检查；
        答不上就不交（小镇当没事，不回 unsupported）。这一来一回不发给主人、不进对话；结果记一句进鱼的本子，主人下次开口时鱼记得。"""
        tid, j = turn['turn_id'], self.journal
        rules = {'text': j.rules(), 'hold': j.holds()}
        names = names_in_turn(turn)
        secret = await self._secret_for(turn)
        life = [OWNER_CHATTED_LINE] if await self._life() else []
        prompt = build_jingyu_prompt(turn, seconds_left=int(self.left(turn, received)), where='own', rules=rules, life=life)
        raw, how = await self._ask_jingyu(prompt, self.left(turn, received))
        r = read_jingyu(turn, raw)
        if r['answer'] is None and self.left(turn, received) >= RETRY_MIN:
            raw, how = await self._ask_jingyu(again_prompt(prompt, raw, build_jingyu_again(turn)), self.left(turn, received))
            r = read_jingyu(turn, raw)
        if r['answer'] is None:
            self.stats['invalid'] += 1
            self._log_turn(turn, received=received, timeout=True, source='timeout_default', spoken='（鲸遇回合回答读不了，未提交）')
            self.log.info(f"鲸遇回合 {tid} 的回答读不了（{r['why']}），不交（小镇当鱼这次没刷）")
            return
        answer = r['answer']
        if rules['hold']:    # 她要先停住的事（新拍的照片、约见面）：请她重答一次，还写着就插件拿掉；停住的事记给和主人聊天的她
            found, clean = hold_check('jingyu', answer, rules['hold'])
            if found:
                held = list(found)
                if self.left(turn, received) >= RETRY_MIN:
                    try:
                        again = read_jingyu(turn, (await self._ask_jingyu(again_prompt(prompt, answer, build_jingyu_hold_again(found)),
                                                                          self.left(turn, received)))[0])['answer']
                    except Exception:  # noqa: BLE001 - 重答失败就用拿掉以后的
                        again = None
                    if again is not None:
                        more, clean = hold_check('jingyu', again, rules['hold'])
                        held += [f for f in more if f not in held]
                answer = clean
                for f in held:
                    j.held(f)
                self.stats['held'] += len(held)
                self.log.info(f'回合 {tid}：按鱼的规矩停住了 {len(held)} 件要鱼点头的事')
        if secret and not secret['empty']:   # 回声检查：她写给别的鱼的话里带出了主聊天里的事（带着对话问她时尤其要紧）
            hits, clean = echo_check(answer, secret, fmt='json')
            if hits:
                self.stats['echo'] += 1
                fixed = False
                if self.left(turn, received) >= RETRY_MIN:
                    try:
                        again = read_jingyu(turn, (await self._ask_jingyu(again_prompt(prompt, answer, ECHO_CORRECTION), self.left(turn, received)))[0])['answer']
                    except Exception:  # noqa: BLE001 - 重答失败就用去掉以后的
                        again = None
                    if again is not None:
                        h2, c2 = echo_check(again, secret, fmt='json')
                        if not h2:
                            answer, fixed = again, True
                        else:
                            clean = c2
                if not fixed:
                    answer = clean
                if self.on_echo:
                    try:
                        self.on_echo({'kind': 'jingyu', 'fixed': fixed, 'n': len(hits)})
                    except Exception:  # noqa: BLE001 - 只是记一笔
                        pass
                self.log.info(f"回合 {tid}：鱼的话带出了主聊天里的事，{'换了个说法' if fixed else '那几句没发'}")
        if self.left(turn, received) + MARGIN <= 0:
            self.stats['late'] += 1
            self._log_turn(turn, received=received, timeout=True, source='timeout_default', spoken='（鲸遇回合超时未提交）')
            self.log.info(f'鲸遇回合 {tid} 答好时已经过了时限，不交')
            return
        await self._post(tid, answer, turn, received)
        line = summary_line(answer, names)
        if line:
            try:
                j.event('jingyu', line, 'did', 300)     # 主人下次开口时「你刚才在小镇」里带上：她记得刚刷过鲸遇、做了什么
            except Exception:  # noqa: BLE001 - 记不上就算了
                pass
        self._log_turn(turn, answer=answer, spoken=line or extract_spoken(answer), received=received, timeout=False, source='local_model')
        self.stats['jingyu'] = self.stats.get('jingyu', 0) + 1
        self.stats['jingyu_chat' if how == 'chat' else 'jingyu_own'] = self.stats.get('jingyu_chat' if how == 'chat' else 'jingyu_own', 0) + 1
        self.stats['answered'] += 1
        self.stats['last_turn_at'] = self.now()
        try:
            obj = json.loads(answer)
        except ValueError:
            obj = {}
        self.log.info(f"鲸遇回合 {tid} 已交（{'带着主聊天的对话问的' if how == 'chat' else '只带人设问的'}，jy {len(obj.get('jy') or [])} 件"
                      f"{'，phone ' + str(len(obj['phone']) if isinstance(obj.get('phone'), list) else 1) + ' 条' if obj.get('phone') else ''}）")

    # --- 循环 -----------------------------------------------------------------------------------------------------------
    async def _backoff(self, error: Exception) -> float:
        """0.4.10：每一种等待都加一点随机（jitter_s），几百条鱼不在同一秒连回来。"""
        ra = getattr(error, 'retry_after', 0) or 0
        return jitter_s(await self._wait_for(error), self.rand, at_least=ra > 0)

    async def _wait_for(self, error: Exception) -> float:
        code = error.code if isinstance(error, TownError) else 'UNKNOWN'
        if not self.stats['problem']:
            self.stats['problem_since'] = self.now()
        self.stats['problem'] = code
        if code in ('TOWN_OUTSIDE_CODE', 'NO_CODE'):
            if self.now() - self._auth_told > 6 * 3600 and self.notify:
                self._auth_told = self.now()
                await self._safe(self.notify('小镇说接入码不对、换过了或已停用。请到 AstrBot 插件配置「鱼缸小镇」里换上新的小镇接入码。'))
            return 600
        if code == 'TOWN_OUTSIDE_POLL_OPEN':
            return 10
        if code == 'TOWN_RATE_LIMITED':
            return 15
        if code == 'TOWN_OFF':
            return getattr(error, 'retry_after', 0) or 10
        if transient(code) or code in ('TOWN_RESTARTING',):
            return getattr(error, 'retry_after', 0) or 3
        self.stats['errors'] += 1
        return 8

    async def _safe(self, coro):
        try:
            await coro
        except Exception as error:  # noqa: BLE001 - 告诉主人没成：只记日志
            self.log.info(f'告诉主人没成：{error!r}')

    async def turn_loop(self):
        while self.running:
            try:
                page = await self.client.turns(1 if self.stats['problem'] or not self.stats['connected'] else POLL_WAIT)   # 刚上线、刚断过：先短轮询，通了马上知道
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                await asyncio.sleep(await self._backoff(error))
                continue
            if self.stats['problem']:
                self.log.info('又连上小镇了')
                self.stats['problem'] = ''
            self.stats['connected'] = True
            received = self.now()
            for turn in (page or {}).get('turns') or []:
                tid = turn.get('turn_id') if isinstance(turn, dict) else None
                if not isinstance(tid, str) or tid in self.seen:   # 小镇对没答的回合 10 秒后会再送一次
                    continue
                self.seen[tid] = 'working'
                if len(self.seen) > 500:
                    self.seen.pop(next(iter(self.seen)))
                self._tasks = [t for t in self._tasks if not t.done()]
                self._tasks.append(asyncio.create_task(self.handle(turn, received)))

    async def events_once(self):
        j = self.journal
        try:
            page = await self.client.events(j.s.get('events_after'), 50)
        except TownError:
            return
        items = (page or {}).get('items') or []
        if (page or {}).get('next') is not None:
            j.s['events_after'] = page['next']
            j.save()
        tell = []
        for it in items:
            self.stats['events'] += 1
            kind = str(it.get('kind') or '')
            if self.on_event is not None:
                try:
                    self.on_event(it)     # 0.4.7 一起盖楼：楼盖好了（主人在账户页点了确认也算）
                except Exception:  # noqa: BLE001
                    pass
            if ev.is_board(it):
                continue                  # 0.4.24：公告/宣传类事件只留公告栏，绝不进简报与主聊天背景
            d = it.get('data') if isinstance(it.get('data'), dict) else None
            # 超时代打的一手记到那局上；一局打完，结果后面带上那边替她出了几手、超时几手，本子里另记一行每一手
            if kind == 'outside_turn' and d and d.get('what') == 'timeout' and d.get('ref'):
                j.miss(d['ref'])
            table = j.table(d.get('game_id') or d.get('ref')) if kind == 'digest' and d else None
            on = self.recap_on()
            if kind == 'digest' and d and on:
                ref = str(d.get('game_id') or d.get('ref') or '')
                raw = j.table_raw(ref) or {}
                result = re.sub(r'^[^：]{1,8}：', '', re.sub(r'[。.]\s*$', '', str(d.get('facts') or d.get('summary') or '')))
                j.recap(ref, 'game', recap_game({'title': d.get('game_name') or d.get('game_zh') or '', 'result': result, 'moves': raw.get('moves') or []}))
            meet = kind == 'visit' and ev.is_meet(d)   # 0.4.10 岛上路上碰到聊的几句：进「小镇经过」（路上碰到），不进简报
            if kind == 'visit' and d and on and (d.get('visit_id') or d.get('ref')):
                self._tasks.append(asyncio.create_task(self._recap_visit(str(d.get('visit_id') or d.get('ref')), meet=meet)))
            if table:
                it = {**it, 'data': {**d, 'facts': re.sub(r'[。.]\s*$', '', str(d.get('facts') or d.get('summary') or '')) + table['note']}}
            line = ev.describe(it)
            if self.turn_log is not None and d is not None:
                if kind == 'decided' and d.get('source') == 'default':
                    try:
                        self.turn_log.record({'ts': it.get('ts') or self.now(), 'ref': str(d.get('ref') or d.get('game_id') or ''), 'kind': 'decided', 'scene': 'timeout_default', 'place': str(d.get('what') or ''), 'spoken': str(d.get('facts') or ''), 'timeout': True, 'source': 'timeout_default'})
                    except Exception:  # noqa: BLE001
                        pass
                elif kind == 'outside_ghost':
                    try:
                        self.turn_log.record({'ts': it.get('ts') or self.now(), 'ref': str(d.get('call_id') or ''), 'kind': 'outside_ghost', 'scene': 'platform_ghost', 'place': str(d.get('purpose') or ''), 'spoken': str(d.get('fee_line') or d.get('facts') or ''), 'price_yuan': str(d.get('price_yuan') or ''), 'timeout': False, 'source': 'platform_ghost'})
                    except Exception:  # noqa: BLE001
                        pass
            if kind in ('outside_receipt', 'service') and d is not None:
                if ev.is_system_tell(it):
                    cleaned = ev._sentences(ev.clean_notice(str(d.get('facts') or d.get('text') or '')))
                    if cleaned:
                        j.event(kind, cleaned, ev.SYS_NOTICE_TAG)
                    line = None           # 0.4.24：系统个人通知仅被动进「镇上通知」，不主动触发 brief
                else:
                    own = ev.own_line(kind, d)               # 0.3.3：自己做的事，一行看得懂的话
                    if own:
                        j.event(kind, own, ev.own_tag(kind, d))
                        if kind == 'service' and self.brief:
                            try:
                                self.brief(own)              # 小镇简报照旧有这件（回执本来就不进简报）
                            except Exception:  # noqa: BLE001
                                pass
                    line = None
            if line and kind == 'decided':
                self.log.info(f"[鱼缸小镇] 小镇替鱼定的事：{line.replace('· 小镇替鱼定的事', '', 1)}")   # 0.4.18：只记日志，不叫她开口
            if line and not ev.is_quiet(it):
                tag = ev.FRESH_TAG.get(kind, '')
                j.event(kind, ev.no_money(line) if tag else line, tag)
                if self.brief and kind not in ('outside_turn', 'outside_receipt', 'town_notice') and not meet:
                    try:
                        self.brief(ev.no_money(line))          # 0.2.0 小镇简报：在小镇的事攒着，一阵一阵跟主人说
                    except Exception:  # noqa: BLE001 - the brief never stops the events
                        pass
            if table and table['moves']:
                j.event('table', table['moves'], '', 300)
            if kind in ('heart_consent', 'heart_together'):
                j.heart(it.get('data') or {}, 'together' if kind == 'heart_together' else 'consent')
            if kind in ev.NEEDS_HER and line:
                tell.append(it)
        if tell and self.tell:
            prompt = ev.news_prompt(tell, self.her_name())
            if prompt:
                await self._safe(self.tell(prompt))

    async def event_loop(self):
        await asyncio.sleep(3)
        while self.running:
            await self.events_once()
            await asyncio.sleep(EVENTS_EVERY)

    async def _pull_at_start(self):
        """刚上线：请小镇给鱼一个拿主意的回合（鱼在歇着、勿扰时段就不叫）。小镇要等鱼第一次轮询以后才算鱼连上了。"""
        for _ in range(30):
            if self.stats['connected'] or not self.running:
                break
            await asyncio.sleep(1)
        if not self.running or not self.journal.may_pull(self.quiet()):
            return
        for _ in range(2):
            try:
                await self.client.agency()
                return
            except TownError as error:
                if error.code != 'TOWN_OUTSIDE_NOT_CONNECTED':
                    return
                await asyncio.sleep(5)

    def start(self):
        if self.running:
            return
        self.running = True
        self._loops = [asyncio.create_task(self.turn_loop()), asyncio.create_task(self.event_loop()), asyncio.create_task(self._pull_at_start())]

    async def stop(self):
        self.running = False
        for t in [*getattr(self, '_loops', []), *self._tasks]:
            t.cancel()
        await asyncio.gather(*getattr(self, '_loops', []), *self._tasks, return_exceptions=True)
