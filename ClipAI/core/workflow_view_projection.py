from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import Literal, TypeAlias

from ClipAI.core.models import PresentationDocument
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.core.voice import VoiceCaptureId


@dataclass(frozen=True)
class WorkflowRenderPatch:
    header: bool
    content: bool
    actions: bool
    feedback: bool
    visual_state: bool


@dataclass(frozen=True)
class WorkflowViewState:
    flashed_completion_keys: frozenset[str] = frozenset()
    shown_guidance_keys: frozenset[str] = frozenset()
    applied_voice_insertion_revision: int | None = None
    applied_follow_up_capture_ids: frozenset[VoiceCaptureId] = frozenset()
    voice_draft_editing: bool = True
    first_content_rendered: bool = False


@dataclass(frozen=True)
class RenderPopup:
    guidance_already_shown: bool


@dataclass(frozen=True)
class ScheduleRecoveryExpiry:
    recovery_id: str


@dataclass(frozen=True)
class SetVoiceDraftRevision:
    revision: int


@dataclass(frozen=True)
class SetEditableContent:
    text: str
    caret_offset: int | None


@dataclass(frozen=True)
class SetVoiceDraftEditing:
    editing: bool


@dataclass(frozen=True)
class Flash:
    state: Literal["warning", "error", "success"]


@dataclass(frozen=True)
class ShowActionMessage:
    text: str
    duration_ms: int


@dataclass(frozen=True)
class SetContent:
    chunks: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class AppendContent:
    text: str


@dataclass(frozen=True)
class SetPresentation:
    document: PresentationDocument


@dataclass(frozen=True)
class SetLoading:
    text: str


@dataclass(frozen=True)
class InsertFollowUp:
    text: str


class ViewEffect(Enum):
    CLOSE_FEEDBACK = auto()
    PROJECT_POPUP_CONTEXT = auto()
    SHOW_FOLLOW_UP = auto()
    CONFIGURE_VOICE = auto()
    SCHEDULE_INITIAL_FOCUS = auto()
    RENDER_AUDIO = auto()
    FIRST_CONTENT_RENDERED = auto()


WorkflowViewOp: TypeAlias = (
    RenderPopup | ScheduleRecoveryExpiry | SetVoiceDraftRevision | SetEditableContent
    | SetVoiceDraftEditing | Flash | ShowActionMessage | SetContent | AppendContent
    | SetPresentation | SetLoading | InsertFollowUp | ViewEffect
)


_PREPARING = {SessionStatus.CREATED, SessionStatus.READING_INPUT}
_FOCUS_AFTER_PREPARATION = {
    SessionStatus.PREPARING_REQUEST, SessionStatus.REQUESTING_PROVIDER,
    SessionStatus.PROCESSING_RESULT, SessionStatus.COMPLETED,
}


