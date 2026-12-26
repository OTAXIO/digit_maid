"""AI 陪伴调度：后台线程请求模型，结果回到 UI 线程后用气泡说话并播放动作。

主动搭话由一个每分钟检查一次的计时器驱动：到达随机化的间隔、不在安静时段、
桌宠空闲且没有其他气泡时才开口。请求失败只记录原因，不打断用户。
"""

from __future__ import annotations

import random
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
from src.domain.pet_commands import COMMAND_TOOLS, parse_command
from src.function.todo_store import _get_app_data_dir, load_todo_items_by_date
from src.services.llm_client import LLMClient, LLMError
from src.services.secret_store import LLM_API_KEY, CredentialError, delete_secret, load_secret, save_secret
from src.ui.companion_request import CompanionRequest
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
    request_cancelled = pyqtSignal()
    connection_changed = pyqtSignal()
    game_changed = pyqtSignal(str)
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
        self._request = None
        self._stopped = False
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
        return self._request is not None

    @property
    def games(self):
        return self.tool_runtime.games

    @property
    def local_tools(self):
        return COMMAND_TOOLS.intersection(spec.name for spec in self.tool_runtime.enabled_specs)

    def run_local_command(self, text):
        """只接受本机玩法，解析失败也不调用模型或通用工具分发。"""
        if self._stopped or self.is_busy:
            raise ValueError("请先停止当前回复，或等我说完。")
        name, args = parse_command(text)
        if name not in self.local_tools:
            raise ValueError("这项玩法已在 ai.tools 中关闭。")
        if name == "play_game":
            self._play_game(args)
        elif name == "pet_show":
            message = self.pet_show.command(args)
            if args["mode"] == "follow":
                message = f"跑啊，博士。给你 {args['seconds']} 秒甩掉我。"
            self._present(CompanionReply(message, None, "proud" if self.pet_show.active else None))
        elif name == "focus_timer":
            message = self.focus.command(args, local=True)
            if args["operation"] == "start":
                message += "。这段时间我替你守着。"
            self._present(CompanionReply(message, None))
        self.note_interaction()

    def _play_game(self, args):
        reply = self.games.local_reply(args)
        if args["game"] in ("rps", "guess"):
            self.game_changed.emit(args["game"])
        self._present(reply)

    def play_local_game(self, args):
        if self._stopped or self.is_busy or self.games is None:
            return False
        if args.get("game") not in ("rps", "guess"):
            return False
        self.note_interaction()
        try:
            self._play_game(args)
        except ValueError as exc:
            self._present(CompanionReply(str(exc), None))
        return True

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
        self.cancel_request()
        connected = self._connect(api_key.strip())
        self.connection_changed.emit()
        if connected:
            return True, "密钥已加密保存在本机。博士，轮到你开口了。"
        return False, self.last_error or "密钥已保存，但连接失败"

    def clear_api_key(self):
        delete_secret(self._resolve_data_dir(), LLM_API_KEY)
        self.cancel_request()
        self._client = None
        self.timer.stop()
        self.memory.clear()
        self.last_error = "未设置密钥"
        self.connection_changed.emit()

    def stop(self):
        self._stopped = True
        self.cancel_request()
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
        if enabled and self._request is not None and not self._request.from_user:
            self.cancel_request()
        self.note_interaction()
        if not enabled:
            self._schedule_proactive()

    def set_autonomy(self, enabled):
        self.autonomy = bool(enabled)
        if self.autonomy:
            self._schedule_proactive()
        elif self._request is not None and not self._request.from_user:
            self.cancel_request()

    def cancel_request(self):
        request = self._request
        if request is None:
            return False
        request.cancel()
        self._request = None
        if not self._stopped:
            if request.from_user:
                self._record_result(request, None)
                self._settle_after_thinking()
                self.request_cancelled.emit()
            self.tool_status_changed.emit("")
            self.busy_changed.emit(False)
        return True

    # ---------- 请求 ----------
    def ask(self, text):
        text = (text or "").strip()
        if not text or not self.available:
            return False
        if self._request is not None and not self._request.from_user:
            self.cancel_request()
        if self.is_busy:
            return False
        self.note_interaction()
        self._schedule_proactive()
        if not self.pet_show.active and self._pet_can_act():
            self.maid.play_action("think", force_loop=True)
        return self._send(text)

    def speak_proactively(self):
        if not self.available or self.is_busy:
            return False
        return self._send(None)

    def _send(self, user_text):
        content = wrap_user_message(self._collect_context(), user_text)
        if user_text is not None:
            activities = [self.pet_show.status(), self.focus.status(public=True) if self.focus.active else "",
                          self.games.context() if self.games else ""]
            if any(activities):
                content = "[当前活动] " + "，".join(filter(bool, activities)) + "\n" + content
        messages = self.memory.messages_with(content)
        use_tools = user_text is not None and self.supports_tools and bool(self.tool_runtime.anthropic_tools)
        prompt = self.system_prompt if use_tools else self.chat_only_prompt
        request = CompanionRequest(
            self._client, self.tool_runtime, messages, prompt if user_text is not None else self.proactive_system_prompt,
            from_user=user_text is not None, use_tools=use_tools,
        )
        request.progress.connect(self._on_progress)
        request.finished.connect(self._on_finished)
        self._request = request
        self.busy_changed.emit(True)
        request.start()
        return True

    def _on_progress(self, request, status):
        if request is self._request:
            self.tool_status_changed.emit(status)

    def _record_result(self, request, raw):
        events = list(request.events)
        if events:
            self.tool_events_recorded.emit(events)
            if request.game:
                self.game_changed.emit(request.game)
            receipt = "；".join(("成功 " if e["ok"] else "失败 ") + e["summary"] for e in events)
            raw = f"[工具回执：{receipt}]\n" + (raw or "本轮未收到最终回复。")
        if raw:
            self.memory.record(request.content, raw)

    def _on_finished(self, request, raw, error):
        if request is not self._request or self._stopped:
            return
        self._request = None
        self.tool_status_changed.emit("")
        self.busy_changed.emit(False)
        self._record_result(request, raw)
        from_user = request.from_user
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
        max_chars = USER_MAX_SAY_CHARS if from_user else MAX_SAY_CHARS
        reply = parse_reply(raw, self.choices, max_say_chars=max_chars)
        if any(e.get("tool") == "pet_show" and e.get("ok") for e in request.events):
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
        if (self._next_proactive_at is None or not self.available or self.is_busy or self.chat_mode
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
