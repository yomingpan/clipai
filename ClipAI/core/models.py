from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Literal, NewType, TypeAlias

from ClipAI.core.errors import ActionLanguagePackErrorCode, PasteFailureReason
from ClipAI.core.managed_update import FailureCode
from ClipAI.core.state import CancellationToken

PressType = Literal["short", "long"]
ShortcutPressId = NewType("ShortcutPressId", int)
ModifierHoldId = NewType("ModifierHoldId", int)
EntryInputPreparationId = NewType("EntryInputPreparationId", str)
ShortcutPressOutcome = Literal["released", "cancelled"]
InterruptionScope = Literal["current", "all"]
ManagedUpdatePhase = Literal[
    "unavailable", "idle", "checking", "downloading", "preparing", "up_to_date", "restarting", "failed"
]
ShortcutGuidePhase = Literal["listening", "keys_pressed", "recognized", "invalid"]
MessageRole = Literal["system", "user", "assistant"]
ImageSource = Literal["clipboard"]
CLIPBOARD_IMAGE_LABEL = "剪貼簿圖片"
InputMode = Literal["clipboard", "clipboard_image", "selection_or_clipboard"]
OutputMode = Literal["popup", "popup_and_speech"]
ExternalFallback = Literal["selection_or_clipboard", "clipboard"]
PersonalStyleMode = Literal["formal", "informal"]
ResultRoute = OutputMode | Literal["speech"]
SpeechTarget = Literal["default", "pair", "word", "example", "full"]
SpeechSpeed = Literal["slow", "normal", "fast", "super_fast"]
VoiceLanguagePreference = Literal["zh-TW", "en-US"]
InlineInputMode = Literal["choice", "minimal"]
ApplicationStatus = Literal["idle", "processing", "success", "warning", "error", "paused"]
OperationKind = Literal["llm", "tts", "copy", "paste", "archive"]
FeedbackOutcome = Literal["helpful", "needs_adjustment", "not_applicable"]
FeedbackOperationState = Literal["idle", "pending", "succeeded", "failed"]
PresentationBlockKind = Literal["paragraph", "heading", "unordered_item", "ordered_item", "spacer"]
InlineStyle = Literal["plain", "bold", "italic", "strikethrough"]
ShortcutCommandKind = Literal[
    "start_action",
    "open_contextual_question",
    "speak_selection_or_clipboard",
    "push_to_talk",
    "inline_dictation",
]
OutputActionKind = Literal["copy", "paste", "archive", "speech"]
OutputOperationState = Literal[
    "pending",
    "succeeded",
    "failed",
    "cancelled",
    "dispatched_unconfirmed",
    "cleanup_failed",
]
PasteDeliveryState = Literal["not_dispatched", "dispatched_unconfirmed"]
PasteCleanupState = Literal["not_required", "restored", "external_change", "failed"]
PasteCompletionState = Literal["failed", "cancelled", "dispatched_unconfirmed", "cleanup_failed"]
ExternalWindowActivationState = Literal[
    "activated",
    "modifiers_held",
    "target_gone",
    "target_refused_focus",
    "target_focus_timeout",
    "target_changed",
]
ResultCompleteness = Literal["none", "partial", "complete"]
ActionStartAdmissionState = Literal["accepted", "rejected", "blocked"]
ActionAdmissionOrigin = Literal["shortcut", "entry_panel"]
EntryPanelPage = Literal["root", "scene"]
EntryPanelDensity = Literal["detailed", "compact"]
EntryInputPreviewKind = Literal[
    "preparing",
    "selection_text",
    "clipboard_text",
    "clipboard_image",
    "workflow_selection",
    "workflow_result",
    "voice_transcript",
    "failed",
]
PreparedInputUnavailableReason = Literal[
    "selection_unknown",
    "selection_or_clipboard_unavailable",
    "clipboard_unavailable",
    "clipboard_image_unavailable",
]
SettingsOperationState = Literal["idle", "pending", "succeeded", "failed"]
ProviderSettingsOperationKind = Literal["save", "refresh"]
ControlSurfaceKind = Literal["workflow", "provider_settings", "shortcut_guide", "personal_styles", "shortcut_output_settings"]
InterruptibleOperationKind = Literal[
    "workflow",
    "speech",
    "copy",
    "paste",
    "archive",
    "shortcut_sequence",
    "provider_configuration",
]


@dataclass(frozen=True)
class ShortcutPressRef:
    press_id: ShortcutPressId
    shortcut_id: str


@dataclass(frozen=True)
class EntryActionRef:
    action_id: str
    press_type: PressType


