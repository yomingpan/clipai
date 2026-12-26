from __future__ import annotations

from ClipAI.core.models import PasteOutcome, PasteTarget
from ClipAI.core.models import ShortcutPressId
from ClipAI.core.voice import (
    VoiceCaptureId,
    VoiceCapabilityPhase,
    VoiceDisableId,
    VoiceLanguageChangeId,
    VoiceDraftTarget,
    VoiceEngineAudioLevel,
    VoiceEngineEnded,
    VoiceEngineFinalSegment,
    VoiceEngineFailed,
    VoiceEngineInterim,
    VoiceEngineListening,
    VoiceEngineSetupReady,
    VoiceFollowUpTarget,
    VoiceLanguage,
    VoiceInlineTarget,
    VoiceSetupId,
    VoiceTransportFailure,
)
from ClipAI.services.voice_input import (
    CancelVoiceCapture,
    FinalizeVoiceDraft,
    FinalizeVoiceFollowUp,
    PersistVoiceEnabled,
    PersistVoiceDisabled,
    PersistVoiceLanguage,
    PrepareVoiceSetup,
    RestoreVoiceReview,
    RestoreVoiceFollowUp,
    StartVoiceCapture,
    ShutdownVoiceEngine,
    StopVoiceCapture,
    VoiceInputController,
    PasteInlineDictation,
    DiscardInlineDictation,
    CancelInlinePaste,
    CancelInlineRefinement,
    CopyInlineText,
)


def test_inline_choice_preserves_text_and_blocks_another_capture_until_confirmed() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("inline-1")
    inline = VoiceInlineTarget("inline-workflow", target().paste_target)
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineListening(capture))
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))
    controller.request_stop(capture)

    settled = controller.observe_engine(VoiceEngineEnded(capture))

    assert settled.inline_view.phase == "awaiting"
    assert settled.inline_view.text == "hello"
    assert settled.inline_view.allow_refine
    assert controller.request_capture(VoiceCaptureId("inline-2"), inline).ignored
    refine_effect = controller.confirm_inline_settlement("inline-workflow", True).effects[0]
    assert isinstance(refine_effect, PasteInlineDictation)
    assert (refine_effect.text, refine_effect.target, refine_effect.refine, refine_effect.interaction_id) == (
        "hello", inline.paste_target, True, "inline-workflow"
    )
    assert controller.request_capture(VoiceCaptureId("inline-2"), inline).ignored
    assert controller.complete_inline_refinement("other", refine_effect.operation_id, "late").ignored
    failed = controller.complete_inline_refinement("inline-workflow", refine_effect.operation_id, error=True)
    assert failed.inline_view.phase == "awaiting"
    assert failed.inline_view.text == "hello"
    assert not failed.inline_view.allow_refine
    assert failed.inline_view.message == "Dictation could not be refined. Choose raw paste or discard."
    assert controller.confirm_inline_settlement("inline-workflow", True).ignored
    assert controller.request_capture(VoiceCaptureId("inline-2"), inline).ignored
    raw_effect = controller.confirm_inline_settlement("inline-workflow", False).effects[0]
    assert isinstance(raw_effect, PasteInlineDictation)
    assert (raw_effect.text, raw_effect.target, raw_effect.refine, raw_effect.interaction_id) == (
        "hello", inline.paste_target, False, "inline-workflow"
    )
    operation_id = controller.inline_paste_operation_id("inline-workflow")
    assert operation_id
    assert controller.request_capture(VoiceCaptureId("inline-2"), inline).ignored
    assert controller.complete_inline_paste("other", operation_id, PasteOutcome("failed", "not_dispatched", "not_required")).ignored
    assert controller.complete_inline_paste("inline-workflow", "wrong-op", PasteOutcome("failed", "not_dispatched", "not_required")).ignored
    outcome = PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "restored")
    terminal = controller.complete_inline_paste("inline-workflow", operation_id, outcome)
    assert terminal.inline_view.phase == "settled"
    assert terminal.inline_view.paste_outcome == outcome
    assert terminal.inline_view.text == "hello"
    assert controller.complete_inline_paste("inline-workflow", operation_id, outcome).ignored
    assert controller.dismiss_inline_terminal("other").ignored
    closed = controller.dismiss_inline_terminal("inline-workflow")
    assert closed.inline_view.phase == "closed"
    assert closed.inline_view.interaction_id == "inline-workflow"
    assert closed.effects == ()
    newer = VoiceInlineTarget("new-interaction", inline.paste_target)
    assert not controller.request_capture(VoiceCaptureId("inline-2"), newer).ignored
    stale = controller.dismiss_inline_terminal("inline-workflow")
    assert stale.ignored
    assert stale.inline_view is None
    assert controller.inline_view.interaction_id == "new-interaction"


