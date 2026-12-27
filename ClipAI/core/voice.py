from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Literal, TypeAlias

from ClipAI.core.models import ControlSurfaceRef

if TYPE_CHECKING:
    from ClipAI.core.models import InlineInputMode, PasteTarget, PasteOutcome


class VoiceLanguage(str):
    """One of the explicitly supported Voice Input V1 recognition languages."""

    def __new__(cls, value: str) -> VoiceLanguage:
        if value not in SUPPORTED_VOICE_LANGUAGES:
            raise ValueError(f"unsupported Voice Input language: {value}")
        return str.__new__(cls, value)


SUPPORTED_VOICE_LANGUAGES: tuple[str, str] = ("zh-TW", "en-US")


class VoiceSetupId(str):
    """Identity of one explicit Voice Input setup/permission operation."""


class VoiceCaptureId(str):
    """Identity of one admitted push-to-talk capture."""


class VoiceDisableId(str):
    """Identity of one requested Voice Input disable operation."""


class VoiceLanguageChangeId(str):
    """Identity of one explicit persisted Voice language choice."""


class VoiceCapabilityPhase(str, Enum):
    DISABLED = "disabled"
    SETUP_REQUIRED = "setup_required"
    REQUESTING_PERMISSION = "requesting_permission"
    READY = "ready"
    PERMISSION_BLOCKED = "permission_blocked"
    UNAVAILABLE = "unavailable"
    DISABLING = "disabling"
    DISABLE_FAILED = "disable_failed"
    CLEANUP_UNCONFIRMED = "cleanup_unconfirmed"


class VoiceCapturePhase(str, Enum):
    STARTING = "starting"
    LISTENING = "listening"
    STOP_REQUESTED = "stop_requested"
    FINALIZING = "finalizing"
    CANCEL_REQUESTED = "cancel_requested"
    TERMINAL = "terminal"


class VoiceCaptureDestination(str, Enum):
    VOICE_DRAFT = "voice_draft"
    FOLLOW_UP = "follow_up"
    INLINE = "inline"


@dataclass(frozen=True)
class VoiceCaptureSurfaceContext:
    """Semantic editing context reported at explicit Voice capture intent time."""

    workflow_id: str
    follow_up_requested: bool = False
    selection: tuple[int, int] | None = None
    inline_body_focused: bool = False


class VoiceTransportFailure(str, Enum):
    NETWORK = "network"
    PERMISSION_DENIED = "permission_denied"
    PERMISSION_BLOCKED = "permission_blocked"
    UNAVAILABLE = "unavailable"
    INITIALIZATION_FAILED = "initialization_failed"
    PROCESS_CRASHED = "process_crashed"
    PROTOCOL_ERROR = "protocol_error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class VoiceEngineSetupReady:
    setup_id: VoiceSetupId


@dataclass(frozen=True)
class VoiceEngineSetupBlocked:
    setup_id: VoiceSetupId
    failure: VoiceTransportFailure = VoiceTransportFailure.PERMISSION_BLOCKED


@dataclass(frozen=True)
class VoiceEngineSetupFailed:
    setup_id: VoiceSetupId
    failure: VoiceTransportFailure
    detail: str = ""


@dataclass(frozen=True)
class VoiceEngineListening:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class VoiceEngineInterim:
    capture_id: VoiceCaptureId
    text: str


@dataclass(frozen=True)
class VoiceEngineAudioLevel:
    capture_id: VoiceCaptureId
    level: float

    def __post_init__(self) -> None:
        if not 0.0 <= self.level <= 1.0:
            raise ValueError("Voice Input audio level must be between zero and one")


@dataclass(frozen=True)
class VoiceEngineFinalSegment:
    capture_id: VoiceCaptureId
    sequence: int
    text: str
    promoted_interim: bool = False

    def __post_init__(self) -> None:
        if self.sequence < 0:
            raise ValueError("Voice Input final-segment sequence must be non-negative")


@dataclass(frozen=True)
class VoiceEngineEnded:
    capture_id: VoiceCaptureId


@dataclass(frozen=True)
class VoiceEngineFailed:
    capture_id: VoiceCaptureId
    failure: VoiceTransportFailure
    detail: str = ""


VoiceEngineEvent = (
    VoiceEngineSetupReady
    | VoiceEngineSetupBlocked
    | VoiceEngineSetupFailed
    | VoiceEngineListening
    | VoiceEngineInterim
    | VoiceEngineAudioLevel
    | VoiceEngineFinalSegment
    | VoiceEngineEnded
    | VoiceEngineFailed
)


