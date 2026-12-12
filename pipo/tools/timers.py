"""In-process timers/reminders. Fired timers are emitted on the event bus (and spoken by the engine)."""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class Timer:
    id: int
    due: float
    message: str


class TimerService:
    def __init__(self, on_fire: Callable[[Timer], None]) -> None:
        self._on_fire = on_fire
        self._timers: dict[int, Timer] = {}
        self._ids = itertools.count(1)
        self._cv = threading.Condition()
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name="pipo-timers", daemon=True)
        self._thread.start()

    def add(self, seconds: float, message: str) -> Timer:
        with self._cv:
            t = Timer(next(self._ids), time.time() + seconds, message)
            self._timers[t.id] = t
            self._cv.notify()
            return t

    def list(self) -> list[Timer]:
        with self._cv:
            return sorted(self._timers.values(), key=lambda t: t.due)

    def cancel_all(self) -> int:
        with self._cv:
            n = len(self._timers)
            self._timers.clear()
            self._cv.notify()
            return n

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify()

    def _loop(self) -> None:
        while True:
            with self._cv:
                if self._stop:
                    return
                now = time.time()
                due = [t for t in self._timers.values() if t.due <= now]
                for t in due:
                    del self._timers[t.id]
                if not due:
                    nxt = min((t.due for t in self._timers.values()), default=now + 3600)
                    self._cv.wait(timeout=max(0.05, nxt - now))
                    continue
            for t in due:
                try:
                    self._on_fire(t)
                except Exception:  # pragma: no cover
                    pass
