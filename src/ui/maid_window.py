import math
import random
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRectF, QSettings, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QRadialGradient
from PyQt6.QtWidgets import QApplication, QWidget

from src.config import ConfigError, load_animation_config
from src.core.numeric import bounded_float, bounded_int
from src.core.paths import runtime_root
from src.ui.dialogue import DialogueSystem
from src.ui.action import MaidActions
from src.ui.menu_controller import OptionMenuController
from src.ui.todo_reminder import TodoReminderManager
from src.ui.companion import CompanionManager
from src.ui.notion_sync import NotionSyncManager
from src.ui.shutdown import ShutdownController
from src.ui.sprite_player import SpriteLibrary, SpritePlayer

class MaidWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.is_dying = False
        self.shutdown_controller = ShutdownController(self)
        self.is_macos = sys.platform == "darwin"
        self.always_on_top = self._load_always_on_top_setting()

        # 素材未加载时的初始窗口大小（真实显示大小由当前动作画布决定）
        self.default_maid_width = 85
        self.default_maid_height = 85
        # 脚底中心相对窗口左上角的位置；切换动作/缩放/翻转时保持脚底在屏幕上不动。
        self._anchor_offset = (self.default_maid_width / 2.0, float(self.default_maid_height))
        self.current_clip = None
        self.is_flipped = False
        
        self.initUI()
        self.offset = QPoint()
        
        # 资源目录
        self.root_dir = str(runtime_root())
        self.current_action = "idle"
        self._edge_hidden = False
        self._edge_hidden_side = None
        self._deadline_guard_active = False
        self._todo_panel_open = False
        self._is_dragging = False
        self._is_double_click = False
        self._left_button_down = False
        self._last_context_menu_request_at = 0.0

        # 统一管理菜单可见状态与操作权限
        self.menu_controller = OptionMenuController()
        
        # 初始化各个子系统
        self.dialogue_system = DialogueSystem(self)
        self.maid_actions = MaidActions(self, self.dialogue_system)

        # 动作配置与素材库；窗口在 paintEvent 里自己绘制当前帧
        self.anim_cfg = self._load_animation_config()
        self.sprite_library = self._create_sprite_library()
        self.current_movie = None
        self.current_loop = True
        self.menu_interact_mode = False
        # 默认缩放下每个骨骼单位对应的逻辑像素（角色约 128 像素高）。
        self.base_unit_px = 0.44
        # 脚下阴影向下预留的逻辑像素
        self.shadow_pad_px = 6
        self.show_shadow = True
        self._fade_animation = None
        self.user_scale = 1.0
        self.min_user_scale = 0.2
        self.max_user_scale = 5.0
        self.scale_step = 0.1
        self._load_persisted_user_scale()
        self._custom_scale_adjusting = False
        self._custom_scale_backup = self.user_scale
        self._scale_preview_tip_timer = QTimer(self)
        self._scale_preview_tip_timer.setSingleShot(True)
        self._scale_preview_tip_timer.timeout.connect(self._on_scale_preview_stop)
        self._scale_preview_tip_delay_ms = 450
        self._keyboard_control_mode = False
        self._keyboard_move_step = 6
        self._keyboard_move_interval_ms = 16
        self._keyboard_move_direction = 0
        self._keyboard_fly_active = False
        self._keyboard_direct_fall_active = False
        self._keyboard_fly_step = 4
        self._keyboard_left_pressed = False
        self._keyboard_right_pressed = False
        self._keyboard_move_timer = QTimer(self)
        self._keyboard_move_timer.timeout.connect(self._on_keyboard_move_tick)

        # 空闲状态机：由 idle_mode 决定后续是 move/sit/sleep 的哪种组合。
        self.inactivity_stage = 0
        self.inactivity_timer = QTimer(self)
        self.inactivity_timer.setSingleShot(True)
        self.inactivity_timer.timeout.connect(self._on_inactivity_timeout)
        self._inactivity_deadline = None

        # 闲置散步计时器
        self.wander_timer = QTimer(self)
        self.wander_timer.timeout.connect(self._on_wander_tick)
        self.wander_speed = 0
        # walk_to 的目标横坐标；为 None 时是普通散步（在起点附近来回走）。
        self._walk_goal_x = None

        # 拖拽松手后若离开底边，缓慢降落到底边
        self._is_falling = False
        self._fall_x = 0.0
        self._fall_y = 0.0
        self._fall_start_y = 0.0
        self._fall_distance = 1.0
        self._fall_tick = 0
        self._fall_vertical_speed = 1.0
        self._fall_vertical_accel = 0.03
        self._fall_vertical_max_speed = 2.6
        self._fall_sway_amplitude = 16.0
        self._fall_sway_speed = 0.22
        self._fall_sway_phase = 0.0
        self._fall_drift_speed = 0.0
        self._fall_timer = QTimer(self)
        self._fall_timer.timeout.connect(self._on_fall_tick)

        # 非 macOS 平台保持定时置顶，避免被全屏程序遮挡。
        # macOS 下不启用，防止一直压在其他应用上方影响操作。
        self.topmost_timer = QTimer(self)
        self.topmost_timer.timeout.connect(self._keep_on_top)
        self._sync_topmost_timer()

        # 先播放 start 动画（若配置不存在则会在底层 fallback 到 idle 或返回 False）
        if not self.play_action("start", force_loop=False):
            self.play_action("idle")
        self._place_on_ground_initially()
            
        self._reset_inactivity_timer()
        self.todo_reminder_manager = TodoReminderManager(self)
        self.notion_sync_manager = NotionSyncManager(self)
        self.companion = CompanionManager(
            self, autonomy=str(QSettings("DigitMaid", "DigitMaid").value("ai/autonomy", "true")).lower() != "false")

#--------------------------------窗口层级与菜单状态----------------------------------------
    def _keep_on_top(self):
        if not self.always_on_top:
            return
        if self._is_menu_ui_active() or self._custom_scale_adjusting:
            return
        # 仅提升Z轴顺序，不窃取焦点，避免影响用户打字
        self.raise_()

    def _default_always_on_top(self):
        return not self.is_macos

    def _load_always_on_top_setting(self):
        settings = QSettings("DigitMaid", "DigitMaid")
        saved_value = settings.value("ui/always_on_top", None)
        if saved_value is None:
            return self._default_always_on_top()

        if isinstance(saved_value, bool):
            return saved_value

        value = str(saved_value).strip().lower()
        if value in ("1", "true", "yes", "on"):
            return True
        if value in ("0", "false", "no", "off"):
            return False
        return self._default_always_on_top()

    def _sync_topmost_timer(self):
        if not hasattr(self, "topmost_timer"):
            return

        if self.always_on_top:
            if not self.topmost_timer.isActive():
                self.topmost_timer.start(1000)
        else:
            self.topmost_timer.stop()

    def is_always_on_top_enabled(self):
        return bool(getattr(self, "always_on_top", False))

    def set_always_on_top_enabled(self, enabled):
        enabled = bool(enabled)
        if self.always_on_top == enabled:
            return True, "已开启始终置顶" if enabled else "已关闭始终置顶"

        self.always_on_top = enabled
        settings = QSettings("DigitMaid", "DigitMaid")
        settings.setValue("ui/always_on_top", enabled)
        settings.sync()

        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()
            if enabled:
                self.raise_()

        self._sync_topmost_timer()
        return True, "已开启始终置顶" if enabled else "已关闭始终置顶"

    def _is_menu_ui_active(self):
        if getattr(self, "menu_interact_mode", False):
            return True

        if self._is_todo_panel_effectively_open():
            return True

        controller = getattr(self, "menu_controller", None)
        if controller is not None and controller.is_ui_locked:
            return True

        if getattr(self, "_list_menu_open", False):
            return True

        actions = getattr(self, "maid_actions", None)
        if actions is None:
            return False

        circular_menu = getattr(actions, "circular_menu", None)
        if circular_menu is None:
            return False

        return bool(getattr(circular_menu, "isVisible", lambda: False)())

    def _is_todo_panel_effectively_open(self):
        if getattr(self, "_todo_panel_open", False):
            return True

        controller = getattr(self, "menu_controller", None)
        if controller is not None and getattr(controller, "is_todo_panel_open", False):
            return True

        actions = getattr(self, "maid_actions", None)
        todo_panel = getattr(actions, "todo_panel", None) if actions is not None else None
        return todo_panel is not None and bool(getattr(todo_panel, "isVisible", lambda: False)())

    def _operation_allowed(self, operation_name):
        if self.is_dying or self._edge_hidden:
            return False

        controller = getattr(self, "menu_controller", None)
        if controller is None:
            return True
        return controller.allows(operation_name)

