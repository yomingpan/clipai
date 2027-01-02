from dataclasses import replace

from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.core.voice import VoiceOrigin
from ClipAI.core.workflow_view_projection import (
    AppendContent, Flash, SetContent, SetEditableContent, WorkflowViewState, project_workflow_view,
)


def snapshot(status, **changes):
    return replace(SessionSnapshot("wf", 1, status, "action", "Title", "model"), **changes)


def test_repeated_completion_does_not_flash_again():
    completed = snapshot(SessionStatus.COMPLETED, content="complete")
    operations, state = project_workflow_view(None, completed, WorkflowViewState(), False)
    assert Flash("success") in operations
    repeated, _ = project_workflow_view(completed, replace(completed, revision=2), state, False)
    assert not any(isinstance(operation, Flash) for operation in repeated)


def test_unrelated_partial_content_replaces_instead_of_appending():
    previous = snapshot(SessionStatus.REQUESTING_PROVIDER, content="old", result_completeness="partial")
    current = replace(previous, revision=2, content="new")
    operations, _ = project_workflow_view(previous, current, WorkflowViewState(), False)
    assert SetContent((("new", "body"),)) in operations
    assert not any(isinstance(operation, AppendContent) for operation in operations)


def test_continuous_voice_edit_acknowledgement_keeps_the_live_editor():
    previous = snapshot(SessionStatus.VOICE_REVIEW, content="initial", voice_origin=VoiceOrigin(None, "initial", 1))
    current = replace(previous, revision=2, content="edit", voice_origin=VoiceOrigin(None, "edit", 2))
    operations, _ = project_workflow_view(previous, current, WorkflowViewState(), False)
    assert not any(isinstance(operation, SetEditableContent) for operation in operations)
