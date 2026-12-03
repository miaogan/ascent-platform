"""统一错误码与错误包装：全站响应形态见 ARCHITECTURE §3.3。

message 一律中文，且不得包含文件路径、堆栈、模型端点或密钥。
"""

EMPTY_FILE = "EMPTY_FILE"
ENCRYPTED_PDF = "ENCRYPTED_PDF"
FILE_TOO_LARGE = "FILE_TOO_LARGE"
UNSUPPORTED_TYPE = "UNSUPPORTED_TYPE"
PARSE_FAILED = "PARSE_FAILED"
AI_UNAVAILABLE = "AI_UNAVAILABLE"
AI_SCHEMA_INVALID = "AI_SCHEMA_INVALID"
AI_KEY_REQUIRED = "AI_KEY_REQUIRED"
AI_QUOTA_EXCEEDED = "AI_QUOTA_EXCEEDED"
AI_KEY_STORE_UNAVAILABLE = "AI_KEY_STORE_UNAVAILABLE"
#: r122 输入护栏拦截（提示注入 / 越狱 / 越权取数 / 站方屏蔽词）。
#: 与 `VALIDATION_ERROR` 分开，前端可以据此给「换个问法」而不是「检查输入格式」。
GUARDRAIL_BLOCKED = "GUARDRAIL_BLOCKED"
AUTH_REQUIRED = "AUTH_REQUIRED"
AUTH_INVALID = "AUTH_INVALID"
AUTH_DISABLED = "AUTH_DISABLED"
AUTH_RATE_LIMITED = "AUTH_RATE_LIMITED"
#: 统一身份服务（NexusFlow）不可达 / 未启用：明确 503，绝不回退成本地新登录。
AUTH_UNAVAILABLE = "AUTH_UNAVAILABLE"
#: 融合能力（检索 / 知识库 / 沙箱 / 工作流）不可达或返回异常：明确 503，不回退本地 AI。
NEXUSFLOW_UNAVAILABLE = "NEXUSFLOW_UNAVAILABLE"
CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
#: JWT claims 标记 must_change_password=true 时，除改密 / 登出 / me 外的接口统一拒绝。
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"
#: 按客户端 IP 的请求限流（r70）：与 `AUTH_RATE_LIMITED`（按邮箱的登录锁定）口径不同。
RATE_LIMITED = "RATE_LIMITED"
#: 熔断打开 / 在飞请求过载（r70）：快速失败，调用方可按 `Retry-After` 重试。
SERVICE_BUSY = "SERVICE_BUSY"
#: 当前写库不可用、没有完整副本或恢复窗口未就绪时快速失败；可重试。
#: PG 故障且完整 SQLite 副本存在时由副本接管，不走该错误。
DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
PASSWORD_INVALID = "PASSWORD_INVALID"
FORBIDDEN = "FORBIDDEN"
NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
NOT_FOUND = "NOT_FOUND"
VALIDATION_ERROR = "VALIDATION_ERROR"
HTTP_ERROR = "HTTP_ERROR"
METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
#: 未捕获异常的统一出口：message 只有中文兜底文案，堆栈与路径只进服务端日志。
INTERNAL_ERROR = "INTERNAL_ERROR"


class AppError(Exception):
    """携带 HTTP 状态与错误 envelope 的业务异常。"""

    def __init__(self, code: str, message: str, *, status: int = 400, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable

    def to_body(self) -> dict[str, dict[str, object]]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
            }
        }


def database_unavailable() -> AppError:
    """PG 故障的统一出口：不泄露 DSN / 地址 / 堆栈，也不返回伪造的空数据。"""
    return AppError(
        DATABASE_UNAVAILABLE,
        "数据服务暂时不可用，请稍后重试",
        status=503,
        retryable=True,
    )


def capability_unavailable(capability: str, detail: str = "") -> AppError:
    """Return the stable failure code for unavailable fused capabilities."""
    reason = detail.strip().rstrip("。；; ")
    suffix = f"：{reason}" if reason else ""
    return AppError(
        CAPABILITY_UNAVAILABLE,
        f"该能力当前不可用{suffix}，请稍后重试",
        status=503,
        retryable=True,
    )


def not_implemented(feature: str) -> AppError:
    """脚手架阶段：未接通的链路返回 501，前端据 code 展示「即将接入」而非白屏。"""
    return AppError(
        NOT_IMPLEMENTED,
        f"{feature}尚未接通，本阶段仅交付脚手架",
        status=501,
        retryable=False,
    )
