import ctypes
from unittest.mock import Mock

import pytest

from ClipAI.core.models import ExternalWindowRef, PasteRequest, PasteTarget, SelectionSource, WorkflowOrigin
from ClipAI.platform import native_edit_paste as native
from ClipAI.services.paste_operation import PasteOperationCoordinator


@pytest.mark.parametrize("application, editor_class", [
    ("Notepad", "richeditd2dpt"),
    ("AnotherEditor", "edit"),
    ("RichTextEditor", "richedit50w"),
])
@pytest.mark.parametrize("case", [
    "ok", "cancel", "moved", "edited", "other_tab", "other_field", "uncertain",
    "held", "other_app", "other_text", "wrong_class", "empty", "multiline",
])
def test_native_replacement_is_targeted_undoable_and_clipboard_free(
    monkeypatch, case, application, editor_class,
):
    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 2), "hwnd:2")
    title = "Ordinary document"
    active_application = application
    text = "LEFT 早安。 RIGHT"
    text = "first\r\n" + text + "\r\nlast"
    start = 12 if editor_class == "edit" else 11
    bounds = start | ((start + 3) << 16)
    edit = 2
    calls = []
    monkeypatch.setattr(native, "capture_windows_source", lambda _: source)
    monkeypatch.setattr(native, "_editor", lambda _: (edit, title, editor_class))
    monkeypatch.setattr(native, "process_executable_name", lambda *_, **__: active_application)
    monkeypatch.setattr(native, "windows_modifier_is_pressed", lambda _: case == "held")

    def message(hwnd, code, param=0, data=0):
        if code == native._EM_GETLINECOUNT:
            return 3
        if code == native._EM_LINEINDEX:
            return len(text) - 4 - (0 if editor_class == "edit" else 2)
        if code == native._EM_LINELENGTH:
            return 4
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
    adapter = native.NativeEditPaste()
    proof = adapter.capture(source)
    assert proof.text == "早安。"
    target = PasteTarget("hwnd:1", 20, application, title, 2, proof)
    clipboard, keyboard, results = Mock(), Mock(), []
    owner = PasteOperationCoordinator(
        clipboard_transactions=clipboard, dispatcher=keyboard, completion_sink=results.append,
        native_edit_dispatch=adapter.dispatch,
    )
    assert owner.admit(PasteRequest("op", "workflow", "Good morning.", target, WorkflowOrigin("workflow", "step")))
    if case == "cancel":
        owner.request_cancel("op")
    elif case == "moved":
        bounds += 1
    elif case == "edited":
        text = text.replace("早", "晚")
    elif case == "other_tab":
        title = "Different document"
    elif case == "other_field":
        edit = 3
        from ClipAI.core.errors import PasteFailure
        monkeypatch.setattr(native, "_editor", Mock(side_effect=PasteFailure("target_changed", "focus")))
    elif case == "other_app":
        active_application = "DifferentEditor"
    elif case == "multiline":
        text += "\nsecond line"
    elif case == "other_text":
        text += "!"
    elif case == "wrong_class":
        monkeypatch.setattr(native, "_editor", Mock(side_effect=ValueError()))
    elif case == "empty":
        bounds = 0
    owner.execute("op")
    owner.execute("op")
    assert len(results) == 1 and not clipboard.mock_calls and not keyboard.mock_calls
    if case in {"ok", "uncertain"}:
        assert calls == [(2, 1, "Good morning.")]
        assert results[0].outcome.state == "dispatched_unconfirmed"
    else:
        assert calls == []
        assert results[0].outcome.state == ("cancelled" if case == "cancel" else "failed")


@pytest.mark.parametrize("kind, break_text", [("edit", "\r\n"), ("richedit50w", "\r"), ("richeditd2dpt", "\r\n")])
def test_native_multiline_selection_uses_utf16_offsets(monkeypatch, kind, break_text):
    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 2), "hwnd:2")
    raw = "A😀\r\nfirst line\r\nsecond line".encode("utf-16-le")
    start = 3 + len(break_text)
    end = start + len("first line" + break_text + "second line")

    def message(hwnd, code, param=0, data=0):
        if code == native._EM_GETLINECOUNT:
            return 3
        if code == native._EM_LINEINDEX:
            return end - len("second line")
        if code == native._EM_LINELENGTH:
            return len("second line")
        if code == native._EM_GETSEL:
            return start | (end << 16)
        if code == native._WM_GETTEXT:
            ctypes.memmove(data, raw, len(raw))
        return len(raw) // 2

    monkeypatch.setattr(native, "_message", message)
    monkeypatch.setattr(native, "_editor", lambda _: (2, "test", kind))
    monkeypatch.setattr(native, "process_executable_name", lambda *a, **kw: "Notepad")
    assert native.NativeEditPaste().capture(source).text == "first line" + break_text + "second line"
