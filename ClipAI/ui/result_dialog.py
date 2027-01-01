from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import queue
import logging
import threading
from time import monotonic
import tkinter as tk
import uuid
import webbrowser

import customtkinter as ctk

from ClipAI.core.models import ExternalWindowRef, PopupOpacityState, ShortcutOutputSettingsState, SpeechSpeed, SpeechSpeedState, SpeechTarget
from ClipAI.core.commands import ConfirmInlineDictation, CopyInlineDictation, ExpireInputRecovery, UseWorkflowClipboard, ArchiveResult, CloseSession, CopyResult, FollowUp, NavigateWorkflowBack, PasteResult, RefineVoiceDraftInPlace, RegenerateResult, StartPopupVoiceCapture, StopVoiceCapture, SubmitActionFeedback, SubmitContextualQuestion, TogglePin, ToggleSpeech, UpdateVoiceDraft, WorkflowAttentionCompleted
from ClipAI.core.models import ActiveWorkflowContext, EntryPanelSnapshot, FeedbackOutcome, InlineInputMode, ManagedUpdatePresentation, OutputOperationResult, PasteOutcome, PasteTarget, PersonalStyleState, PopupBounds, ProviderSettingsState, ShortcutGuideSnapshot, WorkflowAttention
from ClipAI.core.ports import DisplayMetricsReader, KeyboardStateReader, NativeWindowSurface, PointerPressReader, RuntimeActivityReader
from ClipAI.core.popup_presentation import PopupPresentationModel, project_popup_presentation
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.core.workflow_view_projection import (
    AppendContent, Flash, InsertFollowUp, RenderPopup, ScheduleRecoveryExpiry,
    SetContent, SetEditableContent, SetLoading, SetPresentation, SetVoiceDraftEditing,
    SetVoiceDraftRevision, ShowActionMessage, ViewEffect, WorkflowViewOp, WorkflowViewState,
    displayed_step_id, project_workflow_view,
)
from ClipAI.core.voice import InlineDictationView, PopupDictationTarget, VoiceCapabilityPhase, VoiceCaptureAdmission, VoiceCaptureId, VoiceCapturePhase, VoiceCaptureSurfaceContext, VoiceProjection
from ClipAI.ui.base_dialog import BaseDialog, BaseResultSurface
from ClipAI.ui.dialog_lifecycle import cancel_widget_timers, owned_window_is_open
from ClipAI.ui.ime_composition import install_ime_composition_font
from ClipAI.ui.popup_control import PopupControl, PopupControlRegistered, PopupControlShown, PopupForegroundPolled, PopupInsidePointerPressed, PopupOutsideFocusRequested, PopupOutsidePointerPressed, PopupOwnedDialogClosed, PopupOwnedDialogOpened, PopupProjectionContext, ToolkitFocusEntered
from ClipAI.ui.popup_layout import PopupLayoutPolicy
from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceLease, PrimarySurfaceSpec
from ClipAI.ui.unified_entry_panel import UnifiedEntryPanelDialog
from ClipAI.ui.inline_dictation_owner import InlineDictationInterfaceOwner
from ClipAI.ui.voice_visuals import project_inline_visuals
from ClipAI.ui.raster_resources import TkRasterResources
from ClipAI.ui.owned_modals import OwnedModalRegistry
from ClipAI.ui.result_view_standby import ResultViewStandby, StandbyBuild, StandbyOutcome, StandbyUiState
from ClipAI.ui.ui_thread_gc import UiThreadGarbageCollector

_LOGGER = logging.getLogger("clipai.ui.result_dialog")


# Windows Tk maps Num Lock to Mod1 (0x0008), while physical Alt uses
# the separate 0x00020000 state bit. Lock states must not disable Ctrl shortcuts.
_POPUP_LOCK_MODIFIERS = 0x0002 | 0x0008 | 0x0010
_POPUP_SHORTCUT_ALLOWED_MODIFIERS = _POPUP_LOCK_MODIFIERS | 0x0004


def _voice_status_word(
    phase: VoiceCapturePhase | None,
    *,
    silence_detected: bool,
) -> str:
    if phase is VoiceCapturePhase.CANCEL_REQUESTED:
        return "取消中"
    if phase in {
        VoiceCapturePhase.STOP_REQUESTED,
        VoiceCapturePhase.FINALIZING,
    }:
        return "整理"
    if phase is None:
        return "語音"
    if silence_detected:
        return "無聲"
    return "聆聽"


@dataclass
class _SessionView:
    dialog: BaseDialog
    surface: BaseResultSurface
    revision: int = -1
    speaking: bool = False
    content: str = ""
    step_id: str | None = None
    popup_control: PopupControl | None = None
    projection_state: WorkflowViewState = field(default_factory=WorkflowViewState)
    close_requested: bool = False
    last_snapshot: SessionSnapshot | None = None
    voice_draft_revision: int = 0
    awaiting_initial_focus: bool = False
    view_requested_at: float | None = None
    build_ms: int = 0
    bind_ms: int = 0
    standby_outcome: StandbyOutcome = "disabled"
    standby_age_ms: int | None = None
    body_field_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    follow_up_field_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    result_was_edited: bool = False
    follow_up_bound: bool = False
    inline_dictation_id: str = ""
    inline_dictation_view: InlineDictationView | None = None


@dataclass(frozen=True)
class _UnboundResultView:
    dialog: BaseDialog
    surface: BaseResultSurface


@dataclass
class _PrimaryEntrySurface:
    dialog: UnifiedEntryPanelDialog
    host: PrimarySurfaceHost
    panel_lease: PrimarySurfaceLease
    workflow_id: str | None = None


