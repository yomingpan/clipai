from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from io import BytesIO
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import html
import logging
import struct
import time
from uuid import uuid4

import pyperclip

from ClipAI.core.errors import InputError
from ClipAI.core.models import ImageContent

logger = logging.getLogger("clipai.clipboard_native")


def _native_write_error(api: str) -> OSError:
    code = int(ctypes.GetLastError())
    logger.warning("Clipboard native failure api=%s winerror=%s", api, code)
    return ctypes.WinError(code)


MAX_CLIPBOARD_IMAGE_BYTES = 20 * 1024 * 1024

# GetClipboardData does not always return an HGLOBAL. Bitmap, palette,
# metafile, owner-display, and private formats can expose opaque native handles.
# The standard formats below, registered formats, and the CF_GDIOBJ range are
# documented as global-memory backed. CF_DIB and CF_DIBV5 preserve image
# content without copying a redundant synthesized CF_BITMAP handle.
_HGLOBAL_CLIPBOARD_FORMATS = frozenset({
    1,   # CF_TEXT
    4,   # CF_SYLK
    5,   # CF_DIF
    6,   # CF_TIFF
    7,   # CF_OEMTEXT
    8,   # CF_DIB
    10,  # CF_PENDATA
    11,  # CF_RIFF
    12,  # CF_WAVE
    13,  # CF_UNICODETEXT
    15,  # CF_HDROP
    16,  # CF_LOCALE
    17,  # CF_DIBV5
    0x0081,  # CF_DSPTEXT
})


@dataclass(frozen=True)
class _ClipboardFormatSnapshot:
    format_id: int
    data: bytes


@dataclass(frozen=True)
class WindowsClipboardSnapshot:
    formats: tuple[_ClipboardFormatSnapshot, ...]


class SystemClipboard:
    def snapshot(self) -> WindowsClipboardSnapshot:
        return _snapshot_native_formats()[0]

    def snapshot_with_sequence(self) -> tuple[WindowsClipboardSnapshot, int]:
        return _snapshot_native_formats()

    def sequence_number(self) -> int:
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())

    def restore_if_unchanged(self, snapshot: WindowsClipboardSnapshot, expected_sequence: int) -> bool:
        return _replace_clipboard(snapshot, expected_sequence=expected_sequence)

    def read_image(self) -> ImageContent | None:
        try:
            from PIL import Image, ImageGrab

            value = ImageGrab.grabclipboard()
            if not isinstance(value, Image.Image):
                return None
            buffer = BytesIO()
            value.convert("RGB").save(buffer, format="PNG", optimize=True)
            data = buffer.getvalue()
        except (OSError, ValueError) as exc:
            raise InputError("Clipboard image could not be decoded.") from exc
        if len(data) > MAX_CLIPBOARD_IMAGE_BYTES:
            raise InputError("Clipboard image is too large. Copy a smaller image and try again.")
        return ImageContent(data=data, mime_type="image/png")

    def read_text(self) -> str:
        value = pyperclip.paste()
        return "" if value is None else str(value)

    def write_text(self, text: str) -> None:
        _replace_clipboard(_text_snapshot(text, private=False))

    def write_transient_if_unchanged(self, text: str, expected_sequence: int) -> int:
        return _replace_sequence(
            _marked_transient_text(text), expected_sequence=expected_sequence, verify_commit=True,
        )

    def stage_guarded_text(self, text: str, *, plain_text_only: bool = False) -> tuple[WindowsClipboardSnapshot, int]:
        original: list[WindowsClipboardSnapshot] = []
        sequence = _replace_sequence(
            (_marked_transient_text(text, plain_text_only=True) if plain_text_only else _marked_transient_text(text)),
            expected_sequence=None, verify_commit=True,
            capture_original=original.append,
        )
        return original[0], sequence

    def write_transient_text(self, text: str) -> None:
        _replace_clipboard(_transient_text_snapshot(text))


def _snapshot_native_formats() -> tuple[WindowsClipboardSnapshot, int]:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    _configure_clipboard_functions(user32, kernel32)
    _open_clipboard(user32)
    try:
        return _snapshot_open_clipboard(user32, kernel32)
    finally:
        user32.CloseClipboard()


