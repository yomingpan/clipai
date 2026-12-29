from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from ClipAI.core.commands import SetPopupSpeechSpeed, SetSpeechSpeed
from ClipAI.core.errors import InputError
from ClipAI.core.speech_text import SpeechTextPreprocessor
from ClipAI.core.models import ActionFeedbackContract, FeedbackOperationState, SpeechSpeed, SpeechSpeedState
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.core.workflow_view_projection import displayed_step_id


POPUP_SPEED_PRESETS: Final[tuple[SpeechSpeed, ...]] = ("slow", "normal", "fast", "super_fast")


@dataclass(frozen=True)
class PopupAudioModel:
    step_id: str
    learning: bool
    segments: tuple[str, ...]
    selected_speed: SpeechSpeed | None
    shown_speed: SpeechSpeed | None
    next_speed: SpeechSpeed
    saving: bool

    @property
    def practice_sentence(self) -> str | None:
        """Mask whole expressions only. Preserve the displayed card for self-check."""
        if not self.learning or len(self.segments) != 2:
            return None
        word, example = self.segments
        if not word.strip():
            return None
        masked, count = re.subn(r"(?<!\w)" + re.escape(word) + r"(?!\w)", "____", example, flags=re.I)
        if count and re.search("[a-zA-Z]", masked):
            return masked
        return None

    def speed_command(
        self, speed: SpeechSpeed, *, workflow_id: str, speaking: bool, operation_id: str,
    ) -> SetPopupSpeechSpeed | SetSpeechSpeed:
        if self.learning:
            return SetSpeechSpeed(speed, operation_id, True, workflow_id if speaking else "", self.step_id)
        return SetPopupSpeechSpeed(workflow_id, self.step_id, speed)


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
    audio: PopupAudioModel | None = None
    rewrite_copy_step: str | None = None
    output_preview_reason: str = ""


def project_popup_presentation(
    snapshot: SessionSnapshot,
    *,
    guidance_already_shown: bool = False,
    speech_speed: SpeechSpeedState | None = None,
) -> PopupPresentationModel:
    """Project Workflow state into the stable, content-free Popup interface."""
    step_id = displayed_step_id(snapshot)
    recovery = (
        snapshot.input_recovery
        if snapshot.status is SessionStatus.AWAITING_INPUT_CHOICE
        else None
    )
    feedback = None
    if (
        snapshot.status is SessionStatus.COMPLETED
        and snapshot.action_feedback_contract is not None
        and step_id is not None
    ):
        feedback = PopupFeedbackModel(
            step_id,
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
    return PopupPresentationModel(
        audio=_project_audio(snapshot, step_id, speech_speed),
        rewrite_copy_step=(
            step_id if snapshot.status is SessionStatus.COMPLETED and "copy" in enabled_actions
            and snapshot.presentation is not None and snapshot.presentation.rewrite_text else None
        ),
        title=snapshot.title,
        model=snapshot.model,
        source_preview=_source_preview(snapshot),
        output_preview_reason=snapshot.output_preview_reason,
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


def _project_audio(
    snapshot: SessionSnapshot, step_id: str | None, state: SpeechSpeedState | None,
) -> PopupAudioModel | None:
    if (
        state is None or not state.available or step_id is None
        or snapshot.status is not SessionStatus.COMPLETED
        or "speaker" not in snapshot.available_actions
    ):
        return None

    step = snapshot.steps[snapshot.displayed_step_index]
    learning = step.output_profile == "english_learning_compact"
    segments = ()
    if learning:
        try:
            segments = SpeechTextPreprocessor().segments(snapshot.content, step.output_profile)
        except InputError:
            pass
        selected = state.learning_speed or state.selected_speed
        pending = state.pending_learning_speed
    else:
        selected = step.popup_speech_speed or state.selected_speed
        pending = None
    next_index = 0 if selected is None else (POPUP_SPEED_PRESETS.index(selected) + 1) % len(POPUP_SPEED_PRESETS)
    return PopupAudioModel(
        step_id, learning, segments, selected, pending or selected,
        POPUP_SPEED_PRESETS[next_index], learning and state.update_pending,
    )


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