def project_workflow_view(
    previous: SessionSnapshot | None,
    snapshot: SessionSnapshot,
    state: WorkflowViewState,
    follow_up_visible: bool,
) -> tuple[tuple[WorkflowViewOp, ...], WorkflowViewState]:
    status = snapshot.status
    previous_status = previous.status if previous is not None else None
    patch = workflow_render_patch(previous, snapshot)
    step_id = displayed_step_id(snapshot)
    previous_step = displayed_step_id(previous) if previous is not None else None
    ops: list[WorkflowViewOp] = []
    if previous_step is not None and step_id != previous_step:
        ops.append(ViewEffect.CLOSE_FEEDBACK)

    guidance_key = step_id or ""
    guidance_already_shown = guidance_key in state.shown_guidance_keys
    ops.append(RenderPopup(guidance_already_shown))
    if status is SessionStatus.COMPLETED and snapshot.show_guidance_hint and not guidance_already_shown:
        state = replace(state, shown_guidance_keys=state.shown_guidance_keys | {guidance_key})
    recovery = snapshot.input_recovery if status is SessionStatus.AWAITING_INPUT_CHOICE else None
    if recovery is not None and (
        previous is None or previous.input_recovery is None
        or previous.input_recovery.recovery_id != recovery.recovery_id
    ):
        ops.append(ScheduleRecoveryExpiry(recovery.recovery_id))
    if patch.header:
        ops.append(ViewEffect.PROJECT_POPUP_CONTEXT)

    if status is SessionStatus.VOICE_REVIEW:
        entered = previous_status is not SessionStatus.VOICE_REVIEW
        if entered:
            state = replace(state, voice_draft_editing=True)
        origin = snapshot.voice_origin
        if origin is not None:
            ops.append(SetVoiceDraftRevision(origin.revision))
            insertion = origin.latest_insertion
            caret_offset = None
            if insertion is not None and insertion.projection_revision != state.applied_voice_insertion_revision:
                caret_offset = insertion.end
                state = replace(state, applied_voice_insertion_revision=insertion.projection_revision)
            # Continuous acknowledgements must preserve native edits and live selection.
            if entered or caret_offset is not None or not state.voice_draft_editing:
                ops.append(SetEditableContent(snapshot.content, caret_offset))
            ops.append(SetVoiceDraftEditing(state.voice_draft_editing))
            voice_notice_changed = (
                bool(snapshot.voice_status_text) and snapshot.voice_status_text != "Review your dictation."
                and (previous is None or previous.voice_status_text != snapshot.voice_status_text)
            )
            if (not snapshot.content and snapshot.status_text) or voice_notice_changed:
                ops.extend((Flash("warning"), ShowActionMessage(snapshot.status_text, 4000)))
    elif status in {SessionStatus.COMPLETED, SessionStatus.STOPPED}:
        if status is SessionStatus.STOPPED:
            ops.append(ShowActionMessage("已停止", 1000))
        completion_key = step_id or snapshot.content
        if status is SessionStatus.COMPLETED and completion_key and completion_key not in state.flashed_completion_keys:
            state = replace(state, flashed_completion_keys=state.flashed_completion_keys | {completion_key})
            ops.append(Flash("success"))
        if patch.content:
            if snapshot.presentation is not None:
                ops.append(SetPresentation(snapshot.presentation))
            else:
                text = "已停止" if status is SessionStatus.STOPPED and not snapshot.content else snapshot.content
                ops.append(SetContent(((text, "body"),)))
    else:
        if status is SessionStatus.FAILED:
            ops.append(Flash("error"))
        if patch.content:
            ops.append(_project_content(previous, snapshot))

    if snapshot.content and not state.first_content_rendered and any(
        isinstance(op, (SetEditableContent, SetContent, AppendContent, SetPresentation)) for op in ops
    ):
        state = replace(state, first_content_rendered=True)
        ops.append(ViewEffect.FIRST_CONTENT_RENDERED)

    composer_changed = snapshot.question_composer_revision and (
        previous is None or snapshot.question_composer_revision != previous.question_composer_revision
    )
    if composer_changed or (
        snapshot.voice_capture_id is not None and status is not SessionStatus.VOICE_REVIEW
        and "follow_up" in snapshot.available_actions and not follow_up_visible
    ):
        ops.append(ViewEffect.SHOW_FOLLOW_UP)
    insertion = snapshot.voice_follow_up_insertion
    if insertion is not None and insertion.capture_id not in state.applied_follow_up_capture_ids:
        state = replace(state, applied_follow_up_capture_ids=state.applied_follow_up_capture_ids | {insertion.capture_id})
        ops.append(InsertFollowUp(insertion.text))

    ops.append(ViewEffect.CONFIGURE_VOICE)
    if (
        previous_status in {SessionStatus.VOICE_LISTENING, SessionStatus.VOICE_FINALIZING}
        and status is SessionStatus.VOICE_REVIEW
    ) or (
        previous_status in _PREPARING and (
            status in _FOCUS_AFTER_PREPARATION or (recovery is not None and recovery.clipboard_document is not None)
        )
    ):
        ops.append(ViewEffect.SCHEDULE_INITIAL_FOCUS)
    ops.append(ViewEffect.RENDER_AUDIO)
    return tuple(ops), state


