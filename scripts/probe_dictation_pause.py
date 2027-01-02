"""Run with python -m scripts.probe_dictation_pause. No microphone or paste."""
from ClipAI.core.models import PasteTarget
from ClipAI.core.voice import (
    VoiceCaptureId, VoiceEngineEnded, VoiceEngineFinalSegment, VoiceEngineListening,
    VoiceEngineSetupReady, VoiceInlineTarget, VoiceSetupId,
    VoiceEngineFailed, VoiceTransportFailure,
)
from ClipAI.services.voice_input import StartVoiceCapture, VoiceInputController


def probe(count):
    c = VoiceInputController()
    setup, cid = VoiceSetupId("setup"), VoiceCaptureId("probe")
    c.request_setup(setup)
    c.observe_engine(VoiceEngineSetupReady(setup))
    c.complete_enable_save(setup)
    c.request_capture(cid, VoiceInlineTarget("probe", PasteTarget("hwnd:1", 1, "test", "", 1)))
    emit = c.observe_engine
    emit(VoiceEngineListening(cid))
    for i in range(count):
        emit(VoiceEngineFinalSegment(cid, i, f"Sentence {i+1}. "))
    print(count, "after pause", c.note_silence_timeout(cid).inline_view.phase)
    for _ in range(101):  # The first round contains speech, then 100 silent rounds.
        result = emit(VoiceEngineEnded(cid))
        assert result.effects == (StartVoiceCapture(cid, "zh-TW", count),)
        emit(VoiceEngineListening(cid))
    retry = emit(VoiceEngineFailed(cid, VoiceTransportFailure.NETWORK))
    assert retry.effects == (StartVoiceCapture(cid, "zh-TW", count),)
    emit(VoiceEngineListening(cid))
    resumed = emit(VoiceEngineFinalSegment(cid, count, "More."))
    assert not resumed.ignored
    c.request_stop(cid)
    view = emit(VoiceEngineEnded(cid)).inline_view
    assert view.phase == "awaiting" and view.text.endswith("More.")
    assert view.text.count("Sentence") == count
    print("  100 silent rounds, network reconnect, resumed, manual stop:", view.text)


if __name__ == "__main__":
    for n in (0, 1, 4, 8):
        probe(n)
