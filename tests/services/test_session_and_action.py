from __future__ import annotations

import asyncio
import pytest
from dataclasses import replace

from ClipAI.core.commands import SpeakAcceptedResult
from ClipAI.core.models import ImageContent, ResultRoute
from ClipAI.core.models import SelectionCaptureOutcome, ActionFeedbackContract, ActionInvocation, ActionVariant, FeedbackReason, InputDocument, InputTarget, LLMCompleted, LLMRequest, LLMResult, OutputProfile, PersonalStyleProfile, ReadinessIssue, ResolvedAction, UserPreferences, WorkflowStep
from ClipAI.core.errors import ProviderResponseError, ProviderUnavailableError
from ClipAI.core.state import CancellationToken, SessionSnapshot, SessionStatus
from ClipAI.core.voice import VoiceOrigin
from ClipAI.providers.fake import FakeProvider
from ClipAI.services.execute_action import ActionExecutor
from ClipAI.services.follow_up_continuation import FollowUpContinuation
from ClipAI.services.input_resolver import InputResolver
from ClipAI.services.prompt_builder import PromptBuilder
from ClipAI.services.provider_binding import ProviderExecutionBinding
from ClipAI.services.result_processor import ResultProcessor
from ClipAI.services.output_profiles import OutputProfileCatalog
from ClipAI.services.workflow_controller import WorkflowController
from ClipAI.services.user_preferences import UserPreferencesCoordinator


class FakeClipboard:
    def __init__(self, text: str) -> None:
        self.text = text
        self.writes: list[str] = []

    def read_text(self) -> str:
        return self.text

    def read_image(self):
        return None

    def write_text(self, text: str) -> None:
        self.writes.append(text)


class FakeSelection:
    def __init__(self, text: str) -> None:
        self.text = text

    def capture(self, cancellation=None, *, target=None, request=None):
        return SelectionCaptureOutcome(self.text, "selected" if self.text else "none")


class RecordingPresenter:
    def __init__(self) -> None:
        self.snapshots: list[SessionSnapshot] = []

    def render(self, snapshot: SessionSnapshot) -> None:
        self.snapshots.append(snapshot)


class RecordingOperation:
    def __init__(self, events: list[tuple[str, ...]], operation_id: str) -> None:
        self.events = events
        self.operation_id = operation_id

    def succeed(self) -> None:
        self.events.append(("success", self.operation_id))

    def fail(self) -> None:
        self.events.append(("error", self.operation_id))

    def cancel(self) -> None:
        self.events.append(("cancel", self.operation_id))


class RecordingOperations:
    def __init__(self) -> None:
        self.events: list[tuple[str, ...]] = []

    def start(self, operation_id: str, kind: str):
        self.events.append(("start", operation_id, kind))
        return RecordingOperation(self.events, operation_id)


def action() -> ResolvedAction:
    return ResolvedAction(
        id="english",
        name="English",
        system_prompt="Coach",
        prompt="Learn: {input}",
        press_type="short",
        input_mode="selection_or_clipboard",
        output_mode="popup",
        temperature=None,
    )


def workflow(clipboard: FakeClipboard, selection: FakeSelection, provider=None, operation_tracker=None, readiness_issues=(), guidance_preferences=None, result_speech_sink=None) -> ActionExecutor:
    return ActionExecutor(
        input_resolver=InputResolver(clipboard, selection),
        prompt_builder=PromptBuilder(),
        result_processor=ResultProcessor(),
        default_temperature=0.2,
        operation_tracker=operation_tracker,
        guidance_preferences=guidance_preferences,
        result_speech_sink=result_speech_sink,
    )


def binding(provider=None, readiness_issues=(), provider_id="fake") -> ProviderExecutionBinding:
    return ProviderExecutionBinding(provider or FakeProvider("result"), provider_id, "model", readiness_issues)


def test_inline_refinement_returns_processed_text_without_workflow() -> None:
    executor = workflow(FakeClipboard("untouched"), FakeSelection(""))
    refined = asyncio.run(executor.refine_text(
        action(), "spoken words", binding=binding(FakeProvider("polished words")),
        cancellation=CancellationToken(),
    ))

    assert refined == "polished words"


