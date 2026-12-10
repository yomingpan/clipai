from __future__ import annotations

import tkinter as tk
from typing import Callable


def owned_window_is_open(window: tk.Misc | None) -> bool:
    if window is None:
        return False
    try:
        return bool(window.winfo_exists() and window.winfo_viewable())
    except tk.TclError:
        return True


def cancel_widget_timers(window: tk.Misc) -> None:
    """Cancel Tcl timers registered by widgets in a subtree before destroying it."""
    try:
        widgets = [window]
        commands: set[str] = set()
        while widgets:
            widget = widgets.pop()
            commands.update(widget._tclCommands or ())
            widgets.extend(widget.winfo_children())
        for job in window.tk.splitlist(window.tk.call("after", "info")):
            command, _kind = window.tk.splitlist(window.tk.call("after", "info", job))
            if command in commands:
                window.tk.call("after", "cancel", job)
    except tk.TclError:
        pass


class DialogLifecycle:
    def __init__(
        self,
        root: tk.Misc,
        *,
        owns_mainloop: bool = True,
        window_activator: Callable[[tk.Misc], bool] | None = None,
    ) -> None:
        self._root = root
        self._owns_mainloop = owns_mainloop
        self._window_activator = window_activator
        self._scheduled_jobs: list[str] = []
        self._unsubscribers: list[Callable[[], None]] = []
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    def run_dialog(self) -> None:
        if not self._closed:
            self._root.mainloop()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel_scheduled()

        for unsubscribe in list(self._unsubscribers):
            unsubscribe()
        self._unsubscribers.clear()

        if self._owns_mainloop:
            try:
                self._root.quit()
            except tk.TclError:
                pass
        if isinstance(self._root, tk.Misc):
            cancel_widget_timers(self._root)
        try:
            self._root.destroy()
        except tk.TclError:
            pass

    def cancel_scheduled(self) -> None:
        for job_id in list(self._scheduled_jobs):
            try:
                self._root.after_cancel(job_id)
            except tk.TclError:
                pass
        self._scheduled_jobs.clear()

    def schedule(self, delay_ms: int, callback: Callable[[], None]) -> str:
        def run_once() -> None:
            if job_id in self._scheduled_jobs:
                self._scheduled_jobs.remove(job_id)
            if not self._closed:
                callback()

        job_id = self._root.after(delay_ms, run_once)
        self._scheduled_jobs.append(job_id)
        return job_id

    def cancel(self, job_id: str) -> None:
        if job_id in self._scheduled_jobs:
            self._scheduled_jobs.remove(job_id)
        try:
            self._root.after_cancel(job_id)
        except tk.TclError:
            pass

    def focus(self, widget: tk.Misc | None = None) -> bool:
        target = widget or self._root
        try:
            self._root.update_idletasks()
            self._root.lift()
            native_focus = (
                self._window_activator(self._root)
                if self._window_activator is not None
                else True
            )
            target.focus_force()
            focused = self._root.focus_get()
            return native_focus and focused is not None and (
                focused is target or focused.winfo_toplevel() is self._root
            )
        except (AttributeError, tk.TclError):
            return False