@dataclass(frozen=True)
class ActionStartAdmission:
    state: ActionStartAdmissionState
    reason: str = ""
    message: str = ""
    workflow_id: str | None = None

    def __post_init__(self) -> None:
        if self.state == "accepted" and not self.workflow_id:
            raise ValueError("accepted Action admission requires workflow_id")

    @property
    def accepted(self) -> bool:
        return self.state == "accepted"


ENGLISH_TRANSLATION = EntryActionRef("translate_to_english", "short")
OCR_INSERTION_ACTIONS = frozenset({
    EntryActionRef("extract_screenshot_text", "short"),
    EntryActionRef("extract_screenshot_text", "long"),
})
DIRECT_OUTPUT_ACTIONS = OCR_INSERTION_ACTIONS | frozenset({
    ENGLISH_TRANSLATION,
    EntryActionRef("translate_to_english", "long"),
    EntryActionRef("translate_to_traditional_chinese", "short"),
    EntryActionRef("personal_style_informal", "short"),
    EntryActionRef("personal_style_oral", "short"),
    EntryActionRef("personal_style_presentation", "short"),
    EntryActionRef("intent_preserving_dictation_editor", "short"),
    EntryActionRef("shorten_content", "short"),
    EntryActionRef("shorten_content", "long"),
})


@dataclass(frozen=True)
class EntryPanelOption:
    slot: int | None
    label: str
    description: str = ""
    action: EntryActionRef | None = None
    category_id: str = ""
    enabled: bool = True
    pending: bool = False
    disabled_reason: str = ""
    long_action: EntryActionRef | None = None
    long_label: str = ""
    command: Literal["open_contextual_question"] | None = None
    opens_preview: bool = False
    can_set_direct_paste: bool = False
    direct_paste_enabled: bool = False
    long_direct_paste_available: bool = False
    long_direct_paste_enabled: bool = False


@dataclass(frozen=True)
class EntryInputSourcePreview:
    kind: EntryInputPreviewKind
    summary: str = field(default="", repr=False)
    clipboard_override_available: bool = False


@dataclass(frozen=True)
class EntryPanelSnapshot:
    panel_id: str
    page: EntryPanelPage
    category_id: str = ""
    density: EntryPanelDensity = "detailed"
    options: tuple[EntryPanelOption, ...] = ()
    status: Literal["idle", "preparing", "error"] = "idle"
    message: str = ""
    source_preview: EntryInputSourcePreview | None = None
    header_hint: str = ""


@dataclass(frozen=True)
class EntryPanelDecision:
    snapshot: EntryPanelSnapshot
    action: EntryActionRef | None = None
    command: Literal["open_contextual_question"] | None = None


@dataclass(frozen=True)
class ShortcutObservationSnapshot:
    pressed_keys: frozenset[str] = frozenset()
    active_presses: tuple[ShortcutPressRef, ...] = ()


@dataclass(frozen=True)
class ControlSurfaceRef:
    surface_id: str
    kind: ControlSurfaceKind


@dataclass(frozen=True)
class InterruptibleOperationRef:
    operation_id: str
    kind: InterruptibleOperationKind
    workflow_id: str = ""
    surface_id: str = ""


@dataclass(frozen=True)
class InterruptionPlan:
    surface: ControlSurfaceRef | None = None
    operations: tuple[InterruptibleOperationRef, ...] = ()


@dataclass(frozen=True)
class ModelSelectionState:
    provider: str
    available_models: tuple[str, ...]
    selected_model: str
    pending_model: str | None = None
    refreshing: bool = False
    custom_models: tuple[str, ...] = ()
    configuration_pending: bool = False


@dataclass(frozen=True)
class ProviderCapabilities:
    custom_endpoint: bool = False
    credential_optional: bool = False
    editable_model: bool = False
    validation_may_incur_cost: bool = False


@dataclass(frozen=True)
class ProviderOption:
    provider_id: str
    display_name: str
    available_models: tuple[str, ...]
    selected_model: str
    configured: bool
    custom_models: tuple[str, ...] = ()
    credential_hint: str = ""
    capabilities: ProviderCapabilities = ProviderCapabilities()


@dataclass(frozen=True)
class ProviderSelectionState:
    providers: tuple[ProviderOption, ...]
    selected_provider: str
    pending_provider: str | None = None
    reloading: bool = False
    configuration_pending: bool = False


@dataclass(frozen=True)
class SpeechSpeedState:
    selected_speed: SpeechSpeed | None
    pending_speed: SpeechSpeed | None = None
    update_pending: bool = False
    available: bool = True
    learning_speed: SpeechSpeed | None = None
    pending_learning_speed: SpeechSpeed | None = None


@dataclass(frozen=True)
class VoicePreferencesState:
    enabled: bool = False
    language: VoiceLanguagePreference = "zh-TW"
    update_pending: bool = False


