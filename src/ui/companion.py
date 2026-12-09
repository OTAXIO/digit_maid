"""AI 陪伴调度：后台线程请求模型，结果回到 UI 线程后用气泡说话并播放动作。

主动搭话由一个每分钟检查一次的计时器驱动：到达随机化的间隔、不在安静时段、
桌宠空闲且没有其他气泡时才开口。请求失败只记录原因，不打断用户。
"""

from __future__ import annotations

import random
import threading
import time
from datetime import datetime

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from src.config.base import ConfigError
from src.config.loader import DEFAULT_AI_CONFIG, load_ai_config
from src.domain.companion import (
    ACTION_CHOICES,
    CompanionContext,
    ConversationMemory,
    build_system_prompt,
    in_quiet_hours,
    parse_reply,
    wrap_user_message,
)
from src.function.todo_store import _get_app_data_dir, load_todo_items_by_date
from src.services.llm_client import LLMClient, LLMError
from src.services.secret_store import LLM_API_KEY, CredentialError, delete_secret, load_secret, save_secret

SPEAKER = "维维美"
# 这些动作本身就是持续状态，播完不必回到 idle；其余动作按单次播放。
LOOPING_REPLY_ACTIONS = {"sit", "sleep"}
# 桌宠处于这些动作时才允许被 AI 改动作，避免打断走动、下落、隐藏等流程。
INTERRUPTIBLE_ACTIONS = {"idle", "sit", "sleep", "think", "talk", "interact", "special", "sweat"}


