"""Resolve Pi credentials and endpoint together. Never try a second provider."""
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Provider:
    key_name: str
    model: str
    base_url: str


BAILIAN = Provider(
    "DASHSCOPE_API_KEY", "deepseek-v4.1-flash-1214",
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
)
DEEPSEEK = Provider(
    "DEEPSEEK_API_KEY", "deepseek-flash",
    "https://api.deepseek.com",
)
PROVIDERS = {"bailian": BAILIAN, "deepseek": DEEPSEEK}


@dataclass(frozen=True)
class Gateway:
    key_name: str
    key: str = field(repr=False)
    base_url: str = field(repr=False)
    model: str

    @classmethod
    def read(cls, *, require_key=True):
        name = os.getenv("IA_PROVIDER", "bailian").strip().lower()
        if name not in PROVIDERS:
            raise ValueError("IA_PROVIDER 请选择 bailian 或 deepseek")
        provider = PROVIDERS[name]
        key = os.getenv(provider.key_name, "").strip() if require_key else ""
        if require_key and not key:
            raise ValueError(f"IA_PROVIDER={name} 需要配置 {provider.key_name}")
        model = os.getenv("IA_MODEL", "").strip() or provider.model
        if model.startswith(("-", "!", "@")) or any(c.isspace() for c in model):
            raise ValueError("请检查 IA_MODEL 中的模型 ID")
        if provider is DEEPSEEK and model == BAILIAN.model:
            raise ValueError("DeepSeek 直连请将 IA_MODEL 改为 deepseek-flash 或留空")

        base = (os.getenv("IA_PI_BASE_URL", "").strip() or provider.base_url).rstrip("/")
        try:
            parsed = urlsplit(base)
            host = (parsed.hostname or "").rstrip(".")
            port = parsed.port
        except ValueError:
            raise ValueError("请检查 IA_PI_BASE_URL 地址") from None
        local = host in {"localhost", "127.0.0.1", "::1"}
        if (not host or parsed.username is not None or parsed.query or parsed.fragment
                or "\\" in base or any(c.isspace() for c in base)
                or not (parsed.scheme == "https" or (local and parsed.scheme == "http"))):
            raise ValueError("IA_PI_BASE_URL 需要可信 HTTPS 地址，HTTP 仅限本机测试")

        # An old .env may still contain the other provider's URL. Never forward
        # a direct DeepSeek key there. Keep trusted Bailian gateways compatible.
        if not local:
            if provider is DEEPSEEK:
                paths = {"", "/v1"}
                if host != "api.deepseek.com" or port not in (None, 443) or parsed.path not in paths:
                    raise ValueError("DeepSeek 直连请清空 IA_PI_BASE_URL，使用官方默认地址")
            elif host == "deepseek.com" or host.endswith(".deepseek.com"):
                raise ValueError("IA_PI_BASE_URL 指向 DeepSeek，请检查 IA_PROVIDER 或清空该地址")
        return cls(provider.key_name, key, base, model)


# The gateway diagnostic may contain private headers, URLs or request IDs. Only
# these fixed categories and their user-facing descriptions can leave the Worker.
PROVIDER_ERRORS = {
    "Arrearage": "百炼返回 Arrearage，请检查账号欠费状态和密钥所属账号，服务恢复后再发送。",
    "InsufficientBalance": "模型服务余额不足，请检查所选平台的账户余额。",
    "InvalidApiKey": "模型服务拒绝了密钥，请检查 Worker 中所选平台的 API Key。",
    "ModelNotFound": "模型不可用，请检查模型 ID、接入地域和账号授权。",
    "RateLimit": "模型服务限流，请稍后再发送。",
}


def failure_code(message: str) -> str | None:
    detail = message[:4096]
    for code in ("Arrearage", "InsufficientBalance", "InvalidApiKey", "ModelNotFound"):
        if re.search(r"\b" + code + r"\b", detail, re.IGNORECASE):
            return code
    status = re.match(r"\s*(?:HTTP\s+)?(401|429)\b", detail, re.IGNORECASE)
    if status:
        return {"401": "InvalidApiKey", "429": "RateLimit"}[status[1]]
    return None
