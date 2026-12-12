"""Intent routing: deterministic commands must map to the right tool with validated arguments."""

import pytest

from pipo.config import Settings
from pipo.router import math_expression, parse_duration, route
from pipo.tools import build_registry

CASES = [
    # (utterance, kind, name, expected arg subset)
    ("What time is it?", "tool", "get_datetime", {}),
    ("hey pipo what's the date today", "tool", "get_datetime", {}),
    ("what is 12 times 7", "tool", "calculate", {"expression": "12 * 7"}),
    ("calculate 2 to the power of 10", "tool", "calculate", {}),
    ("square root of 144", "tool", "calculate", {"expression": "sqrt(144)"}),
    ("what's 15% of 200", None, None, {}),  # ambiguous phrasing goes to the LLM
    ("open notepad", "tool", "open_app", {"name": "notepad"}),
    ("please open spotify for me", "tool", "open_app", {"name": "spotify"}),
    ("open youtube", "tool", "open_website", {"url": "https://www.youtube.com"}),
    ("open github.com", "tool", "open_website", {"url": "github.com"}),
    ("open my downloads folder", "tool", "open_path", {"path": "downloads"}),
    ("close notepad", "tool", "close_app", {"name": "notepad"}),
    ("search for lo-fi music on youtube", "tool", "open_search_in_browser", {"site": "youtube", "query": "lo-fi music"}),
    ("google python decorators", "tool", "open_search_in_browser", {"site": "google", "query": "python decorators"}),
    ("play afsanay by young stunners", "tool", "play_on_youtube", {"query": "afsanay by young stunners"}),
    ("volume up", "tool", "system_control", {"action": "volume_up"}),
    ("turn down the volume", "tool", "system_control", {"action": "volume_down"}),
    ("mute", "tool", "system_control", {"action": "mute"}),
    ("next song", "tool", "system_control", {"action": "next"}),
    ("lock my computer", "tool", "system_control", {"action": "lock_screen"}),
    ("set a timer for 5 minutes", "tool", "set_timer", {"seconds": 300}),
    ("remind me in 10 minutes to check the oven", "tool", "set_timer", {"seconds": 600, "message": "check the oven"}),
    ("remind me to call mom in 1 hour", "tool", "set_timer", {"seconds": 3600, "message": "call mom"}),
    ("cancel all timers", "tool", "cancel_timers", {}),
    ("what's the weather", "tool", "get_weather", {"location": ""}),
    ("what's the weather in New Delhi", "tool", "get_weather", {"location": "new delhi"}),
    ("will it rain tomorrow in Pune", None, None, {}),  # forecast reasoning -> LLM
    ("latest news", "tool", "get_news", {"topic": "top headlines"}),
    ("news about cricket", "tool", "get_news", {"topic": "cricket"}),
    ("remember that my sister's birthday is on 5 March", "tool", "remember_fact", {"fact": "my sister's birthday is on 5 March"}),
    ("what do you remember about me", "tool", "list_memories", {}),
    ("forget my sister's birthday", "tool", "forget_fact", {"query": "my sister's birthday"}),
    ("clear my chat history", "tool", "clear_memory", {"what": "history"}),
    ("forget everything", "tool", "clear_memory", {"what": "all"}),
    ("yes", "control", "confirm", {}),
    ("go ahead", "control", "confirm", {}),
    ("no", "control", "cancel", {}),
    ("stop", "control", "stop", {}),
    ("be quiet", "control", "stop", {}),
    ("goodbye", "control", "exit", {}),
    ("new conversation", "control", "new_chat", {}),
    # must NOT be captured by rules
    ("who is the prime minister of india", None, None, {}),
    ("explain quantum entanglement simply", None, None, {}),
    ("open chrome and search for cats", None, None, {}),  # multi-step -> LLM
    ("tell me about the open source movement", None, None, {}),
    ("remember to buy milk", None, None, {}),  # a reminder without a time is ambiguous -> LLM
    ("", None, None, {}),
]


@pytest.mark.parametrize("utterance,kind,name,args", CASES)
def test_route(utterance, kind, name, args):
    intent = route(utterance)
    if kind is None:
        assert intent is None, f"{utterance!r} should go to the LLM, got {intent}"
        return
    assert intent is not None, f"{utterance!r} not routed"
    assert (intent.kind, intent.name) == (kind, name)
    for k, v in args.items():
        assert intent.args.get(k) == v, f"{utterance!r}: {k}={intent.args.get(k)!r}, expected {v!r}"


def test_routed_tool_args_validate_against_schemas():
    reg = build_registry(Settings())
    for utterance, kind, name, _ in CASES:
        if kind == "tool":
            intent = route(utterance)
            reg.validate(intent.name, intent.args)  # raises if the router produced bad arguments


@pytest.mark.parametrize("text,seconds", [
    ("5 minutes", 300), ("an hour", 3600), ("90 seconds", 90), ("1 hour 30 minutes", 5400),
    ("half an hour", 1800), ("two days", 172800), ("no time here", None),
])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text,expr", [
    ("what is 3 plus 4", "3 + 4"), ("10 divided by 4", "10 / 4"), ("5 squared", "5 **2"),
    ("hello there", None), ("what is python", None), ("2024", None),
])
def test_math_expression(text, expr):
    got = math_expression(text)
    assert (got.replace(" ", "") if got else None) == (expr.replace(" ", "") if expr else None)