@dataclass(frozen=True)
class InlineInputModeState:
    selected_mode: InlineInputMode = "choice"
    pending_mode: InlineInputMode | None = None
    update_pending: bool = False


@dataclass(frozen=True)
class ActionLanguagePackIdentity:
    pack_id: str
    pack_version: str
    locale: str


@dataclass(frozen=True)
class ActionLanguagePackDescriptor:
    identity: ActionLanguagePackIdentity
    display_name: str


@dataclass(frozen=True)
class ActionLanguageProvenance:
    identity: ActionLanguagePackIdentity
    feature_contract_hash: str
    resource_content_hash: str


@dataclass(frozen=True)
class ActionLanguagePackRecovery:
    requested_pack_id: str
    reason: ActionLanguagePackErrorCode
    diagnostic_code: str


@dataclass(frozen=True)
class ActionLanguagePackSelectionState:
    available_packs: tuple[ActionLanguagePackDescriptor, ...]
    active_pack: ActionLanguagePackIdentity
    selected_pack_id: str
    pending_pack_id: str | None = None
    operation_id: str = ""
    restart_required: bool = False
    recovery: ActionLanguagePackRecovery | None = None
    message: str = ""


@dataclass(frozen=True)
class ActionLanguagePackSelectionRead:
    selected_pack_id: str | None
    diagnostic_code: str = ""


@dataclass(frozen=True)
class EnvironmentSetting:
    name: str
    value: str


@dataclass(frozen=True)
class ProviderSettingsState:
    providers: tuple[ProviderOption, ...]
    selected_provider: str
    selected_model: str
    operation_state: SettingsOperationState = "idle"
    operation_kind: ProviderSettingsOperationKind | None = None
    message: str = ""
    operation_id: str = ""
    connection_name: str = ""
    connection_base_url: str = ""


@dataclass(frozen=True)
class ProviderSettingsInput:
    provider: str
    model: str
    api_key: str = field(default="", repr=False)
    connection_name: str = ""
    connection_base_url: str = field(default="", repr=False)


@dataclass(frozen=True)
class PersonalStyleProfile:
    profile_id: str
    name: str
    guide: str = field(repr=False)
    content_hash: str = ""


@dataclass(frozen=True)
class PersonalStyleCollection:
    profiles: tuple[PersonalStyleProfile, ...] = ()
    selected_profile_id: str = ""


@dataclass(frozen=True)
class PersonalStyleOption:
    profile_id: str
    name: str


@dataclass(frozen=True)
class PersonalStyleState:
    profiles: tuple[PersonalStyleOption, ...] = ()
    selected_profile_id: str = ""
    operation_state: SettingsOperationState = "idle"
    operation_kind: Literal["import", "select"] | None = None
    operation_id: str = ""
    message: str = ""


@dataclass(frozen=True)
class ModelCatalogConnection:
    """Explicit, in-memory connection values for a model-catalog refresh."""

    base_url: str = field(default="", repr=False)
    api_key: str = field(default="", repr=False)
    fallback_model: str = ""


@dataclass(frozen=True)
class TextContent:
    text: str


@dataclass(frozen=True)
class ImageContent:
    data: bytes
    mime_type: str
    source: ImageSource = "clipboard"


MessageContent = str | tuple[TextContent | ImageContent, ...]


@dataclass(frozen=True)
class LLMMessage:
    role: MessageRole
    content: MessageContent


@dataclass(frozen=True)
class LLMRequest:
    messages: tuple[LLMMessage, ...]
    model: str
    temperature: float


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class UserFacingError:
    message: str
    suggestion: str = ""


@dataclass(frozen=True)
class WorkflowOrigin:
    workflow_id: str
    direct_step_id: str | None = None


@dataclass(frozen=True)
class InlineOrigin:
    interaction_id: str


OutputOrigin: TypeAlias = WorkflowOrigin | InlineOrigin


@dataclass(frozen=True)
class OutputOperationIntent:
    operation_id: str
    workflow_id: str
    kind: OutputActionKind
    text: str
    origin: OutputOrigin | None = None


@dataclass(frozen=True)
class OutputOperationResult:
    operation_id: str
    workflow_id: str
    kind: OutputActionKind
    state: OutputOperationState
    error: UserFacingError | None = None
    message: str = ""
    reason: PasteFailureReason | None = None
    origin: OutputOrigin | None = None
    recovery_reason: PasteFailureReason | None = None

    def __post_init__(self) -> None:
        common_states = {"pending", "failed", "cancelled"}
        paste_states = common_states | {"dispatched_unconfirmed", "cleanup_failed"}
        allowed = paste_states if self.kind == "paste" else common_states | {"succeeded"}
        if self.state not in allowed:
            raise ValueError(
                f"unsupported {self.kind} output-operation state: {self.state}"
            )


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str
    finish_reason: str | None = None
    usage: LLMUsage | None = None


