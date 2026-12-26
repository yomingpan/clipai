from ClipAI.core.models import EntryActionRef
from ClipAI.services.recent_actions import RecentActionHistory


def test_recent_actions_update_press_type_in_place() -> None:
    history = RecentActionHistory((
        EntryActionRef("english_companion", "short"),
        EntryActionRef("shorten_content", "short"),
        EntryActionRef("critical_thinking", "short"),
    ))

    refs = history.record(EntryActionRef("shorten_content", "long"))

    assert refs == (
        EntryActionRef("english_companion", "short"),
        EntryActionRef("shorten_content", "long"),
        EntryActionRef("critical_thinking", "short"),
    )


def test_action_outside_recent_list_enters_first_and_evicts_last_slot() -> None:
    refs = (
        EntryActionRef("english_companion", "short"),
        EntryActionRef("shorten_content", "short"),
        EntryActionRef("critical_thinking", "short"),
    )
    history = RecentActionHistory(refs)
    new_action = EntryActionRef("describe_in_english", "short")

    assert history.record(new_action) == (new_action, refs[0], refs[1])
