from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from ClipAI.core.errors import ActionLanguagePackErrorCode, InlineRefinementFailureReason
from ClipAI.core.models import EntryActionRef, EntryInputPreparationId, EntryPanelDensity, FeedbackOutcome, InputDocument, InterruptionScope, ModelCatalogConnection, ModifierHoldId, PasteOutcome, PasteTarget, PreparedInput, PressType, ProviderSettingsInput, ResultRoute, ShortcutPressId, ShortcutPressOutcome, SpeechSpeed, SpeechTarget
from ClipAI.core.models import SelectionSource, ControlSurfaceRef, InlineInputMode, OutputOrigin
from ClipAI.core.models import EntryInputPreparationPhase
from ClipAI.core.managed_update import FailureCode
from ClipAI.core.update_preparation import ManagedUpdatePreparationPhase
from ClipAI.core.voice import VoiceCaptureId, VoiceDisableId, VoiceEngineEvent, VoiceLanguage, VoiceLanguageChangeId, VoiceSetupId


@dataclass(frozen=True)
class ShortcutDirectOrigin:
    editor: SelectionSource | None
    clipboard_image_sequence: int | None = None


@dataclass(frozen=True)
class StartAction:
    action_id: str
    press_type: PressType
    result_route: ResultRoute | None = None
    english_direct_paste: bool = False
    direct_origin: ShortcutDirectOrigin | None = None


@dataclass(frozen=True)
class OpenContextualQuestion:
    pass


@dataclass(frozen=True)
class UseWorkflowClipboard:
    workflow_id: str
    recovery_id: str


@dataclass(frozen=True)
class ExpireInputRecovery:
    workflow_id: str
    recovery_id: str


@dataclass(frozen=True)
class SubmitContextualQuestion:
    workflow_id: str
    question: str = field(repr=False)


@dataclass(frozen=True)
class ContextualSourceCaptured:
    workflow_id: str
    capture_id: str
    document: InputDocument = field(repr=False)


@dataclass(frozen=True)
class ContextualSourceCaptureFailed:
    workflow_id: str
    capture_id: str
    message: str


@dataclass(frozen=True)
class WorkflowStepAccepted:
    workflow_id: str
    step_id: str


@dataclass(frozen=True)
class ShortcutKeyStateChanged:
    pressed_keys: frozenset[str]


@dataclass(frozen=True)
class ShortcutPressStarted:
    press_id: ShortcutPressId
    shortcut_id: str


@dataclass(frozen=True)
class ShortcutPressThresholdReached:
    press_id: ShortcutPressId
    shortcut_id: str


@dataclass(frozen=True)
class ShortcutPressInvoked:
    press_id: ShortcutPressId
    shortcut_id: str
    press_type: PressType
    editor_source: SelectionSource | None = None
    direct_origin: ShortcutDirectOrigin | None = None


@dataclass(frozen=True)
class ShortcutPressEnded:
    press_id: ShortcutPressId
    shortcut_id: str
    outcome: ShortcutPressOutcome


@dataclass(frozen=True)
class ShortcutAttemptRejected:
    pass


@dataclass(frozen=True)
class OpenUnifiedEntryPanel:
    hold_id: ModifierHoldId


@dataclass(frozen=True)
class EntryPanelDigitPressed:
    hold_id: ModifierHoldId
    digit: str


@dataclass(frozen=True)
class EntryPanelInputPreparationCompleted:
    panel_id: str
    preparation_id: EntryInputPreparationId
    prepared_input: PreparedInput = field(repr=False)


@dataclass(frozen=True)
class EntryPanelInputPreparationProgress:
    panel_id: str
    preparation_id: EntryInputPreparationId
    phase: EntryInputPreparationPhase


@dataclass(frozen=True)
class EntryPanelInputPreparationFailed:
    panel_id: str
    preparation_id: EntryInputPreparationId
    message: str


@dataclass(frozen=True)
class RetryEntryPanelInput:
    panel_id: str


@dataclass(frozen=True)
class UseEntryPanelClipboard:
    panel_id: str


@dataclass(frozen=True)
class CloseEntryPanel:
    panel_id: str


@dataclass(frozen=True)
class EntryPanelActionSelected:
    panel_id: str
    action: EntryActionRef


@dataclass(frozen=True)
class EntryPanelSlotSelected:
    panel_id: str
    slot: int


@dataclass(frozen=True)
class EntryPanelToggleDensity:
    panel_id: str


@dataclass(frozen=True)
class EntryPanelBack:
    panel_id: str


@dataclass(frozen=True)
class InterruptionRequested:
    scope: InterruptionScope


