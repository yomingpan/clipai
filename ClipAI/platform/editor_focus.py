"""Return from Notepad access keys only to the editor that owned the shortcut."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import time

from ClipAI.core.models import SelectionSource
from ClipAI.core.state import CancellationToken
from ClipAI.platform.native_edit_paste import _class, _message, _EM_GETSEL
from ClipAI.platform.selection_uia import capture_windows_source


def _key_tips_visible(site: int) -> bool:
    user = ctypes.windll.user32
    thread = user.GetWindowThreadProcessId(site, None)
    if not thread:
        return False
    count = 0

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def inspect(hwnd, _param):
        nonlocal count
        if user.IsWindowVisible(hwnd) and _class(hwnd) == "Microsoft.UI.Content.PopupWindowSiteBridge":
            rect = wintypes.RECT()
            if user.GetWindowRect(hwnd, ctypes.byref(rect)) and (
                0 < rect.right - rect.left <= 160 and 0 < rect.bottom - rect.top <= 160
            ):
                count += 1
        return count < 5

    user.EnumThreadWindows(thread, inspect, 0)
    return count >= 5


def settle_editor_focus(source: SelectionSource, token: CancellationToken) -> bool:
    """Run off the hook and UI threads. Never activate or search for another editor."""
    editor = int(source.focus_token[5:], 16)
    if _class(editor) != "RichEditD2DPT":
        return capture_windows_source(source.window) == source
    start = time.monotonic()
    bounds = _message(editor, _EM_GETSEL)
    dismissed = False
    while not token.is_cancelled and time.monotonic() - start < 1.2:
        current = capture_windows_source(source.window)
        if current is None:
            return False
        if current == source:
            if dismissed or time.monotonic() - start >= 0.075:
                return _message(editor, _EM_GETSEL) == bounds
        else:
            site = int(current.focus_token[5:], 16)
            if _class(site) != "InputSiteWindowClass":
                return False
            if not dismissed and _key_tips_visible(site):
                if token.is_cancelled or capture_windows_source(source.window) != current:
                    return False
                # Address only the verified menu site. No global Escape or activation.
                post = ctypes.windll.user32.PostMessageW
                post.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
                if not post(site, 0x100, 0x1B, 0x10001):
                    return False
                post(site, 0x101, 0x1B, 0xC0010001)
                dismissed = True
        time.sleep(0.01)
    return False
