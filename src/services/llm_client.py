"""通过官方 anthropic SDK 调用兼容 Anthropic Messages API 的模型服务（默认 DeepSeek）。

只负责一次同步请求和错误归类，不含任何 Qt 代码；调用方放在后台线程执行。
错误信息只给出原因分类，不回显服务端返回内容，避免把密钥或请求细节打进日志。
"""

from __future__ import annotations

from concurrent.futures import CancelledError
from typing import Any, Callable, Optional, Sequence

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
        # 部分兼容网关不认识 thinking 或 tools 参数，被拒一次后自动降级，不再重复发送。
        self._send_thinking = True
        self._supports_tools = True

    @property
    def supports_tools(self):
        return self._supports_tools

    def _sdk_client(self):
        if self._client is None:
            anthropic = _sdk()
            if anthropic is None:
                raise LLMError("缺少 anthropic 依赖，请运行 pip install -r requirements.txt")
            # 显式传入地址和密钥，不受本机 ANTHROPIC_* 环境变量影响；桌宠场景重试一次足够。
            self._client = anthropic.Anthropic(**self._client_options, max_retries=1)
        return self._client

    def _create(self, system, messages, *, tools=None, max_tokens=None, cancelled=None):
        options: dict[str, Any] = {}
        if self._send_thinking:
            options["thinking"] = {"type": "disabled"}
        if tools and self._supports_tools:
            options["tools"] = list(tools)
        client = self._sdk_client()
        # 首次加载 SDK、工具执行和兼容性重试之间都可能收到停止请求。
        if cancelled and cancelled():
            raise CancelledError
        return client.messages.create(
            model=self.model,
            max_tokens=max_tokens or self.max_tokens,
            system=system,
            messages=messages,
            **options,
        )

    def _call_with_fallback(self, system, messages, *, tools=None, max_tokens=None, cancelled=None):
        try:
            # 每次只去掉一个不兼容的参数，最多降级两次。
            while True:
                try:
                    return self._create(system, messages, tools=tools, max_tokens=max_tokens, cancelled=cancelled)
                except CancelledError:
                    raise
                except Exception as exc:
                    if cancelled and cancelled():
                        raise CancelledError from None
                    sdk = _sdk()
                    if sdk is None or not isinstance(exc, sdk.BadRequestError):
                        raise
                    if self._send_thinking:
                        self._send_thinking = False
                    elif tools and self._supports_tools:
                        self._supports_tools = False
                    else:
                        raise
        except (LLMError, CancelledError):
            raise
        except Exception as exc:  # SDK 与网络层的所有异常统一转成可展示的原因
            raise LLMError(_describe_error(exc)) from None

    @staticmethod
    def _extract_text(response) -> str:
        return "".join(
            getattr(block, "text", "")
            for block in (getattr(response, "content", None) or ())
            if getattr(block, "type", "") == "text"
        ).strip()

    @staticmethod
    def _extract_tool_uses(response) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        for block in getattr(response, "content", None) or ():
            if getattr(block, "type", "") != "tool_use":
                continue
            call_id = str(getattr(block, "id", "") or "").strip()
            name = str(getattr(block, "name", "") or "").strip()
            raw_input = getattr(block, "input", None)
            args = raw_input if isinstance(raw_input, dict) else {}
            if call_id and name:
                calls.append({"id": call_id, "name": name, "input": args})
        return calls

    @staticmethod
    def _serialize_assistant_blocks(response) -> list[dict[str, Any]]:
        serialized: list[dict[str, Any]] = []
        for block in getattr(response, "content", None) or ():
            kind = getattr(block, "type", "")
            if kind == "text":
                text = getattr(block, "text", "")
                if text:
                    serialized.append({"type": "text", "text": text})
            elif kind == "tool_use":
                call_id = str(getattr(block, "id", "") or "").strip()
                name = str(getattr(block, "name", "") or "").strip()
                raw_input = getattr(block, "input", None)
                args = raw_input if isinstance(raw_input, dict) else {}
                if call_id and name:
                    serialized.append({"type": "tool_use", "id": call_id, "name": name, "input": args})
        return serialized

    def complete(self, system: str, messages: list[dict[str, Any]], *, cancelled=None) -> str:
        response = self._call_with_fallback(system, messages, cancelled=cancelled)
        text = self._extract_text(response)
        if not text:
            raise LLMError("模型没有返回文字内容")
        return text

    def complete_with_tools(
        self,
        system: str,
        messages: list[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]],
        execute_tool: Callable[[str, dict[str, Any]], tuple[bool, str, str]],
        max_rounds: int = 5,
        on_tool_start: Optional[Callable[[str, dict[str, Any]], None]] = None,
        on_tool_done: Optional[Callable[[str, bool, str], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """执行带工具调用的多轮对话；返回 (最终回复文本, 工具执行回执列表)。

        execute_tool(name, args) 返回 (ok, short_summary, tool_result_content)。
        """
        if not tools or not self._supports_tools:
            return self.complete(system, messages, cancelled=cancelled), []

        # 工具调用与搜索总结需要更大的输出空间，保底 1024 token。
        effective_max_tokens = max(self.max_tokens, 1024)
        working_messages: list[dict[str, Any]] = list(messages)
        events: list[dict[str, Any]] = []
        rounds = max(1, int(max_rounds))

        for round_index in range(rounds + 1):
            round_tools = tools if (round_index < rounds and self._supports_tools) else None
            response = self._call_with_fallback(
                system, working_messages, tools=round_tools, max_tokens=effective_max_tokens, cancelled=cancelled
            )
            if cancelled and cancelled():
                raise CancelledError
            tool_uses = self._extract_tool_uses(response) if round_tools else []
            if not tool_uses:
                text = self._extract_text(response)
                if not text:
                    raise LLMError("模型没有返回文字内容")
                return text, events

            assistant_blocks = self._serialize_assistant_blocks(response)
            if not assistant_blocks:
                raise LLMError("模型工具调用响应为空")
            working_messages.append({"role": "assistant", "content": assistant_blocks})

            tool_results: list[dict[str, Any]] = []
            for call in tool_uses:
                name = call["name"]
                args = call["input"]
                if on_tool_start is not None:
                    on_tool_start(name, args)
                try:
                    ok, summary, content = execute_tool(name, args)
                except CancelledError:
                    raise
                except Exception as exc:
                    ok, summary, content = False, f"{name} 执行失败", f"工具执行异常：{type(exc).__name__}"
                events.append({"tool": name, "ok": bool(ok), "summary": str(summary)})
                if on_tool_done is not None:
                    on_tool_done(name, bool(ok), str(summary))
                result_block: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": call["id"],
                    "content": str(content),
                }
                if not ok:
                    result_block["is_error"] = True
                tool_results.append(result_block)
            working_messages.append({"role": "user", "content": tool_results})

        raise LLMError("模型连续调用工具过多，未生成最终回答")
