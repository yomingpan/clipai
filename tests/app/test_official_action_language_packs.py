from __future__ import annotations

from pathlib import Path

import pytest

from ClipAI.app.language_pack_loader import (
    ActionLanguagePackLoader,
    LanguagePackRegistryEntry,
    load_feature_skeleton,
    validate_official_language_packs,
)
from ClipAI.app.config_loader import load_config_bundle
from ClipAI.core.models import ActionDefinition, EntryActionRef, WorkflowStep
from ClipAI.services.follow_up_continuation import FollowUpContinuation
from ClipAI.services.prompt_builder import PromptBuilder
from ClipAI.services.entry_panel import EntryPanelCoordinator


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load(pack_id: str):
    loader = ActionLanguagePackLoader("config", load_feature_skeleton("config"))
    return loader.load(
        LanguagePackRegistryEntry(pack_id, f"language_packs/{pack_id}")
    )


def _action(pack, action_id: str) -> ActionDefinition:
    return next(
        action for action in pack.action_definitions if action.id == action_id
    )


def _feedback_reason_ids(action: ActionDefinition) -> tuple[str, ...] | None:
    if action.feedback_contract is None:
        return None
    return tuple(reason.id for reason in action.feedback_contract.reasons)


def _behavior(action: ActionDefinition) -> tuple[object, ...]:
    return (
        action.stream,
        action.input_mode,
        action.output_mode,
        action.temperature,
        action.output_profile,
        action.external_fallback,
        action.personal_style_mode,
        tuple(
            (press_type, variant.output_profile)
            for press_type, variant in action.press_variants.items()
        ),
    )


def test_japanese_candidate_compiles_as_one_complete_pack() -> None:
    pack = _load("ja-JP")

    assert pack.descriptor.identity.pack_id == "ja-JP"
    assert pack.descriptor.identity.locale == "ja-JP"
    assert pack.descriptor.display_name == "日本語"
    assert len(pack.action_definitions) == 37
    assert len(pack.output_profiles) == 12
    assert len(pack.entry_panel_candidates) == 37
    assert pack.entry_panel_candidates[0].label == "繁体字中国語に翻訳"


def test_official_registry_releases_both_complete_packs_in_product_order() -> None:
    packs = validate_official_language_packs("config")

    assert tuple(pack.descriptor.identity.pack_id for pack in packs) == (
        "zh-TW",
        "ja-JP",
    )
    assert tuple(pack.descriptor.display_name for pack in packs) == (
        "繁體中文",
        "日本語",
    )