@dataclass(frozen=True)
class LLMTextDelta:
    text: str


@dataclass(frozen=True)
class LLMCompleted:
    result: LLMResult


LLMProviderEvent = LLMTextDelta | LLMCompleted


@dataclass(frozen=True)
class FeedbackReason:
    id: str
    label: str


@dataclass(frozen=True)
class ActionFeedbackContract:
    ai_help_label: str
    ai_does_not_label: str
    reasons: tuple[FeedbackReason, ...]


@dataclass(frozen=True)
class ActionFeedbackRecord:
    record_schema_version: int
    feedback_id: str
    created_at: str
    workflow_id: str
    step_id: str
    action_id: str
    action_version: str
    press_type: PressType
    provider: str
    model: str
    input_source: str
    outcome: FeedbackOutcome
    action_language_pack_id: str = ""
    action_language_pack_version: str = ""
    action_language_locale: str = ""
    reason: str = ""
    note: str = ""
    input_text: str | None = None
    result_text: str | None = None


@dataclass(frozen=True)
class ActionVariant:
    name: str
    system_prompt: str
    prompt: str
    output_profile: str | None = None
    feedback_contract: ActionFeedbackContract | None = None
    output_mode: OutputMode | None = None


@dataclass(frozen=True)
class ActionDefinition:
    id: str
    name: str
    system_prompt: str
    prompt: str
    press_variants: dict[PressType, ActionVariant]
    stream: bool | None = None
    input_mode: InputMode = "selection_or_clipboard"
    output_mode: OutputMode = "popup"
    temperature: float | None = None
    output_profile: str = "plain_text"
    external_fallback: ExternalFallback = "selection_or_clipboard"
    feedback_contract: ActionFeedbackContract | None = None
    personal_style_mode: PersonalStyleMode | None = None


@dataclass(frozen=True)
class ShortcutDefinition:
    id: str
    hotkey: str
    command: ShortcutCommandKind
    action_id: str | None = None


@dataclass(frozen=True)
class ShortcutGuideItem:
    shortcut_id: str
    hotkey: str
    display_hotkey: str
    key_tokens: frozenset[str]
    title: str
    short_description: str
    long_title: str = ""
    long_description: str = ""


@dataclass(frozen=True)
class ShortcutGuideSnapshot:
    guide_id: str
    items: tuple[ShortcutGuideItem, ...]
    selected_shortcut_id: str
    pressed_keys: frozenset[str] = frozenset()
    verified: frozenset[tuple[str, PressType]] = frozenset()
    phase: ShortcutGuidePhase = "listening"
    status_text: str = "請按住快捷鍵組合，再按一個功能鍵。"
    matched_shortcut_id: str = ""
    matched_press_type: PressType | None = None


@dataclass(frozen=True)
class SpeechRequest:
    text: str
    voice_override: str | None
    cancellation: CancellationToken
    rate_override: str | None = None


@dataclass(frozen=True)
class ResolvedAction:
    id: str
    name: str
    system_prompt: str
    prompt: str
    press_type: PressType
    input_mode: InputMode
    output_mode: OutputMode
    temperature: float | None
    output_profile: str = "plain_text"
    external_fallback: ExternalFallback = "selection_or_clipboard"
    feedback_contract: ActionFeedbackContract | None = None
    version_id: str = ""
    stream: bool = False
    personal_style_mode: PersonalStyleMode | None = None
    personal_style: PersonalStyleProfile | None = None
    action_language: ActionLanguageProvenance | None = None


@dataclass(frozen=True)
class InputTarget:
    kind: Literal["external_text", "workflow_result"]
    document: InputDocument | None = None
    selection_request: SelectionCaptureRequest | None = None
    prepared_direct_paste: DirectPastePreparation | None = field(default=None, repr=False)
    clipboard_image_sequence: int | None = None


@dataclass(frozen=True)
class ActionInvocation:
    invocation_id: str
    action_id: str
    press_type: PressType
    input_target: InputTarget
    result_route: ResultRoute = "popup"
    workflow_id: str | None = None
    parent_step_id: str | None = None
    automatic_speech_generation: int | None = None
    english_direct_paste: bool = False


@dataclass(frozen=True)
class WorkflowStep:
    step_id: str
    action_id: str
    title: str
    input_text: str
    result_text: str
    output_profile: str
    parent_step_id: str | None = None
    press_type: PressType = "short"
    presentation: PresentationDocument | None = None
    input_source: str = ""
    feedback_contract: ActionFeedbackContract | None = None
    action_version: str = ""
    provider: str = ""
    model: str = ""
    action_language: ActionLanguageProvenance | None = None
    source_preview: str = ""
    popup_speech_speed: SpeechSpeed | None = None
    provider_text_unchanged: bool = False


