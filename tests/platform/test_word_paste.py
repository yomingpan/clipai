from dataclasses import replace
from unittest.mock import Mock

import pytest

from ClipAI.core.errors import CancelledError, PasteFailure
from ClipAI.core.models import ExternalWindowRef, SelectionSource, DirectSelection
from ClipAI.core.state import CancellationToken
from ClipAI.platform import word_paste


@pytest.mark.parametrize("case", [
    "window", "focus", "range", "contents", "document", "version", "clipboard", "modifier",
    "cancelled", "unconfirmed", "uncertain",
])
def test_word_paste_revalidates_before_single_native_dispatch(monkeypatch, case):
    source = SelectionSource(ExternalWindowRef("hwnd:10", 5, 1), "hwnd:11")
    expected = DirectSelection(source, "test", "document", 1, 4, "早安。", "winword")
    current = {
        "range": replace(expected, start=5, end=8),
        "contents": replace(expected, text="晚安。"),
        "document": replace(expected, document="other"),
        "version": replace(expected, build="other"),
    }.get(case, expected)
    focus = {"window": None, "focus": replace(source, focus_token="hwnd:12")}.get(case, source)
    adapter = word_paste.WordRangePaste(frozenset({"test"}))
    monkeypatch.setattr(adapter, "_inspect", lambda _: (current, object()))
    monkeypatch.setattr(word_paste, "capture_windows_source", lambda _: focus)
    monkeypatch.setattr(word_paste, "windows_modifier_is_pressed", lambda _: case == "modifier")
    paste = Mock(side_effect=OSError if case == "uncertain" else None)
    monkeypatch.setattr(word_paste, "_prepare_paste", lambda _: paste)
    token = CancellationToken()
    if case == "cancelled":
        token.cancel()
    if case in ("uncertain", "unconfirmed"):
        assert adapter.dispatch(expected, token, lambda: True).state == "dispatched_unconfirmed"
        paste.assert_called_once_with()
    else:
        with pytest.raises(CancelledError if case == "cancelled" else PasteFailure):
            adapter.dispatch(expected, token, lambda: case != "clipboard")
        paste.assert_not_called()