def test_inline_refinement_timeout_names_timeout_and_keeps_original_text() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("inline-timeout")
    inline = VoiceInlineTarget("inline-timeout", target().paste_target, mode="minimal")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineListening(capture))
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "original words"))
    controller.request_stop(capture, inline_delivery=True)
    refine = controller.observe_engine(VoiceEngineEnded(capture)).effects[0]

    transition = controller.complete_inline_refinement(
        "inline-timeout", refine.operation_id, error=True, failure_reason="timed_out"
    )

    assert transition.inline_view.phase == "awaiting"
    assert transition.inline_view.text == "original words"
    assert not transition.inline_view.allow_refine
    assert transition.inline_view.message == (
        "Dictation refinement timed out. Original text is preserved. Choose raw paste, copy, or discard."
    )
    assert transition.effects == ()


def test_old_view_confirm_and_cancel_cannot_affect_a_new_inline_interaction() -> None:
    controller = ready_controller()
    first_capture = VoiceCaptureId("first-capture")
    controller.request_capture(first_capture, VoiceInlineTarget("old-interaction", target().paste_target))
    assert not controller.cancel_inline("old-interaction").ignored
    controller.observe_engine(VoiceEngineEnded(first_capture))

    second_capture = VoiceCaptureId("second-capture")
    second_target = VoiceInlineTarget("new-interaction", target().paste_target)
    controller.request_capture(second_capture, second_target)
    controller.observe_engine(VoiceEngineFinalSegment(second_capture, 0, "new text"))
    controller.request_stop(second_capture)
    controller.observe_engine(VoiceEngineEnded(second_capture))

    assert controller.confirm_inline_settlement("old-interaction").ignored
    assert controller.cancel_inline("old-interaction").ignored
    assert controller.inline_interaction_id() == "new-interaction"
    assert controller.confirm_inline_settlement("new-interaction").effects[0].text == "new text"


def test_refined_paste_failure_recovers_the_actual_delivery_text() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-refined")
    inline = VoiceInlineTarget("inline-refined", target().paste_target)
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "original"))
    controller.request_stop(capture)
    controller.observe_engine(VoiceEngineEnded(capture))
    refine = controller.confirm_inline_settlement("inline-refined", True).effects[0]
    paste = controller.complete_inline_refinement("inline-refined", refine.operation_id, "refined").effects[0]
    assert paste.text == "refined"
    outcome = PasteOutcome("failed", "not_dispatched", "not_required")
    recovered = controller.complete_inline_paste("inline-refined", paste.operation_id, outcome)
    assert recovered.inline_view.phase == "recovery"
    assert recovered.inline_view.paste_outcome == outcome
    assert recovered.inline_view.text == "refined"
    copy, = controller.request_inline_copy("inline-refined").effects
    assert copy.text == "refined"


def test_inline_escape_waits_for_matching_paste_terminal_and_never_claims_undo_after_dispatch() -> None:
    controller = ready_controller()
    inline = VoiceInlineTarget("inline-1", target().paste_target)
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))
    controller.request_stop(capture)
    controller.observe_engine(VoiceEngineEnded(capture))
    controller.confirm_inline_settlement("inline-1")
    operation_id = controller.inline_paste_operation_id("inline-1")
    assert operation_id is not None

    assert controller.cancel_inline().effects == (CancelInlinePaste(operation_id, "inline-1"),)
    assert controller.request_capture(VoiceCaptureId("capture-2"), inline).ignored
    dispatched = PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "restored")
    settled = controller.complete_inline_paste("inline-1", operation_id, dispatched)
    assert settled.inline_view.phase == "settled"
    assert settled.inline_view.paste_outcome == dispatched
    assert settled.inline_view.text == "hello"
    assert "Check the original text field" in settled.projection.message


