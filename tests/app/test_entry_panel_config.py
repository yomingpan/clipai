from pathlib import Path

import pytest

from ClipAI.app.config_loader import load_config_bundle, load_entry_panel_catalog
from ClipAI.core.errors import ConfigError
from ClipAI.core.models import EntryActionRef
from ClipAI.services.action_language_packs import LocalizedEntryPanelCandidate


def _presentation(
    action_id: str,
    press_type: str = "short",
) -> LocalizedEntryPanelCandidate:
    return LocalizedEntryPanelCandidate(
        action_id,
        press_type,
        f"{action_id} localized",
        f"{action_id} localized description",
    )


def test_entry_panel_catalog_compiles_configured_category_and_candidate(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    path.write_text(
        """
schema_version: 2
categories:
  - id: understand
    slot: 4
    label: 看得懂
    description: 這段內容到底在說什麼？
    flagship:
      - action_id: english_companion
        press_type: long
    advanced: []
""".strip(),
        encoding="utf-8",
    )

    catalog = load_entry_panel_catalog(
        path,
        actions=load_config_bundle().actions,
        candidate_presentations=(_presentation("english_companion", "long"),),
    )

    category = catalog.category_for_slot(4)
    assert category.label == "看得懂"
    assert category.flagship[0].action == EntryActionRef("english_companion", "long")


def test_entry_panel_catalog_rejects_duplicate_root_slots(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    path.write_text(
        """
schema_version: 2
categories:
  - id: understand
    slot: 4
    label: 看得懂
    description: 理解
    flagship: []
    advanced: []
  - id: write
    slot: 4
    label: 寫得出
    description: 表達
    flagship: []
    advanced: []
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="duplicate category slot: 4"):
        load_entry_panel_catalog(
            path,
            actions=load_config_bundle().actions,
            candidate_presentations=(),
        )


def test_entry_panel_catalog_limits_scene_to_four_flagships(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    candidates = "\n".join(
        f"      - action_id: {action_id}\n        press_type: short"
        for action_id in (
            "english_companion",
            "reading_friction",
            "explain_like_friend",
            "article_structure",
            "extract_keywords",
        )
    )
    path.write_text(
        "\n".join((
            "schema_version: 2",
            "categories:",
            "  - id: understand",
            "    slot: 4",
            "    label: 看得懂",
            "    description: 理解",
            "    flagship:",
            candidates,
            "    advanced: []",
        )),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="flagship must contain at most 4 candidates"):
        load_entry_panel_catalog(
            path,
            actions=load_config_bundle().actions,
            candidate_presentations=tuple(
                _presentation(action_id)
                for action_id in (
                    "english_companion",
                    "reading_friction",
                    "explain_like_friend",
                    "article_structure",
                    "extract_keywords",
                )
            ),
        )


def test_entry_panel_catalog_rejects_duplicate_action_reference(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    path.write_text(
        """
schema_version: 2
categories:
  - id: understand
    slot: 4
    label: 看得懂
    description: 理解
    flagship:
      - action_id: english_companion
        press_type: short
    advanced:
      - action_id: english_companion
        press_type: short
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="duplicate entry action: english_companion/short"):
        load_entry_panel_catalog(
            path,
            actions=load_config_bundle().actions,
            candidate_presentations=(_presentation("english_companion"),),
        )


def test_entry_panel_skeleton_rejects_legacy_candidate_copy(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    path.write_text(
        """
schema_version: 2
categories:
  - id: understand
    slot: 4
    label: 看得懂
    description: 理解
    flagship:
      - action_id: english_companion
        press_type: short
        label: 不得保留在 skeleton
    advanced: []
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="label is not a supported setting"):
        load_entry_panel_catalog(
            path,
            actions=load_config_bundle().actions,
            candidate_presentations=(_presentation("english_companion"),),
        )


def test_entry_panel_catalog_reserves_root_slots_four_through_seven(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    path.write_text(
        """
schema_version: 2
categories:
  - id: invalid
    slot: 2
    label: Invalid
    description: Invalid
    flagship: []
    advanced: []
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="slot must be one of: 4, 5, 6, 7"):
        load_entry_panel_catalog(
            path,
            actions=load_config_bundle().actions,
            candidate_presentations=(),
        )


def test_entry_panel_catalog_rejects_duplicate_category_ids(tmp_path: Path) -> None:
    path = tmp_path / "entry_panel.yaml"
    path.write_text(
        """
schema_version: 2
categories:
  - id: understand
    slot: 4
    label: 看得懂
    description: 理解
    flagship: []
    advanced: []
  - id: understand
    slot: 5
    label: 寫得出
    description: 表達
    flagship: []
    advanced: []
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="duplicate category id: understand"):
        load_entry_panel_catalog(
            path,
            actions=load_config_bundle().actions,
            candidate_presentations=(),
        )


def test_product_entry_panel_catalog_matches_prd_order() -> None:
    catalog = load_config_bundle().entry_panel

    expected = {
        4: (
            "understand",
            ("translate_to_traditional_chinese", "english_companion", "explain_like_friend", "reading_friction"),
            ("explain_chart", "article_structure", "check_claim_evidence", "extract_keywords", "memory_assistant"),
        ),
        5: (
            "write",
            ("translate_to_english", "shorten_content", "personal_style_informal", "intent_preserving_dictation_editor"),
            ("describe_in_english", "expression_retrieval", "personal_style_oral", "personal_style_presentation"),
        ),
        6: (
            "think",
            ("pyramid_position", "critical_thinking", "tradeoff_perspective", "reflective_question"),
            (
                "mece_decomposition",
                "first_principles",
                "swot_analysis",
                "premortem",
                "structure_score_prompt",
                "minimum_action",
                "name_idea",
                "name_concept_carefully",
                "illuminate_essence",
                "temporary_viewpoint",
                "advisory_board",
                "insight_engine",
            ),
        ),
        7: (
            "tools",
            ("extract_screenshot_text", "session_handoff", "command_copilot", "command_generate"),
            ("command_coach",),
        ),
    }
    actual = {
        category.slot: (
            category.category_id,
            tuple(item.action.action_id for item in category.flagship),
            tuple(item.action.action_id for item in category.advanced),
        )
        for category in catalog.categories
    }

    assert actual == expected
    assert all(
        item.action.press_type == "short"
        for category in catalog.categories
        for item in (*category.flagship, *category.advanced)
    )


def test_every_entry_action_press_type_has_a_recent_presentation() -> None:
    bundle = load_config_bundle()
    action_ids = {
        item.action.action_id
        for category in bundle.entry_panel.categories
        for item in (*category.flagship, *category.advanced)
    }
    action_ids.update(
        shortcut.action_id
        for shortcut in bundle.shortcuts.definitions()
        if shortcut.action_id is not None
    )

    for action_id in action_ids:
        for press_type in ("short", "long"):
            action = EntryActionRef(action_id, press_type)
            candidate = bundle.entry_panel.recent_candidate_for_action(action)
            assert candidate is not None
            assert candidate.action == action
            assert candidate.label
            assert candidate.description


def test_config_bundle_exposes_disabled_entry_panel_catalog() -> None:
    bundle = load_config_bundle()

    assert bundle.app.entry_panel_enabled is True
    assert bundle.entry_panel.category_for_slot(4).category_id == "understand"
    assert bundle.schema_versions.entry_panel == 2
