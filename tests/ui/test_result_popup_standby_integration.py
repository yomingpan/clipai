from dataclasses import replace
import tkinter as tk

import pytest

from ClipAI.core.commands import CloseSession
from ClipAI.core.state import SessionStatus
from ClipAI.services.presentation import MarkdownPresentationParser
from ClipAI.ui import result_view_standby
from ClipAI.ui.base_dialog import BaseDialog
from scripts.popup_construction_benchmark import fixture_snapshot, make_presenter


pytestmark = pytest.mark.integration


def toplevels(root):
    return [window for window in root.winfo_children() if isinstance(window, tk.Toplevel)]


def test_unbound_standby_stays_withdrawn_and_routes_close_after_binding(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(result_view_standby, "monotonic", lambda: now[0])
    presenter = make_presenter(standby=True)
    root = presenter._root
    owner = presenter._standby
    commands = []
    presenter.set_command_sink(commands.append)
    try:
        with pytest.raises(ValueError, match="close callback"):
            BaseDialog(title="fixture", width=400, height=320, unbound=True, on_close_request=lambda: None)

        cold = fixture_snapshot("cold-workflow")
        presenter._apply(cold)
        cold_surface = presenter._views[cold.session_id].surface
        cold_state = (cold_surface.semantic_content(), cold_surface.title_label.cget("text"))
        presenter._apply(replace(cold, revision=2, status=SessionStatus.CLOSED))
        commands.clear()
        now[0] = 2.0
        for _ in range(9):
            owner.tick()
            root.update()
            assert not any(window.winfo_viewable() for window in toplevels(root))
        assert len(toplevels(root)) == 1
        candidate = owner._candidate.work.view
        dialog, surface = candidate.dialog, candidate.surface
        assert dialog.is_unbound and dialog.is_alive()
        # On Windows a Canvas window item can leave its child at 1×1 until mapping.
        laid_out_height = surface.root.winfo_height()
        assert laid_out_height > 1
        assert not dialog.show()
        assert dialog.request_close() == "break"
        assert surface._handle_escape() == "break"
        dialog.root.tk.call(dialog.root.protocol("WM_DELETE_WINDOW"))
        surface.close_button.invoke()
        surface._pin_tooltip._show()
        assert surface._pin_tooltip._window is None
        assert not commands
        assert dialog.is_alive() and not dialog.root.winfo_viewable()

        warm = fixture_snapshot("warm-workflow")
        presenter._apply(warm)
        view = presenter._views[warm.session_id]
        assert view.standby_outcome == "hit"
        assert view.surface is surface
        assert (surface.semantic_content(), surface.title_label.cget("text")) == cold_state
        assert dialog.root.winfo_viewable()
        root.update_idletasks()
        assert surface.root.winfo_height() == laid_out_height
        assert surface.content_text.winfo_height() > 1
        with pytest.raises(RuntimeError, match="already bound"):
            dialog.bind_close_request(lambda: None)
        surface.close_button.invoke()
        assert [cmd for cmd in commands if isinstance(cmd, CloseSession)] == [CloseSession("warm-workflow")]
        presenter.stop()
        assert not toplevels(root)
    finally:
        presenter.stop()
        presenter._destroy_root()


def test_widget_refill_steps_leave_an_existing_popup_focused(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(result_view_standby, "monotonic", lambda: now[0])
    presenter = make_presenter(standby=True)
    root = presenter._root
    owner = presenter._standby
    try:
        now[0] = 1.0
        owner.tick()
        live = fixture_snapshot("focused-workflow")
        presenter._apply(live)
        view = presenter._views[live.session_id]
        assert view.standby_outcome == "building"
        view.dialog.root.focus_force()
        root.update()
        focused = root.focus_get()
        assert focused is not None and focused.winfo_toplevel() is view.dialog.root
        for _ in range(8):
            owner.tick()
            root.update()
            assert root.focus_get() is focused
        candidate = owner._candidate.work.view
        assert not candidate.dialog.root.winfo_viewable()
        presenter.stop()
        assert not toplevels(root)
    finally:
        presenter.stop()
        presenter._destroy_root()


def test_stream_completion_preserves_native_scroll_position():
    presenter = make_presenter(standby=False)
    root = presenter._root
    try:
        canonical = "\n\n".join(f"Line {index}" for index in range(150))
        partial = replace(fixture_snapshot("streaming"), content=canonical,
                          status=SessionStatus.REQUESTING_PROVIDER, result_completeness="partial")
        presenter._apply(partial)
        root.update_idletasks()
        textbox = presenter._views[partial.session_id].surface.content_text
        textbox.yview_moveto(0.45)
        before = textbox.yview()[0]
        assert before > 0.4
        presenter._apply(replace(partial, revision=2, status=SessionStatus.COMPLETED,
                                 result_completeness="complete", presentation=MarkdownPresentationParser().parse(canonical)))
        root.update_idletasks()
        assert textbox.yview()[0] == pytest.approx(before, abs=0.01)
    finally:
        presenter.stop()
        presenter._destroy_root()


def test_withdrawn_owned_dialog_stops_blocking_refill():
    presenter = make_presenter(standby=True)
    try:
        presenter.show_voice_setup()
        presenter._root.update_idletasks()
        assert presenter._modals.has_open_surface()
        presenter.close_voice_setup()
        assert not presenter._modals.has_open_surface()
        assert toplevels(presenter._root)
    finally:
        presenter.stop()
        presenter._destroy_root()


def test_english_direct_fallback_shows_full_reason_without_changing_result():
    from ClipAI.services.english_direct_paste import WINDOW_CHANGED

    presenter = make_presenter(standby=False)
    try:
        snapshot = replace(
            fixture_snapshot("word-preview"), action_id="translate_to_english", content="Good morning.",
            title="翻譯成英文", source_preview="Selection: 早安。",
            output_preview_reason=WINDOW_CHANGED, result_completeness="complete",
        )
        presenter.render(snapshot)
        presenter._drain_updates()
        presenter._root.update()
        surface = presenter._views[snapshot.session_id].surface
        reason = surface.output_preview_label
        assert reason.cget("text") == "原視窗已切換，未貼回。以下是譯文預覽。"
        assert reason.winfo_ismapped()
        assert surface.title_label.winfo_rooty() < reason.winfo_rooty() < surface.content_text.winfo_rooty()
        assert not surface.source_label.winfo_ismapped()
        assert surface.semantic_content() == snapshot.content

        presenter.render(snapshot.evolve(output_preview_reason=""))
        presenter._drain_updates()
        presenter._root.update()
        assert not reason.winfo_ismapped()
        assert surface.source_label.winfo_ismapped()
        assert surface.semantic_content() == snapshot.content
    finally:
        presenter.stop()
        presenter._destroy_root()