def test_inline_refinement_discard_waits_for_provider_cancellation_admission() -> None:
    controller = ready_controller()
    inline = VoiceInlineTarget("inline-1", target().paste_target)
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))
    controller.request_stop(capture)
    controller.observe_engine(VoiceEngineEnded(capture))
    refinement = controller.confirm_inline_settlement("inline-1", True).effects[0]
    assert isinstance(refinement, PasteInlineDictation)

    assert controller.cancel_inline().effects == (
        CancelInlineRefinement("inline-1", refinement.operation_id),
    )
    assert controller.request_capture(VoiceCaptureId("capture-2"), inline).ignored
    assert controller.accept_inline_refinement_cancellation("other", refinement.operation_id, True).ignored
    assert controller.accept_inline_refinement_cancellation("inline-1", "stale", True).ignored
    assert controller.accept_inline_refinement_cancellation("inline-1", refinement.operation_id, True).effects == (
        DiscardInlineDictation("inline-1"),
    )
    assert controller.complete_inline_refinement("inline-1", refinement.operation_id, "late").ignored
    assert not controller.request_capture(VoiceCaptureId("capture-2"), inline).ignored


def test_refine_cancel_timeout_preserves_text_and_blocks_new_paste_until_settlement() -> None:
    controller = ready_controller()
    inline = VoiceInlineTarget("inline-1", target().paste_target)
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "complete original"))
    controller.request_stop(capture)
    controller.observe_engine(VoiceEngineEnded(capture))
    operation_id = controller.confirm_inline_settlement("inline-1", True).effects[0].operation_id
    controller.cancel_inline()
    controller.accept_inline_refinement_cancellation("inline-1", operation_id, False)

    assert controller.note_inline_refinement_cancel_timeout("other", operation_id).ignored
    unconfirmed = controller.note_inline_refinement_cancel_timeout("inline-1", operation_id)
    assert unconfirmed.inline_view.phase == "cancel_unconfirmed"
    assert unconfirmed.inline_view.text == "complete original"
    assert unconfirmed.effects == ()
    assert controller.request_capture(VoiceCaptureId("capture-2"), inline).ignored
    assert controller.confirm_inline_settlement("inline-1", False).ignored
    copy, = controller.request_inline_copy("inline-1").effects
    assert copy.text == "complete original"
    assert controller.cancel_inline().effects == (CancelInlineRefinement("inline-1", operation_id),)
    assert controller.complete_inline_refinement("inline-1", operation_id, "late refined").effects == (
        DiscardInlineDictation("inline-1"),
    )
    assert controller.note_inline_refinement_cancel_timeout("inline-1", operation_id).ignored


def test_inline_without_target_preserves_complete_text_for_explicit_recovery() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("inline-1")
    controller.request_capture(capture, VoiceInlineTarget("inline-workflow", None))
    controller.request_stop(capture)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))

    settled = controller.observe_engine(VoiceEngineEnded(capture))
    assert settled.inline_view.phase == "recovery"
    assert settled.inline_view.text == "hello"
    assert settled.inline_view.message == "No paste target is available. Copy the text and paste it manually."
    assert controller.request_capture(VoiceCaptureId("inline-2"), VoiceInlineTarget("inline-2", None)).ignored
    assert controller.confirm_inline_settlement("inline-workflow").ignored
    copying = controller.request_inline_copy("inline-workflow")
    assert copying.inline_view.copy_state == "pending"
    copy, = copying.effects
    assert isinstance(copy, CopyInlineText)
    assert copy.text == "hello"
    assert controller.request_inline_copy("inline-workflow").ignored
    assert controller.complete_inline_copy("other", copy.operation_id).ignored
    copied = controller.complete_inline_copy("inline-workflow", copy.operation_id)
    assert copied.inline_view.copy_state == "succeeded"
    assert copied.effects == ()