@dataclass(frozen=True)
class GuidancePreferences:
    first_use_hints_enabled: bool = False
    seen_action_ids: frozenset[str] = frozenset()
    update_pending: bool = False


POPUP_OPACITY_PRESETS = (60, 75, 90, 100)
DEFAULT_POPUP_OPACITY = 75


@dataclass(frozen=True)
class PopupOpacityState:
    percent: int = DEFAULT_POPUP_OPACITY
    pending_percent: int | None = None
    update_pending: bool = False


@dataclass(frozen=True)
class UserPreferences:
    first_use_hints_enabled: bool = False
    seen_action_ids: frozenset[str] = frozenset()
    speech_speed: SpeechSpeed | None = None
    voice_input_enabled: bool = False
    voice_language: VoiceLanguagePreference = "zh-TW"
    entry_panel_density: EntryPanelDensity = "detailed"
    inline_input_mode: InlineInputMode = "choice"
    entry_numeric_hint_count: int = 0
    learning_speed: SpeechSpeed | None = None
    popup_opacity: int = DEFAULT_POPUP_OPACITY
    english_direct_paste: bool = False
    direct_replacement_actions: frozenset[EntryActionRef] = frozenset()


@dataclass(frozen=True)
class ActiveWorkflowContext:
    workflow_id: str
    step_id: str
    content: str
    selected_text: str | None = None


@dataclass(frozen=True)
class ComparisonLabels:
    original: str
    revised: str


@dataclass(frozen=True)
class SourceExcerptLabels:
    prefix: str
    unmatched: str


@dataclass(frozen=True)
class OutputProfile:
    id: str
    instruction: str
    required_markers: tuple[str, ...] = ()
    presentation: str = "plain_text"
    comparison_labels: ComparisonLabels | None = None
    source_excerpt: SourceExcerptLabels | None = None


@dataclass(frozen=True)
class ActionVersionContext:
    provenance: ActionLanguageProvenance
    output_profiles: tuple[OutputProfile, ...]


@dataclass(frozen=True)
class InputDocument:
    text: str
    source: Literal["selection", "clipboard", "workflow_result", "voice_draft", "voice_transcript", "screenshot"]
    workflow_id: str | None = None
    step_id: str | None = None
    image: ImageContent | None = None


ContextualSourceKind = Literal["selection", "clipboard", "voice_transcript"]


@dataclass(frozen=True)
class PreparedInputResolution:
    document: InputDocument | None = field(default=None, repr=False)
    unavailable_reason: PreparedInputUnavailableReason | None = None

    def __post_init__(self) -> None:
        if (self.document is None) == (self.unavailable_reason is None):
            raise ValueError(
                "prepared input resolution requires exactly one document or reason"
            )


