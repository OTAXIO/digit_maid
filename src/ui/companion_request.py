"""一次模型请求。网络在后台执行，桌面工具排回创建此对象的 Qt 主线程。"""

from __future__ import annotations

import threading
from concurrent.futures import CancelledError, Future

from PyQt6.QtCore import QObject, pyqtSignal

from src.services.llm_client import LLMError


class CompanionRequest(QObject):
    """取消只影响当前轮，已完成的工具回执仍交给聊天窗口。"""

    progress = pyqtSignal(object, str)
    finished = pyqtSignal(object, object, str)
    _invoke = pyqtSignal(object, object)

    def __init__(self, client, runtime, messages, prompt, *, from_user, use_tools):
        # 不挂到桌宠窗口上。关闭窗口时网络请求可能尚未返回。
        super().__init__()
        self.client = client
        self.runtime = runtime
        self.messages = messages
        self.prompt = prompt
        self.from_user = from_user
        self.use_tools = use_tools
        self.events = []
        self.game = None
        self._played = False
        self._cancelled = threading.Event()
        self._pending = None
        self._invoke.connect(self._on_ui)

    @property
    def content(self):
        return self.messages[-1]["content"]

    def start(self):
        threading.Thread(target=self._run, name="companion-llm", daemon=True).start()

    def cancel(self):
        self._cancelled.set()
        pending = self._pending
        if pending is not None:
            pending.cancel()

    def _check(self):
        if self._cancelled.is_set():
            raise CancelledError

    def _on_ui(self, fn, result):
        if not result.set_running_or_notify_cancel():
            return
        try:
            # 等待 Qt 调度期间，用户可能已经停止了这一轮。
            self._check()
            result.set_result(fn())
        except Exception as exc:
            result.set_exception(exc)

    def _on_start(self, name, _args):
        self._check()
        self.progress.emit(self, self.runtime.status_label_for(name))

    def _execute(self, name, args):
        self._check()

        def execute():
            game = args.get("game") if name == "play_game" and isinstance(args, dict) else None
            move = game == "rps" or (game == "guess" and args.get("operation") != "status")
            if move and self._played:
                ok = False
                summary = detail = "本轮已经走过一步，请等博士下一次出招。"
            else:
                ok, summary, detail = self.runtime.execute(name, args, cancelled=self._cancelled.is_set)
                if ok and game in ("guess", "rps"):
                    self.game = game
                    self._played |= move
            self.events.append({"tool": name, "ok": ok, "summary": summary})
            return ok, summary, detail

        if not self.runtime.requires_ui_thread(name):
            return execute()
        result = self._pending = Future()
        try:
            self._check()
            self._invoke.emit(execute, result)
            return result.result()
        finally:
            self._pending = None

    def _on_done(self, _name, _ok, _summary):
        self._check()
        self.progress.emit(self, "正在整理回答……")

    def _run(self):
        try:
            self._check()
            if self.use_tools:
                raw, events = self.client.complete_with_tools(
                    self.prompt, self.messages, tools=self.runtime.anthropic_tools,
                    execute_tool=self._execute, max_rounds=5,
                    on_tool_start=self._on_start, on_tool_done=self._on_done,
                    cancelled=self._cancelled.is_set,
                )
                if events:
                    self.events = events
            else:
                raw = self.client.complete(self.prompt, self.messages, cancelled=self._cancelled.is_set)
            error = ""
        except CancelledError:
            return
        except LLMError as exc:
            raw, error = None, str(exc)
        except Exception as exc:
            raw, error = None, f"请求失败：{type(exc).__name__}"
        if not self._cancelled.is_set():
            self.finished.emit(self, raw, error)