def _snapshot_open_clipboard(user32, kernel32) -> tuple[WindowsClipboardSnapshot, int]:
    formats: list[_ClipboardFormatSnapshot] = []
    format_ids: list[int] = []
    format_id = 0
    while True:
        format_id = int(user32.EnumClipboardFormats(format_id))
        if format_id == 0:
            break
        format_ids.append(format_id)
    available = frozenset(format_ids)
    for format_id in format_ids:
        if _is_redundant_opaque_format(format_id, available):
            continue
        if not _is_hglobal_clipboard_format(format_id):
            raise InputError(
                f"Clipboard format {format_id} cannot be completely preserved safely."
            )
        handle = user32.GetClipboardData(format_id)
        if not handle:
            raise InputError(f"Clipboard format {format_id} could not be rendered for preservation.")
        size = int(kernel32.GlobalSize(handle))
        if size <= 0:
            raise InputError(f"Clipboard format {format_id} has no preservable global-memory data.")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise InputError(f"Clipboard format {format_id} could not be locked for preservation.")
        try:
            formats.append(_ClipboardFormatSnapshot(format_id, ctypes.string_at(pointer, size)))
        finally:
            kernel32.GlobalUnlock(handle)
    sequence = int(user32.GetClipboardSequenceNumber())
    return WindowsClipboardSnapshot(tuple(formats)), sequence


def _marked_transient_text(text: str, *, plain_text_only: bool = False) -> WindowsClipboardSnapshot:
    snapshot = _transient_text_snapshot(text)
    if plain_text_only:
        snapshot = WindowsClipboardSnapshot((snapshot.formats[0], *snapshot.formats[2:]))
    marker_format = int(ctypes.windll.user32.RegisterClipboardFormatW("ClipAI Transient Paste Transaction"))
    if not marker_format:
        raise ctypes.WinError()
    marker = _ClipboardFormatSnapshot(marker_format, uuid4().bytes)
    return WindowsClipboardSnapshot((*snapshot.formats, marker))


def _is_hglobal_clipboard_format(format_id: int) -> bool:
    return (
        format_id in _HGLOBAL_CLIPBOARD_FORMATS
        or 0x0300 <= format_id <= 0x03FF
        or 0xC000 <= format_id <= 0xFFFF
    )


def _is_redundant_opaque_format(format_id: int, available: frozenset[int]) -> bool:
    has_dib = 8 in available or 17 in available
    return has_dib and format_id in {2, 9}


def _replace_clipboard(
    snapshot: WindowsClipboardSnapshot,
    *,
    expected_sequence: int | None = None,
) -> bool:
    return bool(_replace_sequence(snapshot, expected_sequence=expected_sequence))


def _replace_sequence(
    snapshot: WindowsClipboardSnapshot, *, expected_sequence: int | None,
    verify_commit: bool = False,
    capture_original: Callable[[WindowsClipboardSnapshot], None] | None = None,
) -> int:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    _configure_clipboard_functions(user32, kernel32)
    with _clipboard_owner(user32) as owner:
        _open_clipboard(user32, owner)
        handles: list[tuple[int, int]] = []
        transferred: set[int] = set()
        try:
            if expected_sequence is not None and int(user32.GetClipboardSequenceNumber()) != expected_sequence:
                return 0
            if capture_original is not None:
                capture_original(_snapshot_open_clipboard(user32, kernel32)[0])
            handles = [
                (item.format_id, _global_memory(item.data, kernel32))
                for item in snapshot.formats
            ]
            if not user32.EmptyClipboard():
                raise _native_write_error("EmptyClipboard")
            for clipboard_format, handle in handles:
                if not user32.SetClipboardData(clipboard_format, handle):
                    raise _native_write_error("SetClipboardData")
                transferred.add(handle)
            sequence = int(user32.GetClipboardSequenceNumber()) if expected_sequence is not None or verify_commit else 1
        finally:
            user32.CloseClipboard()
            for _format, handle in handles:
                if handle not in transferred:
                    kernel32.GlobalFree(handle)

        if not verify_commit or int(user32.GetClipboardSequenceNumber()) == sequence:
            return sequence
        # Windows may finalize synthesized formats when the write is closed.
        # Reopen to prove the exact explicit formats, including our unique marker,
        # still have the handles committed by this write before adopting a sequence.
        _open_clipboard(user32, owner)
        try:
            for format_id, handle in handles:
                observed = user32.GetClipboardData(format_id)
                if observed != handle:
                    logger.warning(
                        "Clipboard native rejection stage=commit_format_%s format_role=%s",
                        "handle_changed" if observed else "missing",
                        "marker" if format_id == handles[-1][0] else "payload",
                    )
                    return 0
            marker_handle = handles[-1][1]
            marker = snapshot.formats[-1].data
            if kernel32.GlobalSize(marker_handle) < len(marker):
                logger.warning("Clipboard native rejection stage=commit_marker_size")
                return 0
            pointer = kernel32.GlobalLock(marker_handle)
            if not pointer:
                logger.warning("Clipboard native rejection stage=commit_marker_lock")
                return 0
            try:
                if ctypes.string_at(pointer, len(marker)) != marker:
                    logger.warning("Clipboard native rejection stage=commit_marker_mismatch")
                    return 0
            finally:
                kernel32.GlobalUnlock(marker_handle)
            return int(user32.GetClipboardSequenceNumber())
        finally:
            user32.CloseClipboard()