#--------------------------------贴边隐藏逻辑----------------------------------------
    def set_deadline_guard_active(self, active):
        """Keep the pet fully visible while an unfinished DDL is close."""

        active = bool(active)
        changed = self._deadline_guard_active != active
        self._deadline_guard_active = active
        if not active:
            return changed

        hidden_side = self._edge_hidden_side if self._edge_hidden else None
        should_raise = changed or hidden_side is not None or not self.isVisible()
        if hidden_side is not None:
            self._wake_from_edge_hidden_mode()
            screen_geo = self.screen().availableGeometry()
            margin = 24
            if hidden_side == "left":
                target_x = screen_geo.left() + margin
            else:
                target_x = screen_geo.right() - self.width() - margin + 1
            target_y = max(screen_geo.top(), min(self.y(), self._bottom_y_limit()))
            self.move(target_x, target_y)

        if not self.isVisible():
            self.show()
        if should_raise:
            self.raise_()
        return changed

    def _edge_hide_side_for_x(self, x=None, tolerance=2):
        if x is None:
            x = self.x()

        screen_geo = self.screen().availableGeometry()
        min_x = screen_geo.left()
        max_x = screen_geo.right() - self.width()

        if x <= min_x + tolerance:
            return "left"
        if x >= max_x - tolerance:
            return "right"
        return None

    def _snap_to_horizontal_edge(self, side):
        side = str(side).lower()
        if side not in ("left", "right"):
            return

        screen_geo = self.screen().availableGeometry()
        target_y = max(screen_geo.top(), min(self.y(), self._bottom_y_limit()))
        if side == "left":
            target_x = screen_geo.left()
        else:
            # QRect.right() 是包含端点，+1 才是视觉上的真正贴右边。
            target_x = screen_geo.right() - self.width() + 1

        self.move(target_x, target_y)

    def _enter_edge_hidden_mode(self, side):
        if self.is_dying or self._custom_scale_adjusting:
            return False
        # 隐藏前读取最新待办，避免 30 秒定时检查的间隙误入临期隐藏状态。
        manager = getattr(self, "todo_reminder_manager", None)
        if manager is not None:
            manager.refresh_desktop_guard()
        if self._deadline_guard_active:
            return False

        side = str(side).lower()
        if side not in ("left", "right"):
            return False

        self._edge_hidden = True
        self._edge_hidden_side = side
        self._is_dragging = False
        self._stop_inactivity_timer(reset_stage=True)
        self.wander_timer.stop()
        self._stop_fall()
        self.dialogue_system.hide_dialogue()

        actions = getattr(self, "maid_actions", None)
        if actions is not None:
            circular_menu = getattr(actions, "circular_menu", None)
            if circular_menu is not None and getattr(circular_menu, "isVisible", lambda: False)():
                circular_menu.close_menu()

        self.menu_interact_mode = False
        hide_flipped = side == "left"
        if self.current_action != "hide" or getattr(self, "is_flipped", False) != hide_flipped:
            if not self.play_action("hide", force_loop=True, is_flipped=hide_flipped):
                self._edge_hidden = False
                self._edge_hidden_side = None
                return False

        self._snap_to_horizontal_edge(side)
        return True

    def _wake_from_edge_hidden_mode(self):
        if not self._edge_hidden:
            return False

        wake_from_left = self._edge_hidden_side == "left"
        self._edge_hidden = False
        self._edge_hidden_side = None

        if not self._is_at_bottom_boundary() and not self._allow_air_interaction():
            self._start_fall_to_bottom()
            return True

        self.play_action("idle", is_flipped=wake_from_left)
        if self.current_action == "idle":
            self._reset_inactivity_timer()
        return True

