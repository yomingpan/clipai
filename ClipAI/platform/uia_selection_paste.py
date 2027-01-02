"""Direct selection replacement using the bounded Windows UIA worker."""
from dataclasses import replace

from ClipAI.core.errors import PasteFailure
from ClipAI.core.models import DirectSelection
from ClipAI.platform.keyboard_state import MODIFIER_KEYS, windows_modifier_is_pressed
from ClipAI.platform.window_focus import process_executable_name


class UiaSelectionPaste:
    def __init__(self, probe, keyboard):
        self._probe = probe
        self._keyboard = keyboard

    def capture(self, source, cancellation=None):
        outcome = self._probe.probe(source, cancellation, replacement=True)
        if (outcome.status != "selected" or not outcome.replacement_identity
                or not outcome.replacement_digest or not outcome.text):
            return None
        start = outcome.replacement_offset
        return DirectSelection(
            source, "uia-selection-v1", outcome.replacement_identity,
            start, start + len(outcome.text.encode("utf-16-le")) // 2,
            outcome.text, process_executable_name(source.window.process_id).casefold(),
            bytes.fromhex(outcome.replacement_digest), "uia_selection",
        )

    def dispatch(self, proof, request, cancellation, owns_clipboard):
        def guard():
            if (not single_line_paste_text(request.text) or cancellation.is_cancelled
                    or not self._probe.source_is_current(proof.source)
                    or self.capture(proof.source, cancellation) != proof
                    or any(windows_modifier_is_pressed(key) is not False for key in MODIFIER_KEYS)
                    or not self._probe.source_is_current(proof.source)
                    or not owns_clipboard() or cancellation.is_cancelled):
                raise PasteFailure("target_changed", "無法確認原欄位、選取文字或剪貼簿。")

        receipt = self._keyboard.dispatch(
            request.operation_id, request.target, cancellation, foreground_guard=guard,
        )
        if receipt.detail:
            return replace(receipt, needs_review=True)
        return receipt


def single_line_paste_text(text: str) -> bool:
    return bool(text.strip()) and text.isprintable() and len(text) <= 4096
