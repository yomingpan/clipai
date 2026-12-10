from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
import logging
from time import monotonic
from typing import Generic, Literal, TypeVar

from ClipAI.core.models import PopupBounds
from ClipAI.core.ports import RuntimeActivityReader


View = TypeVar("View")
StandbyOutcome = Literal["disabled", "building", "miss", "ineligible", "invalidated", "hit"]
_LOGGER = logging.getLogger("clipai.ui.result_view_standby")


@dataclass(frozen=True)
class StandbyUiState:
    scale: float
    bounds: PopupBounds
    owned_surface_open: bool
    result_visible: bool


@dataclass(frozen=True)
class StandbyTake(Generic[View]):
    outcome: StandbyOutcome
    view: View | None = None
    age_ms: int | None = None


@dataclass(frozen=True)
class StandbyBuild(Generic[View]):
    view: View
    steps: tuple[Callable[[], None], ...]
    is_alive: Callable[[], bool]
    close: Callable[[], None]


@dataclass
class _PendingBuild(Generic[View]):
    work: StandbyBuild[View]
    signature: tuple[float]
    started_at: float
    steps: deque[Callable[[], None]]
    max_step_ms: float = 0
    collision: bool = False


@dataclass(frozen=True)
class _Candidate(Generic[View]):
    work: StandbyBuild[View]
    signature: tuple[float]
    ready_at: float


class ResultViewStandby(Generic[View]):
    """Own one unbound result view and schedule its construction on the UI thread."""

    def __init__(
        self,
        *,
        enabled: bool,
        activity: RuntimeActivityReader | None,
        read_ui: Callable[[], StandbyUiState],
        start_build: Callable[[PopupBounds], StandbyBuild[View]],
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._activity = activity if enabled else None
        self._read_ui = read_ui
        self._start_build = start_build
        self._clock = clock or monotonic
        self._last_ui_activity = self._clock()
        self._pending: _PendingBuild[View] | None = None
        self._candidate: _Candidate[View] | None = None

    def mark_ui_activity(self) -> None:
        if self._activity is not None:
            self._last_ui_activity = self._clock()

    def tick(self) -> None:
        activity = self._activity
        if activity is None or self._candidate is not None:
            return
        observed = activity.current()
        now = self._clock()
        if (
            observed.queue_depth or observed.shortcut_press_active
            or now - max(observed.last_enqueued_at, observed.last_drained_at, self._last_ui_activity) < 1.0
        ):
            return
        try:
            ui = self._read_ui()
            pending = self._pending
            if ui.owned_surface_open or (pending is None and ui.result_visible):
                return
            started_at = self._clock()
            if pending is None:
                work = self._start_build(ui.bounds)
                pending = _PendingBuild(work, (ui.scale,), started_at, deque(work.steps))
                self._pending = pending
            else:
                pending.steps.popleft()()
            ended_at = self._clock()
            pending.max_step_ms = max(pending.max_step_ms, (ended_at - started_at) * 1000)
            after = activity.current()
            pending.collision |= after.last_enqueued_at != observed.last_enqueued_at
            if pending.steps:
                return
            self._pending = None
            self._candidate = _Candidate(pending.work, pending.signature, ended_at)
            _LOGGER.info(
                "Standby refill refill_ms=%d max_step_ms=%d refill_collision=%d",
                round((ended_at - pending.started_at) * 1000),
                round(pending.max_step_ms), pending.collision,
            )
        except Exception as error:
            self._abandon_build()
            _LOGGER.error("Standby refill failed exception_type=%s", type(error).__name__)

    def take(self) -> StandbyTake[View]:
        if self._activity is None:
            return StandbyTake("disabled")
        candidate = self._candidate
        if candidate is None:
            return StandbyTake("building" if self._pending is not None else "miss")
        ui = self._read_ui()
        if ui.owned_surface_open:
            return StandbyTake("ineligible")
        self._candidate = None
        if not candidate.work.is_alive() or candidate.signature != (ui.scale,):
            self._close_work(candidate.work)
            return StandbyTake("invalidated")
        return StandbyTake("hit", candidate.work.view, round((self._clock() - candidate.ready_at) * 1000))

    def _abandon_build(self) -> None:
        pending, self._pending = self._pending, None
        if pending is not None:
            self._close_work(pending.work)

    @staticmethod
    def _close_work(work: StandbyBuild[View]) -> None:
        try:
            work.close()
        except Exception as error:
            _LOGGER.error("Standby close failed exception_type=%s", type(error).__name__)

    def close(self) -> None:
        self._activity = None
        self._abandon_build()
        candidate, self._candidate = self._candidate, None
        if candidate is not None:
            self._close_work(candidate.work)
