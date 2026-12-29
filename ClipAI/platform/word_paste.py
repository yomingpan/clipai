"""Word main-story evidence and range-bound plain-text PasteSpecial.

Only called for a verified Word build or the isolated desktop acceptance fixture.
No focus activation, global keyboard injection, document enumeration or undo.
"""
from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
from uuid import UUID

from ClipAI.core.errors import CancelledError, PasteFailure
from ClipAI.core.models import PasteDispatchReceipt, SelectionSource, DirectSelection
from ClipAI.core.state import CancellationToken
from ClipAI.platform.keyboard_state import windows_modifier_is_pressed
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.platform.window_focus import process_executable_name


# Populate only after physical shortcut + single Ctrl+Z acceptance on this field.
VERIFIED_WORD_BUILDS: frozenset[str] = frozenset()


def _get(obj, name):
    from System.Reflection import BindingFlags
    return obj.GetType().InvokeMember(name, BindingFlags.GetProperty, None, obj, None)


def _word_window(source: SelectionSource):
    import clr  # noqa: F401 - bootstrap the same CLR used by Windows UIA
    from System import IntPtr
    from System.Runtime.InteropServices import Marshal

    hwnd = int(source.focus_token.removeprefix("hwnd:"), 16)
    # Word exposes its native Window object on the focused _WwG child.
    name = ctypes.create_unicode_buffer(64)
    get_class = ctypes.windll.user32.GetClassNameW
    get_class.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    get_class.restype = ctypes.c_int
    if not get_class(hwnd, name, len(name)) or name.value != "_WwG":
        raise ValueError("not a Word document pane")
    dispatch = UUID("00020400-0000-0000-C000-000000000046").bytes_le
    accessible = ctypes.oledll.oleacc.AccessibleObjectFromWindow
    accessible.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    accessible.restype = ctypes.c_long
    pointer = ctypes.c_void_p()
    if accessible(hwnd, 0xFFFFFFF0, dispatch, ctypes.byref(pointer)) or not pointer.value:
        raise ValueError("Word window unavailable")
    native = IntPtr(pointer.value)
    try:
        return Marshal.GetObjectForIUnknown(native)
    finally:
        Marshal.Release(native)


def _prepare_paste(span) -> Callable[[], None]:
    from System import Array, Int32, Object, Type
    from System.Reflection import BindingFlags

    # Range.PasteSpecial(IconIndex, Link, Placement, DisplayAsIcon, DataType=wdPasteText)
    args = Array[Object]([Type.Missing] * 4 + [Int32(2)])
    flags = BindingFlags.InvokeMethod | BindingFlags.OptionalParamBinding
    return lambda: span.GetType().InvokeMember("PasteSpecial", flags, None, span, args)


class WordRangePaste:
    def __init__(self, builds: frozenset[str]) -> None:
        self._builds = builds

    def _inspect(self, source: SelectionSource):
        if (not self._builds or capture_windows_source(source.window) != source
                or process_executable_name(source.window.process_id).casefold() != "winword"):
            raise PasteFailure("target_changed", "原視窗或欄位已切換。")
        window = _word_window(source)
        app = _get(window, "Application")
        build = str(_get(app, "Build"))
        if build not in self._builds:
            raise PasteFailure("target_changed", "尚未確認此 Word 版本能一次復原。")
        doc = _get(window, "Document")
        selection = _get(window, "Selection")
        span = _get(selection, "Range")
        start, end = _get(span, "Start"), _get(span, "End")
        if (int(source.window.window_token[5:], 16) != _get(window, "Hwnd")
                or _get(doc, "ReadOnly") or _get(doc, "ProtectionType") != -1
                or _get(doc, "TrackRevisions") or _get(span, "StoryType") != 1
                or _get(selection, "Type") != 2 or not 0 < end - start <= 8
                or any(_get(_get(doc, collection), "Count") for collection in
                       ("Fields", "ContentControls", "Tables", "FormFields", "Revisions", "Hyperlinks"))):
            raise PasteFailure("target_changed", "無法確認 Word 選取範圍為一般可編輯正文。")
        proof = DirectSelection(source, build, str(_get(doc, "FullName")), start, end, _get(span, "Text"), "winword")
        if capture_windows_source(source.window) != source:
            raise PasteFailure("target_changed", "原視窗或欄位已切換。")
        return proof, span

    def capture(self, source: SelectionSource) -> DirectSelection:
        return self._inspect(source)[0]

    def dispatch(self, expected: DirectSelection, cancellation: CancellationToken,
                 owns_clipboard: Callable[[], bool]) -> PasteDispatchReceipt:
        try:
            current, span = self._inspect(expected.source)
        except PasteFailure:
            raise
        except Exception as error:
            raise PasteFailure("target_changed", "Word 無法再次確認原選取範圍。") from error
        if current != expected:
            raise PasteFailure("target_changed", "Word 文件、選取範圍或原文已變更。")
        paste = _prepare_paste(span)
        if any(windows_modifier_is_pressed(key) is not False for key in ("ctrl", "alt", "shift")):
            raise PasteFailure("modifiers_held", "快捷鍵尚未放開。")
        if not owns_clipboard():
            raise PasteFailure("clipboard_unavailable", "剪貼簿已變更。")
        if capture_windows_source(expected.source.window) != expected.source:
            raise PasteFailure("target_changed", "原視窗或欄位已切換。")
        if cancellation.is_cancelled:
            raise CancelledError("Paste cancelled")
        try:
            paste()
        except Exception:
            return PasteDispatchReceipt(
                "dispatched_unconfirmed", "請核對 Word 原欄位，貼上結果無法確認。", needs_review=True,
            )
        return PasteDispatchReceipt("dispatched_unconfirmed")
