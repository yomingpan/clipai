"""Selection-bound English paste eligibility for shortcut and Panel intents."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from ClipAI.core.errors import PasteFailure
from ClipAI.core.commands import AppCommand, ShortcutPressInvoked, StartAction
from ClipAI.core.models import ENGLISH_TRANSLATION, OCR_INSERTION_ACTIONS, EntryActionRef, ExternalWindowRef, DirectPastePreparation, InputDocument, InputTarget, PasteTarget, SelectionSource, DirectSelection, WorkflowStep

# Word uses a deliberately closed vocabulary. No inference from length, confidence or profile.
_TRANSLATIONS = {
    "早安。": "Good morning.",
    "晚安。": "Good night.",
    "謝謝你。": "Thank you.",
    "明天見。": "See you tomorrow.",
}
UNVERIFIED = "尚未確認此版本的 Word 正文能一次復原，已改為預覽。"
WINDOW_CHANGED = "原視窗已切換，未貼回。以下是譯文預覽。"


@dataclass(frozen=True)
class EnglishPasteIntent:
    step_id: str
    target: PasteTarget | None
    reason: str = ""
    operation_id: str = ""
    panel_selection: bool = False
    action: EntryActionRef = ENGLISH_TRANSLATION

    def captured_native_input(self) -> InputDocument | None:
        proof = self.target.direct_selection if self.target else None
        if proof is None or proof.method not in {"native_edit", "uia_selection"} or not proof.document_fingerprint or not proof.text.strip():
            return None
        text = proof.text.replace("\r\n", "\n").replace("\r", "\n")
        return InputDocument(text, "selection")

    def replacement_text(self, step: WorkflowStep) -> str:
        proof = self.target.direct_selection if self.target else None
        if not proof or proof.method != "native_edit":
            return step.result_text
        source = proof.text.replace("\r\n", "\n").replace("\r", "\n")
        result = step.result_text.replace("\r\n", "\n").replace("\r", "\n")
        trailing = len(source) - len(source.rstrip("\n"))
        provided = len(result) - len(result.rstrip("\n"))
        return result + "\n" * max(0, trailing - provided)

    def preview_reason(self, step: WorkflowStep, current: PasteTarget | None) -> str:
        if (step.step_id != self.step_id or step.parent_step_id
                or EntryActionRef(step.action_id, step.press_type) != self.action):
            return "原操作已變更，已改為預覽。"
        if self.reason:
            return self.reason
        insert_ocr = self.action in OCR_INSERTION_ACTIONS
        if insert_ocr and step.input_source != "screenshot":
            return "來源不是觸發時的剪貼簿圖片，已改為預覽。"
        if not insert_ocr and step.input_source != "selection":
            return "來源不是外部選取文字，已改為預覽。"
        if self.target is None:
            return WINDOW_CHANGED
        expected = replace(self.target, direct_selection=None)
        if self.panel_selection and current is not None and expected.external_focus_epoch:
            # Dismissing ClipAI can generate another observation of the same editor.
            # A visit to another external window always changes the epoch.
            expected = replace(expected, observation_sequence=current.observation_sequence)
        if current != expected:
            return WINDOW_CHANGED
        proof = self.target.direct_selection
        if insert_ocr:
            if not proof or proof.method != "native_edit" or proof.start != proof.end or proof.text:
                return "無法確認原文字游標，已改為預覽。"
            if not step.provider_text_unchanged or step.output_profile != "plain_text" or not step.result_text.strip():
                return "無法核對完整辨識文字，已改為預覽。"
            return ""
        if proof and (proof.method in {"native_edit", "uia_selection"}
                      or (proof.method == "uia_fixture" and self.action == ENGLISH_TRANSLATION)):
            source = proof.text.replace("\r\n", "\n").replace("\r", "\n")
            if source != step.input_text.replace("\r\n", "\n").replace("\r", "\n"):
                return "原選文已改變，已改為預覽。"
            if not step.provider_text_unchanged or step.output_profile != "plain_text" or not step.result_text.strip():
                return "無法核對完整純文字譯文，已改為預覽。"
            if proof.method == "uia_selection" and (
                not step.result_text.isprintable() or len(step.result_text) > 4096
            ):
                return "無法確認此欄位可安全接收多行或特殊文字，已改為預覽。"
            replacement = self.replacement_text(step)
            if (self.action == ENGLISH_TRANSLATION and (replacement.count("\n") != source.count("\n")
                    or replacement.rstrip("\n").count("\n") != source.rstrip("\n").count("\n"))):
                return "譯文與原選文行數不同，已改為預覽。"
            return ""
        if not proof or proof.text != step.input_text:
            return "原選文已改變，已改為預覽。"
        if self.action != ENGLISH_TRANSLATION:
            return "此欄位尚未驗證此功能的直接貼上，已改為預覽。"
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


def prepare_direct_paste(
    source: SelectionSource,
    read_direct_selection: Callable[[SelectionSource], DirectSelection | None],
) -> DirectPastePreparation:
    try:
        return DirectPastePreparation(read_direct_selection(source))
    except PasteFailure as error:
        return DirectPastePreparation(reason=f"{error} 已改為預覽。")
    except Exception:
        return DirectPastePreparation(reason="無法讀取原選取範圍，已改為預覽。")


def direct_target_matches(window: ExternalWindowRef, target: PasteTarget | None) -> bool:
    return bool(
        target and target.window_token == window.window_token and target.process_id == window.process_id
        and (not window.observation_sequence or target.external_focus_epoch <= window.observation_sequence)
    )


def direct_selection_supports_action(action: EntryActionRef, proof: DirectSelection) -> bool:
    """Check adapter evidence and operation shape before handing back focus."""
    if action in OCR_INSERTION_ACTIONS:
        return (
            proof.method == "native_edit" and proof.start == proof.end
            and not proof.text and bool(proof.document_fingerprint)
        )
    if not proof.text or proof.start >= proof.end:
        return False
    if proof.method in {"native_edit", "uia_selection"}:
        return True
    return action == ENGLISH_TRANSLATION and proof.method in {"word_range", "uia_fixture"}


def bind_english_paste(
    step_id: str, source: InputTarget, target: PasteTarget | None,
    read_direct_selection: Callable[[SelectionSource], DirectSelection | None] | None,
    *, action: EntryActionRef = ENGLISH_TRANSLATION,
) -> EnglishPasteIntent:
    request = source.selection_request
    if source.kind != "external_text" or request is None or request.source is None:
        return EnglishPasteIntent(step_id, None, "無法確認原外部選取欄位，已改為預覽。")
    window = request.source.window
    if target is None or not direct_target_matches(window, target):
        return EnglishPasteIntent(step_id, None, WINDOW_CHANGED)
    app = target.application_name.casefold()
    preparation = source.prepared_direct_paste
    if preparation is None:
        preparation = (
            prepare_direct_paste(request.source, read_direct_selection)
            if read_direct_selection is not None else DirectPastePreparation()
        )
    if preparation.reason:
        return EnglishPasteIntent(step_id, None, preparation.reason)
    proof = preparation.selection
    if proof is None:
        reason = UNVERIFIED if app == "winword" else "無法確認原欄位可編輯且保有原選取範圍，已改為預覽。"
        return EnglishPasteIntent(step_id, None, reason)
    if not direct_selection_supports_action(action, proof):
        if action in OCR_INSERTION_ACTIONS:
            return EnglishPasteIntent(step_id, None, "OCR 需要原本的文字游標，已改為預覽。")
        return EnglishPasteIntent(step_id, None, "來源沒有可替換的選取文字，已改為預覽。")
    if (proof.application != app or proof.source != request.source or not proof.build
            or not proof.document or proof.start < 0 or proof.end - proof.start != len(proof.text.encode("utf-16-le")) // 2):
        return EnglishPasteIntent(step_id, None, "無法確認可編輯正文與原選取範圍，已改為預覽。")
    return EnglishPasteIntent(
        step_id, replace(target, direct_selection=proof),
        panel_selection=source.prepared_direct_paste is not None, action=action,
    )
