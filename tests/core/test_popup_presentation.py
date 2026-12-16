from __future__ import annotations

from dataclasses import FrozenInstanceError, fields, replace

import pytest

from ClipAI.core.commands import SetPopupSpeechSpeed, SetSpeechSpeed
from ClipAI.core.models import ActionFeedbackContract, FeedbackReason, SpeechSpeedState, WorkflowStep
from ClipAI.core.popup_presentation import PopupPresentationModel, project_popup_presentation
from ClipAI.core.state import SessionSnapshot, SessionStatus


def _contract() -> ActionFeedbackContract:
    return ActionFeedbackContract(
        "AI helps",
        "AI does not decide",
        (FeedbackReason("other", "Other"),),
    )


def _step(step_id: str = "step-1") -> WorkflowStep:
    return WorkflowStep(step_id, "action", "Action", "input", "result", "plain_text")


@pytest.mark.parametrize(("target", "example", "masked"), [
    ("appetizer", "An appetizer, please.", "An ____, please."),
    ("take off", "Take off your shoes.", "____ your shoes."),
    ("it", "It is worth it.", "____ is worth ____."),
    ("C++", "I write C++.", "I write ____."),
    ("art", "A party!", None),
    ("go", "She went home.", None),
    ("hello", "Hello!", None),
])
def test_practice_masks_only_recoverable_expressions(target, example, masked):
    content = f"{target}\n詞義\n{example}"
    card = SessionSnapshot(
        "w", 1, SessionStatus.COMPLETED, "action", "Action", "model",
        available_actions=("speaker",), content=content, displayed_step_index=0,
        steps=(replace(_step(), output_profile="english_learning_compact"),),
    )
    audio = project_popup_presentation(card, speech_speed=SpeechSpeedState("normal")).audio
    assert audio.practice_sentence == masked
    assert card.content == content
    assert replace(audio, learning=False).practice_sentence is None
    assert replace(audio, segments=()).practice_sentence is None


def test_popup_speed_projects_each_workflow_step_independently() -> None:
    snapshot = SessionSnapshot(
        "workflow", 1, SessionStatus.COMPLETED, "action", "Action", "model",
        available_actions=("speaker",),
        steps=(replace(_step(), popup_speech_speed="super_fast"), _step("step-2")),
        displayed_step_index=1,
    )
    state = SpeechSpeedState(None, pending_learning_speed="fast", update_pending=True)
    audio = project_popup_presentation(snapshot, speech_speed=state).audio
    assert audio is not None
    assert (audio.selected_speed, audio.shown_speed, audio.next_speed, audio.saving) == (None, None, "slow", False)
    assert audio.speed_command(
        audio.next_speed, workflow_id="workflow", speaking=True, operation_id="operation",
    ) == SetPopupSpeechSpeed("workflow", "step-2", "slow")

    previous = replace(snapshot, displayed_step_index=0)
    audio = project_popup_presentation(previous, speech_speed=state).audio
    assert audio is not None
    assert (audio.selected_speed, audio.shown_speed, audio.next_speed, audio.saving) == (
        "super_fast", "super_fast", "slow", False,
    )


def test_learning_popup_speed_distinguishes_inherited_and_pending_presets() -> None:
    snapshot = SessionSnapshot(
        "workflow", 1, SessionStatus.COMPLETED, "action", "Action", "model",
        available_actions=("speaker",),
        steps=(replace(_step(), output_profile="english_learning_compact"),),
        displayed_step_index=0,
    )
    state = SpeechSpeedState("normal", pending_learning_speed="fast", update_pending=True)
    audio = project_popup_presentation(snapshot, speech_speed=state).audio
    assert audio is not None
    assert (audio.selected_speed, audio.shown_speed, audio.next_speed, audio.saving) == ("normal", "fast", "fast", True)
    for speaking, target in ((True, "workflow"), (False, "")):
        assert audio.speed_command(
            "slow", workflow_id="workflow", speaking=speaking, operation_id="operation",
        ) == SetSpeechSpeed("slow", "operation", True, target, "step-1")


