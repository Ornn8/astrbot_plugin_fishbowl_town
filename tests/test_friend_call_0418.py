"""0.4.18（主人 11-28：朋友叫她的回合当场办，不被「两小时内只想一次」挡掉；和 DSH 0.9.22 test/friend-call-0922 同一套）。"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town.chat_decide import NOTE_ASKING, PLAN_MARK, ChatDecide, decided_line  # noqa: E402
from astrbot_plugin_fishbowl_town.journal import Journal  # noqa: E402
from astrbot_plugin_fishbowl_town.prompts import build_turn_prompt  # noqa: E402

START = 1_800_000_000.0


def turn(tid, reasons):
    return {'turn_id': tid, 'kind': 'agency', 'deadline': START + 25,
            'packet': {'purpose': 'agency', 'reasons': list(reasons), 'isle': {'ask': {'type': 'wake'}},
                       'reply': {'format': 'json', 'hint': '{"action":"none"}', 'max_chars': 400},
                       'messages': [{'role': 'system', 'content': '拿主意的规则'},
                                    {'role': 'user', 'content': '{"这会儿": "阿鲸在小茶馆，要不要过去一起？"}'}]}}


def world(tmp_path, *, idle=600, umo='qq:FriendMessage:1'):
    clock = [START]
    j = Journal(tmp_path / 'j.json', now=lambda: clock[0])
    asked = []

    async def ask_main(text):
        asked.append(text)
        return f'好呀\n{PLAN_MARK}去小茶馆'

    d = ChatDecide(j, ask_main=ask_main, home_umo=lambda: umo, idle_s=lambda: idle, config={}, now=lambda: clock[0])
    return d, j, asked, clock


def test_a_friend_call_turn_due_for_the_chat_question_is_answered_at_once(tmp_path):
    async def go():
        d, j, asked, _ = world(tmp_path)
        assert d.route(turn('f1', ['friend_call', 'wake'])) == {'role': 'friend'}
        await asyncio.sleep(0.01)
        assert asked == [] and not j.s.get('chat_decide_at')
        nxt = d.route(turn('f2', ['isle_plan', 'wake']))             # still due: now it is asked
        assert NOTE_ASKING in nxt['answer']
        for _i in range(50):
            if not d.busy:
                break
            await asyncio.sleep(0.01)
        assert len(asked) == 1
    asyncio.run(go())


def test_while_he_is_talking_no_note_is_appended_for_it_and_within_the_two_hours_too(tmp_path):
    d, j, asked, clock = world(tmp_path, idle=5)                     # he is talking: the others would be appended to his words
    assert d.route(turn('f1', ['friend_call', 'wake'])) == {'role': 'friend'}
    assert d.piggy is None and asked == []
    d2, j2, _a, _c = world(tmp_path / 'b')
    j2.s['chat_decide_at'] = START - 30 * 60
    assert d2.route(turn('f2', ['friend_call', 'world'])) == {'role': 'friend'}      # not 「等聊天里的她定」 without wake either
    assert 'answer' in d2.route(turn('x1', ['world']))                                # a turn without the mark is as before
    d2.busy = True
    assert d2.route(turn('f3', ['friend_call', 'wake'])) == {'role': 'friend'}       # while she is being asked


def test_urgent_reasons_keep_their_rules_and_no_main_chat_is_as_before(tmp_path):
    d, *_ = world(tmp_path)
    assert d.route(turn('u1', ['friend_call', 'invited', 'wake'])) == {'role': 'rules'}
    d2, *_ = world(tmp_path / 'n', umo=None)
    assert d2.route(turn('n1', ['friend_call', 'wake'])) is None


def test_the_town_session_hears_a_friend_is_calling_and_her_chat_says_so(tmp_path):
    text = build_turn_prompt(turn('p1', ['friend_call', 'wake']), role='friend')
    text = text if isinstance(text, str) else str(text)
    assert '有朋友叫你' in text and '「这会儿」那一行' in text and '你自己定的时间到了' not in text
    d, j, *_ = world(tmp_path)
    d.after('friend', {'action': 'none', 'note': '过去坐坐'})             # what her chat is told afterwards
    assert '有朋友叫你，小镇那边当场替你定了' in j.report()
    assert decided_line('wake', {'action': 'none'}).startswith('你自己定的时间到了')
