"""A tiny thread-safe publish/subscribe bus. Every observable change in PIPO is an Event."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)


class State:
    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    TOOL = "tool"
    SPEAKING = "speaking"
    ERROR = "error"


@dataclass
class Event:
    type: str  # state | user | assistant_delta | assistant | tool | confirm | error | info | wake
    data: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "ts": self.ts, **self.data}


Handler = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._subs: list[Handler] = []
        self._lock = threading.Lock()

    def subscribe(self, handler: Handler) -> Callable[[], None]:
        with self._lock:
            self._subs.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._subs:
                    self._subs.remove(handler)

        return unsubscribe

    def emit(self, type_: str, **data: Any) -> Event:
        ev = Event(type_, data)
        with self._lock:
            subs = list(self._subs)
        for h in subs:
            try:
                h(ev)
            except Exception:  # a broken subscriber must never break the assistant
                log.exception("Event handler failed for %s", type_)
        return ev
