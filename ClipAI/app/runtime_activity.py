from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from time import monotonic

from ClipAI.core.commands import ShortcutPressEnded, ShortcutPressStarted
from ClipAI.core.models import ShortcutPressId
from ClipAI.core.ports import RuntimeActivity


class RuntimeActivityTracker:
    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._depth = 0
        self._last_enqueued_at = self._last_drained_at = clock()
        self._presses: set[ShortcutPressId] = set()

    def accepted(self) -> None:
        with self._lock:
            self._depth += 1
            self._last_enqueued_at = self._clock()

    def drained(self, command: object) -> None:
        with self._lock:
            self._depth -= 1
            self._last_drained_at = self._clock()
            if isinstance(command, ShortcutPressStarted):
                self._presses.add(command.press_id)
            elif isinstance(command, ShortcutPressEnded):
                self._presses.discard(command.press_id)

    def reset_presses(self) -> None:
        with self._lock:
            self._presses.clear()

    def current(self) -> RuntimeActivity:
        with self._lock:
            return RuntimeActivity(
                self._depth, self._last_enqueued_at, self._last_drained_at, bool(self._presses),
            )