class CompanionManager(QObject):
    _finished = pyqtSignal(int, str, object, str, bool)  # 请求编号、用户消息、模型原文、错误、是否用户发起
    reply_presented = pyqtSignal(object)

    CHECK_INTERVAL_MS = 60_000

    def __init__(self, maid_window, *, config=None, client_factory=LLMClient, data_dir=None, clock=datetime.now):
        super().__init__(maid_window)
        self.maid = maid_window
        self._client_factory = client_factory
        self._data_dir = data_dir
        self._clock = clock
        self._client = None
        self._busy = False
        self._stopped = False
        self._request_id = 0
        self.last_error = None
        self.memory = ConversationMemory()
        if config is None:
            try:
                config = load_ai_config()
            except ConfigError as exc:
                print(f"读取 AI 配置失败，AI 对话保持关闭: {exc}")
                config = dict(DEFAULT_AI_CONFIG, enabled=False)
        self.config = config
        self.choices = self._available_choices()
        self.system_prompt = build_system_prompt(config.get("persona", ""), self.choices)
        self._last_interaction = time.monotonic()
        self._next_proactive_at = None
        self._finished.connect(self._on_finished)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._on_tick)
        if config.get("enabled"):
            self._connect(load_secret(self._resolve_data_dir(), LLM_API_KEY))

    # ---------- 状态 ----------
    @property
    def available(self):
        return self._client is not None and not self._stopped

    @property
    def is_busy(self):
        return self._busy

    @property
    def status(self):
        if not self.config.get("enabled"):
            return "已在 private.yaml 中关闭"
        if self._client is None:
            return self.last_error or "未设置密钥"
        return f"已连接 {self.config['model']}"

    def _resolve_data_dir(self):
        return self._data_dir if self._data_dir is not None else _get_app_data_dir()

    def _available_choices(self):
        library = getattr(self.maid, "sprite_library", None)
        actions = (getattr(self.maid, "anim_cfg", None) or {}).get("actions", {})
        choices = {}
        for name, description in ACTION_CHOICES.items():
            assets = str(actions.get(name, ""))
            names = [part.strip() for part in assets.split(",") if part.strip()]
            if library is None or any(library.available(part) for part in names):
                choices[name] = description
        return choices or {"idle": ACTION_CHOICES["idle"]}

    def _connect(self, api_key):
        if not api_key:
            self.last_error = "未设置密钥"
            return False
        try:
            self._client = self._client_factory(
                api_key,
                base_url=self.config["base_url"],
                model=self.config["model"],
                max_tokens=self.config["max_tokens"],
                timeout=self.config["timeout_seconds"],
            )
        except LLMError as exc:
            self._client = None
            self.last_error = str(exc)
            print(f"AI 对话不可用: {exc}")
            return False
        self.last_error = None
        self._schedule_proactive()
        self.timer.start(self.CHECK_INTERVAL_MS)
        return True

    def set_api_key(self, api_key):
        """保存到本机加密存储并立即启用；返回 (是否成功, 提示)。"""
        try:
            save_secret(self._resolve_data_dir(), LLM_API_KEY, api_key)
        except CredentialError as exc:
            return False, str(exc)
        if not self.config.get("enabled"):
            return True, "密钥已保存，但 private.yaml 里 ai.enabled 为 false，改为 true 后重启生效。"
        if self._connect(api_key.strip()):
            return True, "密钥已保存在本机加密存储，可以和本小姐聊天了。"
        return False, self.last_error or "密钥已保存，但连接失败"

    def clear_api_key(self):
        delete_secret(self._resolve_data_dir(), LLM_API_KEY)
        self._client = None
        self.timer.stop()
        self.memory.clear()
        self.last_error = "未设置密钥"

    def stop(self):
        self._stopped = True
        self.timer.stop()

    def note_interaction(self):
        self._last_interaction = time.monotonic()

    # ---------- 请求 ----------
    def ask(self, text):
        text = (text or "").strip()
        if not text or not self.available or self._busy:
            return False
        self.note_interaction()
        self._schedule_proactive()
        if self._pet_can_act():
            self.maid.play_action("think", force_loop=True)
        self.maid.dialogue_system.say("嗯……让本小姐想想。", duration_ms=30000)
        return self._send(text)

    def speak_proactively(self):
        if not self.available or self._busy:
            return False
        return self._send(None)

    def _send(self, user_text):
        content = wrap_user_message(self._collect_context(), user_text)
        messages = self.memory.messages_with(content)
        self._busy = True
        self._request_id += 1
        worker = threading.Thread(
            target=self._run_request,
            args=(self._request_id, self._client, content, messages, user_text is not None),
            name="companion-llm",
            daemon=True,
        )
        worker.start()
        return True

    def _run_request(self, request_id, client, content, messages, from_user):
        try:
            raw, error = client.complete(self.system_prompt, messages), ""
        except LLMError as exc:
            raw, error = None, str(exc)
        except Exception as exc:  # 线程里的未知异常也必须回到 UI 线程解除 busy
            raw, error = None, f"请求失败：{type(exc).__name__}"
        self._finished.emit(request_id, content, raw, error, from_user)

    def _on_finished(self, request_id, content, raw, error, from_user):
        if request_id != self._request_id:
            return
        self._busy = False
        if self._stopped:
            return
        if raw is None:
            # 主动搭话失败只记录，不打扰用户；用户提问失败要给出原因。
            self.last_error = error
            print(f"AI 回复失败: {error}")
            if from_user:
                self.maid.dialogue_system.show_message(SPEAKER, f"唔，没听清……（{self.last_error}）", duration_ms=5000)
                self._settle_after_thinking()
            return
        self.last_error = None
        self.memory.record(content, raw)
        reply = parse_reply(raw, self.choices)
        self._present(reply)

    def _present(self, reply):
        duration = min(15000, max(4000, 2500 + 160 * len(reply.say)))
        self.maid.dialogue_system.say(reply.say, duration_ms=duration)
        if reply.action and reply.action != "idle" and self._pet_can_act():
            self.maid.play_action(reply.action, force_loop=reply.action in LOOPING_REPLY_ACTIONS)
        else:
            self._settle_after_thinking()
        self.reply_presented.emit(reply)

    def _settle_after_thinking(self):
        if getattr(self.maid, "current_action", None) == "think" and self._pet_can_act():
            self.maid.play_action("idle")

    # ---------- 情境 ----------
    def _collect_context(self):
        now = self._clock()
        today_items, overdue, other_unfinished = [], [], 0
        if self.config.get("share_todos", True):
            try:
                items_by_date = load_todo_items_by_date()
            except Exception:  # 读待办失败不影响聊天
                items_by_date = {}
            today_key = now.date().isoformat()
            for date_key, items in items_by_date.items():
                for item in items:
                    if item.get("completed"):
                        continue
                    label = f"{item['ddl']} {item['text']}".strip() if item.get("ddl") else item["text"]
                    if date_key == today_key:
                        today_items.append(label)
                        if item.get("ddl") and item["ddl"] < now.strftime("%H:%M"):
                            overdue.append(label)
                    elif date_key < today_key:
                        overdue.append(f"{date_key} {label}")
                    else:
                        other_unfinished += 1
        return CompanionContext(
            now=now,
            todos_today=tuple(today_items),
            unfinished_count=other_unfinished,
            overdue=tuple(overdue),
            idle_minutes=int((time.monotonic() - self._last_interaction) // 60),
            pet_action=str(getattr(self.maid, "current_action", "idle")),
            todos_shared=bool(self.config.get("share_todos", True)),
        )

    # ---------- 主动搭话 ----------
    def _schedule_proactive(self):
        minutes = self.config.get("proactive_minutes", 0)
        if not minutes:
            self._next_proactive_at = None
            return
        # 加入抖动，避免像闹钟一样准点出现。
        self._next_proactive_at = time.monotonic() + minutes * 60 * random.uniform(0.7, 1.3)

    def _pet_can_act(self):
        maid = self.maid
        if getattr(maid, "is_dying", False) or getattr(maid, "_edge_hidden", False):
            return False
        for flag in ("_is_dragging", "_left_button_down", "_keyboard_control_mode",
                     "_custom_scale_adjusting", "_is_falling"):
            if getattr(maid, flag, False):
                return False
        menu_active = getattr(maid, "_is_menu_ui_active", None)
        if menu_active is not None and menu_active():
            return False
        panel_open = getattr(maid, "_is_todo_panel_effectively_open", None)
        if panel_open is not None and panel_open():
            return False
        return getattr(maid, "current_action", "idle") in INTERRUPTIBLE_ACTIONS

    def _on_tick(self):
        if self._next_proactive_at is None or not self.available or self._busy:
            return
        if time.monotonic() < self._next_proactive_at:
            return
        if in_quiet_hours(self._clock(), self.config.get("quiet_hours", "")):
            return
        if getattr(self.maid.dialogue_system, "current_bubble", None) is not None or not self._pet_can_act():
            return
        self._schedule_proactive()
        self.speak_proactively()
