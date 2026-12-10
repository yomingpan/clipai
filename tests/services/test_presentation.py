import pytest

from ClipAI.core.models import ComparisonLabels, OutputProfile
from ClipAI.services.output_profiles import OutputProfileCatalog
from ClipAI.services.presentation import MarkdownPresentationParser
from ClipAI.services.result_processor import ResultProcessor


@pytest.mark.parametrize(("original_label", "revised_label"), [("原句：", "改句："), ("原文：", "修正文：")])
def test_profile_keeps_rewrite_plain_and_marks_both_sides_of_a_comparison(original_label, revised_label) -> None:
    profile = OutputProfile("comparison", "", comparison_labels=ComparisonLabels(original_label, revised_label))
    processor = ResultProcessor(OutputProfileCatalog([profile]))
    text = (
        "We **discussed** the budget yesterday. Please **reply** soon.\n\n"
        f"1. {original_label}We discussed about the budget yesterday.\n"
        f"  {revised_label}We **discussed** the budget yesterday.\n"
        "  discuss takes a direct object.\n\n"
        f"2. {original_label}Please answer soon.\n"
        f"  {revised_label}Please reply soon.\n\n"
        f"3. {original_label}Please explain me.\n"
        f"  {revised_label}Please explain to me."
    )

    result = processor.process(text, profile.id)

    assert result.document is not None
    assert [
        [(span.text, span.style) for span in block.spans if span.style != "plain"]
        for block in result.document.blocks
    ] == [[], [("about", "strikethrough")], [("answer", "strikethrough"), ("reply", "bold")], [("to", "bold")]]
    assert result.text.startswith("We discussed the budget yesterday. Please reply soon.\n\n")
    assert f"{original_label}We discussed ~~about~~ the budget yesterday." in result.text
    assert f"{revised_label}We discussed the budget yesterday." in result.text
    assert processor.process(text).text == text


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("- First\n  continuation\n\nParagraph", [("unordered_item", "First\ncontinuation", None), ("paragraph", "Paragraph", None)]),
        ("- First\n  continuation\n- Second", [("unordered_item", "First\ncontinuation", None), ("unordered_item", "Second", None)]),
        ("1. First\n   continuation\n2. Second", [("ordered_item", "First\ncontinuation", 1), ("ordered_item", "Second", 2)]),
        ("- First\n  continuation\nParagraph", [("unordered_item", "First\ncontinuation", None), ("paragraph", "Paragraph", None)]),
        ("- First\n- Second", [("unordered_item", "First", None), ("unordered_item", "Second", None)]),
    ],
)
def test_list_item_buffer_flushes_at_each_block_boundary(source, expected) -> None:
    document = MarkdownPresentationParser().parse(source)
    assert [(block.kind, "".join(span.text for span in block.spans), block.ordinal) for block in document.blocks] == expected


def test_supported_markdown_becomes_typed_blocks_and_spans() -> None:
    document = MarkdownPresentationParser().parse(
        "# Title\n\nA **bold** and *soft* paragraph.\n\n- First\n2. Second"
    )
    assert [block.kind for block in document.blocks] == [
        "heading", "paragraph", "unordered_item", "ordered_item"
    ]
    assert document.blocks[0].level == 1
    assert [(span.text, span.style) for span in document.blocks[1].spans] == [
        ("A ", "plain"), ("bold", "bold"), (" and ", "plain"),
        ("soft", "italic"), (" paragraph.", "plain")
    ]
    assert document.blocks[-1].ordinal == 2


@pytest.mark.parametrize("source", ["snake_case_name", "a_b_c", "word__x__word"])
def test_identifier_underscores_are_not_emphasis(source: str) -> None:
    document = MarkdownPresentationParser().parse(source)
    assert [(span.text, span.style) for span in document.blocks[0].spans] == [
        (source, "plain")
    ]


@pytest.mark.parametrize(("source", "style"), [("**bold**", "bold"), ("_em_", "italic"), ("*em*", "italic"), ("~~removed~~", "strikethrough")])
def test_emphasis_at_token_boundaries_remains_supported(source: str, style: str) -> None:
    document = MarkdownPresentationParser().parse(source)
    assert document.blocks[0].spans[0].style == style


def test_supported_markdown_retains_canonical_fragments_for_selection() -> None:
    document = MarkdownPresentationParser().parse("# Title\n\n- **First** item\n2) *Second*")

    assert document.blocks[0].canonical_prefix == "# "
    assert document.blocks[1].canonical_prefix == "- "
    assert document.blocks[1].spans[0].canonical_text == "**First**"
    assert document.blocks[2].canonical_prefix == "2. "
    assert document.blocks[2].spans[0].canonical_text == "*Second*"


def test_unsupported_indented_syntax_remains_readable_plain_text() -> None:
    document = MarkdownPresentationParser().parse("Paragraph\n    unsupported nested content")
    assert document.fallback_text == "Paragraph\n    unsupported nested content"
    assert "unsupported nested content" in document.blocks[0].spans[0].text


def test_compact_learning_lines_remain_on_separate_lines() -> None:
    text = "appetizer\n餐前小點\nLet's order appetizers.\nSynonym: starter"
    document = MarkdownPresentationParser().parse(text)
    assert document.blocks[0].spans[0].text == text


def test_retrieval_marker_becomes_scroll_gap_without_leaking_into_canonical_text() -> None:
    source = (
        "## Retrieve\n\n"
        "先試著說，再往下捲。\n\n"
        "[[SCROLL_FOR_ANSWER]]\n\n"
        "答案：I’m still putting sentences together.\n\n"
        "## Make It Yours\n\n"
        "I’m still putting ______ together."
    )

    document = MarkdownPresentationParser().parse(source)

    assert [block.kind for block in document.blocks] == [
        "heading", "paragraph", "spacer", "paragraph", "heading", "paragraph"
    ]
    spacer = document.blocks[2]
    assert "".join(span.text for span in spacer.spans) == "\n" * 8
    assert "[[SCROLL_FOR_ANSWER]]" not in document.fallback_text
    assert "答案：I’m still putting sentences together." in document.fallback_text


def test_generic_scroll_break_hides_optional_support_below_the_fold() -> None:
    source = (
        "## 換一句\n\n"
        "The editor clarified which changes readers should notice.\n\n"
        "[[SCROLL_BREAK]]\n\n"
        "卡住時再看：把 **which changes readers should notice** 當成一整塊。"
    )

    document = MarkdownPresentationParser().parse(source)

    assert [block.kind for block in document.blocks] == [
        "heading", "paragraph", "spacer", "paragraph"
    ]
    assert "".join(span.text for span in document.blocks[2].spans) == "\n" * 8
    assert "[[SCROLL_BREAK]]" not in document.fallback_text
    assert "卡住時再看" in document.fallback_text
