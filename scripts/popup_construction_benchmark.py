"""Measure production result Popup construction and resource retention on Windows."""
from __future__ import annotations

import argparse
import _tkinter
import ctypes
from dataclasses import asdict, dataclass, replace
import gc
import json
from pathlib import Path
from statistics import median
import sys
import time
import tkinter as tk
from tkinter import font
import weakref

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ClipAI.core.ports import RuntimeActivity
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.platform.display import WindowsDisplayMetricsReader
from ClipAI.platform.native_window import WindowsNativeWindowSurface
from ClipAI.support.statistics import percentile
from ClipAI.ui.result_dialog import ResultDialogPresenter
from scripts.popup_first_frame_benchmark import _dwm_flush


class _QuietRuntime:
    def current(self) -> RuntimeActivity:
        return RuntimeActivity(0, 0, 0, False)


def make_presenter(*, standby: bool) -> ResultDialogPresenter:
    native = WindowsNativeWindowSurface()
    native.set_process_taskbar_identity("ClipAI.PopupBenchmark")
    return ResultDialogPresenter(
        native_window_surface=native, runtime_activity=_QuietRuntime(), result_popup_standby=standby,
        display_metrics=WindowsDisplayMetricsReader(),
    )


def fixture_snapshot(workflow_id: str) -> SessionSnapshot:
    return SessionSnapshot(
        workflow_id, 1, SessionStatus.COMPLETED, "benchmark", "ClipAI", "benchmark",
        content="Synthetic result for first-frame measurement.", available_actions=("copy",),
    )


def _close(presenter: ResultDialogPresenter, snapshot: SessionSnapshot) -> None:
    presenter._apply(replace(snapshot, revision=2, status=SessionStatus.CLOSED))
    presenter._root.update_idletasks()


def measure_retention(cycles: int) -> dict[str, int]:
    presenter = make_presenter(standby=False)
    root = presenter._root
    surfaces = []
    try:
        warmup = fixture_snapshot("retention-warmup")
        presenter._apply(warmup)
        _close(presenter, warmup)
        gc.collect()
        baseline_fonts = set(font.names(root))
        for iteration in range(cycles):
            snapshot = fixture_snapshot(f"retention-{iteration}")
            presenter._apply(snapshot)
            surfaces.append(weakref.ref(presenter._views[snapshot.session_id].surface))
            _close(presenter, snapshot)
        gc.collect()
        return {
            "cycles": cycles,
            "retained_surfaces": sum(reference() is not None for reference in surfaces),
            "named_fonts_delta": len(set(font.names(root)) - baseline_fonts),
            "remaining_toplevels": sum(isinstance(widget, tk.Toplevel) for widget in root.winfo_children()),
        }
    finally:
        presenter.stop()
        presenter._destroy_root()


@dataclass(frozen=True)
class _Resources:
    private_bytes: int
    gdi: int
    user: int


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32),
        *((field, ctypes.c_size_t) for field in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            "PrivateUsage",
        )),
    ]


