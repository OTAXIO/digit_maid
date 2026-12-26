"""Notion 同步调度：定时在后台线程跑一轮同步，结果回到 UI 线程再写本地待办。

待办面板打开时不同步，也不改写本地文件：面板持有内存副本，关闭时会整体保存，
此时改文件会被覆盖并在下一轮被误判为本地删除。面板关闭后立即补一轮。
"""

import threading

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from src.config.base import ConfigError
from src.config.loader import DEFAULT_NOTION_SYNC_CONFIG, load_notion_sync_config
from src.function.notion_sync import (
    apply_pending_local_ops, load_state, local_modified_at, run_sync_round, save_state,
)
from src.function.todo_store import _get_app_data_dir, load_todo_items_by_date
from src.services.notion_client import NotionClient, NotionError, TodoPropertyMapper
from src.services.secret_store import NOTION_TOKEN, load_secret


class NotionSyncManager(QObject):
    round_finished = pyqtSignal(object)
    PANEL_CLOSED_DELAY_MS = 1500

    def __init__(self, maid_window, *, config=None, token=None, client_factory=NotionClient):
        super().__init__(maid_window)
        self.maid_window = maid_window
        self._stopped = False
        self._running = False
        self._last_error = None
        self.last_status = "未启用"
        if config is None:
            try:
                config = load_notion_sync_config()
            except ConfigError as exc:
                print(f"读取 Notion 同步配置失败，同步保持关闭: {exc}")
                config = dict(DEFAULT_NOTION_SYNC_CONFIG)
        self.config = config
        self.enabled = bool(config.get("enabled"))
        if not self.enabled:
            return
        token = token or load_secret(_get_app_data_dir(), NOTION_TOKEN)
        if not token:
            self.enabled = False
            self.last_status = "缺少令牌"
            print(f"Notion 同步已开启但未找到令牌：运行 python -m src.services.notion_setup，或设置环境变量 {NOTION_TOKEN.env_var}")
            return
        self._client = client_factory(token)
        self._mapper = TodoPropertyMapper(config["title_property"], config["date_property"], config["done_property"])
        self.round_finished.connect(self._on_round_finished)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.request_sync)
        self.timer.start(int(config["interval_minutes"]) * 60_000)
        QTimer.singleShot(3000, self.request_sync)

    def _panel_open(self):
        checker = getattr(self.maid_window, "_is_todo_panel_effectively_open", None)
        return bool(checker()) if checker is not None else False

    def on_todo_panel_closed(self):
        if self.enabled and not self._stopped:
            QTimer.singleShot(self.PANEL_CLOSED_DELAY_MS, self.request_sync)

    def request_sync(self):
        if not self.enabled or self._stopped or self._running or self._panel_open():
            return
        state = load_state(self.config["database_id"])
        # 上一轮遗留的远端变化必须先落盘，否则本轮会把它们当作本地删除。
        if not apply_pending_local_ops(state):
            self._report_error("同步结果写入本地待办失败，稍后重试")
            return
        local_items = load_todo_items_by_date()
        self._running = True
        threading.Thread(
            target=self._run_round, args=(state, local_items, local_modified_at()),
            name="notion-sync", daemon=True,
        ).start()

    def _run_round(self, state, local_items, local_mtime):
        try:
            new_state, stats = run_sync_round(self._client, self._mapper, state, local_items, local_mtime)
            save_state(new_state)
            self.round_finished.emit(("ok", stats))
        except NotionError as exc:
            self.round_finished.emit(("error", str(exc)))
        except Exception as exc:  # 后台线程不能抛到 Qt 事件循环
            self.round_finished.emit(("error", f"同步出现意外错误：{exc!r}"))

    def _on_round_finished(self, result):
        self._running = False
        if self._stopped:
            return
        kind, payload = result
        if kind == "error":
            self._report_error(payload)
            return
        self._last_error = None
        if payload["local"] and not self._panel_open():
            state = load_state(self.config["database_id"])
            if apply_pending_local_ops(state):
                reminder = getattr(self.maid_window, "todo_reminder_manager", None)
                if reminder is not None:
                    reminder.refresh_desktop_guard()
        self.last_status = (
            f"已同步：新建 {payload['created']}，更新 {payload['updated']}，"
            f"删除 {payload['trashed']}，本地变化 {payload['local']}"
        )
        if any(payload.values()):
            print(f"Notion {self.last_status}")

    def _report_error(self, message):
        self.last_status = message
        print(f"Notion 同步失败: {message}")
        # 同一错误只提示一次，网络持续不可用时不反复打扰。
        if message != self._last_error:
            self._last_error = message
            dialogue = getattr(self.maid_window, "dialogue_system", None)
            if dialogue is not None:
                dialogue.show_message("Notion 同步失败", message)

    def stop(self):
        self._stopped = True
        timer = getattr(self, "timer", None)
        if timer is not None:
            timer.stop()
