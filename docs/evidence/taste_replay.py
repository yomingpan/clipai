"""Run from a ClipAI checkout with the project interpreter. No network or OS clipboard."""
import asyncio
import hashlib
import sys
from dataclasses import fields, replace
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path.cwd()))
from ClipAI.app.config_loader import load_config_bundle
from ClipAI.app.runtime_outputs import _selected_or_result
from ClipAI.core.models import ActionInvocation, InputTarget, SelectionCaptureOutcome, SpeechSpeedState
from ClipAI.core.popup_presentation import _project_audio
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.providers.fake import FakeProvider
from ClipAI.services.execute_action import ActionExecutor
from ClipAI.services.follow_up_continuation import FollowUpContinuation
from ClipAI.services.input_resolver import InputResolver
from ClipAI.services.output_actions import OutputActions
from ClipAI.services.prompt_builder import PromptBuilder
from ClipAI.services.provider_binding import ProviderExecutionBinding
from ClipAI.services.result_processor import ResultProcessor
from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector
from ClipAI.services.workflow_controller import WorkflowController

WORD = "appetizer"
CLAIM = "導入工具後，交付時間縮短 20%。同期團隊增加兩人。"
DRAFT = "I might finish by Friday if the data arrives tomorrow."
CARD = "appetizer\n**開胃菜**\nWe shared an appetizer.\n記憶：想到 appetite。"
REWRITE = f"## Full Rewrite\n\n{DRAFT}\n\n## Key Improvements\n\n原句自然，保留條件。\n\n## Useful Patterns\n\n- might finish by Friday"
CASES = [
    ("english_companion", "short", WORD, CARD),
    ("article_structure", "short", CLAIM, "交付時間縮短，原因未定。\n\n原文定位：同期團隊增加兩人。"),
    ("check_claim_evidence", "short", CLAIM, "同期增員，無法單獨歸因。\n\n" + CLAIM),
    ("reflective_question", "short", CLAIM, "如何區分增員與工具的影響？"),
    ("english_companion", "long", DRAFT, REWRITE),
]


async def replay(bundle, key, press, source, response, cancel=False, muted=False):
    action = bundle.actions.resolve(key, press)
    clipboard = Mock()
    clipboard.read_text.return_value = "dessert"
    clipboard.read_image.return_value = None
    selection = Mock()
    selection.capture.return_value = SelectionCaptureOutcome(source, "selected")
    speech, requests = [], []
    workflow = WorkflowController(
        SessionSnapshot("w", 0, SessionStatus.CREATED, key, action.name, "fixture"), Mock()
    )

    class ReplayProvider(FakeProvider):
        async def execute(self, request, cancellation, *, stream):
            requests.append(request)
            if cancel:
                workflow.cancel()
            async for event in super().execute(request, cancellation, stream=stream):
                yield event

    executor = ActionExecutor(
        input_resolver=InputResolver(clipboard, selection),
        prompt_builder=PromptBuilder(bundle.app.system_prompt, bundle.output_profiles),
        result_processor=ResultProcessor(bundle.output_profiles), default_temperature=0.2,
        available_actions=("copy", "follow_up", "speaker"),
        result_speech_sink=speech.append,
    )
    invocation = ActionInvocation("i", key, press, InputTarget("external_text"),
                                  result_route=action.output_mode, workflow_id="w")
    if action.output_mode == "popup_and_speech" and HAS_PAUSE:
        coordinator = SpeechCoordinator(
            clipboard=clipboard, selection_reader=selection, speech=Mock(),
            voice_selector=SpeechVoiceSelector("en-test"),
        )
        coordinator.set_automatic_speech_paused(muted)
        invocation = replace(invocation, automatic_speech_generation=coordinator.automatic_speech_generation)
    workflow.begin_invocation(invocation, action)
    await executor.execute_invocation(action, invocation, workflow,
        binding=ProviderExecutionBinding(ReplayProvider(response), "fake", "fixture"))
    snap = workflow.snapshot
    assert len(requests) == 1 and source in requests[0].messages[-1].content
    assert "dessert" not in requests[0].messages[-1].content
    clipboard.write_text.assert_not_called()
    if cancel:
        assert not snap.steps and not speech and snap.status == SessionStatus.CANCELLED
        return
    assert snap.status == SessionStatus.COMPLETED and snap.steps[0].input_text == source
    assert len(speech) == int(action.output_mode == "popup_and_speech" and not muted)
    if source == WORD:
        audio = _project_audio(snap, "i", SpeechSpeedState("normal"))
        assert audio and audio.segments == (WORD, "We shared an appetizer.")
        if hasattr(audio, "practice_sentence"):
            assert audio.practice_sentence == "We shared an ____."
            print("masked_example", audio.practice_sentence)
    if key == "article_structure":
        located = "L1 · 同期團隊增加兩人。" in snap.content
        assert located == (action.output_profile == "source_reading")
        print("literal_location", located, "stream", action.stream)
    if source == DRAFT:
        assert DRAFT in snap.content
        for selected in (None, DRAFT):
            text = _selected_or_result(selected, workflow)
            OutputActions(clipboard=clipboard).copy(text)
            clipboard.write_text.assert_called_with(snap.content if selected is None else DRAFT)
        print("whole_copy_is_draft_only", _selected_or_result(None, workflow) == DRAFT)
        if hasattr(snap.presentation, "rewrite_text"):
            assert snap.presentation.rewrite_text == DRAFT
            OutputActions(clipboard=clipboard).copy(_selected_or_result(snap.presentation.rewrite_text, workflow))
            clipboard.write_text.assert_called_with(DRAFT)
            print("dedicated_copy", True)
    if key in ("article_structure", "reflective_question"):
        selection.capture.return_value = SelectionCaptureOutcome("unrelated", "selected")
        question = "目前沒有這組資料。還能判斷什麼？"
        follow = FollowUpContinuation.for_action(action, question, history=snap.steps)
        next_invocation = ActionInvocation("ii", key, press, InputTarget("workflow_result"),
                                           workflow_id="w", parent_step_id="i")
        workflow.begin_invocation(next_invocation, action)
        await executor.execute_follow_up_invocation(follow, next_invocation, workflow,
            binding=ProviderExecutionBinding(ReplayProvider(response), "fake", "fixture"))
        assert workflow.snapshot.status == SessionStatus.COMPLETED
        assert len(requests) == 2 and requests[-1].messages[-1].content == question
        assert CLAIM in requests[-1].messages[1].content and selection.capture.call_count == 1
        if action.output_profile == "source_reading":
            assert "L1 · 同期團隊增加兩人。" in workflow.snapshot.content
    digest = hashlib.sha256(repr(requests[0].messages).encode()).hexdigest()[:10]
    print(key, press, digest, "muted", muted, "speech_intents", len(speech))


async def main():
    bundle = load_config_bundle()
    for case in CASES:
        await replay(bundle, *case)
        await replay(bundle, *case, cancel=True)
    print("PASS", len(CASES), "completed +", len(CASES), "cancelled + 2 follow-ups")
    if HAS_PAUSE:
        await replay(bundle, *CASES[0], muted=True)
        print("PASS muted lookup with intact card")


HAS_PAUSE = any(field.name == "automatic_speech_generation" for field in fields(ActionInvocation))


if __name__ == "__main__":
    asyncio.run(main())