def _resources() -> _Resources:
    get_process = ctypes.WinDLL("kernel32", use_last_error=True).GetCurrentProcess
    get_process.argtypes = []
    get_process.restype = ctypes.c_void_p
    get_memory = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    get_memory.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemoryCounters), ctypes.c_uint32]
    get_memory.restype = ctypes.c_int
    get_gui = ctypes.WinDLL("user32", use_last_error=True).GetGuiResources
    get_gui.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    get_gui.restype = ctypes.c_uint32
    process = get_process()
    info = _ProcessMemoryCounters()
    info.cb = ctypes.sizeof(info)
    if not get_memory(process, ctypes.byref(info), info.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return _Resources(info.PrivateUsage, get_gui(process, 0), get_gui(process, 1))


def _refill(presenter: ResultDialogPresenter) -> None:
    # There is no app mainloop in the benchmark. Preserve the production quiet
    # period and give Tk the normal idle opportunity between refill ticks.
    owner = presenter._standby
    assert owner is not None
    time.sleep(1.025)
    for _ in range(9):
        owner.tick()
        presenter._root.update()


def _await_result_frame(window: tk.Misc, content_area: tk.Misc) -> None:
    deadline = time.monotonic() + 1.0
    events = _tkinter.WINDOW_EVENTS | _tkinter.IDLE_EVENTS | _tkinter.DONT_WAIT
    window.update_idletasks()
    while not content_area.winfo_viewable() or content_area.winfo_height() <= 1:
        if time.monotonic() >= deadline:
            raise RuntimeError("benchmark result area was not laid out in the first frame")
        if not window.tk.dooneevent(events):
            time.sleep(0.001)
    _dwm_flush()


def measure_construction(iterations: int, warmup: int) -> dict:
    presenter = make_presenter(standby=True)
    timings: dict[str, list[float]] = {"cold": [], "prelaid": []}
    memory_deltas: list[_Resources] = []
    try:
        for index in range(warmup + iterations):
            order = ("cold", "prelaid") if index % 2 == 0 else ("prelaid", "cold")
            for variant in order:
                if variant == "prelaid":
                    gc.collect()
                    without_candidate = _resources()
                    _refill(presenter)
                    gc.collect()
                    with_candidate = _resources()
                snapshot = fixture_snapshot(f"construction-{index}-{variant}")
                started = time.perf_counter()
                presenter._apply(snapshot)
                view = presenter._views[snapshot.session_id]
                _await_result_frame(view.dialog.root, view.surface.content_text)
                elapsed = (time.perf_counter() - started) * 1000
                if variant == "prelaid" and view.standby_outcome != "hit":
                    raise RuntimeError("benchmark prelaid Popup missed its candidate")
                if index >= warmup:
                    timings[variant].append(elapsed)
                    if variant == "prelaid":
                        memory_deltas.append(_Resources(
                            with_candidate.private_bytes - without_candidate.private_bytes,
                            with_candidate.gdi - without_candidate.gdi,
                            with_candidate.user - without_candidate.user,
                        ))
                _close(presenter, snapshot)
                del view
    finally:
        presenter.stop()
        presenter._destroy_root()

    frame_times = {
        variant: {"p50_ms": round(median(values), 3), "p95_ms": round(percentile(values, .95), 3)}
        for variant, values in timings.items()
    }
    peak_memory = max(max(0, delta.private_bytes) for delta in memory_deltas)
    return {
        "iterations": iterations,
        "warmup": warmup,
        **frame_times,
        "cold_p95_ms": frame_times["cold"]["p95_ms"],
        "prelaid_p50_ms": frame_times["prelaid"]["p50_ms"],
        "prelaid_p95_ms": frame_times["prelaid"]["p95_ms"],
        "candidate_mem_mb": round(peak_memory / (1024 * 1024), 3),
        "candidate_private_bytes_peak": peak_memory,
        "candidate_gdi_delta_peak": max(delta.gdi for delta in memory_deltas),
        "candidate_user_delta_peak": max(delta.user for delta in memory_deltas),
        "candidate_resource_deltas": [asdict(delta) for delta in memory_deltas],
        "passed": frame_times["prelaid"]["p95_ms"] <= 60 and peak_memory <= 30 * 1024 * 1024,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=15)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--leak-cycles", type=int)
    args = parser.parse_args()
    if args.iterations < 1 or args.warmup < 0 or (args.leak_cycles is not None and args.leak_cycles < 1):
        parser.error("iteration counts must be positive and warmup must be nonnegative")
    if args.leak_cycles is not None:
        record = measure_retention(args.leak_cycles)
        record["passed"] = not any(record[key] for key in ("retained_surfaces", "named_fonts_delta", "remaining_toplevels"))
    else:
        record = measure_construction(args.iterations, args.warmup)
    print(json.dumps(record))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
