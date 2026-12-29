from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import tkinter as tk
import uuid

import customtkinter as ctk

from ClipAI.core.commands import CloseShortcutOutputSettings, ControlSurfaceActivated, ControlSurfaceReleased, SetEnglishDirectPaste
from ClipAI.core.models import ControlSurfaceRef, ShortcutOutputSettingsState
from ClipAI.core.ports import NativeWindowSurface
from ClipAI.ui.dialog_lifecycle import DialogLifecycle, owned_window_is_open


_SURFACE = ControlSurfaceRef("shortcut-output-settings", "shortcut_output_settings")


class ShortcutOutputSettingsDialog:
    def __init__(self, master: tk.Misc, command_sink: Callable[[object], None], native: NativeWindowSurface) -> None:
        self._command_sink = command_sink
        self._state = ShortcutOutputSettingsState(False)
        self._window = ctk.CTkToplevel(master)
        self._window.withdraw()
        self._window.title("快捷鍵輸出")
        self._window.minsize(360, 250)
        self._window.grid_columnconfigure(0, weight=1)
        self._lifecycle = DialogLifecycle(
            self._window, owns_mainloop=False,
            window_activator=lambda window: native.activate(window.winfo_id()),
        )
        self._window.protocol("WM_DELETE_WINDOW", self._request_close)
        self._window.bind("<Escape>", self._request_close)
        self._window.bind("<FocusIn>", self._focus, add="+")
        self._window.bind("<FocusOut>", self._focus_out, add="+")

        ctk.CTkLabel(self._window, text="翻譯成英文", anchor="w").grid(
            row=0, column=0, sticky="ew", padx=22, pady=(18, 0),
        )
        ctk.CTkLabel(self._window, text="Ctrl+Alt+2 短按", anchor="w").grid(
            row=1, column=0, sticky="ew", padx=22, pady=(0, 10),
        )
        self._selection = tk.IntVar(self._window)
        self._paste = ctk.CTkRadioButton(
            self._window, text="貼回選文", variable=self._selection, value=1, command=self._select,
        )
        self._paste.grid(row=2, column=0, sticky="w", padx=22)
        ctk.CTkLabel(
            self._window, text="無法安全貼回且有可用譯文時，會開啟預覽。", anchor="w",
        ).grid(row=3, column=0, sticky="ew", padx=22, pady=(0, 8))
        self._preview = ctk.CTkRadioButton(
            self._window, text="開啟預覽", variable=self._selection, value=0, command=self._select,
        )
        self._preview.grid(row=4, column=0, sticky="w", padx=22)
        ctk.CTkLabel(self._window, text="此設定只套用到上方快捷鍵。", anchor="w").grid(
            row=5, column=0, sticky="ew", padx=22, pady=(12, 0),
        )
        self._message = ctk.CTkLabel(self._window, text="", wraplength=315, justify="left", anchor="w")
        self._message.grid(row=6, column=0, sticky="ew", padx=22, pady=(0, 14))
        for radio in (self._paste, self._preview):
            tk.Misc.configure(radio, takefocus=1)
            for key in ("<Return>", "<space>"):
                activate = lambda _event, choice=radio: self._invoke_radio(choice)
                tk.Misc.bind(radio, key, activate)
                radio.bind(key, activate)

    @staticmethod
    def _invoke_radio(radio: ctk.CTkRadioButton) -> str:
        radio.invoke()
        return "break"

    def show(self, state: ShortcutOutputSettingsState) -> None:
        self.apply(state)
        self._window.deiconify()
        self._lifecycle.focus(self._paste if state.paste_selection else self._preview)

    def apply(self, state: ShortcutOutputSettingsState) -> None:
        self._state = state
        self._selection.set(int(state.paste_selection))
        for radio in (self._paste, self._preview):
            radio.configure(state="disabled" if state.pending else "normal")
        self._message.configure(text="儲存中…" if state.pending else state.message)

    def _select(self) -> None:
        enabled = bool(self._selection.get())
        if self._state.pending or enabled == self._state.paste_selection:
            self._selection.set(int(self._state.paste_selection))
            return
        self.apply(replace(self._state, pending=True))
        self._command_sink(SetEnglishDirectPaste(enabled, uuid.uuid4().hex))

    def _request_close(self, _event=None) -> str:
        self._command_sink(CloseShortcutOutputSettings())
        return "break"

    def _focus(self, _event=None) -> None:
        self._command_sink(ControlSurfaceActivated(_SURFACE))

    def _focus_out(self, _event=None) -> None:
        self._lifecycle.schedule(0, self._release_if_outside)

    def _release_if_outside(self) -> None:
        focused = self._window.focus_get()
        if focused is None or focused.winfo_toplevel() is not self._window:
            self._command_sink(ControlSurfaceReleased(_SURFACE))

    def is_open(self) -> bool:
        return owned_window_is_open(self._window)

    def close(self) -> None:
        self._window.withdraw()

    def destroy(self) -> None:
        self._lifecycle.close()
