from __future__ import annotations

import sys


MODIFIER_KEYS = ("ctrl", "alt", "shift")

# Physical OEM keys retain one identity when Shift or the keyboard layout
# changes between down and up. Share these tokens with listener normalization.
WINDOWS_OEM_KEY_TOKENS = {
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".",
    0xBF: "/", 0xC0: "grave", 0xDB: "[", 0xDC: "\\",
    0xDD: "]", 0xDE: "'", 0xE2: "oem_102",
}

_TOKEN_VIRTUAL_KEYS = {
    "cmd": (0x5B, 0x5C),  # VK_LWIN / VK_RWIN
    # VK_MENU is not reliably asserted for side-specific Alt events while a
    # low-level hook is processing them. Query the generic and both side keys.
    "alt": (0x12, 0xA4, 0xA5),  # VK_MENU, VK_LMENU, VK_RMENU
    "altgr": (0xA5,),  # VK_RMENU
    **{f"top_row_{digit}": (0x30 + digit,) for digit in range(10)},
    "ctrl": (0x11,),  # VK_CONTROL
    "shift": (0x10,),  # VK_SHIFT
    **{token: (vk,) for vk, token in WINDOWS_OEM_KEY_TOKENS.items()},
    "enter": (0x0D,),  # VK_RETURN includes the numeric keypad Enter
    **{str(digit): (0x30 + digit, 0x60 + digit) for digit in range(10)},
    **{chr(code).lower(): (code,) for code in range(0x41, 0x5B)},
}


def windows_key_is_pressed(token: str) -> bool | None:
    """Return the physical state of a normalized hotkey token when available."""
    virtual_keys = _TOKEN_VIRTUAL_KEYS.get(token)
    if virtual_keys is None or sys.platform != "win32":
        return None
    try:
        import ctypes

        from ClipAI.platform.win32_api import configure_win32_api

        configure_win32_api(
            ctypes.windll.user32,
            getattr(ctypes.windll, "kernel32", None),
        )
        return any(
            bool(ctypes.windll.user32.GetAsyncKeyState(virtual_key) & 0x8000)
            for virtual_key in virtual_keys
        )
    except (AttributeError, OSError):
        return None


def windows_modifier_is_pressed(modifier: str) -> bool | None:
    """Return the physical modifier state when Windows can report it."""
    if modifier not in MODIFIER_KEYS:
        return None
    return windows_key_is_pressed(modifier)
