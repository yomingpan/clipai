from __future__ import annotations

from collections.abc import Callable
import ctypes
import logging
import os
import time
from typing import TypeAlias

from ClipAI.core.errors import CancelledError
from ClipAI.core.models import (
    ExternalWindowActivationOutcome,
    ExternalWindowActivationState,
    ExternalWindowRef,
    ExternalWindowWaitPolicy,
    PasteTarget,
)
from ClipAI.core.state import CancellationToken
from ClipAI.platform.keyboard_state import MODIFIER_KEYS, windows_modifier_is_pressed
from ClipAI.platform.window_activation import activate_top_level_window
from ClipAI.platform.window_focus import process_executable_name
from ClipAI.platform.win32_api import configure_win32_api


logger = logging.getLogger("clipai.external_window")


_MESSAGES = {
    "modifiers_held": "Release Ctrl and Alt, then try again.",
    "target_gone": "The original window is no longer available.",
    "target_refused_focus": "The original window refused focus.",
    "target_focus_timeout": "The original window did not receive focus in time.",
    "target_changed": "The original window changed before input capture.",
}

ExternalWindowTarget: TypeAlias = ExternalWindowRef | PasteTarget


class _WindowWait:
    """Local to one call; activation and its confirmation share this deadline."""

    def __init__(
        self,
        policy: ExternalWindowWaitPolicy,
        on_waiting: Callable[[], None] | None,
    ) -> None:
        self.started_at = time.monotonic()
        self.deadline = self.started_at + max(0.0, policy.timeout_sec)
        self.notice_at = self.started_at + max(0.0, policy.notice_after_sec)
        self._on_waiting = on_waiting

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.deadline

    def pause(self, wait: Callable[[float], None], poll_sec: float) -> None:
        if time.monotonic() >= self.notice_at and self._on_waiting is not None:
            callback, self._on_waiting = self._on_waiting, None
            callback()
        wait(max(0.0, min(poll_sec, self.deadline - time.monotonic())))


class SystemExternalWindowActivator:
    def __init__(
        self,
        *,
        modifier_is_pressed: Callable[[str], bool | None] = windows_modifier_is_pressed,
        modifier_release_timeout_sec: float = 1.0,
        target_activation_timeout_sec: float = 0.5,
        target_confirmation_timeout_sec: float | None = None,
        poll_sec: float = 0.02,
        wait: Callable[[float], None] = time.sleep,
        target_is_valid: Callable[[ExternalWindowTarget], bool] | None = None,
        activate_target: Callable[[ExternalWindowTarget], bool] | None = None,
        target_is_foreground: Callable[[ExternalWindowTarget], bool] | None = None,
    ) -> None:
        self._modifier_is_pressed = modifier_is_pressed
        self._modifier_release_timeout_sec = modifier_release_timeout_sec
        self._target_activation_timeout_sec = target_activation_timeout_sec
        self._target_confirmation_timeout_sec = (
            target_activation_timeout_sec
            if target_confirmation_timeout_sec is None
            else target_confirmation_timeout_sec
        )
        self._poll_sec = poll_sec
        self._wait = wait
        self._target_is_valid = target_is_valid or windows_target_is_valid
        self._activate_target = activate_target or activate_windows_target
        self._target_is_foreground = target_is_foreground or windows_target_is_foreground

    def activate(
        self,
        target: ExternalWindowTarget,
        cancellation: CancellationToken,
        *,
        wait_policy: ExternalWindowWaitPolicy | None = None,
        on_waiting: Callable[[], None] | None = None,
    ) -> ExternalWindowActivationOutcome:
        started_at = time.monotonic()
        outcome = self._activate(target, cancellation, wait_policy, on_waiting)
        return _trace_outcome("activation", target, outcome, started_at)

    def _activate(
        self,
        target: ExternalWindowTarget,
        cancellation: CancellationToken,
        wait_policy: ExternalWindowWaitPolicy | None,
        on_waiting: Callable[[], None] | None,
    ) -> ExternalWindowActivationOutcome:
        _raise_if_cancelled(cancellation)
        budget = _WindowWait(wait_policy, on_waiting) if wait_policy is not None else None
        # A read-only UIA capture can proceed while Alt is held. Do not disturb
        # an already foreground source just to activate it again.
        if isinstance(target, ExternalWindowRef) and self._target_is_valid(target) and self._target_is_foreground(target):
            if budget is not None:
                return self._confirm(target, cancellation, budget)
            return self.confirm(target, cancellation)
        modifier_deadline = time.monotonic() + self._modifier_release_timeout_sec
        while any(self._modifier_is_pressed(modifier) is True for modifier in MODIFIER_KEYS):
            _raise_if_cancelled(cancellation)
            if not self._target_is_valid(target):
                return _outcome("target_gone")
            if budget is not None and budget.expired:
                return _outcome("target_focus_timeout")
            if time.monotonic() >= modifier_deadline:
                return _outcome("modifiers_held")
            if budget is not None:
                budget.pause(self._wait, self._poll_sec)
            else:
                self._wait(self._poll_sec)
        _raise_if_cancelled(cancellation)
        if not self._target_is_valid(target):
            return _outcome("target_gone")
        budget = budget or _WindowWait(
            ExternalWindowWaitPolicy(self._target_activation_timeout_sec), on_waiting,
        )
        request_was_accepted = False
        while True:
            _raise_if_cancelled(cancellation)
            request_was_accepted = self._activate_target(target) or request_was_accepted
            if self._target_is_foreground(target):
                break
            if budget.expired:
                return _outcome(
                    "target_focus_timeout"
                    if request_was_accepted
                    else "target_refused_focus"
                )
            budget.pause(self._wait, self._poll_sec)
            _raise_if_cancelled(cancellation)
            if not self._target_is_valid(target):
                return _outcome("target_changed")
            if budget.expired:
                return _outcome(
                    "target_focus_timeout"
                    if request_was_accepted
                    else "target_refused_focus"
                )
        _raise_if_cancelled(cancellation)
        confirmation = (
            self._confirm(target, cancellation, budget)
            if wait_policy is not None else self.confirm(target, cancellation)
        )
        _raise_if_cancelled(cancellation)
        return confirmation

    def confirm(
        self,
        target: ExternalWindowTarget,
        cancellation: CancellationToken | None = None,
        *,
        wait_policy: ExternalWindowWaitPolicy | None = None,
        on_waiting: Callable[[], None] | None = None,
    ) -> ExternalWindowActivationOutcome:
        return self._confirm(
            target, cancellation,
            _WindowWait(wait_policy or ExternalWindowWaitPolicy(self._target_confirmation_timeout_sec), on_waiting),
        )

    def _confirm(
        self,
        target: ExternalWindowTarget,
        cancellation: CancellationToken | None,
        budget: _WindowWait,
    ) -> ExternalWindowActivationOutcome:
        started_at = time.monotonic()
        checks = 0
        while True:
            _raise_if_cancelled(cancellation)
            checks += 1
            if not self._target_is_valid(target):
                return _trace_outcome(
                    "confirmation",
                    target,
                    _outcome("target_changed"),
                    started_at,
                    checks=checks,
                )
            if self._target_is_foreground(target):
                return _trace_outcome(
                    "confirmation",
                    target,
                    ExternalWindowActivationOutcome("activated"),
                    started_at,
                    checks=checks,
                )
            if budget.expired:
                return _trace_outcome(
                    "confirmation",
                    target,
                    _outcome("target_focus_timeout"),
                    started_at,
                    checks=checks,
                )
            budget.pause(self._wait, self._poll_sec)


