"""0.4.18（协调 11-28，和 DSH test/chat-ask-0922 同一套）：聊天里那一问删掉「这一步不花钱。」；情况超过 1,600 字时「吃喝玩」挪到截断线以内，总长不变。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_fishbowl_town.chat_decide import ask_situation, build_ask, build_note_ask  # noqa: E402

PLAY = {'附近': ['小茶馆：热茶 6、米糕 8', '面摊：阳春面 12'], '玩': ['保龄球馆：打一局 10']}
TAIL = '\n……（后面略）'


def pad(n):
    return '码头边上很热闹，' * n


def dump(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'))


def turn(s):
    body = s if isinstance(s, str) else dump(s)
    return {'turn_id': 'a1', 'kind': 'agency', 'packet': {'reasons': ['wake'], 'messages': [
        {'role': 'system', 'content': '规矩'}, {'role': 'user', 'content': f'【情况】\n{body}\n你想怎么做？'}]}}


def test_the_chat_question_no_longer_says_the_step_costs_nothing():
    ask = build_ask(turn({'现在': '下午'}))
    assert '这一步不花钱' not in ask and '最后单独一行写「【小镇打算】你要做的事」' in ask
    assert '这一步不花钱' not in build_note_ask('岛上的情况')


def test_a_long_situation_keeps_the_whole_eat_and_play_block_inside_the_cut():
    t = turn({'刚才': ['[broke] 计划里一站没办成'], '附近': [pad(150)], '主题镇': {'说明': pad(60), '吃喝玩': PLAY}})
    got = ask_situation(t)
    assert dump(PLAY) in got and got.index('"刚才"') < got.index('"吃喝玩"') and got.count('"吃喝玩"') == 1
    assert len(got) == 1600 + len(TAIL)
    assert '面摊：阳春面 12' in build_ask(t)


def test_already_inside_the_cut_short_or_not_json_is_as_before():
    inside = turn({'吃喝玩': PLAY, '附近': [pad(300)]})
    raw = inside['packet']['messages'][1]['content']
    assert ask_situation(inside) == raw[:1600] + TAIL
    short = turn({'现在': '下午', '主题镇': {'吃喝玩': PLAY}})
    assert ask_situation(short) == short['packet']['messages'][1]['content']
    words = turn(pad(400))
    assert ask_situation(words) == words['packet']['messages'][1]['content'][:1600] + TAIL


def test_a_long_wake_block_before_it_eat_and_play_goes_first():
    got = ask_situation(turn({'刚才': [pad(200)], '吃喝玩': PLAY, '附近': [pad(100)]}))
    assert dump(PLAY) in got and got.index('"吃喝玩"') < got.index('"刚才"')
