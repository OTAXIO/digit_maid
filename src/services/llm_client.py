"""通过官方 anthropic SDK 调用兼容 Anthropic Messages API 的模型服务（默认 DeepSeek）。

只负责一次同步请求和错误归类，不含任何 Qt 代码；调用方放在后台线程执行。
错误信息只给出原因分类，不回显服务端返回内容，避免把密钥或请求细节打进日志。
"""

from __future__ import annotations

from typing import Any, Optional

_anthropic = None


def _sdk():
    """首次用到时才导入 SDK：import anthropic 约需 2 秒，放在模块顶层会拖慢桌宠启动。

    函数里的 import 语句 PyInstaller 同样能扫描到，打包不受影响；缺失时 AI 功能报错但桌宠照常运行。
    """
    global _anthropic
    if _anthropic is None:
        try:
            import anthropic
        except ImportError:  # pragma: no cover - 取决于安装环境
            return None
        _anthropic = anthropic
    return _anthropic


class LLMError(RuntimeError):
    pass


def _describe_error(exc: Exception) -> str:
    anthropic = _sdk()
    if anthropic is None:
        return f"请求失败：{type(exc).__name__}"
    if isinstance(exc, anthropic.AuthenticationError):
        return "密钥无效或已过期，请在菜单里重新设置 AI 密钥"
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "当前密钥无权使用该模型"
    if isinstance(exc, anthropic.NotFoundError):
        return "接口地址或模型名不存在，请检查 private.yaml 的 ai 段"
    if isinstance(exc, anthropic.RateLimitError):
        return "请求太频繁，稍后再试"
    if isinstance(exc, anthropic.APITimeoutError):
        return "请求超时，网络可能不太好"
    if isinstance(exc, anthropic.APIConnectionError):
        return "连不上模型服务，请检查网络或接口地址"
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code == 402:
            return "账户余额不足"
        if exc.status_code >= 500:
            return f"模型服务暂时不可用（{exc.status_code}）"
        return f"模型服务拒绝了请求（{exc.status_code}）"
    return f"请求失败：{type(exc).__name__}"


class LLMClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        model: str,
        max_tokens: int = 400,
        timeout: float = 30,
        sdk_client: Optional[Any] = None,
    ):
        # SDK 客户端在第一次请求时（后台线程里）才创建，避免启动时在界面线程导入 SDK。
        self._client = sdk_client
        self._client_options = {"api_key": api_key, "base_url": base_url, "timeout": timeout}
        self.model = model
        self.max_tokens = max_tokens
        # 桌宠只需要一两句短回复：默认关闭思考模式以降低延迟和费用。
        # 部分兼容网关不认识 thinking 参数，被拒一次后就不再发送。
        self._send_thinking = True

    def _sdk_client(self):
        if self._client is None:
            anthropic = _sdk()
            if anthropic is None:
                raise LLMError("缺少 anthropic 依赖，请运行 pip install -r requirements.txt")
            # 显式传入地址和密钥，不受本机 ANTHROPIC_* 环境变量影响；桌宠场景重试一次足够。
            self._client = anthropic.Anthropic(**self._client_options, max_retries=1)
        return self._client

    def _create(self, system, messages):
        options = {"thinking": {"type": "disabled"}} if self._send_thinking else {}
        return self._sdk_client().messages.create(
            model=self.model, max_tokens=self.max_tokens, system=system, messages=messages, **options)

    def complete(self, system: str, messages: list[dict[str, str]]) -> str:
        try:
            try:
                response = self._create(system, messages)
            except Exception as exc:
                if not (self._send_thinking and _sdk() is not None and isinstance(exc, _sdk().BadRequestError)):
                    raise
                self._send_thinking = False
                response = self._create(system, messages)
        except LLMError:
            raise
        except Exception as exc:  # SDK 与网络层的所有异常统一转成可展示的原因
            raise LLMError(_describe_error(exc)) from None
        # 只取文字块；兼容服务可能附带 thinking 等其他类型的块。
        text = "".join(
            getattr(block, "text", "") for block in response.content if getattr(block, "type", "") == "text"
        ).strip()
        if not text:
            raise LLMError("模型没有返回文字内容")
        return text