def test_minimal_inline_stop_gesture_decides_raw_or_refine_without_a_choice() -> None:
    for refine in (False, True):
        controller = ready_controller()
        capture = VoiceCaptureId(f"minimal-{refine}")
        inline = VoiceInlineTarget(str(capture), target().paste_target, "minimal")
        controller.request_capture(capture, inline)
        controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))
        controller.request_stop(capture, inline_delivery=refine)

        settled = controller.observe_engine(VoiceEngineEnded(capture))

        assert len(settled.effects) == 1
        effect = settled.effects[0]
        assert isinstance(effect, PasteInlineDictation)
        assert effect.refine is refine
        assert effect.text == "hello"
        assert effect.target == inline.paste_target
        assert controller.request_capture(VoiceCaptureId("next"), inline).ignored


def test_minimal_inline_timeout_does_not_infer_a_delivery_intent() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("minimal-timeout")
    inline = VoiceInlineTarget(str(capture), target().paste_target, "minimal")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))
    controller.request_stop(capture)

    settled = controller.observe_engine(VoiceEngineEnded(capture))
    assert settled.inline_view.phase == "awaiting"
    assert settled.inline_view.text == "hello"
    assert settled.effects == ()


def test_empty_voice_draft_restores_review_instead_of_finalizing_empty_text() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-empty")
    controller.request_capture(capture, target())
    controller.request_stop(capture)

    settled = controller.observe_engine(VoiceEngineEnded(capture))

    assert isinstance(settled.effects[0], RestoreVoiceReview)


def test_no_progress_self_end_is_bounded_and_audio_resets_restart_count() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("restart-1")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineListening(capture))
    for _ in range(2):
        assert controller.observe_engine(VoiceEngineEnded(capture)).effects == (
            StartVoiceCapture(capture, "zh-TW", 0),
        )
        controller.observe_engine(VoiceEngineListening(capture))
    controller.observe_engine(VoiceEngineAudioLevel(capture, 0.1))
    controller.observe_engine(VoiceEngineEnded(capture))
    controller.observe_engine(VoiceEngineListening(capture))
    for _ in range(2):
        assert isinstance(controller.observe_engine(VoiceEngineEnded(capture)).effects[0], StartVoiceCapture)
        controller.observe_engine(VoiceEngineListening(capture))
    settled = controller.observe_engine(VoiceEngineEnded(capture))
    assert isinstance(settled.effects[0], RestoreVoiceReview)
    assert settled.projection.capture_id is None


def test_stop_watchdog_settles_as_retryable_timeout_without_ended() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("stalled-1")
    controller.request_capture(capture, target())
    controller.request_stop(capture)

    settled = controller.force_settle_pending_stop(capture)

    assert isinstance(settled.effects[0], RestoreVoiceReview)
    assert "timed out" in settled.effects[0].message
    assert controller.force_settle_pending_stop(capture).ignored


def test_cancel_watchdog_discards_text_without_engine_acknowledgement() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("cancel-stalled")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "must not insert"))
    controller.request_cancel(capture)

    settled = controller.force_settle_pending_stop(capture)

    assert isinstance(settled.effects[0], RestoreVoiceReview)
    assert settled.projection.capture_id is None


def test_inline_capture_cancel_distinguishes_engine_acknowledgement_from_timeout() -> None:
    for timed_out in (False, True):
        controller = ready_controller()
        capture = VoiceCaptureId(f"inline-cancel-{timed_out}")
        inline = VoiceInlineTarget("interaction-cancel", target().paste_target)
        controller.request_capture(capture, inline)
        controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "discard me"))
        controller.request_cancel(capture)

        settled = (
            controller.force_settle_pending_stop(capture)
            if timed_out else controller.observe_engine(VoiceEngineEnded(capture))
        )

        assert settled.effects == (
            DiscardInlineDictation(
                "interaction-cancel",
                "Voice Input cancellation timed out." if timed_out else "",
                capture_notice="cancel_timeout" if timed_out else None,
            ),
        )
        assert settled.projection.capture_id is None
        assert controller.force_settle_pending_stop(capture).ignored


def target() -> VoiceDraftTarget:
    return VoiceDraftTarget(
        "workflow-1",
        3,
        PasteTarget("hwnd:1", 1, "Editor", "private title", 1),
        2,
        2,
    )