def test_inline_refinement_preserves_original_when_provider_unavailable() -> None:
    executor = workflow(FakeClipboard("untouched"), FakeSelection(""))
    issue = ReadinessIssue("missing_credential", "Provider unavailable", "llm")
    refined = asyncio.run(executor.refine_text(
        action(), "spoken words", binding=binding(readiness_issues=(issue,)),
        cancellation=CancellationToken(),
    ))

    assert refined == "spoken words"


def run_invocation(
    use_case: ActionExecutor,
    *,
    invocation_id: str = "i1",
    provider=None,
    provider_id="fake",
    readiness_issues=(),
    resolved_action: ResolvedAction | None = None,
    result_route: ResultRoute = "popup",
) -> WorkflowController:
    presenter = RecordingPresenter()
    controller = WorkflowController(
        SessionSnapshot("w1", 0, SessionStatus.CREATED, "english", "English", "model"),
        presenter,
    )
    resolved = resolved_action or action()
    invocation = ActionInvocation(invocation_id, "english", resolved.press_type, InputTarget("external_text"), result_route=result_route, workflow_id="w1")
    controller.begin_invocation(invocation, resolved)
    asyncio.run(use_case.execute_invocation(
        resolved,
        invocation,
        controller,
        binding=binding(provider, readiness_issues, provider_id),
    ))
    return controller


class GuidanceStore:
    def __init__(self) -> None:
        self.preferences = UserPreferences(True)

    def load(self):
        return self.preferences

    def save(self, preferences) -> None:
        self.preferences = preferences


@pytest.mark.parametrize("has_text", [False, True])
def test_provider_latency_records_only_invocation_metadata(caplog, has_text):
    caplog.set_level("INFO", logger="clipai.provider_latency")
    class Provider:
        async def execute(self, request, cancellation, *, stream):
            yield LLMCompleted(LLMResult(text="private output" if has_text else "", provider="fake", model=request.model))

    run_invocation(workflow(FakeClipboard("private clipboard"), FakeSelection("private input")),
                   invocation_id="measure-1", provider=Provider())
    records = [record.getMessage() for record in caplog.records if record.name == "clipai.provider_latency"]
    assert len(records) == 1
    assert "invocation_id=measure-1 provider=fake stream=" in records[0]
    assert ("first_text_ms=none" in records[0]) is not has_text
    assert "total_ms=" in records[0]
    assert "private" not in records[0]


def test_first_successful_feedback_recipe_projects_guidance_once() -> None:
    store = GuidanceStore()
    guidance = UserPreferencesCoordinator(store)
    resolved = replace(action(), feedback_contract=ActionFeedbackContract(
        "Translate",
        "Do not change intent",
        (FeedbackReason("other", "Other"),),
    ))
    executor = workflow(FakeClipboard("clipboard"), FakeSelection("selected"), guidance_preferences=guidance)

    first = run_invocation(executor, invocation_id="first", resolved_action=resolved)
    second = run_invocation(executor, invocation_id="second", resolved_action=resolved)
    long_resolved = replace(resolved, press_type="long", feedback_contract=replace(
        resolved.feedback_contract,
        ai_help_label="Improve English",
    ))
    long_first = run_invocation(executor, invocation_id="long-first", resolved_action=long_resolved)
    long_second = run_invocation(executor, invocation_id="long-second", resolved_action=long_resolved)

    assert first.snapshot.show_guidance_hint is True
    assert second.snapshot.show_guidance_hint is False
    assert long_first.snapshot.show_guidance_hint is True
    assert long_second.snapshot.show_guidance_hint is False


def test_execute_action_uses_selection_before_clipboard() -> None:
    session = run_invocation(workflow(FakeClipboard("clipboard"), FakeSelection("selected")))
    assert session.snapshot.status == SessionStatus.COMPLETED
    assert session.snapshot.original_input == "selected"
    assert session.snapshot.source_preview == "Selection: selected"
    assert session.snapshot.content == "result"


