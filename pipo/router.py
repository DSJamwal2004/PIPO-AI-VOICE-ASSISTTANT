"""Deterministic intent router.

Matches high-confidence commands with no network and no LLM: time, maths, open/close, browser searches,
media keys, timers, memory, weather, news, plus conversation control (stop, yes/no, goodbye).
Anything it doesn't match goes to the LLM (which can still call the same tools).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .tools.system import KNOWN_SITES, _norm
from .tools.utility import CalcError, safe_eval
from .tools.web import normalise_url


@dataclass
class Intent:
    kind: str  # tool | control | chat
    name: str  # tool name or control verb (stop, confirm, cancel, exit, new_chat)
    args: dict[str, Any] = field(default_factory=dict)
    category: str = "general"  # for display/analytics: conversation, realtime, automation, utility, memory, files


FILLER = re.compile(r"^(?:(?:hey|ok|okay|hi|yo)\s+)?(?:pipo|pippo|peepo)[,.!]?\s+", re.I)
POLITE = re.compile(r"^(?:(?:please|can you|could you|would you|will you|kindly|i want you to|i'd like you to)\s+)+", re.I)
TRAIL = re.compile(r"\s*(?:,?\s*(?:please|for me|now|thanks|thank you))+[.!?]*$", re.I)

YES = {"yes", "yeah", "yep", "yup", "sure", "confirm", "confirmed", "do it", "go ahead", "ok do it", "okay do it",
       "yes please", "please do", "affirmative", "proceed", "yes do it", "correct", "ok", "okay"}
NO = {"no", "nope", "cancel", "don't", "do not", "stop", "never mind", "nevermind", "abort", "no thanks", "negative"}

NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
             "forty-five": 45, "sixty": 60, "half an": 0.5, "half a": 0.5}
UNIT = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400}

MATH_WORDS = [
    (r"\bmultiplied by\b|\btimes\b|\bx\b(?=\s*\d)", "*"), (r"\bdivided by\b|\bover\b", "/"),
    (r"\bplus\b|\badd\b", "+"), (r"\bminus\b|\bsubtract\b", "-"), (r"\bto the power of\b|\braised to\b", "**"),
    (r"\bsquared\b", "**2"), (r"\bcubed\b", "**3"), (r"\bmod(?:ulo)?\b", "%"),
    (r"\bsquare root of\b", "sqrt "), (r"\bpercent of\b", "/100*"),
]


def clean(text: str) -> str:
    t = " ".join(text.strip().split())
    t = FILLER.sub("", t)
    t = POLITE.sub("", t)
    t = TRAIL.sub("", t)
    return t.strip()


def parse_duration(text: str) -> int | None:
    total = 0.0
    found = False
    for m in re.finditer(r"(\d+(?:\.\d+)?|half an|half a|an|a|one|two|three|four|five|six|seven|eight|nine|ten|"
                         r"fifteen|twenty|thirty|forty-five|forty|sixty)\s*(second|sec|minute|min|hour|hr|day)s?\b",
                         text, re.I):
        n_raw, unit = m.group(1).lower(), m.group(2).lower()
        n = float(n_raw) if n_raw[0].isdigit() else NUM_WORDS[n_raw]
        if n_raw in ("half an", "half a"):
            n = 0.5
        total += n * UNIT[unit]
        found = True
    return int(total) if found and total >= 1 else None


def math_expression(text: str) -> str | None:
    t = text.lower().strip(" ?.!")
    t = re.sub(r"^(?:what(?:'s| is)|calculate|compute|how much is|evaluate|solve)\s+", "", t)
    for pat, rep in MATH_WORDS:
        t = re.sub(pat, rep, t)
    t = re.sub(r"\b(sqrt|sin|cos|tan|log|factorial)\s+(\d+(?:\.\d+)?)", r"\1(\2)", t)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*factorial", r"factorial(\1)", t)
    t = t.replace("x", "*") if re.fullmatch(r"[\d\s.x()+\-*/]+", t) else t
    if not re.search(r"\d", t) or not re.fullmatch(r"[\d\s.+\-*/%()a-z,]*", t):
        return None
    if not re.search(r"[+\-*/%]|sqrt|sin|cos|tan|log|factorial", t):
        return None
    if re.search(r"[a-z]", re.sub(r"sqrt|sin|cos|tan|log10|log2|log|exp|factorial|pi|abs|round", "", t)):
        return None
    try:
        safe_eval(t)
    except CalcError:
        return None
    return t.strip()


def route(raw: str) -> Intent | None:
    """Return an Intent for confidently recognised commands, else None (→ LLM)."""
    text = clean(raw)
    low = text.lower().strip(" .!?")
    if not low:
        return None

    # --- conversation control -------------------------------------------------
    if low in YES:
        return Intent("control", "confirm", category="conversation")
    if low in NO or low in {"stop talking", "be quiet", "shut up", "silence", "quiet", "stop speaking"}:
        return Intent("control", "stop" if low not in {"no", "nope", "cancel", "no thanks", "negative"} else "cancel",
                      category="conversation")
    if re.fullmatch(r"(?:good ?bye|bye(?: bye)?|exit|quit|see you(?: later)?|that'?s all|goodnight|good night)"
                    r"(?: pipo)?", low):
        return Intent("control", "exit", category="conversation")
    if re.fullmatch(r"(?:start )?(?:a )?new (?:chat|conversation|topic)|start over|reset (?:the )?conversation", low):
        return Intent("control", "new_chat", category="memory")

    # --- time / date ------------------------------------------------------------
    if re.fullmatch(r"(?:what(?:'s| is)? (?:the )?(?:current )?(?:time|date|day)(?: (?:is it|now|today|right now))?|"
                    r"what time is it(?: now)?|what day is (?:it|today)|what(?:'s| is) (?:today'?s|the) date(?: today)?|"
                    r"tell me the (?:time|date)|(?:current )?(?:time|date))", low):
        return Intent("tool", "get_datetime", category="utility")

    # --- maths --------------------------------------------------------------------
    expr = math_expression(low)
    if expr:
        return Intent("tool", "calculate", {"expression": expr}, category="utility")

    # --- memory ---------------------------------------------------------------------
    m = re.match(r"^(?:remember|note|keep in mind)(?: that)? (.{3,})$", text, re.I)
    if m and not re.match(r"^(?:remember|note)\s+(?:to|me)\b", text, re.I):
        return Intent("tool", "remember_fact", {"fact": m.group(1).strip(" .")}, category="memory")
    if re.fullmatch(r"what do you (?:remember|know) about me|what have you remembered|list (?:your )?memories|"
                    r"show (?:me )?(?:your )?memor(?:y|ies)", low):
        return Intent("tool", "list_memories", category="memory")
    m = re.match(r"^forget (?:that |about )?(?!everything|all\b)(.{2,})$", low)
    if m:
        return Intent("tool", "forget_fact", {"query": m.group(1)}, category="memory")
    if re.fullmatch(r"(?:clear|delete|erase|wipe) (?:my |the |our |all )*(?:chat |conversation )?history|"
                    r"forget (?:our|this) conversation", low):
        return Intent("tool", "clear_memory", {"what": "history"}, category="memory")
    if re.fullmatch(r"forget everything|(?:clear|delete|erase|wipe) (?:all )?(?:your |my )?memor(?:y|ies)(?: and history)?", low):
        return Intent("tool", "clear_memory", {"what": "all"}, category="memory")

    # --- timers / reminders ---------------------------------------------------------
    if re.search(r"\b(?:timers?|remind|reminders?|alarms?)\b", low):
        if re.fullmatch(r"(?:cancel|stop|clear|delete) (?:all )?(?:my |the )?(?:timers?|reminders?|alarms?)", low):
            return Intent("tool", "cancel_timers", category="utility")
        if re.fullmatch(r"(?:list|show|what are) (?:my |the )?(?:active )?(?:timers?|reminders?)|"
                        r"(?:do i have|are there) any (?:timers?|reminders?)", low):
            return Intent("tool", "list_timers", category="utility")
        secs = parse_duration(low)
        if secs and re.search(r"\b(?:in|for|after)\b", low):
            msg = "Time's up"
            mm = re.search(r"\bto (.+?)(?:\s+in\s+\d.*|\s+after\s+.*)?$", text, re.I) or \
                re.search(r"(?:about|that) (.+?)(?:\s+in\s+\d.*)?$", text, re.I)
            if mm and not parse_duration(mm.group(1)):
                msg = mm.group(1).strip(" .")
            elif "remind" in low:
                tail = re.sub(r".*?\b(?:minutes?|seconds?|hours?|days?|mins?|secs?)\b", "", text, flags=re.I).strip(" .,")
                tail = re.sub(r"^(?:to|that|about)\s+", "", tail, flags=re.I)
                if tail:
                    msg = tail
            return Intent("tool", "set_timer", {"seconds": secs, "message": msg[:200]}, category="utility")

    # --- weather / news -----------------------------------------------------------------
    if re.search(r"\b(?:weather|temperature|forecast|raining|rain today|how hot|how cold)\b", low):
        m = re.search(r"\b(?:in|at|for)\s+([a-z][a-z .'-]{1,60}?)(?:\s+(?:today|tomorrow|now|right now|this week))?$", low)
        loc = m.group(1).strip() if m else ""
        if loc in ("today", "now", "the moment"):
            loc = ""
        if "tomorrow" in low or "week" in low:
            return None  # needs forecast reasoning -> LLM (which can still call get_weather)
        return Intent("tool", "get_weather", {"location": loc}, category="realtime")
    m = re.fullmatch(r"(?:what(?:'s| is| are) (?:the )?)?(?:latest |today'?s |top |recent )*(?:news|headlines)"
                     r"(?: (?:today|now))?(?: (?:about|on|regarding|for|in) (.+))?", low)
    if m:
        return Intent("tool", "get_news", {"topic": m.group(1) or "top headlines"}, category="realtime")

    # --- browser searches / play ------------------------------------------------------------
    m = re.fullmatch(r"(?:search|look up|find)(?: for)? (.+?) on (google|youtube|wikipedia|maps)", low) or \
        re.fullmatch(r"(?:search|look up)(?: on)? (google|youtube|wikipedia)(?: for)? (.+)", low) or \
        re.fullmatch(r"(google|youtube) (?:search )?(?:for )?(.+)", low)
    if m:
        a, b = m.group(1), m.group(2)
        site, query = (b, a) if b in ("google", "youtube", "wikipedia", "maps") else (a, b)
        return Intent("tool", "open_search_in_browser", {"query": query, "site": site}, category="automation")
    m = re.fullmatch(r"play (.+?)(?: on youtube)?", low)
    if m and m.group(1) not in ("", "music", "something"):
        return Intent("tool", "play_on_youtube", {"query": m.group(1)}, category="automation")

    # --- media / volume / lock ---------------------------------------------------------------
    sysmap = [
        (r"(?:turn |increase |raise )?(?:the )?volume up|(?:increase|raise|turn up) (?:the )?volume|louder", "volume_up"),
        (r"(?:turn |decrease |lower )?(?:the )?volume down|(?:decrease|lower|reduce|turn down) (?:the )?volume|quieter|softer", "volume_down"),
        (r"(?:un)?mute(?: (?:the )?(?:sound|volume|audio|computer|pc|speakers?))?", "mute"),
        (r"(?:pause|resume)(?: (?:the )?(?:music|song|video|playback|media))?|play pause", "play_pause"),
        (r"(?:next|skip)(?: (?:the )?(?:song|track|video))?", "next"),
        (r"previous(?: (?:song|track|video))?|go back a (?:song|track)", "previous"),
        (r"lock (?:the |my )?(?:screen|computer|pc|laptop)", "lock_screen"),
    ]
    for pat, action in sysmap:
        if re.fullmatch(pat, low):
            return Intent("tool", "system_control", {"action": action}, category="automation")

    # --- open / close ----------------------------------------------------------------------------
    m = re.fullmatch(r"(?:open|launch|start|run) (?:up )?(?:the )?(.+?)(?: website| site| web ?page)?", low)
    if m:
        target = m.group(1).strip()
        if re.fullmatch(r"(?:my )?(documents|downloads|desktop|pictures|music|videos)(?: folder)?", target):
            return Intent("tool", "open_path", {"path": re.sub(r"(?:my )|(?: folder)", "", target)}, category="files")
        if " and " in target or "," in target:
            return None  # multi-step -> LLM plans several tool calls
        if re.search(r"\.[a-z]{2,}(?:/|$)", target) and normalise_url(target):
            return Intent("tool", "open_website", {"url": target}, category="automation")
        if low.endswith(("website", "site", "web page", "webpage")) and _norm(target) in KNOWN_SITES:
            return Intent("tool", "open_website", {"url": KNOWN_SITES[_norm(target)]}, category="automation")
        if _norm(target) in KNOWN_SITES and _norm(target) not in ("whatsapp", "spotify", "outlook", "netflix"):
            return Intent("tool", "open_website", {"url": KNOWN_SITES[_norm(target)]}, category="automation")
        if len(target.split()) <= 4:
            return Intent("tool", "open_app", {"name": target}, category="automation")
    m = re.fullmatch(r"(?:close|quit|exit|kill|shut down) (?:the )?(.+?)(?: app| application| window)?", low)
    if m and len(m.group(1).split()) <= 4 and m.group(1) not in ("it", "this", "that"):
        return Intent("tool", "close_app", {"name": m.group(1)}, category="automation")

    return None
