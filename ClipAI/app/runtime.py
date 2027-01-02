from __future__ import annotations

from ClipAI.core.commands import SetAutomaticSpeechPaused
from ClipAI.core.commands import ShortcutPressThresholdReached

from ClipAI.core.commands import ExpireInputRecovery, UseWorkflowClipboard, ActionFeedbackCompleted, ActionLanguagePackSelectionCompleted, ActivateWorkflow, ArchiveResult, CancelSession, CancelVoiceCapture, CloseAbout, CloseEntryPanel, ClosePersonalStyles, CloseProviderSettings, CloseSession, CloseShortcutGuide, ContextualSourceCaptured, ContextualSourceCaptureFailed, ControlSurfaceActivated, ControlSurfaceReleased, CopyResult, DisableVoiceInput, EnableVoiceInput, EntryPanelActionSelected, EntryPanelBack, EntryPanelDensityPreferencesCompleted, EntryPanelDigitPressed, EntryPanelInputPreparationCompleted, EntryPanelInputPreparationFailed, EntryPanelInputPreparationProgress, EntryPanelSlotSelected, EntryPanelToggleDensity, ExportDiagnostics, ExternalForegroundChanged, FollowUp, GuidancePreferencesCompleted, ImportPersonalStyle, InterruptionRequested, InterruptAll, InterruptCurrent, NavigateWorkflowBack, OpenAbout, OpenContextualQuestion, OpenPersonalStyles, OpenProviderSettings, OpenShortcutGuide, OpenUnifiedEntryPanel, OpenVoicePermissionSettings, OpenVoiceSetup, PasteOperationCompleted, PasteResult, PersonalStyleOperationCompleted, RefineVoiceDraftInPlace, RefreshProviderModels, RegenerateResult, ReloadConfiguration, ResetFirstUseHints, RetryEntryPanelInput, UseEntryPanelClipboard, RetryVoiceInputSetup, SelectActionLanguagePack, SelectPersonalStyle, SelectProvider, SelectProviderModel, SelectShortcutGuideItem, SetEntryPanelDensity, SetFirstUseHintsEnabled, SetSpeechSpeed, SetVoiceLanguage, ShortcutAttemptRejected, ShortcutInputEvent, ShortcutKeyStateChanged, ShortcutPressEnded, ShortcutPressInvoked, ShortcutPressStarted, ShutdownApplication, SpeakAcceptedResult, SpeakSelectionOrClipboard, SpeechSpeedPreferencesCompleted, StartAction, StartPopupVoiceCapture, StopVoiceCapture, SubmitActionFeedback, SubmitContextualQuestion, TogglePin, ToggleSpeech, UpdateVoiceDraft, ValidateAndSaveProviderSettings, VoiceCaptureCountdownTick, VoiceCaptureCountdownTickForCapture, VoiceCaptureHoldElapsed, VoiceCaptureTimeout, VoiceCaptureWatchdogExpired, VoiceDisablePreferenceSaved, VoiceDisableShutdownCompleted, VoiceEngineEventReceived, VoiceLanguagePreferenceSaved, VoicePreferenceSaved, VoiceSilenceWatchdogExpired, WorkflowAttentionCompleted, WorkflowStepAccepted
from ClipAI.core.commands import CancelInlineDictation, DismissInlineDictationTerminal, ToggleInlineDictation, ConfirmInlineDictation, InlineDictationRefineSettled, InlineDictationRefineCancelAccepted, InlineDictationRefineCancelTimedOut, VoiceFinalizeWatchdogExpired
from ClipAI.core.commands import SetInlineInputMode, InlineInputModePreferencesCompleted
from ClipAI.core.commands import CopyInlineDictation, InlineDictationCopyCompleted
from dataclasses import dataclass, replace
from ClipAI.core.models import SelectionSource, ShortcutPressId
from ClipAI.core.state import CancellationToken
from ClipAI.core.models import InlineOrigin, WorkflowOrigin
from ClipAI.services.english_direct_paste import english_shortcut
from ClipAI.platform.uia_fixture_paste import trial_trace
from ClipAI.core.models import DIRECT_OUTPUT_ACTIONS, ENGLISH_TRANSLATION, EntryActionRef
from collections.abc import Callable
from contextlib import ExitStack
from typing import cast
import logging
import queue