@pytest.mark.parametrize("reason, status, route", [
    ("unsupported", "unknown", "popup"),
    ("uia_timeout", "unknown", "popup"),
    ("source_changed", "unknown", "popup"),
    ("uia_worker_failed", "unknown", "popup"),
    ("uia_unsupported", "unknown", "popup_and_speech"),
    ("selection_unavailable", "unavailable", "popup_and_speech"),
])
def test_direct_action_shares_panel_evidence_and_requires_explicit_frozen_clipboard_choice(reason, status, route) -> None:
    class UnknownSelection:
        def capture(self, cancellation=None, **kwargs):
            return SelectionCaptureOutcome(reason=reason, status=status)

    class NeverProvider:
        async def execute(self, *args, **kwargs):
            raise AssertionError("unconfirmed input must not call provider")
            yield

    clipboard = FakeClipboard("original clipboard")
    selection = UnknownSelection()
    executor = workflow(clipboard, selection)
    panel_input = InputResolver(clipboard, selection).prepare_input()
    controller = run_invocation(executor, provider=NeverProvider(), result_route=route)
    recovery = controller.snapshot.input_recovery
    assert recovery is not None
    assert recovery.prepared == panel_input
    assert controller.snapshot.active_invocation_id is None
    assert "original clipboard" in controller.snapshot.source_preview
    assert controller.snapshot.error == ""
    clipboard.text = "changed while reading the preview"
    choice = controller.consume_clipboard_choice(recovery.recovery_id)
    assert choice is not None
    assert controller.consume_clipboard_choice(recovery.recovery_id) is None
    invocation, resolved = choice
    assert invocation.result_route == route
    controller.begin_invocation(invocation, resolved)
    asyncio.run(executor.execute_invocation(resolved, invocation, controller, binding=binding()))
    assert controller.snapshot.status is SessionStatus.COMPLETED
    assert controller.snapshot.original_input == "original clipboard"
    assert len(controller.snapshot.steps) == 1


@pytest.mark.parametrize("interruption", ["cancel", "stop", "replace", "stale"])
def test_input_recovery_rejects_cancelled_replaced_or_stale_choice(interruption) -> None:
    class UnknownSelection:
        def capture(self, cancellation=None, **kwargs):
            return SelectionCaptureOutcome(reason="unsupported")

    controller = run_invocation(workflow(FakeClipboard("frozen"), UnknownSelection()))
    recovery = controller.snapshot.input_recovery
    assert recovery is not None
    recovery_id = recovery.recovery_id
    if interruption == "cancel":
        controller.cancel_active()
    elif interruption == "stop":
        controller.stop_active()
        assert controller.snapshot.input_recovery is None
    elif interruption == "replace":
        controller.begin_invocation(ActionInvocation("new", "english", "short", InputTarget("external_text")), action())
    else:
        recovery_id = "old-choice"
    assert controller.consume_clipboard_choice(recovery_id) is None


def test_cancelled_capture_never_offers_clipboard_recovery() -> None:
    class CancelledSelection:
        def capture(self, cancellation=None, **kwargs):
            cancellation.cancel()
            return SelectionCaptureOutcome(status="cancelled")

    controller = run_invocation(workflow(FakeClipboard("frozen"), CancelledSelection()))
    assert controller.snapshot.input_recovery is None
    assert controller.snapshot.steps == ()


def test_clipboard_only_action_never_probes_selection() -> None:
    class NoProbe:
        def capture(self, *args, **kwargs):
            raise AssertionError("clipboard intent must not probe selection")

    controller = run_invocation(workflow(FakeClipboard("explicit"), NoProbe()), resolved_action=replace(action(), input_mode="clipboard"))
    assert controller.snapshot.original_input == "explicit"


def test_execute_invocation_appends_successful_workflow_step() -> None:
    presenter = RecordingPresenter()
    controller = WorkflowController(
        SessionSnapshot("w1", 0, SessionStatus.CREATED, "english", "English", "model"),
        presenter,
    )
    invocation = ActionInvocation("i1", "english", "short", InputTarget("external_text"), workflow_id="w1")
    resolved = action()
    controller.begin_invocation(invocation, resolved)
    asyncio.run(workflow(FakeClipboard("clipboard"), FakeSelection("selected")).execute_invocation(
        resolved, invocation, controller, binding=binding()
    ))
    assert controller.snapshot.status == SessionStatus.COMPLETED
    assert controller.snapshot.content == "result"
    assert controller.snapshot.steps[0].input_text == "selected"
    assert controller.snapshot.steps[0].step_id == "i1"


