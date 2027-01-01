import pytest

from ClipAI.core.errors import PasteFailure
from ClipAI.core.models import DirectSelection, ExternalWindowRef, PasteRequest, PasteTarget, SelectionSource, WorkflowOrigin
from ClipAI.core.state import CancellationToken
from ClipAI.platform.keyboard import SystemKeyboardOutput
from ClipAI.platform.uia_fixture_paste import UiaFixturePaste


@pytest.mark.parametrize("case", ["ok", "selection", "fixture_changed", "foreground", "clipboard", "cancel", "modifier", "text"])
def test_fixture_uses_one_paste_only_when_original_selection_is_confirmed(monkeypatch, case):
    from dataclasses import replace
    from ClipAI.platform import uia_fixture_paste as module

    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 2), "hwnd:2")
    proof = DirectSelection(source, "fixture", "control", 0, 3, "abc", "editor", method="uia_fixture")
    target = PasteTarget("hwnd:1", 20, "editor", "draft", 2, proof)
    request = PasteRequest("op", "workflow", "unexpected" if case == "text" else "Good morning.",
                           target, WorkflowOrigin("workflow", "step"))
    sends = []
    def forbid_activation(_):
        pytest.fail("fixture attempted activation")

    keyboard = SystemKeyboardOutput(
        paste_shortcut=lambda: sends.append("paste"), paste_settle_sec=0,
        activate_target=forbid_activation,
    )
    fixture = UiaFixturePaste(20, keyboard)
    current = proof
    if case == "selection":
        current = None
    elif case == "fixture_changed":
        current = replace(proof, end=2, text="ab")
    monkeypatch.setattr(fixture, "capture", lambda _: current)
    monkeypatch.setattr(module, "capture_windows_source", lambda _: None if case == "foreground" else source)
    monkeypatch.setattr(module, "windows_modifier_is_pressed", lambda _: case == "modifier")
    token = CancellationToken()
    if case == "cancel":
        token.cancel()
    if case == "ok":
        assert fixture.dispatch(proof, request, token, lambda: True).state == "dispatched_unconfirmed"
        assert sends == ["paste"]
    else:
        with pytest.raises(PasteFailure):
            fixture.dispatch(proof, request, token, lambda: case != "clipboard")
        assert sends == []


@pytest.mark.parametrize(("suffix", "shape"), [
    ("", "exact"), ("\r", "cr"), ("\n", "lf"),
    ("\r\n", "crlf"), ("\u2029", "paragraph_mark"),
    (" ", "other"), ("\r\nX", "other"), ("\n\n", "other"),
])
def test_fixture_shape_only_recognizes_exact_diagnostic_variants(suffix, shape):
    from ClipAI.platform.uia_fixture_paste import _FIXTURE, fixture_shape

    assert fixture_shape(_FIXTURE + suffix) == shape


@pytest.mark.parametrize(("selected", "document", "accepted"), [
    ("\u65e9\u5b89", "\u65e9\u5b89", True),
    ("\u65e9\u5b89\u3002", "\u65e9\u5b89\u3002", True),
    ("\u65e9\u5b89", "\u65e9\u5b89\u3002", False),
    ("\u65e9\u5b89\u3002", "\u65e9\u5b89", False),
    ("\u65e9\u5b89 ", "\u65e9\u5b89 ", False),
    ("\u65e9\u5b89\r\n", "\u65e9\u5b89\r\n", False),
    ("other", "other", False),
])
def test_fixture_requires_exact_identical_sample(selected, document, accepted):
    from ClipAI.platform.uia_fixture_paste import matched_fixture

    assert matched_fixture(selected, document) == (selected if accepted else None)