def test_popup_presentation_model_is_frozen_and_excludes_content_and_flash() -> None:
    model = project_popup_presentation(SessionSnapshot(
        "workflow-1",
        1,
        SessionStatus.CREATED,
        "action",
        "Action",
        "model",
    ))

    assert isinstance(model, PopupPresentationModel)
    assert "content" not in {field.name for field in fields(model)}
    assert "flash" not in {field.name for field in fields(model)}
    with pytest.raises(FrozenInstanceError):
        model.title = "changed"  # type: ignore[misc]


def test_completed_displayed_step_projects_feedback_and_unseen_guidance() -> None:
    contract = _contract()
    step = _step()
    snapshot = SessionSnapshot(
        "workflow-1",
        1,
        SessionStatus.COMPLETED,
        "action",
        "Action",
        "model",
        source_preview="Selection",
        pinned=True,
        available_actions=("speaker", "copy", "follow_up"),
        speaking=True,
        steps=(step,),
        displayed_step_index=0,
        can_navigate_back=True,
        action_feedback_contract=contract,
        input_source="selection",
        feedback_state="pending",
        feedback_message="Saving",
        show_guidance_hint=True,
    )

    model = project_popup_presentation(snapshot, guidance_already_shown=False)

    assert model.title == "Action"
    assert model.model == "model"
    assert model.source_preview == "Selection"
    assert model.pinned is True
    assert model.back is True
    assert model.contract is contract
    assert model.input_source == "selection"
    assert model.guidance is True
    assert model.enabled_actions == ("speaker", "copy", "follow_up")
    assert model.speaking is True
    assert model.feedback is not None
    assert model.feedback.step_id == "step-1"
    assert model.feedback.contract is contract
    assert model.feedback.state == "pending"
    assert model.feedback.message == "Saving"


@pytest.mark.parametrize(
    ("status", "displayed_step_index", "contract"),
    (
        (SessionStatus.REQUESTING_PROVIDER, 0, _contract()),
        (SessionStatus.COMPLETED, -1, _contract()),
        (SessionStatus.COMPLETED, 1, _contract()),
        (SessionStatus.COMPLETED, 0, None),
    ),
)
def test_feedback_requires_completed_contract_and_valid_displayed_step(
    status: SessionStatus,
    displayed_step_index: int,
    contract: ActionFeedbackContract | None,
) -> None:
    model = project_popup_presentation(SessionSnapshot(
        "workflow-1",
        1,
        status,
        "action",
        "Action",
        "model",
        steps=(_step(),),
        displayed_step_index=displayed_step_index,
        action_feedback_contract=contract,
    ))

    assert model.feedback is None


def test_guidance_requires_completed_flag_and_caller_reports_not_shown() -> None:
    completed = SessionSnapshot(
        "workflow-1",
        1,
        SessionStatus.COMPLETED,
        "action",
        "Action",
        "model",
        show_guidance_hint=True,
    )

    assert project_popup_presentation(completed).guidance is True
    assert project_popup_presentation(completed, guidance_already_shown=True).guidance is False
    assert project_popup_presentation(
        completed.evolve(status=SessionStatus.REQUESTING_PROVIDER),
    ).guidance is False


def test_contextual_question_excludes_follow_up_from_baseline_actions() -> None:
    model = project_popup_presentation(SessionSnapshot(
        "workflow-1",
        1,
        SessionStatus.CONTEXT_QUESTION,
        "contextual_question",
        "Ask this",
        "model",
        available_actions=("copy", "follow_up"),
    ))

    assert model.enabled_actions == ("copy",)


def test_retryable_workflow_projects_regenerate_without_mutating_output_actions() -> None:
    snapshot = SessionSnapshot(
        "workflow-1",
        1,
        SessionStatus.REQUESTING_PROVIDER,
        "action",
        "Action",
        "model",
        available_actions=("copy",),
        can_regenerate=True,
    )

    model = project_popup_presentation(snapshot)

    assert snapshot.available_actions == ("copy",)
    assert model.enabled_actions == ("copy", "regenerate")