def _transient_text_snapshot(
    text: str,
    register_format: Callable[[str], int] | None = None,
) -> WindowsClipboardSnapshot:
    return _text_snapshot(text, register_format=register_format, private=True)


def _text_snapshot(
    text: str,
    register_format: Callable[[str], int] | None = None,
    *,
    private: bool,
) -> WindowsClipboardSnapshot:
    if register_format is None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        _configure_clipboard_functions(user32, kernel32)
        register_format = lambda name: int(user32.RegisterClipboardFormatW(name))
    html_format = register_format("HTML Format")
    if not html_format:
        raise ctypes.WinError()
    clipboard_text = _normalize_windows_text_lines(text)
    formats = [
        _ClipboardFormatSnapshot(13, clipboard_text.encode("utf-16-le") + b"\x00\x00"),
        _ClipboardFormatSnapshot(html_format, _html_clipboard_payload(text)),
    ]
    privacy_formats = () if not private else (
        "ExcludeClipboardContentFromMonitorProcessing",
        "CanIncludeInClipboardHistory",
        "CanUploadToCloudClipboard",
    )
    for name in privacy_formats:
        format_id = register_format(name)
        if not format_id:
            raise ctypes.WinError()
        formats.append(_ClipboardFormatSnapshot(format_id, struct.pack("<I", 0)))
    return WindowsClipboardSnapshot(tuple(formats))


def _normalize_windows_text_lines(text: str) -> str:
    """Encode every logical line break in the native Windows clipboard form."""

    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def _html_clipboard_payload(text: str) -> bytes:
    """Return a safe CF_HTML fragment whose only markup is explicit line breaks."""

    logical_text = text.replace("\r\n", "\n").replace("\r", "\n")
    fragment = html.escape(logical_text, quote=False).replace("\n", "<br>").encode("utf-8")
    prefix = b"<html><body><!--StartFragment-->"
    suffix = b"<!--EndFragment--></body></html>"
    header_template = (
        "Version:1.0\r\n"
        "StartHTML:{start_html:010d}\r\n"
        "EndHTML:{end_html:010d}\r\n"
        "StartFragment:{start_fragment:010d}\r\n"
        "EndFragment:{end_fragment:010d}\r\n"
    )
    empty_header = header_template.format(
        start_html=0,
        end_html=0,
        start_fragment=0,
        end_fragment=0,
    ).encode("ascii")
    start_html = len(empty_header)
    start_fragment = start_html + len(prefix)
    end_fragment = start_fragment + len(fragment)
    end_html = end_fragment + len(suffix)
    header = header_template.format(
        start_html=start_html,
        end_html=end_html,
        start_fragment=start_fragment,
        end_fragment=end_fragment,
    ).encode("ascii")
    return header + prefix + fragment + suffix + b"\x00"


def _configure_clipboard_functions(user32, kernel32) -> None:
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    user32.EnumClipboardFormats.restype = wintypes.UINT
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT


@contextmanager
def _clipboard_owner(user32):
    """Keep a hidden, thread-owned HWND alive through the write and verification."""
    owner = user32.CreateWindowExW(
        0, "STATIC", None, 0, 0, 0, 0, 0, wintypes.HWND(-3), None, None, None,
    )
    if not owner:
        raise _native_write_error("CreateWindowExW")
    try:
        yield owner
    finally:
        if not user32.DestroyWindow(owner):
            _native_write_error("DestroyWindow")


def _open_clipboard(user32, owner=None) -> None:
    for attempt in range(10):
        if user32.OpenClipboard(owner):
            return
        if attempt == 9:
            raise _native_write_error("OpenClipboard")
        time.sleep(0.01)


def _global_memory(data: bytes, kernel32) -> int:
    gmem_moveable = 0x0002
    handle = kernel32.GlobalAlloc(gmem_moveable, len(data))
    if not handle:
        raise _native_write_error("GlobalAlloc")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        error = _native_write_error("GlobalLock")
        kernel32.GlobalFree(handle)
        raise error
    try:
        ctypes.memmove(pointer, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle
