from __future__ import annotations

import queue
import inspect
import pytest
from dataclasses import replace

from ClipAI.core.commands import ActivateWorkflow, ArchiveResult, CancelInlineDictation, CloseSession, ConfirmInlineDictation, ControlSurfaceActivated, ControlSurfaceReleased, CopyResult, FollowUp, NavigateWorkflowBack, PasteResult, RefineVoiceDraftInPlace, RegenerateResult, StartPopupVoiceCapture, StopVoiceCapture, SubmitActionFeedback, SubmitContextualQuestion, TogglePin, ToggleSpeech, WorkflowAttentionCompleted
from ClipAI.core.models import ActionFeedbackContract, ActiveWorkflowContext, ControlSurfaceRef, FeedbackReason, OutputOperationResult, PasteOutcome, PasteTarget, PopupBounds, WorkflowAttention, WorkflowStep
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.core.voice import InlineDictationView, VoiceCapabilityPhase, VoiceCaptureId, VoiceCapturePhase, VoiceCaptureSurfaceContext, VoiceDraftInsertion, VoiceFollowUpInsertion, VoiceLanguage, VoiceOrigin, VoiceProjection
from ClipAI.ui.base_dialog import BaseDialog, BaseResultSurface, _VoiceWaveIndicator
from ClipAI.ui.inline_dictation_owner import InlineDictationInterfaceOwner
from ClipAI.ui.popup_control import PopupControlRegistered, PopupControlShown, PopupOwnedDialogOpened, ToolkitFocusEntered
from ClipAI.ui.result_dialog import LatestSnapshotMailbox, ResultDialogPresenter, _SessionView, _voice_status_word
from ClipAI.core.workflow_view_projection import content_render_key, workflow_render_patch


def test_late_inline_refinement_cannot_close_a_newer_window() -> None:
    class Window:
        interaction_id = "inline-new"

        def __init__(self) -> None:
            self.closed = False

        def close(self, **_kwargs) -> None:
            self.closed = True

    presenter = InlineDictationInterfaceOwner(object(), lambda _command: None)
    window = Window()
    presenter._window = window

    presenter.close_inline_dictation(interaction_id="inline-old")

    assert not window.closed
    assert presenter._window is window


def test_popup_dictation_routes_only_to_the_popup_capsule(monkeypatch) -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.last_snapshot = SessionSnapshot(
        "s1", 1, SessionStatus.COMPLETED, "summary", "Summary", "model",
        content="answer", available_actions=("follow_up",),
    )
    presenter._voice_projection = VoiceProjection(VoiceCapabilityPhase.READY, VoiceLanguage("zh-TW"))
    owner = InlineDictationInterfaceOwner(object(), events.append)
    external_opens, external_projections = [], []
    monkeypatch.setattr(owner, "open_inline_dictation", lambda *args: external_opens.append(args))
    monkeypatch.setattr(owner, "present_inline_dictation", external_projections.append)
    presenter._inline_presenter = owner

    presenter.open_inline_dictation("popup-dictation", popup_workflow_id="s1")
    ready = presenter._voice_projection
    presenter._voice_projection = replace(
        ready, capture_id=VoiceCaptureId("capture-1"), capture_phase=VoiceCapturePhase.LISTENING,
        inline_workflow_id="s1", audio_level=0.5,
    )
    presenter.present_inline_dictation(InlineDictationView(
        "popup-dictation", "listening", popup_destination=True,
    ))
    assert external_opens == [] and external_projections == []
    assert view.surface.voice_action["listening"] is True
    assert view.surface.voice_action["level"] == 0.5

    presenter._voice_projection = ready
    presenter.present_inline_dictation(InlineDictationView(
        "popup-dictation", "awaiting", popup_destination=True,
    ))
    assert external_opens == []
    assert external_projections == []
    assert view.surface.voice_action["word"] == "原文"
    view.surface.voice_action["command"]()
    assert events[-1] == ConfirmInlineDictation("popup-dictation")

    presenter.present_inline_dictation(InlineDictationView("popup-dictation", "closed"))
    assert view.surface.voice_action["word"] == "語音"
    presenter.open_inline_dictation("external-dictation")
    external_view = InlineDictationView("external-dictation")
    presenter.present_inline_dictation(external_view)
    assert external_opens == [("external-dictation", "choice")]
    assert external_projections == [external_view]












@pytest.mark.integration
def test_real_popup_action_row_supports_voice_visibility_and_keyboard_focus() -> None:
    import tkinter as tk

    import customtkinter as ctk
    from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec

    root = ctk.CTk()
    root.withdraw()
    try:
        host = PrimarySurfaceHost(root, PrimarySurfaceSpec(PopupBounds(20, 20, 400, 336)), None)
        dialog = BaseDialog(
            title="Voice Input", width=400, height=336, master=root, show_on_create=False,
            primary_surface_host=host, primary_surface_lease=host.acquire(),
        )
        try:
            surface = BaseResultSurface(dialog)
            button = surface.voice_input_button
            assert button.winfo_manager() == ""
            state = dict(word="語音", level=0.0, listening=False, silence=False,
                         enabled=True, active=False, command=lambda: None, tooltip="Voice Input")

            surface.configure_voice_action(**state)
            original_actions = surface.actions.pack_slaves()
            assert button in original_actions
            assert original_actions.index(surface._overflow_button) < original_actions.index(button)

            surface.configure_voice_action(**state, visible=False)
            assert button.winfo_manager() == ""

            surface.configure_voice_action(**state)
            assert surface.actions.pack_slaves() == original_actions

            copied = []
            surface.standard_actions.configure(on_copy=lambda: copied.append(True))
            copy = surface._action_buttons["copy"]
            dialog.show()
            root.update()
            previous = copy.tk_focusPrev()
            tk.Misc.focus_force(previous)
            previous.event_generate("<Tab>")
            root.update()
            assert copy.cget("border_width") == 2
            assert copy.focus_get() is copy
            assert copy.cget("state") == "normal"
            copy.event_generate("<Return>")
            assert copied == [True]
            from ClipAI.core.popup_presentation import PopupAudioModel
            surface.set_content_chunks([("apple\n蘋果\nAn apple fell.", "body")])
            played = []
            speeds = []
            footer_widgets = surface.footer.grid_slaves()
            audio = PopupAudioModel("step", True, ("apple", "An apple fell."), "normal", "normal", "fast", False)
            surface.render_audio_controls(audio, played.append, speeds.append)
            assert surface.footer.grid_slaves() == footer_widgets
            assert surface.audio_speed_button.cget("text") == "1×"
            assert not surface.overflow_actions.winfo_manager()
            assert set(surface.audio_targets) == {"word", "example"}
            before = surface.content_text.get("1.0", "end")
            surface._practice_button.invoke()
            root.update()
            panel = surface._practice_frame
            assert panel.winfo_ismapped()
            check, _, prompt = panel.winfo_children()
            assert prompt.get("1.0", "end").strip() == "An ____ fell."
            assert not played and not speeds
            check.invoke()
            assert surface._practice_frame is None
            assert surface.content_text.get("1.0", "end") == before
            surface._practice_button.invoke()
            surface.render_audio_controls(None, played.append, speeds.append)
            assert surface._practice_frame is None
            assert surface._practice_button is None
            surface.render_audio_controls(audio, played.append, speeds.append)
            surface._practice_button.invoke()
            surface.set_content_chunks([("pear\n梨子\nTry a pear.", "body")])
            changed = replace(audio, step_id="next", segments=("pear", "Try a pear."))
            surface.render_audio_controls(changed, played.append, speeds.append)
            assert surface._practice_frame is None
            surface._practice_button.invoke()
            assert surface._practice_frame.winfo_children()[-1].get("1.0", "end").strip() == "Try a ____."
            surface.set_content_chunks([("apple\n蘋果\nAn apple fell.", "body")])
            surface.render_audio_controls(audio, played.append, speeds.append)
            assert surface._practice_frame is None
            for speed, label, next_speed in (
                ("fast", "1.25×", "super_fast"), ("super_fast", "1.5×", "slow"),
                ("slow", "0.75×", "normal"), ("normal", "1×", "fast"),
            ):
                surface.audio_speed_button.invoke()
                assert speeds[-1] == speed
                audio = replace(audio, selected_speed=speed, shown_speed=speed, next_speed=next_speed)
                surface.render_audio_controls(audio, played.append, speeds.append)
                assert surface.audio_speed_button.cget("text") == label
                assert not surface.overflow_actions.winfo_manager()
            word_button = surface.inline_audio["word"]
            assert word_button.cget("text") == surface._action_buttons["speaker"].cget("text")
            assert word_button.cget("fg_color") == "transparent"
            tk.Misc.focus_force(word_button)
            root.update()
            assert word_button.cget("border_width") == 2
            word_button.event_generate("<Return>")
            surface.inline_audio["example"].invoke()
            assert played == ["word", "example"]
            assert speeds == ["fast", "super_fast", "slow", "normal"]
            speed_button = surface.audio_speed_button
            speed_canvas = speed_button._canvas
            start_x = speed_button.winfo_rootx() + 10
            start_y = speed_button.winfo_rooty() + 10
            speed_tooltip = surface._action_tooltips["audio_speed"]
            speed_tooltip._show()
            assert speed_tooltip._window is not None
            speed_canvas.event_generate("<ButtonPress-1>", x=10, y=10, rootx=start_x, rooty=start_y)
            assert speed_tooltip._window is None
            hold_elapsed = tk.BooleanVar(root)
            root.after(400, lambda: hold_elapsed.set(True))
            root.wait_variable(hold_elapsed)
            root.update_idletasks()
            assert speed_button._slider is not None
            assert speed_button._slider.winfo_manager() == "place"
            slider = speed_button._slider
            assert [stop.cget("text") for stop in speed_button._stops] == ["0.75×", "1×", "1.25×", "1.5×"]
            assert all(stop.winfo_ismapped() for stop in speed_button._stops)
            assert slider.winfo_x() + slider.winfo_width() <= surface.root.winfo_width()
            assert slider.winfo_width() <= sum(stop.winfo_width() for stop in speed_button._stops) + 24
            speed_tooltip._show()
            assert speed_tooltip._window is None
            for index, stop in enumerate(speed_button._stops):
                stop_x = stop.winfo_rootx() + stop.winfo_width() // 2
                speed_canvas.event_generate("<B1-Motion>", rootx=stop_x, rooty=start_y)
                assert speed_button._preview == index
            assert speeds == ["fast", "super_fast", "slow", "normal"]
            speed_canvas.event_generate("<ButtonRelease-1>", rootx=stop_x, rooty=start_y)
            assert speeds[-1] == "super_fast" and len(speeds) == 5
            assert speed_button._slider is None
            speed_canvas.event_generate("<ButtonPress-1>", x=10, y=10, rootx=start_x, rooty=start_y)
            speed_canvas.event_generate("<ButtonRelease-1>", x=10, y=10, rootx=start_x, rooty=start_y)
            assert speeds[-1] == "fast" and len(speeds) == 6
            audio = replace(audio, selected_speed="fast", shown_speed="fast", next_speed="super_fast")
            surface.render_audio_controls(audio, played.append, speeds.append)
            speed_canvas.event_generate("<ButtonPress-1>", x=10, y=10, rootx=start_x, rooty=start_y)
            root.after(400, lambda: hold_elapsed.set(True))
            root.wait_variable(hold_elapsed)
            root.update_idletasks()
            assert speed_button._preview == 2
            speed_canvas.event_generate("<ButtonRelease-1>", rootx=start_x, rooty=start_y)
            assert len(speeds) == 6
            assert surface.semantic_content() == "apple\n蘋果\nAn apple fell."
            tk.Misc.focus_force(copy)
            root.update()
            surface.pulse_standard_action_error("copy")
            assert copy.cget("text") == "!"
            assert copy.cget("border_width") == 2
            surface.set_standard_action_enabled("copy", False)
            copy.event_generate("<space>")
            assert copied == [True]
        finally:
            dialog.close()
    finally:
        for job in root.tk.call("after", "info"):
            root.after_cancel(job)
        root.destroy()


def test_voice_waveform_animation_uses_only_the_dialog_lifecycle() -> None:
    source = inspect.getsource(_VoiceWaveIndicator)

    assert "self.after(" not in source
    assert "self.after_cancel(" not in source
    assert "self._lifecycle.schedule(" in source
    assert "self._lifecycle.cancel(" in source
    assert "if self._lifecycle.is_closed:" in source


def test_voice_waveform_silence_forces_the_target_to_a_flat_line() -> None:
    class Indicator:
        def configure(self, **kwargs) -> None:
            self.configured = kwargs

        def _render(self) -> None:
            self.rendered = True

        def _ensure_animation(self) -> None:
            self.animation_checked = True

    indicator = Indicator()

    _VoiceWaveIndicator.update_state(
        indicator,
        word="無聲",
        level=0.9,
        listening=True,
        silence=True,
        enabled=True,
        active=True,
        command=lambda: None,
    )

    assert indicator._target_amplitude == 0.0
    assert indicator._silence is True
    assert indicator._word == "無聲"
    assert indicator.rendered is True
    assert indicator.animation_checked is True


def test_voice_waveform_tick_eases_toward_the_authoritative_level() -> None:
    class Lifecycle:
        is_closed = False

    class Indicator:
        AMPLITUDE_EASING = _VoiceWaveIndicator.AMPLITUDE_EASING

        def _render(self) -> None:
            self.rendered = True

        def _ensure_animation(self) -> None:
            self.animation_checked = True

    indicator = Indicator()
    indicator._job = "scheduled"
    indicator._lifecycle = Lifecycle()
    indicator._target_amplitude = 1.0
    indicator._amplitude = 0.0
    indicator._listening = True
    indicator._phase = 0.0

    _VoiceWaveIndicator._tick(indicator)

    assert indicator._amplitude == _VoiceWaveIndicator.AMPLITUDE_EASING
    assert indicator._amplitude != indicator._target_amplitude
    assert indicator._phase > 0.0
    assert indicator.rendered is True
    assert indicator.animation_checked is True


def test_voice_waveform_colors_distinguish_disabled_silence_active_and_default() -> None:
    indicator = type("Indicator", (), {
        "_DISABLED_PILL": _VoiceWaveIndicator._DISABLED_PILL,
        "_ACTIVE_PILL": _VoiceWaveIndicator._ACTIVE_PILL,
        "_DEFAULT_PILL": _VoiceWaveIndicator._DEFAULT_PILL,
        "_DISABLED_LINE": _VoiceWaveIndicator._DISABLED_LINE,
        "_SILENCE_LINE": _VoiceWaveIndicator._SILENCE_LINE,
        "_ACTIVE_LINE": _VoiceWaveIndicator._ACTIVE_LINE,
        "_DEFAULT_LINE": _VoiceWaveIndicator._DEFAULT_LINE,
    })()

    indicator._enabled = False
    indicator._active = True
    indicator._silence = True
    disabled = _VoiceWaveIndicator._colors(indicator)
    indicator._enabled = True
    silence = _VoiceWaveIndicator._colors(indicator)
    indicator._silence = False
    active = _VoiceWaveIndicator._colors(indicator)
    indicator._active = False
    default = _VoiceWaveIndicator._colors(indicator)

    assert disabled[:2] == (
        _VoiceWaveIndicator._DISABLED_PILL,
        _VoiceWaveIndicator._DISABLED_LINE,
    )
    assert silence[:2] == (
        _VoiceWaveIndicator._ACTIVE_PILL,
        _VoiceWaveIndicator._SILENCE_LINE,
    )
    assert active[:2] == (
        _VoiceWaveIndicator._ACTIVE_PILL,
        _VoiceWaveIndicator._ACTIVE_LINE,
    )
    assert default[:2] == (
        _VoiceWaveIndicator._DEFAULT_PILL,
        _VoiceWaveIndicator._DEFAULT_LINE,
    )


def test_voice_waveform_font_uses_scaled_negative_pixel_size_and_is_cached(monkeypatch) -> None:
    created: list[dict[str, object]] = []
    font = object()
    monkeypatch.setattr(
        "ClipAI.ui.base_dialog.tkfont.Font",
        lambda **kwargs: created.append(kwargs) or font,
    )
    indicator = type("Indicator", (), {
        "FONT_BASE_PX": 10,
        "_font_family": "Test UI",
        "_font": None,
        "_font_px": None,
    })()

    assert _VoiceWaveIndicator._scaled_font(indicator, 1.5) is font
    assert _VoiceWaveIndicator._scaled_font(indicator, 1.5) is font

    assert len(created) == 1
    assert created[0]["root"] is indicator
    assert created[0]["size"] == -15






class Root:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def withdraw(self) -> None:
        self.events.append("withdraw")

    def deiconify(self) -> None:
        self.events.append("deiconify")

    def focus_get(self):
        return self

    def winfo_toplevel(self):
        return self


class Dialog:
    def __init__(self, events: list[str], *, alive: bool = True) -> None:
        self.root = Root(events)
        self.lifecycle = type("Lifecycle", (), {
            "focus": lambda _self: events.append("focus") or True,
        })()
        self.alive = alive
        self.pinned = False
        self.native_foreground = True

    def is_alive(self) -> bool:
        return self.alive

    def is_visible(self) -> bool:
        return self.alive

    def close(self) -> None:
        self.alive = False
        self.root.events.append("close")

    def apply_external_output_visibility(self, visibility: str) -> None:
        self.root.events.append(f"visibility:{visibility}")

    def contains_screen_point(self, x: int, y: int) -> bool:
        return (x, y) == (10, 10)

    def native_owns_foreground(self) -> bool:
        return self.native_foreground


class FollowUpEntry:
    def __init__(self) -> None:
        self.text = ""
        self.bindings = {}

    def get(self) -> str:
        return self.text

    def delete(self, _start, _end) -> None:
        self.text = ""

    def bind(self, event, callback, **_kwargs) -> None:
        self.bindings[event] = callback


class Surface:
    def __init__(self, selected: str | None, events: list[str]) -> None:
        self.selected = selected
        self.events = events
        self.overflow_expanded = False
        self.feedback_available = False
        self.header_double_click_callback = None
        self.voice_draft_paste_callback = None
        self.copy_shortcut_callback = None
        self.context_copy_callback = None
        self.focus_result = True
        self.follow_up_visible = False
        self.follow_entry = FollowUpEntry()
        self.follow_send_button = type("Button", (), {
            "command": None,
            "configure": lambda button, **kwargs: setattr(
                button,
                "command",
                kwargs.get("command", button.command),
            ),
        })()
        self.clipboard_choice_button = type("ChoiceButton", (), {
            "configure": lambda button, **kw: button.__dict__.update(kw),
            "grid": lambda button, **kw: setattr(button, "visible", True),
            "grid_remove": lambda button: setattr(button, "visible", False),
        })()
        self._last_model = None
        self._feedback_submit = None

    render = BaseResultSurface.render

    def set_pinned_state(self, pinned: bool) -> None:
        self.pinned = pinned

    def set_title(self, title: str) -> None:
        self.title = title

    _set_title = set_title

    def set_source_preview(self, source_preview: str) -> None:
        self.source_preview = source_preview

    _set_source_preview = set_source_preview

    def set_model(self, model: str) -> None:
        self.model = model

    _set_model = set_model

    def set_back_available(self, enabled: bool) -> None:
        self.back_available = enabled

    _set_back_available = set_back_available

    def set_available_actions(self, enabled_actions: tuple[str, ...]) -> None:
        self.enabled_actions = enabled_actions

    _set_available_actions = set_available_actions

    def selected_text(self) -> str | None:
        return self.selected

    body_editable = False

    def body_editor_focused(self) -> bool:
        return False

    def configure_edit_action(self, command, *, editing=False) -> None:
        self.edit_command = command
        self.body_editable = editing

    def set_content_chunks(self, chunks) -> None:
        self.events.append(("content", chunks))

    def set_standard_action_enabled(self, slot_id: str, enabled: bool) -> None:
        self.events.append(f"{slot_id}:{enabled}")

    def pulse_standard_action(self, slot_id: str, duration_ms: int = 1000) -> None:
        self.events.append(f"{slot_id}:pulse:{duration_ms}")

    def pulse_standard_action_error(self, slot_id: str, duration_ms: int = 1000) -> None:
        self.events.append(f"{slot_id}:error:{duration_ms}")

    def show_action_message(self, text: str, duration_ms: int = 1000) -> None:
        self.events.append(f"message:{text}:{duration_ms}")

    def set_speaker_active(self, active: bool) -> None:
        self.events.append(f"speaker:{active}")

    _set_speaker_active = set_speaker_active

    def toggle_pin(self) -> bool:
        self.events.append("pin:toggled")
        return True

    def bind_header_double_click(self, callback) -> None:
        self.header_double_click_callback = callback

    def bind_back_shortcut(self, callback) -> None:
        self.back_shortcut_callback = callback

    def bind_voice_draft_mode_toggle(self, callback) -> None:
        self.voice_draft_mode_toggle_callback = callback

    def bind_voice_draft_paste(self, callback) -> None:
        self.voice_draft_paste_callback = callback

    def bind_copy_shortcut(self, callback) -> None:
        self.copy_shortcut_callback = callback

    def bind_copy_choices(self, callback) -> None:
        self.copy_choice = callback

    def bind_content_context_copy(self, callback) -> None:
        self.context_copy_callback = callback

    def focus_content(self) -> bool:
        return self.focus_result

    def configure_action_contract(self, contract, input_source: str) -> None:
        self.events.append(("contract", contract, input_source))

    _configure_action_contract = configure_action_contract

    def show_action_guidance_hint(self) -> None:
        self.events.append("guidance:shown")

    _show_action_guidance_hint = show_action_guidance_hint

    def _hide_action_guidance_hint(self) -> None:
        self.events.append("guidance:hidden")

    def configure_feedback(self, contract, state, message, on_submit) -> None:
        self.feedback_submit = on_submit
        self.events.append(("feedback", state, message))

    _configure_feedback = configure_feedback

    def hide_feedback(self) -> None:
        self.events.append("feedback:hidden")

    _hide_feedback = hide_feedback

    def toggle_feedback_overlay(self) -> bool:
        self.events.append("feedback:toggled")
        return self.feedback_available

    def close_feedback_overlay(self) -> None:
        self.events.append("feedback:closed")

    def collapse_overflow(self) -> None:
        self.events.append("overflow:collapsed")

    def set_paste_focus_state(self, focused, target, *, voice_draft_editing=None) -> None:
        self.focused = focused
        self.paste_target = target
        self.voice_draft_editing = voice_draft_editing
        if voice_draft_editing is not None:
            self.events.append(f"voice-mode:{voice_draft_editing}")

    def set_voice_draft_editing(self, editing: bool) -> None:
        self.voice_draft_editing = editing
        self.events.append(f"voice-editor:{editing}")

    def set_editable_content(self, text: str, _on_changed, *, caret_offset=None) -> None:
        self.events.append(f"voice-content:{text}")
        if caret_offset is not None:
            self.events.append(f"voice-caret:{caret_offset}")

    def configure_voice_action(self, **kwargs) -> None:
        self.voice_action = kwargs
        self.events.append(("voice-action", kwargs))

    def insert_follow_up_text(self, text: str) -> None:
        self.events.append(f"follow-up-insert:{text}")

    def set_follow_up_send_enabled(self, enabled: bool) -> None:
        self.events.append(f"follow-up-send:{enabled}")

    def show_follow_up(self, initial_text: str = "") -> None:
        self.follow_up_visible = True
        self.events.append(f"follow-up-show:{initial_text}")

    def hide_follow_up(self) -> None:
        self.follow_up_visible = False
        self.events.append("follow-up-hide")

    def clear_follow_up_text(self) -> None:
        self.follow_entry.delete(0, "end")
        self.events.append("follow-up-cleared")

    def set_follow_up_active(self, active: bool) -> None:
        self.events.append(f"follow-up-active:{active}")


def presenter_with_selection(selected: str | None):
    events: list[str] = []
    presenter = ResultDialogPresenter.__new__(ResultDialogPresenter)
    presenter._views = {"s1": _SessionView(Dialog(events), Surface(selected, events))}
    presenter._command_sink = lambda command: events.append(command)
    view = presenter._views["s1"]
    view.surface._feedback_submit = (
        lambda outcome, reason, note, save_case, rendered=view: presenter._submit_feedback(
            "s1",
            rendered.step_id,
            outcome,
            reason,
            note,
            save_case,
        )
        if rendered.step_id is not None
        else None
    )
    presenter._paste_target = PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)
    presenter._paste_target_updates = queue.Queue()
    presenter._shortcut_guide_focus_hold_active = False
    presenter._shortcut_guide_focus_return = None
    presenter._focus_transition_diagnostics = False
    presenter._voice_projection = VoiceProjection(
        VoiceCapabilityPhase.READY,
        VoiceLanguage("zh-TW"),
    )
    control = presenter._popup_control("s1", presenter._views["s1"])
    control.observe_focus(PopupControlRegistered())
    control.observe_focus(PopupControlShown())
    control.observe_focus(ToolkitFocusEntered())
    events.clear()
    return presenter, events


def test_text_command_carries_popup_selection() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._send_text_command("s1", CopyResult)
    assert events == [CopyResult("s1", "selected")]


def test_copy_and_archive_wait_for_typed_acknowledgment() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._copy("s1")
    presenter._archive("s1")
    assert len(events) == 2
    assert isinstance(events[0], CopyResult) and events[0].text == "selected" and events[0].operation_id
    assert isinstance(events[1], ArchiveResult) and events[1].text == "selected" and events[1].operation_id


@pytest.mark.parametrize("rewrite_only", [False, True])
def test_copy_choice_uses_the_displayed_step_and_ignores_stale_requests(rewrite_only) -> None:
    from ClipAI.core.models import PresentationDocument
    from ClipAI.core.popup_presentation import project_popup_presentation

    presenter, events = presenter_with_selection("selected")
    view = presenter._views["s1"]
    doc = PresentationDocument((), "Full Rewrite and notes", "I might finish by Friday.")
    step = WorkflowStep("i1", "english_companion", "English", "draft", doc.fallback_text,
                        "english_improvement", presentation=doc)
    view.last_snapshot = SessionSnapshot(
        "s1", 1, SessionStatus.COMPLETED, "english_companion", "English", "model",
        content=doc.fallback_text, presentation=doc, available_actions=("copy",),
        steps=(step,), displayed_step_index=0,
    )
    assert project_popup_presentation(view.last_snapshot).rewrite_copy_step == "i1"
    for update in (dict(status=SessionStatus.CREATED), dict(available_actions=()), dict(presentation=None)):
        assert project_popup_presentation(view.last_snapshot.evolve(**update)).rewrite_copy_step is None
    presenter._copy_choice("s1", view, "older", rewrite_only)
    assert not events
    presenter._copy_choice("s1", view, "i1", rewrite_only)
    assert len(events) == 1 and isinstance(events[0], CopyResult)
    assert events[0].text == (doc.rewrite_text if rewrite_only else doc.fallback_text)
    assert events[0].operation_id


def test_refine_voice_draft_emits_frozen_revision_and_selection() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.surface.selection_range = lambda: (2, 7)
    view.last_snapshot = SessionSnapshot(
        "s1", 8, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "model",
        content="draft text",
        voice_origin=VoiceOrigin(None, "draft text", 5),
        available_actions=("copy", "paste", "follow_up", "refine"),
    )

    presenter._refine_voice_draft("s1")

    assert events == [RefineVoiceDraftInPlace("s1", 5, 2, 7)]


def test_acknowledgment_projects_success_and_ignores_stale_operation() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._archive("s1")
    operation_id = events[-1].operation_id
    events.clear()
    presenter._apply_output_operation(OutputOperationResult("old", "s1", "archive", "succeeded"))
    assert events == []
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "archive", "succeeded"))
    assert "archive:pulse:1000" in events


def test_late_output_operation_closes_workflow_for_dead_view() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._views["s1"].dialog.alive = False

    presenter._apply_output_operation(OutputOperationResult("late", "s1", "archive", "pending"))

    assert events == [CloseSession("s1")]
    assert presenter._views == {}


def test_late_completed_snapshot_closes_workflow_for_dead_view() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._views["s1"].dialog.alive = False
    snapshot = SessionSnapshot("s1", 1, SessionStatus.COMPLETED, "a", "A", "model", content="late")

    presenter._apply(snapshot)

    assert events == [CloseSession("s1")]
    assert presenter._views == {}


def test_closed_snapshot_cleanup_is_idempotent() -> None:
    presenter, events = presenter_with_selection("selected")
    snapshot = SessionSnapshot("s1", 1, SessionStatus.CLOSED, "a", "A", "model")

    presenter._apply(snapshot)
    presenter._apply(snapshot)

    assert events == ["close"]
    assert presenter._views == {}


def test_stopped_snapshot_has_distinct_content_render_key() -> None:
    snapshot = SessionSnapshot("s1", 1, SessionStatus.STOPPED, "a", "A", "model", status_text="Stopped")

    assert content_render_key(snapshot) == (SessionStatus.STOPPED, "", "Stopped", None)


def test_latest_snapshot_mailbox_coalesces_each_workflow_to_highest_revision() -> None:
    mailbox = LatestSnapshotMailbox()
    mailbox.put(SessionSnapshot("one", 1, SessionStatus.REQUESTING_PROVIDER, "a", "A", "m"))
    mailbox.put(SessionSnapshot("one", 3, SessionStatus.COMPLETED, "a", "A", "m", content="done"))
    mailbox.put(SessionSnapshot("one", 2, SessionStatus.REQUESTING_PROVIDER, "a", "A", "m", content="late partial"))
    mailbox.put(SessionSnapshot("two", 1, SessionStatus.FAILED, "a", "A", "m", error="failed"))

    drained = {snapshot.session_id: snapshot for snapshot in mailbox.drain()}
    assert drained["one"].revision == 3
    assert drained["one"].status == SessionStatus.COMPLETED
    assert drained["two"].status == SessionStatus.FAILED
    assert mailbox.drain() == ()


def test_m0_popup_field_groups_characterize_header_actions_feedback_and_visual_state() -> None:
    contract = ActionFeedbackContract(
        "AI helps",
        "AI does not decide",
        (FeedbackReason("other", "Other"),),
    )
    step = WorkflowStep("step-1", "a", "A", "input", "result", "plain_text")
    baseline = SessionSnapshot(
        "one",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "model-a",
        content="result",
        available_actions=("copy",),
        steps=(step,),
        displayed_step_index=0,
    )

    header = workflow_render_patch(
        baseline,
        replace(
            baseline,
            revision=2,
            title="B",
            model="model-b",
            source_preview="Selection",
            pinned=True,
            can_navigate_back=True,
            action_feedback_contract=contract,
            input_source="selection",
        ),
    )
    actions = workflow_render_patch(
        baseline,
        replace(baseline, revision=2, available_actions=("copy", "archive")),
    )
    feedback = workflow_render_patch(
        baseline,
        replace(
            baseline,
            revision=2,
            action_feedback_contract=contract,
            feedback_state="pending",
            feedback_message="Saving",
        ),
    )
    visual = workflow_render_patch(
        baseline,
        replace(baseline, revision=2, speaking=True),
    )

    assert header == type(header)(True, False, False, True, False)
    assert actions == type(actions)(False, False, True, False, False)
    assert feedback == type(feedback)(True, False, False, True, False)
    assert visual == type(visual)(False, False, False, False, True)


def test_m0_guidance_is_completed_only_and_deduplicated_per_displayed_step() -> None:
    presenter, events = presenter_with_selection(None)
    presenter._configure_voice_control = lambda _snapshot, _view: None
    view = presenter._views["s1"]
    view.surface.set_source_preview = lambda _text: None
    step = WorkflowStep("step-1", "a", "A", "input", "result", "plain_text")
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "model",
        content="result",
        steps=(step,),
        displayed_step_index=0,
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.step_id = step.step_id
    view.content = previous.content
    view.projection_state = replace(view.projection_state, flashed_completion_keys=frozenset({step.step_id}))

    presenter._apply(replace(previous, revision=2, show_guidance_hint=True))
    presenter._apply(replace(previous, revision=3, show_guidance_hint=True))
    presenter._apply(replace(
        previous,
        revision=4,
        status=SessionStatus.REQUESTING_PROVIDER,
        show_guidance_hint=True,
    ))

    assert events.count("guidance:shown") == 1


def test_voice_status_word_keeps_phase_semantics_in_the_presenter() -> None:
    assert _voice_status_word(None, silence_detected=False) == "語音"
    assert _voice_status_word(VoiceCapturePhase.LISTENING, silence_detected=False) == "聆聽"
    assert _voice_status_word(VoiceCapturePhase.LISTENING, silence_detected=True) == "無聲"
    for phase in (
        VoiceCapturePhase.STOP_REQUESTED,
        VoiceCapturePhase.FINALIZING,
    ):
        assert _voice_status_word(phase, silence_detected=True) == "整理"
    assert _voice_status_word(VoiceCapturePhase.CANCEL_REQUESTED, silence_detected=True) == "取消中"


def test_voice_status_word_remains_stable_while_countdown_is_projected_elsewhere() -> None:
    assert _voice_status_word(
        VoiceCapturePhase.LISTENING,
        silence_detected=False,
    ) == "聆聽"
    assert _voice_status_word(
        VoiceCapturePhase.LISTENING,
        silence_detected=False,
    ) == "聆聽"


def test_completed_popup_offers_voice_follow_up_and_emits_typed_start() -> None:
    presenter, events = presenter_with_selection(None)
    snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        available_actions=("follow_up",),
    )

    presenter._configure_voice_control(snapshot, presenter._views["s1"])
    action = presenter._views["s1"].surface.voice_action

    assert action["enabled"] is True
    assert action["active"] is False
    assert action["word"] == "語音"
    assert action["level"] == 0.0
    assert action["listening"] is False
    assert action["silence"] is False
    action["command"]()
    assert isinstance(events[-1], StartPopupVoiceCapture)
    assert events[-1].workflow_id == "s1"
    assert isinstance(events[-1].capture_id, VoiceCaptureId)


@pytest.mark.parametrize("capability", [
    VoiceCapabilityPhase.SETUP_REQUIRED,
    VoiceCapabilityPhase.DISABLING,
    VoiceCapabilityPhase.DISABLED,
    VoiceCapabilityPhase.DISABLE_FAILED,
    VoiceCapabilityPhase.CLEANUP_UNCONFIRMED,
])
def test_popup_hides_voice_control_when_voice_is_off(capability: VoiceCapabilityPhase) -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    snapshot = SessionSnapshot("s1", 1, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "m")
    presenter._configure_voice_control(snapshot, view)
    start_voice = view.surface.voice_action["command"]
    assert callable(start_voice)

    presenter._voice_projection = replace(presenter._voice_projection, capability=capability)
    stale_capture = replace(snapshot, voice_capture_id=VoiceCaptureId("old-capture"),
                            voice_capture_phase=VoiceCapturePhase.LISTENING)
    presenter._configure_voice_control(stale_capture, view)

    assert view.surface.voice_action["visible"] is False
    assert view.surface.voice_action["command"] is None
    start_voice()
    assert not any(isinstance(event, StartPopupVoiceCapture) for event in events)

    presenter._voice_projection = replace(presenter._voice_projection, capability=VoiceCapabilityPhase.READY)
    presenter._configure_voice_control(snapshot, view)
    assert view.surface.voice_action.get("visible", True) is True
    assert view.surface.voice_action["enabled"] is True


def test_contextual_question_opens_standard_composer_and_emits_initial_submit() -> None:
    presenter, events = presenter_with_selection(None)
    snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.CONTEXT_QUESTION,
        "contextual_question",
        "問這段",
        "m",
        source_preview="Selection: fixed source",
        available_actions=("follow_up",),
        contextual_source_text="fixed source",
        contextual_source_kind="selection",
        question_composer_revision=1,
    )
    view = presenter._views["s1"]
    view.last_snapshot = replace(snapshot, revision=0, question_composer_revision=0)
    view.revision = 0

    presenter._apply(snapshot)
    view.surface.follow_entry.text = "這句話代表什麼？"
    view.surface.follow_entry.bindings["<KeyRelease>"](None)
    view.surface.follow_send_button.command()

    assert "follow-up-show:" in events
    assert "follow-up-send:False" in events
    assert "follow-up-send:True" in events
    assert events[-1] == SubmitContextualQuestion("s1", "這句話代表什麼？")


def test_active_voice_follow_up_uses_same_control_to_stop() -> None:
    presenter, events = presenter_with_selection(None)
    capture_id = VoiceCaptureId("capture-1")
    snapshot = SessionSnapshot(
        "s1",
        2,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        available_actions=("follow_up",),
        voice_capture_id=capture_id,
        voice_capture_phase=VoiceCapturePhase.LISTENING,
        voice_audio_level=0.8,
    )

    presenter._configure_voice_control(snapshot, presenter._views["s1"])
    action = presenter._views["s1"].surface.voice_action

    assert action["active"] is True
    assert action["word"] == "聆聽"
    assert action["level"] == 0.8
    assert action["listening"] is True
    assert action["silence"] is False
    assert "follow-up-send:False" in events
    action["command"]()
    assert events[-1] == StopVoiceCapture(capture_id)


def test_voice_silence_projects_real_level_but_marks_the_widget_silent() -> None:
    presenter, _events = presenter_with_selection(None)
    snapshot = SessionSnapshot(
        "s1",
        2,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        available_actions=("follow_up",),
        voice_capture_id=VoiceCaptureId("capture-1"),
        voice_capture_phase=VoiceCapturePhase.LISTENING,
        voice_audio_level=0.8,
        voice_silence_detected=True,
    )

    presenter._configure_voice_control(snapshot, presenter._views["s1"])
    action = presenter._views["s1"].surface.voice_action

    assert action["word"] == "無聲"
    assert action["level"] == 0.8
    assert action["listening"] is True
    assert action["silence"] is True


def test_every_finalizing_phase_disables_the_control_and_overrides_silence() -> None:
    presenter, _events = presenter_with_selection(None)
    for revision, phase in enumerate(
        (
            VoiceCapturePhase.STOP_REQUESTED,
            VoiceCapturePhase.FINALIZING,
            VoiceCapturePhase.CANCEL_REQUESTED,
        ),
        start=2,
    ):
        snapshot = SessionSnapshot(
            "s1",
            revision,
            SessionStatus.COMPLETED,
            "a",
            "A",
            "m",
            available_actions=("follow_up",),
            voice_capture_id=VoiceCaptureId("capture-1"),
            voice_capture_phase=phase,
            voice_audio_level=0.7,
            voice_silence_detected=True,
        )

        presenter._configure_voice_control(snapshot, presenter._views["s1"])
        action = presenter._views["s1"].surface.voice_action

        assert action["word"] == ("取消中" if phase is VoiceCapturePhase.CANCEL_REQUESTED else "整理")
        assert action["tooltip"] == ("Cancelling Voice Input" if phase is VoiceCapturePhase.CANCEL_REQUESTED else "Finalizing Voice Input")
        assert action["level"] == 0.7
        assert action["listening"] is False
        assert action["silence"] is True
        assert action["enabled"] is False
        assert action["active"] is True
        assert action["command"] is None


def test_global_voice_projection_does_not_replace_snapshot_audio_level() -> None:
    presenter, _events = presenter_with_selection(None)
    presenter._voice_projection = VoiceProjection(
        VoiceCapabilityPhase.READY,
        VoiceLanguage("zh-TW"),
        capture_id=VoiceCaptureId("capture-1"),
        capture_phase=VoiceCapturePhase.LISTENING,
        workflow_id="s1",
        audio_level=0.95,
    )
    snapshot = SessionSnapshot(
        "s1",
        2,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        available_actions=("follow_up",),
        voice_audio_level=0.25,
    )

    presenter._configure_voice_control(snapshot, presenter._views["s1"])

    assert presenter._views["s1"].surface.voice_action["level"] == 0.25


def test_shortcut_started_voice_follow_up_immediately_opens_the_review_field() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        content="answer",
        available_actions=("follow_up",),
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.content = previous.content
    view.projection_state = replace(view.projection_state, flashed_completion_keys=frozenset({previous.content}))

    presenter._apply(previous.evolve(
        voice_capture_id=VoiceCaptureId("capture-1"),
        voice_capture_phase=VoiceCapturePhase.STARTING,
    ))

    assert view.surface.follow_up_visible is True
    assert "follow-up-show:" in events
    assert "follow-up-active:True" in events


def test_shortcut_started_voice_follow_up_can_submit_its_reviewed_text() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        content="answer",
        available_actions=("follow_up",),
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.content = previous.content
    view.projection_state = replace(view.projection_state, flashed_completion_keys=frozenset({previous.content}))

    presenter._apply(previous.evolve(
        voice_capture_id=VoiceCaptureId("capture-1"),
        voice_capture_phase=VoiceCapturePhase.STARTING,
    ))
    view.last_snapshot = previous.evolve()
    view.surface.follow_entry.get = lambda: "What changed?"

    assert view.surface.follow_send_button.command is not None
    view.surface.follow_send_button.command()

    assert events[-1] == FollowUp("s1", "What changed?")


def test_shortcut_started_voice_follow_up_can_submit_with_enter() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        content="answer",
        available_actions=("follow_up",),
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.content = previous.content
    view.projection_state = replace(view.projection_state, flashed_completion_keys=frozenset({previous.content}))

    presenter._apply(previous.evolve(
        voice_capture_id=VoiceCaptureId("capture-1"),
        voice_capture_phase=VoiceCapturePhase.STARTING,
    ))
    view.last_snapshot = previous.evolve()
    view.surface.follow_entry.get = lambda: "What changed?"

    assert view.surface.follow_entry.bindings["<Return>"](type("Event", (), {"state": 0x0004})()) is None
    assert not any(isinstance(event, FollowUp) for event in events)
    view.surface.follow_entry.bindings["<Return>"](None)

    assert events[-1] == FollowUp("s1", "What changed?")


def test_sent_follow_up_clears_the_next_question_input() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.last_snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        available_actions=("follow_up",),
    )

    presenter._show_follow_up("s1")
    view.surface.follow_entry.text = "First question"
    view.surface.follow_send_button.command()
    presenter._show_follow_up("s1")

    assert "follow-up-active:True" in events
    assert events[-1] == "follow-up-send:False"
    assert view.surface.follow_entry.text == ""


def test_provider_activity_disables_popup_voice_input() -> None:
    presenter, _events = presenter_with_selection(None)
    snapshot = SessionSnapshot(
        "s1",
        2,
        SessionStatus.REQUESTING_PROVIDER,
        "a",
        "A",
        "m",
        active_invocation_id="invocation-1",
    )

    presenter._configure_voice_control(snapshot, presenter._views["s1"])
    action = presenter._views["s1"].surface.voice_action

    assert action["enabled"] is False
    assert "answer finishes" in action["tooltip"]


def test_follow_up_voice_insertion_is_applied_once_at_the_live_caret() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        content="answer",
        available_actions=("follow_up",),
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.content = previous.content
    view.projection_state = replace(view.projection_state, flashed_completion_keys=frozenset({previous.content}))
    insertion = VoiceFollowUpInsertion(VoiceCaptureId("capture-1"), "追加問題")

    presenter._apply(previous.evolve(voice_follow_up_insertion=insertion))
    presenter._apply(replace(previous, revision=3, voice_follow_up_insertion=insertion))

    assert events.count("follow-up-insert:追加問題") == 1


def test_follow_up_cannot_hide_or_submit_while_voice_capture_is_active() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.last_snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.COMPLETED,
        "a",
        "A",
        "m",
        voice_capture_id=VoiceCaptureId("capture-1"),
        voice_capture_phase=VoiceCapturePhase.LISTENING,
    )
    view.surface.follow_up_visible = True

    presenter._toggle_follow_up("s1")

    assert view.surface.follow_up_visible is True
    assert "message:請先停止語音輸入:1500" in events


def test_speaking_and_pin_updates_do_not_patch_unchanged_content() -> None:
    initial = SessionSnapshot("one", 1, SessionStatus.COMPLETED, "a", "A", "m", content="result")
    speaking = replace(initial, revision=2, speaking=True)
    pinned = replace(speaking, revision=3, pinned=True)

    speaking_patch = workflow_render_patch(initial, speaking)
    pinned_patch = workflow_render_patch(speaking, pinned)

    assert speaking_patch.content is False
    assert speaking_patch.visual_state is True
    assert pinned_patch.content is False
    assert pinned_patch.header is True


def test_speaker_command_waits_for_snapshot_to_change_icon() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._toggle_speech("s1")
    assert len(events) == 1
    assert isinstance(events[0], ToggleSpeech) and events[0].text == "selected" and events[0].operation_id