ShortcutInputEvent: TypeAlias = (
    ShortcutKeyStateChanged
    | ShortcutPressStarted
    | ShortcutPressThresholdReached
    | ShortcutPressInvoked
    | ShortcutPressEnded
    | ShortcutAttemptRejected
    | OpenUnifiedEntryPanel
    | EntryPanelDigitPressed
    | InterruptionRequested
)


@dataclass(frozen=True)
class OpenShortcutGuide:
    guide_id: str


@dataclass(frozen=True)
class OpenAbout:
    pass


@dataclass(frozen=True)
class CloseAbout:
    pass


@dataclass(frozen=True)
class CheckForManagedUpdate:
    operation_id: str = ""


@dataclass(frozen=True)
class ManagedUpdatePreparationProgress:
    operation_id: str
    phase: ManagedUpdatePreparationPhase


@dataclass(frozen=True)
class ManagedUpdateCheckCompleted:
    operation_id: str
    outcome: Literal["up_to_date", "restarting", "failed"]
    failure_code: FailureCode | None = None


@dataclass(frozen=True)
class OpenGitHub:
    url: str


@dataclass(frozen=True)
class CloseShortcutGuide:
    guide_id: str


@dataclass(frozen=True)
class SelectShortcutGuideItem:
    shortcut_id: str


@dataclass(frozen=True)
class CloseSession:
    session_id: str


@dataclass(frozen=True)
class CancelSession:
    session_id: str


@dataclass(frozen=True)
class InterruptCurrent:
    pass


@dataclass(frozen=True)
class InterruptAll:
    pass


@dataclass(frozen=True)
class ControlSurfaceActivated:
    surface: ControlSurfaceRef


@dataclass(frozen=True)
class ControlSurfaceReleased:
    surface: ControlSurfaceRef


@dataclass(frozen=True)
class CloseProviderSettings:
    pass


@dataclass(frozen=True)
class OpenPersonalStyles:
    pass


@dataclass(frozen=True)
class ClosePersonalStyles:
    pass


@dataclass(frozen=True)
class ImportPersonalStyle:
    path: str
    operation_id: str = ""


@dataclass(frozen=True)
class SelectPersonalStyle:
    profile_id: str
    operation_id: str = ""


@dataclass(frozen=True)
class PersonalStyleOperationCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class CopyResult:
    session_id: str
    text: str | None = None
    operation_id: str = ""


@dataclass(frozen=True)
class FollowUp:
    session_id: str
    text: str


@dataclass(frozen=True)
class RegenerateResult:
    workflow_id: str


@dataclass(frozen=True)
class TogglePin:
    session_id: str


@dataclass(frozen=True)
class ShutdownApplication:
    pass


@dataclass(frozen=True)
class ToggleSpeech:
    session_id: str
    text: str | None = None
    operation_id: str = ""
    target: SpeechTarget = "default"
    step_id: str = ""


@dataclass(frozen=True)
class SetPopupSpeechSpeed:
    workflow_id: str
    step_id: str
    speed: SpeechSpeed


@dataclass(frozen=True)
class SetAutomaticSpeechPaused:
    paused: bool


@dataclass(frozen=True)
class SpeakAcceptedResult:
    workflow_id: str
    step_id: str
    automatic_speech_generation: int


@dataclass(frozen=True)
class SpeakSelectionOrClipboard:
    pass


@dataclass(frozen=True)
class ActivateWorkflow:
    workflow_id: str


@dataclass(frozen=True)
class NavigateWorkflowBack:
    workflow_id: str


@dataclass(frozen=True)
class WorkflowAttentionCompleted:
    attention_id: str
    workflow_id: str
    focus_acquired: bool


@dataclass(frozen=True)
class PasteResult:
    session_id: str
    text: str | None = None
    operation_id: str = ""


@dataclass(frozen=True)
class PasteOperationCompleted:
    operation_id: str
    workflow_id: str
    outcome: PasteOutcome
    origin: OutputOrigin | None = None


@dataclass(frozen=True)
class ExternalForegroundChanged:
    target: PasteTarget


@dataclass(frozen=True)
class ArchiveResult:
    session_id: str
    text: str | None = None
    operation_id: str = ""


@dataclass(frozen=True)
class ExportDiagnostics:
    pass


@dataclass(frozen=True)
class SelectProviderModel:
    provider: str
    model: str


@dataclass(frozen=True)
class SelectProvider:
    provider: str


@dataclass(frozen=True)
class ReloadConfiguration:
    pass


@dataclass(frozen=True)
class SelectActionLanguagePack:
    pack_id: str
    operation_id: str = ""