@dataclass(frozen=True)
class PreparedInput:
    """Memory-only source facts shared by Entry Panel and direct Actions."""

    workflow_document: InputDocument | None = field(default=None, repr=False)
    selection_document: InputDocument | None = field(default=None, repr=False)
    clipboard_text_document: InputDocument | None = field(default=None, repr=False)
    clipboard_image: ImageContent | None = field(default=None, repr=False)
    selection_outcome: SelectionCaptureOutcome | None = None
    clipboard_override: bool = False
    voice_document: InputDocument | None = field(default=None, repr=False)
    direct_paste: DirectPastePreparation | None = field(default=None, repr=False)

    def use_clipboard(self) -> PreparedInput:
        """Explicit source choice; never performs a live clipboard read."""
        return replace(self, clipboard_override=True)

    def clipboard_preview(self, mode: InputMode = "clipboard") -> str:
        if self.voice_document is not None:
            return ""
        document = self.use_clipboard().resolve(mode).document
        if document is None:
            return ""
        if document.image is not None:
            return CLIPBOARD_IMAGE_LABEL
        text = " ".join(document.text.split())
        return "剪貼簿：" + (text if len(text) <= 90 else text[:89].rstrip() + "…")

    def __post_init__(self) -> None:
        if self.voice_document is not None and (
            self.voice_document.source != "voice_transcript"
            or not self.voice_document.text.strip()
            or self.voice_document.image is not None
            or any((self.workflow_document, self.selection_document,
                    self.clipboard_text_document, self.clipboard_image, self.selection_outcome))
        ):
            raise ValueError("dictation prepared input requires an exclusive voice transcript")
        external_values = (
            self.selection_document,
            self.clipboard_text_document,
            self.clipboard_image,
        )
        if self.workflow_document is not None and any(
            value is not None for value in external_values
        ):
            raise ValueError("workflow prepared input cannot contain external input")
        if self.workflow_document is not None:
            document = self.workflow_document
            if (
                document.source != "workflow_result"
                or not document.workflow_id
                or not document.step_id
            ):
                raise ValueError("workflow prepared input requires exact lineage")
        if (
            self.selection_document is not None
            and self.selection_document.source != "selection"
        ):
            raise ValueError("prepared selection must use the selection source")
        if (
            self.clipboard_text_document is not None
            and self.clipboard_text_document.source != "clipboard"
        ):
            raise ValueError("prepared clipboard text must use the clipboard source")

    def resolve(self, mode: InputMode, *, require_selection_evidence: bool = False) -> PreparedInputResolution:
        if self.workflow_document is not None:
            return PreparedInputResolution(document=self.workflow_document)
        if self.voice_document is not None and mode != "clipboard_image":
            return PreparedInputResolution(document=self.voice_document)
        if mode == "clipboard_image":
            if self.clipboard_image is None:
                return PreparedInputResolution(
                    unavailable_reason="clipboard_image_unavailable"
                )
            return PreparedInputResolution(
                document=InputDocument(
                    "",
                    "screenshot",
                    image=self.clipboard_image,
                )
            )
        if (
            mode == "selection_or_clipboard"
            and not self.clipboard_override
            and self.selection_outcome is not None
            and (
                self.selection_outcome.status in {"unknown", "cancelled"}
                or require_selection_evidence and self.selection_outcome.status == "unavailable"
            )
        ):
            return PreparedInputResolution(unavailable_reason="selection_unknown")
        if mode == "selection_or_clipboard" and not self.clipboard_override and self.selection_document is not None:
            return PreparedInputResolution(document=self.selection_document)
        if self.clipboard_image is not None:
            return PreparedInputResolution(
                document=InputDocument("", "clipboard", image=self.clipboard_image)
            )
        if self.clipboard_text_document is not None:
            return PreparedInputResolution(document=self.clipboard_text_document)
        return PreparedInputResolution(
            unavailable_reason=(
                "selection_or_clipboard_unavailable"
                if mode == "selection_or_clipboard"
                else "clipboard_unavailable"
            )
        )


class SelectionGuidanceCategory(str, Enum):
    ENGINE = "engine"
    FOCUS = "focus"
    MODIFIER = "modifier"
    NO_SELECTION = "no_selection"


class SelectionReason(str, Enum):
    UIA_TIMEOUT = "uia_timeout"
    UIA_UNAVAILABLE = "uia_unavailable"
    UIA_WORKER_FAILED = "uia_worker_failed"
    UIA_INVALID_RESULT = "uia_invalid_result"
    UIA_INVALID_REQUEST = "uia_invalid_request"
    UIA_PROVIDER_FAILED = "uia_provider_failed"
    UIA_FOCUS_RESTORE_FAILED = "uia_focus_restore_failed"
    UIA_TEXT_FAILED = "uia_text_failed"
    UIA_SELECTED_TEXT_UNAVAILABLE = "uia_selected_text_unavailable"
    CAPTURE_FAILED = "capture_failed"
    COPY_TIMEOUT = "copy_timeout"
    COPY_FAILED = "copy_failed"
    SNAPSHOT_FAILED = "snapshot_failed"
    CLIPBOARD_CHANGED = "clipboard_changed"
    SOURCE_CHANGED = "source_changed"
    SOURCE_UNAVAILABLE = "source_unavailable"
    UIA_SOURCE_MISMATCH = "uia_source_mismatch"
    UIA_FOCUS_CHANGED = "uia_focus_changed"
    UIA_SELECTION_CHANGED = "uia_selection_changed"
    MODIFIER_TIMEOUT = "modifier_timeout"
    UIA_UNSUPPORTED = "uia_unsupported"
    UIA_NO_RANGES = "uia_no_ranges"
    UIA_CARET_ONLY = "uia_caret_only"
    COPY_EMPTY = "copy_empty"
    SELECTION_UNAVAILABLE = "selection_unavailable"
    SELECTION_ONLY_COPY_AVAILABLE = "selection_only_copy_available"
    UIA_PROTECTED_OR_UNAVAILABLE = "uia_protected_or_unavailable"