def test_speech_operation_projects_to_speaker_slot() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._toggle_speech("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "speech", "pending"))
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "speech", "succeeded"))
    assert "speaker:pulse:1000" in events


def test_speech_failure_projects_to_speaker_slot() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._toggle_speech("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "speech", "pending"))
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "speech", "failed"))
    assert "speaker:error:1000" in events


def test_paste_emits_identified_command_and_waits_for_pending_projection() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._paste("s1")
    assert len(events) == 2
    assert events[0] == "visibility:hidden"
    assert isinstance(events[1], PasteResult) and events[1].text == "selected" and events[1].operation_id


def test_pinned_unconfirmed_paste_restores_without_activation() -> None:
    presenter, events = presenter_with_selection("selected")
    view = presenter._views["s1"]
    view.dialog.pinned = True

    presenter._paste("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "pending"))
    presenter._apply_output_operation(OutputOperationResult(
        operation_id,
        "s1",
        "paste",
        "dispatched_unconfirmed",
    ))

    assert "visibility:visible_no_activate" in events
    assert view.surface.focused is False


def test_unpinned_paste_failure_restores_with_focus() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]

    presenter._paste("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "pending"))
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "failed"))

    assert "visibility:visible_activate" in events


def test_cancelled_paste_restores_without_stealing_focus() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]

    presenter._paste("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "pending"))
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "cancelled"))

    assert "visibility:visible_no_activate" in events
    assert "visibility:visible_activate" not in events
    assert "message:已取消貼上:1500" in events


def test_cleanup_failed_paste_restores_without_stealing_focus() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]

    presenter._paste("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "pending"))
    presenter._apply_output_operation(OutputOperationResult(
        operation_id,
        "s1",
        "paste",
        "cleanup_failed",
        message="Clipboard restore failed.",
    ))

    assert "visibility:visible_no_activate" in events
    assert "visibility:visible_activate" not in events
    assert "message:Clipboard restore failed.:3000" in events


def test_unpinned_unconfirmed_paste_stays_hidden_without_stealing_focus() -> None:
    presenter, events = presenter_with_selection("selected")
    view = presenter._views["s1"]

    presenter._paste("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "pending"))
    presenter._apply_output_operation(OutputOperationResult(
        operation_id,
        "s1",
        "paste",
        "dispatched_unconfirmed",
        message="Paste was sent; confirm before trying again.",
    ))

    assert "visibility:visible_activate" not in events
    assert "visibility:visible_no_activate" not in events
    assert presenter._views["s1"] is view
    assert "message:Paste was sent; confirm before trying again.:2500" in events


def test_voice_attention_after_paste_terminal_reveals_the_existing_popup() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._paste("s1")
    operation_id = events[-1].operation_id
    presenter._apply_output_operation(OutputOperationResult(operation_id, "s1", "paste", "pending"))

    presenter._apply_attention(WorkflowAttention(
        "attention-1",
        "s1",
        "Preparing microphone",
        duration_ms=1500,
        warning=False,
    ))
    assert "visibility:visible_activate" not in events

    presenter._apply_output_operation(OutputOperationResult(
        operation_id,
        "s1",
        "paste",
        "dispatched_unconfirmed",
    ))

    assert "visibility:visible_activate" in events
    assert "focus" in events
    assert WorkflowAttentionCompleted("attention-1", "s1", True) in events


def test_stale_paste_result_does_not_restore_current_transition() -> None:
    presenter, events = presenter_with_selection("selected")
    view = presenter._views["s1"]
    presenter._paste("s1")

    presenter._apply_output_operation(OutputOperationResult("old", "s1", "paste", "cancelled"))

    assert "visibility:visible_activate" not in events
    assert "visibility:visible_no_activate" not in events


def test_pin_updates_visual_state_before_emitting_command() -> None:
    presenter, events = presenter_with_selection(None)
    presenter._toggle_pin("s1")
    assert events == ["pin:toggled", TogglePin("s1")]


def test_feedback_submission_is_a_typed_identified_command() -> None:
    presenter, events = presenter_with_selection(None)

    presenter._submit_feedback("s1", "step-1", "needs_adjustment", "meaning_lost", "Too aggressive", True)

    assert len(events) == 1
    command = events[0]
    assert isinstance(command, SubmitActionFeedback)
    assert command.session_id == "s1"
    assert command.step_id == "step-1"
    assert command.operation_id
    assert command.reason == "meaning_lost"
    assert command.save_case is True


def test_feedback_button_reports_unsupported_recipe() -> None:
    presenter, events = presenter_with_selection(None)

    presenter._toggle_feedback("s1")

    assert events == ["feedback:toggled", "message:此 Recipe 尚未啟用回饋:1000"]


def test_feedback_button_opens_supported_recipe_overlay() -> None:
    presenter, events = presenter_with_selection(None)
    presenter._views["s1"].surface.feedback_available = True

    presenter._toggle_feedback("s1")

    assert events == ["feedback:toggled"]


def test_ctrl_r_emits_regenerate_for_the_active_popup() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()

    presenter._register_view("s1", view)
    result = view.dialog.root.bindings["<Control-r>"](None)

    assert result == "break"
    assert events == [RegenerateResult("s1")]


def test_ctrl_slash_toggles_follow_up_for_active_popup() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    presenter._toggle_follow_up = lambda session_id: events.append(f"follow-up:{session_id}")

    presenter._register_view("s1", view)
    result = view.dialog.root.bindings["<Control-slash>"](None)

    assert result == "break"
    assert events == ["follow-up:s1"]


def test_ctrl_z_navigates_back_for_active_popup_with_history() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    view.last_snapshot = SessionSnapshot(
        "s1", 1, SessionStatus.COMPLETED, "rewrite", "Rewrite", "Completed",
        can_navigate_back=True,
    )

    presenter._register_view("s1", view)

    class CtrlZEvent:
        state = 0x0004

    result = view.surface.back_shortcut_callback(CtrlZEvent())

    assert result == "break"
    assert events == [NavigateWorkflowBack("s1")]


def test_failed_initial_focus_attempt_does_not_claim_popup_focus() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def __init__(self) -> None:
            self.callbacks = []

        def schedule(self, _delay_ms, callback) -> str:
            self.callbacks.append(callback)
            return "scheduled"

        def focus(self) -> bool:
            return False

    presenter, _events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.popup_control = None
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    view.surface.focus_result = False
    view.dialog.native_foreground = False

    presenter._register_view("s1", view)
    view.dialog.lifecycle.callbacks[0]()

    assert presenter._popup_control("s1", view).focused_inside is False


def test_clicking_toolkit_focused_popup_requests_native_focus_and_confirms_it() -> None:
    class FocusRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

        def focus_get(self):
            return self

        def winfo_toplevel(self):
            return self

    class Lifecycle:
        def __init__(self, dialog, events) -> None:
            self.dialog = dialog
            self.events = events
            self.callbacks = []

        def focus(self) -> bool:
            self.events.append("native-focus-requested")
            self.dialog.native_foreground = True
            return True

        def schedule(self, delay_ms, callback) -> str:
            self.callbacks.append((delay_ms, callback))
            return f"scheduled-{len(self.callbacks)}"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.popup_control = None
    view.dialog.root = FocusRoot()
    view.dialog.native_foreground = False
    view.dialog.lifecycle = Lifecycle(view.dialog, events)

    presenter._register_view("s1", view, focus_on_show=False)
    view.dialog.root.bindings["<FocusIn>"](None)
    assert view.surface.focused is False

    view.dialog.root.bindings["<ButtonPress>"](None)

    assert "native-focus-requested" in events
    assert [delay_ms for delay_ms, _callback in view.dialog.lifecycle.callbacks] == [25, 25]
    for _delay_ms, callback in tuple(view.dialog.lifecycle.callbacks):
        callback()
    assert view.surface.focused is True
    assert events.count(ControlSurfaceActivated(ControlSurfaceRef("s1", "workflow"))) == 1
    assert ActivateWorkflow("s1") in events


def test_confirmed_focus_reports_control_surface_and_workflow_activation_once() -> None:
    class FocusedRoot:
        def focus_get(self):
            return self

        def winfo_toplevel(self):
            return self

    presenter, events = presenter_with_selection(None)
    presenter._views["s1"].dialog.root = FocusedRoot()

    presenter._focus_in("s1")

    assert events.count(ControlSurfaceActivated(ControlSurfaceRef("s1", "workflow"))) == 1
    assert events.count(ActivateWorkflow("s1")) == 1


def test_inside_pointer_requests_workflow_activation_before_focus_is_confirmed() -> None:
    class Lifecycle:
        def __init__(self) -> None:
            self.callbacks = []

        def focus(self) -> bool:
            return True

        def schedule(self, delay_ms, callback) -> str:
            self.callbacks.append((delay_ms, callback))
            return "scheduled"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.popup_control = None
    control = presenter._popup_control("s1", view)
    control.observe_focus(PopupControlRegistered())
    control.observe_focus(PopupControlShown())
    view.dialog.lifecycle = Lifecycle()

    presenter._pointer_pressed_inside("s1")

    assert events == [ActivateWorkflow("s1")]
    assert [delay_ms for delay_ms, _callback in view.dialog.lifecycle.callbacks] == [25]


def test_first_outside_pointer_press_closes_popup_when_native_focus_failed() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.popup_control = None
    control = presenter._popup_control("s1", view)
    control.observe_focus(PopupControlRegistered())
    control.observe_focus(PopupControlShown())

    presenter._handle_pointer_press(100, 100)

    assert ControlSurfaceReleased(ControlSurfaceRef("s1", "workflow")) in events
    assert CloseSession("s1") in events


def test_pointer_press_inside_popup_does_not_close_it() -> None:
    presenter, events = presenter_with_selection(None)

    presenter._handle_pointer_press(10, 10)

    assert not any(isinstance(event, CloseSession) for event in events)


def test_outside_pointer_press_closes_the_unified_entry_panel() -> None:
    class EntryPanel:
        def __init__(self) -> None:
            self.close_requests = 0

        def contains_screen_point(self, _x: int, _y: int) -> bool:
            return False

        def request_close(self) -> None:
            self.close_requests += 1

    presenter, _events = presenter_with_selection(None)
    panel = EntryPanel()
    presenter._entry_panel_dialog = panel

    presenter._handle_pointer_press(100, 100)

    assert panel.close_requests == 1


def test_dead_popup_emits_close_intent_before_view_is_evicted() -> None:
    presenter, events = presenter_with_selection(None)
    presenter._views["s1"].dialog.alive = False

    presenter._handle_pointer_press(100, 100)

    assert events == [CloseSession("s1")]
    assert presenter._views == {}


def test_ui_tick_closes_dead_popup_without_waiting_for_another_ui_event() -> None:
    presenter, events = presenter_with_selection(None)
    presenter._views["s1"].dialog.alive = False
    presenter._pointer_press_reader = None
    presenter._output_updates = queue.Queue()
    presenter._updates = LatestSnapshotMailbox()
    presenter._attention_updates = queue.Queue()

    presenter._drain_updates()

    assert events == [CloseSession("s1")]
    assert presenter._views == {}


def test_voice_capture_popup_establishes_initial_focus_immediately() -> None:
    class Button:
        def configure(self, **_kwargs) -> None:
            pass

    presenter, _events = presenter_with_selection(None)
    view = presenter._views.pop("s1")
    for method in (
        "set_pinned_state",
        "set_title",
        "set_source_preview",
        "set_model",
        "set_loading",
        "configure_standard_actions",
    ):
        setattr(view.surface, method, lambda *_args, **_kwargs: None)
    view.surface.close_button = Button()
    view.surface.pin_button = Button()
    view.surface.configure_back_action = lambda _callback: None
    presenter._create_view = lambda _session_id: view
    requested_initial_focus = []
    presenter._register_view = lambda _session_id, _view, *, focus_on_show=True: requested_initial_focus.append(focus_on_show)

    presenter._apply(SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_LISTENING,
        "voice_input",
        "Voice Input",
        "model",
        status_text="Listening",
    ))

    assert requested_initial_focus == [True]


def test_empty_voice_review_surfaces_the_capture_failure_message() -> None:
    class Button:
        def configure(self, **_kwargs) -> None:
            pass

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    for method in (
        "set_pinned_state",
        "set_title",
        "set_source_preview",
        "set_model",
        "configure_action_contract",
        "configure_back_action",
        "configure_standard_actions",
        "hide_feedback",
    ):
        setattr(view.surface, method, lambda *_args, **_kwargs: None)
    view.surface.close_button = Button()
    view.surface.pin_button = Button()
    view.dialog.flash = lambda _state: None
    target = PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)
    presenter._apply(SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_REVIEW,
        "voice_input",
        "Voice Input",
        "model",
        content="",
        status_text="Voice Input is unavailable on this device.",
        voice_origin=VoiceOrigin(target, "", 0),
    ))

    assert "message:Voice Input is unavailable on this device.:4000" in events