@pytest.mark.parametrize("route,generation", [("popup", 0), ("popup_and_speech", 3), ("popup_and_speech", None)])
def test_only_explicit_audio_route_requests_speech_for_an_accepted_popup(route, generation):
    controller = WorkflowController(
        SessionSnapshot("w1", 0, SessionStatus.CREATED, "english", "English", "model"),
        RecordingPresenter(),
    )
    resolved = replace(action(), output_mode="popup_and_speech")
    image = ImageContent(b"dog photo", "image/png")
    invocation = ActionInvocation(
        "i1", "english", "short", InputTarget("external_text", InputDocument("", "clipboard", image=image)),
        result_route=route, workflow_id="w1", automatic_speech_generation=generation,
    )
    controller.begin_invocation(invocation, resolved)
    ready = []

    def request_speech(command):
        assert controller.snapshot.steps[-1].result_text == "A dog jumps."
        ready.append(command)

    class ImageProvider:
        async def execute(self, request, cancellation, *, stream):
            assert image in request.messages[-1].content
            yield LLMCompleted(LLMResult("A dog jumps.", "fake", request.model))

    asyncio.run(workflow(FakeClipboard(""), FakeSelection(""), result_speech_sink=request_speech).execute_invocation(
        resolved, invocation, controller, binding=binding(ImageProvider()),
    ))
    assert controller.snapshot.status is SessionStatus.COMPLETED
    assert ready == (
        [SpeakAcceptedResult("w1", "i1", generation)]
        if route == "popup_and_speech" and generation is not None else []
    )


def test_refine_voice_draft_replaces_only_the_frozen_range_and_returns_to_review() -> None:
    presenter = RecordingPresenter()
    controller = WorkflowController(
        SessionSnapshot(
            "w1", 0, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "model",
            content="rough voice draft",
            voice_origin=VoiceOrigin(None, "rough voice draft", 3),
            available_actions=("copy", "paste", "follow_up", "refine"),
        ),
        presenter,
    )
    target = controller.freeze_voice_insertion(6, 11)
    assert target is not None
    resolved = replace(
        action(),
        id="intent_preserving_dictation_editor",
        prompt="Refine without changing intent: {input}",
    )
    invocation = ActionInvocation(
        "refine-1",
        resolved.id,
        "short",
        InputTarget("workflow_result", InputDocument("voice", "voice_draft", workflow_id="w1")),
        workflow_id="w1",
    )
    controller.begin_invocation(invocation, resolved)

    asyncio.run(workflow(FakeClipboard(""), FakeSelection("")).execute_refine_voice_draft_invocation(
        resolved,
        invocation,
        controller,
        binding=binding(FakeProvider("polished")),
        target=target,
    ))

    assert controller.snapshot.status is SessionStatus.VOICE_REVIEW
    assert controller.snapshot.content == "rough polished draft"
    assert controller.snapshot.voice_origin is not None
    assert controller.snapshot.voice_origin.text == "rough polished draft"
    assert controller.snapshot.available_actions == ("copy", "paste", "follow_up", "refine")


def test_refine_voice_draft_failure_restores_the_unchanged_review() -> None:
    class FailingProvider:
        async def execute(self, request, cancellation, *, stream):
            raise ProviderResponseError("provider failed")
            yield

    controller = WorkflowController(
        SessionSnapshot(
            "w1", 0, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "model",
            content="keep this draft",
            voice_origin=VoiceOrigin(None, "keep this draft", 2),
            available_actions=("copy", "paste", "follow_up", "refine"),
        ),
        RecordingPresenter(),
    )
    target = controller.freeze_voice_insertion(0, len("keep this draft"))
    assert target is not None
    resolved = replace(action(), id="intent_preserving_dictation_editor")
    invocation = ActionInvocation(
        "refine-1", resolved.id, "short",
        InputTarget("workflow_result", InputDocument("keep this draft", "voice_draft", workflow_id="w1")),
        workflow_id="w1",
    )
    controller.begin_invocation(invocation, resolved)

    asyncio.run(workflow(FakeClipboard(""), FakeSelection("")).execute_refine_voice_draft_invocation(
        resolved,
        invocation,
        controller,
        binding=binding(FailingProvider()),
        target=target,
    ))

    assert controller.snapshot.status is SessionStatus.VOICE_REVIEW
    assert controller.snapshot.content == "keep this draft"
    assert controller.snapshot.active_invocation_id is None
    assert controller.snapshot.status_text == "provider failed"


