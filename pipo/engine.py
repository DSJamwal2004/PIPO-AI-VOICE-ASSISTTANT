"""The assistant engine: one conversational turn at a time.

text → (pending confirmation?) → rule router → tool | LLM with tools (streamed) | no-LLM fallback
     → streamed sentences → Speaker, with every step published on the EventBus.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
import time
from typing import Any

from .config import Settings
from .events import EventBus, State
from .llm import LLMError, OpenAICompatProvider, RateLimited
from .memory import MemoryStore
from .router import Intent, route
from .speech_text import SentenceChunker, speakable
from .tools import NeedsConfirmation, PendingAction, ToolContext, ToolError, ToolRegistry, ToolResult
from .tools.timers import Timer, TimerService

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 5
GREETING = re.compile(r"^(?:hi|hello|hey|hiya|good (?:morning|afternoon|evening)|namaste)(?: there)?(?: pipo)?[.!]?$", re.I)
HOW_ARE_YOU = re.compile(r"^how are you(?: doing)?(?: today)?[?.!]?$", re.I)
QUESTION = re.compile(r"^(?:who|what|when|where|why|how|which|is|are|was|were|does|do|did|can|could|tell me|explain|define)\b", re.I)


class Assistant:
    def __init__(self, settings: Settings, bus: EventBus, memory: MemoryStore, registry: ToolRegistry,
                 llm: OpenAICompatProvider | None = None, speaker=None) -> None:
        self.settings = settings
        self.bus = bus
        self.memory = memory
        self.registry = registry
        self.llm = llm
        self.speaker = speaker  # pipo.audio.tts.Speaker or None (text-only)
        self.timers = TimerService(self._on_timer)
        self.ctx = ToolContext(settings, memory, bus, self.timers)
        self.pending: PendingAction | None = None
        self._turn_lock = threading.Lock()
        self._cancel = threading.Event()
        self._state = State.IDLE
        self._busy = False
        self.last_metrics: dict[str, Any] = {}
        if speaker is not None:
            speaker.on_state = self._on_speaking
            speaker.on_error = lambda msg: self.bus.emit("error", message=msg, source="tts")

    # ------------------------------------------------------------------ state
    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str, **extra: Any) -> None:
        if state != self._state or extra:
            self._state = state
            self.bus.emit("state", state=state, **extra)

    def _on_speaking(self, speaking: bool) -> None:
        if speaking:
            self.set_state(State.SPEAKING)
        elif not self._busy:
            self.set_state(State.IDLE)

    def stop(self) -> None:
        """Interrupt speech and any running generation; cancel pending confirmations."""
        self._cancel.set()
        if self.speaker is not None:
            self.speaker.stop()
        if not self._busy:
            self.set_state(State.IDLE)

    # ------------------------------------------------------------------ output
    def _say(self, text: str) -> None:
        if self.speaker is not None and self.speaker.enabled and text.strip():
            self.speaker.say(text)

    def wait_until_quiet(self, timeout: float | None = None) -> None:
        if self.speaker is not None:
            self.speaker.wait_idle(timeout)

    def _on_timer(self, t: Timer) -> None:
        msg = f"Reminder: {t.message}"
        self.bus.emit("reminder", message=t.message, id=t.id)
        self.bus.emit("assistant", text=msg, final=True, category="utility")
        self.memory.add_message("assistant", msg)
        self._say(msg)

    # ------------------------------------------------------------------- turns
    def handle_text(self, text: str, source: str = "text") -> str:
        """Process one user utterance and return the full reply text (also spoken if TTS is on)."""
        text = " ".join((text or "").split())
        if not text:
            return ""
        with self._turn_lock:
            self._busy = True
            self._cancel.clear()
            if self.speaker is not None:
                self.speaker.stop()  # a new request interrupts whatever PIPO was saying
            t0 = time.perf_counter()
            self.last_metrics = {"source": source}
            try:
                reply, category = self._turn(text, source)
            except Exception as exc:  # last line of defence: never kill the loop
                log.exception("turn failed")
                reply, category = f"Sorry, something went wrong: {exc}", "error"
                self.bus.emit("error", message=str(exc), source="engine")
            finally:
                self._busy = False
            self.last_metrics["total_s"] = round(time.perf_counter() - t0, 3)
            if reply:
                self.memory.add_message("assistant", reply)
                self.bus.emit("assistant", text=reply, final=True, category=category, metrics=self.last_metrics)
            if self.speaker is not None and self.speaker.speaking:
                self.set_state(State.SPEAKING)
            else:
                self.set_state(State.IDLE)
            return reply

    def _turn(self, text: str, source: str) -> tuple[str, str]:
        intent = route(text)
        if not (intent and intent.kind == "control" and intent.name == "stop"):
            self.memory.add_message("user", text)
        self.bus.emit("user", text=text, source=source)

        # 1) pending confirmation
        if self.pending is not None:
            pending, self.pending = self.pending, None
            if pending.expired():
                self.bus.emit("confirm_resolved", accepted=False, reason="expired")
            elif intent and intent.kind == "control" and intent.name == "confirm":
                self.bus.emit("confirm_resolved", accepted=True)
                self.last_metrics["route"] = f"confirmed:{pending.tool.name}"
                return self._run_confirmed(pending), "automation"
            else:
                self.bus.emit("confirm_resolved", accepted=False)
                if intent is not None and intent.kind == "control" and intent.name in ("cancel", "stop"):
                    msg = "Okay, I won't do that."
                    self._say(msg)
                    return msg, "conversation"
                # anything else: the pending action is dropped and the new request is handled normally

        # 2) deterministic intents
        if intent is not None:
            self.last_metrics["route"] = f"rule:{intent.name}"
            handled = self._handle_intent(intent)
            if handled is not None:
                return handled

        # 3) LLM or fallback
        if self.llm is not None:
            self.last_metrics["route"] = "llm"
            return self._llm_turn(), "conversation"
        self.last_metrics["route"] = "fallback"
        return self._fallback_turn(text)

    def _handle_intent(self, intent: Intent) -> tuple[str, str] | None:
        if intent.kind == "control":
            if intent.name in ("stop", "cancel"):
                self.stop()
                return ("", "conversation") if intent.name == "stop" else ("Okay.", "conversation")
            if intent.name == "exit":
                msg = "Goodbye! Click the mic or say my name when you need me."
                self._say(msg)
                self.bus.emit("exit_conversation")
                return msg, "conversation"
            if intent.name == "new_chat":
                self.memory.new_conversation()
                self.bus.emit("new_conversation", id=self.memory.conversation_id)
                msg = "Okay, starting a fresh conversation."
                self._say(msg)
                return msg, "memory"
            return None  # "confirm" with nothing pending → treat as normal chat
        try:
            tool, params = self.registry.validate(intent.name, intent.args)
        except ToolError as exc:
            log.info("rule intent rejected: %s", exc)
            return None
        return self._execute(tool, params, intent.category), intent.category

    def _execute(self, tool, params, category: str) -> str:
        if tool.risk.value == "safe":
            self.set_state(State.TOOL, tool=tool.name)
        try:
            result = self.registry.execute(tool, params, self.ctx)
        except NeedsConfirmation as nc:
            return self._ask_confirmation(nc.pending)
        self._say(speakable(result.say))
        return result.say

    def _ask_confirmation(self, pending: PendingAction) -> str:
        self.pending = pending
        self.bus.emit("confirm", prompt=pending.prompt, tool=pending.tool.name, args=pending.params.model_dump(),
                      risk=pending.tool.risk.value)
        self._say(pending.prompt)
        return pending.prompt

    def _run_confirmed(self, pending: PendingAction) -> str:
        self.set_state(State.TOOL, tool=pending.tool.name)
        result = self.registry.execute(pending.tool, pending.params, self.ctx, confirmed=True)
        self._say(speakable(result.say))
        return result.say

    def confirm(self, accept: bool) -> str:
        """UI button path for confirmations."""
        return self.handle_text("yes" if accept else "cancel", source="button")

    # --------------------------------------------------------------------- LLM
    def system_prompt(self) -> str:
        s = self.settings
        now = dt.datetime.now().astimezone()
        facts = [f["text"] for f in self.memory.list_facts()]
        lines = [
            f"You are {s.assistant_name}, a helpful, warm and capable voice assistant running on the user's "
            f"Windows computer.",
            f"The user's name is {s.user_name}." if s.user_name else "",
            f"Current local date and time: {now.strftime('%A %d %B %Y, %H:%M')} ({now.tzinfo}).",
            "Your replies are spoken aloud. Keep them short and natural: usually one to three sentences, unless the "
            "user asks for detail or an explanation. No markdown, tables, emojis or URLs in spoken answers.",
            "For anything that may have changed recently (news, weather, prices, scores, who currently holds a "
            "role, releases, recent events) you MUST call a tool such as web_search, get_news or get_weather. "
            "Never present training-data knowledge as current fact. If tools fail or results are inconclusive, "
            "say you couldn't verify it. When you use search results, mention the source name briefly.",
            "To act on the computer, use the provided tools. Never claim you did something unless a tool result "
            "confirms it. Some tools need the user's confirmation: the system will ask them, so don't ask twice.",
            "If the user asks you to write long content (letters, essays, code), save it with create_note and "
            "give a one-sentence spoken summary.",
            "If a request is ambiguous, ask one short clarifying question. Use maths tools for exact arithmetic.",
            f"Default city for weather: {s.default_city}." if s.default_city else "",
            self._language_rule(),
        ]
        if facts:
            lines.append("Things the user asked you to remember: " + "; ".join(facts) + ".")
        return "\n".join(x for x in lines if x)

    def _language_rule(self) -> str:
        codes = [c for c in self.settings.language.split(",") if c]
        if "hi" not in codes and self.settings.language.strip().lower() != "auto":
            return ""
        return ("The user may speak Hindi or English (or mix them). Reply in the language of their latest "
                "message: Hindi replies in Devanagari script, English replies in English. Speech recognition may "
                "write Hindi words in Devanagari. Always write tool arguments such as city names and search "
                "queries in English (e.g. 'Jammu', not 'जम्मू').")

    def _llm_turn(self) -> str:
        assert self.llm is not None
        self.set_state(State.THINKING)
        messages: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt()}]
        messages += self.memory.context_window(self.settings.memory_turns, self.settings.memory_chars)
        tools = self.registry.llm_schemas()
        spoken_parts: list[str] = []
        t_start = time.perf_counter()
        first_token_at = None
        for round_no in range(MAX_TOOL_ROUNDS + 1):
            # The last round offers no tools, so the model has to answer from what it already found.
            round_tools = tools if round_no < MAX_TOOL_ROUNDS else None
            if round_tools is None:
                log.warning("tool round limit reached; asking for a final answer")
            chunker = SentenceChunker()
            text_acc = ""
            calls = []
            try:
                for ev in self.llm.stream_chat(messages, round_tools, should_stop=self._cancel.is_set):
                    if ev.kind == "text":
                        if first_token_at is None:
                            first_token_at = time.perf_counter()
                            self.last_metrics["llm_first_token_s"] = round(first_token_at - t_start, 3)
                        text_acc += ev.text
                        self.bus.emit("assistant_delta", text=ev.text)
                        for sentence in chunker.feed(ev.text):
                            self._say(sentence)
                    elif ev.kind == "tool_calls":
                        calls = ev.tool_calls
            except LLMError as exc:
                log.warning("LLM error: %s", exc)
                self.bus.emit("error", message=str(exc), source="llm")
                if isinstance(exc, RateLimited):
                    wait = f" Try again in about {int(exc.retry_after) + 1} seconds." if exc.retry_after else ""
                    msg = ("I've hit the language model's usage limit for now." + wait +
                           " Commands like timers, weather and opening apps still work.")
                else:
                    msg = f"I couldn't reach the language model ({exc})."
                if spoken_parts or text_acc:
                    msg = " ".join(spoken_parts + [text_acc]).strip()
                self._say(msg)
                return msg
            if self._cancel.is_set():
                return " ".join(spoken_parts + [text_acc]).strip()
            for sentence in chunker.flush():
                self._say(sentence)
            if text_acc.strip():
                spoken_parts.append(text_acc.strip())
            if not calls or round_tools is None:
                break
            # --- execute tool calls -------------------------------------------------
            messages.append({"role": "assistant", "content": text_acc or None,
                             "tool_calls": [c.to_message() for c in calls]})
            for call in calls:
                try:
                    tool, params = self.registry.validate(call.name, call.parsed_args())
                except (ToolError, LLMError) as exc:
                    messages.append(self._tool_msg(call.id, {"ok": False, "error": str(exc)}))
                    continue
                self.set_state(State.TOOL, tool=tool.name)
                try:
                    result: ToolResult = self.registry.execute(tool, params, self.ctx, tool_call_id=call.id)
                except NeedsConfirmation as nc:
                    prompt = self._ask_confirmation(nc.pending)
                    return " ".join(spoken_parts + [prompt]).strip()
                messages.append(self._tool_msg(call.id, result.for_llm()))
                if result.sources:
                    self.bus.emit("sources", sources=result.sources)
            self.set_state(State.THINKING)
        reply = " ".join(spoken_parts).strip()
        if not reply:
            # "Done." only when the model finished on its own after acting; not after running out of rounds.
            reply = ("Done." if len(messages) > 2 and round_tools is not None
                     else "Sorry, I couldn't find an answer to that.")
            self._say(reply)
        self.last_metrics["llm_total_s"] = round(time.perf_counter() - t_start, 3)
        return reply

    @staticmethod
    def _tool_msg(call_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        content = json.dumps(payload, ensure_ascii=False, default=str)
        if len(content) > 6000:
            content = content[:6000] + "…(truncated)"
        return {"role": "tool", "tool_call_id": call_id, "content": content}

    # ---------------------------------------------------------------- fallback
    def _fallback_turn(self, text: str) -> tuple[str, str]:
        """Behaviour without any LLM: honest, still useful."""
        name = self.settings.assistant_name
        if GREETING.match(text):
            msg = f"Hello{', ' + self.settings.user_name if self.settings.user_name else ''}! I'm {name}. How can I help?"
        elif HOW_ARE_YOU.match(text):
            msg = "I'm running smoothly, thanks for asking. What can I do for you?"
        elif QUESTION.match(text) or text.endswith("?"):
            tool, params = self.registry.validate("web_search", {"query": text, "max_results": 3})
            res = self.registry.execute(tool, params, self.ctx)
            if res.ok and res.data.get("results"):
                top = res.data["results"][0]
                host = re.sub(r"^https?://(www\.)?", "", top["url"]).split("/")[0]
                msg = (f"I don't have a language model connected, so here's the top web result, from {host}: "
                       f"{top['title']}. {top['snippet']}")
                self.bus.emit("sources", sources=res.sources)
            else:
                msg = res.say + " Also, no language model is connected, so I can't answer that from my own knowledge."
            self._say(speakable(msg))
            return msg, "realtime"
        else:
            msg = ("I can handle commands like opening apps, weather, news, timers and maths, but for open "
                   "conversation I need a language model. Add a Gemini API key (GEMINI_API_KEY in .env) or install Ollama; the README explains how.")
        self._say(msg)
        return msg, "conversation"

    def shutdown(self) -> None:
        self.timers.stop()
        self.stop()