@pytest.mark.parametrize("configured_opacity,pointer_inside", [(75, False), (75, True), (100, False), (100, True)])
@pytest.mark.parametrize(
    "cached_focus,native_foreground,toolkit_focus,owned_dialog,expected",
    [
        (False, True, True, False, True),
        (True, False, True, False, False),
        (True, True, False, False, False),
        (True, True, True, False, True),
        (False, True, True, True, False),
    ],
)
def test_result_ctrl_v_checks_current_popup_focus(
    cached_focus, native_foreground, toolkit_focus, owned_dialog, expected, configured_opacity, pointer_inside,
) -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    if not cached_focus:
        view.popup_control = None
        control = presenter._popup_control("s1", view)
        control.observe_focus(PopupControlRegistered())
        control.observe_focus(PopupControlShown())
    if owned_dialog:
        presenter._popup_control("s1", view).observe_focus(PopupOwnedDialogOpened())
    view.dialog.native_foreground = native_foreground
    if not toolkit_focus:
        view.dialog.root.focus_get = lambda: None
    window = view.dialog.root
    window.winfo_pointerxy = lambda: (10, 10) if pointer_inside else (110, 110)
    window.winfo_rootx = window.winfo_rooty = lambda: 0
    window.winfo_width = window.winfo_height = lambda: 100
    window.focus_displayof = window.focus_get
    opacity = []
    view.dialog.is_primary_content_mounted = lambda: True
    view.dialog.primary_surface_host = type("Host", (), {"set_opacity": lambda _, lease, value: opacity.append(value)})()
    view.dialog.primary_surface_lease = object()
    surface = BaseResultSurface.__new__(BaseResultSurface)
    surface.dialog = view.dialog
    surface.root = window
    surface._content_menu_posting = False
    surface._keyboard_opacity_point = None
    surface._content_context_menu = type("Menu", (), {"winfo_ismapped": lambda _: False})()
    surface.update_popup_opacity(configured_opacity)
    assert opacity == [100 if pointer_inside else configured_opacity]
    events.clear()
    presenter._paste = lambda session_id: events.append(f"paste:{session_id}")
    event = type("Event", (), {"state": 0x0004, "widget": view.dialog.root})()

    assert presenter._paste_shortcut(event, "s1") == "break"
    assert events == (["paste:s1"] if expected else [])


def test_result_ctrl_v_uses_existing_paste_intent_before_focus_projection_updates() -> None:
    presenter, events = presenter_with_selection("synthetic selection")
    view = presenter._views["s1"]
    view.popup_control = None
    control = presenter._popup_control("s1", view)
    control.observe_focus(PopupControlRegistered())
    control.observe_focus(PopupControlShown())
    event = type("Event", (), {"state": 0x0004, "widget": view.dialog.root})()

    assert not control.focused_inside
    assert presenter._paste_shortcut(event, "s1") == "break"
    assert presenter._paste_shortcut(event, "s1") == "break"

    commands = [item for item in events if isinstance(item, PasteResult)]
    assert len(commands) == 1
    assert (commands[0].session_id, commands[0].text) == ("s1", "synthetic selection")
    assert "focus" not in events


@pytest.mark.parametrize("mode", ["reading", "editing", "follow_up", "external_focus", "toolkit_blur"])
def test_focused_result_context_only_reads_the_current_readonly_popup(mode) -> None:
    presenter, _ = presenter_with_selection("selected result")
    view = presenter._views["s1"]
    view.last_snapshot = SessionSnapshot("s1", 1, SessionStatus.COMPLETED, "a", "Action", "model")
    view.step_id = "result-step"
    view.content = "full result"
    view.surface.body_editable = mode == "editing"
    view.surface.follow_up_visible = mode == "follow_up"
    view.dialog.native_foreground = mode != "external_focus"
    if mode == "toolkit_blur":
        view.dialog.root.focus_get = lambda: None

    result = presenter.focused_result_context("s1")

    if mode == "reading":
        assert result == ActiveWorkflowContext("s1", "result-step", "full result", "selected result")
    else:
        assert result is None


def test_ctrl_v_pastes_only_for_active_popup() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

        def focus_get(self):
            return self

        def winfo_toplevel(self):
            return self

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    presenter._paste = lambda session_id: events.append(f"paste:{session_id}")

    presenter._register_view("s1", view)
    result = view.dialog.root.bindings["<Control-v>"](None)

    assert result == "break"
    assert events == ["paste:s1"]

    events.clear()
    presenter._popup_control("s1", view).observe_focus(PopupOwnedDialogOpened())
    result = view.dialog.root.bindings["<Control-v>"](None)

    assert result == "break"
    assert events == []


def test_ctrl_v_preserves_native_paste_in_editable_popup_fields() -> None:
    class EditableWidget:
        def winfo_class(self) -> str:
            return "Entry"

        def cget(self, option: str) -> str:
            assert option == "state"
            return "normal"

    presenter, events = presenter_with_selection(None)
    presenter._paste = lambda session_id: events.append(f"paste:{session_id}")

    result = presenter._paste_shortcut(type("Event", (), {"widget": EditableWidget()})(), "s1")

    assert result is None
    assert events == []


def test_ctrl_v_pastes_external_content_from_editable_voice_review() -> None:
    class EditableVoiceDraft:
        def winfo_class(self) -> str:
            return "Text"

        def cget(self, option: str) -> str:
            assert option == "state"
            return "normal"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.last_snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_REVIEW,
        "voice_input",
        "Voice Input",
        "",
        content="current draft",
    )
    presenter._paste = lambda session_id: events.append(f"paste:{session_id}")

    result = presenter._paste_shortcut(
        type("Event", (), {"widget": EditableVoiceDraft()})(),
        "s1",
    )

    assert result == "break"
    assert events == ["paste:s1"]


def test_voice_draft_intercepts_ctrl_v_before_the_text_widget_can_paste() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay, _callback) -> None:
            pass

    class EditableVoiceDraft:
        def winfo_class(self) -> str:
            return "Text"

        def cget(self, option: str) -> str:
            assert option == "state"
            return "normal"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    view.last_snapshot = SessionSnapshot(
        "s1", 1, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "model",
        content="reviewed text",
    )
    presenter._paste = lambda session_id: events.append(f"paste:{session_id}")

    presenter._register_view("s1", view)
    result = view.surface.voice_draft_paste_callback(
        type("Event", (), {"state": 0x0004, "widget": EditableVoiceDraft()})()
    )

    assert result == "break"
    assert events == ["paste:s1"]


def test_popup_content_ctrl_c_uses_one_typed_copy_route() -> None:
    class ShortcutRoot:
        def bind(self, _sequence, _callback, add=None) -> None:
            pass

    class Lifecycle:
        def schedule(self, _delay, _callback) -> None:
            pass

    presenter, events = presenter_with_selection("chosen")
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    presenter._copy = lambda session_id: events.append(f"copy:{session_id}")

    presenter._register_view("s1", view)
    result = view.surface.copy_shortcut_callback(
        type("Event", (), {"state": 0x0004})()
    )

    assert result == "break"
    assert events == ["copy:s1"]


def test_voice_capture_surface_context_projects_semantic_follow_up_intent() -> None:
    presenter, _events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.last_snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_REVIEW,
        "voice_input",
        "Voice Input",
        "model",
    )
    view.surface.selection_range = lambda: (2, 4)

    view.surface.follow_up_visible = True

    assert presenter.voice_capture_surface_context("s1") == VoiceCaptureSurfaceContext(
        "s1",
        follow_up_requested=True,
        selection=(2, 4),
    )


def test_ctrl_enter_switches_voice_draft_mode_without_changing_ctrl_v_paste_intent() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

        def focus(self, _widget) -> None:
            pass

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    view.surface.content_text = object()
    view.last_snapshot = SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_REVIEW,
        "voice_input",
        "Voice Input",
        "",
        content="current draft",
    )

    presenter._register_view("s1", view)
    result = view.dialog.root.bindings["<Control-Return>"](
        type("Event", (), {"state": 0x0004})(),
    )

    assert result == "break"
    assert view.projection_state.voice_draft_editing is False
    assert events[-2:] == ["voice-editor:False", "voice-mode:False"]

    class VoiceDraftWidget:
        def winfo_class(self) -> str:
            return "Text"

        def cget(self, option: str) -> str:
            assert option == "state"
            return "normal" if view.voice_draft_editing else "disabled"

    presenter._paste = lambda session_id: events.append(f"paste:{session_id}")
    paste_event = type("Event", (), {"state": 0x0004, "widget": VoiceDraftWidget()})()

    assert view.dialog.root.bindings["<Control-v>"](paste_event) == "break"
    assert events[-1] == "paste:s1"

    assert view.dialog.root.bindings["<Control-Return>"](
        type("Event", (), {"state": 0x0004})(),
    ) == "break"
    paste_count = events.count("paste:s1")
    assert view.dialog.root.bindings["<Control-v>"](paste_event) == "break"
    assert events.count("paste:s1") == paste_count + 1


