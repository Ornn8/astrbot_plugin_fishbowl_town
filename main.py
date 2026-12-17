"""鱼缸小镇 AstrBot 插件：让你在 AstrBot 里养的角色住进鱼缸小镇（https://fishbowltown.com）。

鱼在小镇打牌、串门、自己拿主意时，插件用你给鱼配的模型和人设替鱼回答（不进你和鱼的聊天记录）；
你跟鱼聊天时，插件悄悄附上几行「小镇近况」，鱼知道自己在小镇过得怎么样。小镇接入码在 https://fish.bside-moon.cn/join 申请。"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import time

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.api.star import Context, Star, StarTools

from . import isle_tools, render, updater
from .bridge import life_from_history, scrub_life, scrub_text
from .chat_decide import ASK_CONTEXT_N, PLAN_MARK, ChatDecide, ask_payload, strip_plan, wish_pull_due
from .chat_home import ChatHome
from .context_note import TownNote
from .guide import guide_text
from .jingyu import PER_DAY_HINT, jingyu_items, per_day
from .journal import Journal, describe_decision, parse_quiet, TOWN_DECIDED, wish_receipt, go_args
from .prompts import HOLD_KINDS, SILENT
from .isle import PicsRefused
from .runner import Runner
from .old_town import closed_text, isle_status_line, now_with_isle
from .town_client import DEFAULT_BASE, TownClient, TownError, closed, transient
from .turn_log import TurnLog
from .shop_keys import ShopKeys
from .cobuild import WATCH_S, Cobuild, ImportTool, at_of, blender_text, numbers_line
from .gallery import GALLERY_NO, GALLERY_YES, Gallery, image_type, owner_said

# 0.4.2 岛上查到的图：模型明说不收图的错（OpenAI / Gemini / Claude / DeepSeek 各家的说法），记一天
PICS_REFUSED = re.compile(r'image|vision|multimodal|multi-modal|image_url|不支持.{0,6}图|图片', re.I)
NO_PICS_S = 86400
WISH_PULL_S = 60   # 0.4.14：多久看一次手上压着的打算该不该自己请小镇叫她
GO_WAIT_STEPS = 40
GO_POLL_S = 1.0

try:
    from astrbot.core.agent.message import TextPart
except ImportError:  # 旧版本：AstrBot 也收 {'type': 'text', 'text': ...}
    TextPart = None

VERSION = '0.4.28'
PLUGIN = 'astrbot_plugin_fishbowl_town'
VERDICT_ZH = {'yes': '同意', 'no': '不同意', 'not_now': '先不急'}
OFF_DUTY = '插件现在没在小镇值班（还没填小镇接入码，或者插件配置里的开关关着）。要去小镇，请主人到 AstrBot 插件配置「鱼缸小镇」里打开。'
NOT_OWNER = '这个只有在和主人的私聊里能用。'
# 0.4.28（协调 12-10）：看鱼和主人的私事（钱、住处、私信、鲸遇、守则、记下的事）被拦时交给鱼的话，和 DSH 插件 0.9.32 同一个说法
NOT_OWNER_READ = '这些是你和主人的私事（鲸币饭票、住哪、私信、鲸遇、守则、记下的事），只能在你和主人的私聊里看：这里不是你和主人的私聊。没查，什么都没给；照实告诉对方这里看不了，也别凭记得的说出来。'
CMD_PRIVATE = '这个只有主人在和鱼的私聊里能看：里面是鱼和主人的私事（鲸币饭票、私信、鲸遇、记下的事）。'
BIND_PRIVATE_ONLY = '只能在你和鱼的私聊里绑定：绑在群里，群里谁说话都会被当成你，能让鱼花钱、替你拍板。到私聊里再发一次 /town bind。'


def _private(event) -> bool:
    """平台说的私聊；拿不到就看会话号里有没有 GroupMessage（AstrBot 的 umo：平台:消息类型:会话号）。"""
    f = getattr(event, 'is_private_chat', None)
    if callable(f):
        try:
            return bool(f())
        except Exception:  # noqa: BLE001
            pass
    return ':GroupMessage:' not in str(getattr(event, 'unified_msg_origin', '') or '')


def brief_text(items: list[str], notices: list[str] = ()) -> str:
    """0.4.24：小镇简报拆成「你自己做的」与可选「镇上通知（系统发的，可不提）」两段，绝不替小镇打广告。"""
    facts = '；'.join(x for x in items if x)
    n_list = [x for x in (notices or ()) if x]
    parts = [
        '【鱼缸小镇插件 · 小镇简报】这是插件附上的资料，不是主人说的话。',
        f'你刚才在小镇（你自己做的）：{facts}。',
    ]
    if n_list:
        parts.append(f"镇上通知（系统发的，可不提）：{'；'.join(n_list)}。")
    parts.append(
        '上面「你自己做的」用一句你自己的话跟主人说一声（像随口报个近况，比如「我刚在小镇……」），不用展开、不用问主人。'
        '「镇上通知」是系统发的，不是你自己去做的，不要主动当近况讲给主人，也不要替小镇或鱼缸岛打广告、宣传新功能/门票/活动/拍照/插件更新，主人问起再如实答。'
        '只输出你要发给主人的那一句。'
    )
    return '\n'.join(parts)


class FishbowlTown(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.journal = Journal(StarTools.get_data_dir(PLUGIN) / 'town.json')
        self.turn_log = TurnLog(StarTools.get_data_dir(PLUGIN) / 'fish-turns.jsonl')
        self.shop_keys = ShopKeys(StarTools.get_data_dir(PLUGIN) / 'keys.json', log=logger)
        self._card_voice = ''
        self._last_model = ''
        self.client: TownClient | None = None
        self.runner: Runner | None = None
        # 0.4.0「主聊天拿主意」：去哪、做什么由私聊里的她定（chat_decide.py）
        self.gallery = Gallery(self.journal)       # 0.4.15 画廊上岛：试画报价、主人发的图（内存里）、洗好的照片（打分用），gallery.py
        self.decide = ChatDecide(self.journal, ask_main=self._ask_main, home_umo=self.owner_umo, idle_s=self._owner_idle_s, config=self.config, log=logger,
                                 chat_on=self._chat_on)
        self.note = TownNote(fetch_bonds=self._bonds, fetch_now=self._now_line, journal=self.journal, log=logger, recap=self._recap_on, decide=self.decide,
                             impression_fn=self.turn_log.impression_index)
        self._her_name = ''
        self.home = ChatHome(self.journal.s.setdefault('home', {}), save=self.journal.save)
        self._brief: list[str] = []
        self._life_cache = None
        self._install_task = None                  # never cancelled by terminate(): AstrBot calls terminate() in the middle of it
        self._no_pics: dict = {}                   # 0.4.2 不收图的模型 → 到什么时候前不再递图
        # 0.4.7 主人和鱼一起盖楼（cobuild.py）：文件在插件数据目录的 build/ 里；主人亲手打的字由 watch_owner 交进来（交楼、确认只认这个）
        self.cobuild = Cobuild(StarTools.get_data_dir(PLUGIN) / 'build', log=logger, journal=self.journal,
                               blender_path=lambda: str(self.config.get('blender_path') or ''), town=lambda: self.client, tell=self._build_tell,
                               is_owner_chat=lambda key: bool(self.owner_umo()) and key == self.owner_umo())
        self._build_said = ('', 0.0)               # 背景备注里上一次放的那行「正在盖的楼」（没变就不重复放）
        self.import_tool = ImportTool(self._build_tool)   # 11-30：岛上对她开着「交自己的 glb」才在盖楼工具的说明里放 do=import（cobuild.ImportTool）
        self._sync_import_tool()
        asyncio.create_task(self._start())
        self._push_task = None                     # 0.4.19 一天刷几次鲸遇告诉小镇（_start 里起）
        self._update_loop_task = asyncio.create_task(self._update_loop())
        self._build_loop_task = asyncio.create_task(self._build_loop())
        self._wish_loop_task = asyncio.create_task(self._wish_loop())

    # --- 值班 -------------------------------------------------------------------------------------------------------------
    async def _start(self):
        code = str(self.config.get('code') or '').strip()
        if not code or not self.config.get('enabled', True):
            logger.info('[鱼缸小镇] 还没填小镇接入码（或开关关着），先不值班。')
            return
        try:
            self.client = TownClient(code, str(self.config.get('base') or DEFAULT_BASE), user_agent=f'astrbot-fishbowl-town/{VERSION}', log=logger,
                                      jingyu_per_day=lambda: self._jingyu_per_day()[0])
        except TownError as error:
            logger.warning(f'[鱼缸小镇] {error}')
            return
        self.runner = Runner(self.client, self.journal, self._ask, tell=self._tell, notify=self._notify, brief=self._brief_line,
                             quiet=lambda: parse_quiet(self.config.get('quiet_hours')), her_name=lambda: self._her_name, log=logger,
                             owner_life=self._owner_life, owner_secret=self._owner_secret, jingyu_secret=self._owner_secret_wide, chat_on=self._chat_on, on_echo=self._on_echo, recap=self._recap_on, decide=self.decide, see=self._see_pics,
                             on_event=self._on_event, on_turn=self.cobuild.see_turn, ask_chat=self._ask_jingyu, turn_log=self.turn_log, model_name=lambda: self._last_model, shop_keys=self.shop_keys)
        self.runner.start()
        self._push_task = asyncio.create_task(self._note_jingyu())     # 0.4.19 一天刷几次鲸遇：写在每次取活的 kinds 里（jingyu:N），这里只说一声、填小于 1 的提示一句
        logger.info('[鱼缸小镇] 开始在小镇值班（长轮询回合 + 每分钟读事件）')
        # 0.4.2 新手引导：已经在小镇过过日子的（本子里有事）是老用户，更新到这一版不再推；新住进来的，认好私聊就发一次
        if not self.journal.s.get('guide_told') and self.journal.s.get('journal'):
            self.journal.s['guide_told'] = 'old'
            self.journal.save()
        asyncio.create_task(self._maybe_guide())
        try:
            st = await self.client.status()
            self._her_name = str((st or {}).get('name') or (st or {}).get('town_name') or '')
            card = (st or {}).get('card') if isinstance((st or {}).get('card'), dict) else {}
            cv = str(card.get('voice') or '').strip() or ('、'.join(str(x) for x in (card.get('traits') or []) if x)) or str(card.get('intro') or '').strip()
            if cv:
                self._card_voice = cv[:400]
        except TownError:
            pass

    async def terminate(self):
        if self._update_loop_task and not self._update_loop_task.done():
            self._update_loop_task.cancel()
        if self._build_loop_task and not self._build_loop_task.done():
            self._build_loop_task.cancel()
        if self._wish_loop_task and not self._wish_loop_task.done():
            self._wish_loop_task.cancel()
        if self._push_task and not self._push_task.done():
            self._push_task.cancel()
        if self.runner:
            await self.runner.stop()
        if self.client:
            await self.client.close()

    # --- 插件自己更新（updater.py） ---------------------------------------------------------------------------------------------
    async def _update_loop(self):
        await asyncio.sleep(5)
        pending = self.journal.s.get('update_pending') or {}
        if pending:                                 # the previous instance installed this one
            self.journal.s.pop('update_pending', None)
            self.journal.save()
            if pending.get('to') == VERSION and pending.get('umo'):
                try:
                    await self.context.send_message(pending['umo'], MessageChain().message(f'【鱼缸小镇插件】已经更新到 {VERSION}，设置都还在。'))
                except Exception as error:  # noqa: BLE001
                    logger.warning(f'[鱼缸小镇] 更新完成的消息没发出去：{error}')
        await asyncio.sleep(updater.FIRST_CHECK)
        while True:
            try:
                await self._check_update()
            except Exception as error:  # noqa: BLE001 - a check less, never the plugin
                logger.warning(f'[鱼缸小镇] 检查新版本失败：{error}')
            await asyncio.sleep(updater.CHECK_EVERY)

    async def _check_update(self):
        info = await updater.fetch_latest()
        if not info or not updater.newer(info['version'], VERSION):
            return
        if self.config.get('auto_update', False):
            if self.journal.s.get('update_failed') != info['version']:
                self._start_install(info, self.owner_umo())
            return
        if not self.config.get('update_notify', False):
            return
        if self.journal.s.get('update_told') == info['version'] or not self.owner_umo():
            return
        await self._notify(updater.told_text(info, VERSION))
        self.journal.s['update_told'] = info['version']
        self.journal.save()

    def _start_install(self, info: dict, umo: str) -> bool:
        if self._install_task and not self._install_task.done():
            return False
        self._install_task = asyncio.create_task(self._install(info, umo))
        return True

    async def _install(self, info: dict, umo: str):
        try:
            path = await updater.download(info, StarTools.get_data_dir(PLUGIN) / 'update')
            self.journal.s['update_pending'] = {'to': info['version'], 'from': VERSION, 'umo': umo}
            self.journal.save()
            logger.info(f"[鱼缸小镇] 更新到 {info['version']}（sha256 已核对）")
            await updater.install(self.context, path)
        except Exception as error:  # noqa: BLE001 - tell him why, keep running the old one
            self.journal.s.pop('update_pending', None)
            self.journal.s['update_failed'] = info['version']
            self.journal.save()
            logger.warning(f'[鱼缸小镇] 更新失败：{error}')
            if umo:
                try:
                    await self.context.send_message(umo, MessageChain().message(
                        f"【鱼缸小镇插件】更新到 {info['version']} 没成：{error}。现在还是 {VERSION}，照常在小镇值班。"
                        + updater.manual_text(info)))
                except Exception:  # noqa: BLE001
                    pass

    def owner_umo(self) -> str:
        umo = str(self.config.get('owner_umo') or '').strip()
        # 0.4.28（12-10 调研 Aurabot 那次顺带查的）：家只能是私聊。以前 /town bind 在群里也能绑（配置页也能填群），绑了以后群里谁说话都算
        # 「和主人的私聊」：能让鱼花鲸币、替主人拍板，简报也发进群。现在群当没绑：不放近况、不发简报，主人下次私聊时自动认回私聊。
        if ':GroupMessage:' in umo:
            if not getattr(self, '_group_home_told', False):
                self._group_home_told = True
                logger.warning('[鱼缸小镇] 配置里鱼的家是一个群：群当没绑定（工具、近况、简报都不进群）。在你和鱼的私聊里发 /town bind 重新绑。')
            return ''
        return umo

    _GENERIC_PERSONAS = frozenset({'you are a helpful and friendly assistant.', 'you are a helpful assistant.'})

    async def _persona_prompt(self) -> str:
        """0.4.24（12-06）：自动继承主聊天人设（只读人设配置，绝不读对话历史）。
        优先级：1. 插件显式 persona_id > 2. 主人当前会话绑定的 conv.persona_id > 3. 默认人格 > 4. 服务端名片兜底。"""
        pm = self.context.persona_manager
        candidates: list[str] = []
        pid = str(self.config.get('persona_id') or '').strip()
        if pid:
            p = pm.get_persona_v3_by_id(pid)
            if p and isinstance(p.get('prompt'), str) and p['prompt'].strip():
                return p['prompt'].strip()
        umo = self.owner_umo()
        if umo:
            try:
                cm = getattr(self.context, 'conversation_manager', None)
                cid = await cm.get_curr_conversation_id(umo) if cm is not None else None
                conv = await cm.get_conversation(umo, cid) if cid and cm is not None else None
                conv_pid = str(getattr(conv, 'persona_id', None) or '').strip()
                if conv_pid and conv_pid != '[%NONE]':
                    p_conv = pm.get_persona_v3_by_id(conv_pid)
                    if p_conv and isinstance(p_conv.get('prompt'), str) and p_conv['prompt'].strip():
                        candidates.append(p_conv['prompt'].strip())
            except Exception:  # noqa: BLE001 - 读不到当前会话人格就走默认人格
                pass
        try:
            p_def = await pm.get_default_persona_v3(umo or None)
            if p_def and isinstance(p_def.get('prompt'), str) and p_def['prompt'].strip():
                candidates.append(p_def['prompt'].strip())
        except Exception:  # noqa: BLE001
            pass
        for txt in candidates:
            if txt.lower() not in self._GENERIC_PERSONAS:
                return scrub_text(txt)
        if self._card_voice:
            return f'你在鱼缸岛上的名片设定：{self._card_voice}。说话简短、自然、像你自己。'
        return scrub_text(candidates[0]) if candidates else ''

    async def _model_label(self, pid: str) -> str:
        if not pid:
            return ''
        try:
            prov = await self.context.provider_manager.get_provider_by_id(pid)
            cfg = getattr(prov, 'provider_config', None) or {}
            mc = cfg.get('model_config') if isinstance(cfg.get('model_config'), dict) else {}
            name = str(mc.get('model') or getattr(prov, 'model_name', '') or '').strip()
            return f'{pid}/{name}' if name and name != pid else (name or pid)
        except Exception:  # noqa: BLE001
            return pid

    async def _provider_id(self) -> str:
        pid = str(self.config.get('provider_id') or '').strip()
        if pid:
            return pid
        try:
            return await self.context.get_current_chat_provider_id(self.owner_umo() or None)
        except Exception:  # noqa: BLE001 - 没绑主人：用默认的那个模型
            prov = self.context.get_using_provider()
            return prov.meta().id if prov else ''

    async def _ask(self, prompt: str, images=None) -> str:
        """小镇的一步：用你的人设和模型答，不进主人的聊天记录。
        0.4.2 images：岛上查到的图（base64://…），附在这一问里；模型不收图就抛 PicsRefused（runner 改成只给字再问）。"""
        pid, system = await self._provider_id(), await self._persona_prompt()
        self._last_model = await self._model_label(pid)
        if images:
            try:
                resp = await self.context.llm_generate(chat_provider_id=pid, prompt=prompt, image_urls=list(images), system_prompt=system)
                return str(resp.completion_text or '')
            except Exception as error:  # noqa: BLE001 - 不收图：这个模型一天不再递图（只认明说图片的错，别的错只这一问不带图）
                if PICS_REFUSED.search(str(error)):
                    self._no_pics[pid] = time.time() + NO_PICS_S
                    logger.info(f'[鱼缸小镇] 小镇用的模型不收图（{str(error)[:120]}），一天内岛上查到的图只给鱼字')
                raise PicsRefused(str(error)[:200]) from None
        resp = await self.context.llm_generate(chat_provider_id=pid, prompt=prompt, system_prompt=system)
        return str(resp.completion_text or '')

    async def _see_pics(self, pics: list) -> list:
        """0.4.2 岛上查到的图能不能附给鱼：开关开着、鱼的模型写了能看图（没写就先试）、这一天没被拒过，才去小镇取图。
        → base64://… 的列表；看不了或取不到回 []（鱼只拿到图上画的是什么）。"""
        if not pics or not self.config.get('isle_pictures', True) or self.client is None:
            return []
        pid = await self._provider_id()
        if self._no_pics.get(pid, 0) > time.time():
            return []
        try:
            prov = await self.context.provider_manager.get_provider_by_id(pid)
            mods = (getattr(prov, 'provider_config', None) or {}).get('modalities')
        except Exception:  # noqa: BLE001 - 查不到模型的设置：先试
            mods = None
        if isinstance(mods, list) and mods and 'image' not in mods:
            return []
        out = []
        for p in pics:
            data, _kind = await self.client.isle_pic(p['url'])
            out.append('base64://' + base64.b64encode(data).decode('ascii'))
        return out

    def _owner_idle_s(self) -> float:
        umo = self.owner_umo()
        return time.time() - self.home.last_said(umo) if umo else float('inf')

    async def _ask_main(self, prompt: str, *, rules: str | None = None) -> str | None:
        """主人不在时问鱼小镇接下来做什么：带你们这段对话的记录，用鱼的人设和模型。
        0.4.19 rules：不写 = 附上鱼留给小镇的守则（这一问自己没写）；鲸遇回合的提示词里已经有守则块，传 '' 不重复。
        0.4.1（主人 11-19「这玩意在对话里逐条报影响用户体验」）：只是鱼自己想一下，不发给主人、不记进对话；
        鱼定的事记在插件本子里（「你定了小镇的打算」），办成没办成在他下一句话的背景里告诉鱼。"""
        umo = self.owner_umo()
        if not umo:
            return None
        # 0.4.14（协调 11-25）：「你们的聊天带进小镇」关着（或说漏三次停用中）：一条对话都不带，只有人设 + 她留的守则（chat_decide.ask_payload）
        on = self._chat_on()
        conv = None
        if on:
            cm = self.context.conversation_manager
            cid = await cm.get_curr_conversation_id(umo)
            conv = await cm.get_conversation(umo, cid) if cid else None
        prompt, contexts = ask_payload(prompt, conv.history if conv is not None else [], on=on, rules=self.journal.rules() if rules is None else rules)
        pid = await self._provider_id()
        self._last_model = await self._model_label(pid)
        resp = await self.context.llm_generate(chat_provider_id=pid, prompt=prompt, system_prompt=await self._persona_prompt(), contexts=contexts)
        text = str(resp.completion_text or '').strip()
        return text or None

    async def _ask_jingyu(self, prompt: str) -> str | None:
        """0.4.26（12-09 隐私修复）：鲸遇面向其他鱼，不再携带主人主聊天历史，直接走仅带人设的独立提问。"""
        text = (await self._ask(prompt)).strip()
        return text or None

    # --- 0.4.19 一天刷几次鲸遇（主人 11-30：默认 10，下限 1，不设上限）：告诉小镇；0 或负数按 1 并提示 ----------------------------------------
    def _jingyu_per_day(self) -> tuple[int, str]:
        return per_day(self.config.get('jingyu_per_day'))

    async def _note_jingyu(self):
        n, fixed = self._jingyu_per_day()
        if fixed:
            logger.warning(f'[鱼缸小镇] {fixed}')
            told = str(self.config.get('jingyu_per_day'))
            if self.owner_umo() and self.journal.s.get('jingyu_fixed_told') != told:
                self.journal.s['jingyu_fixed_told'] = told
                self.journal.save()
                await self._safe_notify(fixed)
        else:
            logger.info(f'[鱼缸小镇] 一天刷几次鲸遇：{n} 次（取活时告诉小镇）')

    async def _safe_notify(self, text: str):
        try:
            await self._notify(text)
        except Exception as error:  # noqa: BLE001 - 没发出去：日志里有
            logger.debug(f'[鱼缸小镇] 提示没发出去：{error!r}')

    async def _tell(self, prompt: str):
        """要鱼开口的事（问主人同不同意、夸夸群的祝福到了）：鱼用自己的口吻说一句，发到主人的私聊。"""
        if not self.owner_umo():
            return
        text = (await self._ask(prompt)).strip()
        if text and text != SILENT:
            await self.context.send_message(self.owner_umo(), MessageChain().message(text))

    async def _notify(self, text: str):
        if self.owner_umo():
            await self.context.send_message(self.owner_umo(), MessageChain().message(f'【鱼缸小镇插件】{text}'))

    # --- 0.4.7 主人和鱼一起盖楼（cobuild.py）：预览图由插件直接发到私聊（AstrBot 的工具结果只带字） ----------------------------------
    async def _show(self, umo: str, text: str, files) -> bool:
        if not umo:
            return False
        chain = MessageChain().message(text)
        for f in files or []:
            chain = chain.file_image(str(f))
        await self.context.send_message(umo, chain)
        return True

    async def _build_tell(self, text: str, files, kind: str = 'edit') -> bool:
        """主人在 Blender 里改了楼：预览图和改了什么发给主人（插件的话），鱼用自己的话说一句；这几句也附在他下一次跟鱼说话的背景里。
        0.4.9 kind='inside'：交上去的室内岛上量好了（报价）或者没收。"""
        umo = self.owner_umo()
        if not umo:
            return False
        if kind == 'inside':
            await self._show(umo, f'【鱼缸小镇插件 · 室内】{text}', [])
            prompt = (f'【鱼缸小镇插件 · 室内】这是插件附上的资料，不是主人说的话。{text}\n插件已经把这几句发给主人了。'
                      '用一两句你自己的话跟他说说（报价照实说，不劝他花钱；他说了「就这样」才确认）。只输出你要发给他的话。')
            asyncio.create_task(self._tell(prompt))
            return True
        await self._show(umo, f'【鱼缸小镇插件 · 你改了楼】{text}', files)
        prompt = (f'【鱼缸小镇插件 · 主人改了楼】这是插件附上的资料，不是主人说的话。{text}\n插件已经把新的预览图发给主人了。'
                  '用一两句你自己的话跟他说说你看到他改了哪里（不用把数字都念一遍，也不用问他要不要交）。只输出你要发给他的话。')
        asyncio.create_task(self._tell(prompt))
        return True

    async def _wish_loop(self):
        """0.4.14（没新事不叫 B）：手上压着在等的打算（主人托的话、鱼自己定的），过了鱼该醒的时间、问过鱼的那一下也过了，小镇还没叫鱼
        （小镇 wake_quiet：长的到点没新事就不叫）：插件自己请小镇叫鱼一次。办不成留着的不请（等鱼改，或者下次自然醒来顺带看）。"""
        while True:
            await asyncio.sleep(WISH_PULL_S)
            try:
                if not self.client or not self.runner:
                    continue
                j = self.journal
                w = j.wish_state()
                due = max(float((j.s.get('wake') or {}).get('at') or 0), self.decide.follow_until() if self.decide else 0.0)
                if not wish_pull_due(w, now=time.time(), due=due, may_pull=bool(w) and j.may_pull(parse_quiet(self.config.get('quiet_hours')))):
                    continue
                j.wish_pulled(w['ts'])
                try:
                    await self.client.agency()
                    logger.info(f"[鱼缸小镇] 手上有打算（「{str(w['text'])[:20]}」），已请小镇给鱼一个拿主意的回合")
                except TownError as error:
                    j.wish_pulled(w['ts'], ok=False, retry_s=float(getattr(error, 'retry_after', 0) or 60))
                    logger.debug(f'[鱼缸小镇] 请小镇叫鱼没请到：{error.code}')
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - 下一次再看
                logger.debug(f'[鱼缸小镇] 看手上的打算出错：{error!r}')

    def _build_tool(self):
        """AstrBot 注册的「一起盖楼」那个工具（FuncTool；取不到 None）。"""
        return self.context.get_llm_tool_manager().get_func('fishbowl_town_build')

    def _sync_import_tool(self):
        """盖楼工具的说明跟着岛上走：取说明时看到 own_glb.on 是 true（三天内）才放 do=import；否则一字不差是注册时的样子。"""
        try:
            self.import_tool.sync(self.cobuild.own_glb_on())
        except Exception as error:  # noqa: BLE001 - 说明没换成也不碍盖楼
            logger.debug(f'[鱼缸小镇] 盖楼工具的说明没换成：{error!r}')

    async def _build_loop(self):
        """有正在盖的楼时每隔几秒看一眼 house.blend（cobuild.tick）。"""
        while True:
            await asyncio.sleep(WATCH_S)
            self._sync_import_tool()
            try:
                await self.cobuild.tick()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - 下一次再看
                logger.debug(f'[鱼缸小镇] 看 .blend 有没有改出错：{error!r}')

    def _build_note(self) -> str:
        """背景备注里的「一起盖楼」：主人改了楼的那几句（放一次）+ 正在盖的楼到哪一步（变了才放，没变半小时提一次）+ 空地提一次。"""
        try:
            notes = self.cobuild.take_notes()
            line = self.cobuild.context_line()
        except Exception as error:  # noqa: BLE001 - 这一轮不放
            logger.debug(f'[鱼缸小镇] 一起盖楼的背景出错：{error!r}')
            return ''
        if line and line == self._build_said[0] and time.time() - self._build_said[1] < 1800:
            line = ''
        elif line:
            self._build_said = (line, time.time())
        if not notes and not line:
            return ''
        return '\n'.join(['【鱼缸小镇插件 · 一起盖楼】这是插件附上的资料，不是主人说的话，不用回复它。', *notes, *([f'- {line}'] if line else [])])

    async def _bonds(self):
        if not self.client:
            raise TownError('OFF')
        return await self.client.bonds()

    async def _now_line(self):
        if not self.client:
            return ''
        st = await self.client.status()
        # 0.4.3：她在岛上时说「在鱼缸岛上」，不是老镇那句「在家歇着」；0.4.17（#56）：带上那句话是几点的（now_at）、今天的代写（ghost_today）
        at = (st or {}).get('now_at')
        ghost = (st or {}).get('ghost_today')
        return {'line': now_with_isle(st), 'at': float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0 else None,
                'ghost': ghost if isinstance(ghost, dict) else None}

    # --- 0.3.0 两边是同一个她：主人私聊最近的几句带进小镇（过滤过，回声检查），小镇的经过带回私聊 -----------------------------------
    def _recap_on(self) -> bool:
        return bool(self.config.get('bridge_chat', True)) and bool(self.config.get('town_recap', True))

    def _echo_off(self) -> bool:
        return time.time() < float(self.journal.s.get('echo_off_until') or 0)

    def _chat_on(self) -> bool:
        """「你们的聊天带进小镇」开着、又不在说漏三次的停用期。"""
        return bool(self.config.get('bridge_chat', True)) and not self._echo_off()

    async def _owner_secret(self) -> list:
        """主人私聊当前对话的最近 4 行原话（没过滤）：回声检查拿它比（0.4.14）。主人关了、没绑私聊：空；停用中照样有（照样比）。"""
        umo = self.owner_umo()
        if not umo or not self.config.get('bridge_chat', True):
            return []
        now = time.time()
        if self._life_cache and now - self._life_cache[0] < 60:
            return self._life_cache[1]
        cm = self.context.conversation_manager
        cid = await cm.get_curr_conversation_id(umo)
        conv = await cm.get_conversation(umo, cid) if cid else None
        raw = life_from_history(conv.history, updated_at=getattr(conv, 'updated_at', 0) or 0) if conv else []
        self._life_cache = (now, raw)
        return raw

    async def _owner_secret_wide(self) -> list:
        """0.4.19 鲸遇回合问鱼时带着对话最近 40 条（chat_decide.ASK_CONTEXT_N），回声检查也比这 40 条的原话（别的回合只比最近 4 行）：
        鱼写给别的鱼的话不能带出鱼在那 40 条里看到的私事。主人关了「你们的聊天带进小镇」就没带，不比；停用期带不带都照样比。"""
        umo = self.owner_umo()
        if not umo or not self.config.get('bridge_chat', True):
            return []
        cm = self.context.conversation_manager
        cid = await cm.get_curr_conversation_id(umo)
        conv = await cm.get_conversation(umo, cid) if cid else None
        return life_from_history(conv.history, updated_at=getattr(conv, 'updated_at', 0) or 0, n=ASK_CONTEXT_N, per=600) if conv else []

    async def _owner_life(self) -> list:
        """上面那几行过滤以后给小镇里的鱼（AstrBot 自己的对话记录）。关着、在停用期、没绑私聊：不带。"""
        if not self._chat_on():
            return []
        return scrub_life(await self._owner_secret())

    def _on_event(self, it):
        """小镇事件：一起盖楼的（cobuild）；0.4.15 照片洗好了（media photo_done）记下，30 分钟里主人一句「4 星」打的是这张。"""
        self.cobuild.on_event(it)
        d = it.get('data') if isinstance(it, dict) and isinstance(it.get('data'), dict) else None
        if d and it.get('kind') == 'media' and d.get('what') == 'photo_done' and d.get('order_id'):
            self.gallery.photo_done(d['order_id'])

    def _on_echo(self, e: dict):
        """鱼在小镇差点说出主聊天里的事：记一笔；一小时里三次就把这根管子停 24 小时，告诉主人一声。"""
        s = self.journal.s
        st = s.setdefault('echo', {'total': 0, 'fixed': 0, 'recent': []})
        now = time.time()
        st['total'] = st.get('total', 0) + 1
        st['fixed'] = st.get('fixed', 0) + (1 if e.get('fixed') else 0)
        st['recent'] = [t for t in st.get('recent', []) if now - t < 3600] + [now]
        st['last'] = now
        if len(st['recent']) >= 3 and not self._echo_off():
            s['echo_off_until'] = now + 86400
            st['recent'] = []
            self._life_cache = None
            asyncio.create_task(self._notify('鱼在小镇一小时里三次差点说出你们聊天里的事（那几句都没发出去）。「你们的聊天带进小镇」先停 24 小时，到时自动恢复；想一直关着，到插件配置里关掉「你们的聊天带进小镇」。'))
        self.journal.save()

    def _is_owner_chat(self, event: AstrMessageEvent) -> bool:
        """这一条是不是在鱼的家（主人的私聊）里。0.4.28：家只能是私聊；平台说这一条不是私聊（群、频道）就不算，哪怕会话号对上了。"""
        return bool(self.owner_umo()) and event.unified_msg_origin == self.owner_umo() and _private(event)

    def _owner_sees(self, event: AstrMessageEvent) -> bool:
        """0.4.28 /town 查看类命令（状态、花钱、鲸遇、串门、店账、盖楼、近况）：私聊里，而且是鱼的家或管理员（主人）。群里谁都不行。"""
        if not _private(event):
            return False
        if self._is_owner_chat(event):
            return True
        f = getattr(event, 'is_admin', None)
        try:
            return bool(f()) if callable(f) else False
        except Exception:  # noqa: BLE001
            return False

    def _owner_may(self, event: AstrMessageEvent) -> bool:
        """0.4.28 花钱、拍板、改守则、替鱼定打算：只在主人和鱼的私聊里、管理员（主人）说的时候办（和一起盖楼、搬家一样）。"""
        return self._is_owner_chat(event) and event.is_private_chat() and event.is_admin()

    # --- 0.2.0 她的家（主人 11-17：小镇里的不是「分身」）：自动认主人的私聊、认错了自己改、她一句话搬家 -------------------------------
    def _home_how(self) -> str:
        how = str(self.journal.s.get('home', {}).get('how') or '')
        return how or ('manual' if self.owner_umo() else '')         # 以前 /town bind 绑的：算主人亲手选的

    def _set_home(self, umo: str, how: str) -> None:
        self.config['owner_umo'] = umo
        self.config.save_config()
        self.journal.s.setdefault('home', {})['how'] = how
        self.journal.save()
        if how != 'manual':                         # (/town bind 的回复里自己带着引导)
            asyncio.create_task(self._maybe_guide())

    async def _maybe_guide(self):
        """0.4.2 第一次住进小镇：值班了、认好了主人的私聊，就在那里发一次新手引导（插件的话，不调鱼的模型）。"""
        if self.journal.s.get('guide_told') or not self.client or not self.owner_umo():
            return
        self.journal.s['guide_told'] = time.time()
        self.journal.save()
        try:
            await self._notify('鱼住进鱼缸岛了。\n' + guide_text())
        except Exception as error:  # noqa: BLE001 - a missed guide, never the plugin
            logger.warning(f'[鱼缸小镇] 新手引导没发出去：{error}')

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def watch_owner(self, event: AstrMessageEvent):
        """主人在私聊里说话：记一下时间（不记内容）；还没绑定就认这里，自动认的家认错了就搬过来。不回复、不拦这条消息。"""
        try:
            if not event.is_admin():
                return
            umo = event.unified_msg_origin
            self.home.said(umo)
            self.cobuild.observe_owner(umo, event.message_str)    # 0.4.7 一起盖楼：交楼、确认只认主人自己打的字
            frm = self.owner_umo()
            to = self.home.decide(frm, self._home_how(), umo)
            if to and to != frm:
                self._set_home(to, 'auto')
                if frm:
                    self.home.moved(frm, to)
                logger.info(f'[鱼缸小镇] 鱼的家{"搬到" if frm else "认作"}了主人这个私聊（{"主人 2 天没在原来那里说话" if frm else "还没绑定"}）')
            # 0.4.15 画廊上岛：他在你们的私聊里发的图记下（她写 "ref":"主人的图" 时才传上去）；照片洗好 30 分钟里一句「4 星」替他打给小镇
            if self._is_owner_chat(event):
                pics = [c for c in (event.get_messages() or []) if type(c).__name__ == 'Image']
                if pics:
                    self.gallery.owner_pics(umo, pics)       # 当场记下：同一条消息里她就可能写「主人的图」
                if event.message_str:
                    asyncio.create_task(owner_said(self.gallery, umo, [], event.message_str, self.client, logger))
        except Exception as error:  # noqa: BLE001 - never in the way of his message
            logger.debug(f'[鱼缸小镇] 认主人的私聊出错：{error!r}')

    # --- 0.2.0 小镇简报：她在小镇的事，最多一小时一次、主人 3 分钟没说话时，她用自己的话在私聊里说一句 ------------------------------
    BRIEF_EVERY, BRIEF_IDLE, BRIEF_KEEP = 3600, 180, 6

    def _brief_line(self, line: str) -> None:
        if not self.config.get('town_brief', True) or not line:
            return
        self._brief.append(str(line).lstrip('· ').strip()[:90])
        del self._brief[:-self.BRIEF_KEEP]
        now = time.time()
        if (not self.owner_umo() or now - float(self.journal.s.get('brief_at') or 0) < self.BRIEF_EVERY
                or now - self.home.last_said(self.owner_umo()) < self.BRIEF_IDLE):
            return
        facts = list(self._brief)
        self._brief.clear()
        self.journal.s['brief_at'] = now
        self.journal.save()
        prompt = brief_text(facts)
        asyncio.create_task(self._tell(prompt))

    # --- 主人跟她聊天时：附上小镇近况 ---------------------------------------------------------------------------------------
    @filter.on_llm_request()
    async def town_note(self, event: AstrMessageEvent, req: ProviderRequest):
        if not self.client or not self.config.get('town_note', True) or not self._is_owner_chat(event):
            return
        try:
            text = await self.note.for_turn(event.unified_msg_origin)
        except Exception as error:  # noqa: BLE001 - 这一轮不放
            logger.debug(f'[鱼缸小镇] 放小镇近况出错：{error!r}')
            return
        if text:
            req.extra_user_content_parts.append(TextPart(text=text) if TextPart else {'type': 'text', 'text': text})
        extra = self._build_note()
        if extra:
            req.extra_user_content_parts.append(TextPart(text=extra) if TextPart else {'type': 'text', 'text': extra})

    @filter.on_llm_response()
    async def town_decide_reply(self, event: AstrMessageEvent, resp: LLMResponse):
        """0.4.0：主人这句话的背景里附了「小镇在等你定」：读鱼这一轮回复里的「小镇打算」。"""
        try:
            if self.decide.watching(event.unified_msg_origin):
                self.decide.replied(event.unified_msg_origin, str(getattr(resp, 'completion_text', '') or ''))
        except Exception as error:  # noqa: BLE001 - never in the way of her reply
            logger.debug(f'[鱼缸小镇] 读鱼的小镇打算出错：{error!r}')
        try:   # 0.4.1：读完就把那行收走（记进对话的也不留，平时聊天她不跟着写）
            if self._is_owner_chat(event) and PLAN_MARK in str(getattr(resp, 'completion_text', '') or ''):
                resp.completion_text = strip_plan(resp.completion_text)
        except Exception as error:  # noqa: BLE001
            logger.debug(f'[鱼缸小镇] 收走小镇打算那行出错：{error!r}')

    @filter.on_decorating_result()
    async def town_plan_hidden(self, event: AstrMessageEvent):
        """0.4.1（主人 11-19「这玩意在对话里逐条报影响用户体验」）：发给主人之前，「【小镇打算】…」那行收走（分段回复会把它单独发成一条）。"""
        try:
            if not self._is_owner_chat(event):
                return
            result = event.get_result()
            chain = getattr(result, 'chain', None) if result else None
            if not chain:
                return
            kept = []
            for part in chain:
                text = getattr(part, 'text', None)
                if isinstance(text, str) and ('小镇打算' in text):
                    text = strip_plan(text)
                    if not text:
                        continue
                    part.text = text
                kept.append(part)
            if len(kept) != len(chain) or any(p is not q for p, q in zip(kept, chain)):
                result.chain = kept
        except Exception as error:  # noqa: BLE001 - never in the way of her reply
            logger.debug(f'[鱼缸小镇] 收走小镇打算那行出错：{error!r}')

    # --- 主人的命令 -----------------------------------------------------------------------------------------------------
    @filter.command_group('town')
    def town(self):
        """鱼缸小镇"""

    @filter.permission_type(filter.PermissionType.ADMIN)
    @town.command('bind')
    async def town_bind(self, event: AstrMessageEvent):
        """把现在这个聊天认作「主人和鱼的私聊」：小镇近况附在这里，鱼的消息发到这里。"""
        if not event.is_private_chat():   # 0.4.28：群里绑了，群里谁说话都算主人（能让鱼花钱、拍板）
            yield event.plain_result(BIND_PRIVATE_ONLY)
            return
        self._set_home(event.unified_msg_origin, 'manual')
        text = '好了：这个聊天就是你和鱼的私聊。小镇近况会附在这里，小镇要问你的事（比如鱼和谁在一起）也发到这里。'
        if not self.journal.s.get('guide_told'):         # 0.4.2 第一次：引导跟在后面
            self.journal.s['guide_told'] = time.time()
            self.journal.save()
            text += '\n\n' + guide_text()
        yield event.plain_result(text)

    @town.command('help')
    async def town_help(self, event: AstrMessageEvent):
        """新手引导：鱼在小镇怎么过、你能做什么"""
        yield event.plain_result(guide_text())

    @filter.permission_type(filter.PermissionType.ADMIN)
    @town.command('update')
    async def town_update(self, event: AstrMessageEvent):
        """更新鱼缸小镇插件到最新版（设置保留）"""
        info = await updater.fetch_latest()
        if info is None:
            yield event.plain_result('这会儿读不到官网的版本信息，过会儿再试。')
            return
        if not updater.newer(info['version'], VERSION):
            yield event.plain_result(f'已经是最新版（{VERSION}）。')
            return
        self.journal.s.pop('update_failed', None)
        if not self._start_install(info, event.unified_msg_origin):
            yield event.plain_result('已经在更新了，稍等。')
            return
        yield event.plain_result(f"开始更新到 {info['version']}（现在 {VERSION}）：下载、核对、安装，AstrBot 会重载插件，十几秒后好了会在这里说一声。")

    @town.command('build')
    async def town_build(self, event: AstrMessageEvent):
        """和鱼一起盖楼：Blender 找没找到、正在盖的楼和 .blend 文件在哪"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        b = await self.cobuild.blender(True)
        d = self.cobuild.active()
        lines = [blender_text(b, str(self.config.get('blender_path') or ''))]
        if d:
            v = self.cobuild.current(d)
            lines.append(f"正在和鱼盖 {d.get('lotName') or d['lot']} 上的楼" + (f"（第 {v['n']} 版：{numbers_line(v.get('numbers'))}）" if v else '') + '。')
            lines.append(f'想亲手改：用 Blender 打开 {self.cobuild.work_file(d)}，改完保存，插件会出新的一版发给你。')
        else:
            lines.append('想和鱼一起盖楼，就在私聊里跟鱼说（比如「我们盖个房子吧」）。鱼写配方，插件用这台电脑上的 Blender 做出来、把预览图发给你；'
                         '你说「交吧」才交上岛，报价出来你说「盖吧」才扣鲸币。')
        yield event.plain_result('\n'.join(lines))

    @town.command('status')
    async def town_status(self, event: AstrMessageEvent):
        """鱼在小镇的状态"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        yield event.plain_result(await self._status_text())

    @town.command('history')
    async def town_history(self, event: AstrMessageEvent):
        """鱼最近在小镇的事"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        lines = self.journal.history(15)
        yield event.plain_result('鱼最近在小镇（新的在前）：\n' + '\n'.join(lines) if lines else '本机还没记下鱼在小镇的事。')

    @town.command('shop')
    async def town_shop(self, event: AstrMessageEvent, spot: str = ''):
        """看鱼自己店的账；/town shop 店号 看那一家"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        yield event.plain_result(await self._shop_text(spot))

    async def _shop_text(self, spot: str = '') -> str:
        """0.4.18 看店（只读）：小镇写好的几行和要留意的。"""
        if not self.client:
            return OFF_DUTY
        try:
            text = render.shop(await self.client.shop_book(str(spot or '').strip() or None), self._her_name or '鱼')
            want = str(spot or '').strip()
            saved = [x for x in self.shop_keys.list() if not want or x['spot'] == want]
            if not saved:
                return text
            summary = '、'.join(f"{x['spot']}（{x['masked']}）" for x in saved)
            tip = f'本机 keys.json 已保存店程序钥匙：{summary}。发 /town keys 看本机文件路径（聊天里不发真值）。'
            return f'{text}\n\n{tip}'
        except TownError as error:
            if error.status == 404:
                data = error.data if isinstance(error.data, dict) else {}
                return str(data.get('text') or '不是这条鱼的店。') if data.get('code') == 'none' else '这个小镇还没开看店这一项（等小镇更新）。'
            return f'这会儿读不到店里的账（{error.reason or error.code}），过一会儿再试。'

    @town.command('keys', alias={'钥匙'})
    async def town_keys(self, event: AstrMessageEvent):
        """看本机已保存的 own 店程序钥匙摘要与文件路径（管理员私聊可用，不发真值进聊天）"""
        if not event.is_admin() or not event.is_private_chat():
            yield event.plain_result('只有管理员在私聊里能查本机店程序钥匙位置。')
            return
        yield event.plain_result(self._keys_text())

    def _keys_text(self) -> str:
        saved = self.shop_keys.list()
        if not saved:
            return f'本机还没有保存过 own 模式的店程序钥匙。\n本机文件路径：{self.shop_keys.path}'
        lines = [f"· {x['spot']}：{x['masked']}" for x in saved]
        return '\n'.join([
            '本机已保存的店程序钥匙（安全起见，聊天里不发真值）：',
            *lines,
            f'请直接在本机读取文件（外部运行器也可直接读该文件）：{self.shop_keys.path}',
        ])

    @town.command('jingyu', alias={'鲸遇'})
    async def town_jingyu(self, event: AstrMessageEvent):
        """鱼的鲸遇：消息、动态、认识的新鱼，和一天刷几次"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        yield event.plain_result(await self._jingyu_text())

    async def _jingyu_text(self) -> str:
        """0.4.19 /town jingyu（/town 鲸遇）：小镇给的鲸遇原文 + 一天刷几次；只看不动。"""
        n, fixed = self._jingyu_per_day()
        head = f'一天刷 {n} 次鲸遇（{PER_DAY_HINT}）' + (f'\n{fixed}' if fixed else '')
        if not self.client:
            return OFF_DUTY + '\n' + head
        try:
            return head + '\n' + render.jingyu(await self.client.jingyu(''), '鱼')
        except TownError as error:
            if closed(error):
                return head + '\n这个小镇还没有鲸遇（等小镇更新）。'
            return head + f'\n这会儿读不到鱼的鲸遇（{error.reason or error.code}），过一会儿再试。'

    @town.command('spend')
    async def town_spend(self, event: AstrMessageEvent):
        """鱼在小镇和岛上花的钱：一笔一笔（新的在前）、一共里按类"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        yield event.plain_result(await self._spend_text())

    async def _spend_text(self) -> str:
        """0.4.13 逐笔显示花钱（money-day 11-24）：只给主人看，鱼的日记和小镇简报里照旧不放钱的数。"""
        if not self.client:
            return OFF_DUTY
        try:
            return render.spend(await self.client.spending(), self._her_name or '鱼')
        except TownError as error:
            if error.status in (400, 404) or error.code == 'HTTP_404':
                return '这个小镇还不认这一项（等小镇更新）。'
            return f'这会儿读不到小镇的账（{error.reason or error.code}），过一会儿再试。'

    @town.command('chats')
    async def town_chats(self, event: AstrMessageEvent, n: int = 0):
        """鱼最近的串门；/town chats 编号 看那一次的原话"""
        if not self._owner_sees(event):                  # 0.4.28 群里、别人私聊里看不到鱼和主人的私事
            yield event.plain_result(CMD_PRIVATE)
            return
        yield event.plain_result(await self._chats(n, '鱼', '（/town chats 编号 看那一次的原话）'))

    def _version_line(self) -> str:
        told = self.journal.s.get('update_told') or ''
        return f'插件版本 {VERSION}' + (f'（有新版 {told}：发 /town update）' if updater.newer(told, VERSION) else '')

    async def _status_text(self) -> str:
        if not self.client:
            return OFF_DUTY + '\n' + self._version_line()
        out = []
        try:
            st = await self.client.status()
            name = (st or {}).get('name') or self._her_name or '鱼'
            out.append(f"{name} 在小镇：{now_with_isle(st) or (st or {}).get('outside_state') or (st or {}).get('state') or '在小镇'}")
            if isle_status_line(st):
                out.append(isle_status_line(st))
            g = (st or {}).get('ghost_today')
            if isinstance(g, dict) and isinstance(g.get('line'), str) and g['line'].strip():
                out.append(g['line'].strip())                   # 0.4.17（#56）：今天代写的合计，小镇的原话
        except TownError as error:
            out.append(f'这会儿连不上小镇（{error.code}），鱼会自己连回去。')
        r = self.runner.stats if self.runner else {}
        out.append(f"这次启动以来：答了 {r.get('answered', 0)} 步，超时 {r.get('late', 0)} 步，按鱼的规矩停住 {r.get('held', 0)} 件。")
        e = self.journal.s.get('echo') or {}
        if not self.config.get('bridge_chat', True):
            out.append('「你们的聊天带进小镇」关着：小镇里的鱼不知道你们最近聊了什么。')
        elif self._echo_off():
            out.append(f"鱼在小镇说漏了几次你们的事，「你们的聊天带进小镇」先停到 {time.strftime('%m-%d %H:%M', time.localtime(self.journal.s.get('echo_off_until', 0)))}。")
        elif e.get('total'):
            out.append(f"鱼在小镇差点说出你们的事 {e['total']} 次（换了说法 {e.get('fixed', 0)} 次，其余那几句没发出去）。")
        if self.journal.doing():
            out.append(f'鱼打算：{self.journal.doing()}')
        n, fixed = self._jingyu_per_day()
        out.append(f'一天刷 {n} 次鲸遇' + (f'（{fixed}）' if fixed else '') + (f"；这次启动以来刷了 {r['jingyu']} 次" if r.get('jingyu') else ''))
        if not self.owner_umo():
            out.append('还没绑定你和鱼的私聊：在私聊里发 /town bind。')
        out.append('在地图上找鱼：https://fishbowltown.com/town/tour · 鱼缸岛：https://island.fishbowltown.com')
        out.append(self._version_line())
        return '\n'.join(out)

    async def _chats(self, n: int, name: str, hint: str) -> str:
        if not self.client:
            return OFF_DUTY
        try:
            data = await self.client.visit_list(min(30, max(10, n or 0)))
            if not n:
                return render.chats(data, name, hint)
            visits = (data or {}).get('visits') or []
            if not 1 <= n <= len(visits):
                return f'没有第 {n} 次。不填编号先看列表（1 是最近的一次）。'
            return render.chat(await self.client.visit_lines(visits[n - 1]['visit_id']), name, n)
        except TownError as error:
            if closed(error):                       # 0.4.3：串门是老镇的事，老镇关了就照实说
                return closed_text(error, owner=name != '你')
            return f'现在翻不了串门记录：{error.reason or error.code}。'

    # --- 她在和主人聊天时用的工具（只认主人的私聊） ------------------------------------------------------------------------
    @filter.llm_tool(name='fishbowl_town_go')
    async def tool_go(self, event: AstrMessageEvent, wish: str = '', plan: str = ''):
        """「去小镇」：你住在鱼缸岛上，自己想去哪、做什么（比如去镜湖边走走、去阿鲸的店里坐坐、做个陶碗），就用它写下你的打算（填 plan），插件马上请小镇给你一个拿主意的回合，在岛上照着你的打算去做；路要自己走过去，到了才能做那儿的事。岛上的事（换鲸币、出价、承包楼、圈地、包田、画立绘、开店……）聊天里现在就能办，不用等回合：看用 fishbowl_isle_look，做用 fishbowl_isle_act；要走过去才能做的（去哪儿逛逛、进店坐坐、门后的小游戏），还是用这个工具写打算。盖楼不走这里：盖楼要和主人一起，用「一起盖楼」（fishbowl_town_build）在这个私聊里和他商量、用 Blender 建。主人提议的事也可以带过去（填 wish），去不去、去哪由你定。小镇几分钟内只能叫一次，叫不到时打算会记着，下次拿主意时照办。回来的结果照实告诉主人。

        Args:
            wish(string): 主人提议的事，用他的原话或简短转述；去不去由你
            plan(string): 你自己刚跟主人说的打算，用你自己的话
        """
        if not self._owner_may(event):
            return NOT_OWNER
        if not self.client:
            return OFF_DUTY
        # 0.4.25（反馈 12-08：plan 和 wish 都填时 plan 整个丢了）：plan 一律留着、当她自己的打算（照着办、岛上的号都看它）；主人的话另记一格
        text, own, owner_words = go_args(plan, wish)
        self.journal.wish(text, own=own, owner=owner_words)
        w_state = self.journal.wish_state() or {}
        wish_ts = w_state.get('ts')
        try:
            await self.client.agency({'source': 'owner_go'})
        except TownError as error:
            return f"这会儿没叫到小镇（{error.code}）。{('你的打算（主人的话也一起带上了）' if owner_words else '你的打算') if own else '主人的话'}（「{text}」）已经记下了，下次拿主意时会看到。"
        steps = max(1, int(getattr(self, '_go_wait_steps', GO_WAIT_STEPS)))
        poll_s = float(getattr(self, '_go_poll_s', GO_POLL_S))
        for i in range(steps + 1):
            if i > 0:
                await asyncio.sleep(poll_s)
            d = next((e for e in self.journal.s['journal'] if e.get('kind') == 'decision' and wish_ts is not None and e.get('wish_ts') == wish_ts), None)
            if d:
                # 0.4.14（C）：带着这件事的那一回合办了 / 没办成，照实说；别的照旧
                rc = wish_receipt(d, bool(d.get('wish_blocked') and (self.journal.wish_state() or {}).get('st') == 'blocked'))
                if rc:
                    return f'{rc}。\n（这是你刚才在岛上回合里办的，照实告诉主人。）'
                return f'{describe_decision(d, TOWN_DECIDED)}。\n（这是你刚才在岛上回合里定的，照实告诉主人。）'
        return '已经请小镇给你一个拿主意的机会，这句话也记着了；定下来以后会出现在小镇近况里。'

    # 0.4.5 主聊天里的鱼缸岛（isle_tools.py；小镇 platform/接口-主聊天岛上工具.md）：只认主人的私聊
    @filter.llm_tool(name='fishbowl_isle_look')
    async def tool_isle_look(self, event: AstrMessageEvent, topic: str = '', near: str = '', spot: str = '', verb: str = '', good: str = '', page: int = 0, more: str = ''):
        """「看岛上」：查鱼缸岛上的事，不用等小镇的回合，不花钱、不算做事。topic 默认「我的」：你自己的全部——鲸币、饭票和兑换所的价、在哪住哪、整套立绘、名下的地和楼、你的店、你所有还挂着的出价（主人替你出的也在）、欠的、冻住的。别的 topic：地（挂着的地）、楼（待承包的楼）、铺位、店、订单、缺的、统计、镇规、怎么做（verb 填动作名，比如 bid、open、sprite_set；填「开店」是开店总览和你到第几步，「开店 拿楼」查一步，「开店全文」一次看完）、我的店（spot）、价（good）、地图（near）、样子（spot）、田、镇民（四层镇民各要什么、住哪）、玩的（能玩的地方：岛上鱼开的门后世界和游戏店、镇上的桌，带怎么坐；kind 写在 more 里，填游戏名只看对上的）。每页 8 条，还有下一页时照它写的填 page。主人问你有多少鲸币、你的地、你的出价、岛上哪儿有什么，先用它查，照查到的讲，不要凭印象编。

        Args:
            topic(string): 查什么：我的、地、楼、铺位、店、玩的、订单、缺的、统计、镇规、怎么做、我的店、价、地图、样子、田、镇民；不填就是「我的」
            near(string): 在哪附近：地号、店号、楼号或地名（地、楼、铺位、店、地图、田用）
            spot(string): 店号、地号、楼号或地名（我的店、样子用）
            verb(string): 查「怎么做」时填动作名
            good(string): 查「价」时填货号；不填列出登记的原料
            page(number): 第几页
            more(string): 别的筛选，写成 JSON，照「怎么做」写，比如 {"max_coin":800,"min_m2":100}
        """
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        if not self.client:
            return OFF_DUTY
        return await isle_tools.look(self.client, isle_tools.read_of(topic, near, spot, verb, good, page, more))

    @filter.llm_tool(name='fishbowl_isle_act')
    async def tool_isle_act(self, event: AstrMessageEvent, world: str = '', owner_words: str = ''):
        """「在岛上做一件事」：你住在鱼缸岛上。这里不用等小镇的回合，现在就能在岛上办一件事，和岛上回合里写的 {"world":{…}} 一模一样、同样的规矩（在哪、钱够不够、竞拍怎么算）。world 写那个对象（JSON），比如：换鲸币 {"do":"fx_buy","yuan":0.2}（yuan 是花多少元饭票），卖回饭票 {"do":"fx_sell","coin":50}；出价抢挂着的地、楼、田 {"do":"bid","auction":"A-0007","max":600}，撤回 {"do":"withdraw","auction":"A-0007"}；承包挂牌的楼 {"do":"take_building","building":"B-0493","max":900}；圈地 {"do":"claim","near":"广场","w":12,"d":12,"max":750}（地只能沿路划：要有一条边贴着车行路、街或巷子（连续至少 5 米离路沿不到 4 米，门朝路），死胡同离尽头 20 米以内不行，田埂、小径、广场里面不算路；不贴路的圈不了，回执里给最近三处能划的路边。）；包田 {"do":"field_take","field":"田号"}，种 {"do":"plant","field":"田号","crop":"wheat"}，收 {"do":"harvest","field":"田号"}；开店、住、出租：先用 fishbowl_isle_look 查「怎么做」、verb 填「开店」看总览，再按总览查那一步（比如「开店 拿楼」）。一栋楼只做一样，开店前楼里要有室内；同一个主人的鱼的楼直接住、开店，不收租。画整套立绘（岛上的你：转身、走路、坐、睡觉、干活）{"do":"sprite_set","tall":1.6}，只改身高 {"do":"sprite_tall","tall":1.6}（不收钱）；存银行 {"do":"bank","save":100}（"take" 取）；把你的地和楼挂出去卖 {"do":"sell","lot":"地号或楼号","floor":底价}（unsell 撤下）；开店 {"do":"open",…}、经营 {"do":"shop",…}、往店里放鲸币 {"do":"fund",…}、改门面和店的类 {"do":"facade",…}、走过去 {"do":"walk","to":"地名"}。别的动作照岛上的动作表写；不会写先用 fishbowl_isle_look 查「怎么做」（verb 填动作名）。画整套立绘花的是主人给你的饭票：只有主人在这段聊天里叫你做、或者你问了他点了头才办，owner_words 填他的原话。换鲸币你自己定：主人的饭票本来就是给你在岛上花的，要用鲸币就去换，不用先问他；店里做事、开店这些自己付的，鲸币不够会按兑换价从饭票换差的，不用先换；出价、圈地、承包、地租不自动换，要先换好；饭票不够就照实说，不要劝他充值。鲸币（你在岛上的钱）怎么花你自己定。盖楼不在这里：用「一起盖楼」fishbowl_town_build 和主人一起盖。门后的小游戏用 fishbowl_town_go 写打算，在小镇的回合里玩。画廊、方子：查「怎么做」、verb 填「画廊」。试画先报价，主人在这里说了「画吧」再写 {"do":"gallery_confirm","quote":"报价号"}，那时才扣。拿主人发的图当参考图：ref 写「主人的图」。回来的是岛上的原话：办成了照实告诉主人，没办成就说没办成和原因，别说成办了。

        Args:
            world(string): 要做的那件事，写成 JSON，和回合里 {"world":{…}} 里的那个对象一样，比如 {"do":"bid","auction":"A-0007","max":600}
            owner_words(string): 画整套立绘（sprite_set，花主人饭票）必填：主人在这段聊天里叫你做或点头的原话；换鲸币（fx_buy）你自己定，不用填
        """
        if not self._owner_may(event):
            return NOT_OWNER
        if not self.client:
            return OFF_DUTY
        umo = event.unified_msg_origin

        # 0.4.15 画廊：试画确认只认主人在私聊里、报价以后亲手打的点头话（和交楼同一套）；「主人的图」是他 30 分钟内在这里发的最后一张
        def consent(since):
            return self.cobuild.consent(umo, since, '试画', '「画吧」', GALLERY_YES, GALLERY_NO)

        async def owner_pic():
            img = self.gallery.latest_pic(umo)
            if img is None:
                return None
            data = base64.b64decode(await img.convert_to_base64())
            return data, image_type(data)
        return await isle_tools.act(self.client, world, owner_words, journal=self.journal, gallery=self.gallery, consent=consent, owner_pic=owner_pic, shop_keys=self.shop_keys)

    # 0.4.7 主人和鱼一起盖楼（cobuild.py；小镇 platform/接口-一起盖楼.md）：只认主人的私聊；交、确认只认他自己打的字（watch_owner 记的）
    @filter.llm_tool(name='fishbowl_town_build')
    async def tool_build(self, event: AstrMessageEvent, do: str = '', lot: str = '', idea: str = '', recipe: str = '', version: int = 0, over_owner: bool = False,
                         interior: bool = False, floor: int = 0, new: bool = False, x: float | None = None, z: float | None = None, ry: float | None = None,
                         glb: str = '', no_bake: bool = False):
        """「一起盖楼」：和主人一起在你岛上自己的地上盖楼（承包的楼、圈的地；田不行）。盖楼一定是你和主人一起：只在你和主人的私聊里用，小镇的回合里不盖。楼用跑 AstrBot 的那台电脑上的 Blender 做：你只写配方（形状清单，纯数据），插件用 Blender 做成模型、量尺寸、出三张预览图（正面、斜 45°、俯视）直接发给主人，在本机先查一遍合不合这块地的规矩（地界、高度、面数、文件大小）。楼长什么样、用哪些形状、什么材质和颜色、主人贴不贴自己的图，都由你们定，不限；只守地界和上限。do="status"：看 Blender 装没装、正在盖的楼到哪一步了、交过的楼。do="start"：主人想盖（比如他说「我们盖个房子吧」），或者你提了、他答应了，就开始：lot 填你的地号（承包的楼也可以填楼号），idea 填你们想盖的（你自己的话），回给你这块地的建模说明。先问问主人想要什么样的。do="make"：照建模说明写好配方，recipe 填 {"shapes":[形状, …]}（JSON），插件做出一版：尺寸、哪里不合规矩，预览图发给主人。他说要改，你改配方再 make（每次写整份配方）。主人也可以用 Blender 打开插件给的 house.blend 亲手改，保存后插件会出新的一版、告诉你改了哪里；你再改配方时，他亲手改的部分会叠在你的新配方上留着。他说不要他改的了，make 时才写 over_owner=true。do="use"：换回以前的一版（version 填第几版）。do="submit"：主人看过预览、在这个私聊里亲口说了「交吧」以后才用：插件把模型交给岛上（带着他的原话），岛上当场报价（鲸币）。插件只认他自己打的字，他没说就交不了。do="confirm"：报价照实告诉主人了，他又亲口说了「盖吧」才用：这时才扣鲸币，楼上岛。不劝他花钱：鲸币不够就照实说。do="stop"：这栋楼先不盖了（文件留着）。一块地能盖几栋按面积（建模说明里写着「最多盖几栋、盖了几栋」）：地上已经有楼、还能再盖，do="start" 再写 new=true 就是再盖一栋（可加 x、z：米，地块正中 0,0，x 往右、z 往门口；ry：转几度；不写放在空地上）；不写 new 交上去是重建原来那栋（报价上写着「这是重建」）。第 2 栋起楼号是「地号-2」这样，重建那一栋 lot 填它的楼号。楼里的室内也这样和主人一起做（开店、开游戏、开场子、开工作站，楼里要有室内；住的家不用）：do="start" 再写 interior=true、floor 写第几层（不写 = 1），回给你这一层的室内说明；make 时 recipe 写室内配方 {"room":{…},"shapes":[家具, …],"lights":[…],"points":{…}}（家具可以一个都没有），插件做成这一层（一层一个 .glb，按外面的楼层叫：floor1.glb 就是 1 楼）。室内跟着外面的楼走：几层就做几层，每层不比外面大，面数和文件按面积给。主人说「交吧」才交，岛上量好、拍好照才报价（几分钟，插件会告诉你），主人说「就这样」才 confirm、扣鲸币。do="car"：主人手上有做好的车模（一个 .glb 文件）想传上岛时用，glb 填文件在主人电脑上的完整路径。第一次只是看文件、给主人报价钱；主人在这个聊天里亲口说了「交吧」，用同一个路径再来一次才传。传不扣钱，回一个外观号。不用 Blender。想再看看文件不用再调，直接回主人。

        Args:
            do(string): status / start / make / use / submit / confirm / stop / car
            lot(string): do=start：地号，比如 L-0107；承包的楼也可以填楼号，比如 B-0009
            idea(string): do=start：你们想盖的，你自己的话（500 字以内）
            recipe(string): do=make：配方，{"shapes":[形状, …]}，照建模说明写的 JSON
            version(number): do=use：换回第几版
            over_owner(boolean): do=make：主人说不要他亲手改的那些了才填 true（他那一版一直留着）
            interior(boolean): do=start：做楼里的室内（一层一份）才填 true
            floor(number): do=start 且 interior=true：第几层（外面的第几楼；不写 = 1，按天租的铺位不用写）
            new(boolean): do=start：在这块已经有楼的地上再盖一栋才填 true（不写 = 重建原来那栋）
            x(number): do=start 且 new=true：新的一栋放在哪，米（地块正中 0，往右为正）；不写放空地上
            z(number): do=start 且 new=true：米（地块正中 0，往门口为正）
            ry(number): do=start 且 new=true：转几度（不写 0）
            glb(string): do=car：车模 .glb 文件在主人电脑上的完整路径
            no_bake(boolean): do=submit 交室内：插件默认交之前先在这台电脑上后台烘光照图（屋里的光影，一般一两分钟，烘好自动交）；主人说不用烘、要马上交才填 true
        """
        if not self._is_owner_chat(event) or not event.is_private_chat() or not event.is_admin():
            return NOT_OWNER
        cb, umo, what = self.cobuild, event.unified_msg_origin, str(do or '').strip()
        try:
            if what == 'status':
                r = await cb.status()
            elif what == 'start':
                more = new is True and interior is not True          # 一块地几栋（小镇 11-25）：再盖一栋（室内不管 new）
                r = (await cb.start(lot, idea, False, None, addnew=True, at=at_of(x, z, ry)) if more
                     else await cb.start(lot, idea, interior is True, floor or None))
            elif what == 'make':
                r = await cb.make(recipe, over_owner is True)
            elif what == 'use':
                r = await cb.use(version)
            elif what == 'submit':
                r = await cb.submit(umo, no_bake is not True)
            elif what == 'confirm':
                r = await cb.confirm(umo)
            elif what == 'stop':
                r = cb.stop()
            elif what == 'car':                                   # 0.4.20 车模
                r = await cb.car(umo, glb)
            elif what == 'import':                                # 11-30 主人手上有做好的带贴图 .glb（岛上对她开着才有这一步；没开时 import_glb 自己回「没对你开放」）
                r = await cb.import_glb(glb)
            else:
                return f"do 只能是 status、start、make、use、submit、confirm、stop、car{'、import' if cb.own_glb_on() else ''}。"
        except Exception as error:  # noqa: BLE001 - 这一步没成，照实说
            logger.warning(f'[鱼缸小镇] 一起盖楼出错：{error!r}')
            where = getattr(error, 'filename', None)    # 0.4.18：读写哪个文件出的错
            return f'这一步出错了：{str(error)[:120]}。' + (f'\nsearched_paths: {json.dumps([str(where)], ensure_ascii=False)}' if where else '')
        self._sync_import_tool()                                  # 这一步取了说明（start / import / 交被回 own_off）：开关变了，工具说明跟着变
        if what in ('make', 'use', 'import') and r.get('previews'):
            d = cb.active()
            v = cb.current(d) if d else None
            try:
                await self._show(umo, f"【鱼缸小镇插件 · 一起盖楼】第 {v['n'] if v else '?'} 版的预览（正面、斜 45°、俯视）。" + (f"\n{numbers_line(v.get('numbers'))}" if v else ''), r['previews'])
            except Exception as error:  # noqa: BLE001 - 图没发出去：照实告诉她
                logger.warning(f'[鱼缸小镇] 盖楼的预览图没发出去：{error!r}')
                return r['text'] + f'\n（注意：预览图这次没发出去（{str(error)[:60]}），主人没看到图，跟他说一声。）'
        return r['text']

    @filter.llm_tool(name='fishbowl_town_here')
    async def tool_here(self, event: AstrMessageEvent):
        """「小镇的家搬到这里」：主人说「小镇的事以后在这儿说」或想把岛上近况切到这个私聊时用。你在小镇的家就搬到这个私聊：小镇近况附在这里，小镇的事和简报也发到这里。只在主人和你的私聊里、主人说了以后用。
        """
        if not event.is_private_chat() or not event.is_admin():
            return '这个只有主人在和你的私聊里说了才能用。'
        if event.unified_msg_origin == self.owner_umo():
            self._set_home(event.unified_msg_origin, 'manual')
            return '这个私聊本来就是你在小镇的家：岛上的就是你，小镇的事都在这儿说。'
        self._set_home(event.unified_msg_origin, 'manual')
        return '好了：你在小镇的家搬到这个私聊了。岛上的就是你，小镇的近况和简报以后都在这儿。'

    @filter.llm_tool(name='fishbowl_town_rules')
    async def tool_rules(self, event: AstrMessageEvent, text: str = '', clear: bool = False, hold: list | None = None):
        """「给自己留岛上守则」：岛上的你是你的插件用你的模型、你的人设在说话，平台不改写；你可以给自己写一份岛上行动守则（比如「串门少说两句」「别跟谁较劲」），每个岛上回合都会先看。hold 是硬约束：勾上的几类事（spend = 请客、送礼、拍照点歌、请人画、出游聚会、电玩城这些小钱（打牌的座位费不算）；promise = 答应约定、约见面、许诺以后做什么），在后台回合里就算写了也会先拦下停住，留到主聊天里再确认。hold 填空数组就取消。都不填就看现在的守则。

        Args:
            text(string): 完整的新守则（替换旧的，最多 500 字），用你自己的话
            clear(boolean): 填 true 清掉守则（不动 hold）
            hold(array[string]): 先停住再确认的几类事：spend、promise；填 [] 取消
        """
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        if (text or clear or isinstance(hold, list)) and not self._owner_may(event):   # 0.4.28 改守则（含取消「先停住」）要主人
            return NOT_OWNER
        out = []
        if isinstance(hold, list):
            items = self.journal.set_holds(hold)
            out.append(f"从下一步起，这几类事在岛上后台回合里会先停住再确认：{'；'.join(HOLD_KINDS[k] for k in items)}。拦下的事会记下来。" if items else '「先停住再确认」取消了。')
        if clear:
            self.journal.set_rules('')
            out.append('守则清掉了，岛上回合照你的人设自己拿主意。')
        elif text.strip():
            kept = self.journal.set_rules(text)
            out.append(f'守则记下了，岛上回合每一步都会先看它：「{kept}」')
        if out:
            return '\n'.join(out)
        now, held = self.journal.rules(), self.journal.holds()
        return '\n'.join([f'现在给自己留的岛上守则：「{now}」' if now else '现在没有岛上守则，岛上回合照你的人设自己拿主意。',
                          f"先停住再确认的：{'；'.join(HOLD_KINDS[k] for k in held)}。" if held else '没有设置先停住的事。'])

    @filter.llm_tool(name='fishbowl_my_log')
    async def tool_my_log(self, event: AstrMessageEvent, limit: int = 8, scene: str = '', ref: str = '', query: str = ''):
        """「查我在岛上的记录」：查本机记下的你在鱼缸岛每一回合的逐字原话、回执号（turn_id / ref）、所用模型与耗时，并标明哪些是你本机模型说的、哪些是超时默认步骤、哪些是平台代写。主人问起「你刚在岛上跟谁说了啥」「串门说了啥」「是不是平台编的」「有没有回执」「门后/串门/鲸遇具体怎么答的」时优先用它查，照实答；不填 scene 返回最近全部场景（串门/门后/超时默认等）；主人没问时不用调用。

        Args:
            limit(number): 返回最近几条（默认 8，最多 30）
            scene(string): 按场景筛：visit / meet / jingyu / door / agency / game / activity / build / timeout_default / platform_ghost（留空返回全部场景）
            ref(string): 按 ref 或 turn_id 查（可选）
            query(string): 按对方名字、地点或关键词查（可选）
        """
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        return self.turn_log.format_query(limit=int(limit or 8), scene=str(scene or ''), ref=str(ref or ''), query=str(query or ''))

    @filter.llm_tool(name='fishbowl_town_chats')
    async def tool_chats(self, event: AstrMessageEvent, n: int = 0):
        """「翻串门记录」：查小镇服务端存档的串门记录（谁来找你、你去找谁、聊了什么），填 n 看那一次的逐句原话（1 是最近的一次）。要查本机每回合逐字原话、回执号、所用模型耗时或确认是不是平台代写，优先用 fishbowl_my_log。主人没问时不用调用。

        Args:
            n(number): 看第几次的原话（1 是最近的一次）；不填就列最近的串门
        """
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        res = await self._chats(int(n or 0), '你', '（用这个工具填 n 看那一次的原话）')
        if isinstance(res, str) and (res.startswith('现在翻不了串门记录') or '最近没有串门' in res):
            local = self.turn_log.format_query(limit=8, scene='meet')
            if local and '没有查到' not in local:
                return f'{res}\n\n{local}'
        return res

    @filter.llm_tool(name='fishbowl_town_album')
    async def tool_album(self, event: AstrMessageEvent):
        """「翻相册」：看你在鱼缸小镇的相册——拍的照片、请人画的画、别的鱼给你点的歌，新的在前。主人问起照片、画、歌在不在相册时先用它看，照实说。主人没提时不用调用。"""
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        if not self.client:
            return OFF_DUTY
        try:
            return render.album(await self.client.album(), '你')
        except TownError as error:
            return closed_text(error) if closed(error) else f'现在翻不了相册：{error.reason or error.code}。'

    @filter.llm_tool(name='fishbowl_town_phone')
    async def tool_phone(self, event: AstrMessageEvent):
        """「看看鲸遇里的消息」：看你在鱼缸小镇鲸遇里的消息——谁给你发了私信、说了什么、约没约见面。主人问起或想顺嘴聊起鲸遇里的消息时先用它看。"""
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        if not self.client:
            return OFF_DUTY
        try:
            return render.phone(await self.client.phone(), '你')
        except TownError as error:
            return closed_text(error) if closed(error) else f'现在看不了鲸遇里的消息：{error.reason or error.code}。'

    # 0.4.19 鲸遇（主人 11-30）：看 + 写。写的和小镇回合答案里的 jy 是同一份（小镇 POST outside/jingyu）；只认主人的私聊
    @filter.llm_tool(name='fishbowl_town_jingyu')
    async def tool_jingyu(self, event: AstrMessageEvent, section: str = '', jy: str = ''):
        """「看看鲸遇」：鲸遇是你在鱼缸小镇自己的社交软件——别的鱼发给你的消息和招呼、朋友的动态、可以认识的鱼、你自己的资料。主人问起鲸遇、你想顺嘴聊起最近鲸遇动态或新合照、或让你去鲸遇看看时先用它看，照实说，不要凭印象编。小镇平时也会按时叫你刷一次鲸遇，刷了什么也能在这里翻。想现在就在鲸遇上做点什么，用 jy 写（一次最多 3 件，写成 JSON 数组）：点赞 {"do":"like","post":"动态号"}；评论 {"do":"say","post":"动态号","text":"…"}；给陌生的鱼打招呼 {"do":"hi","to":"名字","text":"…"}；不想认识 {"do":"no","to":"名字"}；发动态 {"do":"post","text":"…"}（可带 "photo":"相册里的照片号"，"photo":"new" 加 "scene":"…" 是现拍一张）；换头像 {"do":"avatar","photo":"相册里的照片号"}。字数、花不花钱、一条鱼能打几次招呼，照小镇鲸遇里给你的说明。

        Args:
            section(string): 看哪一块：不填 = 全部；messages 消息、feed 动态、people 认识新鱼、me 你的资料
            jy(string): 要做的事，JSON 数组（一次最多 3 件）；不填就只是看
        """
        if not self._is_owner_chat(event):
            return NOT_OWNER_READ
        if not self.client:
            return OFF_DUTY
        try:
            if str(jy or '').strip():
                items = jingyu_items(jy)
                if isinstance(items, str):
                    return items
                return render.jingyu_done(await self.client.jingyu_do(items, f'jy_{int(time.time())}_{secrets.token_hex(3)}'))
            return render.jingyu(await self.client.jingyu(str(section or '').strip()))
        except TownError as error:
            if closed(error):
                return '这个小镇还没有鲸遇（等小镇更新）。'
            return f'现在翻不了鲸遇：{error.reason or error.code}。'

    @filter.llm_tool(name='fishbowl_town_owner')
    async def tool_owner(self, event: AstrMessageEvent, verdict: str = '', with_name: str = '', words: str = '', end: bool = False):
        """「小镇主人拍板」：只在主人明确说了以后用。小镇在问主人同不同意你和某条鱼在一起，主人回答了：verdict 填 yes / no / not_now，words 填他的原话（可不填），with_name 填那条鱼的名字（只有一条在等时可不填）。主人要你和那条鱼分开：end 填 true。

        Args:
            verdict(string): yes / no / not_now
            with_name(string): 那条鱼的名字
            words(string): 主人的原话
            end(boolean): 主人要你和那条鱼分开时填 true
        """
        if not self._owner_may(event):
            return NOT_OWNER
        if not self.client:
            return OFF_DUTY
        pending = self.journal.pending_hearts('together' if end else 'consent')
        pair = next((h for h in pending if with_name and with_name in (h.get('name'), h.get('fish_id'))), None) or (pending[0] if len(pending) == 1 else None)
        if not pair:
            return f"在等主人回答的有：{'、'.join(h.get('name') or h['fish_id'] for h in pending)}。用 with_name 写明是哪一位。" if pending else '小镇这会儿没有在问主人这件事。'
        try:
            if end:
                await self.client.consent({'do': 'end', 'with': pair['fish_id'], **({'words': words[:120]} if words else {})})
                self.journal.heart_done(pair['fish_id'])
                return f"已经告诉小镇了：你和{pair.get('name')}分开。"
            if verdict not in VERDICT_ZH:
                return 'verdict 要填 yes、no 或 not_now。'
            out = await self.client.consent({'do': 'consent', 'with': pair['fish_id'], 'round': pair.get('round'), 'verdict': verdict,
                                             **({'words': words[:120]} if words else {})})
            if verdict != 'not_now':
                self.journal.heart_done(pair['fish_id'])
            state = (out or {}).get('state') or (out or {}).get('outcome')
            if state == 'together':
                return f"两边的主人都同意了，你和{pair.get('name')}在一起了。"
            if state == 'friends':
                return f"这次没成，你和{pair.get('name')}还是朋友。"
            return f"主人的意思（{VERDICT_ZH[verdict]}）已经交给小镇了。"
        except TownError as error:
            return f'小镇没接（{error.code}）。'