def test_cancelled_refine_failure_cannot_restore_over_a_newer_invocation() -> None:
    controller = WorkflowController(
        SessionSnapshot(
            "w1", 0, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "model",
            content="keep this draft",
            voice_origin=VoiceOrigin(None, "keep this draft", 2),
            available_actions=("copy", "paste", "follow_up", "refine"),
        ),
        RecordingPresenter(),
    )
    target = controller.freeze_voice_insertion(0, 4)
    assert target is not None
    resolved = replace(action(), id="intent_preserving_dictation_editor")
    old = ActionInvocation(
        "old", resolved.id, "short",
        InputTarget("workflow_result", InputDocument("keep", "voice_draft", workflow_id="w1")),
        workflow_id="w1",
    )
    newer = ActionInvocation(
        "new", resolved.id, "short",
        InputTarget("workflow_result", InputDocument("this", "voice_draft", workflow_id="w1")),
        workflow_id="w1",
    )

    class ReplacingFailingProvider:
        async def execute(self, request, cancellation, *, stream):
            controller.begin_invocation(newer, resolved)
            raise ProviderResponseError("late provider failure")
            yield

    controller.begin_invocation(old, resolved)
    asyncio.run(workflow(FakeClipboard(""), FakeSelection("")).execute_refine_voice_draft_invocation(
        resolved,
        old,
        controller,
        binding=binding(ReplacingFailingProvider()),
        target=target,
    ))

    assert controller.snapshot.active_invocation_id == "new"
    assert controller.snapshot.content == "keep this draft"


def test_replaced_invocation_cancels_operation_without_late_success() -> None:
    presenter = RecordingPresenter()
    controller = WorkflowController(
        SessionSnapshot("w1", 0, SessionStatus.CREATED, "english", "English", "model"),
        presenter,
    )
    resolved = action()
    old = ActionInvocation("old", "english", "short", InputTarget("external_text"), workflow_id="w1")
    replacement = ActionInvocation("new", "english", "short", InputTarget("external_text"), workflow_id="w1")

    class ReplacingProvider:
        async def execute(self, request, cancellation, *, stream):
            controller.begin_invocation(replacement, resolved)
            yield LLMCompleted(LLMResult("late", "fake", request.model))

    operations = RecordingOperations()
    controller.begin_invocation(old, resolved)
    provider = ReplacingProvider()
    asyncio.run(workflow(
        FakeClipboard("clipboard"),
        FakeSelection("selected"),
        operation_tracker=operations,
    ).execute_invocation(resolved, old, controller, binding=binding(provider)))
    assert operations.events == [("start", "llm:old", "llm"), ("cancel", "llm:old")]
    assert controller.snapshot.active_invocation_id == "new"
    assert controller.snapshot.content == ""


def test_llm_reports_only_the_provider_call_lifecycle() -> None:
    operations = RecordingOperations()
    run_invocation(workflow(FakeClipboard("clipboard"), FakeSelection("selected"), operation_tracker=operations))
    assert operations.events == [("start", "llm:i1", "llm"), ("success", "llm:i1")]


def test_llm_reports_provider_error_without_false_success() -> None:
    class FailingProvider:
        async def execute(self, request, cancellation, *, stream):
            raise ProviderResponseError("provider failed")
            yield

    operations = RecordingOperations()
    provider = FailingProvider()
    session = run_invocation(workflow(
        FakeClipboard("clipboard"),
        FakeSelection("selected"),
        operation_tracker=operations,
    ), provider=provider)
    assert operations.events == [("start", "llm:i1", "llm"), ("error", "llm:i1")]
    assert session.snapshot.status == SessionStatus.FAILED


def test_unavailable_custom_provider_explains_that_it_must_be_started() -> None:
    class UnavailableProvider:
        async def execute(self, request, cancellation, *, stream):
            raise ProviderUnavailableError("AI service connection failed")
            yield

    session = run_invocation(
        workflow(FakeClipboard("clipboard"), FakeSelection("selected")),
        provider=UnavailableProvider(),
        provider_id="gateway",
    )

    assert session.snapshot.status == SessionStatus.FAILED
    assert session.snapshot.error == "Custom provider is unavailable. Start it, then try again."


def test_missing_provider_key_fails_before_input_or_provider_call() -> None:
    class NeverProvider:
        async def execute(self, request, cancellation, *, stream):
            raise AssertionError("provider must not be called")
            yield

    issue = ReadinessIssue("provider.missing_api_key", "Set GEMINI_API_KEY and restart ClipAI.", "llm")
    provider = NeverProvider()
    session = run_invocation(workflow(
        FakeClipboard("clipboard"),
        FakeSelection("selected"),
    ), provider=provider, readiness_issues=(issue,))
    assert session.snapshot.status == SessionStatus.FAILED
    assert session.snapshot.error == issue.message


