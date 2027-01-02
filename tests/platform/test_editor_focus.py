from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ClipAI.core.models import ExternalWindowRef, SelectionSource
from ClipAI.core.state import CancellationToken
from ClipAI.platform import editor_focus


@pytest.mark.parametrize("case", ["recover", "bounds_changed", "different_window", "cancel", "no_tips", "other_control"])
def test_editor_focus_requires_same_editor_and_range(monkeypatch, case):
    window = ExternalWindowRef("hwnd:10", 1, 0)
    source = SelectionSource(window, "hwnd:11")
    menu = SelectionSource(window, "hwnd:12")
    token = CancellationToken()
    post = Mock(return_value=True)
    user = SimpleNamespace(PostMessageW=post)
    monkeypatch.setattr(editor_focus, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=user)))
    ticks = iter(i / 100 for i in range(200))
    monkeypatch.setattr(editor_focus, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    site_class = "Edit" if case == "other_control" else "InputSiteWindowClass"
    monkeypatch.setattr(editor_focus, "_class", {17: "RichEditD2DPT", 18: site_class}.get)
    monkeypatch.setattr(editor_focus, "_message", Mock(side_effect=[3, 4 if case == "bounds_changed" else 3]))

    def visible(site):
        if case == "cancel":
            token.cancel()
        return case != "no_tips"

    def capture(target):
        assert target == window
        if case == "different_window":
            return None
        return source if post.called else menu

    monkeypatch.setattr(editor_focus, "_key_tips_visible", visible)
    monkeypatch.setattr(editor_focus, "capture_windows_source", capture)
    assert editor_focus.settle_editor_focus(source, token) is (case == "recover")
    if case in {"recover", "bounds_changed"}:
        assert [call.args[:3] for call in post.call_args_list] == [(18, 256, 27), (18, 257, 27)]
    else:
        post.assert_not_called()
