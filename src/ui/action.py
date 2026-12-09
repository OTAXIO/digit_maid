from PyQt6.QtWidgets import QMenu, QApplication
from PyQt6.QtGui import QAction, QActionGroup
from PyQt6.QtCore import QTimer, QObject, QEvent, QPoint, QSettings, Qt
import os
from src.config import ConfigError, load_menu_config
from src.core.paths import config_path
from src.core.numeric import bounded_float
from src.function import startup, codex_status
from src.menu import MenuConfig
from src.menu.circular_builder import build_circular_items
from src.menu.qt_builder import populate_qmenu
from src.services import app_launcher as open_app
from src.services import screenshot as screen_shot
from src.input import choice_dialog
from src.input.text_input import get_secret_input
from src.ui.theme import P, load_dialog_theme
from src.ui.theme.styles import list_menu_style
from src.input.circular_menu import CircularMenuWidget
from .menu_controller import OptionMenuController
from .chat_bar import ChatBar
from .todo_panel import TodoPanel

class MaidActions:
    MENU_VERTICAL_OFFSET_PX = 24
    CODEX_STATUS_DURATION_MS = 8000
    MENU_CONFIG_ERROR_DURATION_MS = 10000

    FALL_MODE_LABELS = {
        "smooth": "缓降飘落",
        "direct": "快速直落",
        "none": "不下坠",
    }
    IDLE_MODE_LABELS = {
        "default": "默认模式",
        "sport": "运动模式",
        "lazy": "懒惰模式",
    }

    def __init__(self, parent_widget, dialogue_system):
        self.parent = parent_widget
        self.dialogue = dialogue_system
        self.todo_panel = None
        if not hasattr(self.parent, "menu_controller"):
            self.parent.menu_controller = OptionMenuController()
        if not hasattr(self.parent, "_list_menu_open"):
            self.parent._list_menu_open = False
        if not hasattr(self.parent, "_todo_panel_open"):
            self.parent._todo_panel_open = False

    def _set_list_menu_open_state(self, is_open):
        is_open = bool(is_open)
        self.parent._list_menu_open = is_open
        controller = getattr(self.parent, "menu_controller", None)
        if controller is not None:
            controller.set_list_menu_open(is_open)

    def _set_circular_menu_open_state(self, is_open):
        controller = getattr(self.parent, "menu_controller", None)
        if controller is not None:
            controller.set_circular_menu_open(bool(is_open))

    def _set_todo_panel_open_state(self, is_open):
        is_open = bool(is_open)
        self.parent._todo_panel_open = is_open
        controller = getattr(self.parent, "menu_controller", None)
        if controller is not None:
            controller.set_todo_panel_open(is_open)

    def _is_todo_panel_visible(self):
        panel = getattr(self, "todo_panel", None)
        if panel is None:
            return False
        return bool(getattr(panel, "isVisible", lambda: False)())

    def _position_todo_panel(self, panel):
        anchor = self.parent.mapToGlobal(self.parent.rect().center())
        screen = QApplication.screenAt(anchor)
        if screen is None:
            screen = self.parent.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return

        geo = screen.availableGeometry()
        x = self.parent.x() + self.parent.width() + 18
        y = self.parent.y() - 10

        if x + panel.width() > geo.right():
            x = self.parent.x() - panel.width() - 18

        x = max(geo.left(), min(x, geo.right() - panel.width() + 1))
        y = max(geo.top(), min(y, geo.bottom() - panel.height() + 1))
        panel.move(int(x), int(y))

    def show_todo_panel(self):
        if getattr(self.parent, "_custom_scale_adjusting", False):
            self.dialogue.show_message("待办", "请先点击“保存”或“返回”结束自定义大小。")
            return False

        if self._is_todo_panel_visible():
            self._set_todo_panel_open_state(True)
            self.parent.menu_interact_mode = True
            if hasattr(self.parent, "_stop_inactivity_timer"):
                self.parent._stop_inactivity_timer(reset_stage=True)
            if hasattr(self.parent, "wander_timer"):
                self.parent.wander_timer.stop()
            self.parent.play_action("interact", force_loop=True)
            self.todo_panel.raise_()
            self.todo_panel.activateWindow()
            return True

        if self.todo_panel is None:
            self.todo_panel = TodoPanel(on_close_callback=self.on_todo_panel_closed, parent=self.parent)
        else:
            self.todo_panel.on_close_callback = self.on_todo_panel_closed

        self.todo_panel.reload_data()
        self._position_todo_panel(self.todo_panel)
        self.todo_panel.show()
        self.todo_panel.raise_()
        self.todo_panel.activateWindow()
        self._set_todo_panel_open_state(True)

        self.parent.menu_interact_mode = True
        if hasattr(self.parent, "_stop_inactivity_timer"):
            self.parent._stop_inactivity_timer(reset_stage=True)
        if hasattr(self.parent, "wander_timer"):
            self.parent.wander_timer.stop()
        self.parent.play_action("interact", force_loop=True)
        return True

    def on_todo_panel_closed(self):
        self._set_todo_panel_open_state(False)
        if getattr(self.parent, "is_dying", False):
            return
        sync_manager = getattr(self.parent, "notion_sync_manager", None)
        if sync_manager is not None:
            sync_manager.on_todo_panel_closed()
        controller = getattr(self.parent, "menu_controller", None)
        menu_open = controller.is_menu_open if controller is not None else False
        if (
            not menu_open
            and not getattr(self.parent, "_custom_scale_adjusting", False)
            and not getattr(self.parent, "_edge_hidden", False)
        ):
            self.parent.menu_interact_mode = False
            self.parent.play_action("idle")
        if hasattr(self.parent, "force_on_top"):
            self.parent.force_on_top()

    def _get_maid_animation_cfg_path(self):
        return str(config_path("maid_animations.yaml"))

    def _get_current_fall_mode(self):
        anim_cfg = getattr(self.parent, "anim_cfg", {}) or {}
        mode = str(anim_cfg.get("fall_mode", "")).strip().lower()
        if mode in self.FALL_MODE_LABELS:
            return mode
        return "smooth" if anim_cfg.get("smooth_fall", True) else "direct"

    def _set_fall_mode(self, mode):
        mode = str(mode).strip().lower()
        if mode not in self.FALL_MODE_LABELS:
            return False

        if hasattr(self.parent, "anim_cfg") and isinstance(self.parent.anim_cfg, dict):
            self.parent.anim_cfg["fall_mode"] = mode
            self.parent.anim_cfg["smooth_fall"] = (mode == "smooth")

        settings = QSettings("DigitMaid", "DigitMaid")
        settings.setValue("mode/fall_mode", mode)
        settings.sync()

        if mode == "none" and getattr(self.parent, "_is_falling", False):
            if hasattr(self.parent, "_stop_fall"):
                self.parent._stop_fall()
            self.parent.play_action("idle")

        self.dialogue.show_message("下落模式", f"已切换为: {self.FALL_MODE_LABELS[mode]}")
        return True
    def _get_current_idle_mode(self):
        anim_cfg = getattr(self.parent, "anim_cfg", {}) or {}
        mode = str(anim_cfg.get("idle_mode", "")).strip().lower()
        if mode in self.IDLE_MODE_LABELS:
            return mode
        return "default"

    def _set_idle_mode(self, mode):
        mode = str(mode).strip().lower()
        if mode not in self.IDLE_MODE_LABELS:
            return False

        if hasattr(self.parent, "anim_cfg") and isinstance(self.parent.anim_cfg, dict):
            self.parent.anim_cfg["idle_mode"] = mode

        settings = QSettings("DigitMaid", "DigitMaid")
        settings.setValue("mode/idle_mode", mode)
        settings.sync()

        # 切换待机模式后重置待机状态机，避免沿用旧模式的阶段与计时。
        if hasattr(self.parent, "wander_timer"):
            self.parent.wander_timer.stop()
        if hasattr(self.parent, "_stop_inactivity_timer"):
            self.parent._stop_inactivity_timer(reset_stage=True)

        if (
            not getattr(self.parent, "menu_interact_mode", False)
            and not getattr(self.parent, "_custom_scale_adjusting", False)
            and not getattr(self.parent, "_edge_hidden", False)
        ):
            self.parent.play_action("idle")

        self.dialogue.show_message("待机模式", f"已切换为: {self.IDLE_MODE_LABELS[mode]}")
        return True

    def _apply_maid_scale(self, scale_value, tip_prefix=""):
        if hasattr(self.parent, "set_maid_scale_factor"):
            ok, detail = self.parent.set_maid_scale_factor(scale_value)
        else:
            ok, detail = False, "当前窗口不支持缩放"

        if ok:
            msg = f"{tip_prefix}，{detail}" if tip_prefix else detail
            self.dialogue.show_message("大小调整", msg)
        else:
            self.dialogue.show_message("大小调整", detail or "调整大小失败")
        return ok

    def start_keyboard_control(self):
        if hasattr(self.parent, "start_keyboard_control_mode"):
            ok, detail = self.parent.start_keyboard_control_mode()
        else:
            ok, detail = False, "当前窗口不支持键盘控制移动"

        self.dialogue.show_message("控制移动", detail)
        return ok

    def show_codex_status(self):
        if hasattr(self.parent, "play_action"):
            self.parent.play_action("interact", force_loop=True)
        title, content = codex_status.get_codex_status_message()
        self.dialogue.show_message(title, content, duration_ms=self.CODEX_STATUS_DURATION_MS)
        return True

    def _companion(self):
        return getattr(self.parent, "companion", None)

    def open_ai_chat(self):
        """打开对话模式：屏幕中央的输入条，回答由桌宠头顶的气泡说出。"""
        companion = self._companion()
        if companion is None:
            self.dialogue.show_message("对话", "AI 对话没有初始化。", duration_ms=4000)
            return False
        if not companion.available and companion.config.get("enabled") and companion.status == "未设置密钥":
            # 第一次使用：先引导填写密钥，填好后直接进入对话。
            self.configure_ai_key()
        bar = getattr(self, "chat_bar", None)
        if bar is None:
            bar = self.chat_bar = ChatBar(companion, anchor_widget=self.parent)
        bar.open()
        return True

    def close_ai_chat(self):
        bar = getattr(self, "chat_bar", None)
        if bar is not None and bar.isVisible():
            bar.close()

    def toggle_ai_autonomy(self):
        companion = self._companion()
        if companion is None:
            return False
        enabled = not companion.autonomy
        companion.set_autonomy(enabled)
        settings = QSettings("DigitMaid", "DigitMaid")
        settings.setValue("ai/autonomy", "true" if enabled else "false")
        settings.sync()
        self.dialogue.show_message(
            "AI 设置", "已开启自主行动：她会自己走动、坐下，偶尔说一句。" if enabled else "已关闭自主行动：只在你说话时回应。",
            duration_ms=3500)
        return True

    def show_ai_status(self):
        companion = self._companion()
        if companion is None:
            return False
        config = companion.config
        autonomy = "开启" if companion.autonomy else "关闭"
        self.dialogue.show_message(
            "AI 状态",
            f"{companion.status}\n接口：{config.get('base_url', '')}\n自主行动：{autonomy}，"
            f"约每 {config.get('proactive_minutes', 0)} 分钟一次；"
            f"自主开口至少间隔 {config.get('speak_cooldown_minutes', 0)} 分钟。",
            duration_ms=7000)
        return True

    def configure_ai_key(self):
        companion = self._companion()
        if companion is None:
            return False
        result = get_secret_input(
            self.parent,
            "设置 AI 密钥",
            f"当前状态：{companion.status}。密钥只加密保存在本机，不写入任何配置文件；"
            "接口地址和模型在 config/private.yaml 的 ai 段修改。",
        )
        if result is None:
            return False
        if result == "":
            companion.clear_api_key()
            self.dialogue.show_message("AI 陪伴", "已删除本机保存的密钥。")
            return True
        ok, message = companion.set_api_key(result)
        self.dialogue.show_message("AI 陪伴", message, duration_ms=5000)
        return ok

    def _is_always_on_top_enabled(self):
        if hasattr(self.parent, "is_always_on_top_enabled"):
            return self.parent.is_always_on_top_enabled()
        return bool(getattr(self.parent, "always_on_top", False))

    def toggle_always_on_top(self, enabled=None):
        if enabled is None:
            enabled = not self._is_always_on_top_enabled()

        if hasattr(self.parent, "set_always_on_top_enabled"):
            ok, result = self.parent.set_always_on_top_enabled(bool(enabled))
        else:
            ok, result = False, "当前窗口不支持始终置顶设置"

        self.dialogue.show_message("始终置顶", result)
        return ok

    def _set_custom_maid_scale(self):
        return self._start_custom_scale_adjustment()

    def _start_custom_scale_adjustment(self):
        if hasattr(self.parent, "begin_custom_scale_adjustment"):
            ok, detail = self.parent.begin_custom_scale_adjustment()
        else:
            ok, detail = False, "当前窗口不支持自定义滚轮调节"

        menu = getattr(self, "circular_menu", None)
        if ok and menu is not None and getattr(menu, "isVisible", lambda: False)():
            if hasattr(menu, "set_auto_close_enabled"):
                menu.set_auto_close_enabled(False)

        if ok:
            self.dialogue.show_message(
                "自定义大小",
                "请将鼠标移动到桌宠上使用滚轮调节大小，点击“保存”生效，点击“退出”取消。",
            )
        else:
            self.dialogue.show_message("自定义大小", detail)
        return ok

    def _confirm_custom_scale_adjustment(self):
        if hasattr(self.parent, "confirm_custom_scale_adjustment"):
            ok, detail = self.parent.confirm_custom_scale_adjustment()
        else:
            ok, detail = False, "当前窗口不支持确认自定义大小"

        menu = getattr(self, "circular_menu", None)
        if menu is not None and getattr(menu, "isVisible", lambda: False)():
            if hasattr(menu, "set_auto_close_enabled"):
                menu.set_auto_close_enabled(True)

        self.dialogue.show_message("自定义大小", detail)
        return ok

    def _cancel_custom_scale_adjustment(self):
        if hasattr(self.parent, "cancel_custom_scale_adjustment"):
            ok, detail = self.parent.cancel_custom_scale_adjustment()
        else:
            ok, detail = False, "当前窗口不支持取消自定义大小"

        menu = getattr(self, "circular_menu", None)
        if menu is not None and getattr(menu, "isVisible", lambda: False)():
            if hasattr(menu, "set_auto_close_enabled"):
                menu.set_auto_close_enabled(True)

        self.dialogue.show_message("自定义大小", detail)
        return ok

    def _get_circular_menu_center_point(self):
        # 圆心放在角色身体中心：窗口画布随动作变化，直接取窗口中心会让菜单忽高忽低。
        body_center = getattr(self.parent, "body_center_global", None)
        if callable(body_center):
            current_center = body_center()
        else:
            current_center = self.parent.mapToGlobal(self.parent.rect().center())
        center_y = current_center.y() - self.MENU_VERTICAL_OFFSET_PX

        screen = QApplication.screenAt(current_center)
        if screen is None:
            screen = self.parent.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            center_y = max(geo.top(), center_y)

        return QPoint(current_center.x(), center_y)

    def _menu_scale_from_maid_scale(self, maid_scale):
        scale = bounded_float(maid_scale, default=1.0, minimum=0.2, maximum=5.0)

        # 放大时按 0.75 幅跟随；缩小时按 1:1 跟随，仅保留下限 0.4
        if scale >= 1.0:
            mapped = 1.0 + (scale - 1.0) * 0.75
        else:
            mapped = scale
        return bounded_float(mapped, default=1.0, minimum=0.4, maximum=4.0)

    def _shift_menu_anchor_up(self, anchor_point):
        shifted = QPoint(anchor_point)
        shifted.setY(shifted.y() - self.MENU_VERTICAL_OFFSET_PX)

        screen = QApplication.screenAt(anchor_point)
        if screen is None:
            screen = self.parent.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            shifted.setY(max(geo.top(), shifted.y()))
        return shifted

    def _read_menu_config(self):
        try:
            return load_menu_config()
        except ConfigError as exc:
            message = f"请检查 config/menu.yaml：{exc}"
            print(f"读取 menu.yaml 失败: {exc}")
            self.dialogue.show_message(
                "菜单配置错误",
                message,
                duration_ms=self.MENU_CONFIG_ERROR_DURATION_MS,
            )
            return MenuConfig()

    def _list_tool_handlers(self):
        return {
            "screenshot": self.do_screenshot,
            "keyboard_control": self.start_keyboard_control,
            "codex_status": self.show_codex_status,
        }

    def _circular_tool_handlers(self):
        return {
            "screenshot": [
                {
                    'label': '存到桌面',
                    'action': lambda: self.do_circular_screenshot("desktop"),
                },
                {
                    'label': '存到默认',
                    'action': lambda: self.do_circular_screenshot("default"),
                },
                {
                    'label': '不保存',
                    'action': lambda: self.do_circular_screenshot("none"),
                },
            ],
            "keyboard_control": self.start_keyboard_control,
            "codex_status": self.show_codex_status,
        }

    def _ai_autonomy_label(self):
        companion = self._companion()
        return "关闭自主行动" if companion is not None and companion.autonomy else "开启自主行动"

    def can_open_menu(self):
        """所有菜单入口共用权限检查，提示不得打断正在拖动／下落的动作。"""
        if getattr(self.parent, "is_dying", False) or getattr(self.parent, "_edge_hidden", False):
            return False
        controller = getattr(self.parent, "menu_controller", None)
        if (self._is_todo_panel_visible() or getattr(self.parent, "_todo_panel_open", False)
                or (controller is not None and controller.is_todo_panel_open)):
            self.dialogue.show_message("待办", "请先关闭待办面板，再打开菜单。")
            return False
        return controller is None or controller.allows("allow_open_menu")

    def show_context_menu(self, global_pos):
        if not self.can_open_menu():
            return False
        # 拦截：如果气泡菜单已经存在并且开着，重复右击则关闭它（相当于开关切换）
        if hasattr(self, "circular_menu") and self.circular_menu is not None:
            if getattr(self.circular_menu, "isVisible", lambda: False)():
                if getattr(self.parent, "_custom_scale_adjusting", False):
                    self.dialogue.show_message("自定义大小", "请先点击“保存”或“退出”结束调节。")
                    return
                self.circular_menu.close_menu()
                # 已经做了关闭动作，就可以返回了
                return
        
        theme = load_dialog_theme()
        menu_style = theme.get("menu_style", "list")

        if menu_style == "circular":
            self._set_list_menu_open_state(False)
            self.show_circular_menu(global_pos)
            return

        self._set_circular_menu_open_state(False)

        menu = QMenu(self.parent)
        menu.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if getattr(self.parent, "is_macos", False):
            always_show_attr = getattr(Qt.WidgetAttribute, "WA_MacAlwaysShowToolWindow", None)
            if always_show_attr is not None:
                menu.setAttribute(always_show_attr, True)
        scale = self._menu_scale_from_maid_scale(getattr(self.parent, "user_scale", 1.0))
        menu.setStyleSheet(list_menu_style(scale))

        menu_config = self._read_menu_config()
        action_chat = QAction('对话', self.parent)
        action_chat.triggered.connect(self.open_ai_chat)
        menu.addAction(action_chat)
        menu.addSeparator()

        app_menu = menu.addMenu("APP")
        populate_qmenu(
            app_menu,
            menu_config.applications,
            action_parent=self.parent,
            launch_handler=self.do_open_app,
            action_handlers={},
        )

        menu.addSeparator()

        tool_menu = menu.addMenu("TOOL")
        populate_qmenu(
            tool_menu,
            menu_config.tools,
            action_parent=self.parent,
            launch_handler=self.do_open_tool,
            action_handlers=self._list_tool_handlers(),
        )

        action_todo = QAction('待办', self.parent)
        action_todo.triggered.connect(self.show_todo_panel)
        menu.addAction(action_todo)

        settings_menu = menu.addMenu("设置")

        ai_menu = settings_menu.addMenu("AI 设置")
        for label, handler in (("设置密钥", self.configure_ai_key),
                               (self._ai_autonomy_label(), self.toggle_ai_autonomy),
                               ("查看状态", self.show_ai_status)):
            action = QAction(label, self.parent)
            action.triggered.connect(lambda checked=False, h=handler: h())
            ai_menu.addAction(action)

        scale_menu = settings_menu.addMenu("大小调整")

        action_scale_reset = QAction('还原原大小', self.parent)
        action_scale_reset.triggered.connect(
            lambda checked: self._apply_maid_scale(1.0, "已还原原大小")
        )
        scale_menu.addAction(action_scale_reset)

        action_scale_up = QAction('放大1.5倍', self.parent)
        action_scale_up.triggered.connect(
            lambda checked: self._apply_maid_scale(1.5, "已放大到 1.5 倍")
        )
        scale_menu.addAction(action_scale_up)

        action_scale_down = QAction('缩小为0.6倍', self.parent)
        action_scale_down.triggered.connect(
            lambda checked: self._apply_maid_scale(0.6, "已缩小到 0.6 倍")
        )
        scale_menu.addAction(action_scale_down)

        custom_scale_menu = scale_menu.addMenu("自定义大小")

        def enter_custom_scale_mode():
            self._start_custom_scale_adjustment()
            # 自定义调节期间关闭“长时间无操作自动关闭”
            menu_timer.stop()

        custom_scale_menu.aboutToShow.connect(enter_custom_scale_mode)

        action_scale_custom_confirm = QAction('保存', self.parent)
        action_scale_custom_confirm.triggered.connect(lambda checked: self._confirm_custom_scale_adjustment())
        custom_scale_menu.addAction(action_scale_custom_confirm)

        action_scale_custom_cancel = QAction('返回', self.parent)
        action_scale_custom_cancel.triggered.connect(lambda checked: self._cancel_custom_scale_adjustment())
        custom_scale_menu.addAction(action_scale_custom_cancel)

        action_startup = QAction('开机自启动', self.parent)
        action_startup.setCheckable(True)
        action_startup.setChecked(startup.is_startup_enabled())
        action_startup.triggered.connect(lambda checked: self.toggle_startup(checked))
        settings_menu.addAction(action_startup)

        action_always_on_top = QAction('始终置顶', self.parent)
        action_always_on_top.setCheckable(True)
        action_always_on_top.setChecked(self._is_always_on_top_enabled())
        action_always_on_top.triggered.connect(lambda checked: self.toggle_always_on_top(checked))
        settings_menu.addAction(action_always_on_top)

        current_mode = self._get_current_fall_mode()
        current_mode_label = self.FALL_MODE_LABELS.get(current_mode, "缓降飘落")
        fall_mode_menu = settings_menu.addMenu(f"下落模式 ({current_mode_label})")
        fall_mode_group = QActionGroup(fall_mode_menu)
        fall_mode_group.setExclusive(True)
        for mode_key, mode_label in self.FALL_MODE_LABELS.items():
            mode_action = QAction(mode_label, self.parent)
            mode_action.setCheckable(True)
            mode_action.setChecked(mode_key == current_mode)
            mode_action.triggered.connect(lambda checked, m=mode_key: checked and self._set_fall_mode(m))
            fall_mode_group.addAction(mode_action)
            fall_mode_menu.addAction(mode_action)

        current_idle_mode = self._get_current_idle_mode()
        current_idle_mode_label = self.IDLE_MODE_LABELS.get(current_idle_mode, "默认模式")
        idle_mode_menu = settings_menu.addMenu(f"待机模式 ({current_idle_mode_label})")
        idle_mode_group = QActionGroup(idle_mode_menu)
        idle_mode_group.setExclusive(True)
        for mode_key, mode_label in self.IDLE_MODE_LABELS.items():
            mode_action = QAction(mode_label, self.parent)
            mode_action.setCheckable(True)
            mode_action.setChecked(mode_key == current_idle_mode)
            mode_action.triggered.connect(lambda checked, m=mode_key: checked and self._set_idle_mode(m))
            idle_mode_group.addAction(mode_action)
            idle_mode_menu.addAction(mode_action)
        
        action_quit = QAction('退出', self.parent)
        action_quit.triggered.connect(self.trigger_quit)
        menu.addAction(action_quit)

        # 添加 15 秒无操作自动关闭
        menu_timer = QTimer(self.parent)
        menu_timer.setSingleShot(True)
        menu_timer.timeout.connect(menu.close)
        
        class MenuEventFilter(QObject):
            def eventFilter(self, obj, event):
                # 记录可以视作操作或互动的事件
                if event.type() in (QEvent.Type.MouseMove, QEvent.Type.HoverMove, QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel):
                    parent_widget = menu.parentWidget()
                    if parent_widget is not None and not getattr(parent_widget, "_custom_scale_adjusting", False):
                        menu_timer.start(20000)

                if event.type() == QEvent.Type.Wheel:
                    parent_widget = menu.parentWidget()
                    if parent_widget is not None and hasattr(parent_widget, "adjust_scale_by_wheel_delta"):
                        global_pos = event.globalPosition().toPoint()
                        local_pos = parent_widget.mapFromGlobal(global_pos)
                        if parent_widget.rect().contains(local_pos):
                            if parent_widget.adjust_scale_by_wheel_delta(event.angleDelta().y()):
                                event.accept()
                                return True
                return False
                
        menu_filter = MenuEventFilter(menu)
        menu.installEventFilter(menu_filter)
        menu_timer.start(15000)

        self._set_list_menu_open_state(True)
        try:
            QTimer.singleShot(0, menu.raise_)
            menu.exec(self._shift_menu_anchor_up(global_pos))

            if getattr(self.parent, "is_dying", False):
                return

            if getattr(self.parent, "_custom_scale_adjusting", False):
                # 预览态下若菜单意外关闭，不要回 idle；保持交互态，允许继续滚轮调节后再手动保存/退出
                self.parent.menu_interact_mode = True
                self.parent.play_action("interact", force_loop=True)
                if hasattr(self.parent, "force_on_top"):
                    self.parent.force_on_top()
                return

            if self._is_todo_panel_visible():
                self._set_todo_panel_open_state(True)
                self.parent.menu_interact_mode = True
                self.parent.play_action("interact", force_loop=True)
                if hasattr(self.parent, "force_on_top"):
                    self.parent.force_on_top()
                return

            # 阻塞调用结束，手动恢复桌宠的状态
            self.parent.menu_interact_mode = False
            self.parent.play_action("idle")
            if hasattr(self.parent, "force_on_top"):
                self.parent.force_on_top()
        finally:
            self._set_list_menu_open_state(False)

    def show_circular_menu(self, global_pos):
        """用半圆形菜单展开相同的选项"""
        if not self.can_open_menu():
            return False
        menu_config = self._read_menu_config()
        app_sub_items = build_circular_items(
            menu_config.applications,
            launch_handler=self.do_open_app,
            action_handlers={},
        )
        tools_sub_items = build_circular_items(
            menu_config.tools,
            launch_handler=self.do_open_tool,
            action_handlers=self._circular_tool_handlers(),
        )

        current_mode = self._get_current_fall_mode()
        fall_mode_sub_items = [
            {
                'label': label,
                'text_color': P.accent if mode == current_mode else 'white',
                'action': lambda m=mode: self._set_fall_mode(m)
            }
            for mode, label in self.FALL_MODE_LABELS.items()
        ]

        current_idle_mode = self._get_current_idle_mode()
        idle_mode_sub_items = [
            {
                'label': label,
                'text_color': P.accent if mode == current_idle_mode else 'white',
                'action': lambda m=mode: self._set_idle_mode(m)
            }
            for mode, label in self.IDLE_MODE_LABELS.items()
        ]

        scale_sub_items = [
            {'label': '默认大小', 'action': lambda: self._apply_maid_scale(1.0, "已还原原大小")},
            {'label': '放大', 'action': lambda: self._apply_maid_scale(1.5, "已放大到 1.5 倍")},
            {'label': '缩小', 'action': lambda: self._apply_maid_scale(0.6, "已缩小到 0.6 倍")},
            {
                'label': '自定义大小',
                'action': [
                    {
                        'label': '返回',
                        'action': self._cancel_custom_scale_adjustment,
                        'close_before_action': False,
                    },
                     {
                        'label': '保存',
                        'action': self._confirm_custom_scale_adjustment,
                        'close_before_action': False,
                    },
                ],
                'on_enter': self._start_custom_scale_adjustment,
                'suppress_back': True,
            },
        ]

        # 构造顶层选项
        ai_sub_items = [
            {'label': '设置密钥', 'action': self.configure_ai_key},
            {'label': self._ai_autonomy_label(), 'action': self.toggle_ai_autonomy},
            {'label': '查看状态', 'action': self.show_ai_status},
        ]
        setting_label = [
            {'label': 'AI 设置', 'action': ai_sub_items},
            {'label': '大小调整', 'action': scale_sub_items},
            {'label': '下落模式', 'action': fall_mode_sub_items},
            {'label': '待机模式', 'action': idle_mode_sub_items},
            {'label': '关闭自启动' if startup.is_startup_enabled() else '开启自启动', 'action': self.toggle_startup},
            {'label': '关闭置顶' if self._is_always_on_top_enabled() else '开启置顶', 'action': self.toggle_always_on_top},
        ]
        # 「对话」放在半圆最左端（阅读顺序第一个），最容易点到。
        top_items = [
            {'label': '对话', 'action': self.open_ai_chat},
            {'label': 'APP', 'action': app_sub_items},
            {'label': 'TOOL', 'action': tools_sub_items},
            {'label': '待办', 'action': self.show_todo_panel},
            {'label': "设置", 'action': setting_label},
            {'label': '关闭', 'action': self.trigger_quit}
        ]
        
        # 缩小时允许圆心下移，最低到 0.4 倍大小对应的位置
        center_point = self._get_circular_menu_center_point()
        
        # 实例化并显示全屏的透明菜单窗体
        self.circular_menu = CircularMenuWidget(
            items=top_items,
            center_pos=center_point,
            on_close_callback=lambda: self.on_circular_menu_closed(),
            menu_scale=self._menu_scale_from_maid_scale(getattr(self.parent, "user_scale", 1.0)),
            parent=self.parent
        )
        self.circular_menu.show()
        self.circular_menu.raise_()
        self.circular_menu.activateWindow()
        self._set_circular_menu_open_state(True)
        
    def on_circular_menu_closed(self):
        self._set_circular_menu_open_state(False)
        if getattr(self.parent, "is_dying", False):
            return
        if getattr(self.parent, "_custom_scale_adjusting", False):
            # 预览进行中禁止通过关闭菜单回到 idle，必须走“保存/返回”完成事务
            self.parent.menu_interact_mode = True
            self.parent.play_action("interact", force_loop=True)
            if hasattr(self.parent, "force_on_top"):
                self.parent.force_on_top()
            return

        # 菜单关闭后恢复桌宠状态
        self.parent.menu_interact_mode = False
        self.parent.play_action("idle")
        if hasattr(self.parent, "force_on_top"):
            self.parent.force_on_top()

    def do_circular_screenshot(self, choice):
        self.parent.play_action("screenshot")
        
        save_path = None
        if choice == "desktop":
            save_path = os.path.join(os.path.expanduser("~"), "Desktop")
        elif choice == "default":
            # C:\Users\{user}\Pictures\Screenshots
            save_path = os.path.join(os.path.expanduser("~"), "Pictures", "Screenshots")
        elif choice == "none":
            self.dialogue.show_message("屏幕截图", "已取消截图保存")
            return
        else:
            self.dialogue.show_message("屏幕截图", "无效的保存位置，已取消截图")
            return

        print(f"正在识别屏幕... 保存到: {choice}")
        
        # 为了防止截图带上桌宠自己，先将桌宠隐藏
        self.parent.hide()
        
        def capture_and_restore():
            # 执行截图
            result = screen_shot.capture_screen_content(save_dir=save_path)
            
            # 截完图重新显示回来并置顶
            if hasattr(self.parent, "force_on_top"):
                self.parent.force_on_top()
            else:
                self.parent.show()
                self.parent.raise_()
                self.parent.activateWindow()
                
            print(result)
            self.dialogue.show_message("屏幕截图", result)
            
        # 使用 QTimer.singleShot 代替 time.sleep(0.2) 阻塞主线程，让系统彻底从屏幕上清理掉窗体残留视觉，并避免 Windows 把程序降级为假死
        QTimer.singleShot(300, capture_and_restore)

    def do_screenshot(self):
        self.parent.play_action("screenshot")
        # 1. 询问用户保存位置
        choice = choice_dialog.ask_save_location(self.parent)
        
        def get_windows_folder(folder_name, fallback):
            if os.name != 'nt':
                return fallback
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                    path, _ = winreg.QueryValueEx(key, folder_name)
                    return os.path.expandvars(path)
            except Exception:
                return fallback
                
        save_path = None
        if choice == "desktop":
            save_path = get_windows_folder("Desktop", os.path.join(os.path.expanduser("~"), "Desktop"))
        elif choice == "default":
            my_pics = get_windows_folder("My Pictures", os.path.join(os.path.expanduser("~"), "Pictures"))
            save_path = os.path.join(my_pics, "Screenshots")
        elif choice == "none":
            self.dialogue.show_message("屏幕截图", "已取消截图保存")
            return
        else:
            self.dialogue.show_message("屏幕截图", "无效的保存位置，已取消截图")
            return

        print(f"正在识别屏幕... 保存到: {choice}")
        
        # 2. 为了防止截图带上桌宠自己，先将桌宠隐藏并刷新页面缓冲
        self.parent.hide()
        
        def capture_and_restore():
            # 执行截图
            result = screen_shot.capture_screen_content(save_dir=save_path)
            
            # 截完图重新显示回来并置顶
            if hasattr(self.parent, "force_on_top"):
                self.parent.force_on_top()
            else:
                self.parent.show()
                self.parent.raise_()
                self.parent.activateWindow()
            
            print(result)
            self.dialogue.show_message("屏幕截图", result)
            
        # 使用 QTimer.singleShot 代替 time.sleep(0.2)
        QTimer.singleShot(300, capture_and_restore)

    def trigger_quit(self):
        """退出状态、草稿保存与动画兜底由主窗口统一处理。"""
        return self.parent.request_quit()

    def _open_configured_launcher(self, name, dialogue_title):
        self.parent.play_action("open_app")
        print(f"正在启动 {name}...")
        result = open_app.open_application(name)
        print(result)
        self.dialogue.show_message(dialogue_title, result)

        if getattr(self.parent, "is_macos", False):
            # 目标应用激活后做一次可见性兜底，避免桌宠被系统判定为隐藏。
            self.parent.show()
            QTimer.singleShot(250, self.parent.show)
        return result

    def do_open_app(self, app_name):
        return self._open_configured_launcher(app_name, "打开软件")

    def do_open_tool(self, tool_name):
        title = "启动VPN" if "vpn" in tool_name.casefold() or "v2ray" in tool_name.casefold() else "启动工具"
        return self._open_configured_launcher(tool_name, title)

    def toggle_startup(self, enabled=None):
        if enabled is None:
            enabled = not startup.is_startup_enabled()

        ok, result = startup.set_startup_enabled(bool(enabled))
        print(result)
        self.dialogue.show_message("开机自启动", result)

        return ok
