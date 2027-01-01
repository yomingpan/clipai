"""Opt-in, single synthetic draft trial for UIA-backed paste."""
import sys

from ClipAI.core.errors import PasteFailure
from ClipAI.core.models import DirectSelection
from ClipAI.platform.keyboard_state import MODIFIER_KEYS, windows_modifier_is_pressed
from ClipAI.platform.sensitive_control import is_sensitive_control_label
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.platform.selection_uia_worker import _preload_uia
from ClipAI.platform.window_focus import process_executable_name

_FIXTURE = "\u65e9\u5b89\u3002"


trial_diagnostics_enabled = False


_FIXTURES = frozenset({_FIXTURE, "早安"})


def fixture_shape(text: str) -> str:
    if text == _FIXTURE:
        return "exact"
    for suffix, code in (("\r\n", "crlf"), ("\r", "cr"), ("\n", "lf"), ("\u2029", "paragraph_mark")):
        if text == _FIXTURE + suffix:
            return code
    if text in {_FIXTURE[:-1] + ".", _FIXTURE[:-1] + "\uff0e"}:
        return "alternate_period"
    if text == _FIXTURE[:-1]:
        return "missing_period"
    return "other"


def matched_fixture(selection_text: str, document_text: str) -> str | None:
    if selection_text == document_text and selection_text in _FIXTURES:
        return selection_text
    return None


def trial_trace(code: str) -> None:
    """Emit fixed diagnostic codes only for attended trials."""
    if trial_diagnostics_enabled and sys.stderr is not None:
        print(f"[uia-paste-trial] {code}", file=sys.stderr, flush=True)


class UiaFixturePaste:
    def __init__(self, pid, keyboard):
        self.pid = pid
        self._keyboard = keyboard

    def capture(self, source):
        if source.window.process_id != self.pid or capture_windows_source(source.window) != source:
            trial_trace("source_pid_or_native_focus")
            return None
        _preload_uia()
        from System.Windows.Automation import AutomationElement, ControlType, TextPattern, TreeWalker
        from System.Windows.Automation.Text import TextPatternRangeEndpoint as Endpoint

        element = AutomationElement.FocusedElement
        current = element.Current
        if (current.ProcessId != self.pid or not current.HasKeyboardFocus
                or not current.IsEnabled or current.ControlType != ControlType.Edit):
            trial_trace("uia_focus_type_or_enabled")
            return None
        node = element
        for _ in range(32):
            if (node is None or node.Current.IsPassword
                    or is_sensitive_control_label(str(node.Current.Name))
                    or is_sensitive_control_label(str(node.Current.AutomationId))):
                trial_trace("protected_or_missing_ancestor")
                return None
            if node.Current.NativeWindowHandle == int(source.window.window_token[5:], 16):
                break
            node = TreeWalker.RawViewWalker.GetParent(node)
        else:
            trial_trace("top_level_ancestor_missing")
            return None
        if not element.GetCurrentPropertyValue(AutomationElement.IsTextPatternAvailableProperty):
            trial_trace("text_pattern_unavailable")
            return None
        pattern = element.GetCurrentPattern(TextPattern.Pattern)
        selection = pattern.GetSelection()
        document = pattern.DocumentRange
        if selection is None or len(selection) != 1:
            trial_trace("single_selection_unavailable")
            return None
        selected = selection[0]
        if any(selected.CompareEndpoints(end, document, end) != 0 for end in (Endpoint.Start, Endpoint.End)):
            trial_trace("selection_not_entire_document")
            return None
        # Include a sentinel beyond the longest recognized variant so a
        # truncated prefix cannot be diagnosed as an exact match.
        limit = len(_FIXTURE) + 3
        selection_text = selected.GetText(limit)
        document_text = document.GetText(limit)
        fixture = matched_fixture(selection_text, document_text)
        if fixture is None:
            trial_trace(f"fixture_selection_{fixture_shape(selection_text)}")
            trial_trace(f"fixture_document_{fixture_shape(document_text)}")
            return None
        identity = tuple(element.GetRuntimeId())
        if (not identity or capture_windows_source(source.window) != source
                or tuple(AutomationElement.FocusedElement.GetRuntimeId()) != identity):
            trial_trace("focus_changed_during_capture")
            return None
        trial_trace("capture_accepted")
        return DirectSelection(
            source, "uia-edit-fixture-v1", repr(identity), 0, len(fixture), fixture,
            process_executable_name(self.pid).casefold(), method="uia_fixture",
        )

    def dispatch(self, proof, request, cancellation, owns_clipboard):
        def validate():
            try:
                unchanged = self.capture(proof.source) == proof
            except Exception:
                trial_trace("dispatch_uia_error")
                unchanged = False
            checks = (
                ("dispatch_selection_unverified", not unchanged),
                ("dispatch_clipboard_changed", not owns_clipboard()),
                ("dispatch_cancelled", cancellation.is_cancelled),
                ("dispatch_modifier_unverified", any(
                    windows_modifier_is_pressed(key) is not False for key in MODIFIER_KEYS
                )),
                ("dispatch_focus_changed", capture_windows_source(proof.source.window) != proof.source),
                ("dispatch_output_mismatch", request.text not in {"Good morning.", "Good morning"}),
            )
            for code, failed in checks:
                if failed:
                    trial_trace(code)
                    raise PasteFailure("target_changed", "The synthetic paste trial could not confirm its original selection.")
            trial_trace("dispatch_guard_accepted")

        return self._keyboard.dispatch(
            request.operation_id, request.target, cancellation, foreground_guard=validate,
        )
