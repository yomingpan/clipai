from typing import Literal


ActionLanguagePackErrorCode = Literal[
    "registry_invalid",
    "pack_missing",
    "manifest_invalid",
    "resource_path_invalid",
    "checksum_mismatch",
    "contract_mismatch",
    "inventory_mismatch",
    "feedback_contract_mismatch",
    "prompt_template_invalid",
    "marker_contract_mismatch",
    "selection_save_failed",
]


PasteFailureReason = Literal[
    "no_target_observed",
    "target_gone",
    "target_refused_focus",
    "target_focus_timeout",
    "target_changed",
    "modifiers_held",
    "another_paste_active",
    "clipboard_unavailable",
    "unknown",
]


InlineRefinementFailureReason = Literal["timed_out", "unavailable", "cancelled", "failed"]


PASTE_FAILURE_MESSAGES: dict[PasteFailureReason, str] = {
    "no_target_observed": "尚未觀測到可貼上的目標視窗。請先點選要貼入的視窗，再回到 ClipAI。",
    "target_gone": "原本的貼上目標已關閉或失效。",
    "target_refused_focus": "貼上目標拒絕取得前景焦點。",
    "target_focus_timeout": "等待貼上目標取得前景焦點時逾時。",
    "target_changed": "前景視窗在送出貼上前已改變。",
    "modifiers_held": "鍵盤修飾鍵持續按住，為避免誤輸入而未送出貼上。",
    "another_paste_active": "另一個貼上操作仍在進行中。",
    "clipboard_unavailable": "剪貼簿目前無法使用，因此未送出貼上。",
    "unknown": "貼上未送出，且無法判定具體原因。",
}


class ClipAIError(RuntimeError):
    """Base error with a user-safe message."""

    code = "clipai.error"


class ConfigError(ClipAIError):
    code = "config.invalid"


class ActionLanguagePackError(ConfigError):
    """Typed, content-safe failure raised before a language pack can be used."""

    code = "action_language_pack.invalid"

    def __init__(
        self,
        reason: ActionLanguagePackErrorCode,
        path: str,
        message: str,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.path = path


class InputError(ClipAIError):
    code = "input.invalid"


class SelectionUnavailableError(InputError):
    code = "input.selection_unknown"

    def __init__(self, reason: str) -> None:
        super().__init__("無法確認反白內容。請重新選取後重試，或明確選擇使用剪貼簿。")
        self.reason = reason


class PersonalStyleUnavailableError(InputError):
    code = "personal_style.unavailable"


class ProviderError(ClipAIError):
    code = "provider.error"


class ProviderAuthError(ProviderError):
    code = "provider.auth"


class ProviderTimeoutError(ProviderError):
    code = "provider.timeout"


class ProviderUnavailableError(ProviderError):
    code = "provider.unavailable"


class ProviderResponseError(ProviderError):
    code = "provider.response"


class CancelledError(ClipAIError):
    code = "operation.cancelled"


SpeechUnavailableReason = Literal["rate_limited", "network", "no_audio", "failed"]


class SpeechUnavailableError(ClipAIError):
    code = "speech.unavailable"

    def __init__(self, reason: SpeechUnavailableReason) -> None:
        super().__init__({
            "rate_limited": "朗讀服務目前忙碌，請稍後再試。",
            "network": "無法連線到朗讀服務，請檢查網路後再試。",
            "no_audio": "朗讀服務未回傳音訊，請重試。",
            "failed": "朗讀失敗，請重試。",
        }[reason])
        self.reason = reason


class PasteFailure(ClipAIError):
    code = "paste.failed"

    def __init__(self, reason: PasteFailureReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class InternalApplicationError(ClipAIError):
    code = "internal.unexpected"
