from __future__ import annotations

from dataclasses import dataclass

from ClipAI.core.errors import InputError
from ClipAI.core.speech_text import SpeechTextPreprocessor
from ClipAI.core.models import ActionFeedbackContract, FeedbackOperationState
from ClipAI.core.state import SessionSnapshot, SessionStatus


@dataclass(frozen=True)
class PopupFeedbackModel:
    step_id: str
    contract: ActionFeedbackContract
    state: FeedbackOperationState
    message: str


@dataclass(frozen=True)
class PopupPresentationModel:
    title: str
    model: str
    source_preview: str
    pinned: bool
    back: bool
    contract: ActionFeedbackContract | None
    input_source: str
    guidance: bool
    enabled_actions: tuple[str, ...]
    speaking: bool
    feedback: PopupFeedbackModel | None
    input_recovery_id: str | None = None
    clipboard_choice_available: bool = False
    learning_audio: bool = False
    pronunciation_segments: tuple[str, ...] = ()


def project_popup_presentation(
    snapshot: SessionSnapshot,
    *,
    guidance_already_shown: bool = False,
) -> PopupPresentationModel:
    """Project Workflow state into the stable, content-free Popup interface."""
    displayed_step_id = _displayed_step_id(snapshot)
    recovery = (
        snapshot.input_recovery
        if snapshot.status is SessionStatus.AWAITING_INPUT_CHOICE
        else None
    )
    feedback = None
    if (
        snapshot.status is SessionStatus.COMPLETED
        and snapshot.action_feedback_contract is not None
        and displayed_step_id is not None
    ):
        feedback = PopupFeedbackModel(
            displayed_step_id,
            snapshot.action_feedback_contract,
            snapshot.feedback_state,
            snapshot.feedback_message,
        )
    enabled_actions = snapshot.available_actions
    if snapshot.can_regenerate and "regenerate" not in enabled_actions:
        enabled_actions = (*enabled_actions, "regenerate")
    if snapshot.status is SessionStatus.CONTEXT_QUESTION:
        enabled_actions = tuple(
            action for action in enabled_actions if action != "follow_up"
        )
    learning = (displayed_step_id is not None and snapshot.status is SessionStatus.COMPLETED
                and snapshot.steps[snapshot.displayed_step_index].output_profile == "english_learning_compact")
    segments = ()
    if learning:
        try:
            segments = SpeechTextPreprocessor().segments(snapshot.content, "english_learning_compact")
        except InputError:
            pass
    return PopupPresentationModel(
        learning_audio=learning,
        pronunciation_segments=segments,
        title=snapshot.title,
        model=snapshot.model,
        source_preview=_source_preview(snapshot),
        pinned=snapshot.pinned,
        back=snapshot.can_navigate_back,
        contract=snapshot.action_feedback_contract,
        input_source=snapshot.input_source,
        guidance=(
            snapshot.status is SessionStatus.COMPLETED
            and snapshot.show_guidance_hint
            and not guidance_already_shown
        ),
        enabled_actions=enabled_actions,
        speaking=snapshot.speaking,
        feedback=feedback,
        input_recovery_id=recovery.recovery_id if recovery is not None else None,
        clipboard_choice_available=recovery is not None and recovery.clipboard_document is not None,
    )


def _displayed_step_id(snapshot: SessionSnapshot) -> str | None:
    if 0 <= snapshot.displayed_step_index < len(snapshot.steps):
        return snapshot.steps[snapshot.displayed_step_index].step_id
    return None


def _source_preview(snapshot: SessionSnapshot) -> str:
    if snapshot.status is SessionStatus.FAILED and snapshot.content:
        return f"Failed: {snapshot.error}"
    if snapshot.status not in {
        SessionStatus.COMPLETED,
        SessionStatus.STOPPED,
        SessionStatus.CONTEXT_QUESTION,
        SessionStatus.VOICE_REVIEW,
    } and snapshot.content:
        return snapshot.status_text
    return snapshot.source_preview
