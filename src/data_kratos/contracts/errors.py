"""跨包共用的错误类型。宿主按种类决定回给模型、客户端或只记内部。"""

from __future__ import annotations


class KratosError(Exception):
    """带机器可读种类的基类。"""


class Conflict(KratosError):
    """同键异输入，或提交前置条件已变。"""

    def __init__(self, message: str, *details, reason: str = ""):
        super().__init__(message, *details)
        self.reason = reason


class Denied(KratosError):
    """无权读取或操作。"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


class Invalid(KratosError):
    """工具参数不合法，在执行前拒绝。``path`` 指向错误位置。"""

    def __init__(self, message: str, path: list[str] | None = None, *, reason: str = "",
                 message_args: dict[str, str | int] | None = None):
        super().__init__(message)
        self.path = path or []
        self.reason = reason
        self.message_args = message_args or {}


class Unavailable(KratosError):
    """所指对象缺失、损坏或已失效。"""

    def __init__(self, *details, reason: str = ""):
        super().__init__(*details)
        self.reason = reason


class Missing(Unavailable):
    """对象或原件不存在。"""


class Corrupt(Unavailable):
    """原件存在但与登记的校验摘要不符。"""


class ExportFailed(KratosError):
    """指定格式未能生成或保存。"""