def ready_controller() -> VoiceInputController:
    controller = VoiceInputController()
    setup = VoiceSetupId("setup-1")
    assert controller.request_setup(setup).effects == (PrepareVoiceSetup(setup, "zh-TW"),)
    controller.observe_engine(VoiceEngineSetupReady(setup))
    controller.complete_enable_save(setup)
    return controller


def test_setup_is_identity_scoped_and_ready_only_after_its_terminal_event() -> None:
    controller = VoiceInputController()
    setup = VoiceSetupId("setup-1")

    transition = controller.request_setup(setup)

    assert transition.effects == (PrepareVoiceSetup(setup, "zh-TW"),)
    assert controller.observe_engine(VoiceEngineSetupReady(VoiceSetupId("old"))).ignored is True
    assert controller.projection.capability is VoiceCapabilityPhase.REQUESTING_PERMISSION
    saving = controller.observe_engine(VoiceEngineSetupReady(setup))
    assert saving.projection.capability is VoiceCapabilityPhase.REQUESTING_PERMISSION
    assert saving.effects == (PersistVoiceEnabled(setup),)
    assert controller.complete_enable_save(setup).projection.capability is VoiceCapabilityPhase.READY


def test_setup_preference_save_failure_leaves_voice_input_retriable() -> None:
    controller = VoiceInputController()
    setup = VoiceSetupId("setup-1")
    controller.request_setup(setup)
    controller.observe_engine(VoiceEngineSetupReady(setup))

    transition = controller.complete_enable_save(setup, "disk unavailable")

    assert transition.projection.capability is VoiceCapabilityPhase.SETUP_REQUIRED


def test_capture_admission_is_single_flight_and_listening_waits_for_engine_ack() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")

    starting = controller.request_capture(capture, target())

    assert starting.effects == (StartVoiceCapture(capture, "zh-TW"),)
    assert controller.request_capture(VoiceCaptureId("capture-2"), target()).ignored is True
    assert controller.observe_engine(VoiceEngineListening(capture)).projection.capture_phase.value == "listening"


def test_audio_level_projects_real_signal_and_clears_a_silence_hint() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineListening(capture))

    silent = controller.note_silence_timeout(capture)
    heard = controller.observe_engine(VoiceEngineAudioLevel(capture, 0.35))

    assert silent.projection.silence_detected is True
    assert silent.projection.message == "No sound detected."
    assert heard.projection.audio_level == 0.35
    assert heard.projection.silence_detected is False
    assert heard.projection.message == "Listening…"


def test_controller_projects_authoritative_ptt_countdown_for_the_matching_press() -> None:
    controller = ready_controller()
    press_id = ShortcutPressId(7)
    controller.request_capture_for_press(press_id, target())

    initial = controller.note_capture_countdown(press_id, 120)
    warning = controller.note_capture_countdown(press_id, 30)
    urgent = controller.note_capture_countdown(press_id, 10)

    assert initial.projection.remaining_seconds == 120
    assert warning.projection.message == "Listening… · 30 seconds remaining; this section will be saved automatically."
    assert urgent.projection.message == "Listening… · 10 seconds remaining; this section will be saved automatically."
    assert controller.note_capture_countdown(ShortcutPressId(8), 8).ignored is True


def test_audio_events_keep_the_countdown_appended_to_the_stable_listening_status() -> None:
    controller = ready_controller()
    press_id = ShortcutPressId(7)
    capture = VoiceCaptureId("voice-press-7")
    controller.request_capture_for_press(press_id, target())
    controller.observe_engine(VoiceEngineListening(capture))
    controller.note_capture_countdown(press_id, 30)

    heard = controller.observe_engine(VoiceEngineAudioLevel(capture, 0.35))
    ticked = controller.note_capture_countdown(press_id, 29)

    expected = "Listening… · 29 seconds remaining; this section will be saved automatically."
    assert heard.projection.message == "Listening… · 30 seconds remaining; this section will be saved automatically."
    assert ticked.projection.message == expected


