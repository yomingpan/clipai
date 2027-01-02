"""Run in each checkout with the same project interpreter and this script's absolute path."""
import asyncio
from pathlib import Path

import taste_replay as prior
from ClipAI.core.models import WorkflowStep


CASES = (
    ("translate_to_english", "short", "請把這份報告送給行長。", "Please send this report to the bank president."),
    ("translate_to_english", "short", "這個案子先保留。", "Let's put this case on hold for now."),
    ("tradeoff_perspective", "short", "甲方案週五可交，但要多付三萬元。乙方案下週三交，費用不變。",
     "若週五是硬期限，才需要評估加價是否值得。"),
    ("shorten_content", "short", "報名費 300 元，6 月 12 日前取消可退 80%。", "報名費 300 元，取消可退 80%。"),
    ("shorten_content", "short", "報名費 300 元，6 月 12 日前取消可退 80%。", "300 元，6 月 12 日前退 80%。"),
    ("reading_friction", "long", "Only after the rain stopped did we leave.",
     "Only after the rain stopped did we leave.\n先試著讀一次。\n\n## 換一句\n"
     "Only after the bell rang did they move.\n找出先發生的事。\n[[SCROLL_BREAK]]\n卡住時再看：先讀 Only after 引出的條件。"),
)


def check_continuation(bundle, case, correction):
    key, press, source, answer = case
    action = bundle.actions.resolve(key, press)
    builder = prior.PromptBuilder(bundle.app.system_prompt, bundle.output_profiles)
    first = builder.build(action, source, model="fixture", default_temperature=0.2)
    history = (WorkflowStep(step_id="first", action_id=key, title=action.name,
                            input_text=source, result_text=answer, output_profile=action.output_profile),)
    continuation = prior.FollowUpContinuation.for_action(action, correction, history=history)
    follow = builder.build_follow_up(continuation, model="fixture", default_temperature=0.2)
    assert follow.messages[:2] == first.messages
    assert [m.content for m in follow.messages[2:]] == [answer, correction]


async def main():
    print("checkout", Path.cwd())
    await prior.main()
    bundle = prior.load_config_bundle()
    for case in CASES:
        await prior.replay(bundle, *case)
        await prior.replay(bundle, *case, cancel=True)
    print("PASS 6 additional completions and 6 cancellations")
    check_continuation(bundle, CASES[1], "是保留提案供下次討論，沒有要擱置。")
    check_continuation(bundle, CASES[2], "可以延後交件，加價上限是兩萬元。")
    print("PASS 2 follow-up request checks")


if __name__ == "__main__":
    asyncio.run(main())
