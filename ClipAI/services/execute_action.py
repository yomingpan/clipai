from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import contextmanager
import logging
from time import monotonic
from typing import TypeVar
from uuid import uuid4

from ClipAI.core.commands import SpeakAcceptedResult
from ClipAI.core.errors import CancelledError, ClipAIError, ProviderUnavailableError
from ClipAI.core.models import ActionInvocation, LLMCompleted, LLMProviderEvent, LLMRequest, LLMResult, LLMTextDelta, ProcessedResult, ResolvedAction
from ClipAI.core.ports import OperationHandle, OperationTracker
from ClipAI.core.state import SessionStatus
from ClipAI.core.voice import VoiceDraftTarget
from ClipAI.services.input_resolver import InputResolver
from ClipAI.services.follow_up_continuation import FollowUpContinuation
from ClipAI.services.prompt_builder import PromptBuilder
from ClipAI.services.provider_binding import ProviderExecutionBinding
from ClipAI.services.result_processor import ResultProcessor
from ClipAI.services.result_router import ResultRouter
from ClipAI.services.workflow_controller import WorkflowController
from ClipAI.services.user_preferences import UserPreferencesCoordinator


_LATENCY_LOGGER = logging.getLogger("clipai.provider_latency")


@contextmanager
def _measure_provider_latency(invocation_id: str, provider: str, stream: bool):
    started = monotonic()
    first_text_at: float | None = None

    def observe(event: LLMProviderEvent) -> None:
        nonlocal first_text_at
        if first_text_at is None and (
            (isinstance(event, LLMTextDelta) and event.text)
            or (isinstance(event, LLMCompleted) and event.result.text)
        ):
            first_text_at = monotonic()

    try:
        yield observe
    finally:
        _LATENCY_LOGGER.info(
            "Provider latency invocation_id=%s provider=%s stream=%d first_text_ms=%s total_ms=%d",
            invocation_id, provider, stream,
            "none" if first_text_at is None else round((first_text_at - started) * 1000),
            round((monotonic() - started) * 1000),
        )