def test_silence_timeout_is_ignored_after_real_signal() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineAudioLevel(capture, 0.1))

    assert controller.note_silence_timeout(capture).ignored is True


def test_capture_permission_failure_requires_explicit_setup_repair() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())

    transition = controller.observe_engine(VoiceEngineFailed(
        capture,
        VoiceTransportFailure.PERMISSION_DENIED,
    ))

    assert transition.projection.capability is VoiceCapabilityPhase.PERMISSION_BLOCKED
    assert transition.projection.capture_id is None
    assert isinstance(transition.effects[0], RestoreVoiceReview)


def test_missing_microphone_returns_a_retriable_review_with_a_remedy() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())

    transition = controller.observe_engine(VoiceEngineFailed(
        capture,
        VoiceTransportFailure.UNAVAILABLE,
        "No microphone was detected. Connect one and try again.",
    ))

    assert transition.projection.capability is VoiceCapabilityPhase.READY
    assert transition.effects == (
        RestoreVoiceReview(target(), "No microphone was detected. Connect one and try again."),
    )


def test_inline_network_retries_preserve_sequence_and_stop_on_persistent_failure():
    c = ready_controller()
    cid = VoiceCaptureId("network")
    c.request_capture(cid, VoiceInlineTarget("inline", target().paste_target))
    failure = VoiceEngineFailed(cid, VoiceTransportFailure.NETWORK)
    for sequence in range(2):
        c.observe_engine(VoiceEngineListening(cid))
        c.observe_engine(VoiceEngineFinalSegment(cid, sequence, f"part{sequence}"))
        for _ in range(2):
            assert c.observe_engine(failure).effects == (StartVoiceCapture(cid, "zh-TW", sequence + 1),)
            c.observe_engine(VoiceEngineListening(cid))
    result = c.observe_engine(failure)
    assert result.effects == ()
    assert result.inline_view.text == "part0 part1"
    assert result.inline_view.capture_notice == VoiceTransportFailure.NETWORK


def test_inline_network_error_after_stop_does_not_reopen_microphone():
    c = ready_controller()
    cid = VoiceCaptureId("network")
    c.request_capture(cid, VoiceInlineTarget("inline", target().paste_target))
    c.observe_engine(VoiceEngineListening(cid))
    c.request_stop(cid)
    result = c.observe_engine(VoiceEngineFailed(cid, VoiceTransportFailure.NETWORK))
    assert c.active_inline_capture_id() is None
    assert not any(isinstance(effect, StartVoiceCapture) for effect in result.effects)


def test_inline_network_failure_reports_recovery_without_paste() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-network")
    inline = VoiceInlineTarget("inline-network", target().paste_target)
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineListening(capture))

    transition = controller.observe_engine(VoiceEngineFailed(
        capture, VoiceTransportFailure.UNAVAILABLE,
        "Speech recognition could not reach its service. Check your connection and try again.",
    ))

    assert transition.effects == (
        DiscardInlineDictation(
            "inline-network",
            "Speech recognition could not reach its service. Check your connection and try again.",
            capture_notice=VoiceTransportFailure.UNAVAILABLE,
        ),
    )
    assert not any(isinstance(effect, PasteInlineDictation) for effect in transition.effects)


def test_inline_network_failure_with_partial_text_explains_recovery_without_paste() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-network-partial")
    inline = VoiceInlineTarget("inline-network-partial", target().paste_target, mode="minimal")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineListening(capture))
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "keep this"))

    transition = controller.observe_engine(VoiceEngineFailed(
        capture, VoiceTransportFailure.UNAVAILABLE,
        "Speech recognition could not reach its service. Check your connection and try again.",
    ))

    assert transition.inline_view.phase == "awaiting"
    assert transition.inline_view.text == "keep this"
    assert transition.inline_view.message == (
        "Speech recognition could not reach its service. Check your connection and try again. Recognized content was preserved."
    )
    assert transition.effects == ()