from ClipAI.app.runtime_activity import RuntimeActivityTracker
from ClipAI.app.runtime_interruption import InterruptionRuntimeModule
from ClipAI.core.commands import SetPopupSpeechSpeed
from ClipAI.services.user_preferences import SPEECH_SPEED_RATES
from ClipAI.app.runtime_outputs import ResultOutputRuntimeCommand, ResultOutputRuntimeModule
from ClipAI.app.runtime_entry_panel import EntryPanelRuntimeCommand, EntryPanelRuntimeModule
from ClipAI.app.runtime_provider_configuration import ProviderConfigurationRuntimeModule, ProviderRuntimeCommand
from ClipAI.app.runtime_personal_styles import PersonalStyleRuntimeCommand, PersonalStyleRuntimeModule
from ClipAI.app.runtime_shortcut_guide import ShortcutGuideRuntimeCommand, ShortcutGuideRuntimeModule
from ClipAI.app.runtime_action_feedback import ActionFeedbackRuntimeCommand, ActionFeedbackRuntimeModule
from ClipAI.core.commands import EnglishDirectPasteCompleted, SetActionDirectPaste, SetEnglishDirectPaste, PopupOpacityPreferencesCompleted, SetPopupOpacity
from ClipAI.core.commands import CloseShortcutOutputSettings, OpenShortcutOutputSettings
from ClipAI.app.runtime_user_preferences import UserPreferencesRuntimeCommand, UserPreferencesRuntimeModule
from ClipAI.app.runtime_action_language import ActionLanguageRuntimeCommand, ActionLanguageRuntimeModule
from ClipAI.app.runtime_managed_update import ManagedUpdateRuntimeCommand, ManagedUpdateRuntimeModule
from ClipAI.app.runtime_workflows import HeadlessWorkflowFinished, WorkflowInvocationFailed, WorkflowRuntimeCommand, WorkflowRuntimeModule, WorkflowSnapshotReady
from ClipAI.app.runtime_voice_input import VoiceInputRuntimeModule
from ClipAI.app.task_supervisor import TaskSupervisor
from ClipAI.app.provider_execution import ProviderExecutionModule
from ClipAI.core.commands import ExpireInputRecovery, UseWorkflowClipboard, ActionFeedbackCompleted, ActionLanguagePackSelectionCompleted, ActivateWorkflow, ArchiveResult, CancelSession, CancelVoiceCapture, CloseAbout, CloseEntryPanel, ClosePersonalStyles, CloseProviderSettings, CloseSession, CloseShortcutGuide, ContextualSourceCaptured, ContextualSourceCaptureFailed, ControlSurfaceActivated, ControlSurfaceReleased, CopyResult, DisableVoiceInput, EnableVoiceInput, EntryPanelActionSelected, EntryPanelBack, EntryPanelDensityPreferencesCompleted, EntryPanelDigitPressed, EntryPanelInputPreparationCompleted, EntryPanelInputPreparationFailed, EntryPanelInputPreparationProgress, EntryPanelSlotSelected, EntryPanelToggleDensity, ExportDiagnostics, ExternalForegroundChanged, FollowUp, GuidancePreferencesCompleted, ImportPersonalStyle, InterruptionRequested, InterruptAll, InterruptCurrent, NavigateWorkflowBack, OpenAbout, OpenContextualQuestion, OpenPersonalStyles, OpenProviderSettings, OpenShortcutGuide, OpenUnifiedEntryPanel, OpenVoicePermissionSettings, OpenVoiceSetup, PasteOperationCompleted, PasteResult, PersonalStyleOperationCompleted, RefreshProviderModels, ReloadConfiguration, ResetFirstUseHints, RetryEntryPanelInput, UseEntryPanelClipboard, RetryVoiceInputSetup, SelectActionLanguagePack, SelectPersonalStyle, SelectProvider, SelectProviderModel, SelectShortcutGuideItem, SetEntryPanelDensity, SetFirstUseHintsEnabled, SetSpeechSpeed, SetVoiceLanguage, ShortcutAttemptRejected, ShortcutInputEvent, ShortcutKeyStateChanged, ShortcutPressEnded, ShortcutPressInvoked, ShortcutPressStarted, ShutdownApplication, SpeakAcceptedResult, SpeakSelectionOrClipboard, SpeechSpeedPreferencesCompleted, StartAction, StartPopupVoiceCapture, StopVoiceCapture, SubmitActionFeedback, SubmitContextualQuestion, TogglePin, ToggleSpeech, UpdateVoiceDraft, ValidateAndSaveProviderSettings, VoiceCaptureCountdownTick, VoiceCaptureWatchdogExpired, VoiceDisablePreferenceSaved, VoiceDisableShutdownCompleted, VoiceEngineEventReceived, VoiceLanguagePreferenceSaved, VoicePreferenceSaved, VoiceSilenceWatchdogExpired, WorkflowAttentionCompleted, WorkflowStepAccepted
from ClipAI.core.commands import OpenGitHub
from ClipAI.core.commands import CheckForManagedUpdate, ManagedUpdateCheckCompleted, ManagedUpdatePreparationProgress
from ClipAI.core.models import ControlSurfaceRef, ShortcutObservationSnapshot
from ClipAI.core.ports import ApplicationView, ForegroundWindowMonitor, OperationTracker, RuntimeActivityReader, RuntimeComponent, ShortcutInput, ShortcutObservationLease
from ClipAI.services.provider_configuration import ProviderConfigurationResult
from ClipAI.services.shortcut_catalog import ShortcutCatalog
from ClipAI.services.user_control import UserControlCoordinator