_REASON_GUIDANCE = {
    SelectionReason.UIA_TIMEOUT: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_UNAVAILABLE: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_WORKER_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_INVALID_RESULT: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_INVALID_REQUEST: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_PROVIDER_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_FOCUS_RESTORE_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_TEXT_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.UIA_SELECTED_TEXT_UNAVAILABLE: SelectionGuidanceCategory.ENGINE,
    SelectionReason.CAPTURE_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.COPY_TIMEOUT: SelectionGuidanceCategory.ENGINE,
    SelectionReason.COPY_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.SNAPSHOT_FAILED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.CLIPBOARD_CHANGED: SelectionGuidanceCategory.ENGINE,
    SelectionReason.SOURCE_CHANGED: SelectionGuidanceCategory.FOCUS,
    SelectionReason.SOURCE_UNAVAILABLE: SelectionGuidanceCategory.FOCUS,
    SelectionReason.UIA_SOURCE_MISMATCH: SelectionGuidanceCategory.FOCUS,
    SelectionReason.UIA_FOCUS_CHANGED: SelectionGuidanceCategory.FOCUS,
    SelectionReason.UIA_SELECTION_CHANGED: SelectionGuidanceCategory.FOCUS,
    SelectionReason.MODIFIER_TIMEOUT: SelectionGuidanceCategory.MODIFIER,
    SelectionReason.UIA_UNSUPPORTED: SelectionGuidanceCategory.NO_SELECTION,
    SelectionReason.UIA_NO_RANGES: SelectionGuidanceCategory.NO_SELECTION,
    SelectionReason.UIA_CARET_ONLY: SelectionGuidanceCategory.NO_SELECTION,
    SelectionReason.COPY_EMPTY: SelectionGuidanceCategory.NO_SELECTION,
    SelectionReason.SELECTION_UNAVAILABLE: SelectionGuidanceCategory.NO_SELECTION,
    SelectionReason.SELECTION_ONLY_COPY_AVAILABLE: SelectionGuidanceCategory.NO_SELECTION,
    SelectionReason.UIA_PROTECTED_OR_UNAVAILABLE: SelectionGuidanceCategory.NO_SELECTION,
}


def selection_guidance_category(reason: str) -> SelectionGuidanceCategory:
    try:
        return _REASON_GUIDANCE[SelectionReason(reason)]
    except ValueError:
        return SelectionGuidanceCategory.NO_SELECTION


class SelectionOutcomeClass(str, Enum):
    SELECTED = "selected"
    CANCELLED = "cancelled"
    NEEDS_MODIFIER_RELEASE = "needs_modifier_release"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class SelectionCaptureOutcome:
    text: str = field(default="", repr=False)
    status: Literal["selected", "none", "unavailable", "unknown", "cancelled"] = "unknown"
    reason: str = ""
    strategy: str = ""
    selection_detected: bool = False
    # Verified source capability, not evidence that a selection currently exists.
    copy_selection_only: bool = False
    # A verified adapter restored focus only inside the bound top-level source.
    focus_restored: bool = False
    replacement_identity: str = field(default="", repr=False)
    replacement_offset: int = 0
    replacement_digest: str = field(default="", repr=False)

    @property
    def classification(self) -> SelectionOutcomeClass:
        if self.status == "selected":
            return SelectionOutcomeClass.SELECTED
        if self.status == "cancelled":
            return SelectionOutcomeClass.CANCELLED
        if selection_guidance_category(self.reason) is SelectionGuidanceCategory.MODIFIER:
            return SelectionOutcomeClass.NEEDS_MODIFIER_RELEASE
        return SelectionOutcomeClass.UNRESOLVED

    @property
    def needs_modifier_release(self) -> bool:
        return self.classification is SelectionOutcomeClass.NEEDS_MODIFIER_RELEASE

    def __post_init__(self) -> None:
        if type(self.copy_selection_only) is not bool:
            raise ValueError("copy_selection_only must be a boolean")
        if type(self.focus_restored) is not bool:
            raise ValueError("focus_restored must be a boolean")
        if self.status not in {"selected", "none", "unavailable", "unknown", "cancelled"}:
            raise ValueError("invalid selection status")
        if self.status == "selected" and not self.text:
            raise ValueError("selected requires nonempty original text")
        if self.status != "selected" and self.text:
            raise ValueError("only selected may contain text")


@dataclass(frozen=True)
class InputRecovery:
    recovery_id: str
    invocation: ActionInvocation = field(repr=False)
    action: ResolvedAction = field(repr=False)
    prepared: PreparedInput = field(repr=False)

    @property
    def clipboard_document(self) -> InputDocument | None:
        return self.prepared.use_clipboard().resolve(self.action.input_mode).document

    @property
    def message(self) -> str:
        reason = self.prepared.resolve(
            self.action.input_mode,
            require_selection_evidence=self.invocation.result_route == "popup_and_speech",
        ).unavailable_reason
        if reason == "selection_unknown":
            return "這次未能確認反白內容。"
        return "這次沒有取得可用的內容。"