def test_inline_network_failure_without_target_keeps_both_recovery_reasons() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-network-no-target")
    inline = VoiceInlineTarget("inline-network-no-target", None, mode="minimal")
    controller.request_capture(capture, inline)
    controller.observe_engine(VoiceEngineListening(capture))
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "keep this"))

    transition = controller.observe_engine(VoiceEngineFailed(
        capture, VoiceTransportFailure.UNAVAILABLE,
        "Speech recognition could not reach its service. Check your connection and try again.",
    ))

    assert transition.inline_view.phase == "recovery"
    assert transition.inline_view.text == "keep this"
    assert transition.inline_view.message == (
        "Speech recognition could not reach its service. Check your connection and try again. "
        "Recognized content was preserved. No paste target is available. Copy the text and paste it manually."
    )


def test_transport_failure_preserves_contiguous_finalized_content() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    frozen_target = target()
    controller.request_capture(capture, frozen_target)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "keep this"))

    transition = controller.observe_engine(VoiceEngineFailed(
        capture,
        VoiceTransportFailure.PROCESS_CRASHED,
    ))

    assert transition.effects == (
        FinalizeVoiceDraft(
            capture,
            frozen_target,
            "keep this",
            "Voice Input stopped unexpectedly. Try again. Recognized content was preserved.",
        ),
    )


def test_release_is_a_monotonic_stop_gate_and_late_interim_is_ignored() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())

    stopped = controller.request_stop(capture)

    assert stopped.effects == (StopVoiceCapture(capture),)
    assert controller.request_stop(capture).ignored is True
    assert controller.observe_engine(VoiceEngineInterim(capture, "late")).ignored is True


def test_controller_owns_press_to_capture_mapping_and_rejects_stale_release() -> None:
    controller = ready_controller()
    press_id = ShortcutPressId(7)
    started = controller.request_capture_for_press(press_id, target())
    capture = VoiceCaptureId("voice-press-7")

    assert started.effects == (StartVoiceCapture(capture, "zh-TW"),)
    assert controller.request_release_for_press(ShortcutPressId(6)).ignored is True
    assert controller.request_release_for_press(press_id).effects == (StopVoiceCapture(capture),)


def test_safety_limit_gracefully_stops_only_the_capture_bound_to_its_press() -> None:
    controller = ready_controller()
    press_id = ShortcutPressId(7)
    capture = VoiceCaptureId("voice-press-7")
    controller.request_capture_for_press(press_id, target())

    transition = controller.expire_capture_watchdog(press_id)

    assert transition.effects == (StopVoiceCapture(capture),)
    assert "time limit" in transition.projection.message.lower()
    assert controller.expire_capture_watchdog(ShortcutPressId(8)).ignored is True

    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "keep this thought"))
    terminal = controller.observe_engine(VoiceEngineEnded(capture))

    assert terminal.effects == (
        FinalizeVoiceDraft(
            capture,
            target(),
            "keep this thought",
            "The 2-minute Voice Input limit was reached. This section was saved; release the shortcut and press it again to continue.",
        ),
    )


def test_workflow_close_cancels_only_its_active_capture() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())

    assert controller.cancel_capture_for_workflow("other").ignored is True
    assert controller.cancel_capture_for_workflow("workflow-1").effects == (CancelVoiceCapture(capture),)


def test_terminal_applies_ordered_final_segments_once() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    frozen_target = target()
    controller.request_capture(capture, frozen_target)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 1, "world"))
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "hello"))
    controller.request_stop(capture)

    terminal = controller.observe_engine(VoiceEngineEnded(capture))

    assert terminal.effects == (FinalizeVoiceDraft(capture, frozen_target, "hello world"),)
    assert controller.observe_engine(VoiceEngineEnded(capture)).ignored is True


def test_follow_up_capture_settles_to_its_typed_destination() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-follow-up")
    target = VoiceFollowUpTarget("workflow-1")
    controller.request_capture(capture, target)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "What changed?"))
    controller.request_stop(capture)

    terminal = controller.observe_engine(VoiceEngineEnded(capture))

    assert terminal.effects == (
        FinalizeVoiceFollowUp(capture, target, "What changed?"),
    )


def test_empty_follow_up_capture_restores_result_without_creating_a_voice_draft() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-follow-up")
    target = VoiceFollowUpTarget("workflow-1")
    controller.request_capture(capture, target)
    controller.request_stop(capture)

    terminal = controller.observe_engine(VoiceEngineEnded(capture))

    assert terminal.effects == (
        RestoreVoiceFollowUp(capture, target, "No speech was recognized. Try again."),
    )


