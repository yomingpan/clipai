"""Windows native text controls with undoable selection replacement. Never activate a window or send global keys."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from hashlib import sha256

from ClipAI.core.errors import CancelledError, PasteFailure
from ClipAI.core.models import DirectSelection, PasteDispatchReceipt, SelectionSource
from ClipAI.core.state import CancellationToken
from ClipAI.platform.keyboard_state import windows_modifier_is_pressed
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.platform.sensitive_control import is_sensitive_control_label
from ClipAI.platform.window_focus import process_executable_name

_EDITOR_CLASSES = frozenset({"edit", "richedit20w", "richedit50w", "richeditd2dpt"})
_MAX_UNITS = 4096
_EM_GETLINECOUNT, _EM_LINEINDEX, _EM_LINELENGTH = 0xBA, 0xBB, 0xC1
_WM_GETTEXT, _WM_GETTEXTLENGTH, _EM_GETSEL, _EM_REPLACESEL = 13, 14, 0xB0, 0xC2
_UNSAFE_STYLES = 0x08000000 | 0x2000 | 0x0800 | 0x0020 | 0x0018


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
        raise OSError("The native editor did not acknowledge the message")
    return result.value


def _editor(source: SelectionSource) -> tuple[int, str, str]:
    if capture_windows_source(source.window) != source:
        raise PasteFailure("target_changed", "原視窗或焦點已切換。")
    top = int(source.window.window_token.removeprefix("hwnd:"), 16)
    edit = int(source.focus_token.removeprefix("hwnd:"), 16)
    user = ctypes.windll.user32
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(edit, ctypes.byref(pid))
    ancestor = user.GetAncestor
    ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
    ancestor.restype = wintypes.HWND
    title = ctypes.create_unicode_buffer(260)
    editor_class = _class(edit).casefold()
    if (pid.value != source.window.process_id or ancestor(edit, 2) != top
            or editor_class not in _EDITOR_CLASSES
            or not user.IsWindowVisible(edit) or not user.IsWindowEnabled(wintypes.HWND(edit))
            or not user.IsWindowUnicode(wintypes.HWND(edit))
            or user.GetWindowLongW(edit, -16) & _UNSAFE_STYLES
            or not 0 < user.GetWindowTextW(top, title, len(title)) < len(title) - 1):
        raise PasteFailure("target_changed", "此欄位不支援可復原的原生文字替換。")
    if is_sensitive_control_label(title.value) or _message(edit, 0x00D2):  # EM_GETPASSWORDCHAR
        raise PasteFailure("target_changed", "受保護的欄位不能讀取或貼上。")
    return edit, title.value, editor_class


class NativeEditPaste:
    @staticmethod
    def is_native_control(source: SelectionSource) -> bool:
        hwnd = int(source.focus_token.removeprefix("hwnd:"), 16)
        return _class(hwnd).casefold() in _EDITOR_CLASSES

    def capture(self, source: SelectionSource) -> DirectSelection:
        proof, _ = self._capture_document(source)
        return proof

    def _capture_document(self, source: SelectionSource) -> tuple[DirectSelection, bytes]:
        edit, title, editor_class = _editor(source)
        application = process_executable_name(source.window.process_id, unavailable="").casefold()
        if not application:
            raise PasteFailure("target_changed", "無法確認原程式身分。")
        bounds = _message(edit, _EM_GETSEL)
        start, end = bounds & 0xffff, bounds >> 16
        length = _message(edit, _WM_GETTEXTLENGTH)
        if length > _MAX_UNITS:
            raise PasteFailure("target_changed", "文件超過 4096 個 UTF-16 單位。")
        if not 0 <= start <= end <= length + 1:
            raise PasteFailure("target_changed", "無法確認原選取範圍。")
        # Use bounded document bytes solely for integrity. InputResolver owns provider input.
        buf = ctypes.create_unicode_buffer(_MAX_UNITS + 1)
        copied = _message(edit, _WM_GETTEXT, len(buf), ctypes.addressof(buf))
        raw = bytes(buf)[:copied * 2]
        document = raw.decode("utf-16-le")
        if copied != length:
            raise PasteFailure("target_changed", "文件長度與讀取內容不符。")
        if _message(edit, _EM_GETSEL) != bounds:
            raise PasteFailure("target_changed", "選取範圍已變更。")
        if _editor(source) != (edit, title, editor_class):
            raise PasteFailure("target_changed", "原視窗或欄位已變更。")
        offsets = raw
        if "\r\n" in document:
            # WM_GETTEXT may expand native paragraph marks. Measure the actual
            # selection coordinate space without moving the caret or selection.
            lines = _message(edit, _EM_GETLINECOUNT)
            if not 1 <= lines <= length + 1:
                raise PasteFailure("target_changed", "無法核對文件行數。")
            last = _message(edit, _EM_LINEINDEX, lines - 1)
            if last > length:
                raise PasteFailure("target_changed", "無法核對末行位置。")
            units = last + _message(edit, _EM_LINELENGTH, last)
            breaks = document.count("\r\n")
            if units not in (length, length - breaks):
                # A formatted RichEdit can report a different final line length.
                # With one display line per paragraph, its start is independent
                # of that length. Reject soft wraps and mixed line endings.
                tail = document.rsplit("\r\n", 1)[1]
                if (lines != breaks + 1 or document.count("\r") != breaks
                        or document.count("\n") != breaks):
                    raise PasteFailure("target_changed", "無法核對換行位置。")
                units = last + len(tail.encode("utf-16-le")) // 2
            if units == length - breaks:
                offsets = document.replace("\r\n", "\r").encode("utf-16-le")
            elif units != length:
                raise PasteFailure("target_changed", "無法核對換行位置。")
            if _message(edit, _EM_GETSEL) != bounds:
                raise PasteFailure("target_changed", "選取範圍已變更。")
        # RichEdit may include its implicit final paragraph mark in EM_GETSEL.
        # Keep the native range for dispatch, but never translate that mark.
        document_end = len(offsets) // 2
        includes_terminal_mark = (
            editor_class.startswith("richedit") and start < document_end
            and end == document_end + 1
        )
        if end > document_end and not includes_terminal_mark:
            raise PasteFailure("target_changed", "無法核對換行位置。")
        text_end = min(end, document_end)
        selected = offsets[start * 2:text_end * 2].decode("utf-16-le")
        return DirectSelection(
            source, editor_class, title, start, text_end, selected, application,
            sha256(raw).digest(), method="native_edit",
            includes_terminal_mark=includes_terminal_mark,
        ), offsets

    def dispatch(self, expected: DirectSelection, text: str, cancellation: CancellationToken) -> PasteDispatchReceipt:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip() or not text.replace("\n", "").replace("\t", "").isprintable():
            raise PasteFailure("target_changed", "無法驗證純文字譯文。")
        payload = ctypes.create_unicode_buffer(text.replace("\n", "\r\n"))
        try:
            current, original = self._capture_document(expected.source)
        except PasteFailure:
            raise
        except Exception as error:
            raise PasteFailure("target_changed", "無法再確認原欄位選文。") from error
        if current != expected:
            raise PasteFailure("target_changed", "原視窗、選取範圍或原文已變更。")
        undoable_classes = {"edit", "richedit50w"} if expected.start == expected.end else {"richedit50w", "richeditd2dpt"}
        if expected.build not in undoable_classes:
            raise PasteFailure("target_changed", "此欄位的這項寫入尚未通過單次復原驗證。")
        if any(windows_modifier_is_pressed(key) is not False for key in ("ctrl", "alt", "shift")):
            raise PasteFailure("modifiers_held", "快捷鍵尚未放開。")
        edit, title, editor_class = _editor(expected.source)
        if "\n" in text and not ctypes.windll.user32.GetWindowLongW(edit, -16) & 0x0004:
            raise PasteFailure("target_changed", "原欄位無法接收多行文字，已改為預覽。")
        native_end = expected.end + int(expected.includes_terminal_mark)
        if (title != expected.document or editor_class != expected.build
                or _message(edit, _EM_GETSEL) != (expected.start | (native_end << 16))
                or capture_windows_source(expected.source.window) != expected.source):
            raise PasteFailure("target_changed", "原視窗或選取範圍已變更。")
        expected_document = (
            original[:expected.start * 2].decode("utf-16-le")
            + text + original[expected.end * 2:].decode("utf-16-le")
        ).replace("\r\n", "\n").replace("\r", "\n")
        if len(expected_document.replace("\n", "\r\n").encode("utf-16-le")) // 2 > _MAX_UNITS:
            raise PasteFailure("target_changed", "貼上後的欄位內容超過可核對範圍。")
        if cancellation.is_cancelled:
            raise CancelledError("Paste cancelled")
        review = PasteDispatchReceipt(
            "dispatched_unconfirmed", "請核對原欄位，貼上結果無法確認。", needs_review=True,
        )
        try:
            # TRUE requests one undoable edit. Read-back is passive and cannot retry the write.
            _message(edit, _EM_REPLACESEL, 1, ctypes.addressof(payload))
            after, actual = self._capture_document(expected.source)
            actual_document = actual.decode("utf-16-le").replace("\r\n", "\n").replace("\r", "\n")
            if after.document != expected.document or after.build != expected.build or actual_document != expected_document:
                return review
        except Exception:
            return review
        return PasteDispatchReceipt("dispatched_unconfirmed")