def windows_target_is_valid(target: ExternalWindowTarget) -> bool:
    handle = _window_handle(target)
    if handle is None:
        return False
    user32 = ctypes.windll.user32
    process_id = ctypes.c_ulong()
    configure_win32_api(user32, ctypes.windll.kernel32)
    try:
        return bool(
            user32.IsWindow(handle)
            and user32.IsWindowVisible(handle)
            and user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
            and process_id.value == target.process_id
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def activate_windows_target(target: ExternalWindowTarget) -> bool:
    handle = _window_handle(target)
    if handle is None:
        return False
    try:
        return activate_top_level_window(
            handle,
            user32=ctypes.windll.user32,
            kernel32=ctypes.windll.kernel32,
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def windows_target_is_foreground(target: ExternalWindowTarget) -> bool:
    handle = _window_handle(target)
    if handle is None:
        return False
    try:
        user32 = ctypes.windll.user32
        configure_win32_api(user32, ctypes.windll.kernel32)
        return int(user32.GetForegroundWindow()) == handle
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def _window_handle(target: ExternalWindowTarget) -> int | None:
    prefix = "hwnd:"
    if not target.window_token.startswith(prefix):
        return None
    try:
        return int(target.window_token[len(prefix):], 16)
    except ValueError:
        return None


def _raise_if_cancelled(cancellation: CancellationToken | None) -> None:
    if cancellation is not None and cancellation.is_cancelled:
        raise CancelledError("External window activation was cancelled.")


def _outcome(state: ExternalWindowActivationState) -> ExternalWindowActivationOutcome:
    return ExternalWindowActivationOutcome(state, _MESSAGES[state])


def _trace_outcome(
    phase: str,
    target: ExternalWindowTarget,
    outcome: ExternalWindowActivationOutcome,
    started_at: float,
    *,
    checks: int = 0,
) -> ExternalWindowActivationOutcome:
    foreground_window, foreground_process_id, foreground_owner = (
        diagnostic_foreground_context(target)
    )
    log = logger.info if outcome.activated else logger.warning
    message = (
        "External window trace phase=%s state=%s target_window=%s "
        "target_process_id=%s foreground_window=%s foreground_process_id=%s "
        "foreground_owner=%s checks=%s elapsed_ms=%s"
    )
    values = (
        phase,
        outcome.state,
        target.window_token,
        target.process_id,
        foreground_window,
        foreground_process_id,
        foreground_owner,
        checks,
        max(0, round((time.monotonic() - started_at) * 1000)),
    )
    if not outcome.activated:
        message += " target_process=%r foreground_process=%r"
        values += (process_executable_name(target.process_id), process_executable_name(foreground_process_id))
    log(message, *values)
    return outcome


def diagnostic_foreground_context(
    target: ExternalWindowTarget,
) -> tuple[str, int, str]:
    try:
        user32 = ctypes.windll.user32
        configure_win32_api(user32, ctypes.windll.kernel32)
        handle = int(user32.GetForegroundWindow())
        if not handle:
            return "none", 0, "none"
        process_id = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
        target_handle = _window_handle(target)
        if handle == target_handle:
            owner = "target"
        elif process_id.value == os.getpid():
            owner = "clipai"
        elif process_id.value == target.process_id:
            owner = "target_process_other_window"
        else:
            owner = "other_process"
        return f"hwnd:{handle:x}", int(process_id.value), owner
    except (AttributeError, OSError, TypeError, ValueError):
        return "unavailable", 0, "unknown"