def _project_content(previous: SessionSnapshot | None, snapshot: SessionSnapshot) -> WorkflowViewOp:
    if snapshot.status is SessionStatus.CONTEXT_QUESTION:
        return SetContent(())
    if snapshot.status is SessionStatus.AWAITING_INPUT_CHOICE:
        message = snapshot.status_text
        if snapshot.input_recovery is not None:
            message += "\n\n" + (
                "可使用上方預覽的剪貼簿內容，繼續原本的任務。"
                if snapshot.input_recovery.clipboard_document is not None
                else "請回到原應用程式，選取或複製內容後再試一次。"
            )
        return SetContent(((message, "body"),))
    if snapshot.content:
        if (
            previous is not None and previous.result_completeness == "partial"
            and snapshot.result_completeness == "partial" and snapshot.content.startswith(previous.content)
        ):
            return AppendContent(snapshot.content[len(previous.content):])
        return SetContent(((snapshot.content, "body"),))
    if snapshot.status is SessionStatus.FAILED:
        return SetContent(((snapshot.error, "body"),))
    return SetLoading(snapshot.status_text)


def content_render_key(snapshot: SessionSnapshot) -> tuple[object, ...]:
    """Only content-affecting state may replace the textbox and reset its scroll."""
    if snapshot.status is SessionStatus.AWAITING_INPUT_CHOICE:
        return (snapshot.status, snapshot.status_text, snapshot.input_recovery.recovery_id if snapshot.input_recovery is not None else None)
    if snapshot.status == SessionStatus.FAILED:
        return (snapshot.status, snapshot.content, snapshot.error)
    if snapshot.status == SessionStatus.COMPLETED:
        return (snapshot.status, snapshot.content, snapshot.presentation)
    if snapshot.status == SessionStatus.STOPPED:
        return (snapshot.status, snapshot.content, snapshot.status_text, snapshot.presentation)
    return (snapshot.status, snapshot.content, snapshot.status_text, snapshot.presentation)


def workflow_render_patch(previous: SessionSnapshot | None, current: SessionSnapshot) -> WorkflowRenderPatch:
    if previous is None:
        return WorkflowRenderPatch(True, True, True, True, True)
    previous_step = displayed_step_id(previous)
    current_step = displayed_step_id(current)
    return WorkflowRenderPatch(
        header=(
            previous.pinned,
            previous.title,
            previous.source_preview,
            previous.model,
            previous.can_navigate_back,
            previous.action_feedback_contract,
            previous.input_source,
        ) != (
            current.pinned,
            current.title,
            current.source_preview,
            current.model,
            current.can_navigate_back,
            current.action_feedback_contract,
            current.input_source,
        ),
        content=content_render_key(previous) != content_render_key(current),
        actions=previous.available_actions != current.available_actions,
        feedback=(
            previous_step,
            previous.action_feedback_contract,
            previous.feedback_state,
            previous.feedback_message,
            previous.status == SessionStatus.COMPLETED,
        ) != (
            current_step,
            current.action_feedback_contract,
            current.feedback_state,
            current.feedback_message,
            current.status == SessionStatus.COMPLETED,
        ),
        visual_state=(
            previous.speaking,
            previous.voice_capture_id,
            previous.voice_capture_phase,
            previous.voice_audio_level,
            previous.voice_silence_detected,
            previous.voice_status_text,
            previous.voice_follow_up_insertion,
        ) != (
            current.speaking,
            current.voice_capture_id,
            current.voice_capture_phase,
            current.voice_audio_level,
            current.voice_silence_detected,
            current.voice_status_text,
            current.voice_follow_up_insertion,
        ),
    )


def displayed_step_id(snapshot: SessionSnapshot) -> str | None:
    if 0 <= snapshot.displayed_step_index < len(snapshot.steps):
        return snapshot.steps[snapshot.displayed_step_index].step_id
    return None