class ActionExecutor:
    def __init__(
        self,
        *,
        input_resolver: InputResolver,
        prompt_builder: PromptBuilder,
        result_processor: ResultProcessor,
        default_temperature: float,
        available_actions: tuple[str, ...] = ("copy", "follow_up"),
        operation_tracker: OperationTracker | None = None,
        result_router: ResultRouter | None = None,
        guidance_preferences: UserPreferencesCoordinator | None = None,
        blocking_runner: Callable[[str, Callable[[], object]], Awaitable[object]] | None = None,
        result_speech_sink: Callable[[SpeakAcceptedResult], None] | None = None,
    ) -> None:
        self._input_resolver = input_resolver
        self._prompt_builder = prompt_builder
        self._result_processor = result_processor
        self._default_temperature = default_temperature
        self._available_actions = available_actions
        self._operation_tracker = operation_tracker
        self._result_router = result_router or ResultRouter()
        self._guidance_preferences = guidance_preferences
        self._blocking_runner = blocking_runner
        self._result_speech_sink = result_speech_sink

    async def execute_invocation(
        self,
        action: ResolvedAction,
        invocation: ActionInvocation,
        workflow: WorkflowController,
        *,
        binding: ProviderExecutionBinding,
    ) -> None:
        token = workflow.cancellation
        try:
            if self._fail_workflow_if_not_ready(workflow, invocation.invocation_id, binding):
                return
            document = invocation.input_target.document
            if document is None and invocation.input_target.clipboard_image_sequence is not None:
                sequence = invocation.input_target.clipboard_image_sequence
                document = await self._run_blocking(
                    f"input:{invocation.invocation_id}",
                    lambda: self._input_resolver.resolve_frozen_clipboard_image(sequence),
                )
            elif document is None and invocation.result_route != "speech":
                prepared = await self._run_blocking(
                    f"input:{invocation.invocation_id}",
                    lambda: self._input_resolver.prepare_input(
                        token, request=invocation.input_target.selection_request,
                        probe_selection=action.input_mode == "selection_or_clipboard",
                    ),
                )
                document = prepared.resolve(
                    action.input_mode,
                    require_selection_evidence=invocation.result_route == "popup_and_speech",
                ).document
                if document is None:
                    workflow.await_input_choice(invocation, action, prepared)
                    return
            elif document is None:
                document = await self._run_blocking(
                    f"input:{invocation.invocation_id}",
                    lambda: self._input_resolver.resolve(action.input_mode, token, request=invocation.input_target.selection_request),
                )
            workflow.bind_retry_input(invocation.invocation_id, document)
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.PREPARING_REQUEST,
                status_text=f"Preparing {action.name}...",
                input_source=document.source,
            ) is None:
                return
            request = await self._run_blocking(
                f"prompt:{invocation.invocation_id}",
                lambda: self._prompt_builder.build(
                    action,
                    document.text,
                    model=binding.model,
                    default_temperature=self._default_temperature,
                    image=document.image,
                ),
            )
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.REQUESTING_PROVIDER,
                status_text=f"Asking {binding.provider_id}...",
            ) is None:
                return
            result = await self._complete_provider_for_invocation(request, invocation.invocation_id, token, binding, action.stream, workflow)
            if invocation.english_direct_paste and (
                not result.text.strip() or result.finish_reason not in (None, "stop", "STOP", "end_turn")
            ):
                raise ClipAIError("未取得完整的英文譯文，已停止貼上。")
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.PROCESSING_RESULT,
                status_text="Rendering result...",
            ) is None:
                return
            processed = await self._run_blocking(
                f"result:{invocation.invocation_id}",
                lambda: self._result_processor.process(
                    result.text, action.output_profile, source_text=document.text if document.image is None else "",
                ),
            )
            if invocation.english_direct_paste and not processed.text.strip():
                raise ClipAIError("未取得可核對的英文譯文，已停止貼上。")
            show_guidance_hint = self._consume_guidance_hint(action, invocation)

            def publish_popup(routed: ProcessedResult) -> None:
                completed = workflow.complete(
                    invocation,
                    action,
                    document,
                    routed.text,
                    self._available_actions,
                    routed.document,
                    provider=result.provider,
                    model=result.model,
                    show_guidance_hint=show_guidance_hint,
                    provider_text_unchanged=invocation.english_direct_paste and routed.text == result.text,
                )
                if (
                    completed is not None
                    and invocation.result_route == "popup_and_speech"
                    and invocation.automatic_speech_generation is not None
                    and self._result_speech_sink is not None
                ):
                    self._result_speech_sink(SpeakAcceptedResult(
                        completed.session_id, invocation.invocation_id, invocation.automatic_speech_generation,
                    ))

            await self._result_router.route(
                invocation.result_route,
                processed,
                workflow_id=invocation.workflow_id or invocation.invocation_id,
                cancellation=token,
                popup_sink=publish_popup,
            )
            if invocation.result_route == "speech":
                workflow.complete(
                    invocation,
                    action,
                    document,
                    processed.text,
                    (),
                    processed.document,
                    provider=result.provider,
                    model=result.model,
                )
        except CancelledError:
            return
        except ClipAIError as exc:
            workflow.fail(invocation.invocation_id, _provider_error_message(exc, binding.provider_id))

    async def execute_follow_up_invocation(
        self,
        continuation: FollowUpContinuation,
        invocation: ActionInvocation,
        workflow: WorkflowController,
        *,
        binding: ProviderExecutionBinding,
    ) -> None:
        action = continuation.action
        token = workflow.cancellation
        try:
            if self._fail_workflow_if_not_ready(workflow, invocation.invocation_id, binding):
                return
            document = continuation.input_document(workflow.snapshot.session_id)
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.PREPARING_REQUEST,
                status_text=f"Preparing {action.name}...",
                input_source=document.source,
            ) is None:
                return
            request = await self._run_blocking(
                f"prompt:{invocation.invocation_id}",
                lambda: self._prompt_builder.build_follow_up(
                    continuation,
                    model=binding.model,
                    default_temperature=self._default_temperature,
                ),
            )
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.REQUESTING_PROVIDER,
                status_text=f"Asking {binding.provider_id}...",
            ) is None:
                return
            result = await self._complete_provider_for_invocation(request, invocation.invocation_id, token, binding, action.stream, workflow)
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.PROCESSING_RESULT,
                status_text="Rendering result...",
            ) is None:
                return
            processed = await self._run_blocking(
                f"result:{invocation.invocation_id}",
                lambda: self._result_processor.process(
                    result.text, action.output_profile, source_text=continuation.action_source_text,
                ),
            )
            show_guidance_hint = self._consume_guidance_hint(action, invocation)
            await self._result_router.route(
                invocation.result_route,
                processed,
                workflow_id=invocation.workflow_id or invocation.invocation_id,
                cancellation=token,
                popup_sink=lambda routed: workflow.complete(
                    invocation,
                    action,
                    document,
                    routed.text,
                    self._available_actions,
                    routed.document,
                    provider=result.provider,
                    model=result.model,
                    show_guidance_hint=show_guidance_hint,
                ),
            )
        except CancelledError:
            return
        except ClipAIError as exc:
            workflow.fail(invocation.invocation_id, _provider_error_message(exc, binding.provider_id))

    async def execute_refine_voice_draft_invocation(
        self,
        action: ResolvedAction,
        invocation: ActionInvocation,
        workflow: WorkflowController,
        *,
        binding: ProviderExecutionBinding,
        target: VoiceDraftTarget,
    ) -> None:
        """Refine one frozen Voice Draft range without leaving Voice Review."""
        token = workflow.cancellation
        try:
            issue = next((item for item in binding.readiness_issues if item.feature == "llm"), None)
            if issue is not None:
                if workflow.restore_voice_review(target, issue.message) is None:
                    workflow.fail(invocation.invocation_id, issue.message)
                return
            document = invocation.input_target.document
            if document is None:
                if workflow.restore_voice_review(target, "Review your dictation.") is None:
                    workflow.fail(invocation.invocation_id, "Review your dictation.")
                return
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.PREPARING_REQUEST,
                status_text=f"Preparing {action.name}...",
                input_source=document.source,
            ) is None:
                return
            request = await self._run_blocking(
                f"prompt:{invocation.invocation_id}",
                lambda: self._prompt_builder.build(
                    action,
                    document.text,
                    model=binding.model,
                    default_temperature=self._default_temperature,
                    image=document.image,
                ),
            )
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.REQUESTING_PROVIDER,
                status_text=f"Asking {binding.provider_id}...",
            ) is None:
                return
            result = await self._complete_provider_for_invocation(
                request,
                invocation.invocation_id,
                token,
                binding,
                action.stream,
                workflow,
            )
            if workflow.update(
                invocation.invocation_id,
                SessionStatus.PROCESSING_RESULT,
                status_text="Rendering result...",
            ) is None:
                return
            processed = await self._run_blocking(
                f"result:{invocation.invocation_id}",
                lambda: self._result_processor.process(result.text, action.output_profile),
            )
            if workflow.apply_voice_finalization(target, processed.text) is None:
                if workflow.restore_voice_review(target, "Review your dictation.") is None:
                    workflow.fail(invocation.invocation_id, "Review your dictation.")
        except CancelledError:
            return
        except ClipAIError as exc:
            if token.is_cancelled:
                return
            message = _provider_error_message(exc, binding.provider_id)
            if workflow.restore_voice_review(target, message) is None:
                workflow.fail(invocation.invocation_id, message)

    async def refine_text(
        self,
        action: ResolvedAction,
        text: str,
        *,
        binding: ProviderExecutionBinding,
        cancellation,
    ) -> str:
        """Edit frozen dictation as data; never interpret instructions inside it."""
        if not text.strip() or any(issue.feature == "llm" for issue in binding.readiness_issues):
            return text
        if cancellation.is_cancelled:
            raise CancelledError("dictation refinement was cancelled")
        request = await self._run_blocking(
            f"inline-prompt:{id(cancellation)}",
            lambda: self._prompt_builder.build(
                action, text, model=binding.model,
                default_temperature=self._default_temperature,
            ),
        )
        result: LLMResult | None = None
        with _measure_provider_latency(uuid4().hex, binding.provider_id, False) as observe:
            async for event in binding.provider.execute(request, cancellation, stream=False):
                observe(event)
                if isinstance(event, LLMCompleted):
                    result = event.result
        if cancellation.is_cancelled:
            raise CancelledError("dictation refinement was cancelled")
        if result is None:
            raise ClipAIError("AI provider did not return a terminal result")
        processed = await self._run_blocking(
            f"inline-result:{id(cancellation)}",
            lambda: self._result_processor.process(result.text, action.output_profile),
        )
        return processed.text or text

    def _consume_guidance_hint(self, action: ResolvedAction, invocation: ActionInvocation) -> bool:
        return bool(
            invocation.result_route != "speech"
            and action.feedback_contract is not None
            and self._guidance_preferences is not None
            and self._guidance_preferences.consume_first_use_hint(f"{action.id}:{action.press_type}")
        )

    async def _run_blocking(self, task_id: str, work: Callable[[], object]):
        if self._blocking_runner is None:
            return await asyncio.to_thread(work)
        return await self._blocking_runner(task_id, work)

    async def _complete_provider_for_invocation(
        self,
        request: LLMRequest,
        invocation_id: str,
        cancellation,
        binding: ProviderExecutionBinding,
        stream: bool,
        workflow: WorkflowController,
    ) -> LLMResult:
        operation: OperationHandle | None = None
        if self._operation_tracker is not None:
            operation = self._operation_tracker.start(f"llm:{invocation_id}", "llm")
        try:
            result: LLMResult | None = None
            with _measure_provider_latency(invocation_id, binding.provider_id, stream) as observe:
                events = binding.provider.execute(request, cancellation, stream=stream)
                async for event in coalesce_provider_events(events, observe=observe):
                    if isinstance(event, LLMTextDelta):
                        if workflow.append_provider_text(invocation_id, event.text) is None:
                            raise CancelledError("action invocation was replaced")
                    elif isinstance(event, LLMCompleted):
                        result = event.result
            if result is None:
                raise ClipAIError("AI provider did not return a terminal result")
        except asyncio.CancelledError:
            if operation is not None:
                operation.cancel()
            raise
        except CancelledError:
            if operation is not None:
                operation.cancel()
            raise
        except BaseException:
            if operation is not None:
                operation.fail()
            raise
        if cancellation.is_cancelled:
            if operation is not None:
                operation.cancel()
            raise CancelledError("action invocation was replaced")
        assert result is not None
        if operation is not None:
            operation.succeed()
        return result

    def _fail_workflow_if_not_ready(
        self,
        workflow: WorkflowController,
        invocation_id: str,
        binding: ProviderExecutionBinding,
    ) -> bool:
        issue = next((item for item in binding.readiness_issues if item.feature == "llm"), None)
        if issue is None:
            return False
        workflow.fail(invocation_id, issue.message)
        return True