@dataclass(frozen=True)
class SelectionSource:
    """One capture's native source identity, never a live foreground lookup."""

    window: ExternalWindowRef
    focus_token: str


@dataclass(frozen=True)
class SelectionCaptureRequest:
    operation_id: str
    source: SelectionSource | None


@dataclass(frozen=True)
class ExternalWindowRef:
    """Opaque identity snapshot for one non-ClipAI top-level window."""

    window_token: str
    process_id: int
    observation_sequence: int


@dataclass(frozen=True)
class EntryPanelSource:
    kind: Literal["workflow", "external", "unavailable"]
    workflow_id: str = ""
    external_window: ExternalWindowRef | None = None
    selection_request: SelectionCaptureRequest | None = None


@dataclass(frozen=True)
class ExternalWindowWaitPolicy:
    """One caller's remaining focus-wait budget; capture time is separate."""

    timeout_sec: float = 3.0
    notice_after_sec: float = 0.5


EntryInputPreparationPhase = Literal["waiting_for_window", "reading"]


@dataclass(frozen=True)
class ExternalWindowActivationOutcome:
    state: ExternalWindowActivationState
    message: str = ""

    @property
    def activated(self) -> bool:
        return self.state == "activated"


@dataclass(frozen=True)
class DirectSelection:
    source: SelectionSource
    build: str
    document: str = field(repr=False)
    start: int
    end: int
    text: str = field(repr=False)
    application: str
    document_fingerprint: bytes = field(default=b"", repr=False)
    method: Literal["word_range", "native_edit", "uia_fixture", "uia_selection"] = "word_range"
    includes_terminal_mark: bool = False


@dataclass(frozen=True)
class PasteTarget:
    """Opaque snapshot of a non-ClipAI window that can receive paste output."""

    window_token: str
    process_id: int
    application_name: str
    window_title: str
    observation_sequence: int
    direct_selection: DirectSelection | None = field(default=None, repr=False)
    external_focus_epoch: int = 0

    @property
    def external_ref(self) -> ExternalWindowRef:
        return ExternalWindowRef(
            self.window_token,
            self.process_id,
            self.observation_sequence,
        )


@dataclass(frozen=True)
class DirectPastePreparation:
    """Proof or a refusal captured at the same time as external Panel input."""

    selection: DirectSelection | None = field(default=None, repr=False)
    reason: str = ""


@dataclass(frozen=True)
class ShortcutOutputSettingsState:
    paste_selection: bool
    pending: bool = False
    message: str = ""


@dataclass(frozen=True)
class WorkflowAttention:
    """A transient request to surface an existing Workflow to the user."""

    attention_id: str
    workflow_id: str
    message: str
    duration_ms: int = 3000
    request_focus: bool = True
    warning: bool = True


@dataclass(frozen=True)
class PasteRequest:
    operation_id: str
    workflow_id: str
    text: str
    target: PasteTarget
    origin: OutputOrigin | None = None


@dataclass(frozen=True)
class PasteDispatchReceipt:
    state: Literal["dispatched_unconfirmed"]
    detail: str = ""
    needs_review: bool = False


@dataclass(frozen=True)
class PasteOutcome:
    state: PasteCompletionState
    delivery: PasteDeliveryState
    cleanup: PasteCleanupState
    message: str = ""
    reason: PasteFailureReason | None = None
    needs_review: bool = False


@dataclass(frozen=True)
class ProcessedResult:
    text: str
    output_profile: str = "plain_text"
    presentation: str = "plain_text"
    document: PresentationDocument | None = None


@dataclass(frozen=True)
class InlineSpan:
    text: str
    style: InlineStyle = "plain"
    canonical_text: str | None = None


@dataclass(frozen=True)
class PresentationBlock:
    kind: PresentationBlockKind
    spans: tuple[InlineSpan, ...]
    level: int = 0
    ordinal: int | None = None
    canonical_prefix: str = ""


@dataclass(frozen=True)
class PresentationDocument:
    blocks: tuple[PresentationBlock, ...]
    fallback_text: str
    rewrite_text: str | None = None


@dataclass(frozen=True)
class ReadinessIssue:
    code: str
    message: str
    feature: str


@dataclass(frozen=True)
class ManagedUpdatePresentation:
    phase: ManagedUpdatePhase
    message: str
    enabled: bool
    failure_code: FailureCode | None = None


@dataclass(frozen=True)
class DisplayMetrics:
    scale: float
    work_x: int
    work_y: int
    work_width: int
    work_height: int
    cursor_x: int
    cursor_y: int


@dataclass(frozen=True)
class PopupBounds:
    """Physical screen position with toolkit-logical width and height."""

    x: int
    y: int
    width: int
    height: int