class LatestSnapshotMailbox:
    """Keep only the highest pending revision for each Workflow."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: dict[str, SessionSnapshot] = {}

    def put(self, snapshot: SessionSnapshot) -> None:
        with self._lock:
            current = self._latest.get(snapshot.session_id)
            if current is None or snapshot.revision > current.revision:
                self._latest[snapshot.session_id] = snapshot

    def drain(self) -> tuple[SessionSnapshot, ...]:
        with self._lock:
            latest, self._latest = self._latest, {}
        return tuple(latest.values())


class ResultDialogPresenter:
    _standby: ResultViewStandby[_UnboundResultView] | None = None
    """One persistent Tk root that renders any number of session Toplevels."""

    def __init__(
        self,
        display_metrics: DisplayMetricsReader | None = None,
        layout_policy: PopupLayoutPolicy | None = None,
        pointer_press_reader: PointerPressReader | None = None,
        native_window_surface: NativeWindowSurface | None = None,
        key_state_reader: KeyboardStateReader = lambda _token: None,
        focus_transition_diagnostics: bool = False,
        voice_projection: VoiceProjection | None = None,
        speech_speed: SpeechSpeedState | None = None,
        application_version: str = "development",
        github_url: str = "https://github.com/yomingpan/clipai",
        runtime_activity: RuntimeActivityReader | None = None,
        result_popup_standby: bool = False,
        popup_opacity: PopupOpacityState | None = None,
    ) -> None:
        self._speech_speed = speech_speed
        self._popup_opacity = popup_opacity
        self._root = ctk.CTk()
        self._root.withdraw()
        self._raster_resources = TkRasterResources(self._root)
        self._updates = LatestSnapshotMailbox()
        self._output_updates: queue.Queue[OutputOperationResult] = queue.Queue()
        self._paste_target_updates: queue.Queue[PasteTarget | None] = queue.Queue()
        self._attention_updates: queue.Queue[WorkflowAttention] = queue.Queue()
        self._views: dict[str, _SessionView] = {}
        self._command_sink: Callable[[object], None] = lambda _command: None
        self._stopping = False
        self._destroyed = False
        self._tick_job: str | None = None
        self._paste_target: PasteTarget | None = None
        self._display_metrics = display_metrics
        self._layout_policy = layout_policy or PopupLayoutPolicy()
        self._pointer_press_reader = pointer_press_reader
        self._native_window_surface = native_window_surface
        self._key_state_reader = key_state_reader
        self._focus_transition_diagnostics = focus_transition_diagnostics
        self._modals = OwnedModalRegistry(
            self._root, lambda command: self._command_sink(command), native_window_surface,
            version=application_version, github_url=github_url,
        )
        self._entry_panel_dialog: UnifiedEntryPanelDialog | None = None
        self._primary_entry_surface: _PrimaryEntrySurface | None = None
        self._shortcut_guide_focus_hold_active = False
        self._shortcut_guide_focus_return: tuple[str, _SessionView] | None = None
        self._inline_presenter = InlineDictationInterfaceOwner(
            self._root, lambda command: self._command_sink(command),
            native_window_surface=native_window_surface,
            display_metrics=display_metrics,
        )
        self._voice_projection = voice_projection
        if result_popup_standby and runtime_activity is not None:
            self._standby = ResultViewStandby(
                enabled=True, activity=runtime_activity,
                read_ui=self._read_standby_ui, start_build=self._start_standby_build,
            )

    def set_command_sink(self, sink: Callable[[object], None]) -> None:
        self._command_sink = sink

    def open_inline_dictation(
        self, interaction_id: str = "", mode: InlineInputMode = "choice",
        *, popup_workflow_id: str | None = None,
    ) -> None:
        if popup_workflow_id is None:
            self._inline_presenter.open_inline_dictation(interaction_id, mode)
            return
        view = self._interactive_view(popup_workflow_id)
        if view is not None:
            self._inline_presenter.close_inline_dictation()
            view.inline_dictation_id = interaction_id
            view.inline_dictation_view = None

    def present_inline_dictation(self, projection: InlineDictationView) -> None:
        for view in self._views.values():
            if view.inline_dictation_id and view.inline_dictation_id == projection.interaction_id:
                if projection.phase == "closed":
                    self.close_inline_dictation(interaction_id=projection.interaction_id)
                    if projection.message:
                        notice = project_inline_visuals(projection)
                        view.surface.show_action_message(notice.panel_title, 3000)
                else:
                    view.inline_dictation_view = projection
                    if view.last_snapshot is not None:
                        self._configure_voice_control(view.last_snapshot, view)
                return
        self._inline_presenter.present_inline_dictation(projection)

    def close_inline_dictation(self, *, interaction_id: str = "") -> None:
        for view in self._views.values():
            if view.inline_dictation_id and (not interaction_id or view.inline_dictation_id == interaction_id):
                view.inline_dictation_id = ""
                view.inline_dictation_view = None
                if view.last_snapshot is not None:
                    self._configure_voice_control(view.last_snapshot, view)
        self._inline_presenter.close_inline_dictation(interaction_id=interaction_id)

    def workflow_context(self, workflow_id: str) -> ActiveWorkflowContext | None:
        view = self._interactive_view(workflow_id)
        if view is None:
            return None
        content = view.surface.semantic_content() if view.result_was_edited else view.content
        if not content.strip():
            return None
        if view.step_id is None:
            if view.last_snapshot is None or view.last_snapshot.status is not SessionStatus.VOICE_REVIEW:
                return None
            step_id = "voice-origin"
        else:
            step_id = view.step_id
        return ActiveWorkflowContext(
            workflow_id,
            step_id,
            content,
            view.surface.selected_text(),
        )

    def focused_result_context(self, workflow_id: str) -> ActiveWorkflowContext | None:
        view = self._interactive_view(workflow_id)
        if (
            view is None
            or view.last_snapshot is None
            or view.last_snapshot.status is not SessionStatus.COMPLETED
            or view.last_snapshot.active_invocation_id is not None
            or view.surface.body_editable
            or view.surface.follow_up_visible
            or not self._popup_control(workflow_id, view).accepts_result_keyboard_action()
        ):
            return None
        return self.workflow_context(workflow_id)

    def voice_capture_surface_context(self, workflow_id: str) -> VoiceCaptureSurfaceContext | None:
        view = self._interactive_view(workflow_id)
        if view is None or view.last_snapshot is None:
            return None
        selection = (
            view.surface.selection_range()
            if view.last_snapshot.status is SessionStatus.VOICE_REVIEW
            else None
        )
        return VoiceCaptureSurfaceContext(
            workflow_id,
            follow_up_requested=view.surface.follow_up_visible,
            selection=selection,
            inline_body_focused=view.surface.body_editor_focused(),
        )

    def freeze_popup_dictation_target(self, admission: VoiceCaptureAdmission) -> PopupDictationTarget | None:
        workflow_id = admission.workflow_id
        view = self._interactive_view(workflow_id) if workflow_id is not None else None
        if workflow_id is None or view is None or view.last_snapshot is None:
            return None
        surface = view.surface
        if admission.kind == "follow_up":
            if not surface.follow_up_visible:
                self._show_follow_up(workflow_id)
            start, end = surface.follow_up_selection()
            return PopupDictationTarget(
                workflow_id, "follow_up", view.follow_up_field_id, surface.follow_entry.get(), start, end,
                step_id=view.step_id,
            )
        if admission.kind == "popup_editor":
            if not surface.body_editable and view.last_snapshot.status is SessionStatus.VOICE_REVIEW:
                self._toggle_popup_editing(workflow_id)
            if surface.body_editable:
                start, end = surface.selection_range()
                return PopupDictationTarget(
                    workflow_id, "body", view.body_field_id, surface.semantic_content(), start, end,
                    step_id=view.step_id,
                    draft_revision=view.voice_draft_revision if view.last_snapshot.status is SessionStatus.VOICE_REVIEW else None,
                )
        return None

    def insert_popup_dictation(self, target: PopupDictationTarget, text: str) -> bool:
        view = self._interactive_view(target.workflow_id)
        if view is None or view.last_snapshot is None or view.last_snapshot.active_invocation_id is not None:
            return False
        surface = view.surface
        if target.field == "follow_up":
            entry = surface.follow_entry
            if (
                view.follow_up_field_id != target.field_id or not surface.follow_up_visible
                or entry.get() != target.text
            ):
                return False
            surface.insert_follow_up_dictation(target.start, target.end, text)
        else:
            if (
                view.body_field_id != target.field_id or not surface.body_editable
                or surface.semantic_content() != target.text
            ):
                return False
            surface.insert_body_dictation(target.start, target.end, text)
        surface.show_action_message("已插入聽寫文字", 1300)
        return True

    def set_popup_opacity(self, state: PopupOpacityState) -> None:
        self._popup_opacity = state

    def _refresh_popup_opacity(self, view: _SessionView) -> None:
        state = getattr(self, "_popup_opacity", None)
        if state is None:
            return
        owner = self._shortcut_guide_focus_return
        view.surface.update_popup_opacity(
            state.percent,
            capturing=self._in_active_voice_capture(view),
            owned_dialog=owner is not None and owner[1] is view,
        )

    def set_speech_speed(self, state: SpeechSpeedState) -> None:
        self._speech_speed = state
        for view in self._views.values():
            if view.last_snapshot is not None:
                snapshot = view.last_snapshot
                self._render_audio(view, snapshot, project_popup_presentation(snapshot, speech_speed=state))

    def _render_audio(self, view: _SessionView, snapshot: SessionSnapshot, model: PopupPresentationModel) -> None:
        if getattr(self, "_speech_speed", None) is None:
            return
        audio = model.audio

        def play(target: SpeechTarget) -> None:
            if audio is None:
                return
            operation_id = (uuid.uuid4().hex if view.speaking else
                            self._popup_control(snapshot.session_id, view).begin_output("speech"))
            if operation_id:
                self._command_sink(ToggleSpeech(snapshot.session_id, None, operation_id, target, audio.step_id))

        def speed(value: SpeechSpeed) -> None:
            if audio is not None:
                self._command_sink(audio.speed_command(
                    value, workflow_id=snapshot.session_id, speaking=view.speaking, operation_id=uuid.uuid4().hex,
                ))

        view.surface.render_audio_controls(audio, play, speed)

    def render(self, snapshot: SessionSnapshot) -> None:
        self._updates.put(snapshot)

    def present_output_operation(self, result: OutputOperationResult) -> None:
        self._output_updates.put(result)

    def present_paste_target(self, target: PasteTarget | None) -> None:
        self._paste_target_updates.put(target)

    def present_workflow_attention(self, attention: WorkflowAttention) -> None:
        self._attention_updates.put(attention)

    def present_entry_panel(self, snapshot: EntryPanelSnapshot | None) -> bool | None:
        if snapshot is None:
            primary_entry = self._primary_entry_surface
            if primary_entry is not None:
                if not primary_entry.host.restore(primary_entry.panel_lease):
                    primary_entry.host.close(primary_entry.panel_lease)
                primary_entry.dialog.close()
                self._primary_entry_surface = None
                self._entry_panel_dialog = None
                self._restore_focus_after_owned_surface()
                return
            if self._entry_panel_dialog is not None:
                self._entry_panel_dialog.close()
                self._entry_panel_dialog = None
            self._restore_focus_after_owned_surface()
            return
        if self._native_window_surface is None or self._display_metrics is None:
            return False
        self._hold_focus_for_owned_surface()
        anchor = self._owned_popup_bounds()
        if self._entry_panel_dialog is None:
            held = self._shortcut_guide_focus_return
            held_view = held[1] if held is not None else None
            host = (
                held_view.dialog.primary_surface_host
                if held_view is not None
                else None
            )
            active_lease = (
                held_view.dialog.primary_surface_lease
                if held_view is not None
                else None
            )
            if host is None or active_lease is None:
                bounds = anchor or self._layout_policy.calculate(
                    self._display_metrics.current()
                )
                host = PrimarySurfaceHost(
                    self._root,
                    PrimarySurfaceSpec(bounds),
                    self._native_window_surface,
                )
            panel_lease = host.acquire()
            dialog = UnifiedEntryPanelDialog(
                self._root,
                self._command_sink,
                self._native_window_surface,
                self._display_metrics,
                self._layout_policy,
                primary_surface_host=host,
                primary_surface_lease=panel_lease,
            )
            dialog.apply(snapshot)
            mounted = (
                host.replace(active_lease, panel_lease, dialog)
                if active_lease is not None
                else host.mount(panel_lease, dialog)
            )
            if not mounted:
                dialog.close()
                if active_lease is None:
                    host.close()
                self._restore_focus_after_owned_surface()
                return False
            self._entry_panel_dialog = dialog
            self._primary_entry_surface = _PrimaryEntrySurface(
                dialog,
                host,
                panel_lease,
            )
            if active_lease is None:
                shown = (
                    host.apply_visibility("visible_no_activate")
                    if snapshot.status == "preparing" else host.show(panel_lease)
                )
                if not shown:
                    self.present_entry_panel(None)
                    return False
            dialog.reveal()
            return True
        self._entry_panel_dialog.show(snapshot, anchor=anchor)
        return True

    def transition_entry_panel_to_popup(
        self,
        panel_id: str,
        workflow_id: str,
    ) -> None:
        """Keep the Panel visible until its admitted Popup is ready to replace it."""
        dialog = self._entry_panel_dialog
        if dialog is None:
            return
        primary_entry = getattr(self, "_primary_entry_surface", None)
        if primary_entry is not None and dialog.presents(panel_id):
            primary_entry.workflow_id = workflow_id

    def handoff_entry_panel_focus(self, panel_id: str, target: ExternalWindowRef) -> bool:
        entry = self._primary_entry_surface
        if entry is None or not entry.dialog.presents(panel_id):
            return False
        if not entry.host.handoff_foreground(entry.panel_lease, target):
            return False
        self.present_entry_panel(None)
        return True

    def show_provider_settings(self, state: ProviderSettingsState) -> None:
        self._modals.show_provider_settings(state)

    def show_shortcut_output_settings(self, state: ShortcutOutputSettingsState) -> None:
        self._hold_focus_for_owned_surface()
        self._modals.show_shortcut_output_settings(state)

    def set_shortcut_output_settings(self, state: ShortcutOutputSettingsState) -> None:
        self._modals.set_shortcut_output_settings(state)

    def close_shortcut_output_settings(self) -> None:
        self._modals.close_shortcut_output_settings()
        self._restore_focus_after_owned_surface()

    def set_provider_settings(self, state: ProviderSettingsState) -> None:
        self._modals.set_provider_settings(state)

    def close_provider_settings(self) -> None:
        self._modals.close_provider_settings()

    def show_personal_styles(self, state: PersonalStyleState) -> None:
        self._modals.show_personal_styles(state)

    def set_personal_styles(self, state: PersonalStyleState) -> None:
        self._modals.set_personal_styles(state)

    def close_personal_styles(self) -> None:
        self._modals.close_personal_styles()

    def show_shortcut_guide(self, snapshot: ShortcutGuideSnapshot) -> None:
        self._hold_focus_for_shortcut_guide()
        self._modals.show_shortcut_guide(snapshot)

    def set_shortcut_guide(self, snapshot: ShortcutGuideSnapshot) -> None:
        self._modals.set_shortcut_guide(snapshot)

    def close_shortcut_guide(self) -> None:
        self._modals.close_shortcut_guide()
        self._restore_focus_after_shortcut_guide()

    def show_voice_setup(self) -> None:
        self._modals.show_voice_setup()

    def close_voice_setup(self) -> None:
        self._modals.close_voice_setup()

    def show_about(self) -> None:
        self._modals.show_about()

    def set_managed_update(self, state: ManagedUpdatePresentation) -> None:
        self._modals.set_managed_update(state)

    def close_about(self) -> None:
        self._modals.close_about()

    def open_github(self, url: str) -> None:
        webbrowser.open(url)

    def set_voice_projection(self, projection: VoiceProjection) -> None:
        self._voice_projection = projection
        self._modals.set_voice_projection(projection)
        for view in self._views.values():
            if view.last_snapshot is not None:
                self._configure_voice_control(view.last_snapshot, view)
                if view.surface.follow_up_visible:
                    self._refresh_follow_up_send(view.last_snapshot.session_id)

    def _hold_focus_for_shortcut_guide(self) -> None:
        self._hold_focus_for_owned_surface()

    def _hold_focus_for_owned_surface(self) -> None:
        if self._shortcut_guide_focus_hold_active:
            return
        self._shortcut_guide_focus_hold_active = True
        self._shortcut_guide_focus_return = None
        for workflow_id, view in self._views.items():
            if (
                self._interactive_view(workflow_id) is not view
                or not self._popup_control(workflow_id, view).owns_focus
            ):
                continue
            self._popup_control(workflow_id, view).observe_focus(PopupOwnedDialogOpened())
            self._shortcut_guide_focus_return = (workflow_id, view)
            return

    def _owned_popup_bounds(self) -> PopupBounds | None:
        target = self._shortcut_guide_focus_return
        if target is None:
            return None
        workflow_id, held_view = target
        if self._interactive_view(workflow_id) is not held_view:
            return None
        return held_view.dialog.current_bounds()

    def _restore_focus_after_shortcut_guide(self) -> None:
        self._restore_focus_after_owned_surface()

    def _restore_focus_after_owned_surface(self) -> None:
        if not self._shortcut_guide_focus_hold_active:
            return
        self._shortcut_guide_focus_hold_active = False
        target, self._shortcut_guide_focus_return = self._shortcut_guide_focus_return, None
        if target is None:
            return
        workflow_id, held_view = target
        if self._interactive_view(workflow_id) is not held_view:
            self._popup_control(workflow_id, held_view).observe_focus(
                PopupOwnedDialogClosed(restored=False)
            )
            return

        def restore() -> None:
            if self._interactive_view(workflow_id) is not held_view:
                self._popup_control(workflow_id, held_view).observe_focus(
                    PopupOwnedDialogClosed(restored=False)
                )
                return
            self._popup_control(workflow_id, held_view).observe_focus(
                PopupOwnedDialogClosed(restored=True)
            )

        held_view.dialog.lifecycle.schedule(0, restore)

    def _apply_output_operation(self, result: OutputOperationResult) -> None:
        view = self._views.get(result.workflow_id)
        if view is None:
            return
        if not view.dialog.is_alive():
            self._close_dead_view(result.workflow_id, view)
            return
        self._popup_control(result.workflow_id, view).settle_output(result)

    def run(self, command_pump: Callable[[], None]) -> None:
        collector = UiThreadGarbageCollector()

        def tick() -> None:
            self._tick_job = None
            if self._stopping:
                return
            command_pump()
            if self._stopping:
                return
            self._drain_updates()
            if not self._stopping:
                if self._standby is not None:
                    self._standby.tick()
                collector.collect_if_due()
                self._tick_job = self._root.after(25, tick)

        collector.install()
        try:
            self._tick_job = self._root.after(0, tick)
            self._root.mainloop()
        finally:
            try:
                self._quit_mainloop()
            finally:
                try:
                    self._destroy_root()
                finally:
                    collector.uninstall()

    def stop(self) -> None:
        if self._stopping or self._destroyed:
            return
        self._quit_mainloop()

    def _quit_mainloop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        if self._tick_job is not None:
            try:
                self._root.after_cancel(self._tick_job)
            except tk.TclError:
                pass
            self._tick_job = None
        if self._standby is not None:
            self._standby.close()
        for view in list(self._views.values()):
            if view.popup_control is not None:
                view.popup_control.dispose()
            view.dialog.close()
        self._views.clear()
        self._inline_presenter.close_inline_dictation()
        self._modals.destroy()
        if self._entry_panel_dialog is not None:
            primary_entry = self._primary_entry_surface
            if primary_entry is not None:
                primary_entry.host.close()
                self._primary_entry_surface = None
            self._entry_panel_dialog.close()
            self._entry_panel_dialog = None
        try:
            self._root.quit()
        except tk.TclError:
            pass

    def _destroy_root(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        self._raster_resources.close()
        cancel_widget_timers(self._root)
        try:
            self._root.destroy()
        except tk.TclError:
            pass

    def _drain_updates(self) -> None:
        for workflow_id, view in tuple(self._views.items()):
            if not view.dialog.is_alive():
                self._close_dead_view(workflow_id, view)
                continue
            if view.dialog.is_visible() and not self._in_active_voice_capture(view):
                self._popup_control(workflow_id, view).observe_focus(PopupForegroundPolled())
                self._recover_pending_initial_focus(workflow_id, view)
        point = self._pointer_press_reader.poll() if self._pointer_press_reader is not None else None
        if point is not None:
            self._handle_pointer_press(*point)
        while True:
            try:
                self._apply_paste_target(self._paste_target_updates.get_nowait())
            except queue.Empty:
                break
        while True:
            try:
                self._apply_output_operation(self._output_updates.get_nowait())
            except queue.Empty:
                break
        updates = self._updates.drain()
        if updates and self._standby is not None:
            self._standby.mark_ui_activity()
        for snapshot in updates:
            self._apply(snapshot)
        while True:
            try:
                self._apply_attention(self._attention_updates.get_nowait())
            except queue.Empty:
                break

        if getattr(self, "_popup_opacity", None) is not None:
            for view in self._views.values():
                if view.dialog.is_visible():
                    self._refresh_popup_opacity(view)

    def _apply_attention(self, attention: WorkflowAttention) -> None:
        view = self._views.get(attention.workflow_id)
        if view is None or not view.dialog.is_alive():
            self._command_sink(WorkflowAttentionCompleted(
                attention.attention_id,
                attention.workflow_id,
                False,
            ))
            return
        self._popup_control(attention.workflow_id, view).present_attention(attention)

    def _handle_pointer_press(self, x: int, y: int) -> None:
        if self._standby is not None:
            self._standby.mark_ui_activity()
        entry_panel = getattr(self, "_entry_panel_dialog", None)
        if entry_panel is not None and not entry_panel.contains_screen_point(x, y):
            entry_panel.request_close()
        for workflow_id, view in tuple(self._views.items()):
            if not view.dialog.is_alive():
                self._close_dead_view(workflow_id, view)
                continue
            if not view.dialog.is_visible():
                continue
            if view.dialog.contains_screen_point(x, y):
                continue
            self._popup_control(workflow_id, view).observe_focus(PopupOutsidePointerPressed())

    def _apply_paste_target(self, target: PasteTarget | None) -> None:
        current = self._paste_target
        if target is not None and current is not None:
            if target.observation_sequence <= current.observation_sequence:
                return
        self._paste_target = target
        for workflow_id, view in self._views.items():
            self._project_popup_context(workflow_id, view)

    def _apply(self, snapshot: SessionSnapshot) -> None:
        view = self._views.get(snapshot.session_id)
        if view is not None and not view.dialog.is_alive():
            self._close_dead_view(snapshot.session_id, view)
            return
        if view is not None and snapshot.revision <= view.revision:
            return
        if snapshot.status in {SessionStatus.CLOSED, SessionStatus.CANCELLED}:
            if view is not None:
                view.dialog.close()
                self._evict_view(snapshot.session_id, view)
            return
        primary_entry = getattr(self, "_primary_entry_surface", None)
        primary_transition = (
            primary_entry
            if primary_entry is not None
            and primary_entry.workflow_id == snapshot.session_id
            else None
        )
        show_preparing = False
        if view is None:
            if primary_transition is not None:
                result_lease = primary_transition.host.acquire()
                view = self._create_view(
                    snapshot.session_id,
                    bounds=primary_transition.host.current_bounds(),
                    show_on_create=False,
                    primary_host=primary_transition.host,
                    primary_lease=result_lease,
                    mount_primary_content=False,
                )
            else:
                requested_at = monotonic()
                show_preparing = snapshot.status in {SessionStatus.CREATED, SessionStatus.READING_INPUT}
                view, outcome = self._take_standby_view(snapshot.session_id, show_on_create=not show_preparing)
                if view is None:
                    if show_preparing:
                        view = self._create_view(snapshot.session_id, show_on_create=False)
                    else:
                        view = self._create_view(snapshot.session_id)
                view.view_requested_at = requested_at
                view.standby_outcome = outcome
                if not show_preparing:
                    self._log_shown(snapshot, view)
            self._views[snapshot.session_id] = view
            if primary_transition is not None:
                self._register_view(
                    snapshot.session_id,
                    view,
                    focus_on_show=False,
                    announce_shown=False,
                )
            else:
                self._register_view(snapshot.session_id, view, focus_on_show=snapshot.status not in {SessionStatus.CREATED, SessionStatus.READING_INPUT, SessionStatus.AWAITING_INPUT_CHOICE})
        operations, view.projection_state = project_workflow_view(
            view.last_snapshot, snapshot, view.projection_state, view.surface.follow_up_visible,
        )
        view.revision = snapshot.revision
        view.content = snapshot.content
        step_id = displayed_step_id(snapshot)
        previous_invocation = view.last_snapshot.active_invocation_id if view.last_snapshot is not None else None
        if view.step_id != step_id or (
            snapshot.active_invocation_id is not None and snapshot.active_invocation_id != previous_invocation
        ):
            view.follow_up_field_id = uuid.uuid4().hex
        view.step_id = step_id
        popup_model = project_popup_presentation(
            snapshot,
            speech_speed=getattr(self, "_speech_speed", None),
            guidance_already_shown=next(
                op.guidance_already_shown for op in operations if isinstance(op, RenderPopup)
            ),
        )
        for operation in operations:
            self._apply_view_operation(snapshot, view, operation, popup_model)
        view.last_snapshot = snapshot
        if any(isinstance(operation, RenderPopup) for operation in operations):
            self._configure_edit_action(snapshot.session_id, view, snapshot)
        if show_preparing:
            showing = monotonic()
            applied = view.dialog.apply_external_output_visibility("visible_no_activate")
            view.bind_ms += round((monotonic() - showing) * 1000)
            self._log_shown(snapshot, view)
            if applied is False:
                _LOGGER.warning("Input preparation visibility failed workflow_id=%s", snapshot.session_id)
        if primary_transition is not None:
            self._complete_primary_entry_transition(
                snapshot.session_id,
                view,
                primary_transition,
            )
            return

    def _apply_view_operation(
        self,
        snapshot: SessionSnapshot,
        view: _SessionView,
        operation: WorkflowViewOp,
        model: PopupPresentationModel,
    ) -> None:
        workflow_id = snapshot.session_id
        match operation:
            case RenderPopup():
                view.surface.render(model)
            case ScheduleRecoveryExpiry(recovery_id):
                view.dialog.lifecycle.schedule(
                    15000, lambda: self._expire_recovery_if_unfocused(workflow_id, view, recovery_id),
                )
            case SetVoiceDraftRevision(revision):
                view.voice_draft_revision = revision
            case SetEditableContent(text, caret_offset):
                view.body_field_id = uuid.uuid4().hex
                def update_voice_draft(edited: str) -> None:
                    expected_revision = view.voice_draft_revision
                    view.voice_draft_revision += 1
                    self._command_sink(UpdateVoiceDraft(workflow_id, expected_revision, edited))

                view.surface.set_editable_content(text, update_voice_draft, caret_offset=caret_offset)
            case SetVoiceDraftEditing(editing):
                view.surface.set_voice_draft_editing(editing)
            case Flash(state):
                view.dialog.flash(state)
            case ShowActionMessage(text, duration_ms):
                view.surface.show_action_message(text, duration_ms)
            case SetContent(chunks):
                view.body_field_id = uuid.uuid4().hex
                view.result_was_edited = False
                view.surface.set_content_chunks(list(chunks))
            case AppendContent(text):
                view.surface.append_content_text(text, "body")
            case SetPresentation(document):
                view.body_field_id = uuid.uuid4().hex
                view.result_was_edited = False
                view.surface.set_presentation_document(document)
            case SetLoading(text):
                view.body_field_id = uuid.uuid4().hex
                view.result_was_edited = False
                view.surface.set_loading(text)
            case InsertFollowUp(text):
                view.surface.insert_follow_up_text(text)
                view.surface.set_follow_up_active(True)
            case ViewEffect.CLOSE_FEEDBACK:
                view.surface.close_feedback_overlay()
            case ViewEffect.PROJECT_POPUP_CONTEXT:
                self._project_popup_context(workflow_id, view)
            case ViewEffect.SHOW_FOLLOW_UP:
                self._show_follow_up(workflow_id)
            case ViewEffect.CONFIGURE_VOICE:
                self._configure_voice_control(snapshot, view)
                view.speaking = snapshot.speaking
            case ViewEffect.SCHEDULE_INITIAL_FOCUS:
                self._schedule_initial_focus(workflow_id, view)
            case ViewEffect.RENDER_AUDIO:
                self._render_audio(view, snapshot, model)
            case ViewEffect.FIRST_CONTENT_RENDERED:
                if view.view_requested_at is not None:
                    _LOGGER.info("Popup first content workflow_id=%s first_content_ms=%d", workflow_id,
                                 round((monotonic() - view.view_requested_at) * 1000))
            case _:
                raise TypeError(f"Unknown Workflow view operation: {type(operation).__name__}")

    def _complete_primary_entry_transition(
        self,
        workflow_id: str,
        view: _SessionView,
        transition: _PrimaryEntrySurface,
    ) -> bool:
        result_host = view.dialog.primary_surface_host
        result_lease = view.dialog.primary_surface_lease
        if (
            result_host is not transition.host
            or result_lease is None
            or not transition.host.replace(
                transition.panel_lease,
                result_lease,
                view.dialog,
            )
        ):
            return False
        transition.dialog.close()
        self._entry_panel_dialog = None
        self._primary_entry_surface = None
        self._restore_focus_after_owned_surface()
        self._popup_control(workflow_id, view).observe_focus(PopupControlShown())
        self._schedule_initial_focus(workflow_id, view)
        return True

    def _evict_view(self, session_id: str, view: _SessionView) -> None:
        if self._views.get(session_id) is view:
            if view.popup_control is not None:
                view.popup_control.dispose()
            self._views.pop(session_id, None)
            if self._standby is not None:
                self._standby.mark_ui_activity()

    def _close_dead_view(self, session_id: str, view: _SessionView) -> None:
        if self._views.get(session_id) is not view:
            return
        self._request_close(session_id)
        self._evict_view(session_id, view)

    def _request_close(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None or view.close_requested:
            return
        view.close_requested = True
        self._command_sink(CloseSession(session_id))

    def _interactive_view(self, session_id: str) -> _SessionView | None:
        view = self._views.get(session_id)
        if (
            view is None
            or view.close_requested
            or not view.dialog.is_alive()
            or not view.dialog.is_visible()
        ):
            return None
        return view

    def _popup_control(self, workflow_id: str, view: _SessionView) -> PopupControl:
        control = view.popup_control
        if control is None:
            control = PopupControl(
                workflow_id,
                view.dialog,
                view.surface,
                command_sink=lambda command: self._command_sink(command),
                request_close=lambda: self._request_close(workflow_id),
                projection_context=PopupProjectionContext(
                    self._paste_target,
                    _voice_draft_editing(view),
                ),
                diagnostics=self._focus_transition_diagnostics,
            )
            view.popup_control = control
        return control

    def _project_popup_context(self, workflow_id: str, view: _SessionView) -> None:
        context = PopupProjectionContext(
            self._paste_target,
            _voice_draft_editing(view),
        )
        self._popup_control(workflow_id, view).update_projection_context(context)

    def _send_text_command(self, session_id: str, command_type) -> None:
        view = self._interactive_view(session_id)
        if view is not None:
            self._command_sink(command_type(session_id, view.surface.selected_text()))

    def _copy_choice(self, session_id: str, view: _SessionView, step_id: str, rewrite_only: bool) -> None:
        snapshot = view.last_snapshot
        if (self._interactive_view(session_id) is not view or snapshot is None
                or snapshot.status is not SessionStatus.COMPLETED or "copy" not in snapshot.available_actions
                or displayed_step_id(snapshot) != step_id or snapshot.presentation is None
                or not snapshot.presentation.rewrite_text):
            return
        self._copy(session_id, excerpt=snapshot.presentation.rewrite_text if rewrite_only else snapshot.content)

    def _copy(self, session_id: str, *, excerpt: str | None = None) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        operation_id = self._popup_control(session_id, view).begin_output("copy")
        if operation_id is None:
            return
        text = excerpt if excerpt is not None else self._output_text(view)
        self._command_sink(CopyResult(session_id, text, operation_id))

    def _toggle_speech(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        text = self._output_text(view)
        operation_id = uuid.uuid4().hex
        if not view.speaking:
            operation_id = self._popup_control(session_id, view).begin_output("speech")
            if operation_id is None:
                return
        self._command_sink(ToggleSpeech(session_id, text, operation_id))

    def _archive(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        operation_id = self._popup_control(session_id, view).begin_output("archive")
        if operation_id is None:
            return
        self._command_sink(ArchiveResult(session_id, self._output_text(view), operation_id))

    @staticmethod
    def _output_text(view: _SessionView) -> str | None:
        selected = view.surface.selected_text()
        if selected is None and view.result_was_edited:
            return view.surface.semantic_content()
        return selected

    def _paste(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        text = self._output_text(view)
        if view.last_snapshot is not None and view.last_snapshot.status is SessionStatus.VOICE_REVIEW:
            text = text if text is not None else view.surface.semantic_content()
        operation_id = self._popup_control(session_id, view).begin_output(
            "paste",
            pinned=view.dialog.pinned,
        )
        if operation_id is None:
            return
        self._command_sink(PasteResult(session_id, text, operation_id))

    def _toggle_pin(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None:
            return
        view.surface.toggle_pin()
        self._command_sink(TogglePin(session_id))

    def _regenerate(self, session_id: str) -> None:
        if self._interactive_view(session_id) is not None:
            self._command_sink(RegenerateResult(session_id))

    def _refine_voice_draft(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None or view.last_snapshot is None:
            return
        snapshot = view.last_snapshot
        if snapshot.status is not SessionStatus.VOICE_REVIEW or snapshot.voice_origin is None:
            return
        start, end = view.surface.selection_range()
        self._command_sink(RefineVoiceDraftInPlace(
            session_id,
            snapshot.voice_origin.revision,
            start,
            end,
        ))

    def _submit_feedback(
        self,
        session_id: str,
        step_id: str,
        outcome: FeedbackOutcome,
        reason: str,
        note: str,
        save_case: bool,
    ) -> None:
        self._command_sink(SubmitActionFeedback(
            session_id=session_id,
            step_id=step_id,
            operation_id=uuid.uuid4().hex,
            outcome=outcome,
            reason=reason,
            note=note,
            save_case=save_case,
        ))

    def _toggle_feedback(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None:
            return
        if not view.surface.toggle_feedback_overlay():
            view.surface.show_action_message("此 Recipe 尚未啟用回饋")

    def _toggle_follow_up(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None:
            return
        if self._in_active_voice_capture(view):
            view.surface.show_action_message("請先停止語音輸入", 1500)
            return
        if view.surface.follow_up_visible:
            view.follow_up_field_id = uuid.uuid4().hex
            view.surface.hide_follow_up()
            view.surface.set_follow_up_active(False)
            return
        self._show_follow_up(session_id)

    def _show_follow_up(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None:
            return
        view.surface.show_follow_up()
        view.surface.set_follow_up_active(True)
        if view.follow_up_bound:
            self._refresh_follow_up_send(session_id)
            return
        view.follow_up_bound = True

        def send() -> None:
            if self._in_active_voice_capture(view):
                return
            question = view.surface.follow_entry.get().strip()
            if question:
                view.follow_up_field_id = uuid.uuid4().hex
                view.surface.clear_follow_up_text()
                view.surface.hide_follow_up()
                view.surface.set_follow_up_active(False)
                if (
                    view.last_snapshot is not None
                    and view.last_snapshot.status is SessionStatus.CONTEXT_QUESTION
                ):
                    self._command_sink(SubmitContextualQuestion(session_id, question))
                else:
                    self._command_sink(FollowUp(session_id, question))

        def send_on_enter(event) -> str | None:
            if getattr(event, "state", 0) & ~_POPUP_LOCK_MODIFIERS:
                return None
            send()
            return "break"

        view.surface.follow_send_button.configure(command=send)
        view.surface.follow_entry.bind("<Return>", send_on_enter, add="+")
        view.surface.follow_entry.bind("<KP_Enter>", send_on_enter, add="+")
        view.surface.follow_entry.bind(
            "<KeyRelease>",
            lambda _event, sid=session_id: self._refresh_follow_up_send(sid),
            add="+",
        )
        self._refresh_follow_up_send(session_id)

    def _refresh_follow_up_send(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None:
            return
        capture_active = self._in_active_voice_capture(view)
        view.surface.set_follow_up_send_enabled(
            not capture_active and bool(view.surface.follow_entry.get().strip())
        )

    def _popup_bounds(self) -> tuple[PopupBounds, float]:
        metrics = self._display_metrics.current() if self._display_metrics is not None else None
        if metrics is None:
            return PopupBounds(20, 20, 400, 336), 1.0
        return self._layout_policy.calculate(metrics), metrics.scale

    def _read_standby_ui(self) -> StandbyUiState:
        bounds, scale = self._popup_bounds()
        entry = self._primary_entry_surface
        return StandbyUiState(
            scale, bounds,
            self._modals.has_open_surface() or self._inline_presenter.is_open()
            or (entry is not None and owned_window_is_open(entry.host.window)),
            any(view.dialog.is_visible() for view in self._views.values()),
        )

    def _start_unbound_view(
        self, *,
        bounds: PopupBounds | None = None,
        primary_host: PrimarySurfaceHost | None = None,
        primary_lease: PrimarySurfaceLease | None = None,
        deferred: bool = False,
    ) -> _UnboundResultView:
        if bounds is None:
            bounds, _ = self._popup_bounds()
        owns_host = primary_host is None
        if primary_host is None:
            primary_host = PrimarySurfaceHost(
                self._root, PrimarySurfaceSpec(bounds), self._native_window_surface,
            )
        try:
            if owns_host:
                primary_lease = primary_host.acquire()
            dialog = BaseDialog(
                title="ClipAI",
                width=bounds.width,
                height=bounds.height,
                position="cursor",
                background_color="#111111",
                surface_color="#2B2B2B",
                frameless=True,
                transparent_background=True,
                surface_inset=8,
                master=self._root,
                x=bounds.x,
                y=bounds.y,
                minimum_width=340,
                minimum_height=220,
                hide_from_task_switcher=True,
                show_on_create=False,
                unbound=True,
                primary_surface_host=primary_host,
                primary_surface_lease=primary_lease,
                mount_primary_content=False,
            )
            surface = BaseResultSurface(dialog, key_state_reader=self._key_state_reader, deferred=deferred)
        except Exception:
            if owns_host:
                primary_host.close()
            raise
        return _UnboundResultView(dialog, surface)

    def _finish_unbound_view(self, candidate: _UnboundResultView) -> None:
        surface = candidate.surface
        surface.finish_deferred_build()
        for widget in (surface.content_text, surface.follow_entry, surface.feedback_note):
            install_ime_composition_font(widget, self._native_window_surface)

    @staticmethod
    def _mount_unbound_view(candidate: _UnboundResultView) -> None:
        dialog = candidate.dialog
        if not dialog.primary_surface_host.mount(dialog.primary_surface_lease, dialog):
            raise RuntimeError("primary surface content could not be mounted")

    def _start_standby_build(self, bounds: PopupBounds) -> StandbyBuild[_UnboundResultView]:
        candidate = self._start_unbound_view(bounds=bounds, deferred=True)

        def mount_and_layout() -> None:
            self._mount_unbound_view(candidate)
            candidate.dialog.layout_withdrawn_content()

        return StandbyBuild(
            candidate,
            (
                *(candidate.surface.build_next_step for _ in candidate.surface.pending_build_steps),
                lambda: self._finish_unbound_view(candidate),
                mount_and_layout,
            ),
            candidate.dialog.is_alive,
            candidate.dialog.primary_surface_host.close,
        )

    def _build_unbound_view(
        self, *,
        bounds: PopupBounds | None,
        primary_host: PrimarySurfaceHost | None,
        primary_lease: PrimarySurfaceLease | None,
        mount_primary_content: bool,
    ) -> _UnboundResultView:
        candidate = self._start_unbound_view(bounds=bounds, primary_host=primary_host, primary_lease=primary_lease)
        try:
            self._finish_unbound_view(candidate)
            if mount_primary_content:
                self._mount_unbound_view(candidate)
        except Exception:
            if primary_host is None:
                candidate.dialog.primary_surface_host.close()
            else:
                candidate.dialog.canvas.destroy()
            raise
        return candidate

    def _bind_view(self, session_id: str, candidate: _UnboundResultView) -> _SessionView:
        dialog, surface = candidate.dialog, candidate.surface
        dialog.bind_close_request(lambda sid=session_id: self._request_close(sid))
        view = _SessionView(dialog=dialog, surface=surface)
        self._refresh_popup_opacity(view)
        surface.pin_button.configure(
            command=lambda sid=session_id: self._toggle_pin(sid)
        )
        surface.bind_clipboard_choice(
            lambda recovery_id, sid=session_id: self._command_sink(UseWorkflowClipboard(sid, recovery_id))
        )
        surface.bind_back_action(
            lambda sid=session_id: self._navigate_back(sid)
        )
        surface.configure_standard_actions(
            on_speak=lambda sid=session_id: self._toggle_speech(sid),
            on_copy=lambda sid=session_id: self._copy(sid),
            on_paste=lambda sid=session_id: self._paste(sid),
            on_archive=lambda sid=session_id: self._archive(sid),
            on_regenerate=lambda sid=session_id: self._regenerate(sid),
            on_refine=lambda sid=session_id: self._refine_voice_draft(sid),
            on_follow_up=lambda sid=session_id: self._toggle_follow_up(sid),
            enable_bound_actions=False,
        )
        surface.bind_feedback_submit(
            lambda outcome, reason, note, save_case, sid=session_id, rendered=view: (
                self._submit_feedback(
                    sid,
                    rendered.step_id,
                    outcome,
                    reason,
                    note,
                    save_case,
                )
                if rendered.step_id is not None
                else None
            )
        )
        return view

    def _create_view(
        self,
        session_id: str,
        *,
        bounds: PopupBounds | None = None,
        show_on_create: bool = True,
        primary_host: PrimarySurfaceHost | None = None,
        primary_lease: PrimarySurfaceLease | None = None,
        mount_primary_content: bool = True,
    ) -> _SessionView:
        started = monotonic()
        candidate = self._build_unbound_view(
            bounds=bounds, primary_host=primary_host, primary_lease=primary_lease,
            mount_primary_content=mount_primary_content,
        )
        built = monotonic()
        try:
            view = self._bind_view(session_id, candidate)
            if show_on_create:
                view.dialog.show()
        except Exception:
            if primary_host is None:
                candidate.dialog.primary_surface_host.close()
            else:
                candidate.dialog.canvas.destroy()
            raise
        view.build_ms = round((built - started) * 1000)
        view.bind_ms = round((monotonic() - built) * 1000)
        return view

    def _take_standby_view(
        self, workflow_id: str, *, show_on_create: bool,
    ) -> tuple[_SessionView | None, StandbyOutcome]:
        if self._standby is None:
            return None, "disabled"
        take = self._standby.take()
        candidate = take.view
        if candidate is None:
            return None, take.outcome
        started = monotonic()
        host = candidate.dialog.primary_surface_host
        try:
            view = self._bind_view(workflow_id, candidate)
            bounds, _ = self._popup_bounds()
            view.dialog.resize(bounds.width, bounds.height, x=bounds.x, y=bounds.y)
            if show_on_create and not view.dialog.show():
                raise RuntimeError("standby result could not be shown")
        except Exception as error:
            host.close()
            _LOGGER.error("Standby bind failed exception_type=%s", type(error).__name__)
            return None, "invalidated"
        view.bind_ms = round((monotonic() - started) * 1000)
        view.standby_age_ms = take.age_ms
        return view, take.outcome

    @staticmethod
    def _log_shown(snapshot: SessionSnapshot, view: _SessionView) -> None:
        assert view.view_requested_at is not None
        _LOGGER.info(
            "Popup shown workflow_id=%s status=%s build_ms=%d standby=%s bind_ms=%d standby_age_ms=%s show_ms=%d",
            snapshot.session_id, snapshot.status.value, view.build_ms, view.standby_outcome,
            view.bind_ms, "none" if view.standby_age_ms is None else view.standby_age_ms,
            round((monotonic() - view.view_requested_at) * 1000),
        )

    def _configure_voice_control(self, snapshot: SessionSnapshot, view: _SessionView) -> None:
        global_projection = getattr(self, "_voice_projection", None)
        capability = global_projection.capability if global_projection is not None else VoiceCapabilityPhase.SETUP_REQUIRED
        visible = capability not in {
            VoiceCapabilityPhase.SETUP_REQUIRED,
            VoiceCapabilityPhase.DISABLING,
            VoiceCapabilityPhase.DISABLED,
            VoiceCapabilityPhase.DISABLE_FAILED,
            VoiceCapabilityPhase.CLEANUP_UNCONFIRMED,
        }
        capture_id = snapshot.voice_capture_id
        phase = snapshot.voice_capture_phase
        level = snapshot.voice_audio_level
        silence_detected = snapshot.voice_silence_detected
        remaining_seconds = None
        if (
            global_projection is not None
            and global_projection.capture_id == capture_id
        ):
            remaining_seconds = global_projection.remaining_seconds
        if capture_id is None and global_projection is not None and (
            global_projection.workflow_id == snapshot.session_id
            or global_projection.inline_workflow_id == snapshot.session_id
        ):
            capture_id = global_projection.capture_id
            phase = global_projection.capture_phase
            if global_projection.inline_workflow_id == snapshot.session_id:
                level = global_projection.audio_level
            silence_detected = global_projection.silence_detected

        if visible and capture_id is not None and phase is not None:
            finalizing = phase in {
                VoiceCapturePhase.STOP_REQUESTED,
                VoiceCapturePhase.FINALIZING,
                VoiceCapturePhase.CANCEL_REQUESTED,
            }
            view.surface.configure_voice_action(
                word=_voice_status_word(
                    phase,
                    silence_detected=silence_detected,
                ),
                level=level,
                listening=not finalizing,
                silence=silence_detected,
                command=(lambda cid=capture_id: self._command_sink(StopVoiceCapture(cid))) if not finalizing else None,
                enabled=not finalizing,
                tooltip=(
                    "Cancelling Voice Input"
                    if phase is VoiceCapturePhase.CANCEL_REQUESTED
                    else "Finalizing Voice Input"
                    if finalizing
                    else "No sound detected; click to stop Voice Input"
                    if silence_detected
                    else f"{remaining_seconds} seconds remaining; this section will be saved automatically"
                    if remaining_seconds is not None and remaining_seconds <= 30
                    else "Click to stop Voice Input"
                ),
                active=True,
                countdown_seconds=remaining_seconds,
                finishing=finalizing,
            )
            set_countdown_warning = getattr(view.dialog, "set_countdown_warning", None)
            if callable(set_countdown_warning):
                set_countdown_warning(
                    not finalizing
                    and remaining_seconds is not None
                    and remaining_seconds <= 30
                )
            view.surface.set_follow_up_send_enabled(False)
            return

        inline_view = view.inline_dictation_view
        if inline_view is not None and inline_view.phase in {
            "awaiting", "finalizing", "refining", "pasting", "recovery", "cancel_unconfirmed",
        }:
            self._configure_inline_dictation_control(view, inline_view)
            return

        ready_status = snapshot.status in {SessionStatus.VOICE_REVIEW, SessionStatus.CONTEXT_QUESTION} or (
            snapshot.status in {SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.STOPPED}
            and snapshot.active_invocation_id is None
            and "follow_up" in snapshot.available_actions
        )
        inline_pending = global_projection is not None and global_projection.inline_workflow_id == snapshot.session_id
        enabled = capability is VoiceCapabilityPhase.READY and ready_status and not inline_pending
        if snapshot.active_invocation_id is not None or snapshot.status in {
            SessionStatus.READING_INPUT,
            SessionStatus.PREPARING_REQUEST,
            SessionStatus.REQUESTING_PROVIDER,
            SessionStatus.PROCESSING_RESULT,
        }:
            tooltip = "Voice Input is available after the current answer finishes"
        elif capability is not VoiceCapabilityPhase.READY:
            tooltip = global_projection.message if global_projection is not None and global_projection.message else "Set up Voice Input from the tray"
        elif inline_pending:
            tooltip = "請先完成或取消目前的聽寫"
        else:
            tooltip = "Click to start Voice Input (Ctrl+Alt+W); audio is not saved"
        view.surface.configure_voice_action(
            word=_voice_status_word(None, silence_detected=False),
            level=snapshot.voice_audio_level,
            listening=False,
            silence=False,
            command=(lambda sid=snapshot.session_id: self._start_popup_voice(sid)) if enabled else None,
            enabled=enabled,
            tooltip=tooltip,
            active=False,
            visible=visible,
        )
        set_countdown_warning = getattr(view.dialog, "set_countdown_warning", None)
        if callable(set_countdown_warning):
            set_countdown_warning(False)
        view.surface.set_follow_up_send_enabled(
            snapshot.voice_capture_id is None
            and bool(view.surface.follow_entry.get().strip())
        )

    def _configure_inline_dictation_control(self, view: _SessionView, projection: InlineDictationView) -> None:
        visuals = project_inline_visuals(projection)
        interaction_id = projection.interaction_id
        command = None
        if projection.phase == "awaiting":
            word = "潤飾" if projection.preview_refine else "原文"
            command = lambda: self._command_sink(ConfirmInlineDictation(interaction_id, projection.preview_refine))
            tooltip = visuals.panel_message
        elif projection.phase in {"recovery", "cancel_unconfirmed"}:
            word = visuals.copy_label or ("複製" if visuals.panel_copy else "未完成")
            if visuals.panel_copy and projection.copy_state != "pending":
                command = lambda: self._command_sink(CopyInlineDictation(interaction_id))
            tooltip = visuals.panel_message
        else:
            word = visuals.status.rstrip("…")
            tooltip = visuals.status
        view.surface.configure_voice_action(
            word=word, level=0, listening=False, silence=False,
            command=command, enabled=command is not None, tooltip=tooltip, active=True,
            finishing=visuals.spinner is not None,
        )

    def _start_popup_voice(self, workflow_id: str) -> None:
        if self._voice_projection is None or self._voice_projection.capability is not VoiceCapabilityPhase.READY:
            return
        view = self._interactive_view(workflow_id)
        if view is None:
            return
        if view.last_snapshot is not None and view.last_snapshot.status is not SessionStatus.VOICE_REVIEW:
            self._show_follow_up(workflow_id)
        self._command_sink(StartPopupVoiceCapture(workflow_id, VoiceCaptureId(uuid.uuid4().hex)))

    def _register_view(
        self,
        session_id: str,
        view: _SessionView,
        *,
        focus_on_show: bool = True,
        announce_shown: bool = True,
    ) -> None:
        control = self._popup_control(session_id, view)
        control.observe_focus(PopupControlRegistered())
        dialog = view.dialog
        toggle_voice_draft_mode = lambda event, sid=session_id: self._popup_shortcut(
            event,
            self._toggle_popup_editing,
            sid,
        )
        navigate_back = lambda event, sid=session_id: self._popup_shortcut(
            event,
            self._navigate_back,
            sid,
        )
        if getattr(self, "_popup_opacity", None) is not None:
            def root_keypress(event) -> None:
                if event.widget is dialog.root:
                    view.surface.note_opacity_keypress(event)

            dialog.root.bind("<KeyPress>", root_keypress, add="+")
        dialog.root.bind("<FocusOut>", lambda _event, sid=session_id: self._close_if_outside(sid), add="+")
        dialog.root.bind("<FocusIn>", lambda _event, sid=session_id: self._focus_in(sid), add="+")
        dialog.root.bind("<ButtonPress>", lambda _event, sid=session_id: self._pointer_pressed_inside(sid), add="+")
        dialog.root.bind("<Control-q>", lambda event, sid=session_id: self._popup_shortcut(event, self._toggle_speech, sid), add="+")
        dialog.root.bind("<Control-e>", lambda event, sid=session_id: self._popup_shortcut(event, self._toggle_pin, sid), add="+")
        dialog.root.bind("<Control-c>", lambda event, sid=session_id: self._copy_shortcut(event, sid), add="+")
        dialog.root.bind("<Control-s>", lambda event, sid=session_id: self._popup_shortcut(event, self._archive, sid), add="+")
        dialog.root.bind("<Control-r>", lambda event, sid=session_id: self._popup_shortcut(event, self._regenerate, sid), add="+")
        dialog.root.bind("<Control-p>", lambda event, sid=session_id: self._popup_shortcut(event, self._refine_voice_draft, sid), add="+")
        dialog.root.bind("<Control-v>", lambda event, sid=session_id: self._paste_shortcut(event, sid), add="+")
        dialog.root.bind("<Control-z>", navigate_back, add="+")
        dialog.root.bind("<Control-Return>", toggle_voice_draft_mode, add="+")
        dialog.root.bind("<Control-KP_Enter>", toggle_voice_draft_mode, add="+")
        dialog.root.bind("<Control-slash>", lambda event, sid=session_id: self._popup_shortcut(event, self._toggle_follow_up, sid), add="+")
        view.surface.bind_header_double_click(lambda _event, sid=session_id: self._header_double_click(sid))
        view.surface.bind_back_shortcut(navigate_back)
        view.surface.bind_voice_draft_mode_toggle(toggle_voice_draft_mode)
        view.surface.bind_voice_draft_paste(
            lambda event, sid=session_id: self._paste_shortcut(event, sid)
        )
        view.surface.bind_copy_shortcut(
            lambda event, sid=session_id: self._popup_shortcut(event, self._copy, sid)
        )
        view.surface.bind_content_context_copy(lambda sid=session_id: self._copy(sid))
        view.surface.bind_copy_choices(
            lambda step_id, rewrite_only: self._copy_choice(session_id, view, step_id, rewrite_only)
        )
        if announce_shown:
            control.observe_focus(PopupControlShown())
            if focus_on_show:
                self._schedule_initial_focus(session_id, view)

    def _expire_recovery_if_unfocused(self, workflow_id: str, view: _SessionView, recovery_id: str) -> None:
        if self._views.get(workflow_id) is not view:
            return
        snapshot = view.last_snapshot
        if snapshot is None or snapshot.status is not SessionStatus.AWAITING_INPUT_CHOICE or snapshot.pinned:
            return
        if snapshot.input_recovery is None or snapshot.input_recovery.recovery_id != recovery_id:
            return
        if not self._popup_control(workflow_id, view).focused_inside:
            self._command_sink(ExpireInputRecovery(workflow_id, recovery_id))

    def _schedule_initial_focus(self, session_id: str, view: _SessionView) -> None:
        view.awaiting_initial_focus = True

        def attempt(remaining: int) -> None:
            if self._views.get(session_id) is not view or not view.awaiting_initial_focus:
                return
            if self._attempt_initial_focus(session_id, view):
                return
            if remaining > 1:
                view.dialog.lifecycle.schedule(32, lambda: attempt(remaining - 1))

        view.dialog.lifecycle.schedule(0, lambda: attempt(5))

    def _attempt_initial_focus(self, session_id: str, view: _SessionView) -> bool:
        if self._views.get(session_id) is not view:
            return False
        view.surface.focus_content()
        if not view.dialog.native_owns_foreground():
            return False
        view.awaiting_initial_focus = False
        self._popup_control(session_id, view).observe_focus(ToolkitFocusEntered())
        return True

    def _recover_pending_initial_focus(self, session_id: str, view: _SessionView) -> None:
        control = self._popup_control(session_id, view)
        if (
            not control.focused_inside
            and view.awaiting_initial_focus
            and view.dialog.native_owns_foreground()
        ):
            self._attempt_initial_focus(session_id, view)

    def _in_active_voice_capture(self, view: _SessionView) -> bool:
        snapshot = view.last_snapshot
        projection = getattr(self, "_voice_projection", None)
        return snapshot is not None and (
            snapshot.voice_capture_id is not None
            or projection is not None and projection.capture_id is not None
            and projection.inline_workflow_id == snapshot.session_id
        )

    def _shortcut(self, action: Callable[[str], None], session_id: str) -> str | None:
        view = self._interactive_view(session_id)
        if view is not None and self._popup_control(session_id, view).focused_inside:
            action(session_id)
        return "break" if view is not None else None

    def _popup_shortcut(self, event, action: Callable[[str], None], session_id: str) -> str:
        if _has_only_popup_shortcut_modifiers(event):
            return self._shortcut(action, session_id)
        return "break"

    def _copy_shortcut(self, event, session_id: str) -> str | None:
        if isinstance(getattr(event, "widget", None), tk.Entry):
            return None
        return self._popup_shortcut(event, self._copy, session_id)

    def _paste_shortcut(self, event, session_id: str) -> str | None:
        if not _has_only_popup_shortcut_modifiers(event):
            return "break"
        view = self._views.get(session_id)
        if view is not None and view.last_snapshot is not None and view.last_snapshot.status is SessionStatus.VOICE_REVIEW:
            return self._shortcut(self._paste, session_id)
        if _accepts_native_paste(getattr(event, "widget", None)):
            return None
        view = self._interactive_view(session_id)
        if view is None:
            return None
        if self._popup_control(session_id, view).accepts_result_keyboard_action():
            self._paste(session_id)
        return "break"

    def _configure_edit_action(self, workflow_id: str, view: _SessionView, snapshot: SessionSnapshot) -> None:
        available = snapshot.active_invocation_id is None and (
            snapshot.status is SessionStatus.VOICE_REVIEW
            or snapshot.status is SessionStatus.COMPLETED and bool(snapshot.content)
        )
        view.surface.configure_edit_action(
            (lambda: self._toggle_popup_editing(workflow_id)) if available else None,
            editing=available and view.surface.body_editable,
        )

    def _toggle_popup_editing(self, session_id: str) -> None:
        view = self._views.get(session_id)
        if view is None or view.last_snapshot is None or view.last_snapshot.active_invocation_id is not None:
            return
        if self._in_active_voice_capture(view):
            view.surface.show_action_message("請先停止語音輸入", 1500)
            return
        status = view.last_snapshot.status
        if status is SessionStatus.VOICE_REVIEW:
            view.projection_state = replace(view.projection_state, voice_draft_editing=not view.projection_state.voice_draft_editing)
            view.surface.set_voice_draft_editing(view.projection_state.voice_draft_editing)
            if view.projection_state.voice_draft_editing:
                view.dialog.lifecycle.focus(view.surface.content_text)
            self._project_popup_context(session_id, view)
        elif status is SessionStatus.COMPLETED and view.last_snapshot.content:
            if view.surface.body_editable:
                view.surface.set_voice_draft_editing(False)
            else:
                def edited(_text: str) -> None:
                    view.result_was_edited = True

                view.surface.begin_result_editing(edited)
        else:
            return
        view.body_field_id = uuid.uuid4().hex
        self._configure_edit_action(session_id, view, view.last_snapshot)

    def _navigate_back(self, session_id: str) -> None:
        self._command_sink(NavigateWorkflowBack(session_id))

    def _header_double_click(self, session_id: str) -> str:
        self._toggle_pin(session_id)
        return "break"

    def _focus_in(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        self._popup_control(session_id, view).observe_focus(ToolkitFocusEntered())

    def _pointer_pressed_inside(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        self._popup_control(session_id, view).observe_focus(PopupInsidePointerPressed())

    def _close_if_outside(self, session_id: str) -> None:
        view = self._interactive_view(session_id)
        if view is None:
            return
        if self._in_active_voice_capture(view):
            return
        self._popup_control(session_id, view).observe_focus(PopupOutsideFocusRequested())


def _voice_draft_editing(view: _SessionView) -> bool | None:
    snapshot = view.last_snapshot
    return (
        view.projection_state.voice_draft_editing
        if snapshot is not None and snapshot.status is SessionStatus.VOICE_REVIEW
        else None
    )


def _has_only_popup_shortcut_modifiers(event: object | None) -> bool:
    """Allow Ctrl with lock-state bits, but not Alt, Shift, or other modifiers."""
    state = getattr(event, "state", 0)
    return isinstance(state, int) and state & ~_POPUP_SHORTCUT_ALLOWED_MODIFIERS == 0


def _accepts_native_paste(widget: object | None) -> bool:
    if widget is None:
        return False
    try:
        return widget.winfo_class() in {"Entry", "TEntry", "Text", "Spinbox"} and str(widget.cget("state")) == "normal"  # type: ignore[attr-defined]
    except (AttributeError, tk.TclError):
        return False