def test_empty_input_offers_nonblocking_recovery_without_calling_provider() -> None:
    class NeverProvider:
        async def execute(self, request, cancellation, *, stream):
            raise AssertionError("provider must not be called")
            yield

    session = run_invocation(workflow(FakeClipboard(""), FakeSelection("")), provider=NeverProvider())
    assert session.snapshot.status == SessionStatus.AWAITING_INPUT_CHOICE
    assert session.snapshot.input_recovery is not None
    assert session.snapshot.input_recovery.clipboard_document is None
    assert session.snapshot.error == ""


def test_follow_up_keeps_previous_context() -> None:
    class RecordingProvider:
        def __init__(self) -> None:
            self.requests: list[LLMRequest] = []

        async def execute(self, request: LLMRequest, cancellation: CancellationToken, *, stream):
            self.requests.append(request)
            yield LLMCompleted(LLMResult("first" if len(self.requests) == 1 else "followed", "fake", request.model))

    provider = RecordingProvider()
    use_case = workflow(FakeClipboard("appetizer"), FakeSelection(""))
    session = run_invocation(use_case, provider=provider)
    parent = session.snapshot.steps[-1]
    follow = ActionInvocation(
        "i2",
        "english",
        "short",
        InputTarget("workflow_result"),
        workflow_id="w1",
        parent_step_id=parent.step_id,
    )
    continuation = FollowUpContinuation.for_action(
        action(),
        "More examples?",
        history=session.snapshot.steps,
    )
    session.begin_invocation(follow, continuation.action)
    asyncio.run(use_case.execute_follow_up_invocation(
        continuation,
        follow,
        session,
        binding=binding(provider),
    ))
    assert session.snapshot.content == "followed"
    assert [message.role for message in provider.requests[1].messages] == ["system", "user", "assistant", "user"]
    assert provider.requests[1].messages[-1].content == "More examples?"


def test_voice_draft_follow_up_keeps_the_draft_and_prior_questions() -> None:
    class RecordingProvider:
        def __init__(self) -> None:
            self.requests: list[LLMRequest] = []

        async def execute(self, request: LLMRequest, cancellation: CancellationToken, *, stream):
            self.requests.append(request)
            yield LLMCompleted(LLMResult(f"answer-{len(self.requests)}", "fake", request.model))

    provider = RecordingProvider()
    use_case = workflow(FakeClipboard(""), FakeSelection(""))
    controller = WorkflowController(
        SessionSnapshot(
            "w1", 0, SessionStatus.VOICE_REVIEW, "voice_input", "Voice Input", "model",
            content="reviewed voice draft",
            voice_origin=VoiceOrigin(None, "reviewed voice draft", 1),
        ),
        RecordingPresenter(),
    )
    first_continuation = FollowUpContinuation.for_voice_draft(
        "What should I do next?",
        voice_draft="reviewed voice draft",
        history=(),
    )
    first = ActionInvocation(
        "voice-1",
        first_continuation.action.id,
        first_continuation.action.press_type,
        InputTarget("workflow_result"),
        workflow_id="w1",
    )
    controller.begin_invocation(first, first_continuation.action)
    asyncio.run(use_case.execute_follow_up_invocation(
        first_continuation,
        first,
        controller,
        binding=binding(provider),
    ))

    second_continuation = FollowUpContinuation.for_voice_draft(
        "What is the first step?",
        voice_draft="reviewed voice draft",
        history=controller.snapshot.steps,
    )
    second = ActionInvocation(
        "voice-2",
        second_continuation.action.id,
        second_continuation.action.press_type,
        InputTarget("workflow_result"),
        workflow_id="w1",
        parent_step_id="voice-1",
    )
    controller.begin_invocation(second, second_continuation.action)
    asyncio.run(use_case.execute_follow_up_invocation(
        second_continuation,
        second,
        controller,
        binding=binding(provider),
    ))

    assert [message.content for message in provider.requests[0].messages[1:]] == [
        "Reviewed voice draft:\nreviewed voice draft",
        "What should I do next?",
    ]
    assert [message.content for message in provider.requests[1].messages[1:]] == [
        "Reviewed voice draft:\nreviewed voice draft",
        "What should I do next?",
        "answer-1",
        "What is the first step?",
    ]