def test_natural_end_before_release_restarts_only_the_same_capture() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "first"))

    restarted = controller.observe_engine(VoiceEngineEnded(capture))

    assert restarted.effects == (StartVoiceCapture(capture, "zh-TW", 1),)


def test_end_before_listening_settles_instead_of_restarting_microphone_permission() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    frozen_target = target()
    controller.request_capture(capture, frozen_target)

    terminal = controller.observe_engine(VoiceEngineEnded(capture))

    assert terminal.effects == (
        RestoreVoiceReview(frozen_target, "Voice Input stopped before the microphone was ready. Try again."),
    )
    assert controller.projection.capture_id is None


def test_cancel_discards_provisional_and_finalized_capture_content() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "discard me"))

    assert controller.request_cancel(capture).effects == (CancelVoiceCapture(capture),)
    assert controller.observe_engine(VoiceEngineEnded(capture)).effects[0].message == "Voice Input cancelled."
    assert controller.projection.capture_id is None


def test_conflicting_duplicate_segment_fails_the_capture() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "first"))

    transition = controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "different"))

    assert transition.effects == (
        FinalizeVoiceDraft(
            capture,
            target(),
            "first",
            "Voice Input received an invalid recognition response. Recognized content was preserved.",
        ),
    )
    assert controller.projection.capture_id is None
    assert "invalid recognition response" in controller.projection.message


def test_safety_limit_requires_the_timed_out_press_to_be_released_before_rearming() -> None:
    controller = ready_controller()
    press_id = ShortcutPressId(7)
    capture = VoiceCaptureId("voice-press-7")
    controller.request_capture_for_press(press_id, target())
    controller.expire_capture_watchdog(press_id)
    controller.observe_engine(VoiceEngineFinalSegment(capture, 0, "saved"))
    controller.observe_engine(VoiceEngineEnded(capture))

    assert controller.request_capture_for_press(ShortcutPressId(8), target()).ignored is True
    assert controller.request_release_for_press(press_id).ignored is False
    assert controller.request_capture_for_press(ShortcutPressId(8), target()).ignored is False


def test_language_changes_apply_only_between_captures() -> None:
    controller = ready_controller()
    change = VoiceLanguageChangeId("language-1")
    transition = controller.set_language(VoiceLanguage("en-US"), change)
    assert transition.effects == (PersistVoiceLanguage(change, "en-US"),)
    assert transition.projection.language == "zh-TW"
    assert transition.projection.pending_language == "en-US"
    assert controller.complete_language_save(change).projection.language == "en-US"
    assert controller.projection.pending_language is None
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    assert controller.set_language(VoiceLanguage("zh-TW"), VoiceLanguageChangeId("language-2")).ignored is True


def test_disable_rejects_new_captures_and_waits_for_both_identity_scoped_joins() -> None:
    controller = ready_controller()
    capture = VoiceCaptureId("capture-1")
    controller.request_capture(capture, target())
    disable = VoiceDisableId("disable-1")

    transition = controller.request_disable(disable)

    assert transition.effects == (
        CancelVoiceCapture(capture),
        ShutdownVoiceEngine(disable),
        PersistVoiceDisabled(disable),
    )
    assert controller.request_capture(VoiceCaptureId("capture-2"), target()).ignored is True
    assert controller.complete_disable_shutdown(VoiceDisableId("old")).ignored is True
    assert controller.complete_disable_preference(disable).projection.capability is VoiceCapabilityPhase.DISABLING
    assert controller.complete_disable_shutdown(disable).projection.capability is VoiceCapabilityPhase.DISABLED


def test_disable_preference_failure_remains_explicitly_retriable() -> None:
    controller = ready_controller()
    disable = VoiceDisableId("disable-1")
    controller.request_disable(disable)
    controller.complete_disable_shutdown(disable)

    transition = controller.complete_disable_preference(disable, "disk unavailable")

    assert transition.projection.capability is VoiceCapabilityPhase.DISABLE_FAILED
