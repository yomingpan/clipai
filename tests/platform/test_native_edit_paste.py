import ctypes
from unittest.mock import Mock

import pytest

from ClipAI.core.models import ExternalWindowRef, PasteRequest, PasteTarget, SelectionSource, WorkflowOrigin
from ClipAI.platform import native_edit_paste as native
from ClipAI.services.paste_operation import PasteOperationCoordinator


@pytest.mark.parametrize("application, editor_class", [
    ("Notepad", "richeditd2dpt"),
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
        nonlocal text, bounds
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
        text = text.replace("早安。", ctypes.wstring_at(data))
        caret = start + len(ctypes.wstring_at(data))
        bounds = caret | (caret << 16)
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
        assert results[0].outcome.needs_review is (case == "uncertain")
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


@pytest.mark.parametrize("width, extra_lines, shift", [(1, 0, 0), (2, 0, 0), (1, 1, 0), (1, 0, 4)])
def test_formatted_whole_sentence_with_inconsistent_last_line_length(monkeypatch, width, extra_lines, shift):
    from ClipAI.core.errors import PasteFailure

    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 2), "hwnd:2")
    sentence = "既有 Beta 修改已保留。這次變更留在本機工作樹，未提交或推送。"
    prefix = "😀\r\n" * 19
    raw = (prefix + sentence).encode("utf-16-le")
    start = (2 + width) * 19
    end = start + len(sentence)

    def message(hwnd, code, param=0, data=0):
        if code == native._WM_GETTEXT:
            ctypes.memmove(data, raw, len(raw))
            return len(raw) // 2
        return {
            native._WM_GETTEXTLENGTH: len(raw) // 2,
            native._EM_GETSEL: start | (end << 16),
            native._EM_GETLINECOUNT: 20 + extra_lines,
            native._EM_LINEINDEX: start + shift,
            native._EM_LINELENGTH: len(sentence) + 1,
        }[code]

    monkeypatch.setattr(native, "_message", message)
    monkeypatch.setattr(native, "_editor", lambda _: (2, "test", "richeditd2dpt"))
    monkeypatch.setattr(native, "process_executable_name", lambda *a, **kw: "Notepad")
    if extra_lines or shift:
        with pytest.raises(PasteFailure, match="無法核對換行位置"):
            native.NativeEditPaste().capture(source)
    else:
        assert native.NativeEditPaste().capture(source).text == sentence


@pytest.mark.parametrize("kind, extra", [("richeditd2dpt", 1), ("richeditd2dpt", 2), ("edit", 1)])
def test_final_sentence_with_native_terminal_mark(monkeypatch, kind, extra):
    from ClipAI.core.errors import PasteFailure
    from ClipAI.core.state import CancellationToken

    source = SelectionSource(ExternalWindowRef("hwnd:1", 20, 2), "hwnd:2")
    sentence = "既有 Beta 修改已保留。這次變更留在本機工作樹，未提交或推送。"
    raw = ("x" * 1196 + "\r\n" * 19 + sentence).encode("utf-16-le")
    bounds = 1215 | ((1248 + extra) << 16)
    writes = []

    def message(hwnd, code, param=0, data=0):
        if code == native._WM_GETTEXT:
            ctypes.memmove(data, raw, len(raw))
            return len(raw) // 2
        if code == native._EM_REPLACESEL:
            writes.append(param)
            return 1
        return {
            native._WM_GETTEXTLENGTH: 1267, native._EM_GETSEL: bounds,
            native._EM_GETLINECOUNT: 30, native._EM_LINEINDEX: 1215,
            native._EM_LINELENGTH: 33,
        }[code]

    monkeypatch.setattr(native, "_message", message)
    monkeypatch.setattr(native, "_editor", lambda _: (2, "test", kind))
    monkeypatch.setattr(native, "process_executable_name", lambda *a, **kw: "Notepad")
    monkeypatch.setattr(native, "capture_windows_source", lambda _: source)
    monkeypatch.setattr(native, "windows_modifier_is_pressed", lambda _: False)
    adapter = native.NativeEditPaste()
    if kind == "edit" or extra != 1:
        with pytest.raises(PasteFailure):
            adapter.capture(source)
        return
    proof = adapter.capture(source)
    assert (proof.text, proof.end, proof.includes_terminal_mark) == (sentence, 1248, True)
    adapter.dispatch(proof, "Translation", CancellationToken())
    bounds = 1215 | (1248 << 16)
    with pytest.raises(PasteFailure):
        adapter.dispatch(proof, "Translation", CancellationToken())
    assert writes == [1]



@pytest.mark.integration
@pytest.mark.parametrize("editor_class", ["Edit", "RICHEDIT50W"])
@pytest.mark.parametrize("selected", [False, True])
def test_hidden_win32_field_reads_back_and_undoes_one_native_edit(monkeypatch, editor_class, selected):
    import os
    from ctypes import wintypes
    from ClipAI.core.state import CancellationToken

    if os.name != "nt":
        pytest.skip("requires Windows controls")
    rich_edit = ctypes.WinDLL("Msftedit.dll") if editor_class == "RICHEDIT50W" else None
    user32 = ctypes.windll.user32
    create = user32.CreateWindowExW
    create.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    )
    create.restype = wintypes.HWND
    parent = create(0, "Static", "ClipAI disposable editor", 0, 0, 0, 400, 200, None, None, None, None)
    assert parent
    edit = None
    try:
        edit = create(0, editor_class, "", 0x40000004, 0, 0, 400, 200, parent, None, None, None)
        assert edit
        original = "left text right"
        payload = ctypes.create_unicode_buffer(original)
        native._message(edit, 12, 0, ctypes.addressof(payload))  # WM_SETTEXT
        native._message(edit, 0xB1, 5, 9 if selected else 5)  # EM_SETSEL
        source = SelectionSource(
            ExternalWindowRef(f"hwnd:{parent:x}", os.getpid(), 1), f"hwnd:{edit:x}",
        )
        # The disposable controls are hidden. Emulate foreground identity only.
        monkeypatch.setattr(native, "_editor", lambda _: (edit, "ClipAI disposable editor", editor_class.casefold()))
        monkeypatch.setattr(native, "capture_windows_source", lambda _: source)
        monkeypatch.setattr(native, "windows_modifier_is_pressed", lambda _: False)
        adapter = native.NativeEditPaste()
        proof = adapter.capture(source)
        assert proof.text == ("text" if selected else "")
        if editor_class == "Edit" and selected:
            from ClipAI.core.errors import PasteFailure

            with pytest.raises(PasteFailure, match="單次復原"):
                adapter.dispatch(proof, "TEST", CancellationToken())
            original_after_refusal = ctypes.create_unicode_buffer(80)
            native._message(edit, native._WM_GETTEXT, len(original_after_refusal), ctypes.addressof(original_after_refusal))
            assert original_after_refusal.value == original
            return
        receipt = adapter.dispatch(proof, "TEST", CancellationToken())
        assert not receipt.needs_review
        after = ctypes.create_unicode_buffer(80)
        native._message(edit, native._WM_GETTEXT, len(after), ctypes.addressof(after))
        assert after.value == ("left TEST right" if selected else "left TESTtext right")
        assert native._message(edit, 0xC7)  # EM_UNDO
        native._message(edit, native._WM_GETTEXT, len(after), ctypes.addressof(after))
        assert after.value == original
    finally:
        if edit:
            user32.DestroyWindow(wintypes.HWND(edit))
        user32.DestroyWindow(wintypes.HWND(parent))
        if rich_edit is not None:
            del rich_edit
