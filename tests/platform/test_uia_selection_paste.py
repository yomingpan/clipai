from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ClipAI.core.errors import PasteFailure
from ClipAI.core.models import ExternalWindowRef, PasteDispatchReceipt, SelectionCaptureOutcome, SelectionSource
from ClipAI.core.state import CancellationToken
from ClipAI.platform import uia_selection_paste as adapter
from ClipAI.platform.selection_uia_worker import replacement_snapshot_valid


@pytest.mark.parametrize(("document", "prefix", "selected", "accepted"), [
    ("left sample right", "left ", "sample", True),
    ("sample sample", "sample ", "sample", True),
    ("left sample right", "right ", "sample", False),
    ("a\nb", "", "a", False),
    ("secret", "", "", False),
    ("x" * 4097, "", "x", False),
])
def test_replacement_shape_is_bounded_and_single_line(document, prefix, selected, accepted):
    assert replacement_snapshot_valid(document, prefix, selected) is accepted


@pytest.mark.parametrize("case", ["ok", "selection", "field", "document", "focus", "clipboard",
                                 "cancel", "unknown", "multiline", "uncertain"])
def test_uia_dispatch_revalidates_the_same_selection_and_never_activates(monkeypatch, case):
    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 1), "hwnd:2")
    outcome = SelectionCaptureOutcome(
        "sample", "selected", replacement_identity="control", replacement_offset=5,
        replacement_digest="aa" * 32,
    )
    probe = Mock()
    probe.probe.return_value = outcome
    probe.source_is_current.return_value = True
    receipt = PasteDispatchReceipt("dispatched_unconfirmed", "indeterminate" if case == "uncertain" else "")
    sent = []

    def dispatch(*args, foreground_guard):
        foreground_guard()
        sent.append("ctrl+v")
        return receipt

    monkeypatch.setattr(adapter, "process_executable_name", lambda _: "Editor")
    monkeypatch.setattr(adapter, "windows_modifier_is_pressed", lambda _: False)
    output = adapter.UiaSelectionPaste(probe, SimpleNamespace(dispatch=dispatch))
    proof = output.capture(source)
    changed = {
        "selection": replace(outcome, replacement_offset=6),
        "field": replace(outcome, replacement_identity="other"),
        "document": replace(outcome, replacement_digest="bb" * 32),
        "unknown": SelectionCaptureOutcome(reason="uia_not_editable"),
    }
    probe.probe.return_value = changed.get(case, outcome)
    probe.source_is_current.return_value = case != "focus"
    token = CancellationToken()
    if case == "cancel":
        token.cancel()
    request = SimpleNamespace(
        operation_id="op", target=None, text="foo\nbar" if case == "multiline" else "translation",
    )
    if case in {"ok", "uncertain"}:
        result = output.dispatch(proof, request, token, lambda: True)
        assert result.needs_review is (case == "uncertain")
        assert sent == ["ctrl+v"]
    else:
        with pytest.raises(PasteFailure):
            output.dispatch(proof, request, token, lambda: case != "clipboard")
        assert not sent