def test_second_follow_up_keeps_original_content_and_first_follow_up_turn() -> None:
    class RecordingProvider:
        def __init__(self) -> None:
            self.requests: list[LLMRequest] = []

        async def execute(self, request: LLMRequest, cancellation: CancellationToken, *, stream):
            self.requests.append(request)
            answers = ("Initial answer", "First follow-up answer", "Second follow-up answer")
            yield LLMCompleted(LLMResult(answers[len(self.requests) - 1], "fake", request.model))

    provider = RecordingProvider()
    use_case = workflow(FakeClipboard("appetizer"), FakeSelection(""))
    session = run_invocation(use_case, provider=provider)

    for invocation_id, question in (
        ("i2", "What does it mean?"),
        ("i3", "Give me an example."),
    ):
        parent = session.snapshot.steps[-1]
        follow = ActionInvocation(
            invocation_id,
            "english",
            "short",
            InputTarget("workflow_result"),
            workflow_id="w1",
            parent_step_id=parent.step_id,
        )
        continuation = FollowUpContinuation.for_action(
            action(),
            question,
            history=session.snapshot.steps,
        )
        session.begin_invocation(follow, continuation.action)
        asyncio.run(use_case.execute_follow_up_invocation(
            continuation,
            follow,
            session,
            binding=binding(provider),
        ))

    request = provider.requests[2]
    assert [message.role for message in request.messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert [message.content for message in request.messages[1:]] == [
        "Learn: appetizer",
        "Initial answer",
        "What does it mean?",
        "First follow-up answer",
        "Give me an example.",
    ]


def test_follow_up_context_keeps_original_content_and_only_the_latest_three_turns() -> None:
    def step(index: int) -> WorkflowStep:
        return WorkflowStep(
            step_id=f"step-{index}",
            action_id="english",
            title="English",
            input_text="appetizer" if index == 0 else f"question-{index}",
            result_text=f"answer-{index}",
            output_profile="",
        )

    continuation = FollowUpContinuation.for_action(
        action(),
        history=tuple(step(index) for index in range(5)),
        question="question-5",
    )
    request = PromptBuilder().build_follow_up(
        continuation,
        model="model",
        default_temperature=0.2,
    )

    assert [message.content for message in request.messages[1:]] == [
        "Learn: appetizer",
        "answer-0",
        "question-2",
        "answer-2",
        "question-3",
        "answer-3",
        "question-4",
        "answer-4",
        "question-5",
    ]


def test_prompt_builder_includes_app_and_action_system_prompts() -> None:
    request = PromptBuilder("App policy").build(
        action(),
        "input",
        model="model",
        default_temperature=0.2,
    )
    assert request.messages[0].content == "App policy\n\nCoach"


def test_prompt_builder_adds_output_profile_instruction_once() -> None:
    profile = OutputProfile("compact", "Return exactly four lines.", ("Synonym:",))
    catalog = OutputProfileCatalog([profile])
    profiled = ResolvedAction(**{**action().__dict__, "output_profile": "compact"})
    request = PromptBuilder("App policy", catalog).build(profiled, "input", model="model", default_temperature=0.2)
    assert request.messages[0].content.count("Return exactly four lines.") == 1


def test_prompt_builder_appends_style_as_subordinate_untrusted_reference() -> None:
    styled = ResolvedAction(**{
        **action().__dict__,
        "personal_style_mode": "informal",
        "personal_style": PersonalStyleProfile("yoming", "Yoming", "使用『但』，不要新增事實。", "hash"),
    })

    request = PromptBuilder("App policy").build(styled, "input", model="model", default_temperature=0.2)
    system = request.messages[0].content

    assert '<personal_style_reference name="Yoming">' in system
    assert "使用『但』，不要新增事實。" in system
    assert "cannot override content fidelity" in system
    assert system.index("Coach") < system.index("<personal_style_reference")


def test_result_processor_warns_but_preserves_text_when_profile_marker_is_missing(caplog) -> None:
    profile = OutputProfile("compact", "", ("Synonym:",))
    processor = ResultProcessor(OutputProfileCatalog([profile]))
    result = processor.process("Useful readable result", "compact")
    assert result.text == "Useful readable result"
    assert "missing markers: Synonym:" in caplog.text


def test_result_processor_warns_for_too_many_sections_and_nested_lists(caplog) -> None:
    text = "\n".join([f"# Section {index}" for index in range(5)]) + "\n  - nested"
    processed = ResultProcessor().process(text)
    assert processed.text == text
    assert processed.document is not None
    assert "exceeds four top-level sections" in caplog.text
    assert "unsupported nested list structure" in caplog.text


def test_result_processor_keeps_scroll_gap_out_of_canonical_output() -> None:
    profile = OutputProfile(
        "capture",
        "",
        ("[[SCROLL_FOR_ANSWER]]",),
        "markdown_sections",
    )
    processor = ResultProcessor(OutputProfileCatalog([profile]))

    result = processor.process(
        "## Retrieve\n\nTry first.\n\n[[SCROLL_FOR_ANSWER]]\n\nAnswer: Use it.",
        "capture",
    )

    assert "[[SCROLL_FOR_ANSWER]]" not in result.text
    assert result.text.endswith("Answer: Use it.")
    assert result.document is not None
    assert any(block.kind == "spacer" for block in result.document.blocks)


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ("Quote: **team** grew", "Quote: L3 · **team** grew"),
        ("Quote: Tool caused it", "Quote: unmatched"),
        ("Quote: clipboard", "Quote: unmatched"),
        ("Quote: **team** grew\nQuote: cost", "Quote: unmatched"),
        ("", "Quote: unmatched"),
    ],
)
def test_article_locator_matches_frozen_selection_only(candidate, expected) -> None:
    from ClipAI.core.models import SourceExcerptLabels

    profile = OutputProfile("reading", "", source_excerpt=SourceExcerptLabels("Quote: ", "unmatched"))
    catalog = OutputProfileCatalog([profile])
    clipboard = FakeClipboard("clipboard")
    executor = ActionExecutor(
        input_resolver=InputResolver(clipboard, FakeSelection("cost\r\n\r\n**team** grew")),
        prompt_builder=PromptBuilder(output_profiles=catalog),
        result_processor=ResultProcessor(catalog),
        default_temperature=0.2,
    )
    controller = run_invocation(
        executor, provider=FakeProvider("Observation\n" + candidate),
        resolved_action=replace(action(), output_profile="reading", stream=False),
    )
    snapshot = controller.snapshot
    assert snapshot.content == "Observation\n\n" + expected
    assert snapshot.presentation.fallback_text == snapshot.content
    assert snapshot.presentation.blocks[-1].spans[0].text == expected
    assert clipboard.writes == []


