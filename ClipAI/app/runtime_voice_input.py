from __future__ import annotations
from ClipAI.core.commands import ShortcutPressThresholdReached

import uuid
import threading
import time
import logging
from collections.abc import Callable
from typing import Protocol

from ClipAI.app.voice_capture_timing import VoiceCaptureTiming
from ClipAI.app.runtime_workflows import VoiceCaptureIntent, WorkflowRuntimeModule
from ClipAI.core.commands import CancelInlineDictation, CopyInlineDictation, DismissInlineDictationTerminal, ToggleInlineDictation, ConfirmInlineDictation, InlineDictationCopyCompleted, InlineDictationRefineSettled, InlineDictationRefineCancelAccepted, InlineDictationRefineCancelTimedOut, PasteOperationCompleted, VoiceFinalizeWatchdogExpired
from ClipAI.core.commands import CancelVoiceCapture, DisableVoiceInput, EnableVoiceInput, OpenVoicePermissionSettings, OpenVoiceSetup, RetryVoiceInputSetup, SetVoiceLanguage, ShortcutPressEnded, ShortcutPressInvoked, ShortcutPressStarted, StartPopupVoiceCapture, StopVoiceCapture, UpdateVoiceDraft, VoiceCaptureCountdownTick, VoiceCaptureCountdownTickForCapture, VoiceCaptureHoldElapsed, VoiceCaptureTimeout, VoiceCaptureWatchdogExpired, VoiceDisableShutdownCompleted, VoiceDisablePreferenceSaved, VoiceEngineEventReceived, VoiceLanguagePreferenceSaved, VoicePreferenceSaved, VoiceSilenceWatchdogExpired
from ClipAI.core.models import ControlSurfaceRef, InlineInputMode, InlineOrigin, ModifierHoldId, PasteTarget, PressType, ShortcutPressId
from ClipAI.core.ports import InlineDictationPresenter, UserNotifier, VoiceInputEngine, VoiceSetupPresenter
from ClipAI.core.voice import PopupDictationTarget, VoiceCapabilityPhase, VoiceCaptureAdmission, VoiceCaptureId, VoiceCapturePhase, VoiceCaptureTarget, VoiceDraftTarget, VoiceInlineTarget, VoiceEngineListening, VoiceEngineEnded, VoiceEngineSetupFailed, VoiceLanguageChangeId, VoiceProjection, VoiceTransportFailure
from ClipAI.services.voice_input import CancelVoiceCapture as CancelVoiceCaptureEffect
from ClipAI.services.voice_input import FinalizeVoiceDraft, FinalizeVoiceFollowUp, PersistVoiceDisabled, PersistVoiceEnabled, PersistVoiceLanguage, PrepareVoiceSetup, RestoreVoiceFollowUp, RestoreVoiceReview, ShutdownVoiceEngine, StartVoiceCapture, StopVoiceCapture as StopVoiceCaptureEffect, VoiceEffect, VoiceInputController, VoiceTransition
from ClipAI.services.voice_input import CancelInlinePaste, CancelInlineRefinement, CopyInlineText, DeliverPopupDictation, PasteInlineDictation, DiscardInlineDictation, TransferInlineDictation


VOICE_MIC_HOLD_SECONDS = 0.18
INLINE_REFINE_CANCEL_ACK_SECONDS = 6.0
inline_trace_logger = logging.getLogger("clipai.inline_trace")


def _trace_inline(stage: str, interaction_id: str, *, capture_id: str = "", operation_id: str = "", mode: str = "", outcome: str = "") -> None:
    """Record only allowlisted lifecycle metadata in the existing diagnostics log."""
    inline_trace_logger.info(
        "Inline trace monotonic_ns=%d stage=%s interaction_id=%s capture_id=%s operation_id=%s mode=%s outcome=%s",
        time.monotonic_ns(), stage, interaction_id, capture_id, operation_id, mode, outcome,
    )


def _schedule_watchdog(delay_seconds: float, callback: Callable[[], None]) -> threading.Timer:
    timer = threading.Timer(delay_seconds, callback)
    timer.daemon = True
    timer.start()
    return timer