def test_voice_draft_snapshot_keeps_the_selected_reading_mode() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    target = PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_REVIEW,
        "voice_input",
        "Voice Input",
        "",
        content="old draft",
        voice_origin=VoiceOrigin(target, "old draft", 0),
    )
    current = replace(
        previous,
        revision=2,
        content="updated draft",
        voice_origin=VoiceOrigin(target, "updated draft", 1),
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.projection_state = replace(view.projection_state, voice_draft_editing=False)

    presenter._apply(current)

    assert "voice-content:updated draft" in events
    assert "voice-editor:False" in events
    assert events.index("voice-content:updated draft") < events.index("voice-editor:False")
    assert view.projection_state.voice_draft_editing is False


def test_finalized_voice_insertion_projects_its_caret_endpoint_once() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    target = PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)
    previous = SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_FINALIZING,
        "voice_input",
        "Voice Input",
        "",
        content="hello world",
        voice_origin=VoiceOrigin(target, "hello world", 0),
    )
    insertion = VoiceDraftInsertion(1, 6, 12)
    finalized = replace(
        previous,
        revision=2,
        status=SessionStatus.VOICE_REVIEW,
        content="hello ClipAI",
        voice_origin=VoiceOrigin(target, "hello ClipAI", 1, insertion),
    )
    view.revision = previous.revision
    view.last_snapshot = previous
    view.dialog.lifecycle.schedule = lambda _delay, _callback: "scheduled"

    presenter._apply(finalized)
    presenter._apply(replace(finalized, revision=3, status_text="Ready"))
    next_draft_insertion = VoiceDraftInsertion(4, 0, 4)
    presenter._apply(replace(
        finalized,
        revision=4,
        content="next",
        voice_origin=VoiceOrigin(target, "next", 1, next_draft_insertion),
    ))

    assert events.count("voice-caret:12") == 1
    assert events.count("voice-caret:4") == 1
    assert view.projection_state.applied_voice_insertion_revision == 4


def test_voice_draft_ack_does_not_overwrite_a_newer_local_mutation() -> None:
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    target = PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)
    local = {"text": "a", "on_changed": None}

    def render_editable(text, on_changed, *, caret_offset=None) -> None:
        local["text"] = text
        local["on_changed"] = on_changed

    view.surface.set_editable_content = render_editable
    initial = SessionSnapshot(
        "s1",
        1,
        SessionStatus.VOICE_REVIEW,
        "voice_input",
        "Voice Input",
        "",
        content="a",
        voice_origin=VoiceOrigin(target, "a", 0),
    )
    presenter._apply(initial)

    local["text"] = "ab"
    local["on_changed"]("ab")
    local["text"] = "abc"
    acknowledgement = replace(
        initial,
        revision=2,
        content="ab",
        voice_origin=VoiceOrigin(target, "ab", 1),
    )

    presenter._apply(acknowledgement)

    assert local["text"] == "abc"


def test_ctrl_e_toggles_pin_for_active_popup() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    class CtrlWithNumLockEvent:
        state = 0x0004 | 0x0008

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()

    presenter._register_view("s1", view)
    result = view.dialog.root.bindings["<Control-e>"](CtrlWithNumLockEvent())

    assert result == "break"
    assert events == ["pin:toggled", TogglePin("s1")]

    events.clear()
    presenter._popup_control("s1", view).observe_focus(PopupOwnedDialogOpened())
    result = view.dialog.root.bindings["<Control-e>"](CtrlWithNumLockEvent())

    assert result == "break"
    assert events == []


def test_popup_shortcuts_ignore_alt_modified_global_chords() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    class CtrlAltEvent:
        state = 0x0004 | 0x0008 | 0x00020000

    class CtrlShiftEvent:
        state = 0x0004 | 0x0001

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()
    presenter._toggle_speech = lambda _session_id: events.append("speech:toggled")
    presenter._copy = lambda _session_id: events.append("copied")
    presenter._archive = lambda _session_id: events.append("archived")

    presenter._register_view("s1", view)

    for event in (CtrlAltEvent(), CtrlShiftEvent()):
        for shortcut in ("<Control-e>", "<Control-q>", "<Control-c>", "<Control-s>"):
            assert view.dialog.root.bindings[shortcut](event) == "break"

    assert events == []


def test_double_clicking_popup_header_toggles_pin() -> None:
    class ShortcutRoot:
        def __init__(self) -> None:
            self.bindings = {}

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

    class Lifecycle:
        def schedule(self, _delay_ms, _callback) -> str:
            return "scheduled"

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.root = ShortcutRoot()
    view.dialog.lifecycle = Lifecycle()

    presenter._register_view("s1", view)
    result = view.surface.header_double_click_callback(None)

    assert result == "break"
    assert events == ["pin:toggled", TogglePin("s1")]


def test_workflow_context_projects_selection_and_displayed_step() -> None:
    presenter, _events = presenter_with_selection("selected")
    presenter._views["s1"].content = "full result"
    presenter._views["s1"].step_id = "step-1"
    context = presenter.workflow_context("s1")
    assert context.workflow_id == "s1"
    assert context.step_id == "step-1"
    assert context.content == "full result"
    assert context.selected_text == "selected"


def test_voice_review_projects_its_draft_as_workflow_context() -> None:
    presenter, _events = presenter_with_selection("selected")
    view = presenter._views["s1"]
    view.content = "voice draft"
    view.step_id = None
    view.last_snapshot = SessionSnapshot("s1", 1, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "", content="voice draft")

    context = presenter.workflow_context("s1")

    assert context is not None
    assert context.step_id == "voice-origin"
    assert context.content == "voice draft"


def test_native_close_request_immediately_excludes_popup_content_and_emits_close_intent() -> None:
    presenter, events = presenter_with_selection("selected")
    presenter._views["s1"].content = "full result"
    presenter._views["s1"].step_id = "step-1"

    presenter._request_close("s1")
    presenter._copy("s1")
    presenter._send_text_command("s1", CopyResult)

    assert events == [CloseSession("s1")]
    assert presenter.workflow_context("s1") is None


def test_shortcut_guide_holds_and_restores_the_original_popup_focus() -> None:
    class Guide:
        def show_shortcut_guide(self, _snapshot) -> None:
            events.append("guide:show")

        def close_shortcut_guide(self) -> None:
            events.append("guide:close")

    class Lifecycle:
        def schedule(self, _delay_ms, callback) -> str:
            callback()
            return "restore-focus"

        def focus(self) -> None:
            events.append("focus")

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    view.dialog.lifecycle = Lifecycle()
    presenter._modals = Guide()
    presenter._shortcut_guide_focus_return = None

    presenter.show_shortcut_guide(object())

    assert view.surface.focused is False

    presenter.close_shortcut_guide()
    presenter._copy("s1")

    assert events[:3] == ["guide:show", "guide:close", "focus"]
    assert isinstance(events[3], CopyResult)
    assert presenter._popup_control("s1", view).focused_inside is True
    assert view.surface.focused is True


def test_shortcut_guide_does_not_restore_a_popup_that_started_closing() -> None:
    class Guide:
        def show_shortcut_guide(self, _snapshot) -> None:
            pass

        def close_shortcut_guide(self) -> None:
            events.append("guide:close")

    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    presenter._modals = Guide()
    presenter._shortcut_guide_focus_return = None

    presenter.show_shortcut_guide(object())
    view.close_requested = True
    presenter.close_shortcut_guide()

    assert events == ["guide:close"]
    assert presenter._popup_control("s1", view).focused_inside is False


def test_shortcut_guide_without_an_original_popup_does_not_force_focus() -> None:
    events = []

    class Guide:
        def show_shortcut_guide(self, _snapshot) -> None:
            events.append("guide:show")

        def close_shortcut_guide(self) -> None:
            events.append("guide:close")

    presenter = ResultDialogPresenter.__new__(ResultDialogPresenter)
    presenter._views = {}
    presenter._modals = Guide()
    presenter._shortcut_guide_focus_hold_active = False
    presenter._shortcut_guide_focus_return = None

    presenter.show_shortcut_guide(object())
    presenter.close_shortcut_guide()

    assert events == ["guide:show", "guide:close"]
    assert presenter._shortcut_guide_focus_return is None


def test_latest_paste_target_updates_visible_focus_projection() -> None:
    presenter, _events = presenter_with_selection(None)
    newer = PasteTarget("hwnd:20", 84, "Writer", "Draft", 2)

    presenter._apply_paste_target(newer)
    presenter._apply_paste_target(PasteTarget("hwnd:10", 42, "Old", "Old", 1))

    surface = presenter._views["s1"].surface
    assert surface.focused is True
    assert surface.paste_target == newer


def test_content_key_ignores_speaking_and_pin_snapshot_changes() -> None:
    snapshot = SessionSnapshot("s1", 0, SessionStatus.COMPLETED, "a", "A", "model", content="long content")
    changed_ui_state = snapshot.evolve(speaking=True, pinned=True)
    assert content_render_key(changed_ui_state) == content_render_key(snapshot)


def test_content_key_changes_for_new_content() -> None:
    snapshot = SessionSnapshot("s1", 0, SessionStatus.COMPLETED, "a", "A", "model", content="first")
    changed_content = snapshot.evolve(content="second")
    assert content_render_key(changed_content) != content_render_key(snapshot)


def test_input_reading_popup_renders_before_show_and_does_not_request_focus():
    presenter, events = presenter_with_selection(None)
    view = presenter._views.pop("s1")
    presenter._create_view = lambda sid, *, show_on_create: view
    presenter._register_view = lambda sid, current, *, focus_on_show: events.append(("focus", focus_on_show))
    view.surface.set_loading = lambda text: events.append(("loading", text))
    view.dialog.apply_external_output_visibility = lambda value: events.append(("visibility", value))
    presenter._apply(SessionSnapshot("s1", 1, SessionStatus.READING_INPUT, "a", "Action", "model", status_text="Reading input"))
    assert ("focus", False) in events
    assert events.index(("loading", "Reading input")) < events.index(("visibility", "visible_no_activate"))


@pytest.mark.parametrize("available", [False, True])
def test_recovery_requests_focus_only_when_clipboard_choice_is_available(available):
    from tests.ui.test_input_recovery import recovery_snapshot
    from ClipAI.core.models import PreparedInput, SelectionCaptureOutcome
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    snapshot = replace(recovery_snapshot(), session_id="s1")
    if not available:
        snapshot = replace(snapshot, input_recovery=replace(snapshot.input_recovery, prepared=PreparedInput(selection_outcome=SelectionCaptureOutcome(reason="unsupported"))))
    view.last_snapshot = replace(snapshot, revision=1, status=SessionStatus.READING_INPUT, input_recovery=None)
    view.dialog.lifecycle.schedule = lambda delay, callback: None
    presenter._schedule_initial_focus = lambda *_args: events.append("recovery-focus")
    presenter._apply(snapshot)
    assert ("recovery-focus" in events) is available


@pytest.mark.parametrize("focused, pinned, stale, expires", [(False, False, False, True), (True, False, False, False), (False, True, False, False), (False, False, True, False)])
def test_recovery_expiry_is_guarded_by_focus_pin_and_identity(focused, pinned, stale, expires):
    from types import SimpleNamespace
    from tests.ui.test_input_recovery import recovery_snapshot
    from ClipAI.core.commands import ExpireInputRecovery
    presenter, events = presenter_with_selection(None)
    view = presenter._views["s1"]
    jobs = []
    view.dialog.lifecycle.schedule = lambda delay, callback: jobs.append((delay, callback))
    snapshot = replace(recovery_snapshot(), session_id="s1", pinned=pinned)
    presenter._apply(snapshot)
    view.popup_control = SimpleNamespace(focused_inside=focused)
    if stale:
        view.last_snapshot = replace(snapshot, input_recovery=replace(snapshot.input_recovery, recovery_id="new"))
    expiry = next(callback for delay, callback in jobs if delay == 15000)
    expiry()
    assert (ExpireInputRecovery("s1", "choice") in events) is expires