@dataclass(frozen=True)
class ActionLanguagePackSelectionCompleted:
    operation_id: str
    pack_id: str
    error: ActionLanguagePackErrorCode | None = None


@dataclass(frozen=True)
class OpenProviderSettings:
    provider: str | None = None


@dataclass(frozen=True)
class ValidateAndSaveProviderSettings:
    settings: ProviderSettingsInput
    operation_id: str = ""


@dataclass(frozen=True)
class RefreshProviderModels:
    provider: str = ""
    operation_id: str = ""
    connection: ModelCatalogConnection | None = None


@dataclass(frozen=True)
class SubmitActionFeedback:
    session_id: str
    step_id: str
    operation_id: str
    outcome: FeedbackOutcome
    reason: str = ""
    note: str = ""
    save_case: bool = False


@dataclass(frozen=True)
class ActionFeedbackCompleted:
    session_id: str
    step_id: str
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class SetFirstUseHintsEnabled:
    enabled: bool
    operation_id: str = ""


@dataclass(frozen=True)
class ResetFirstUseHints:
    operation_id: str = ""


@dataclass(frozen=True)
class GuidancePreferencesCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class SetSpeechSpeed:
    speed: SpeechSpeed
    operation_id: str = ""
    learning: bool = False
    workflow_id: str = ""
    step_id: str = ""


@dataclass(frozen=True)
class SpeechSpeedPreferencesCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class OpenShortcutOutputSettings:
    pass


@dataclass(frozen=True)
class CloseShortcutOutputSettings:
    pass


@dataclass(frozen=True)
class SetEnglishDirectPaste:
    enabled: bool
    operation_id: str


@dataclass(frozen=True)
class SetActionDirectPaste:
    action: EntryActionRef
    enabled: bool
    operation_id: str


@dataclass(frozen=True)
class EnglishDirectPasteCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class SetPopupOpacity:
    percent: int
    operation_id: str = ""


@dataclass(frozen=True)
class PopupOpacityPreferencesCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class SetInlineInputMode:
    mode: InlineInputMode
    operation_id: str = ""


@dataclass(frozen=True)
class InlineInputModePreferencesCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class SetEntryPanelDensity:
    density: EntryPanelDensity
    operation_id: str = ""


@dataclass(frozen=True)
class EntryPanelDensityPreferencesCompleted:
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class EnableVoiceInput:
    setup_id: VoiceSetupId


@dataclass(frozen=True)
class RetryVoiceInputSetup:
    """Explicitly discard ClipAI's saved WebView permission before retrying setup."""

    setup_id: VoiceSetupId


@dataclass(frozen=True)
class OpenVoiceSetup:
    pass


@dataclass(frozen=True)
class OpenVoicePermissionSettings:
    pass


@dataclass(frozen=True)
class VoicePreferenceSaved:
    setup_id: VoiceSetupId
    error: str = ""


@dataclass(frozen=True)
class DisableVoiceInput:
    disable_id: VoiceDisableId


@dataclass(frozen=True)
class VoiceDisableShutdownCompleted:
    disable_id: VoiceDisableId
    error: str = ""


@dataclass(frozen=True)
class VoiceDisablePreferenceSaved:
    disable_id: VoiceDisableId
    error: str = ""


@dataclass(frozen=True)
class VoiceEngineEventReceived:
    event: VoiceEngineEvent


@dataclass(frozen=True)
class StopVoiceCapture:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class StartPopupVoiceCapture:
    workflow_id: str
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class CancelVoiceCapture:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class VoiceCaptureWatchdogExpired:
    press_id: ShortcutPressId


@dataclass(frozen=True)
class VoiceCaptureHoldElapsed:
    press_id: ShortcutPressId


@dataclass(frozen=True)
class VoiceCaptureCountdownTick:
    press_id: ShortcutPressId
    remaining_seconds: int


@dataclass(frozen=True)
class VoiceCaptureCountdownTickForCapture:
    capture_id: VoiceCaptureId
    remaining_seconds: int


@dataclass(frozen=True)
class VoiceCaptureTimeout:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class VoiceSilenceWatchdogExpired:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class VoiceFinalizeWatchdogExpired:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class ToggleInlineDictation:
    press_type: PressType = "short"


@dataclass(frozen=True)
class ConfirmInlineDictation:
    interaction_id: str
    refine: bool = False


@dataclass(frozen=True)
class CancelInlineDictation:
    interaction_id: str


@dataclass(frozen=True)
class InlineDictationRefineSettled:
    interaction_id: str = ""
    text: str = ""
    error: bool = False
    operation_id: str = ""
    failure_reason: InlineRefinementFailureReason | None = None