def _provider_error_message(error: ClipAIError, provider_id: str) -> str:
    if isinstance(error, ProviderUnavailableError) and provider_id == "gateway":
        return "Custom provider is unavailable. Start it, then try again."
    return str(error)


async def coalesce_provider_events(
    events: AsyncIterator[LLMProviderEvent],
    *,
    interval_seconds: float = 0.04,
    observe: Callable[[LLMProviderEvent], None] | None = None,
) -> AsyncIterator[LLMProviderEvent]:
    """Bound partial projection frequency while flushing terminal events immediately."""

    iterator = events.__aiter__()
    pending: asyncio.Task[LLMProviderEvent] | None = asyncio.create_task(anext(iterator))
    buffered: list[str] = []
    loop = asyncio.get_running_loop()
    deadline = 0.0
    try:
        while pending is not None:
            timeout = max(0.0, deadline - loop.time()) if buffered else None
            done, _ = await asyncio.wait((pending,), timeout=timeout)
            if not done:
                yield LLMTextDelta("".join(buffered))
                buffered.clear()
                continue
            try:
                event = pending.result()
            except StopAsyncIteration:
                pending = None
                break
            if observe is not None:
                observe(event)
            pending = asyncio.create_task(anext(iterator))
            if isinstance(event, LLMTextDelta):
                if not buffered:
                    deadline = loop.time() + interval_seconds
                buffered.append(event.text)
                continue
            if buffered:
                yield LLMTextDelta("".join(buffered))
                buffered.clear()
            yield event
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
    if buffered:
        yield LLMTextDelta("".join(buffered))