#--------------------------------窗口初始化与动画配置----------------------------------------
    def initUI(self):
        # ... (保持不变)
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        if self.is_macos:
            # 在 macOS 上避免 Tool 窗口因应用失焦而被系统自动隐藏。
            always_show_attr = getattr(Qt.WidgetAttribute, "WA_MacAlwaysShowToolWindow", None)
            if always_show_attr is not None:
                self.setAttribute(always_show_attr, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        
        # 获取屏幕尺寸
        screen = QApplication.primaryScreen().availableGeometry()
        maid_width = self.default_maid_width
        maid_height = self.default_maid_height
        
        # 计算左下角位置 (加上一点边距)；有素材后由 _place_on_ground_initially 落到地面
        x = screen.left() + 100
        y = screen.bottom() - maid_height

        self.setGeometry(x, y, maid_width, maid_height)
        self.setWindowTitle('DigitMaid')

    def _load_animation_config(self):
        try:
            cfg = load_animation_config()

            saved_idle_mode = str(
                QSettings("DigitMaid", "DigitMaid").value("mode/idle_mode", "")
            ).strip().lower()
            if saved_idle_mode in ("default", "sport", "lazy"):
                cfg["idle_mode"] = saved_idle_mode
            
            # 新增：读取上次保存的 fall_mode 并覆盖
            saved_fall_mode = str(
                QSettings("DigitMaid", "DigitMaid").value("mode/fall_mode", "")
            ).strip().lower()
            if saved_fall_mode in ("smooth", "direct", "none"):
                cfg["fall_mode"] = saved_fall_mode
                # 同时更新 smooth_fall 字段以保持兼容性
                cfg["smooth_fall"] = (saved_fall_mode == "smooth")

            return cfg
        except ConfigError as e:
            print(f"读取动作配置失败: {e}")
            return {}

    def play_action(self, action_name, force_loop=None, is_flipped=None):
        # 退出是终态：菜单收尾、落地、待机等迟到回调不能覆盖 die 动画。
        if self.is_dying and action_name != "die":
            return False
        # 隐藏态期间只允许维持 hide 动作；其余动作需等点击唤醒后再执行。
        if self._edge_hidden and action_name != "hide":
            return False

        # 预览调节期间禁止切到 idle，避免任何遗漏路径触发待机动作
        if self._custom_scale_adjusting and action_name == "idle":
            return False

        # 空中不进入 idle，避免在未落地时提前触发待机计时
        if action_name == "idle" and self._get_fall_mode() != "none" and not self._is_at_bottom_boundary(tolerance=0):
            return False

        actions = self.anim_cfg.get("actions", {})
        loops = self.anim_cfg.get("loops", {})

        # 优先使用新结构；如果没有则回退旧结构
        gif_file = actions.get(action_name) or actions.get("idle")
        loop_value = loops.get(action_name, loops.get("idle", True))

        if not gif_file:
            animations = self.anim_cfg.get("animations", {})
            action_cfg = animations.get(action_name) or animations.get("idle")
            if not action_cfg:
                return False
            gif_file = action_cfg.get("file", "")
            loop_value = action_cfg.get("loop", True)

        if not gif_file:
            return False

        # 允许在 yaml 里用逗号分隔配置多个动作，并在播放时随机抽取其中一个
        candidates = [name.strip() for name in str(gif_file).split(",") if name.strip()]
        available = [name for name in candidates if self.sprite_library.available(name)]
        if not available:
            print(f"动作素材不存在: {action_name} -> {gif_file}")
            return False
        clip = self.sprite_library.clip(random.choice(available))
        if clip is None:
            return False

        # 素材确认可用后才切换：失败时保留当前动作和待机计时，避免桌宠卡在无计时的状态。
        # 切换动作会暂停待机计时；回到 idle 时在末尾重新开始。
        self._stop_inactivity_timer(reset_stage=True)

        anchor = self._anchor_global()
        if self.current_movie is not None:
            try:
                self.current_movie.frameChanged.disconnect(self._on_frame_changed)
            except (TypeError, RuntimeError):
                pass
            self.current_movie.stop()
            self.current_movie.deleteLater()

        self.current_loop = loop_value if force_loop is None else force_loop
        # 父对象设为窗口：播放器的帧计时器随窗口销毁
        movie = SpritePlayer(clip, loop=bool(self.current_loop), parent=self)
        movie.frameChanged.connect(self._on_frame_changed)

        self.current_action = action_name
        self.current_movie = movie
        self.current_clip = clip
        if is_flipped is not None:
            self.is_flipped = bool(is_flipped)
        self._apply_clip_geometry(anchor)
        movie.start()
        self.update()

        # 只有在 idle 状态下才允许计时器流动
        if action_name == "idle" and hasattr(self, 'inactivity_timer'):
            self._reset_inactivity_timer()

        return True

    def _create_sprite_library(self):
        root = Path(self.root_dir)
        cfg = self.anim_cfg or {}
        sprite_dir = root / cfg.get("sprite_dir", "resource/wisdel/hd")
        gif_dir = root / cfg.get("base_dir", "resource/wisdel/皮肤素材/可用素材")
        return SpriteLibrary(sprite_dir, gif_dir, cache_limit=6)

#--------------------------------大小调整--------------------------------
    def _units_to_px(self):
        return self.base_unit_px * self.user_scale

    def _clip_layout(self, clip=None):
        """返回 (帧像素到逻辑像素的倍率, 窗口宽, 窗口高, 脚底 x, 脚底 y)。"""
        clip = clip or self.current_clip
        if clip is None:
            return 1.0, self.default_maid_width, self.default_maid_height, self.default_maid_width / 2.0, float(self.default_maid_height)
        k = self._units_to_px() / clip.scale
        width = max(1, int(math.ceil(clip.canvas.width() * k)))
        anchor_x = clip.anchor.x() * k
        anchor_y = clip.anchor.y() * k
        height = max(1, int(math.ceil(max(clip.canvas.height() * k, anchor_y + self.shadow_pad_px))))
        if self.is_flipped:
            anchor_x = width - anchor_x
        return k, width, height, anchor_x, anchor_y

    def _get_target_maid_size(self):
        _, width, height, _, _ = self._clip_layout()
        return width, height

    def _anchor_global(self):
        """脚底中心在屏幕上的坐标。"""
        offset_x, offset_y = self._anchor_offset
        return QPointF(self.x() + offset_x, self.y() + offset_y)

    def body_center_global(self):
        """角色身体中心（脚底向上约半个身高），供菜单和气泡定位。"""
        anchor = self._anchor_global()
        body_height = 128 * self.user_scale * (self.base_unit_px / 0.44)
        return QPoint(int(round(anchor.x())), int(round(anchor.y() - body_height * 0.5)))

    def _apply_clip_geometry(self, anchor=None):
        """按当前动作和缩放调整窗口大小，并让脚底保持在 anchor（默认为当前脚底位置）。"""
        if anchor is None:
            anchor = self._anchor_global()
        _, width, height, anchor_x, anchor_y = self._clip_layout()
        screen_geo = self._screen_geometry(anchor.toPoint())
        new_x = int(round(anchor.x() - anchor_x))
        new_y = int(round(anchor.y() - anchor_y))
        # 横向允许角色画布超出屏幕，但脚底必须留在屏幕内；纵向脚底不能低于地面。
        min_x = screen_geo.left() - int(anchor_x) if self._edge_hidden else screen_geo.left()
        max_x = screen_geo.right() - width + 1
        if not self._edge_hidden:
            new_x = max(min_x, min(new_x, max_x))
        new_y = min(new_y, screen_geo.bottom() - int(round(anchor_y)))
        new_y = max(screen_geo.top(), new_y)

        self._anchor_offset = (anchor_x, anchor_y)
        self.setFixedSize(width, height)
        self.move(new_x, new_y)

    def _resize_maid_preserving_bottom_left(self, target_width, target_height):
        # 兼容旧调用：尺寸由动作画布决定，这里只需按脚底重新排布。
        self._apply_clip_geometry()

    def _place_on_ground_initially(self):
        screen_geo = self._screen_geometry()
        self.move(self.x(), self._bottom_y_limit())
        if self.x() + self.width() > screen_geo.right():
            self.move(screen_geo.right() - self.width() + 1, self.y())

    def _screen_geometry(self, point=None):
        """point 所在屏幕（默认窗口所在屏幕）的可用区域，支持多显示器。"""
        screen = QApplication.screenAt(point) if point is not None else None
        if screen is None:
            screen = self.screen() or QApplication.primaryScreen()
        return screen.availableGeometry()

    def fade_in(self, duration_ms=450):
        """启动时淡入。"""
        self.setWindowOpacity(0.0)
        animation = QPropertyAnimation(self, b"windowOpacity", self)
        animation.setDuration(duration_ms)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.start()
        self._fade_animation = animation

    def paintEvent(self, event):
        movie = self.current_movie
        frame = movie.current_frame() if movie is not None else None
        clip = self.current_clip
        if frame is None or clip is None:
            return
        k, width, _, anchor_x, anchor_y = self._clip_layout()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self.show_shadow and self._should_draw_shadow():
            self._paint_shadow(painter, anchor_x, anchor_y)

        if self.is_flipped:
            painter.translate(width, 0)
            painter.scale(-1, 1)
        target = QRectF(frame.x * k, frame.y * k, frame.image.width() * k, frame.image.height() * k)
        painter.drawImage(target, frame.image)
        painter.end()

    def _should_draw_shadow(self):
        if self._edge_hidden or self._is_falling or self.current_action in ("fly", "sweat", "hide"):
            return False
        return self._is_at_bottom_boundary(tolerance=3)

    def _paint_shadow(self, painter, anchor_x, anchor_y):
        radius_x = 46 * self.user_scale * (self.base_unit_px / 0.44)
        radius_y = max(3.0, radius_x * 0.16)
        center = QPointF(anchor_x, anchor_y - radius_y * 0.2)
        gradient = QRadialGradient(center, radius_x)
        gradient.setColorAt(0.0, QColor(20, 14, 18, 92))
        gradient.setColorAt(0.6, QColor(20, 14, 18, 40))
        gradient.setColorAt(1.0, QColor(20, 14, 18, 0))
        painter.save()
        painter.translate(center)
        painter.scale(1.0, radius_y / radius_x)
        painter.translate(-center)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(center, radius_x, radius_x)
        painter.restore()

    def _clamp_user_scale(self, value):
        return bounded_float(
            value,
            default=1.0,
            minimum=self.min_user_scale,
            maximum=self.max_user_scale,
        )

    def _load_persisted_user_scale(self):
        settings = QSettings("DigitMaid", "DigitMaid")
        saved_value = settings.value("ui/user_scale", self.user_scale)
        try:
            saved_scale = float(saved_value)
        except (TypeError, ValueError):
            saved_scale = self.user_scale
        self.user_scale = self._clamp_user_scale(saved_scale)

    def _save_persisted_user_scale(self):
        settings = QSettings("DigitMaid", "DigitMaid")
        settings.setValue("ui/user_scale", float(self.user_scale))
        settings.sync()

    def begin_custom_scale_adjustment(self):
        if not self._custom_scale_adjusting:
            self._custom_scale_backup = float(self.user_scale)
        self._custom_scale_adjusting = True
        if hasattr(self, "menu_controller"):
            self.menu_controller.set_custom_scale_adjusting(True)
        self._scale_preview_tip_timer.stop()
        self.wander_timer.stop()
        self._stop_inactivity_timer(reset_stage=False)
        if self._is_falling:
            self._stop_fall()
        return True, f"当前预览倍率: {self.user_scale:.1f}"

    def confirm_custom_scale_adjustment(self):
        if not self._custom_scale_adjusting:
            return True, f"当前倍率: {self.user_scale:.1f}"
        self._custom_scale_adjusting = False
        if hasattr(self, "menu_controller"):
            self.menu_controller.set_custom_scale_adjusting(False)
        self._scale_preview_tip_timer.stop()
        self._custom_scale_backup = float(self.user_scale)
        self._save_persisted_user_scale()
        if not getattr(self, "menu_interact_mode", False) and self.current_action == "idle":
            self._reset_inactivity_timer()
        return True, f"已保存倍率: {self.user_scale:.1f}"

    def cancel_custom_scale_adjustment(self):
        if not self._custom_scale_adjusting:
            return True, "已取消（没有未保存的自定义调整）"

        self._custom_scale_adjusting = False
        if hasattr(self, "menu_controller"):
            self.menu_controller.set_custom_scale_adjusting(False)
        self._scale_preview_tip_timer.stop()
        backup = float(self._custom_scale_backup)
        ok, _ = self.set_maid_scale_factor(backup)
        if not getattr(self, "menu_interact_mode", False) and self.current_action == "idle":
            self._reset_inactivity_timer()
        if ok:
            return True, f"已恢复到未保存前的倍率: {self.user_scale:.1f}"
        return False, "恢复大小失败"

    def _schedule_scale_preview_tip(self):
        if not self._custom_scale_adjusting:
            return
        self._scale_preview_tip_timer.start(self._scale_preview_tip_delay_ms)

    def _on_scale_preview_stop(self):
        if not self._custom_scale_adjusting:
            return
        if hasattr(self, "dialogue_system"):
            self.dialogue_system.show_message("自定义大小", f"当前放大倍数: {self.user_scale:.1f}x")

    def adjust_scale_by_wheel_delta(self, delta):
        if not self._custom_scale_adjusting:
            return False

        if delta == 0:
            return False

        delta = bounded_int(delta, default=0, minimum=-12000, maximum=12000)
        step_count = delta // 120 if delta >= 0 else -((-delta) // 120)
        if step_count == 0:
            step_count = 1 if delta > 0 else -1

        old_scale = self.user_scale
        self.user_scale = self._clamp_user_scale(self.user_scale + step_count * self.scale_step)
        if self.user_scale == old_scale:
            return False

        if self._apply_user_scale_to_current_movie():
            self._sync_open_circular_menu_scale()
            self._schedule_scale_preview_tip()
            return True

        ok, _ = self.set_maid_scale_factor(self.user_scale)
        if ok:
            self._sync_open_circular_menu_scale()
            self._schedule_scale_preview_tip()
        return ok

    def _sync_open_circular_menu_scale(self):
        actions = getattr(self, "maid_actions", None)
        if actions is None:
            return
        menu = getattr(actions, "circular_menu", None)
        if menu is None:
            return
        if not getattr(menu, "isVisible", lambda: False)():
            return
        if hasattr(menu, "sync_menu_scale_from_maid"):
            menu.sync_menu_scale_from_maid()

    def start_keyboard_control_mode(self):
        if getattr(self, "_custom_scale_adjusting", False):
            return False, "请先点击“保存”或“返回”结束自定义大小。"

        if self._keyboard_control_mode:
            self.force_on_top()
            self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
            return True, "控制移动已开启：按 A / D 移动，按 Esc 退出。"

        self._keyboard_control_mode = True
        self._keyboard_move_direction = 0
        self._keyboard_fly_active = False
        self._keyboard_direct_fall_active = False
        self._keyboard_left_pressed = False
        self._keyboard_right_pressed = False
        self._keyboard_move_timer.stop()
        self.menu_interact_mode = True
        self._stop_inactivity_timer(reset_stage=True)
        self.wander_timer.stop()
        self._ensure_keyboard_stand_animation()
        self.force_on_top()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        return True, "控制移动已开启：按 A / D 移动，W/↑/空格上升，S/↓下落，按 Esc 退出。"

    def stop_keyboard_control_mode(self, show_tip=False):
        if not self._keyboard_control_mode:
            return False, "控制移动未开启。"

        self._keyboard_control_mode = False
        self._keyboard_move_direction = 0
        self._keyboard_fly_active = False
        self._keyboard_direct_fall_active = False
        self._keyboard_left_pressed = False
        self._keyboard_right_pressed = False
        self._keyboard_move_timer.stop()

        if not self._is_at_bottom_boundary() and not self._allow_air_interaction():
            self._start_fall_to_bottom()

        controller = getattr(self, "menu_controller", None)
        menu_open = controller.is_menu_open if controller is not None else False
        if menu_open or self._custom_scale_adjusting:
            self.menu_interact_mode = True
            self.play_action("interact", force_loop=True)
        else:
            self.menu_interact_mode = False
            if self.current_action != "idle":
                self.play_action("idle")
            else:
                self._reset_inactivity_timer()

        if show_tip:
            self.dialogue_system.show_message("控制移动", "已退出控制移动。")
        return True, "已退出控制移动。"

    def _move_by_keyboard_step(self, direction):
        if not self._keyboard_control_mode:
            return False

        if direction == 0:
            return False

        self._set_facing_by_direction(direction)

        if (
            not self._is_at_bottom_boundary()
            and not self._allow_air_interaction()
            and not self._keyboard_fly_active
            and not self._is_falling
        ):
            self._start_fall_to_bottom()
            return False

        screen_geo = self.screen().availableGeometry()
        offset = self._keyboard_move_step if direction > 0 else -self._keyboard_move_step
        new_x = self.x() + offset
        min_x = screen_geo.left()
        max_x = screen_geo.right() - self.width()
        new_x = max(min_x, min(new_x, max_x))

        if new_x == self.x():
            return False

        if not self._keyboard_fly_active and not self._is_falling:
            self._ensure_keyboard_move_animation(direction)
        self.move(new_x, self.y())
        return True

    def _ensure_keyboard_move_animation(self, direction):
        expected_flipped = direction < 0
        current_flipped = bool(getattr(self, "is_flipped", False))
        if self.current_action != "move" or current_flipped != expected_flipped:
            self.play_action("move", force_loop=True, is_flipped=expected_flipped)

    def _set_facing_by_direction(self, direction):
        if direction == 0:
            return

        expected_flipped = direction < 0
        if bool(getattr(self, "is_flipped", False)) == expected_flipped:
            return

        self._set_flipped(expected_flipped)

    def _set_flipped(self, flipped):
        """切换朝向：画面镜像，同时平移窗口保持脚底不动。"""
        flipped = bool(flipped)
        if self.is_flipped == flipped:
            return
        anchor = self._anchor_global()
        self.is_flipped = flipped
        self._apply_clip_geometry(anchor)
        self.update()

    def _ensure_keyboard_stand_animation(self):
        if self.current_action != "idle":
            self.play_action("idle", force_loop=True)

    def _move_up_by_keyboard_step(self):
        if not self._keyboard_control_mode:
            return False

        if getattr(self, "_is_falling", False):
            self._stop_fall()

        screen_geo = self.screen().availableGeometry()
        new_y = max(screen_geo.top(), self.y() - self._keyboard_fly_step)
        if new_y == self.y():
            return False

        if self.current_action != "fly":
            self.play_action("fly", force_loop=True)

        self.move(self.x(), new_y)
        return True

    def _set_keyboard_move_direction(self, direction):
        if not self._keyboard_control_mode:
            return False

        direction = -1 if direction < 0 else (1 if direction > 0 else 0)
        self._keyboard_move_direction = direction
        if direction == 0:
            if not self._keyboard_fly_active:
                self._keyboard_move_timer.stop()
            if not self._keyboard_fly_active:
                self._ensure_keyboard_stand_animation()
            return True

        self._move_by_keyboard_step(direction)
        if not self._keyboard_move_timer.isActive():
            self._keyboard_move_timer.start(self._keyboard_move_interval_ms)
        return True

    def _sync_keyboard_direction_from_pressed_keys(self):
        left_pressed = bool(getattr(self, "_keyboard_left_pressed", False))
        right_pressed = bool(getattr(self, "_keyboard_right_pressed", False))

        if left_pressed and not right_pressed:
            self._set_keyboard_move_direction(-1)
            return

        if right_pressed and not left_pressed:
            self._set_keyboard_move_direction(1)
            return

        if not left_pressed and not right_pressed:
            self._set_keyboard_move_direction(0)

    def _on_keyboard_move_tick(self):
        if not self._keyboard_control_mode:
            self._keyboard_move_timer.stop()
            return

        if self._keyboard_fly_active:
            self._move_up_by_keyboard_step()

        direction = int(getattr(self, "_keyboard_move_direction", 0))
        if direction == 0 and not self._keyboard_fly_active:
            self._keyboard_move_timer.stop()
            self._ensure_keyboard_stand_animation()
            return

        moved = True
        if direction != 0:
            moved = self._move_by_keyboard_step(direction)

        if not moved and not self._keyboard_fly_active:
            self._keyboard_move_timer.stop()
            self._ensure_keyboard_stand_animation()

    def set_maid_scale_factor(self, value):
        try:
            target_scale = float(value)
        except (TypeError, ValueError, OverflowError):
            return False, "请输入 0.2 到 5.0 之间的数字"
        if not math.isfinite(target_scale):
            return False, "请输入有限的缩放数字"

        self.user_scale = self._clamp_user_scale(target_scale)
        if self._apply_user_scale_to_current_movie():
            if not self._custom_scale_adjusting:
                self._save_persisted_user_scale()
            return True, f"当前缩放倍数: {self.user_scale:.2f}"

        # 没有当前动画时，也按默认尺寸缩放窗口，保持设置即时生效
        target_width, target_height = self._get_target_maid_size()
        self._resize_maid_preserving_bottom_left(target_width, target_height)
        if not self._custom_scale_adjusting:
            self._save_persisted_user_scale()
        return True, f"当前缩放倍数: {self.user_scale:.2f}"

    def _apply_user_scale_to_current_movie(self):
        if self.current_movie is None:
            return False
        self._apply_clip_geometry()
        self.update()
        return True

#--------------------------------动画帧回调与动作收尾--------------------------------
    def _on_frame_changed(self, frame_number):
        sender_movie = self.sender()
        if sender_movie is None or sender_movie is not self.current_movie:
            return
            
        self.update()

        # 检查是否到达最后一帧
        frame_count = sender_movie.frameCount()
        if frame_count <= 0:
            return
        if frame_number >= frame_count - 1:
            if not self.current_loop:
                sender_movie.stop()
                self._on_action_finished()

    def _on_action_finished(self):
        # 退出判定必须先于隐藏、预览、菜单和下落分支，否则会重播循环动作。
        if self.is_dying:
            self.shutdown_controller.finish()
            return
        if self._edge_hidden:
            self._stop_inactivity_timer(reset_stage=True)
            self.wander_timer.stop()
            hide_flipped = self._edge_hidden_side == "left"
            if self.current_action != "hide":
                self.play_action("hide", force_loop=True, is_flipped=hide_flipped)
            elif self.current_movie is not None:
                self.current_movie.start()
            return

        if self._custom_scale_adjusting:
            self._stop_inactivity_timer(reset_stage=True)
            self.wander_timer.stop()
            if self.current_action != "interact":
                self.play_action("interact", force_loop=True)
            elif self.current_movie is not None:
                self.current_movie.start()
            return

        if self._keyboard_control_mode:
            self._stop_inactivity_timer(reset_stage=True)
            self.wander_timer.stop()
            if self._keyboard_fly_active:
                if self.current_action != "fly":
                    self.play_action("fly", force_loop=True)
            elif int(getattr(self, "_keyboard_move_direction", 0)) != 0:
                self._ensure_keyboard_move_animation(self._keyboard_move_direction)
            else:
                self._ensure_keyboard_stand_animation()
            return

        # 待办面板允许拖动和下落；物理动作优先于待办的交互待机状态。
        if self._is_falling and not self._is_at_bottom_boundary(tolerance=0):
            if self.current_action != "fly":
                self.play_action("fly", force_loop=True)
            return

        # 菜单打开期间锁定为 interact，避免动作结束后误回 idle
        if self._is_menu_ui_active():
            self._stop_inactivity_timer(reset_stage=True)
            if self.current_action != "interact":
                self.play_action("interact", force_loop=True)
            elif self.current_movie is not None:
                self.current_movie.start()
            return

        if self.current_loop:
            # 循环动作：重头继续播放
            if self.current_movie is not None:
                self.current_movie.start()
        else:
            # 非循环动作结束后回到 idle，play_action 内部会自动接管并重新启动计时器
            if self.current_action != "idle":
                self.play_action("idle")

#--------------------------------待机状态机--------------------------------
    def _on_wander_tick(self):
        if self._edge_hidden:
            self.wander_timer.stop()
            return
        if self._keyboard_control_mode:
            self.wander_timer.stop()
            return

        controller = getattr(self, "menu_controller", None)
        if controller is not None and not controller.policy.allow_wander:
            self.wander_timer.stop()
            return

        if self._is_menu_ui_active():
            self.wander_timer.stop()
            return

        if self._custom_scale_adjusting:
            self.wander_timer.stop()
            return

        if self.current_action != "move" or self.inactivity_stage != 1:
            self.wander_timer.stop()
            return

        if self._walk_goal_x is not None:
            self._step_toward_goal()
            return

        new_x = self.x() + self.wander_speed
        screen_geo = self.screen().availableGeometry()
        idle_mode = self._get_idle_mode()
        
        start_x = getattr(self, 'wander_start_x', self.x())

        if idle_mode == "sport":
            # 运动模式取消起点范围边界，仅在屏幕边缘反弹。
            if new_x < screen_geo.left():
                new_x = screen_geo.left()
                self.wander_speed *= -1
                self._set_flipped(False)
            elif new_x + self.width() > screen_geo.right():
                new_x = screen_geo.right() - self.width()
                self.wander_speed *= -1
                self._set_flipped(True)
        else:
            # 其他模式：碰到屏幕边缘或超出起点范围则转身。
            if new_x < screen_geo.left() or new_x < start_x - 100:
                new_x = max(screen_geo.left(), start_x - 100)
                self.wander_speed *= -1
                self._set_flipped(False)
            elif new_x + self.width() > screen_geo.right() or new_x > start_x + 100:
                new_x = min(screen_geo.right() - self.width(), start_x + 100)
                self.wander_speed *= -1
                self._set_flipped(True)
            
        self.move(new_x, self.y())

    def _reset_inactivity_timer(self):
        self.inactivity_stage = 0
        self._start_inactivity_timer(15000) # 15秒后按待机模式进入下一阶段

    def _start_inactivity_timer(self, duration_ms):
        if self._edge_hidden or self._keyboard_control_mode:
            self._inactivity_deadline = None
            self.inactivity_timer.stop()
            return

        controller = getattr(self, "menu_controller", None)
        if controller is not None and not controller.policy.allow_idle_timer:
            self._inactivity_deadline = None
            self.inactivity_timer.stop()
            return

        if self._is_menu_ui_active() or self._custom_scale_adjusting:
            self._inactivity_deadline = None
            self.inactivity_timer.stop()
            return

        duration_ms = bounded_int(
            duration_ms,
            default=15000,
            minimum=1,
            maximum=2_147_483_647,
        )
        self._inactivity_deadline = time.monotonic() + (duration_ms / 1000.0)
        self.inactivity_timer.start(duration_ms)

    def _stop_inactivity_timer(self, reset_stage=False):
        self.inactivity_timer.stop()
        self._inactivity_deadline = None
        if reset_stage:
            self.inactivity_stage = 0

    def _on_inactivity_timeout(self):
        if self._edge_hidden or self._keyboard_control_mode:
            self._stop_inactivity_timer(reset_stage=True)
            self.wander_timer.stop()
            return

        if self._custom_scale_adjusting:
            self._stop_inactivity_timer(reset_stage=False)
            return

        # 防止计时器在临界点被 stop/restart 后仍触发陈旧 timeout，误打断当前动作
        deadline = self._inactivity_deadline
        if deadline is None:
            return

        if time.monotonic() + 0.05 < deadline:
            return

        self._inactivity_deadline = None

        # 按住鼠标（准备拖拽）期间不推进待机状态，稍后再看
        if getattr(self, "_left_button_down", False) or self._is_dragging:
            self._start_inactivity_timer(5000)
            return

        # 菜单打开期间不进入 idle/sit/sleep 状态机，保持 interact
        if self._is_menu_ui_active():
            self._stop_inactivity_timer(reset_stage=True)
            if self.current_action != "interact":
                self.play_action("interact", force_loop=True)
            return

        idle_mode = self._get_idle_mode()
        if idle_mode == "sport":
            self._on_inactivity_timeout_sport()
        elif idle_mode == "lazy":
            self._on_inactivity_timeout_lazy()
        else:
            self._on_inactivity_timeout_default()

    WALK_TO_SPEED = 6  # 每 50ms 的像素数，比散步快，走远路不拖沓

    def walk_to(self, target_x):
        """走到指定横坐标（窗口左边缘）后站定，用于「去左边」「过来」这类指令；返回是否出发。"""
        if self._edge_hidden or self._keyboard_control_mode or self.is_dying:
            return False
        area = self.screen().availableGeometry()
        target_x = int(max(area.left(), min(target_x, area.right() - self.width() + 1)))
        distance = target_x - self.x()
        if abs(distance) < 12:
            return False
        direction = 1 if distance > 0 else -1
        self._walk_goal_x = target_x
        self.wander_speed = direction * self.WALK_TO_SPEED
        self.wander_start_x = self.x()
        self.play_action("move", is_flipped=(direction < 0))
        self.inactivity_stage = 1
        # 待机计时要比路程长，否则走到一半会被切换成坐下。
        self._start_inactivity_timer(int(abs(distance) / self.WALK_TO_SPEED * 50) + 5000)
        self.wander_timer.start(50)
        return True

    def _step_toward_goal(self):
        goal = self._walk_goal_x
        new_x = self.x() + self.wander_speed
        if (self.wander_speed > 0 and new_x >= goal) or (self.wander_speed < 0 and new_x <= goal):
            self.move(goal, self.y())
            self._walk_goal_x = None
            self.wander_timer.stop()
            self.play_action("idle")
            self._reset_inactivity_timer()
            return
        self.move(new_x, self.y())

    def _enter_wander_stage(self):
        # 15s无互动后进入移动阶段，并开启散步定时器。
        self._walk_goal_x = None
        direction = random.choice([-1, 1])
        self.wander_speed = direction * 2
        self.wander_start_x = self.x()
        self.play_action("move", is_flipped=(direction < 0))
        self.inactivity_stage = 1
        self._start_inactivity_timer(15000)
        self.wander_timer.start(50)

    def _on_inactivity_timeout_default(self):
        if self.inactivity_stage == 0:
            self._enter_wander_stage()
            return

        if self.inactivity_stage == 1:
            self.wander_timer.stop()
            self.play_action("sit")
            self.inactivity_stage = 2
            self._start_inactivity_timer(15000)
            return

        self.play_action("sleep")
        self.inactivity_stage = 0
        self._start_inactivity_timer(45000)

    def _on_inactivity_timeout_sport(self):
        if self.inactivity_stage == 0:
            self._enter_wander_stage()
            return

        if self.inactivity_stage != 1:
            self.inactivity_stage = 0
            self.play_action("idle")
            return

        if random.random() < 0.25:
            self.wander_timer.stop()
            self.play_action("sit")
            self.inactivity_stage = 0
        else:
            # 75% 概率保持运动，不触发坐下。
            self.inactivity_stage = 1
            if self.current_action != "move":
                self.play_action("move", is_flipped=(self.wander_speed < 0))
            if not self.wander_timer.isActive():
                self.wander_timer.start(50)
        self._start_inactivity_timer(15000)

    def _on_inactivity_timeout_lazy(self):
        # 懒惰模式固定两段：先坐下，再睡眠；睡眠后不再循环。
        if self.inactivity_stage != 2:
            self.wander_timer.stop()
            self.play_action("sit")
            self.inactivity_stage = 2
            self._start_inactivity_timer(15000)
            return

        self.play_action("sleep")
        self._stop_inactivity_timer(reset_stage=False)

#--------------------------------下落与边界判定--------------------------------
    def _bottom_y_limit(self):
        # 脚底正好落在可用区域底边（任务栏上沿）时窗口的 y。
        screen_geo = self._screen_geometry(self._anchor_global().toPoint())
        return screen_geo.bottom() - int(round(self._anchor_offset[1]))

    def _is_at_bottom_boundary(self, y=None, tolerance=1):
        if y is None:
            y = self.y()
        return y >= self._bottom_y_limit() - tolerance

    def _get_fall_mode(self):
        if getattr(self, "_keyboard_control_mode", False) and getattr(self, "_keyboard_direct_fall_active", False):
            return "direct"
        mode = str(self.anim_cfg.get("fall_mode", "")).strip().lower()
        if mode in ("smooth", "direct", "none"):
            return mode
        # 兼容旧配置 smooth_fall
        return "smooth" if self.anim_cfg.get("smooth_fall", True) else "direct"

    def _get_idle_mode(self):
        mode = str(self.anim_cfg.get("idle_mode", "")).strip().lower()
        if mode in ("default", "sport", "lazy"):
            return mode
        return "default"

    def _allow_air_interaction(self):
        return self._get_fall_mode() == "none"

    def _bottom_overlap_px(self):
        # 窗口在脚底以下的部分（阴影和画布留白）允许压在任务栏上。
        return max(0, self.height() - int(round(self._anchor_offset[1])))

    def _request_context_menu(self, global_pos, source="mouse"):
        if source == "context":
            now = time.monotonic()
            # macOS 上一次右键可能同时触发 mousePress/contextMenu 两路事件，做去重避免菜单被立刻反向关闭。
            if now - self._last_context_menu_request_at < 0.35:
                return False
            self._last_context_menu_request_at = now
        else:
            self._last_context_menu_request_at = time.monotonic()

        if not self.maid_actions.can_open_menu():
            return False

        # 容忍少量像素误差，避免贴底边视觉上到位却偶发判定失败。
        if not self._is_at_bottom_boundary(tolerance=6) and not self._allow_air_interaction():
            return False

        self.dialogue_system.hide_dialogue()

        self.menu_interact_mode = True
        self._stop_inactivity_timer(reset_stage=True)
        self.wander_timer.stop()
        self.play_action("interact", force_loop=True)
        self.maid_actions.show_context_menu(global_pos)
        return True

    def _stop_fall(self):
        if self._fall_timer.isActive():
            self._fall_timer.stop()
        self._is_falling = False

    def _start_fall_to_bottom(self):
        if self._edge_hidden:
            self._stop_fall()
            return

        if not self._operation_allowed("allow_fall"):
            self._stop_fall()
            return

        if self._custom_scale_adjusting:
            self._stop_fall()
            return

        mode = self._get_fall_mode()

        if mode == "none":
            # 不下坠模式：空中直接恢复 idle，并正常记录 idle 时间
            self._stop_fall()
            if self.current_action != "idle":
                self.play_action("idle")
            elif hasattr(self, 'inactivity_timer'):
                self._reset_inactivity_timer()
            return

        target_y = self._bottom_y_limit()
        if self.y() >= target_y:
            self.move(self.x(), target_y)
            self._stop_fall()
            if self.current_action != "idle":
                self.play_action("idle")
            return

        self._stop_fall()
        self._is_falling = True
        # 降落阶段不累计 idle 计时，落地后再回 idle 重置计时
        self._stop_inactivity_timer(reset_stage=True)
        if self.current_action != "fly":
            self.play_action("fly", force_loop=True)

        # 统一初始化下落坐标，具体下落模式由 smooth_fall 配置决定
        self._fall_x = float(self.x())
        self._fall_y = float(self.y())
        self._fall_start_y = self._fall_y
        self._fall_distance = max(1.0, float(target_y) - self._fall_start_y)
        self._fall_tick = 0

        if mode == "direct":
            # 非缓降：直落，不做横向摆动
            self._fall_vertical_speed = random.uniform(6.0, 9.0)
            self._fall_timer.start(16)
            return

        # 缓降：树叶式下落参数（左右摆动 + 轻微漂移 + 速度渐变）
        self._fall_vertical_speed = random.uniform(0.65, 1.15)
        self._fall_vertical_accel = random.uniform(0.02, 0.045)
        self._fall_vertical_max_speed = random.uniform(2.2, 3.0)
        self._fall_sway_amplitude = random.uniform(30.0, 50.0)
        self._fall_sway_speed = random.uniform(0.08, 0.14)
        self._fall_sway_phase = random.uniform(0.0, math.tau)
        self._fall_drift_speed = random.uniform(-0.12, 0.12)
        self._fall_timer.start(24)

    def _on_fall_tick(self):
        if self._edge_hidden:
            self._stop_fall()
            return

        if not self._operation_allowed("allow_fall"):
            self._stop_fall()
            return

        if self._custom_scale_adjusting:
            self._stop_fall()
            return

        mode = self._get_fall_mode()

        if mode == "none":
            self._stop_fall()
            if self.current_action != "idle":
                self.play_action("idle")
            return

        target_y = self._bottom_y_limit()
        if self._fall_y >= target_y:
            self.move(self.x(), int(round(target_y)))
            if self._is_at_bottom_boundary(tolerance=0):
                self._stop_fall()
                self.play_action("idle")
            return

        if mode == "direct":
            # 非缓降：快速直落，落地后进入 idle
            self._fall_y = min(float(target_y), self._fall_y + self._fall_vertical_speed)
            self.move(self.x(), int(round(self._fall_y)))
            if self._fall_y >= target_y and self._is_at_bottom_boundary(tolerance=0):
                self._stop_fall()
                self.play_action("idle")
            return

        self._fall_tick += 1
        self._fall_vertical_speed = min(
            self._fall_vertical_max_speed,
            self._fall_vertical_speed + self._fall_vertical_accel,
        )
        self._fall_y = min(float(target_y), self._fall_y + self._fall_vertical_speed)

        progress = (self._fall_y - self._fall_start_y) / self._fall_distance
        progress = max(0.0, min(1.0, progress))
        damping = max(0.35, 1.0 - progress * 0.60)

        sway_main = math.sin(self._fall_sway_phase + self._fall_tick * self._fall_sway_speed)
        sway_flutter = math.sin(self._fall_sway_phase * 1.15 + self._fall_tick * (self._fall_sway_speed * 0.85))
        sway_x = (sway_main * self._fall_sway_amplitude + sway_flutter * 1.0) * damping

        self._fall_x += self._fall_drift_speed

        screen_geo = self.screen().availableGeometry()
        min_x = float(screen_geo.left())
        max_x = float(screen_geo.right() - self.width())

        target_x = self._fall_x + sway_x
        new_x = float(self.x()) * 0.70 + target_x * 0.30
        if new_x <= min_x:
            new_x = min_x
            self._fall_drift_speed = abs(self._fall_drift_speed) * 0.7 + 0.03
        elif new_x >= max_x:
            new_x = max_x
            self._fall_drift_speed = -abs(self._fall_drift_speed) * 0.7 - 0.03

        if self._keyboard_control_mode:
            direction = int(getattr(self, "_keyboard_move_direction", 0))
            if direction != 0:
                keyboard_target_x = float(self.x()) + float(self._keyboard_move_step * direction)
                new_x = min(max(keyboard_target_x, min_x), max_x)
                self._fall_x = new_x
                self._fall_drift_speed = 0.0

        self._fall_x = min(max(self._fall_x, min_x), max_x)
        self.move(int(round(new_x)), int(round(self._fall_y)))

#--------------------------------鼠标交互事件--------------------------------
    def mousePressEvent(self, event):
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.note_interaction()
        if self._edge_hidden:
            if event.button() == Qt.MouseButton.LeftButton:
                self._wake_from_edge_hidden_mode()
                event.accept()
            else:
                event.ignore()
            return

        if self._custom_scale_adjusting:
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton and not self._operation_allowed("allow_drag"):
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            # 当左键点击(准备拖拽或点击)时，如果有气泡菜单则关闭
            if hasattr(self.maid_actions, "circular_menu") and self.maid_actions.circular_menu is not None:
                if getattr(self.maid_actions.circular_menu, "isVisible", lambda: False)():
                    self.maid_actions.circular_menu.close_menu()

            self.offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._is_dragging = False
            self._left_button_down = True
            if self._is_falling:
                self._stop_fall()

            # 按下即暂停散步和待机计时：否则散步计时器会和拖拽抢窗口位置，
            # 待机计时也可能在拖拽途中切到坐下/睡觉。
            self.wander_timer.stop()
            self._stop_inactivity_timer()
              
        elif event.button() == Qt.MouseButton.RightButton:
            self._request_context_menu(event.globalPosition().toPoint(), source="mouse")

    def contextMenuEvent(self, event):
        if self._edge_hidden:
            event.ignore()
            return

        if self._custom_scale_adjusting:
            event.ignore()
            return

        global_pos_getter = getattr(event, "globalPos", None)
        if callable(global_pos_getter):
            global_pos = global_pos_getter()
        else:
            global_position_getter = getattr(event, "globalPosition", None)
            if callable(global_position_getter):
                global_pos = global_position_getter().toPoint()
            else:
                global_pos = self.mapToGlobal(self.rect().center())

        self._request_context_menu(global_pos, source="context")
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if self._edge_hidden:
            event.ignore()
            return

        if self._custom_scale_adjusting:
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton and not self._operation_allowed("allow_double_click"):
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            if not self._is_at_bottom_boundary() and not self._allow_air_interaction():
                return

            # 防止双击过快导致资源不停创建销毁引发闪退，增加0.5秒冷却
            current_time = time.time()
            if hasattr(self, '_last_double_click_time') and current_time - self._last_double_click_time < 0.5:
                return

            # 双击交互打断对话框
            self.dialogue_system.hide_dialogue()
            
            # 免疫 special 期间的双击操作
            if self.current_action == "special":
                return
                
            # 记录双击发生的时间，并在接下来的0.5秒内免疫按下鼠标的打断
            self._last_double_click_time = current_time
            self._is_double_click = True
            self.play_action("special", force_loop=False)
        else:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self._edge_hidden:
            event.ignore()
            return

        if self._custom_scale_adjusting:
            event.ignore()
            return

        if event.buttons() & Qt.MouseButton.LeftButton and not self._operation_allowed("allow_drag"):
            event.ignore()
            return

        if event.buttons() & Qt.MouseButton.LeftButton:
            # 拖拽时打断对话框
            self.dialogue_system.hide_dialogue()
                
            # 只有双击0.5秒后的拖动才被认为是真实的拖拽互动，立刻打断动作变为move
            if time.time() - getattr(self, '_last_double_click_time', 0) > 0.5:
                self._is_dragging = True
                
                # 计算拖拽位置；按光标所在屏幕限制范围，多显示器之间可以拖过去
                cursor = event.globalPosition().toPoint()
                new_pos = cursor - self.offset
                screen_geo = self._screen_geometry(cursor)
                anchor_y = int(round(self._anchor_offset[1]))
                new_x = max(screen_geo.left(), min(new_pos.x(), screen_geo.right() - self.width() + 1))
                new_y = max(screen_geo.top(), min(new_pos.y(), screen_geo.bottom() - anchor_y))
                
                # 判断水平移动方向，如果向左移动则翻转
                is_moving_left = new_x < self.pos().x()
                is_moving_right = new_x > self.pos().x()
                at_bottom = self._is_at_bottom_boundary(y=new_y)
                desired_action = "move" if at_bottom else "sweat"
                
                if self.current_action != desired_action:
                    self.play_action(desired_action, is_flipped=is_moving_left)
                else:
                    if is_moving_left and not getattr(self, "is_flipped", False):
                        self.play_action(desired_action, is_flipped=True)
                    elif is_moving_right and getattr(self, "is_flipped", False):
                        self.play_action(desired_action, is_flipped=False)
                
                self.move(new_x, new_y)

    def mouseReleaseEvent(self, event):
        if self._edge_hidden:
            event.ignore()
            return

        if self._custom_scale_adjusting:
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton and not self._operation_allowed("allow_drag"):
            self._is_dragging = False
            event.ignore()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self._left_button_down = False
            # 如果刚刚发生的是双击，这只是双击的鼠标松开事件，直接放行，不做任何打断
            if getattr(self, '_is_double_click', False):
                self._is_double_click = False
                return

            if getattr(self, '_is_dragging', False):
                self._is_dragging = False
                edge_side = self._edge_hide_side_for_x()
                if edge_side is not None and self._enter_edge_hidden_mode(edge_side):
                    return

                if self._is_at_bottom_boundary():
                    # 到达底边后恢复 idle
                    if self.current_action in ("move", "sweat", "fly"):
                        self.play_action("idle")
                else:
                    # 离开底边松手：使用 fly 缓慢降落
                    self._start_fall_to_bottom()
            else:
                # 单击松手时如果不在底边，也执行缓慢降落
                if not self._is_at_bottom_boundary():
                    self._start_fall_to_bottom()
                # 单击散步/坐下/睡觉中的桌宠会把她叫醒回到待机；待机时单击只是重新计时
                elif self.current_action in ("move", "sit", "sleep") and not self._is_menu_ui_active():
                    self.play_action("idle")
                elif self.current_action == "idle" and hasattr(self, 'inactivity_timer'):
                    self._reset_inactivity_timer()

    def keyPressEvent(self, event):
        if self._keyboard_control_mode:
            if event.isAutoRepeat():
                event.accept()
                return

            key = event.key()
            if key in (Qt.Key.Key_A, Qt.Key.Key_Left):
                self._keyboard_left_pressed = True
                self._set_keyboard_move_direction(-1)
                event.accept()
                return
            elif key in (Qt.Key.Key_D, Qt.Key.Key_Right):
                self._keyboard_right_pressed = True
                self._set_keyboard_move_direction(1)
                event.accept()
                return
            elif key == Qt.Key.Key_Escape:
                self.stop_keyboard_control_mode(show_tip=True)
                event.accept()
                return
            elif key in (Qt.Key.Key_W, Qt.Key.Key_Up, Qt.Key.Key_Space):
                self._keyboard_direct_fall_active = False
                self._keyboard_fly_active = True
                if getattr(self, "_is_falling", False):
                    self._stop_fall()
                self._move_up_by_keyboard_step()
                if not self._keyboard_move_timer.isActive():
                    self._keyboard_move_timer.start(self._keyboard_move_interval_ms)
                event.accept()
                return
            elif key in (Qt.Key.Key_S, Qt.Key.Key_Down):
                self._keyboard_direct_fall_active = True
                self._keyboard_fly_active = False
                if not self._is_at_bottom_boundary():
                    self._start_fall_to_bottom()
                event.accept()
                return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self._keyboard_control_mode:
            if event.isAutoRepeat():
                event.accept()
                return

            key = event.key()
            if key in (Qt.Key.Key_A, Qt.Key.Key_Left):
                self._keyboard_left_pressed = False
                self._sync_keyboard_direction_from_pressed_keys()
                event.accept()
                return
            if key in (Qt.Key.Key_D, Qt.Key.Key_Right):
                self._keyboard_right_pressed = False
                self._sync_keyboard_direction_from_pressed_keys()
                event.accept()
                return
            if key in (Qt.Key.Key_W, Qt.Key.Key_Up, Qt.Key.Key_Space):
                self._keyboard_fly_active = False
                if not self._is_at_bottom_boundary() and not self._allow_air_interaction():
                    self._start_fall_to_bottom()
                elif self._keyboard_move_direction == 0:
                    self._ensure_keyboard_stand_animation()
                event.accept()
                return
            if key in (Qt.Key.Key_S, Qt.Key.Key_Down):
                self._keyboard_direct_fall_active = False
                if self._keyboard_move_direction == 0 and not self._keyboard_fly_active and not self._is_falling:
                    self._ensure_keyboard_stand_animation()
                event.accept()
                return

        super().keyReleaseEvent(event)

    def wheelEvent(self, event):
        if self._edge_hidden:
            event.ignore()
            return

        # 鼠标悬停在桌宠上滚轮缩放
        delta = event.angleDelta().y()
        if self.adjust_scale_by_wheel_delta(delta):
            event.accept()
            return

        super().wheelEvent(event)

#--------------------------------窗口控制事件--------------------------------
    def request_quit(self):
        return self.shutdown_controller.request_quit()

    def closeEvent(self, event):
        # 系统关闭窗口（如 Alt+F4）和菜单关闭共用同一条退出路径。
        if self.shutdown_controller.finished:
            event.accept()
        else:
            event.ignore()
            self.request_quit()

    def force_on_top(self):
        """强制将窗口保持在屏幕最顶层"""
        if self.is_dying:
            return
        self.show()

        if not self.always_on_top and self.is_macos:
            return

        # 使用 Qt 的方式进行窗口置顶，避免在 Windows 下重复 setWindowFlags 产生僵尸窗口句柄
        self.raise_()
        if not self.is_macos:
            self.activateWindow()

    def resizeEvent(self, event):
        super().resizeEvent(event)