_WORKFLOW_COMMANDS = (StartAction, ExpireInputRecovery, UseWorkflowClipboard, OpenContextualQuestion, SubmitContextualQuestion, ContextualSourceCaptured, ContextualSourceCaptureFailed, CloseSession, CancelSession, TogglePin, FollowUp, RegenerateResult, RefineVoiceDraftInPlace, ActivateWorkflow, NavigateWorkflowBack, WorkflowInvocationFailed, HeadlessWorkflowFinished, WorkflowSnapshotReady, WorkflowAttentionCompleted, WorkflowStepAccepted)
_OUTPUT_COMMANDS = (CopyResult, PasteResult, ArchiveResult, ToggleSpeech, SetPopupSpeechSpeed, SetAutomaticSpeechPaused, SpeakAcceptedResult, SpeakSelectionOrClipboard, ExportDiagnostics)
_PROVIDER_COMMANDS = (SelectProviderModel, SelectProvider, ReloadConfiguration, OpenProviderSettings, CloseProviderSettings, ValidateAndSaveProviderSettings, RefreshProviderModels, ProviderConfigurationResult)
_ACTION_FEEDBACK_COMMANDS = (SubmitActionFeedback, ActionFeedbackCompleted)
_USER_PREFERENCES_COMMANDS = (SetFirstUseHintsEnabled, ResetFirstUseHints, GuidancePreferencesCompleted, SetSpeechSpeed, SpeechSpeedPreferencesCompleted, SetEntryPanelDensity, EntryPanelDensityPreferencesCompleted, SetInlineInputMode, InlineInputModePreferencesCompleted, SetPopupOpacity, PopupOpacityPreferencesCompleted, SetActionDirectPaste, SetEnglishDirectPaste, EnglishDirectPasteCompleted)
_ACTION_LANGUAGE_COMMANDS = (SelectActionLanguagePack, ActionLanguagePackSelectionCompleted)
_SHORTCUT_GUIDE_COMMANDS = (OpenShortcutGuide, CloseShortcutGuide, SelectShortcutGuideItem)
_PERSONAL_STYLE_COMMANDS = (OpenPersonalStyles, ClosePersonalStyles, ImportPersonalStyle, SelectPersonalStyle, PersonalStyleOperationCompleted)
_SHORTCUT_INPUT_EVENTS = (
    ShortcutPressThresholdReached,
    ShortcutKeyStateChanged,
    ShortcutPressStarted,
    ShortcutPressInvoked,
    ShortcutPressEnded,
    ShortcutAttemptRejected,
)
_VOICE_COMMANDS = (OpenVoiceSetup, OpenVoicePermissionSettings, EnableVoiceInput, RetryVoiceInputSetup, DisableVoiceInput, VoiceDisableShutdownCompleted, VoiceDisablePreferenceSaved, VoiceEngineEventReceived, VoicePreferenceSaved, StartPopupVoiceCapture, StopVoiceCapture, CancelVoiceCapture, VoiceCaptureHoldElapsed, VoiceCaptureCountdownTick, VoiceCaptureCountdownTickForCapture, VoiceCaptureTimeout, VoiceCaptureWatchdogExpired, VoiceFinalizeWatchdogExpired, VoiceSilenceWatchdogExpired, ToggleInlineDictation, ConfirmInlineDictation, CancelInlineDictation, CopyInlineDictation, InlineDictationRefineSettled, InlineDictationRefineCancelAccepted, InlineDictationRefineCancelTimedOut, DismissInlineDictationTerminal, SetVoiceLanguage, VoiceLanguagePreferenceSaved, UpdateVoiceDraft)
_ENTRY_PANEL_COMMANDS = (OpenUnifiedEntryPanel, EntryPanelDigitPressed, EntryPanelInputPreparationCompleted, EntryPanelInputPreparationFailed, EntryPanelInputPreparationProgress, RetryEntryPanelInput, UseEntryPanelClipboard, CloseEntryPanel, EntryPanelActionSelected, EntryPanelSlotSelected, EntryPanelToggleDensity, EntryPanelBack)
logger = logging.getLogger("clipai.runtime")


