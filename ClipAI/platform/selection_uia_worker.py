"""Private, content-in-memory UIA worker. Never logs selection text."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
import sys
import time
from io import TextIOWrapper
from typing import cast

from ClipAI.core.models import ExternalWindowRef, SelectionCaptureOutcome, SelectionSource
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.platform.sensitive_control import is_sensitive_control_label
from ClipAI.platform.selection_copy_profiles import (
    AccessibleControlIdentity,
    FocusRepairPlan,
    selection_source_policy,
)


@dataclass(frozen=True)
class NativeSelectionResult:
    outcome: SelectionCaptureOutcome
    worker_reusable: bool = True


def _unknown(reason: str, *, detected: bool = False, reusable: bool = True) -> NativeSelectionResult:
    return NativeSelectionResult(
        SelectionCaptureOutcome(reason=reason, strategy="uia", selection_detected=detected),
        reusable,
    )


def _ancestry(focused, walker, expected_hwnd: int):
    path = []
    element = focused
    for _ in range(32):
        if element is None:
            return None
        path.append(element)
        if int(element.Current.NativeWindowHandle) == expected_hwnd:
            return path
        element = walker.GetParent(element)
    return None


def _identity(path) -> tuple[AccessibleControlIdentity, ...]:
    return tuple(
        AccessibleControlIdentity(str(node.Current.ClassName), str(node.Current.FrameworkId))
        for node in path
    )


def _process_identity(process_id: int) -> tuple[str, str]:
    from System.Diagnostics import Process

    process = Process.GetProcessById(process_id)
    try:
        return str(process.ProcessName), str(process.MainModule.FileName)
    finally:
        process.Dispose()


def _find_repair_target(root, walker, target_identity: AccessibleControlIdentity):
    first_child = getattr(walker, "GetFirstChild", None)
    next_sibling = getattr(walker, "GetNextSibling", None)
    if not callable(first_child) or not callable(next_sibling):
        return None
    pending = [first_child(root)]
    visited = 0
    while pending and visited < 128:
        element = pending.pop()
        if element is None:
            continue
        visited += 1
        if AccessibleControlIdentity(
            str(element.Current.ClassName), str(element.Current.FrameworkId)
        ) == target_identity:
            return element
        sibling = next_sibling(element)
        child = first_child(element)
        if sibling is not None:
            pending.append(sibling)
        if child is not None:
            pending.append(child)
    return None


def _execute_focus_repair(api, walker, root, expected_hwnd: int, plan: FocusRepairPlan):
    repair_target = _find_repair_target(root, walker, plan.target)
    if repair_target is None:
        return None
    first_child = getattr(walker, "GetFirstChild", None)
    target = (
        first_child(repair_target)
        if plan.focus_first_child and callable(first_child)
        else None
    )
    target = target or repair_target
    try:
        target.SetFocus()
    except Exception:
        return None
    deadline = time.monotonic() + 0.15
    while time.monotonic() < deadline:
        focused = api.FocusedElement
        path = _ancestry(focused, walker, expected_hwnd) if focused is not None else None
        if path is not None and plan.target in _identity(path):
            return focused, path
        time.sleep(0.01)
    return None


def _preload_uia() -> None:
    """Load CLR/UIA without consulting focus or binding an external source."""
    import clr
    for assembly in ("UIAutomationClient", "UIAutomationTypes"):
        clr.AddReference(f"{assembly}, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
    from System.Windows.Automation import AutomationElement, TextPattern, TreeWalker
    from System.Windows.Automation.Text import TextPatternRangeEndpoint


def _warm_uia_session() -> None:
    from System.Diagnostics import Process
    from System.Windows.Automation import AutomationElement, TextPattern, TreeWalker

    root = AutomationElement.RootElement
    _ = root.Current.ClassName
    TreeWalker.RawViewWalker.GetFirstChild(root)
    _ = TextPattern.Pattern
    process = Process.GetCurrentProcess()
    try:
        _ = process.ProcessName, process.MainModule
    finally:
        process.Dispose()


def _prepare_uia_session() -> bool:
    try:
        _preload_uia()
    except Exception:
        return False
    try:
        _warm_uia_session()
    except Exception:
        # Readiness reports CLR preload, independent of the optional session warmup.
        pass
    return True


def read_selection(source: SelectionSource) -> NativeSelectionResult:
    if capture_windows_source(source.window) != source:
        return _unknown("source_changed")
    try:
        _preload_uia()
        from System.Windows.Automation import AutomationElement, TextPattern, TreeWalker
        from System.Windows.Automation.Text import TextPatternRangeEndpoint

        focused = AutomationElement.FocusedElement
        if focused is None or focused.Current.IsPassword:
            return _unknown("uia_protected_or_unavailable")
        # Require the focused element's ancestry to contain this exact top-level HWND.
        expected_hwnd = int(source.window.window_token.removeprefix("hwnd:"), 16)
        walker = TreeWalker.RawViewWalker
        path = _ancestry(focused, walker, expected_hwnd)
        if path is None:
            return _unknown("uia_source_mismatch")

        if any(
            node.Current.IsPassword
            or is_sensitive_control_label(str(getattr(node.Current, "Name", "")))
            or is_sensitive_control_label(str(getattr(node.Current, "AutomationId", "")))
            for node in path
        ):
            return _unknown("uia_protected_or_unavailable", reusable=False)

        focus_restored = False
        process_name = executable_path = ""
        try:
            process_name, executable_path = _process_identity(source.window.process_id)
        except Exception:
            pass
        ancestry = _identity(path)
        policy = selection_source_policy(process_name, executable_path, ancestry)
        if policy.focus_repair is not None:
            restored = _execute_focus_repair(
                api=AutomationElement,
                walker=walker,
                root=path[-1],
                expected_hwnd=expected_hwnd,
                plan=policy.focus_repair,
            )
            if restored is None:
                return _unknown("uia_focus_restore_failed", reusable=False)
            focused, path = restored
            focus_restored = True
            ancestry = _identity(path)
            policy = selection_source_policy(process_name, executable_path, ancestry)

        focus_id = tuple(focused.GetRuntimeId())

        outcome = _unknown("uia_unsupported")
        for element in path:
            if (element.Current.IsPassword
                    or is_sensitive_control_label(str(getattr(element.Current, "Name", "")))
                    or is_sensitive_control_label(str(getattr(element.Current, "AutomationId", "")))):
                return _unknown("uia_protected_or_unavailable")
            if not bool(element.GetCurrentPropertyValue(AutomationElement.IsTextPatternAvailableProperty)):
                continue
            pattern = element.GetCurrentPattern(TextPattern.Pattern)
            if str(pattern.SupportedTextSelection) == "None":
                continue
            ranges = pattern.GetSelection()
            if ranges is None or len(ranges) == 0:
                # No ranges is not the documented insertion-point evidence of no selection.
                outcome = _unknown("uia_no_ranges")
                break
            original_ranges = [r.Clone() for r in ranges]
            selected = [r for r in ranges if r.CompareEndpoints(
                TextPatternRangeEndpoint.Start, r, TextPatternRangeEndpoint.End,
            ) != 0]
            if not selected:
                outcome = NativeSelectionResult(SelectionCaptureOutcome(status="none", reason="uia_caret_only", strategy="uia"))
                break
            try:
                # UIA RichEdit uses CR paragraph separators; preserve logical lines
                # as LF without trimming indentation or trailing selected whitespace.
                parts = [str(r.GetText(-1)).replace("\r\n", "\n").replace("\r", "\n") for r in selected]
            except Exception:
                outcome = _unknown("uia_text_failed", detected=True, reusable=False)
                break
            if any(not part for part in parts):
                outcome = _unknown("uia_selected_text_unavailable", detected=True)
            else:
                outcome = NativeSelectionResult(SelectionCaptureOutcome(
                    "\n".join(parts), "selected", strategy="uia", selection_detected=True,
                ))
            break
        if outcome.outcome.reason == "uia_unsupported":
            if policy.copy_selection_only:
                outcome = NativeSelectionResult(SelectionCaptureOutcome(
                    reason="selection_only_copy_available", strategy="uia",
                    copy_selection_only=True,
                ))
        # An HWND may stay constant while focus moves between virtual controls.
        current = AutomationElement.FocusedElement
        if current is None or tuple(current.GetRuntimeId()) != focus_id:
            return _unknown("uia_focus_changed")
        if outcome.outcome.status in {"selected", "none"}:
            final_ranges = pattern.GetSelection()
            if final_ranges is None or len(final_ranges) != len(original_ranges) or not all(
                before.Compare(after) for before, after in zip(original_ranges, final_ranges)
            ):
                return _unknown("uia_selection_changed")
        current_source = capture_windows_source(source.window)
        if (
            current_source is None
            or current_source.window.window_token != source.window.window_token
            or current_source.window.process_id != source.window.process_id
            or (not focus_restored and current_source != source)
        ):
            return _unknown("source_changed")
        return replace(outcome, outcome=replace(outcome.outcome, focus_restored=focus_restored))
    except Exception:
        return _unknown("uia_provider_failed", reusable=False)


def read_replacement(source: SelectionSource) -> NativeSelectionResult:
    """Bind a writable single-line Edit to one stable selection, without repairing focus."""
    if capture_windows_source(source.window) != source:
        return _unknown("source_changed")
    try:
        _preload_uia()
        from System.Windows.Automation import AutomationElement, ControlType, TextPattern, TreeWalker, ValuePattern
        from System.Windows.Automation.Text import TextPatternRangeEndpoint as Endpoint

        focused = AutomationElement.FocusedElement
        current = focused.Current
        if (current.ProcessId != source.window.process_id or not current.HasKeyboardFocus
                or not current.IsEnabled or current.ControlType != ControlType.Edit):
            return _unknown("uia_protected_or_unavailable")
        path = _ancestry(focused, TreeWalker.RawViewWalker, int(source.window.window_token[5:], 16))
        if not path or any(
            node.Current.IsPassword or is_sensitive_control_label(str(node.Current.Name))
            or is_sensitive_control_label(str(node.Current.AutomationId)) for node in path
        ):
            return _unknown("uia_protected_or_unavailable")
        pattern = focused.GetCurrentPattern(TextPattern.Pattern)
        ranges = pattern.GetSelection()
        if ranges is None or len(ranges) != 1:
            return _unknown("uia_no_ranges")
        selection = ranges[0].Clone()
        writable = selection.GetAttributeValue(TextPattern.IsReadOnlyAttribute)
        if writable is not False:
            if not focused.GetCurrentPropertyValue(AutomationElement.IsValuePatternAvailableProperty):
                return _unknown("uia_protected_or_unavailable")
            if focused.GetCurrentPattern(ValuePattern.Pattern).Current.IsReadOnly is not False:
                return _unknown("uia_protected_or_unavailable")
            # Explicit read-only or a mixed range always overrides the fallback.
            if writable is not AutomationElement.NotSupported and not writable.Equals(AutomationElement.NotSupported):
                return _unknown("uia_protected_or_unavailable")
        document = pattern.DocumentRange
        if (selection.CompareEndpoints(Endpoint.Start, document, Endpoint.Start) < 0
                or selection.CompareEndpoints(Endpoint.End, document, Endpoint.End) > 0):
            return _unknown("uia_source_mismatch")
        prefix = document.Clone()
        prefix.MoveEndpointByRange(Endpoint.End, selection, Endpoint.Start)
        limit = 4097
        whole = str(document.GetText(limit))
        leading = str(prefix.GetText(limit))
        text = str(selection.GetText(limit))
        if not replacement_snapshot_valid(whole, leading, text):
            return _unknown("uia_unsupported")
        identity = tuple(focused.GetRuntimeId())
        latest = pattern.GetSelection()
        if (not identity or latest is None or len(latest) != 1 or not selection.Compare(latest[0])
                or str(latest[0].GetText(limit)) != text
                or str(pattern.DocumentRange.GetText(limit)) != whole
                or tuple(AutomationElement.FocusedElement.GetRuntimeId()) != identity
                or capture_windows_source(source.window) != source):
            return _unknown("uia_selection_changed")
        return NativeSelectionResult(SelectionCaptureOutcome(
            text, "selected", strategy="uia", selection_detected=True,
            replacement_identity=repr(identity),
            replacement_offset=len(leading.encode("utf-16-le")) // 2,
            replacement_digest=hashlib.sha256(whole.encode("utf-16-le")).hexdigest(),
        ))
    except Exception:
        return _unknown("uia_provider_failed", reusable=False)


def replacement_snapshot_valid(document: str, prefix: str, selected: str) -> bool:
    return (
        0 < len(document) <= 4096 and bool(selected.strip())
        and document.isprintable() and document.startswith(prefix + selected)
    )


def main() -> None:
    cast(TextIOWrapper, sys.stdin).reconfigure(encoding="utf-8")
    cast(TextIOWrapper, sys.stdout).reconfigure(encoding="utf-8")
    ready = _prepare_uia_session()
    for line in sys.stdin:
        try:
            payload = json.loads(line)
            if payload == {"warmup": True}:
                if not ready:
                    ready = _prepare_uia_session()
                sys.stdout.write(json.dumps({"uia_ready": ready}) + "\n")
                sys.stdout.flush()
                continue
            source = SelectionSource(
                ExternalWindowRef(payload["window_token"], payload["process_id"], payload["observation_sequence"]),
                payload["focus_token"],
            )
            outcome = read_replacement(source) if payload.get("replacement") is True else read_selection(source)
        except Exception:
            outcome = _unknown("uia_invalid_request", reusable=False)
        sys.stdout.write(json.dumps(worker_response(outcome), ensure_ascii=True) + "\n")
        sys.stdout.flush()


def worker_response(result: NativeSelectionResult) -> dict[str, object]:
    """Native evidence owns reuse admission; diagnostics never drive transport."""
    return {**asdict(result.outcome), "worker_reusable": result.worker_reusable}


if __name__ == "__main__":
    main()
