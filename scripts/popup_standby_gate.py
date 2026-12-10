"""Summarize content-free result Popup traces from one application run."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sys
from typing import Iterable

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ClipAI.support.statistics import percentile


_SHOWN = re.compile(
    r"Popup shown workflow_id=\S+ status=\S+ build_ms=(\d+) "
    r"standby=(hit|building|miss|ineligible|invalidated|disabled) bind_ms=(\d+) "
    r"standby_age_ms=(?:\d+|none) show_ms=(\d+)"
)
_REFILL = re.compile(r"Standby refill refill_ms=(\d+) max_step_ms=(\d+) refill_collision=([01])")


@dataclass(frozen=True)
class PopupTrace:
    build_ms: int
    outcome: str
    bind_ms: int
    show_ms: int


@dataclass(frozen=True)
class RefillTrace:
    refill_ms: int
    max_step_ms: int
    collision: bool


def summarize(lines: Iterable[str], since: datetime) -> dict[str, int | float | bool | str | None]:
    popups = []
    refills = []
    malformed = 0
    for line in lines:
        if "Popup shown " not in line and "Standby refill refill_ms=" not in line:
            continue
        try:
            timestamp = datetime.fromisoformat(line[:19])
        except ValueError:
            malformed += 1
            continue
        if timestamp < since:
            continue
        shown = _SHOWN.search(line)
        refill = _REFILL.search(line)
        if shown:
            build, outcome, bind, show = shown.groups()
            if outcome != "disabled":
                popups.append(PopupTrace(int(build), outcome, int(bind), int(show)))
        elif refill:
            total, step, collision = map(int, refill.groups())
            refills.append(RefillTrace(total, step, bool(collision)))
        else:
            malformed += 1

    outcomes = Counter(popup.outcome for popup in popups)
    hits = [popup for popup in popups if popup.outcome == "hit"]
    cold = [popup for popup in popups if popup.outcome != "hit"]
    hit_rate = len(hits) / len(popups) if popups else 0.0
    collisions = sum(refill.collision for refill in refills)
    collision_rate = collisions / len(refills) if refills else 0.0
    first_step = refills[0].max_step_ms if refills else None
    max_step = max((refill.max_step_ms for refill in refills[1:]), default=None)

    def p95(values):
        return round(percentile(values, 0.95), 3) if values else None

    warm_bind = p95([popup.bind_ms for popup in hits])
    warm_show = p95([popup.show_ms for popup in hits])
    passed = (
        malformed == 0 and len(popups) >= 20 and hit_rate >= 0.90
        and warm_bind is not None and warm_bind <= 60
        and warm_show is not None and warm_show <= 60
        and max_step is not None and max_step <= 50 and collision_rate <= 0.05
    )
    return {
        "popups": len(popups), "hit": len(hits), "hit_rate": hit_rate,
        "building": outcomes["building"], "miss": outcomes["miss"],
        "ineligible": outcomes["ineligible"], "invalidated": outcomes["invalidated"],
        "hit_bind_p95_ms": warm_bind, "hit_show_p95_ms": warm_show,
        "cold_build_p95_ms": p95([popup.build_ms for popup in cold]),
        "refills": len(refills), "first_refill_max_step_ms": first_step, "max_step_ms": max_step,
        "refill_p95_ms": p95([refill.refill_ms for refill in refills]),
        "collisions": collisions, "collision_rate": collision_rate, "malformed": malformed,
        "review_required": (len(popups) >= 20 and hit_rate < 0.70) or collision_rate > 0.05,
        "passed": passed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=Path("logs/clipai.log"))
    parser.add_argument("--since", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    if args.since.tzinfo is not None:
        parser.error("--since must use the application's local wall clock")
    if not args.log.is_file():
        print(json.dumps({"popups": 0, "passed": False}))
        return 2
    with args.log.open(encoding="utf-8", errors="replace") as handle:
        summary = summarize(handle, args.since)
    print(json.dumps(summary))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
