"""Verify Tk-thread cyclic GC and append content-free results to JSONL."""

import argparse
import json
from math import ceil
from pathlib import Path
import re
import subprocess
import sys
import time

from run_unit_tests import prepare_test_environment, pytest_command


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "logs" / "verify_ui_thread_gc.jsonl"
PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|skipped|deselected|error(?:s)?)\b")
UNIT_TEST = "tests/ui/test_ui_thread_gc.py"
PROBE = r'''
import gc
import json
import sys
import threading
import time
import tkinter.font as tkfont

from ClipAI.ui import result_dialog
from ClipAI.ui.ui_thread_gc import UiThreadGarbageCollector


use_fix = sys.argv[1] == "fix"
initially_enabled = sys.argv[2] == "1"
lock = threading.Lock()
ready = threading.Event()
worker_has_lock = threading.Event()
pauses = []
worker_finalizations = 0
ui_finalizations = 0
ui_thread = threading.current_thread()


class ProbeFont(tkfont.Font):
    def __del__(self):
        global worker_finalizations, ui_finalizations
        if threading.current_thread() is ui_thread:
            ui_finalizations += 1
        else:
            worker_finalizations += 1
            if worker_finalizations == 1:
                # The parent can identify this timeout even if Tcl never returns.
                print("1", flush=True)
        super().__del__()


class Holder:
    def __init__(self):
        self.cycle = self
        self.font = ProbeFont(family="Arial", size=9)


class MeasuredCollector(UiThreadGarbageCollector):
    def install(self):
        if use_fix:
            super().install()

    def collect_if_due(self):
        if use_fix:
            assert threading.current_thread() is ui_thread
            assert not gc.isenabled()
            started = time.perf_counter()
            super().collect_if_due()
            pauses.append((time.perf_counter() - started) * 1000)

    def uninstall(self):
        if use_fix:
            super().uninstall()


def allocate_on_worker():
    ready.wait()
    with lock:
        worker_has_lock.set()
        gc.set_threshold(50, 5, 5)
        # Retain tracked containers until after the critical section.
        allocations = [[] for _ in range(2000)]
    allocations.clear()


def command_pump():
    global ticks
    ticks += 1
    if ticks > 30:
        presenter.stop()
        return
    for _ in range(20):
        Holder()
    if ticks == 1:
        ready.set()
        if not worker_has_lock.wait(5):
            presenter.stop()
            return
    # Simulate the UI thread reading a workflow snapshot.
    with lock:
        pass


result_dialog.UiThreadGarbageCollector = MeasuredCollector
gc.set_threshold(100_000, 5, 5)
presenter = result_dialog.ResultDialogPresenter()
gc.collect()
if initially_enabled:
    gc.enable()
else:
    gc.disable()
ticks = 0
worker = threading.Thread(target=allocate_on_worker, daemon=True)
worker.start()
presenter.run(command_pump)
worker.join(1)

restored = gc.isenabled() == initially_enabled
valid = ticks == 31 and not worker.is_alive() and restored
if use_fix:
    valid = valid and len(pauses) == 30 and ui_finalizations > 0 and worker_finalizations == 0
print(json.dumps({
    "valid": valid,
    "paused_ms": pauses,
    "restored": restored,
    "worker_finalizations": worker_finalizations,
}))
sys.exit(0 if valid else 1)
'''


def run_pytest(*args: str) -> dict:
    environment = prepare_test_environment(ROOT)
    started = time.perf_counter()
    result = subprocess.run(
        pytest_command(environment, ("-q", "--color=no", *args)),
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    counts = dict.fromkeys(("passed", "failed", "skipped", "deselected", "errors"), 0)
    lines = result.stdout.strip().splitlines()
    if lines:
        for count, name in PYTEST_COUNTS.findall(lines[-1]):
            counts["errors" if name == "error" else name] = int(count)
    return {
        **counts,
        "exit": result.returncode,
        "seconds": round(time.perf_counter() - started, 3),
    }


def percentile(samples: list[float], fraction: float) -> float:
    ordered = sorted(samples)
    return ordered[ceil(len(ordered) * fraction) - 1]


def probe(use_fix: bool, runs: int) -> dict:
    exit_codes: list[int] = []
    pause_samples: list[float] = []
    run_p99: list[float] = []
    ok = timeouts = worker_timeouts = restored = worker_finalizations = 0
    for index in range(runs):
        initially_enabled = not use_fix or index % 2 == 0
        try:
            result = subprocess.run(
                [sys.executable, "-c", PROBE, "fix" if use_fix else "nofix", str(int(initially_enabled))],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired as error:
            timeouts += 1
            output = error.output
            if isinstance(output, bytes):
                output = output.decode("ascii", errors="ignore")
            if "1" in (output or "").splitlines():
                worker_timeouts += 1
            continue
        exit_codes.append(result.returncode)
        if result.returncode != 0:
            continue
        observation = json.loads(result.stdout.splitlines()[-1])
        ok += 1
        restored += observation["restored"]
        worker_finalizations += observation["worker_finalizations"]
        samples = observation["paused_ms"]
        if samples:
            pause_samples.extend(samples)
            run_p99.append(percentile(samples, .99))
    return {
        "runs": runs,
        "ok": ok,
        "timeouts": timeouts,
        "worker_finalizer_timeouts": worker_timeouts,
        "exit_codes": exit_codes,
        "restored": restored,
        "worker_finalizations": worker_finalizations,
        "pause_samples": len(pause_samples),
        "pause_p50_ms": percentile(pause_samples, .50) if pause_samples else None,
        "pause_p95_ms": percentile(pause_samples, .95) if pause_samples else None,
        "pause_p99_ms": percentile(pause_samples, .99) if pause_samples else None,
        "pause_p99_ms_max": max(run_p99, default=None),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", nargs="?", choices=("unit", "targeted", "probe", "full"), default="full")
    parser.add_argument(
        "--baseline-skipped",
        type=int,
        default=1,
        help="Skipped count measured on the unchanged checkout in the same test environment.",
    )
    args = parser.parse_args()
    if args.baseline_skipped < 0:
        parser.error("--baseline-skipped must be nonnegative")

    unit = run_pytest(UNIT_TEST)
    record = {
        "ts": time.time(),
        "unit": args.step == "unit",
        "targeted": args.step == "targeted",
        "probe": args.step in ("probe", "full"),
        "full": args.step == "full",
        "unit_tests": unit,
        "pass": unit["exit"] == 0,
    }
    if args.step == "targeted":
        targeted = run_pytest("tests/ui/test_result_dialog.py", "tests/architecture/")
        record["targeted_tests"] = targeted
        record["pass"] = record["pass"] and targeted["exit"] == 0
    if args.step in ("probe", "full"):
        record["probe_nofix"] = probe(False, 3)
        fixed = probe(True, 20)
        record["probe_fix"] = fixed
        worst_p99 = fixed["pause_p99_ms_max"]
        record["pass"] = record["pass"] and fixed["ok"] == 20 and worst_p99 is not None and worst_p99 <= 25
    if args.step == "full":
        regression = run_pytest()
        record["regression"] = regression
        record["baseline_skipped"] = args.baseline_skipped
        record["pass"] = (
            record["pass"] and regression["exit"] == 0
            and regression["skipped"] == args.baseline_skipped and regression["deselected"] == 76
        )
    line = json.dumps(record)
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("a", encoding="utf-8") as output:
        output.write(line + "\n")
    print(line)
    return 0 if record["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
