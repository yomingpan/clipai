"""One opt-in shortcut. Only reviewed source/result pairs can bypass review."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from ClipAI.core.errors import PasteFailure
from ClipAI.core.commands import AppCommand, ShortcutPressInvoked, StartAction
from ClipAI.core.models import InputTarget, PasteTarget, SelectionSource, DirectSelection, WorkflowStep

# A deliberately closed vocabulary. No inference from length, confidence or profile.
_TRANSLATIONS = {
    "早安。": "Good morning.",
    "晚安。": "Good night.",
    "謝謝你。": "Thank you.",
    "明天見。": "See you tomorrow.",
}
UNVERIFIED = "尚未確認此版本的 Word 正文能一次復原，已改為預覽。"
WINDOW_CHANGED = "原視窗已切換，為避免貼錯位置，已改為預覽。"


@dataclass(frozen=True)
class EnglishPasteIntent:
    step_id: str
    target: PasteTarget | None
    reason: str = ""
    operation_id: str = ""

    def preview_reason(self, step: WorkflowStep, current: PasteTarget | None) -> str:
        if (step.step_id != self.step_id or step.parent_step_id or step.press_type != "short"
                or step.action_id != "translate_to_english"):
            return "原操作已變更，已改為預覽。"
        if step.input_source != "selection":
            return "來源不是外部選取文字，已改為預覽。"
        if self.reason:
            return self.reason
        if self.target is None or current != replace(self.target, direct_selection=None):
            return WINDOW_CHANGED
        proof = self.target.direct_selection
        if not proof or proof.text != step.input_text:
            return "原選文已改變，已改為預覽。"
        if step.input_text not in _TRANSLATIONS:
            return "原文不在已核對的簡短問候語清單，已改為預覽。"
        expected = _TRANSLATIONS[step.input_text]
        if (not step.provider_text_unchanged or step.output_profile != "plain_text"
                or step.result_text not in (expected, expected.removesuffix("."))):
            return "譯文與已核對的純文字不符，已改為預覽。"
        return ""


def english_shortcut(trigger: ShortcutPressInvoked, intent: AppCommand, hotkey: str) -> bool:
    return (
        trigger.shortcut_id == "translate_to_english" and trigger.press_type == "short"
        and hotkey == "ctrl+alt+2" and isinstance(intent, StartAction)
        and intent.action_id == trigger.shortcut_id and intent.press_type == "short"
        and intent.result_route in (None, "popup")
    )


def bind_english_paste(
    step_id: str, source: InputTarget, target: PasteTarget | None,
    read_direct_selection: Callable[[SelectionSource], DirectSelection | None] | None,
) -> EnglishPasteIntent:
    request = source.selection_request
    if source.kind != "external_text" or request is None or request.source is None:
        return EnglishPasteIntent(step_id, None, "無法確認原外部選取欄位，已改為預覽。")
    window = request.source.window
    if (not target or target.window_token != window.window_token or target.process_id != window.process_id):
        return EnglishPasteIntent(step_id, None, WINDOW_CHANGED)
    app = target.application_name.casefold()
    if app not in {"notepad", "winword"}:
        return EnglishPasteIntent(step_id, None, "尚未驗證此程式的貼上與復原，已改為預覽。")
    try:
        proof = read_direct_selection(request.source) if read_direct_selection else None
    except PasteFailure as error:
        return EnglishPasteIntent(step_id, None, f"{error} 已改為預覽。")
    except Exception:
        return EnglishPasteIntent(step_id, None, "無法讀取原選取範圍，已改為預覽。")
    if proof is None:
        reason = UNVERIFIED if app == "winword" else "尚未驗證此記事本版本能一次復原，已改為預覽。"
        return EnglishPasteIntent(step_id, None, reason)
    if (proof.application != app or proof.source != request.source or not proof.text or not proof.build
            or not proof.document or proof.start < 0 or proof.end - proof.start != len(proof.text)):
        return EnglishPasteIntent(step_id, None, "無法確認可編輯正文與原選取範圍，已改為預覽。")
    return EnglishPasteIntent(step_id, replace(target, direct_selection=proof))