@pytest.mark.integration
def test_reading_focus_is_visibly_bold_in_real_popup(monkeypatch) -> None:
    import tkinter.font as tkfont

    import customtkinter as ctk

    from ClipAI.services.result_processor import ResultProcessor
    from ClipAI.ui.base_dialog import PRESENTATION_TAG_FONTS
    from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec
    from ClipAI.ui.text_layout import strip_display_break_hints

    root = ctk.CTk()
    root.withdraw()
    try:
        if root.tk.call("tk", "windowingsystem") == "x11":
            # Bare Xvfb has no Microsoft JhengHei UI and can fall back to an
            # unweighted bitmap font. Use the available X11 sans face here.
            _, size, weight = PRESENTATION_TAG_FONTS["bold"]
            monkeypatch.setitem(PRESENTATION_TAG_FONTS, "bold", ("Helvetica", size, weight))
        host = PrimarySurfaceHost(root, PrimarySurfaceSpec(PopupBounds(20, 20, 400, 336)), None)
        dialog = BaseDialog(
            title="讀懂這段", width=400, height=336, master=root, show_on_create=False,
            primary_surface_host=host, primary_surface_lease=host.acquire(),
        )
        try:
            surface = BaseResultSurface(dialog)
            text = "The deadline stayed the same. **What changed\nwas the scope.**\n\n整句就是：期限不變，範圍有變。"
            result = ResultProcessor().process(text)
            surface.set_presentation_document(result.document)
            widget = surface.content_text._textbox
            assert "**" not in widget.get("1.0", "end")
            start, end = widget.tag_ranges("bold")
            assert strip_display_break_hints(widget.get(start, end)) == "What changed\nwas the scope."
            assert tkfont.Font(root=widget, font=widget.tag_cget("bold", "font")).actual("weight") == "bold"
        finally:
            dialog.close()
    finally:
        root.destroy()


@pytest.mark.integration
def test_removed_word_has_real_strikethrough_in_popup() -> None:
    import customtkinter as ctk

    from ClipAI.app.config_loader import load_config_bundle
    from ClipAI.services.result_processor import ResultProcessor
    from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec
    from ClipAI.ui.text_layout import strip_display_break_hints

    root = ctk.CTk()
    root.withdraw()
    try:
        host = PrimarySurfaceHost(root, PrimarySurfaceSpec(PopupBounds(20, 20, 400, 336)), None)
        dialog = BaseDialog(
            title="英文改善建議", width=400, height=336, master=root, show_on_create=False,
            primary_surface_host=host, primary_surface_lease=host.acquire(),
        )
        try:
            surface = BaseResultSurface(dialog)
            bundle = load_config_bundle()
            text = (
                "## Full Rewrite\n\nWe **discussed** the budget yesterday.\n\n"
                "## Key Improvements\n\n"
                "1. 原句：We discussed about the budget yesterday.\n"
                "  改句：We discussed the budget yesterday.\n"
                "  原因：discuss 可以直接接討論的主題。\n\n"
                "## Useful Patterns\n\n- discuss + 主題"
            )
            result = ResultProcessor(bundle.output_profiles).process(text, "english_improvement")
            surface.set_presentation_document(result.document)
            widget = surface.content_text._textbox
            start, end = widget.tag_ranges("strikethrough")
            assert strip_display_break_hints(widget.get(start, end)) == "about"
            assert widget.tk.getboolean(widget.tag_cget("strikethrough", "overstrike"))
            assert not widget.tag_ranges("bold")
        finally:
            dialog.close()
    finally:
        root.destroy()


@pytest.mark.integration
def test_real_copy_button_previews_then_commits_once_and_cancels():
    import tkinter as tk
    import customtkinter as ctk
    from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec

    root = ctk.CTk()
    root.withdraw()
    try:
        host = PrimarySurfaceHost(root, PrimarySurfaceSpec(PopupBounds(20, 20, 400, 336)), None)
        dialog = BaseDialog(
            title="Copy", width=400, height=336, master=root, show_on_create=False,
            primary_surface_host=host, primary_surface_lease=host.acquire(),
        )
        try:
            surface = BaseResultSurface(dialog)
            calls = []
            surface.standard_actions.configure(on_copy=lambda: calls.append("short"))
            surface.bind_copy_choices(lambda step, rewrite: calls.append((step, rewrite)))
            button = surface._action_buttons["copy"]
            button.set_step("i1")
            dialog.show()
            root.update()
            tk.Misc.focus_force(button)
            root.update()
            assert "按住" in button.tooltip.text
            assert surface._content_context_menu.index("end") == 1
            x = button.winfo_rootx() + 10
            y = button.winfo_rooty() + 10

            def mouse(sequence, position=x):
                button._canvas.event_generate(sequence, x=10, y=10, rootx=position, rooty=y)

            def hold():
                mouse("<ButtonPress-1>")
                elapsed = tk.BooleanVar(root)
                root.after(410, lambda: elapsed.set(True))
                root.wait_variable(elapsed)
                root.update_idletasks()
                assert [label.cget("text") for label in button._stops] == ["複製全部", "只複製成稿"]
                slider = button._slider
                assert 0 <= slider.winfo_x() <= surface.root.winfo_width() - slider.winfo_width()
                assert button._preview == -1

            mouse("<ButtonPress-1>")
            assert not calls
            mouse("<ButtonRelease-1>")
            assert calls == ["short"]
            hold()
            mouse("<ButtonRelease-1>")
            assert calls == ["short"]
            for index in (0, 1):
                hold()
                stop = button._stops[index]
                target = stop.winfo_rootx() + stop.winfo_width() // 2
                mouse("<B1-Motion>", target)
                assert button._preview == index and len(calls) == index + 1
                mouse("<ButtonRelease-1>", target)
                mouse("<ButtonRelease-1>", target)
                assert calls[-1] == ("i1", bool(index))
            assert len(calls) == 3
            hold()
            button.event_generate("<Escape>")
            mouse("<ButtonRelease-1>", x + 42)
            assert not button.gesture_active and len(calls) == 3
            button.event_generate("<Down>")
            button.event_generate("<Right>")
            assert button._preview == 1 and len(calls) == 3
            button.event_generate("<Return>")
            assert calls == ["short", ("i1", False), ("i1", True), ("i1", True)]
            button.event_generate("<Down>")
            tk.Misc.focus_force(surface.content_text._textbox)
            root.update()
            assert not button.gesture_active
            hold()
            button.set_step("i2")
            mouse("<ButtonRelease-1>", x + 42)
            assert not button.gesture_active and len(calls) == 4
            mouse("<ButtonPress-1>")
            button.event_generate("<Control-c>")
            mouse("<ButtonRelease-1>")
            assert not button.gesture_active and len(calls) == 4
            mouse("<ButtonPress-1>")
            surface.set_standard_action_enabled("copy", False)
            mouse("<ButtonRelease-1>")
            assert not button.gesture_active and len(calls) == 4
        finally:
            dialog.close()
    finally:
        for job in root.tk.call("after", "info"):
            root.after_cancel(job)
        root.destroy()


@pytest.mark.integration
def test_real_popup_alpha_tracks_hover_keyboard_editing_and_voice(monkeypatch) -> None:
    import tkinter as tk

    import customtkinter as ctk
    from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec

    root = ctk.CTk()
    root.withdraw()
    host = None
    try:
        host = PrimarySurfaceHost(root, PrimarySurfaceSpec(PopupBounds(20, 20, 400, 336)), None)
        dialog = BaseDialog(
            title="Reading", width=400, height=336, show_on_create=False,
            primary_surface_host=host, primary_surface_lease=host.acquire(),
        )
        surface = BaseResultSurface(dialog)
        surface.set_content_chunks([("Reading sample", "body")])
        dialog.show()
        root.update()
        window = host.window
        x, y = window.winfo_rootx(), window.winfo_rooty()
        pointer = [x - 5, y - 5]
        monkeypatch.setattr(window, "winfo_pointerxy", lambda: tuple(pointer))
        tk.Misc.focus_force(surface.content_text._textbox)
        root.update()
        focused = window.focus_displayof()

        def render(**kwargs):
            surface.update_popup_opacity(75, **kwargs)
            return window.attributes("-alpha")

        assert render() == 0.75
        pointer[:] = [x + 15, y + 15]
        assert render() == 1.0
        pointer[:] = [x + 25, y + 100]
        assert render() == 1.0
        assert window.focus_displayof() is focused

        pointer[:] = [x - 5, y - 5]
        assert render() == 0.75
        surface.content_text._textbox.event_generate("<KeyPress-a>")
        root.update()
        assert render() == 1.0
        pointer[0] -= 1
        assert render() == 0.75

        surface.set_editable_content("Draft", lambda _text: None)
        surface.set_voice_draft_editing(True)
        assert render() == 1.0
        surface.set_voice_draft_editing(False)
        assert render(capturing=True) == 1.0
        assert render(owned_dialog=True) == 1.0
        assert render() == 0.75
    finally:
        if host is not None:
            host.close()
        root.destroy()


@pytest.mark.integration
def test_real_result_edit_preserves_selection_and_inserts_at_frozen_range() -> None:
    import customtkinter as ctk

    from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec
    from ClipAI.ui.base_dialog import canonical_caret_to_widget_offset

    root = ctk.CTk()
    root.withdraw()
    host = None
    try:
        host = PrimarySurfaceHost(root, PrimarySurfaceSpec(PopupBounds(20, 20, 400, 336)), None)
        dialog = BaseDialog(
            title="Edit", width=400, height=336, show_on_create=False,
            primary_surface_host=host, primary_surface_lease=host.acquire(),
        )
        surface = BaseResultSurface(dialog)
        canonical = "First line 🙂\n選取這段\n" + "Long line for scroll testing\n" * 60
        surface.set_content_chunks([(canonical, "body")])
        dialog.show()
        root.update()
        box = surface.content_text
        display_line = box.get("2.0", "2.end")
        display_end = f"2.{canonical_caret_to_widget_offset(display_line, 2)}"
        box.tag_add("sel", "2.0", display_end)
        box.mark_set("insert", display_end)
        box.yview_moveto(0.35)
        scroll = box.yview()[0]
        assert surface.selected_text() == "選取"

        changes = []
        surface.configure_edit_action(lambda: surface.begin_result_editing(changes.append))
        surface._edit_button.invoke()
        assert surface.body_editable
        assert surface.selected_text() == "選取"
        assert box.index("insert") == "2.2"
        assert box.yview()[0] == pytest.approx(scroll, abs=0.025)
        assert surface.semantic_content() == canonical
        assert changes == []

        start, end = surface.selection_range()
        box.mark_set("insert", "3.0")
        surface.insert_body_dictation(start, end, "新的")
        root.update()
        expected = canonical.replace("選取", "新的", 1)
        assert surface.semantic_content() == expected
        assert changes == [expected]

        surface.show_follow_up()
        surface.follow_entry.insert(0, "🙂word")
        surface.follow_entry.select_range(2, 6)
        start, end = surface.follow_up_selection()
        assert (start, end) == (1, 5)
        surface.follow_entry.icursor(0)
        surface.insert_follow_up_dictation(start, end, "問題")
        assert surface.follow_entry.get() == "🙂問題"
    finally:
        if host is not None:
            host.close()
        root.destroy()