class _CancellableTimer(Protocol):
    def cancel(self) -> None: ...


class VoiceInputRuntimeModule:
    """Routes typed Voice effects without retaining Voice domain state."""

    def __init__(
        self,
        *,
        controller: VoiceInputController,
        engine: VoiceInputEngine,
        workflows: WorkflowRuntimeModule,
        paste_target_reader: Callable[[], PasteTarget | None],
        inline_input_mode_reader: Callable[[], InlineInputMode] = lambda: "choice",
        capture_external_target: Callable[[], PasteTarget | None] | None = None,
        persist_enabled: Callable[[str], None] = lambda _setup_id: None,
        persist_disabled: Callable[[str], None] = lambda _disable_id: None,
        persist_language: Callable[[str, str], None] = lambda _operation_id, _language: None,
        complete_voice_preference: Callable[[str, str], None] = lambda _operation_id, _error: None,
        dispatch: Callable[[object], None] = lambda _command: None,
        projection_sink: Callable[[VoiceProjection], None] = lambda _projection: None,
        setup_presenter: VoiceSetupPresenter | None = None,
        focused_surface_reader: Callable[[], ControlSurfaceRef | None] = lambda: None,
        open_permission_settings: Callable[[], None] = lambda: None,
        watchdog_schedule: Callable[[float, Callable[[], None]], object] = _schedule_watchdog,
        hold_schedule: Callable[[float, Callable[[], None]], _CancellableTimer] = _schedule_watchdog,
        monotonic_clock: Callable[[], float] = time.monotonic,
        notifier: UserNotifier | None = None,
        inline_presenter: InlineDictationPresenter | None = None,
        paste_inline: Callable[[str, PasteTarget | None, bool, str, str], bool | None] = lambda _text, _target, _refine, _interaction_id, _operation_id: None,
        cancel_inline_paste: Callable[[str], None] = lambda _operation_id: None,
        cancel_inline_refinement: Callable[[str], bool] = lambda _operation_id: False,
        copy_inline: Callable[[str, str, str], None] = lambda _text, _interaction_id, _operation_id: None,
        open_dictation_panel: Callable[[ModifierHoldId, str], bool] = lambda _hold_id, _text: False,
        freeze_popup_dictation: Callable[[VoiceCaptureAdmission], PopupDictationTarget | None] = lambda _admission: None,
        insert_popup_dictation: Callable[[PopupDictationTarget, str], bool] = lambda _target, _text: False,
    ) -> None:
        self._controller = controller
        self._engine = engine
        self._workflows = workflows
        self._paste_target_reader = paste_target_reader
        self._inline_input_mode_reader = inline_input_mode_reader
        self._inline_preview_press: tuple[ShortcutPressId, str] | None = None
        self._capture_external_target = capture_external_target or paste_target_reader
        self._persist_enabled = persist_enabled
        self._persist_disabled = persist_disabled
        self._persist_language = persist_language
        self._complete_voice_preference = complete_voice_preference
        self._dispatch = dispatch
        self._projection_sink = projection_sink
        self._setup_presenter = setup_presenter
        self._focused_surface_reader = focused_surface_reader
        self._open_permission_settings = open_permission_settings
        self._hold_schedule = hold_schedule
        self._watchdog_schedule = watchdog_schedule
        self._notifier = notifier
        self._inline_presenter = inline_presenter
        self._paste_inline = paste_inline
        self._cancel_inline_paste = cancel_inline_paste
        self._cancel_inline_refinement = cancel_inline_refinement
        self._copy_inline = copy_inline
        self._open_dictation_panel = open_dictation_panel
        self._freeze_popup_dictation = freeze_popup_dictation
        self._insert_popup_dictation = insert_popup_dictation
        self._timing = VoiceCaptureTiming(watchdog_schedule, monotonic_clock, dispatch, controller.press_id_for_capture)
        self._pending_presses: dict[ShortcutPressId, VoiceCaptureTarget] = {}
        self._hold_timers: dict[ShortcutPressId, _CancellableTimer] = {}
        self._capturing_presses: set[ShortcutPressId] = set()

    def admit_entry_panel_open(self) -> bool:
        if not self._pending_presses and self._controller.projection.capture_phase not in {
            VoiceCapturePhase.STARTING,
            VoiceCapturePhase.LISTENING,
            VoiceCapturePhase.STOP_REQUESTED,
            VoiceCapturePhase.FINALIZING,
            VoiceCapturePhase.CANCEL_REQUESTED,
        }:
            return True
        self._notify_shortcut_rejected(
            "Voice Input is active. Finish or cancel it before opening the Action panel."
        )
        return False

    def transfer_inline_to_entry_panel(self, hold_id: ModifierHoldId) -> bool:
        transition = self._controller.request_entry_panel_transfer(hold_id)
        if transition.ignored:
            return False
        self._execute(transition)
        return True

    def handle_shortcut_started(self, command: ShortcutPressStarted) -> bool:
        if self._controller.projection.capability in {VoiceCapabilityPhase.SETUP_REQUIRED, VoiceCapabilityPhase.DISABLED}:
            return False
        if self._controller.has_pending_inline_choice():
            self._notify_shortcut_rejected("Finish or cancel the pending dictation first.")
            return False
        admission = self._admit_shortcut()
        if admission.kind == "rejected":
            self._notify_shortcut_rejected(admission.message)
            return False
        if admission.kind == "continue":
            return True
        self._timing.begin_press(command.press_id)
        if admission.kind in {"voice_review", "follow_up"}:
            assert admission.target is not None
            frozen = admission.target
        else:
            frozen = self._create_shortcut_draft(admission.workflow_id)
        self._pending_presses[command.press_id] = frozen
        self._arm_mic_hold(command.press_id)
        return True

    def _notify_shortcut_rejected(self, message: str) -> None:
        if self._notifier is not None:
            self._notifier.notify("Voice Input", message)

    def handle_shortcut_invoked(self, command: ShortcutPressInvoked) -> bool:
        if command.press_type != "short" or self._controller.projection.capability not in {
            VoiceCapabilityPhase.SETUP_REQUIRED, VoiceCapabilityPhase.DISABLED,
        }:
            return True
        admission = self._admit_shortcut()
        if admission.kind == "rejected":
            self._notify_shortcut_rejected(admission.message)
            return False
        if admission.kind == "create":
            self._create_shortcut_draft(admission.workflow_id)
        return True

    def _admit_shortcut(self) -> VoiceCaptureAdmission:
        return self._workflows.admit_voice_capture(VoiceCaptureIntent(
            "shortcut",
            focused_surface=self._focused_surface_reader(),
            active_voice_workflow_id=self._controller.projection.workflow_id,
        ))

    def _create_shortcut_draft(self, workflow_id: str | None) -> VoiceDraftTarget:
        target = self._capture_external_target() or self._paste_target_reader()
        workflow_id = workflow_id or uuid.uuid4().hex
        self._workflows.create_voice_workflow(workflow_id, target)
        return VoiceDraftTarget(workflow_id, 0, target, 0, 0)

    def handle_shortcut_ended(self, command: ShortcutPressEnded) -> bool:
        self._timing.discard_press(command.press_id)
        self._cancel_mic_hold(command.press_id)
        armed = self._pending_presses.pop(command.press_id, None) is not None
        capturing = command.press_id in self._capturing_presses
        self._capturing_presses.discard(command.press_id)
        if not capturing:
            return armed
        if command.outcome == "cancelled":
            transition = self._controller.abandon_press(command.press_id)
        else:
            transition = self._controller.request_release_for_press(command.press_id)
        if transition.ignored:
            return False
        self._execute(transition)
        return True

    def close_workflow(self, workflow_id: str) -> bool:
        self._cancel_all_mic_holds()
        transition = self._controller.cancel_capture_for_workflow(workflow_id)
        if transition.ignored:
            return False
        self._execute(transition)
        return True

    def _start_popup_capture(self, command: StartPopupVoiceCapture) -> VoiceTransition:
        admission = self._workflows.admit_voice_capture(
            VoiceCaptureIntent("popup", workflow_id=command.workflow_id)
        )
        if admission.kind not in {"voice_review", "follow_up"} or admission.target is None:
            return VoiceTransition(self._controller.projection, ignored=True)
        return self._controller.request_capture(command.capture_id, admission.target)

    def handle_inline_shortcut_event(self, event: ShortcutPressStarted | ShortcutPressThresholdReached | ShortcutPressEnded) -> None:
        if isinstance(event, ShortcutPressStarted):
            identity = self._controller.active_inline_interaction_id()
            self._inline_preview_press = (event.press_id, identity) if identity is not None else None
            return
        pending = self._inline_preview_press
        if pending is None or pending[0] != event.press_id:
            return
        if isinstance(event, ShortcutPressEnded):
            self._inline_preview_press = None
        transition = self._controller.preview_inline_refinement(pending[1], active=isinstance(event, ShortcutPressThresholdReached))
        if not transition.ignored:
            self._execute(transition)

    def toggle_inline_dictation(self, press_type: PressType = "short") -> bool:
        if self._controller.projection.capability in {VoiceCapabilityPhase.SETUP_REQUIRED, VoiceCapabilityPhase.DISABLED}:
            return False
        active = self._controller.active_inline_capture_id()
        interaction_id = self._controller.active_inline_interaction_id() or ""
        mode: str = ""
        if active is not None:
            transition = self._controller.request_stop(active, inline_delivery=(press_type == "long"))
        else:
            old_interaction_id = self._controller.inline_interaction_id()
            if old_interaction_id is not None:
                terminal = self._controller.dismiss_inline_terminal(old_interaction_id)
                if not terminal.ignored:
                    self._execute(terminal)
            if self._controller.has_pending_inline_choice():
                transition = self._controller.confirm_inline_settlement(old_interaction_id or "", press_type == "long")
                if transition.ignored:
                    self._notify_shortcut_rejected("Finish or cancel the pending dictation first.")
                    return False
                _trace_inline("choice_shortcut", old_interaction_id or "", outcome=press_type)
                self._execute(transition)
                return True
            popup_target = None
            surface = self._focused_surface_reader()
            if self._controller.projection.capture_id is not None or surface is not None and surface.kind != "workflow":
                self._notify_shortcut_rejected("請先完成目前的操作，再開始聽寫。")
                return False
            if surface is not None:
                admission = self._workflows.admit_voice_capture(
                    VoiceCaptureIntent("inline", workflow_id=surface.surface_id, focused_surface=surface),
                )
                if admission.kind in {"popup_editor", "follow_up"} and self._controller.projection.capability is VoiceCapabilityPhase.READY:
                    popup_target = self._freeze_popup_dictation(admission)
                if popup_target is None:
                    self._notify_shortcut_rejected(admission.message or "目前的 Popup 欄位無法使用聽寫。")
                    return False
            target = self._capture_external_target() if popup_target is None else None
            mode = self._inline_input_mode_reader()
            capture_id = VoiceCaptureId(f"inline-{uuid.uuid4().hex}")
            interaction_id = f"inline-interaction-{uuid.uuid4().hex}"
            transition = self._controller.request_capture(
                capture_id, VoiceInlineTarget(interaction_id, target, mode, popup_target)
            )
            if not transition.ignored and self._inline_presenter is not None:
                self._inline_presenter.open_inline_dictation(
                    interaction_id, mode,
                    popup_workflow_id=popup_target.workflow_id if popup_target is not None else None,
                )
        if transition.ignored:
            self._notify_shortcut_rejected("Voice Input is busy. Finish or cancel the current dictation.")
            return False
        _trace_inline("stop_requested" if active is not None else "capture_requested", interaction_id,
                      capture_id=str(active or capture_id), mode=mode, outcome=press_type)
        self._execute(transition)
        return True

    def cancel_inline_dictation(self, interaction_id: str | None = None) -> bool:
        active_id = self._controller.active_inline_interaction_id() or ""
        transition = self._controller.cancel_inline(interaction_id)
        if transition.ignored:
            return False
        _trace_inline("discard_requested", active_id)
        self._execute(transition)
        return True

    def handle_inline_paste_completion(self, command: PasteOperationCompleted) -> bool:
        origin = command.origin
        if not isinstance(origin, InlineOrigin):
            return False
        transition = self._controller.complete_inline_paste(origin.interaction_id, command.operation_id, command.outcome)
        if transition.ignored:
            return False
        _trace_inline("paste_terminal", origin.interaction_id, operation_id=command.operation_id, outcome=command.outcome.state)
        self._execute(transition)
        return True

    def handle(self, command: OpenVoiceSetup | OpenVoicePermissionSettings | EnableVoiceInput | RetryVoiceInputSetup | DisableVoiceInput | VoiceDisableShutdownCompleted | VoiceDisablePreferenceSaved | VoiceEngineEventReceived | VoicePreferenceSaved | StartPopupVoiceCapture | StopVoiceCapture | CancelVoiceCapture | VoiceCaptureHoldElapsed | VoiceCaptureCountdownTick | VoiceCaptureCountdownTickForCapture | VoiceCaptureTimeout | VoiceCaptureWatchdogExpired | VoiceFinalizeWatchdogExpired | VoiceSilenceWatchdogExpired | ToggleInlineDictation | ConfirmInlineDictation | CancelInlineDictation | CopyInlineDictation | InlineDictationCopyCompleted | InlineDictationRefineSettled | InlineDictationRefineCancelAccepted | InlineDictationRefineCancelTimedOut | DismissInlineDictationTerminal | SetVoiceLanguage | VoiceLanguagePreferenceSaved | UpdateVoiceDraft) -> bool:
        if isinstance(command, ToggleInlineDictation):
            return self.toggle_inline_dictation(command.press_type)
        if isinstance(command, ConfirmInlineDictation):
            transition = self._controller.confirm_inline_settlement(command.interaction_id, command.refine)
            if transition.ignored:
                return False
            self._execute(transition)
            return True
        if isinstance(command, CancelInlineDictation):
            return self.cancel_inline_dictation(command.interaction_id)
        if isinstance(command, CopyInlineDictation):
            transition = self._controller.request_inline_copy(command.interaction_id)
            if transition.ignored:
                return False
            self._execute(transition)
            return True
        if isinstance(command, InlineDictationCopyCompleted):
            transition = self._controller.complete_inline_copy(command.interaction_id, command.operation_id, command.error)
            if transition.ignored:
                return False
            self._execute(transition)
            return True
        if isinstance(command, InlineDictationRefineSettled):
            transition = self._controller.complete_inline_refinement(command.interaction_id, command.operation_id, command.text, error=command.error, failure_reason=command.failure_reason)
            if transition.ignored:
                _trace_inline("late_refine_ignored", command.interaction_id, operation_id=command.operation_id)
                return False
            _trace_inline("refine_settled", command.interaction_id, operation_id=command.operation_id,
                          outcome=command.failure_reason or ("failed" if command.error or not command.text.strip() else "completed"))
            self._execute(transition)
            return True
        if isinstance(command, InlineDictationRefineCancelAccepted):
            transition = self._controller.accept_inline_refinement_cancellation(command.interaction_id, command.operation_id, command.accepted)
            if transition.ignored:
                return False
            self._execute(transition)
            return True
        if isinstance(command, InlineDictationRefineCancelTimedOut):
            transition = self._controller.note_inline_refinement_cancel_timeout(command.interaction_id, command.operation_id)
            if transition.ignored:
                return False
            _trace_inline("refine_cancel_unconfirmed", command.interaction_id, operation_id=command.operation_id)
            self._execute(transition)
            return True
        if isinstance(command, DismissInlineDictationTerminal):
            transition = self._controller.dismiss_inline_terminal(command.interaction_id)
            if transition.ignored:
                return False
            self._execute(transition)
            return True
        if isinstance(command, VoiceCaptureHoldElapsed):
            return self._open_mic_for_press(command.press_id)
        if isinstance(command, OpenVoiceSetup):
            if self._setup_presenter is not None:
                self._setup_presenter.show_voice_setup()
            return True
        if isinstance(command, OpenVoicePermissionSettings):
            self._open_permission_settings()
            return True
        if isinstance(command, RetryVoiceInputSetup):
            transition = self._controller.request_setup(command.setup_id)
            if transition.ignored:
                return False
            try:
                self._engine.reset_permission_profile()
            except OSError:
                transition = self._controller.complete_setup(VoiceEngineSetupFailed(
                    command.setup_id,
                    VoiceTransportFailure.INITIALIZATION_FAILED,
                    "ClipAI could not reset its microphone permission. Close any ClipAI helper windows and try again.",
                ))
            self._execute(transition)
            return True
        if isinstance(command, VoiceCaptureWatchdogExpired):
            transition = self._controller.expire_capture_watchdog(command.press_id)
        elif isinstance(command, VoiceCaptureCountdownTick):
            transition = self._controller.note_capture_countdown(
                command.press_id,
                command.remaining_seconds,
            )
        elif isinstance(command, VoiceCaptureCountdownTickForCapture):
            transition = self._controller.note_capture_countdown_for_capture(
                command.capture_id,
                command.remaining_seconds,
            )
        elif isinstance(command, VoiceCaptureTimeout):
            if not self._timing.has_deadline:
                return False
            transition = self._controller.request_stop(command.capture_id)
        elif isinstance(command, VoiceFinalizeWatchdogExpired):
            transition = self._controller.force_settle_pending_stop(command.capture_id)
        elif isinstance(command, VoiceSilenceWatchdogExpired):
            transition = self._controller.note_silence_timeout(command.capture_id)
        elif isinstance(command, StartPopupVoiceCapture):
            transition = self._start_popup_capture(command)
        elif isinstance(command, EnableVoiceInput):
            transition = self._controller.request_setup(command.setup_id)
        elif isinstance(command, DisableVoiceInput):
            transition = self._controller.request_disable(command.disable_id)
        elif isinstance(command, VoiceDisableShutdownCompleted):
            transition = self._controller.complete_disable_shutdown(command.disable_id, command.error)
        elif isinstance(command, VoiceDisablePreferenceSaved):
            self._complete_voice_preference(command.disable_id, command.error)
            transition = self._controller.complete_disable_preference(command.disable_id, command.error)
        elif isinstance(command, VoiceEngineEventReceived):
            inline_interaction_id = self._controller.active_inline_interaction_id()
            inline_capture_id = self._controller.active_inline_capture_id()
            transition = self._controller.observe_engine(command.event)
            if not transition.ignored and inline_interaction_id is not None and inline_capture_id == getattr(command.event, "capture_id", None):
                if isinstance(command.event, VoiceEngineListening):
                    _trace_inline("listening", inline_interaction_id, capture_id=str(inline_capture_id))
                elif isinstance(command.event, VoiceEngineEnded):
                    _trace_inline("recognition_settled", inline_interaction_id, capture_id=str(inline_capture_id),
                                  outcome="content_available" if self._controller.inline_interaction_id() else "empty_or_cancelled")
        elif isinstance(command, VoicePreferenceSaved):
            self._complete_voice_preference(command.setup_id, command.error)
            transition = self._controller.complete_enable_save(command.setup_id, command.error)
        elif isinstance(command, StopVoiceCapture):
            transition = self._controller.request_stop(command.capture_id)
        elif isinstance(command, SetVoiceLanguage):
            operation_id = command.operation_id or VoiceLanguageChangeId(uuid.uuid4().hex)
            transition = self._controller.set_language(command.language, operation_id)
        elif isinstance(command, VoiceLanguagePreferenceSaved):
            self._complete_voice_preference(command.operation_id, command.error)
            transition = self._controller.complete_language_save(command.operation_id, command.error)
            if not transition.ignored and command.error and self._notifier is not None:
                self._notifier.notify("Voice Input", command.error)
        elif isinstance(command, UpdateVoiceDraft):
            controller = self._workflows.controller_for(command.workflow_id)
            return controller is not None and controller.edit_voice_draft(command.expected_revision, command.text) is not None
        else:
            transition = self._controller.request_cancel(command.capture_id)
        if transition.ignored:
            return False
        self._execute(transition)
        return True

    def stop(self) -> None:
        self._cancel_all_mic_holds()
        self._timing.cancel_all()
        if self._inline_presenter is not None:
            self._inline_presenter.close_inline_dictation()
        self._engine.shutdown()

    def _open_mic_for_press(self, press_id: ShortcutPressId) -> bool:
        self._cancel_mic_hold(press_id)
        target = self._pending_presses.pop(press_id, None)
        if target is None:
            self._timing.discard_press(press_id)
            return False
        transition = self._controller.request_capture_for_press(press_id, target)
        if transition.ignored:
            self._timing.discard_press(press_id)
            return False
        self._capturing_presses.add(press_id)
        self._execute(transition)
        return True

    def _arm_mic_hold(self, press_id: ShortcutPressId) -> None:
        self._cancel_mic_hold(press_id)
        self._hold_timers[press_id] = self._hold_schedule(
            VOICE_MIC_HOLD_SECONDS,
            lambda: self._hold_timer_elapsed(press_id),
        )

    def _hold_timer_elapsed(self, press_id: ShortcutPressId) -> None:
        if press_id in self._hold_timers:
            self._dispatch(VoiceCaptureHoldElapsed(press_id))

    def _cancel_mic_hold(self, press_id: ShortcutPressId) -> None:
        timer = self._hold_timers.pop(press_id, None)
        if timer is not None:
            timer.cancel()

    def _cancel_all_mic_holds(self) -> None:
        for press_id in tuple(self._hold_timers):
            self._cancel_mic_hold(press_id)
        self._pending_presses.clear()
        self._timing.clear_presses()

    def _execute(self, transition: VoiceTransition) -> None:
        self._timing.observe(transition.projection)
        if (
            transition.projection.capture_phase is VoiceCapturePhase.LISTENING
            and self._timing.has_deadline
            and transition.projection.remaining_seconds is None
            and transition.projection.capture_id is not None
        ):
            capture_id = transition.projection.capture_id
            press_id = self._controller.press_id_for_capture(capture_id)
            countdown = (
                self._controller.note_capture_countdown(press_id, 120)
                if press_id is not None
                else self._controller.note_capture_countdown_for_capture(capture_id, 120)
            )
            if not countdown.ignored:
                transition = countdown
        self._projection_sink(transition.projection)
        if transition.inline_view is not None and self._inline_presenter is not None:
            self._inline_presenter.present_inline_dictation(transition.inline_view)
        if self._setup_presenter is not None:
            self._setup_presenter.set_voice_projection(transition.projection)
        if transition.projection.capability is VoiceCapabilityPhase.READY and self._setup_presenter is not None:
            self._setup_presenter.close_voice_setup()
        elif (
            transition.projection.capability is VoiceCapabilityPhase.PERMISSION_BLOCKED
            and transition.projection.capture_id is None
            and self._setup_presenter is not None
        ):
            self._setup_presenter.show_voice_setup()
        if transition.projection.workflow_id is not None:
            controller = self._workflows.controller_for(transition.projection.workflow_id)
            if controller is not None:
                controller.project_voice_capture(transition.projection)
        for effect in transition.effects:
            self._execute_effect(effect)
        if transition.inline_trace is not None:
            trace = transition.inline_trace
            _trace_inline(trace.stage, trace.interaction_id, outcome=trace.outcome)

    def _execute_effect(self, effect: VoiceEffect) -> None:
        if isinstance(effect, PrepareVoiceSetup):
            self._engine.prepare(effect.setup_id, effect.language)
        elif isinstance(effect, PersistVoiceEnabled):
            self._persist_enabled(effect.setup_id)
        elif isinstance(effect, PersistVoiceDisabled):
            self._persist_disabled(effect.disable_id)
        elif isinstance(effect, PersistVoiceLanguage):
            self._persist_language(effect.operation_id, effect.language)
        elif isinstance(effect, ShutdownVoiceEngine):
            try:
                self._engine.shutdown()
            except Exception as exc:
                self._dispatch(VoiceDisableShutdownCompleted(effect.disable_id, str(exc)))
            else:
                self._dispatch(VoiceDisableShutdownCompleted(effect.disable_id))
        elif isinstance(effect, StartVoiceCapture):
            self._timing.capture_started(effect.capture_id)
            self._engine.start_capture(effect.capture_id, effect.language, sequence_start=effect.sequence_start)
        elif isinstance(effect, StopVoiceCaptureEffect):
            self._engine.stop_capture(effect.capture_id)
        elif isinstance(effect, CancelVoiceCaptureEffect):
            self._engine.cancel_capture(effect.capture_id)
        elif isinstance(effect, RestoreVoiceReview):
            controller = self._workflows.controller_for(effect.target.workflow_id)
            if controller is not None:
                controller.restore_voice_review(effect.target, effect.message)
        elif isinstance(effect, DeliverPopupDictation) and not effect.refine:
            inserted = self._insert_popup_dictation(effect.target, effect.text)
            self._execute(self._controller.complete_popup_dictation(
                effect.interaction_id, effect.operation_id, inserted,
            ))
        elif isinstance(effect, (PasteInlineDictation, DeliverPopupDictation)):
            _trace_inline("refine_requested" if effect.refine else "paste_requested", effect.interaction_id,
                          operation_id=effect.operation_id)
            target = effect.target if isinstance(effect, PasteInlineDictation) else None
            admitted = self._paste_inline(effect.text, target, effect.refine, effect.interaction_id, effect.operation_id)
            if effect.refine and admitted:
                _trace_inline("refine_admitted", effect.interaction_id, operation_id=effect.operation_id)
                transition = self._controller.accept_inline_refinement_admission(effect.interaction_id, effect.operation_id)
                if not transition.ignored:
                    self._execute(transition)
        elif isinstance(effect, CancelInlineRefinement):
            _trace_inline("refine_cancel_requested", effect.interaction_id, operation_id=effect.operation_id)
            accepted = self._cancel_inline_refinement(effect.operation_id)
            self._dispatch(InlineDictationRefineCancelAccepted(effect.interaction_id, effect.operation_id, accepted))
            self._watchdog_schedule(
                INLINE_REFINE_CANCEL_ACK_SECONDS,
                lambda: self._dispatch(InlineDictationRefineCancelTimedOut(effect.interaction_id, effect.operation_id)),
            )
        elif isinstance(effect, CancelInlinePaste):
            _trace_inline("paste_cancel_requested", effect.interaction_id, operation_id=effect.operation_id)
            self._cancel_inline_paste(effect.operation_id)
        elif isinstance(effect, CopyInlineText):
            self._copy_inline(effect.text, effect.interaction_id, effect.operation_id)
        elif isinstance(effect, TransferInlineDictation):
            try:
                opened = self._open_dictation_panel(effect.hold_id, effect.text)
            except Exception:
                logging.getLogger(__name__).warning("Could not open dictation Action panel")
                opened = False
            settlement = self._controller.complete_entry_panel_transfer(effect.interaction_id, opened)
            if not settlement.ignored:
                self._execute(settlement)
        elif isinstance(effect, DiscardInlineDictation):
            _trace_inline("discard_terminal", effect.interaction_id, outcome="failed" if effect.message else "discarded")
        elif isinstance(effect, FinalizeVoiceDraft):
            controller = self._workflows.controller_for(effect.target.workflow_id)
            if controller is not None:
                controller.apply_voice_finalization(effect.target, effect.text, effect.warning)
        elif isinstance(effect, RestoreVoiceFollowUp):
            controller = self._workflows.controller_for(effect.target.workflow_id)
            if controller is not None:
                controller.restore_voice_follow_up(effect.capture_id, effect.target, effect.message)
        else:
            assert isinstance(effect, FinalizeVoiceFollowUp)
            controller = self._workflows.controller_for(effect.target.workflow_id)
            if controller is not None:
                controller.apply_voice_follow_up_finalization(
                    effect.capture_id,
                    effect.target,
                    effect.text,
                    effect.warning,
                )
