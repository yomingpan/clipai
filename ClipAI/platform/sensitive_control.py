"""Recognize credential fields from accessibility metadata, before reading text."""
from __future__ import annotations


_CREDENTIAL_LABELS = frozenset({
    "windowssecurity", "credentialmanager", "password", "currentpassword", "newpassword",
    "confirmpassword", "passwordconfirmation", "securitycode", "verificationcode",
    "onetimepassword", "onetimecode", "creditcardnumber", "cardsecuritycode",
    "cvv", "cvc", "pin", "passwordedit", "passwordinput",
    "密碼", "目前密碼", "新密碼", "確認密碼", "信用卡號", "驗證碼", "安全碼",
    "パスワード", "認証コード",
})


def is_sensitive_control_label(label: str) -> bool:
    return "".join(character for character in label.casefold() if character.isalnum()) in _CREDENTIAL_LABELS