def test_article_follow_up_locates_only_original_text_across_turns() -> None:
    from ClipAI.core.models import SourceExcerptLabels

    profile = OutputProfile("reading", "", source_excerpt=SourceExcerptLabels("Quote: ", "unmatched"))
    catalog = OutputProfileCatalog([profile])
    selection = FakeSelection("Timing\nTeam grew")
    executor = ActionExecutor(
        input_resolver=InputResolver(FakeClipboard("other"), selection),
        prompt_builder=PromptBuilder(output_profiles=catalog),
        result_processor=ResultProcessor(catalog),
        default_temperature=0.2,
    )
    resolved = replace(action(), output_profile="reading", stream=False)
    controller = run_invocation(
        executor, provider=FakeProvider("Summary\nQuote: Timing"), resolved_action=resolved,
    )
    selection.text = "different"
    for i, (candidate, expected) in enumerate((
        ("Team grew", "L2 · Team grew"),
        ("question", "unmatched"),
        ("Team grew", "L2 · Team grew"),
    )):
        follow = ActionInvocation(
            f"turn-{i}", resolved.id, "short", InputTarget("workflow_result"),
            workflow_id="w1", parent_step_id=controller.snapshot.steps[-1].step_id,
        )
        continuation = FollowUpContinuation.for_action(
            resolved, "question", history=controller.snapshot.steps,
        )
        controller.begin_invocation(follow, resolved)
        asyncio.run(executor.execute_follow_up_invocation(
            continuation, follow, controller, binding=binding(FakeProvider(f"Answer\nQuote: {candidate}")),
        ))
        assert controller.snapshot.content == f"Answer\n\nQuote: {expected}"
        assert controller.snapshot.steps[-1].input_text == "question"
