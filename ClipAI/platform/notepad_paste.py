"""Windows Notepad main editor only. Never activate a window or send global keys."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from hashlib import sha256
import re

from ClipAI.core.errors import CancelledError, PasteFailure
from ClipAI.core.models import DirectSelection, PasteDispatchReceipt, SelectionSource
from ClipAI.core.state import CancellationToken
from ClipAI.platform.keyboard_state import windows_modifier_is_pressed
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.platform.window_focus import process_executable_name

VERIFIED_NOTEPAD_PACKAGES: frozenset[str] = frozenset()
# Only the disposable acceptance fixture may run before manual Ctrl+Z verification.
_TRIAL_PACKAGE = "Microsoft.WindowsNotepad_11.2609.11.0_x64__8wekyb3d8bbwe"
_TRIAL_TITLE = re.compile(r"\*?ClipAI-Pilot-[a-f0-9]{6}(?:\.txt)? - (?:記事本|Notepad)")
_MAX_UNITS = 128
_WM_GETTEXT, _WM_GETTEXTLENGTH, _EM_GETSEL, _EM_REPLACESEL = 13, 14, 0xB0, 0xC2


def _package(pid: int) -> str:
    kernel = ctypes.windll.kernel32
    read = kernel.GetPackageFullName
    read.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR)
    read.restype = wintypes.LONG
    process = kernel.OpenProcess(0x1000, False, pid)
    if not process:
        return ""
    try:
        name = ctypes.create_unicode_buffer(256)
        size = wintypes.UINT(len(name))
        return name.value if read(process, ctypes.byref(size), name) == 0 else ""
    finally:
        kernel.CloseHandle(process)


def _class(hwnd: int) -> str:
    read = ctypes.windll.user32.GetClassNameW
    read.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    read.restype = ctypes.c_int
    name = ctypes.create_unicode_buffer(128)
    return name.value if read(hwnd, name, len(name)) else ""


def _message(hwnd: int, code: int, param: int = 0, data: int = 0) -> int:
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    send.restype = wintypes.LPARAM
    result = ctypes.c_size_t()
    if not send(hwnd, code, param, data, 0x22, 150, ctypes.byref(result)):
        raise OSError("Notepad did not acknowledge the message")
    return result.value


def _editor(source: SelectionSource) -> tuple[int, str]:
    if capture_windows_source(source.window) != source:
        raise PasteFailure("target_changed", "記事本視窗或焦點已切換。")
    top = int(source.window.window_token.removeprefix("hwnd:"), 16)
    edit = int(source.focus_token.removeprefix("hwnd:"), 16)
    user = ctypes.windll.user32
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(edit, ctypes.byref(pid))
    ancestor = user.GetAncestor
    ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
    ancestor.restype = wintypes.HWND
    title = ctypes.create_unicode_buffer(260)
    if (pid.value != source.window.process_id or ancestor(edit, 2) != top
            or _class(top) != "Notepad" or _class(edit) != "RichEditD2DPT"
            or not user.IsWindowVisible(edit) or user.GetWindowLongW(edit, -16) & 0x08000820
            or not 0 < user.GetWindowTextW(top, title, len(title)) < len(title) - 1):
        raise PasteFailure("target_changed", "無法確認記事本可編輯正文。")
    return edit, title.value


class NotepadPaste:
    def __init__(self, packages: frozenset[str]) -> None:
        self._packages = packages

    def capture(self, source: SelectionSource) -> DirectSelection:
        edit, title = _editor(source)
        package = _package(source.window.process_id)
        trial = package not in self._packages
        if (process_executable_name(source.window.process_id).casefold() != "notepad"
                or trial and package != _TRIAL_PACKAGE):
            raise PasteFailure("target_changed", "尚未確認此記事本版本能一次復原。")
        if trial and not _TRIAL_TITLE.fullmatch(title):
            raise PasteFailure("target_changed", "此版本目前僅開放 ClipAI-Pilot 驗收分頁。")
        bounds = _message(edit, _EM_GETSEL)
        start, end = bounds & 0xffff, bounds >> 16
        length = _message(edit, _WM_GETTEXTLENGTH)
        if not 0 <= start < end <= length <= _MAX_UNITS or end - start > 8:
            raise PasteFailure("target_changed", "記事本須有明確短選文，全文限 128 個 UTF-16 單位。")
        # Use bounded document bytes solely for integrity. InputResolver owns provider input.
        buf = ctypes.create_unicode_buffer(_MAX_UNITS + 1)
        copied = _message(edit, _WM_GETTEXT, len(buf), ctypes.addressof(buf))
        raw = bytes(buf)[:copied * 2]
        document = raw.decode("utf-16-le")
        if (copied != length or "\n" in document or "\r" in document
                or _message(edit, _EM_GETSEL) != bounds or _editor(source) != (edit, title)):
            raise PasteFailure("target_changed", "記事本須為單行，且選取範圍與分頁須保持不變。")
        selected = raw[start * 2:end * 2].decode("utf-16-le")
        if trial and (start != 5 or document != f"LEFT {selected} RIGHT"):
            raise PasteFailure("target_changed", "僅限記事本驗收檔中標記間的原文。")
        return DirectSelection(source, package, title, start, end, selected,
                               "notepad", sha256(raw).digest())

    def dispatch(self, expected: DirectSelection, text: str, cancellation: CancellationToken) -> PasteDispatchReceipt:
        if not text.isascii() or not text.isprintable() or not text.strip():
            raise PasteFailure("target_changed", "無法驗證純文字譯文。")
        payload = ctypes.create_unicode_buffer(text)
        try:
            current = self.capture(expected.source)
        except PasteFailure:
            raise
        except Exception as error:
            raise PasteFailure("target_changed", "無法再確認記事本選文。") from error
        if current != expected:
            raise PasteFailure("target_changed", "記事本分頁、選取範圍或原文已變更。")
        if any(windows_modifier_is_pressed(key) is not False for key in ("ctrl", "alt", "shift")):
            raise PasteFailure("modifiers_held", "快捷鍵尚未放開。")
        edit, title = _editor(expected.source)
        if title != expected.document or _message(edit, _EM_GETSEL) != (expected.start | (expected.end << 16)):
            raise PasteFailure("target_changed", "記事本分頁或選取範圍已變更。")
        if cancellation.is_cancelled:
            raise CancelledError("Paste cancelled")
        try:
            # TRUE requests a single native undoable edit. No clipboard or global input.
            _message(edit, _EM_REPLACESEL, 1, ctypes.addressof(payload))
        except Exception:
            return PasteDispatchReceipt("dispatched_unconfirmed", "請核對記事本，貼上結果無法確認。")
        return PasteDispatchReceipt("dispatched_unconfirmed")
