# -*- coding: utf-8 -*-
"""密钥存储注入协议（核心不 import 宿主密钥实现）。

适配器传 ``pet.tts_secrets``（满足 get/set/persisted/clear 鸭子协议）；
单测可传 FakeSecrets。
"""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class SecretStore(Protocol):
    """最小密钥存储协议（键为 secret_ref 字符串）。"""

    def get(self, ref: str) -> Optional[str]: ...

    def set(self, ref: str, value: str) -> bool: ...


def require_secrets(secrets) -> SecretStore:
    """校验注入的密钥存储；未注入时给出明确错误（核心不再回退 import pet）。"""
    if secrets is None:
        raise ValueError("核心需要注入 secrets（get/set 协议，例如 pet.tts_secrets）")
    return secrets
