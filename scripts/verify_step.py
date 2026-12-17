"""Run staged verification and persist only content-free results."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    "S1": ("tests/platform/test_selection_uia.py", "tests/platform/test_speech_output.py",
           "tests/platform/test_managed_update_fs.py", "tests/platform/test_window_focus.py",
           "tests/platform/test_external_window.py"),
    "S2": ("tests/core", "tests/ui/test_result_dialog.py", "tests/ui/test_input_recovery.py"),
    "S3": ("tests/services",),
    "S4": ("tests/app",),
    "S5": ("tests/ui", "tests/scripts"),
    "S6": ("tests/ui", "tests/scripts"),
}


def run_suite(*args: str) -> tuple[dict[str, int | float], str]:
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--color=no", "--capture=sys", "--tb=short",
         "-p", "no:cacheprovider", "--basetemp", f".clipai-test-artifacts/verify-{uuid4().hex[:8]}", *args],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    output = result.stdout + result.stderr
    summary = next((line for line in reversed(output.splitlines()) if re.search(r"\bin \d+\.\d+s\b", line)), "")
    counts = {"exit": result.returncode, "seconds": round(time.monotonic() - started, 3)}
    for key, label in (("pass", "passed"), ("fail", "failed"), ("skip", "skipped"), ("errors", "errors?")):
        match = re.search(rf"(\d+) {label}\b", summary)
        counts[key] = int(match[1]) if match else 0
    return counts, output


def verify_suite(args: tuple[str, ...], flaky: set[str]) -> tuple[dict[str, int | float], bool]:
    counts, output = run_suite(*args)
    failures = re.findall(r"^FAILED (tests/[^\r\n]+?)(?: - ([^\r\n]*))?$", output.replace("\\", "/"), re.MULTILINE)
    recovered = 0
    for nodeid, message in failures:
        if ".tcl" in message or nodeid.startswith("tests/platform/test_selection_uia.py::"):
            rerun, _ = run_suite(nodeid)
            flaky.add(nodeid)
            if rerun["exit"] == 0 and rerun["pass"] == 1:
                recovered += 1
                continue
        print(f"FAILED {nodeid}", flush=True)
    counts["fail"] -= recovered
    counts["pass"] += recovered
    ok = counts["exit"] == 0 or (
        counts["exit"] == 1 and recovered > 0 and counts["fail"] == counts["errors"] == 0
    )
    return counts, ok


def run_measurement(script: str, args: tuple[str, ...], keys: tuple[str, ...]) -> tuple[dict, bool]:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *args], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        metrics = json.loads(result.stdout.splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        metrics = {}
    numeric = {key: metrics[key] for key in keys if isinstance(metrics.get(key), (int, float, bool))}
    return numeric, result.returncode == 0 and metrics.get("passed") is True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--step", choices=TARGETS, required=True)
    parser.add_argument("--since", help="Local application restart timestamp for the S6 device gate")
    parser.add_argument("--log", type=Path, default=ROOT / "logs/clipai.log")
    args = parser.parse_args()
    path = ROOT / "artifacts/verify_steps.jsonl"
    path.parent.mkdir(exist_ok=True)
    previous = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
    row = {"ts": datetime.now(timezone.utc).isoformat(), "git": sha, "step": args.step}
    flaky: set[str] = set()
    suites = {"arch": ("tests/architecture",), "targeted": TARGETS[args.step], "unit": ("tests",)}
    ok = True
    for label, targets in suites.items():
        row[label], passed = verify_suite(targets, flaky)
        prior = next((item[label] for item in reversed(previous) if item["ok"] and (
            label != "targeted" or item["step"] == args.step
        )), None)
        ok &= passed and (prior is None or row[label]["pass"] >= prior["pass"])
        print(json.dumps({label: row[label]}), flush=True)
    if args.step in {"S5", "S6"}:
        row["integration"], passed = verify_suite(
            ("tests/ui/test_result_popup_standby_integration.py", "tests/ui/test_result_dialog.py",
             "tests/ui/test_input_recovery.py", "-m", "integration"), flaky,
        )
        ok &= passed and row["integration"]["skip"] == 0
        leak_metrics, leak_passed = run_measurement(
            "popup_construction_benchmark.py", ("--leak-cycles", "50"),
            ("retained_surfaces", "named_fonts_delta", "remaining_toplevels"),
        )
        row.update(leak_metrics)
        ok &= leak_passed
        print(json.dumps({"integration": row["integration"], **leak_metrics}), flush=True)
    if args.step == "S6":
        benchmark, measured = run_measurement(
            "popup_construction_benchmark.py", ("--iterations", "15", "--warmup", "2"),
            ("cold_p95_ms", "prelaid_p50_ms", "prelaid_p95_ms", "candidate_mem_mb",
             "candidate_private_bytes_peak", "candidate_gdi_delta_peak", "candidate_user_delta_peak"),
        )
        row.update(benchmark)
        since = args.since or datetime.now().isoformat(timespec="seconds")
        device, passed = run_measurement(
            "popup_standby_gate.py", ("--since", since, "--log", str(args.log)),
            ("popups", "hit_rate", "collision_rate", "max_step_ms", "first_refill_max_step_ms", "review_required"),
        )
        row.update(device)
        ok &= measured and passed and args.since is not None
        prior_device = next((item for item in reversed(previous) if item["ok"] and item["step"] == "S6"), None)
        if prior_device is not None:
            for key in ("prelaid_p95_ms", "candidate_mem_mb", "collision_rate", "max_step_ms"):
                ok &= key in row and row[key] <= prior_device[key]
            ok &= "hit_rate" in row and row["hit_rate"] >= prior_device["hit_rate"]
        print(json.dumps({**benchmark, **device}), flush=True)
    row["env_flaky"] = sorted(flaky)
    row["ok"] = ok
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")
    print(json.dumps(row))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