@dataclass(frozen=True)
class VoiceDraftTarget:
    """A capture-time insertion target owned by a Voice Workflow origin."""

    workflow_id: str
    expected_revision: int
    paste_target: PasteTarget | None
    selection_start: int
    selection_end: int

    def __post_init__(self) -> None:
        if self.selection_start < 0 or self.selection_end < self.selection_start:
            raise ValueError("Voice Input selection range is invalid")


@dataclass(frozen=True)
class VoiceFollowUpTarget:
    """A Popup follow-up draft that receives settled speech at its live caret."""

    workflow_id: str


@dataclass(frozen=True)
class PopupDictationTarget:
    workflow_id: str
    field: Literal["body", "follow_up"]
    field_id: str
    text: str = field(repr=False)
    start: int
    end: int
    step_id: str | None = None
    draft_revision: int | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.start <= self.end <= len(self.text):
            raise ValueError("Popup dictation selection range is invalid")


@dataclass(frozen=True)
class VoiceInlineTarget:
    """A non-Workflow dictation target frozen when capture is requested."""

    interaction_id: str
    paste_target: PasteTarget | None
    mode: InlineInputMode = "choice"
    popup: PopupDictationTarget | None = None

    @property
    def can_deliver(self) -> bool:
        return self.paste_target is not None or self.popup is not None


VoiceCaptureTarget: TypeAlias = VoiceDraftTarget | VoiceFollowUpTarget | VoiceInlineTarget


@dataclass(frozen=True)
class VoiceDraftInsertion:
    """The revision-bound semantic range produced by one finalized capture."""

    projection_revision: int
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.projection_revision < 0 or self.start < 0 or self.end < self.start:
            raise ValueError("Voice Input insertion range is invalid")


@dataclass(frozen=True)
class VoiceFollowUpInsertion:
    capture_id: VoiceCaptureId
    text: str

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("Voice follow-up insertion must contain text")


@dataclass(frozen=True)
class VoiceOrigin:
    """Workflow-owned, ephemeral canonical Voice Input draft."""

    paste_target: PasteTarget | None
    text: str = ""
    revision: int = 0
    latest_insertion: VoiceDraftInsertion | None = None

    def __post_init__(self) -> None:
        if self.revision < 0:
            raise ValueError("Voice Draft revision is invalid")
        if self.latest_insertion is not None and self.latest_insertion.end > len(self.text):
            raise ValueError("Voice Input insertion exceeds the Voice Draft")


@dataclass(frozen=True)
class VoiceProjection:
    """Owner-produced state safe for UI and Tray projection."""

    capability: VoiceCapabilityPhase
    language: VoiceLanguage
    capture_id: VoiceCaptureId | None = None
    capture_phase: VoiceCapturePhase | None = None
    interim_text: str = ""
    message: str = ""
    workflow_id: str | None = None
    audio_level: float = 0.0
    silence_detected: bool = False
    capture_destination: VoiceCaptureDestination | None = None
    remaining_seconds: int | None = None
    pending_language: VoiceLanguage | None = None
    inline_workflow_id: str | None = None


@dataclass(frozen=True)
class VoiceCaptureIntent:
    """Explicit request for a Voice capture destination."""

    trigger: Literal["shortcut", "popup", "inline"]
    workflow_id: str | None = None
    focused_surface: ControlSurfaceRef | None = None
    active_voice_workflow_id: str | None = None


@dataclass(frozen=True)
class VoiceCaptureAdmission:
    """Immutable destination decision shared by both Voice triggers."""

    kind: Literal["create", "voice_review", "follow_up", "continue", "popup_editor", "rejected"]
    workflow_id: str | None = None
    target: VoiceDraftTarget | VoiceFollowUpTarget | None = None
    message: str = ""


InlineDictationPhase: TypeAlias = Literal[
    "starting", "listening", "finalizing", "cancelling", "awaiting",
    "refining", "pasting", "settled", "recovery", "cancel_unconfirmed", "closed",
]
InlineDelivery: TypeAlias = Literal["raw", "refine"]
InlineCaptureNotice: TypeAlias = VoiceTransportFailure | Literal["no_speech", "time_limit", "missing_segment", "cancel_timeout"]


@dataclass(frozen=True)
class InlineDictationView:
    """Complete interaction projection, produced only by the Voice owner."""

    interaction_id: str
    phase: InlineDictationPhase = "starting"
    chosen: InlineDelivery | None = None
    preview_refine: bool = False
    allow_refine: bool = True
    audio_level: float = 0.0
    silence_detected: bool = False
    countdown_seconds: int | None = None
    text: str = field(default="", repr=False)
    message: str = ""
    paste_outcome: PasteOutcome | None = None
    copy_state: Literal["idle", "pending", "succeeded", "failed"] = "idle"
    capture_notice: InlineCaptureNotice | None = None
    transferring: bool = False
    popup_destination: bool = False
