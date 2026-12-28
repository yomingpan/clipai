import ctypes
from unittest.mock import Mock

import pytest

from ClipAI.core.models import ExternalWindowRef, PasteRequest, PasteTarget, SelectionSource, WorkflowOrigin
from ClipAI.platform import notepad_paste as native
from ClipAI.services.paste_operation import PasteOperationCoordinator


@pytest.mark.parametrize("case", [
    "ok", "hidden_extension", "english_title", "cancel", "moved", "edited", "other_tab", "other_field", "new_package",
    "uncertain", "held", "other_file", "other_text", "wrong_class", "empty",
])
def test_notepad_acceptance_is_targeted_undoable_and_clipboard_free(monkeypatch, case):
    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 2), "hwnd:2")
    title = "ClipAI-Pilot-6e422d.txt - 記事本"
    if case == "hidden_extension":
        title = title.replace(".txt", "")
    elif case == "english_title":
        title = title.replace("記事本", "Notepad")
    package = native._TRIAL_PACKAGE
    text = "LEFT 早安。 RIGHT"
    bounds = 5 | (8 << 16)
    edit = 2
    calls = []
    monkeypatch.setattr(native, "_editor", lambda _: (edit, title))
    monkeypatch.setattr(native, "_package", lambda _: package)
    monkeypatch.setattr(native, "process_executable_name", lambda _: "notepad")
    monkeypatch.setattr(native, "windows_modifier_is_pressed", lambda _: case == "held")

    def message(hwnd, code, param=0, data=0):
        if code == native._EM_GETSEL:
            return bounds
        if code == native._WM_GETTEXTLENGTH:
            return len(text)
        if code == native._WM_GETTEXT:
            raw = text.encode("utf-16-le")
            ctypes.memmove(data, raw, len(raw))
            return len(text)
        assert code == native._EM_REPLACESEL
        calls.append((hwnd, param, ctypes.wstring_at(data)))
        if case == "uncertain":
            raise TimeoutError()
        return 1

    monkeypatch.setattr(native, "_message", message)
    adapter = native.NotepadPaste(frozenset())
    proof = adapter.capture(source)
    assert proof.text == "早安。"
    target = PasteTarget("hwnd:1", 20, "Notepad", title, 2, proof)
    clipboard, keyboard, results = Mock(), Mock(), []
    owner = PasteOperationCoordinator(
        clipboard_transactions=clipboard, dispatcher=keyboard, completion_sink=results.append,
        notepad_dispatch=adapter.dispatch,
    )
    assert owner.admit(PasteRequest("op", "workflow", "Good morning.", target, WorkflowOrigin("workflow", "step")))
    if case == "cancel":
        owner.request_cancel("op")
    elif case == "moved":
        bounds += 1
    elif case == "edited":
        text = text.replace("早", "晚")
    elif case == "other_tab":
        title = title.replace("6e422d", "abcdef")
    elif case == "other_field":
        from ClipAI.core.errors import PasteFailure
        monkeypatch.setattr(native, "_editor", Mock(side_effect=PasteFailure("target_changed", "focus")))
    elif case == "new_package":
        package += "other"
    elif case == "other_file":
        title = "regular.txt - 記事本"
    elif case == "other_text":
        text += "!"
    elif case == "wrong_class":
        monkeypatch.setattr(native, "_editor", Mock(side_effect=ValueError()))
    elif case == "empty":
        bounds = 0
    owner.execute("op")
    owner.execute("op")
    assert len(results) == 1 and not clipboard.mock_calls and not keyboard.mock_calls
    if case in {"ok", "uncertain", "hidden_extension", "english_title"}:
        assert calls == [(2, 1, "Good morning.")]
        assert results[0].outcome.state == "dispatched_unconfirmed"
    else:
        assert calls == []
        assert results[0].outcome.state == ("cancelled" if case == "cancel" else "failed")