@dataclass(frozen=True)
class _EditorFocusSettled:
    press_id: ShortcutPressId
    source: SelectionSource
    action: StartAction
    ready: bool


class AppRuntime:
    """Owns the command queue and desktop runtime lifecycle; modules own command policy."""

    def __init__(
        self,
        *,
        shortcuts: ShortcutCatalog,
        view: ApplicationView,
        supervisor: TaskSupervisor,
        provider_execution: ProviderExecutionModule,
        workflows: WorkflowRuntimeModule,
        result_output: ResultOutputRuntimeModule,
        provider_configuration: ProviderConfigurationRuntimeModule,
        action_feedback: ActionFeedbackRuntimeModule,
        user_preferences: UserPreferencesRuntimeModule,
        hotkey_registrar: Callable[
            [
                dict[str, dict[str, str]],
                Callable[[ShortcutInputEvent], None],
            ],
            ShortcutInput,
        ],
        tray_factory: Callable[[Callable[[], None]], RuntimeComponent] | None = None,
        operation_tracker: OperationTracker | None = None,
        shortcut_guide: ShortcutGuideRuntimeModule | None = None,
        foreground_monitor: ForegroundWindowMonitor | None = None,
        user_control: UserControlCoordinator | None = None,
        voice_input: VoiceInputRuntimeModule | None = None,
        personal_styles: PersonalStyleRuntimeModule | None = None,
        entry_panel: EntryPanelRuntimeModule | None = None,
        action_language: ActionLanguageRuntimeModule | None = None,
        managed_update: ManagedUpdateRuntimeModule | None = None,
        background_components: tuple[RuntimeComponent, ...] = (),
        activity: RuntimeActivityTracker | None = None,
        settle_editor_focus: Callable[[SelectionSource, CancellationToken], bool] | None = None,
        editor_is_current: Callable[[SelectionSource], bool] | None = None,
    ) -> None:
        self._settle_editor_focus = settle_editor_focus
        self._editor_is_current = editor_is_current
        self._pending_editor: tuple[ShortcutPressId, CancellationToken] | None = None
        self._shortcuts = shortcuts
        self._view = view
        self._supervisor = supervisor
        self._provider_execution = provider_execution
        self._workflow_module = workflows
        self._result_output_module = result_output
        self._provider_configuration_module = provider_configuration
        self._action_feedback_module = action_feedback
        self._user_preferences_module = user_preferences
        self._hotkey_registrar = hotkey_registrar
        self._tray_factory = tray_factory
        self._operation_tracker = operation_tracker
        self._shortcut_guide_module = shortcut_guide
        self._foreground_monitor = foreground_monitor
        self._user_control = user_control or UserControlCoordinator()
        self._voice_input_module = voice_input
        self._personal_styles_module = personal_styles
        self._entry_panel_module = entry_panel
        self._action_language_module = action_language
        self._managed_update_module = managed_update
        self._background_components = background_components
        self._workflow_module.bind_user_control(self._user_control)
        self._workflow_module.bind_direct_output(result_output)
        self._result_output_module.bind_user_control(self._user_control)
        self._provider_configuration_module.bind_user_control(self._user_control)
        self._commands: queue.Queue[object] = queue.Queue()
        self._activity = activity if activity is not None else RuntimeActivityTracker()
        self._listener: ShortcutInput | None = None
        self._shortcut_observation: ShortcutObservationLease | None = None
        self._tray: RuntimeComponent | None = None
        self._stopping = False
        self._view.set_command_sink(self.enqueue)
        self._interruption_module = InterruptionRuntimeModule(
            user_control=self._user_control, workflows=workflows,
            result_output=result_output, provider_configuration=provider_configuration,
            supervisor=supervisor, route=self._route,
            voice_input=voice_input, entry_panel=entry_panel,
        )

        # Provider configuration compatibility probes remain until that module's
        # tests migrate to constructor-injected presenters.
        self._provider_configuration = provider_configuration.coordinator

    @property
    def _model_selection_presenter(self):
        return self._provider_configuration_module._model_selection_presenter

    @_model_selection_presenter.setter
    def _model_selection_presenter(self, presenter) -> None:
        self._provider_configuration_module._model_selection_presenter = presenter

    @property
    def _provider_selection_presenter(self):
        return self._provider_configuration_module._provider_selection_presenter

    @_provider_selection_presenter.setter
    def _provider_selection_presenter(self, presenter) -> None:
        self._provider_configuration_module._provider_selection_presenter = presenter

    @property
    def activity(self) -> RuntimeActivityReader:
        return self._activity

    def enqueue(self, command: object) -> None:
        if not self._stopping:
            self._activity.accepted()
            self._commands.put(command)

    def start(self) -> None:
        for component in self._background_components:
            component.start()
        if self._foreground_monitor is not None:
            self._foreground_monitor.start()
        self._listener = self._hotkey_registrar(
            self._shortcuts.hotkey_map(),
            self.enqueue,
        )
        if self._tray_factory is not None:
            self._tray = self._tray_factory(lambda: self.enqueue(ShutdownApplication()))
            self._tray.start()

    def run_forever(self, *, on_started: Callable[[], None] | None = None) -> None:
        try:
            self.start()
            if on_started is not None:
                on_started()
            self._view.run(self.drain_commands)
        finally:
            self.stop()

    def drain_commands(self) -> None:
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            self._activity.drained(command)
            self._route(command)

    def stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self._cancel_editor_wait()
        self._activity.reset_presses()
        teardown = [
            self._managed_update_module.stop if self._managed_update_module is not None else None,
            self._foreground_monitor.stop if self._foreground_monitor is not None else None,
            self._workflow_module.stop,
            self._entry_panel_module.stop if self._entry_panel_module is not None else None,
            self._voice_input_module.stop if self._voice_input_module is not None else None,
            self._result_output_module.stop,
            self._close_shortcut_observation,
            self._stop_listener,
            self._stop_tray,
            self._provider_execution.shutdown,
            self._supervisor.shutdown,
            self._operation_tracker.stop if self._operation_tracker is not None else None,
            *(component.stop for component in self._background_components),
            self._view.stop,
        ]
        with ExitStack() as stack:
            for callback in reversed([item for item in teardown if item is not None]):
                stack.callback(self._safe_teardown, callback)

    def _safe_teardown(self, callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception:
            logger.exception("Runtime teardown failed callback_type=%s", type(callback).__name__)

    def _stop_listener(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.stop()

    def _stop_tray(self) -> None:
        tray, self._tray = self._tray, None
        if tray is not None:
            tray.stop()

    def show_last_error(self) -> None:
        self._workflow_module.show_last_error()

    def _cancel_editor_wait(self) -> None:
        if self._pending_editor is not None:
            _, token = self._pending_editor
            self._pending_editor = None
            token.cancel()

    def _wait_for_editor(self, press_id: ShortcutPressId, source: SelectionSource, action: StartAction) -> None:
        settle = self._settle_editor_focus
        assert settle is not None
        self._cancel_editor_wait()
        token = CancellationToken()
        self._pending_editor = (press_id, token)

        def finish(ready: bool) -> None:
            self.enqueue(_EditorFocusSettled(press_id, source, action, ready))

        def work() -> None:
            finish(settle(source, token))

        try:
            self._supervisor.submit(f"editor-focus:{press_id}", work, lambda _error: finish(False))
        except RuntimeError:
            finish(False)

    def _route(self, command: object) -> None:
        if isinstance(command, _EditorFocusSettled):
            if self._pending_editor is None or self._pending_editor[0] != command.press_id:
                return
            self._pending_editor = None
            if command.ready and self._editor_is_current and self._editor_is_current(command.source):
                self._route(command.action)
            elif self._operation_tracker is not None:
                self._operation_tracker.report_error("原編輯欄或選文已變更，請重新選取。")
            return
        if isinstance(command, (ShortcutPressStarted, StartAction, InterruptionRequested,
                                InterruptCurrent, InterruptAll, CloseSession)):
            self._cancel_editor_wait()
        if isinstance(command, (InterruptionRequested, InterruptCurrent, InterruptAll, CloseSession)):
            self._interruption_module.handle(command)
        elif isinstance(command, _SHORTCUT_INPUT_EVENTS):
            if isinstance(command, (ShortcutPressStarted, ShortcutPressInvoked, ShortcutPressEnded)) and self._shortcuts.is_push_to_talk(command.shortcut_id):
                if self._voice_input_module is not None and isinstance(command, ShortcutPressStarted):
                    self._voice_input_module.handle_shortcut_started(command)
                elif self._voice_input_module is not None and isinstance(command, ShortcutPressInvoked):
                    self._voice_input_module.handle_shortcut_invoked(command)
                elif self._voice_input_module is not None and isinstance(command, ShortcutPressEnded):
                    self._voice_input_module.handle_shortcut_ended(command)
                return
            if self._shortcut_guide_module is not None and self._shortcut_guide_module.consume(command):
                return
            if isinstance(command, (ShortcutPressStarted, ShortcutPressThresholdReached, ShortcutPressEnded)) and self._shortcuts.definition(command.shortcut_id).command == "inline_dictation":
                if self._voice_input_module is not None:
                    self._voice_input_module.handle_inline_shortcut_event(command)
                return
            if isinstance(command, ShortcutPressInvoked):
                resolved = self._workflow_module.resolve_shortcut(command)
                if resolved is not None:
                    action = EntryActionRef(resolved.action_id, resolved.press_type) if isinstance(resolved, StartAction) else None
                    origin = command.direct_origin
                    editor = origin.editor if origin is not None else command.editor_source
                    if (
                        isinstance(resolved, StartAction)
                        and action == ENGLISH_TRANSLATION
                        and editor is None
                        and english_shortcut(command, resolved, self._shortcuts.definition(command.shortcut_id).hotkey)
                        and self._workflow_module.start_focused_result_translation(resolved.action_id, resolved.press_type)
                    ):
                        return
                    if action == ENGLISH_TRANSLATION:
                        trial_trace("shortcut_direct_enabled" if self._user_preferences_module.direct_paste_for(action)
                                    else "shortcut_direct_preference_off")
                    if (
                        isinstance(resolved, StartAction) and action in DIRECT_OUTPUT_ACTIONS
                        and resolved.result_route in (None, "popup")
                        and self._user_preferences_module.direct_paste_for(action)
                        and (action != ENGLISH_TRANSLATION or english_shortcut(
                            command, resolved, self._shortcuts.definition(command.shortcut_id).hotkey,
                        ))
                    ):
                        resolved = replace(resolved, english_direct_paste=True, direct_origin=origin)
                        if origin is not None and editor is None:
                            self._workflow_module.retire_hidden_direct_output()
                            if self._operation_tracker is not None:
                                self._operation_tracker.report_error("無法確認快捷鍵觸發時的原欄位。")
                            return
                        if editor is not None and self._settle_editor_focus is not None:
                            self._workflow_module.retire_hidden_direct_output()
                            self._wait_for_editor(command.press_id, editor, resolved)
                            return
                    self._route(resolved)
            elif isinstance(command, ShortcutAttemptRejected):
                self._workflow_module.reject_shortcut_attempt()
        elif isinstance(command, ExternalForegroundChanged):
            self._result_output_module.observe_paste_target(command.target)
        elif isinstance(command, _ENTRY_PANEL_COMMANDS):
            if (
                isinstance(command, OpenUnifiedEntryPanel)
                and command.hold_id is not None
                and self._entry_panel_module is not None
                and self._voice_input_module is not None
                and self._voice_input_module.transfer_inline_to_entry_panel(command.hold_id)
            ):
                return
            if (
                isinstance(command, OpenUnifiedEntryPanel)
                and self._voice_input_module is not None
                and not self._voice_input_module.admit_entry_panel_open()
            ):
                return
            if self._entry_panel_module is not None:
                active_hold_id = self._entry_panel_module.active_hold_id
                self._entry_panel_module.handle(cast(EntryPanelRuntimeCommand, command))
                if (
                    active_hold_id is not None
                    and self._entry_panel_module.active_hold_id is None
                    and self._listener is not None
                ):
                    self._listener.settle_entry_panel_hold(active_hold_id)
        elif isinstance(command, ShutdownApplication):
            self.stop()
        elif isinstance(command, ControlSurfaceActivated):
            self._user_control.focus(command.surface)
        elif isinstance(command, ControlSurfaceReleased):
            self._user_control.release(command.surface)
        elif isinstance(command, ActivateWorkflow):
            self._user_control.focus(ControlSurfaceRef(command.workflow_id, "workflow"))
            self._workflow_module.handle(command)
        elif isinstance(command, OpenShortcutGuide):
            self._user_control.focus(ControlSurfaceRef(command.guide_id, "shortcut_guide"))
            if self._shortcut_guide_module is not None:
                self._workflow_module.cancel_shortcut_sequence()
                observation = ShortcutObservationSnapshot()
                if not self._shortcut_guide_module.is_open and self._listener is not None:
                    self._shortcut_observation = self._listener.observe()
                    observation = self._shortcut_observation.snapshot
                self._shortcut_guide_module.handle(command, observation)
        elif isinstance(command, OpenAbout):
            if self._managed_update_module is not None:
                self._managed_update_module.project()
            self._view.show_about()
        elif isinstance(command, CloseAbout):
            self._view.close_about()
        elif isinstance(command, (CheckForManagedUpdate, ManagedUpdateCheckCompleted, ManagedUpdatePreparationProgress)):
            if self._managed_update_module is not None:
                self._managed_update_module.handle(cast(ManagedUpdateRuntimeCommand, command))
        elif isinstance(command, OpenGitHub):
            self._view.open_github(command.url)
        elif isinstance(command, CloseShortcutGuide):
            self._user_control.release(ControlSurfaceRef(command.guide_id, "shortcut_guide"))
            if self._shortcut_guide_module is not None:
                self._shortcut_guide_module.handle(command)
                if not self._shortcut_guide_module.is_open:
                    self._close_shortcut_observation()
            else:
                self._close_shortcut_observation()
        elif isinstance(command, _SHORTCUT_GUIDE_COMMANDS):
            if self._shortcut_guide_module is not None:
                self._shortcut_guide_module.handle(cast(ShortcutGuideRuntimeCommand, command))
        elif isinstance(command, OpenProviderSettings):
            self._user_control.focus(ControlSurfaceRef("provider-settings", "provider_settings"))
            self._provider_configuration_module.handle(command)
        elif isinstance(command, CloseProviderSettings):
            self._user_control.release(ControlSurfaceRef("provider-settings", "provider_settings"))
            self._provider_configuration_module.handle(command)
        elif isinstance(command, OpenShortcutOutputSettings):
            self._view.show_shortcut_output_settings(self._user_preferences_module.shortcut_output_settings)
        elif isinstance(command, CloseShortcutOutputSettings):
            self._user_control.release(ControlSurfaceRef("shortcut-output-settings", "shortcut_output_settings"))
            self._view.close_shortcut_output_settings()
        elif isinstance(command, OpenPersonalStyles):
            self._user_control.focus(ControlSurfaceRef("personal-styles", "personal_styles"))
            if self._personal_styles_module is not None:
                self._personal_styles_module.handle(command)
        elif isinstance(command, ClosePersonalStyles):
            self._user_control.release(ControlSurfaceRef("personal-styles", "personal_styles"))
            if self._personal_styles_module is not None:
                self._personal_styles_module.handle(command)
        elif isinstance(command, _PERSONAL_STYLE_COMMANDS):
            if self._personal_styles_module is not None:
                self._personal_styles_module.handle(cast(PersonalStyleRuntimeCommand, command))
        elif isinstance(command, PasteOperationCompleted):
            settled = self._result_output_module.complete_paste_output(command)
            if isinstance(command.origin, InlineOrigin):
                if self._voice_input_module is not None:
                    self._voice_input_module.handle_inline_paste_completion(command)
                return
            if isinstance(command.origin, WorkflowOrigin) and command.origin.direct_step_id:
                if settled or command.outcome.reason == "another_paste_active":
                    self._workflow_module.finish_direct_paste(command)
                return
            if not settled:
                return
            disposition = self._workflow_module.observe_paste_completion(command)
            if disposition == "closed":
                self._route(CloseSession(command.workflow_id))
            elif disposition == "released":
                self._user_control.release(ControlSurfaceRef(command.workflow_id, "workflow"))
        elif isinstance(command, InlineDictationCopyCompleted):
            self._result_output_module.handle(command)
            if self._voice_input_module is not None:
                self._voice_input_module.handle(command)
        elif isinstance(command, _WORKFLOW_COMMANDS):
            self._workflow_module.handle(cast(WorkflowRuntimeCommand, command))
            if (
                isinstance(command, WorkflowSnapshotReady)
                and self._entry_panel_module is not None
            ):
                self._entry_panel_module.refresh_availability()
        elif isinstance(command, _OUTPUT_COMMANDS):
            self._result_output_module.handle(cast(ResultOutputRuntimeCommand, command))
        elif isinstance(command, _PROVIDER_COMMANDS):
            self._provider_configuration_module.handle(cast(ProviderRuntimeCommand, command))
        elif isinstance(command, _ACTION_FEEDBACK_COMMANDS):
            self._action_feedback_module.handle(cast(ActionFeedbackRuntimeCommand, command))
        elif isinstance(command, _USER_PREFERENCES_COMMANDS):
            accepted = self._user_preferences_module.handle(cast(UserPreferencesRuntimeCommand, command))
            if isinstance(command, EnglishDirectPasteCompleted) and self._entry_panel_module is not None:
                self._entry_panel_module.refresh_availability()
            if accepted and isinstance(command, SetSpeechSpeed) and command.workflow_id:
                self._result_output_module.retime_popup(command.workflow_id, command.step_id, SPEECH_SPEED_RATES[command.speed])
        elif isinstance(command, _ACTION_LANGUAGE_COMMANDS):
            if self._action_language_module is not None:
                self._action_language_module.handle(
                    cast(ActionLanguageRuntimeCommand, command)
                )
        elif self._voice_input_module is not None and isinstance(command, _VOICE_COMMANDS):
            self._voice_input_module.handle(command)

    def _close_shortcut_observation(self) -> None:
        lease, self._shortcut_observation = self._shortcut_observation, None
        if lease is not None:
            lease.close()