def test_content_addressed_language_pack_resources_checkout_with_stable_line_endings() -> None:
    attributes = (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")

    assert "config/language_packs/*/*.yaml text eol=lf" in attributes.splitlines()


def test_japanese_pack_preserves_fixed_output_language_semantics() -> None:
    pack = _load("ja-JP")
    traditional_chinese = _action(pack, "translate_to_traditional_chinese")
    english = _action(pack, "translate_to_english")
    japanese = english.press_variants["long"]
    shorten = _action(pack, "shorten_content")

    assert "繁体字中国語" in traditional_chinese.system_prompt
    assert "繁体字中国語" in traditional_chinese.prompt
    assert "英語" in english.system_prompt
    assert "英語" in english.prompt
    assert "日本語" in japanese.system_prompt
    assert "日本語" in japanese.prompt
    assert "英語は英語" in shorten.system_prompt
    assert "元の言語を保ち" in shorten.prompt
    assert "翻訳や新しい構造を追加しません" in shorten.prompt


def test_official_pack_candidates_share_exact_behavior_topology() -> None:
    traditional_chinese = _load("zh-TW")
    japanese = _load("ja-JP")

    assert tuple(action.id for action in japanese.action_definitions) == tuple(
        action.id for action in traditional_chinese.action_definitions
    )
    assert tuple(profile.id for profile in japanese.output_profiles) == tuple(
        profile.id for profile in traditional_chinese.output_profiles
    )
    assert tuple(
        candidate.action for candidate in japanese.entry_panel_candidates
    ) == tuple(
        candidate.action for candidate in traditional_chinese.entry_panel_candidates
    )
    for zh_action, ja_action in zip(
        traditional_chinese.action_definitions,
        japanese.action_definitions,
        strict=True,
    ):
        assert _behavior(ja_action) == _behavior(zh_action)
        assert tuple(ja_action.press_variants) == tuple(zh_action.press_variants)
        assert _feedback_reason_ids(ja_action) == _feedback_reason_ids(zh_action)
        for press_type in ja_action.press_variants:
            assert _feedback_reason_ids(
                ja_action.press_variants[press_type]
            ) == _feedback_reason_ids(zh_action.press_variants[press_type])
    for zh_profile, ja_profile in zip(
        traditional_chinese.output_profiles,
        japanese.output_profiles,
        strict=True,
    ):
        assert ja_profile.presentation == zh_profile.presentation


def test_language_pack_content_changes_action_version_identity() -> None:
    traditional_chinese = _load("zh-TW")
    japanese = _load("ja-JP")

    assert (
        traditional_chinese.provenance.resource_content_hash
        != japanese.provenance.resource_content_hash
    )
    assert traditional_chinese.version_context != japanese.version_context


def test_japanese_pack_projects_entry_panel_recents_and_full_category_lists() -> None:
    bundle = load_config_bundle(action_language_pack=_load("ja-JP"))
    panel = EntryPanelCoordinator(bundle.entry_panel)

    root = panel.open(
        "panel-ja",
        recent=(EntryActionRef("shorten_content", "short"),),
    )
    assert root.options[0].label == "内容を短くする"

    scene = panel.select_digit("6").snapshot
    assert scene.options[0].label == "ピラミッドで立場を整理"

    concept = next(option for option in scene.options if option.action == EntryActionRef("name_concept_carefully", "short"))
    assert concept.label == "概念を探す・用語を解説する"
    assert concept.slot is None


@pytest.mark.parametrize(
    ("locale", "prompt_markers", "continued", "boundary"),
    (
        ("zh-TW", ("只問一個", "引用一小段原文", "不硬湊問題", "最多兩句"), "不重複首輪提問", "承諾"),
        ("ja-JP", ("問いを一つだけ", "短く引用", "無理に質問しない", "二文以内"), "最初の問いを繰り返さず", "約束"),
    ),
)
def test_reflective_question_keeps_notes_and_optional_answer_separate(
    locale, prompt_markers, continued, boundary,
):
    bundle = load_config_bundle(action_language_pack=_load(locale))
    action = bundle.actions.resolve("reflective_question", "short")
    assert action.feedback_contract is not None
    assert boundary in action.feedback_contract.ai_does_not_label
    assert bundle.shortcuts.definition(action.id).hotkey == "ctrl+alt+9"
    notes = "導入工具後，交付時間縮短 20%。同期團隊增加兩人。"
    question = "人數不變時，交付時間也會縮短嗎？"
    answer = "目前沒有這組資料。"
    builder = PromptBuilder(bundle.app.system_prompt, bundle.output_profiles)
    initial = builder.build(action, notes, model="fake", default_temperature=0.2)
    assert all(marker in initial.messages[1].content for marker in prompt_markers)
    assert initial.messages[1].content.count(notes) == 1
    step = WorkflowStep(
        step_id="s1", action_id=action.id, title=action.name,
        input_text=notes, result_text=question, output_profile=action.output_profile,
    )
    follow = builder.build_follow_up(
        FollowUpContinuation.for_action(action, answer, history=(step,)),
        model="fake", default_temperature=0.2,
    )
    assert continued in follow.messages[0].content
    assert follow.messages[:2] == initial.messages
    assert [(m.role, m.content) for m in follow.messages[2:]] == [
        ("assistant", question), ("user", answer),
    ]


def test_article_prompt_and_local_source_locator_share_the_official_profile() -> None:
    from ClipAI.services.prompt_builder import PromptBuilder
    from ClipAI.services.result_processor import ResultProcessor

    source = "導入工具後，交付時間縮短 20%。同期團隊增加兩人。"
    for locale, prefix, caution, comparison in (
        ("zh-TW", "原文定位：", "不把時間先後、相關性或同期變化當成因果", "還缺哪項比較"),
        ("ja-JP", "原文の位置：", "因果関係を断定しない", "不足する比較"),
    ):
        bundle = load_config_bundle(action_language_pack=_load(locale))
        action = bundle.actions.resolve("article_structure", "short")
        assert not action.stream
        request = PromptBuilder(output_profiles=bundle.output_profiles).build(
            action, source, model="fake", default_temperature=0.2,
        )
        assert prefix in request.messages[0].content
        assert caution in request.messages[0].content
        assert comparison in request.messages[1].content
        assert source in request.messages[1].content
        result = ResultProcessor(bundle.output_profiles).process(
            f"20%\n{prefix}同期團隊增加兩人。", action.output_profile, source_text=source,
        )
        assert result.text.endswith(f"{prefix}L1 · 同期團隊增加兩人。")


def test_rewrite_copy_uses_localized_boundaries_and_keeps_commitment_check_separate():
    from ClipAI.services.result_processor import ResultProcessor

    for locale, label in (("zh-TW", "口吻核對："), ("ja-JP", "語調の確認：")):
        bundle = load_config_bundle(action_language_pack=_load(locale))
        action = bundle.actions.resolve("english_companion", "long")
        instructions = action.system_prompt + action.prompt
        checks = ("possibilities", "deadline", "prerequisite") if locale == "zh-TW" else ("可能性", "期限", "前提条件")
        assert label in instructions and all(word in instructions for word in checks)
        first, second, third = bundle.output_profiles.get(action.output_profile).required_markers
        body = "Hi Sam,\n\nI might finish by Friday if the data arrives tomorrow.\nThanks!"
        review = f"{label}might → might"
        answer = f"{first}\n\n{body}\n\n{second}\n{review}\n\n{third}\n- might"
        processor = ResultProcessor(bundle.output_profiles)
        result = processor.process(answer, action.output_profile)
        assert result.document.rewrite_text == body
        assert review in result.text and result.document.fallback_text == result.text
        assert processor.process(answer, "plain_text").document.rewrite_text is None
        for invalid in (answer.replace(second, ""), answer.replace(second, "### Notes"),
                        answer.replace(body, ""), answer + "\n" + first,
                        answer.replace(body, "I ~~will~~ might finish by Friday."),
                        answer.replace(body, "## Extra"), answer.replace(first, "Intro\n" + first)):
            fallback = processor.process(invalid, action.output_profile)
            assert fallback.document.rewrite_text is None
            assert review in fallback.text
