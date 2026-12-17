from datetime import datetime

from scripts.popup_standby_gate import summarize


def test_gate_reads_refill_rows_with_maximum_step_and_first_refill_exception():
    lines = [
        "2026-12-08 10:00:01,050 INFO clipai.ui.result_view_standby Standby refill refill_ms=797 max_step_ms=187 refill_collision=0",
        "2026-12-08 10:00:03,100 INFO clipai.ui.result_view_standby Standby refill refill_ms=230 max_step_ms=46 refill_collision=1",
        "2026-12-08 10:00:04,010 INFO clipai.ui.result_dialog Popup shown workflow_id=wf status=created build_ms=0 standby=hit bind_ms=21 standby_age_ms=523 show_ms=22",
    ]
    summary = summarize(lines, datetime(2026, 12, 8, 10))
    assert summary["refills"] == 2
    assert summary["first_refill_max_step_ms"] == 187
    assert summary["max_step_ms"] == 46
    assert summary["collision_rate"] == 0.5
    assert summary["popups"] == 1
    assert summary["hit_bind_p95_ms"] == 21
    assert not summary["passed"]
