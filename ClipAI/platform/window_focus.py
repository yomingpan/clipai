from __future__ import annotations

from collections.abc import Callable
import ctypes
from pathlib import Path
import os
import threading
from typing import Any

from ClipAI.core.models import ExternalWindowRef, PasteTarget
from ClipAI.platform.win32_api import WinEventProc, configure_win32_api


EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class WindowsForegroundWindowMonitor:
    """Observe Windows foreground changes without driving application policy."""

    def __init__(
        self,
        callback: Callable[[PasteTarget], None],
        *,
        user32=None,
        read_target: Callable[[int, int], tuple[int, str, str] | None] | None = None,
        process_id: int | None = None,
        is_owned_process: Callable[[int], bool] = lambda _process_id: False,
        callback_factory=None,
    ) -> None:
        self._callback = callback
        self._user32 = user32 or ctypes.windll.user32
        windll = getattr(ctypes, "windll", None)
        configure_win32_api(self._user32, getattr(windll, "kernel32", None))
        self._read_target = read_target or _read_windows_target
        self._process_id = os.getpid() if process_id is None else process_id
        self._is_owned_process = is_owned_process
        self._callback_factory = callback_factory or WinEventProc
        self._hook: Any | None = None
        self._callback_ref: Any | None = None
        self._sequence = 0
        self._external_focus_epoch = 0
        self._external_identity: tuple[int, int, str, str] | None = None
        self._latest_external_target: PasteTarget | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._hook is not None:
            return
        self._callback_ref = self._callback_factory(self._on_foreground_event)
        hook = self._user32.SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND,
            EVENT_SYSTEM_FOREGROUND,
            0,
            self._callback_ref,
            0,
            0,
            WINEVENT_OUTOFCONTEXT,
        )
        if not hook:
            self._callback_ref = None
            raise OSError("Could not monitor the Windows foreground window.")
        self._hook = hook
        self.capture_foreground_target()

    @property
    def latest_external_target(self) -> PasteTarget | None:
        with self._lock:
            return self._latest_external_target

    def is_same_external_visit(self, expected: PasteTarget) -> bool:
        current = self.latest_external_target
        return bool(
            current and expected.external_focus_epoch
            and current.external_focus_epoch == expected.external_focus_epoch
            and current.window_token == expected.window_token and current.process_id == expected.process_id
        )

    def confirm_external_source(self, source: ExternalWindowRef) -> PasteTarget | None:
        """Bind a frozen editor to the current foreground without waiting for WinEvent."""
        try:
            handle = int(self._user32.GetForegroundWindow())
        except (AttributeError, OSError, TypeError, ValueError):
            return None
        if not handle or source.window_token != f"hwnd:{handle:x}":
            return None
        current = self.latest_external_target
        if current is None or current.window_token != source.window_token or current.process_id != source.process_id:
            current = self._observe(handle)
        if current is None or current.process_id != source.process_id:
            return None
        return current

    def capture_foreground_target(self) -> PasteTarget | None:
        """Capture the external foreground target at an explicit user intent."""
        try:
            current = int(self._user32.GetForegroundWindow())
        except (AttributeError, OSError, TypeError, ValueError):
            return None
        return self._observe(current) if current else None

    def stop(self) -> None:
        hook = self._hook
        if hook is None:
            return
        try:
            unhooked = bool(self._user32.UnhookWinEvent(hook))
        except (AttributeError, OSError, TypeError, ValueError):
            unhooked = False
        if unhooked:
            self._hook = None
            self._callback_ref = None

    def _on_foreground_event(
        self,
        _hook,
        _event,
        window,
        _object_id,
        _child_id,
        _event_thread,
        _event_time,
    ) -> None:
        try:
            handle = int(window or 0)
        except (TypeError, ValueError):
            return
        if handle:
            self._observe(handle)

    def _observe(self, handle: int) -> PasteTarget | None:
        details = self._read_target(handle, self._process_id)
        if details is None:
            return None
        process_id, application_name, window_title = details
        if self._is_owned_process(process_id):
            return None
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
            identity = (handle, process_id, application_name, window_title)
            if identity != self._external_identity:
                self._external_identity = identity
                self._external_focus_epoch = sequence
            target = PasteTarget(
                window_token=f"hwnd:{handle:x}",
                process_id=process_id,
                application_name=application_name,
                window_title=window_title,
                observation_sequence=sequence,
                external_focus_epoch=self._external_focus_epoch,
            )
            self._latest_external_target = target
        self._callback(target)
        return target


def _read_windows_target(handle: int, own_process_id: int) -> tuple[int, str, str] | None:
    user32 = ctypes.windll.user32
    configure_win32_api(user32, ctypes.windll.kernel32)
    process_id = ctypes.c_ulong()
    try:
        if not user32.IsWindow(handle) or not user32.IsWindowVisible(handle):
            return None
        if not user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id)):
            return None
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    if not process_id.value or process_id.value == own_process_id:
        return None
    title = _window_title(user32, handle)
    application_name = process_executable_name(process_id.value, unavailable="Windows app")
    return process_id.value, application_name, title


def _window_title(user32, handle: int) -> str:
    try:
        length = max(0, int(user32.GetWindowTextLengthW(handle)))
        if not length:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buffer, len(buffer))
        return buffer.value.strip()
    except (AttributeError, OSError, TypeError, ValueError):
        return ""


def foreground_executable_name() -> str:
    """Read only the current foreground process identity."""
    try:
        user32 = ctypes.windll.user32
        configure_win32_api(user32, ctypes.windll.kernel32)
        window = user32.GetForegroundWindow()
        pid = ctypes.c_ulong()
        if window and user32.GetWindowThreadProcessId(window, ctypes.byref(pid)):
            return process_executable_name(pid.value, unavailable="")
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return ""


def process_executable_name(process_id: int, *, unavailable: str = "unavailable") -> str:
    if process_id <= 0:
        return unavailable
    kernel32 = None
    handle = None
    try:
        kernel32 = ctypes.windll.kernel32
        configure_win32_api(ctypes.windll.user32, kernel32)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
        if not handle:
            return unavailable
        size = ctypes.c_ulong(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return unavailable
        return Path(buffer.value).stem or unavailable
    except Exception:
        return unavailable
    finally:
        if handle:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass
