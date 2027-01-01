"""Opt-in, single synthetic draft trial for UIA-backed paste."""
from ClipAI.core.errors import PasteFailure
from ClipAI.core.models import DirectSelection
from ClipAI.platform.keyboard_state import MODIFIER_KEYS, windows_modifier_is_pressed
from ClipAI.platform.sensitive_control import is_sensitive_control_label
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.platform.selection_uia_worker import _preload_uia
from ClipAI.platform.window_focus import process_executable_name

_FIXTURE = "\u65e9\u5b89\u3002"


class UiaFixturePaste:
    def __init__(self, pid, keyboard):
        self.pid = pid
        self._keyboard = keyboard

    def capture(self, source):
        if source.window.process_id != self.pid or capture_windows_source(source.window) != source:
            return None
        _preload_uia()
        from System.Windows.Automation import AutomationElement, ControlType, TextPattern, TreeWalker
        from System.Windows.Automation.Text import TextPatternRangeEndpoint as Endpoint

        element = AutomationElement.FocusedElement
        current = element.Current
        if (current.ProcessId != self.pid or not current.HasKeyboardFocus
                or not current.IsEnabled or current.ControlType != ControlType.Edit):
            return None
        node = element
        for _ in range(32):
            if (node is None or node.Current.IsPassword
                    or is_sensitive_control_label(str(node.Current.Name))
                    or is_sensitive_control_label(str(node.Current.AutomationId))):
                return None
            if node.Current.NativeWindowHandle == int(source.window.window_token[5:], 16):
                break
            node = TreeWalker.RawViewWalker.GetParent(node)
        else:
            return None
        if not element.GetCurrentPropertyValue(AutomationElement.IsTextPatternAvailableProperty):
            return None
        pattern = element.GetCurrentPattern(TextPattern.Pattern)
        selection = pattern.GetSelection()
        document = pattern.DocumentRange
        if selection is None or len(selection) != 1:
            return None
        selected = selection[0]
        if any(selected.CompareEndpoints(end, document, end) != 0 for end in (Endpoint.Start, Endpoint.End)):
            return None
        if selected.GetText(len(_FIXTURE) + 1) != _FIXTURE:
            return None
        identity = tuple(element.GetRuntimeId())
        if (not identity or capture_windows_source(source.window) != source
                or tuple(AutomationElement.FocusedElement.GetRuntimeId()) != identity):
            return None
        return DirectSelection(
            source, "uia-edit-fixture-v1", repr(identity), 0, len(_FIXTURE), _FIXTURE,
            process_executable_name(self.pid).casefold(), method="uia_fixture",
        )

    def dispatch(self, proof, request, cancellation, owns_clipboard):
        def validate():
            try:
                unchanged = self.capture(proof.source) == proof
            except Exception:
                unchanged = False
            if (not unchanged or not owns_clipboard() or cancellation.is_cancelled
                    or any(windows_modifier_is_pressed(key) is not False for key in MODIFIER_KEYS)
                    or capture_windows_source(proof.source.window) != proof.source
                    or request.text not in {"Good morning.", "Good morning"}):
                raise PasteFailure("target_changed", "The synthetic paste trial could not confirm its original selection.")

        return self._keyboard.dispatch(
            request.operation_id, request.target, cancellation, foreground_guard=validate,
        )
