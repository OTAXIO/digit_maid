"""AI 陪伴调度：后台线程请求模型，结果回到 UI 线程后用气泡说话并播放动作。

主动搭话由一个每分钟检查一次的计时器驱动：到达随机化的间隔、不在安静时段、
桌宠空闲且没有其他气泡时才开口。请求失败只记录原因，不打断用户。
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import replace
from datetime import datetime

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor

from src.config.base import ConfigError
from src.config.loader import DEFAULT_AI_CONFIG, load_agent_prompt, load_ai_config
from src.domain.companion import (
    ACTION_CHOICES,
    BUBBLE_MAX_SAY_CHARS,
    CompanionContext,
    CompanionReply,
    ConversationMemory,
    MAX_SAY_CHARS,
    USER_MAX_SAY_CHARS,
    WALK_TARGET_ACTIONS,
    build_system_prompt,
    in_quiet_hours,
    parse_reply,
    wrap_user_message,
)
from src.domain.companion_tools import build_tools_prompt_section
from src.function.todo_store import _get_app_data_dir, load_todo_items_by_date
from src.services.llm_client import LLMClient, LLMError
from src.services.secret_store import LLM_API_KEY, CredentialError, delete_secret, load_secret, save_secret
from src.ui.companion_tools import CompanionToolRuntime
from src.ui.pet_activities import FocusTimer, PetShow

SPEAKER = "维维美"
# 这些动作本身就是持续状态，播完不必回到 idle；其余动作按单次播放。
LOOPING_REPLY_ACTIONS = {"sit", "sleep"}
# 不是动画名的选择项都用 move 动画：walk 是桌宠自带的散步（起点附近来回走），
# go_* 和 come 走到具体位置后站定。
ACTION_ASSETS = dict.fromkeys(WALK_TARGET_ACTIONS | {"walk"}, "move")
# 桌宠处于这些动作时才允许被 AI 改动作，避免打断走动、下落、隐藏等流程。
# move 是闲置散步，可以打断；下落、拖动、贴边隐藏另有标志位判断。
INTERRUPTIBLE_ACTIONS = (set(ACTION_CHOICES) - WALK_TARGET_ACTIONS - {"walk"}) | {"move"}


class CompanionManager(QObject):
    _finished = pyqtSignal(int, str, object, str, bool, object)  # 请求编号、用户消息、模型原文、错误、是否用户发起、工具回执
    _ui_call_requested = pyqtSignal(object)  # 后台线程向 UI 线程调度同步调用
    reply_presented = pyqtSignal(object, bool)  # 回复、是否回应用户
    request_failed = pyqtSignal(str)
    busy_changed = pyqtSignal(bool)
    tool_status_changed = pyqtSignal(str)  # 当前工具执行进度文案；空串表示已结束
    tool_events_recorded = pyqtSignal(object)  # 本轮工具执行回执列表

    CHECK_INTERVAL_MS = 60_000

    def __init__(self, maid_window, *, config=None, client_factory=LLMClient, data_dir=None, clock=datetime.now,
                 autonomy=True, tool_runtime=None):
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
        self.pet_show = PetShow(self)
        self.focus = FocusTimer(self)
        self.focus.elapsed.connect(self._on_timer_elapsed)
        self.tool_runtime = tool_runtime or CompanionToolRuntime(
            self.maid,
            config=self.config,
            run_on_ui_thread=self._invoke_on_ui_thread,
            pet_show=self.pet_show,
            focus_timer=self.focus,
        )
        # 角色设定来自 config/agent.md（可编辑），个人补充来自 private.yaml 的 ai.persona。
        agent_text = load_agent_prompt()
        extra_persona = config.get("persona", "")
        self.stickers = config.get("stickers", True)
        self.proactive_system_prompt = build_system_prompt(agent_text, extra_persona, self.choices, stickers=False)
        self.chat_only_prompt = build_system_prompt(
            agent_text, extra_persona, self.choices, stickers=self.stickers,
            tools_section="本轮无法调用工具。只能聊天和做单个动作，不要声称已执行其他操作。")
        tools_section = build_tools_prompt_section(
            self.tool_runtime.enabled_specs,
            confirm_todo_delete=self.tool_runtime.confirm_todo_delete,
        )
        self.system_prompt = build_system_prompt(
            agent_text, extra_persona, self.choices, tools_section=tools_section, stickers=self.stickers)
        # 对话模式（屏幕中央输入条打开）期间暂停自主行动，避免抢话。
        self.chat_mode = False
        # 菜单「设置 → AI 设置」里的自主行动开关；关闭后只在主人说话时回应。
        self.autonomy = bool(autonomy)
        self._last_interaction = time.monotonic()
        self._last_spoke_at = None  # 上次自主开口的时间（monotonic）
        self._next_proactive_at = None
        self._finished.connect(self._on_finished)
        self._ui_call_requested.connect(self._run_ui_call)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._on_tick)
        if config.get("enabled"):
            self._connect(load_secret(self._resolve_data_dir(), LLM_API_KEY))

    # ---------- 状态 ----------
    @property
    def available(self):
        return self._client is not None and not self._stopped

    @property
    def supports_tools(self):
        return (hasattr(self._client, "complete_with_tools")
                and getattr(self._client, "supports_tools", True))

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
            assets = str(actions.get(ACTION_ASSETS.get(name, name), ""))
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
        self.pet_show.stop(restore=False)
        self.focus.stop()

    def _on_timer_elapsed(self, message):
        if self._stopped:
            return
        self.maid.dialogue_system.show_message("倒计时", message, duration_ms=12000)
        self.tool_events_recorded.emit([{"ok": True, "summary": message, "tool": "focus_timer"}])
        if not self.is_busy and not self.pet_show.active and "cheer" in self.choices and self._pet_can_act():
            self.maid.play_action("cheer", force_loop=False)

    def note_interaction(self):
        self._last_interaction = time.monotonic()

    def set_chat_mode(self, enabled):
        self.chat_mode = bool(enabled)
        self.note_interaction()
        if not enabled:
            self._schedule_proactive()

    def set_autonomy(self, enabled):
        self.autonomy = bool(enabled)
        if self.autonomy:
            self._schedule_proactive()

    def _set_busy(self, busy):
        self._busy = busy
        self.busy_changed.emit(busy)

    # ---------- 请求 ----------
    def ask(self, text):
        text = (text or "").strip()
        if not text or not self.available or self._busy:
            return False
        self.note_interaction()
        self._schedule_proactive()
        if not self.pet_show.active and self._pet_can_act():
            self.maid.play_action("think", force_loop=True)
        return self._send(text)

    def speak_proactively(self):
        if not self.available or self._busy:
            return False
        return self._send(None)

    def _send(self, user_text):
        content = wrap_user_message(self._collect_context(), user_text)
        if user_text is not None and self.supports_tools:
            if self.pet_show.active or self.focus.active:
                activities = [self.pet_show.status(), self.focus.status() if self.focus.active else ""]
                content = "[当前活动] " + "，".join(filter(bool, activities)) + "\n" + content
        messages = self.memory.messages_with(content)
        self._set_busy(True)
        self._request_id += 1
        worker = threading.Thread(
            target=self._run_request,
            args=(self._request_id, self._client, content, messages, user_text is not None),
            name="companion-llm",
            daemon=True,
        )
        worker.start()
        return True

    def _invoke_on_ui_thread(self, fn):
        if threading.current_thread() is threading.main_thread():
            return fn()
        if self._stopped:
            raise RuntimeError("桌宠已关闭")
        done = threading.Event()
        box = {}
        self._ui_call_requested.emit((fn, done, box))
        while not done.wait(0.05):
            if self._stopped:
                raise RuntimeError("桌宠已关闭")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def _run_ui_call(self, payload):
        fn, done, box = payload
        try:
            if self._stopped:
                raise RuntimeError("桌宠已关闭")
            # 保持工具运行时指向最新的 maid 实例（方便测试替换 self.maid）。
            self.tool_runtime.maid = self.maid
            box["result"] = fn()
        except Exception as exc:
            box["error"] = exc
        finally:
            done.set()

    def _run_request(self, request_id, client, content, messages, from_user):
        tool_events = []

        def record_tool(name, ok, summary):
            # 即使后续请求超时，也要让用户看到已经执行的操作。
            tool_events.append({"tool": name, "ok": ok, "summary": summary})
            self.tool_status_changed.emit("正在整理回答……")

        try:
            use_tools = from_user and self.supports_tools and bool(self.tool_runtime.anthropic_tools)
            if use_tools:
                raw, tool_events = client.complete_with_tools(
                    self.system_prompt,
                    messages,
                    tools=self.tool_runtime.anthropic_tools,
                    execute_tool=self.tool_runtime.execute,
                    max_rounds=5,
                    on_tool_start=lambda name, _args: self.tool_status_changed.emit(
                        self.tool_runtime.status_label_for(name)
                    ),
                    on_tool_done=record_tool,
                )
            else:
                prompt = self.chat_only_prompt if from_user else self.proactive_system_prompt
                raw = client.complete(prompt, messages)
            error = ""
        except LLMError as exc:
            raw, error = None, str(exc)
        except Exception as exc:  # 线程里的未知异常也必须回到 UI 线程解除 busy
            raw, error = None, f"请求失败：{type(exc).__name__}"
        self._finished.emit(request_id, content, raw, error, from_user, tool_events)

    def _on_finished(self, request_id, content, raw, error, from_user, tool_events):
        if request_id != self._request_id:
            return
        self.tool_status_changed.emit("")
        self._set_busy(False)
        if self._stopped:
            return
        if tool_events:
            self.tool_events_recorded.emit(list(tool_events))
        if raw is None:
            # 自主行动失败只记录，不打扰用户；用户提问失败要给出原因。
            self.last_error = error
            print(f"AI 回复失败: {error}")
            if from_user:
                self.maid.dialogue_system.show_message(SPEAKER, f"唔，没听清……（{self.last_error}）", duration_ms=5000)
                self.request_failed.emit(error)
                self._settle_after_thinking()
            return
        self.last_error = None
        memory_reply = raw
        if tool_events:
            receipt_text = "；".join(event.get("summary", "") for event in tool_events if event.get("summary"))
            if receipt_text:
                memory_reply = f"[本轮已执行工具：{receipt_text}]\n{raw}"
        self.memory.record(content, memory_reply)
        max_chars = USER_MAX_SAY_CHARS if from_user else MAX_SAY_CHARS
        reply = parse_reply(raw, self.choices, max_say_chars=max_chars)
        if any(e.get("tool") == "pet_show" and e.get("ok") for e in tool_events):
            # 表演可能已播完或被手动停止。迟到的回复不能再次启动动作。
            reply = replace(reply, action=None)
        self._present(reply, from_user)

    def _speech_on_cooldown(self):
        cooldown = self.config.get("speak_cooldown_minutes", 0)
        return bool(cooldown) and self._last_spoke_at is not None and (
            time.monotonic() - self._last_spoke_at < cooldown * 60)

    def _present(self, reply, from_user=True):
        if reply.sticker and (not from_user or not self.stickers):
            reply = replace(reply, sticker=None)
        if not from_user and reply.say:
            # 自主开口有冷却：模型没遵守提示时在这里兜底，只保留动作。
            if self._speech_on_cooldown():
                reply = CompanionReply("", reply.action)
            else:
                self._last_spoke_at = time.monotonic()
        if reply.say:
            bubble_text = reply.say
            if from_user and self.chat_mode and len(bubble_text) > BUBBLE_MAX_SAY_CHARS:
                bubble_text = bubble_text[: BUBBLE_MAX_SAY_CHARS - 9].rstrip() + "…（详见对话条）"
            duration = min(15000, max(4000, 2500 + 160 * len(bubble_text)))
            self.maid.dialogue_system.say(bubble_text, duration_ms=duration, sticker=reply.sticker)
        action = reply.action
        if self.pet_show.active:
            # 工具已接管动画；最终回复只展示台词。
            self.reply_presented.emit(reply, from_user)
            return
        if action and action != "idle" and self._pet_can_act():
            if action == "walk":
                self._start_walk()
            elif action in WALK_TARGET_ACTIONS:
                self._walk_to(action)
            else:
                self.maid.play_action(action, force_loop=action in LOOPING_REPLY_ACTIONS)
        else:
            self._settle_after_thinking()
        self.reply_presented.emit(reply, from_user)

    def _walk_target_x(self, action):
        maid = self.maid
        area = maid.screen().availableGeometry()
        stride = max(320, int(area.width() * 0.35))
        if action == "go_left":
            return maid.x() - stride
        if action == "go_right":
            return maid.x() + stride
        if action == "go_center":
            return area.center().x() - maid.width() // 2
        return QCursor.pos().x() - maid.width() // 2  # come

    def _walk_to(self, action):
        walk_to = getattr(self.maid, "walk_to", None)
        if walk_to is None:
            self.maid.play_action("move")
            return
        try:
            started = walk_to(self._walk_target_x(action))
        except Exception as exc:  # 取不到屏幕等情况：退回普通散步，不影响回复
            print(f"桌宠走动失败: {exc}")
            started = False
        if not started:
            self._settle_after_thinking()

    def _pet_position(self):
        maid = self.maid
        try:
            area = maid.screen().availableGeometry()
            center = maid.x() + maid.width() / 2
        except Exception:
            return ""
        ratio = (center - area.left()) / max(1, area.width())
        if ratio < 0.2:
            return "屏幕最左边"
        if ratio < 0.4:
            return "屏幕左侧"
        if ratio <= 0.6:
            return "屏幕中间"
        if ratio <= 0.8:
            return "屏幕右侧"
        return "屏幕最右边"

    def _start_walk(self):
        start = getattr(self.maid, "_enter_wander_stage", None)
        if start is not None:
            start()
        else:
            self.maid.play_action("move")

    def _settle_after_thinking(self):
        if not self.pet_show.active and getattr(self.maid, "current_action", None) == "think" and self._pet_can_act():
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
            pet_position=self._pet_position(),
            todos_shared=bool(self.config.get("share_todos", True)),
            minutes_since_spoke=(None if self._last_spoke_at is None
                                 else int((time.monotonic() - self._last_spoke_at) // 60)),
            speech_on_cooldown=self._speech_on_cooldown(),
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
        if (self._next_proactive_at is None or not self.available or self._busy or self.chat_mode
                or not self.autonomy or self.pet_show.active or self.focus.timer.isActive()):
            return
        if time.monotonic() < self._next_proactive_at:
            return
        if in_quiet_hours(self._clock(), self.config.get("quiet_hours", "")):
            return
        if getattr(self.maid.dialogue_system, "current_bubble", None) is not None or not self._pet_can_act():
            return
        # 正在走路时她已经"有事做"，自主行动等走完再说；主人的指令可以打断走路。
        if getattr(self.maid, "current_action", "") == "move":
            return
        self._schedule_proactive()
        self.speak_proactively()
