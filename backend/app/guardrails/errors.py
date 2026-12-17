"""安全护栏统一异常层次。"""

from __future__ import annotations


class GuardrailError(Exception):
    """所有护栏异常的基类。"""

    error_type: str = "security_blocked"

    def __init__(self, message: str, *, repair_hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.repair_hint = repair_hint


class SQLSecurityError(GuardrailError):
    error_type = "security_blocked"


class SandboxSecurityError(GuardrailError):
    error_type = "security_blocked"


class SandboxSyntaxError(GuardrailError):
    error_type = "validation_error"


class PathSecurityError(GuardrailError):
    error_type = "security_blocked"


class CircuitOpenError(GuardrailError):
    error_type = "circuit_open"