@dataclass(frozen=True)
class InlineDictationRefineCancelAccepted:
    interaction_id: str
    operation_id: str
    accepted: bool


@dataclass(frozen=True)
class InlineDictationRefineCancelTimedOut:
    interaction_id: str
    operation_id: str


@dataclass(frozen=True)
class DismissInlineDictationTerminal:
    interaction_id: str


@dataclass(frozen=True)
class CopyInlineDictation:
    interaction_id: str


@dataclass(frozen=True)
class InlineDictationCopyCompleted:
    interaction_id: str
    operation_id: str
    error: str = ""


@dataclass(frozen=True)
class SetVoiceLanguage:
    language: VoiceLanguage
    operation_id: VoiceLanguageChangeId = VoiceLanguageChangeId("")


@dataclass(frozen=True)
class VoiceLanguagePreferenceSaved:
    operation_id: VoiceLanguageChangeId
    error: str = ""


@dataclass(frozen=True)
class UpdateVoiceDraft:
    workflow_id: str
    expected_revision: int
    text: str


@dataclass(frozen=True)
class RefineVoiceDraftInPlace:
    workflow_id: str
    expected_revision: int
    selection_start: int
    selection_end: int


AppCommand: TypeAlias = ToggleInlineDictation | ConfirmInlineDictation | CancelInlineDictation | InlineDictationRefineSettled | InlineDictationRefineCancelAccepted | InlineDictationRefineCancelTimedOut | DismissInlineDictationTerminal | CopyInlineDictation | InlineDictationCopyCompleted | VoiceFinalizeWatchdogExpired | VoiceCaptureCountdownTickForCapture | VoiceCaptureTimeout | EntryPanelInputPreparationProgress | ExpireInputRecovery | UseWorkflowClipboard | ShortcutInputEvent | EntryPanelInputPreparationCompleted | EntryPanelInputPreparationFailed | RetryEntryPanelInput | UseEntryPanelClipboard | CloseEntryPanel | EntryPanelActionSelected | EntryPanelSlotSelected | EntryPanelToggleDensity | EntryPanelBack | WorkflowStepAccepted | OpenShortcutGuide | OpenAbout | CloseAbout | CheckForManagedUpdate | ManagedUpdatePreparationProgress | ManagedUpdateCheckCompleted | CloseShortcutGuide | SelectShortcutGuideItem | StartAction | OpenContextualQuestion | SubmitContextualQuestion | ContextualSourceCaptured | ContextualSourceCaptureFailed | CloseSession | CancelSession | InterruptCurrent | InterruptAll | ControlSurfaceActivated | ControlSurfaceReleased | CloseProviderSettings | OpenPersonalStyles | ClosePersonalStyles | ImportPersonalStyle | SelectPersonalStyle | PersonalStyleOperationCompleted | CopyResult | PasteResult | PasteOperationCompleted | ExternalForegroundChanged | ArchiveResult | FollowUp | RegenerateResult | RefineVoiceDraftInPlace | TogglePin | ShutdownApplication | ToggleSpeech | SetPopupSpeechSpeed | SetAutomaticSpeechPaused | SpeakAcceptedResult | SpeakSelectionOrClipboard | ActivateWorkflow | NavigateWorkflowBack | WorkflowAttentionCompleted | ExportDiagnostics | SelectProviderModel | SelectProvider | ReloadConfiguration | SelectActionLanguagePack | ActionLanguagePackSelectionCompleted | OpenProviderSettings | ValidateAndSaveProviderSettings | RefreshProviderModels | SubmitActionFeedback | ActionFeedbackCompleted | SetFirstUseHintsEnabled | ResetFirstUseHints | GuidancePreferencesCompleted | SetSpeechSpeed | SpeechSpeedPreferencesCompleted | OpenShortcutOutputSettings | CloseShortcutOutputSettings | SetEnglishDirectPaste | SetActionDirectPaste | EnglishDirectPasteCompleted | SetPopupOpacity | PopupOpacityPreferencesCompleted | SetInlineInputMode | InlineInputModePreferencesCompleted | OpenVoiceSetup | OpenVoicePermissionSettings | EnableVoiceInput | RetryVoiceInputSetup | VoicePreferenceSaved | DisableVoiceInput | VoiceDisableShutdownCompleted | VoiceDisablePreferenceSaved | VoiceEngineEventReceived | StartPopupVoiceCapture | StopVoiceCapture | CancelVoiceCapture | VoiceCaptureHoldElapsed | VoiceCaptureCountdownTick | VoiceCaptureWatchdogExpired | VoiceSilenceWatchdogExpired | SetVoiceLanguage | VoiceLanguagePreferenceSaved | UpdateVoiceDraft
