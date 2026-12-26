"""用户发起的短时表演与专注计时，全部在 Qt 主线程调度。"""

from __future__ import annotations

import math
import time

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QCursor

from src.domain.companion import WALK_TARGET_ACTIONS
from src.domain.companion_tools import SHOW_STEPS


class FocusTimer(QObject):
    changed = pyqtSignal()
    elapsed = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._finish)
        self.paused_ms = 0
        self.label = ""
        self._local_label = False

    @property
    def active(self):
        return self.timer.isActive() or self.paused_ms > 0

    def status(self, *, public=False):
        if not self.active:
            return "当前没有倒计时"
        seconds = math.ceil((self.paused_ms or self.timer.remainingTime()) / 1000)
        state = "已暂停" if self.paused_ms else "剩余"
        label = "本机计时" if public and self._local_label else self.label
        return f"{label} · {state} {seconds // 60:02d}:{seconds % 60:02d}"

    def command(self, args, *, local=False):
        op = args.get("operation")
        if op == "status":
            return self.status(public=not local)
        if op == "start":
            if self.active:
                raise ValueError(f"已有倒计时，{self.status(public=not local)}。请先确认是否取消。")
            seconds = args.get("seconds")
            label = args.get("label", "专注")
            if type(seconds) is not int or not 1 <= seconds <= 10800:
                raise ValueError("倒计时需要 1 到 10800 的整数秒。")
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 40:
                raise ValueError("提醒内容需为 1 到 40 字。")
            self.label = " ".join(label.split())
            self._local_label = local
            self.timer.start(seconds * 1000)
        elif op == "pause" and self.timer.isActive():
            self.paused_ms = max(1, self.timer.remainingTime())
            self.timer.stop()
        elif op == "resume" and self.paused_ms:
            self.timer.start(self.paused_ms)
            self.paused_ms = 0
        elif op == "cancel" and self.active:
            self.stop()
            return "已取消本机计时" if self._local_label and not local else f"已取消「{self.label}」倒计时"
        else:
            raise ValueError(f"无法执行该操作，{self.status(public=not local)}")
        self.changed.emit()
        return self.status(public=not local)

    def stop(self):
        self.timer.stop()
        self.paused_ms = 0
        self.changed.emit()

    def _finish(self):
        self.changed.emit()
        self.elapsed.emit(f"时间到啦！{self.label}")


class PetShow(QObject):
    """沿用桌宠的行走和转身逻辑；表演只拥有自己启动的动作。"""

    changed = pyqtSignal()

    def __init__(self, companion):
        super().__init__(companion)
        self.companion = companion
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._advance)
        self.steps = []
        self.index = 0
        self.follow_until = 0
        self.blocked_direction = 0
        self.movie = None

    @property
    def active(self):
        return bool(self.steps or self.follow_until)

    def status(self):
        if self.follow_until:
            return f"跟随鼠标 · {max(0, math.ceil(self.follow_until - time.monotonic()))} 秒"
        if self.steps:
            return f"表演 {self.index}/{len(self.steps)} · {SHOW_STEPS[self.steps[self.index - 1]]}"
        return ""

    def command(self, args):
        mode = args.get("mode")
        if mode == "stop":
            if not self.active:
                return "当前没有表演或跟随"
            self.stop()
            return "已停止表演或跟随"
        if not self.companion._pet_can_act():
            raise ValueError("桌宠正在忙，等她落地或结束操作后再试。")
        maid = self.companion.maid
        if mode == "perform":
            steps = args.get("steps")
            if not isinstance(steps, list) or not 1 <= len(steps) <= 8 or not all(
                isinstance(step, str) and step in SHOW_STEPS for step in steps
            ):
                raise ValueError("请指定 1 到 8 个允许的动作。")
            message = "开始表演 " + " → ".join(SHOW_STEPS[s] for s in steps)
        elif mode == "follow":
            seconds = args.get("seconds", 20)
            if type(seconds) is not int or not 1 <= seconds <= 120:
                raise ValueError("跟随时间需为 1 到 120 的整数秒。")
            steps = []
            message = f"开始横向跟随鼠标 {seconds} 秒"
        else:
            raise ValueError("请选择表演、跟随或停止。")

        for step in steps or ["walk"]:
            name = "idle" if step == "turn" else step
            if name not in self.companion.choices:
                raise ValueError(f"当前素材缺少动作 {name}")
        self.stop(restore=False)
        maid.wander_timer.stop()
        maid._walk_goal_x = None
        self.steps = list(steps)
        self.index = 0
        self.follow_until = time.monotonic() + seconds if mode == "follow" else 0
        self._advance()
        if not self.active:
            raise ValueError("动作无法播放。")
        if mode == "follow":
            self.changed.emit()
        return message

    def stop(self, *, restore=True):
        if not self.active:
            return
        maid = self.companion.maid
        self.timer.stop()
        self.steps = []
        self.follow_until = 0
        self.blocked_direction = 0
        if self.movie is maid.current_movie and self.companion._pet_can_act():
            maid.wander_timer.stop()
            maid._walk_goal_x = None
            if restore:
                maid.play_action("idle")
        self.movie = None
        self.changed.emit()

    def _advance(self):
        if not self.active:
            return
        maid = self.companion.maid
        if not self.companion._pet_can_act():
            self.stop(restore=False)
            return
        if self.follow_until:
            if self.movie is not None and self.movie is not maid.current_movie:
                self.stop(restore=False)
                return
            if time.monotonic() >= self.follow_until or not self._follow(maid):
                self.stop()
                return
            self.movie = maid.current_movie
            self.timer.start(50)
            return

        # walk_to 到达后主动恢复 idle；行走中只等到达，不按估计时长切换动作。
        if self.index and self.steps[self.index - 1] in WALK_TARGET_ACTIONS:
            if maid._walk_goal_x is not None:
                if maid.wander_timer.isActive() and self.movie is maid.current_movie:
                    self.timer.start(100)
                else:
                    self.stop()
                return
        elif self.movie is not None and self.movie is not maid.current_movie:
            self.stop(restore=False)
            return
        if self.index >= len(self.steps):
            self.stop()
            return
        step = self.steps[self.index]
        self.index += 1
        if step in WALK_TARGET_ACTIONS:
            if not maid.walk_to(self.companion._walk_target_x(step)):
                maid.play_action("idle")
            delay = 100
        elif step == "turn":
            maid.play_action("idle", force_loop=True, is_flipped=not maid.is_flipped)
            delay = 450
        elif maid.play_action(step, force_loop=True):
            delay = maid.current_clip.frame_interval_ms * maid.current_movie.frameCount()
        else:
            self.stop()
            return
        self.movie = maid.current_movie
        self.timer.start(delay)
        self.changed.emit()

    def _follow(self, maid):
        # 只在本机使用鼠标横坐标，不把指针位置发给模型。
        area = maid.screen().availableGeometry()
        target = QCursor.pos().x()
        dx = target - maid.body_center_global().x()
        direction = -1 if dx < 0 else 1
        # 站立画布比行走窄，贴边站定后会重新露出空隙。鼠标转向前不再起步。
        if direction != self.blocked_direction:
            self.blocked_direction = 0
        if (dx < 0 and maid.x() <= area.left()) or (dx > 0 and maid.x() + maid.width() >= area.right() + 1):
            self.blocked_direction = direction
        if abs(dx) <= 12 or self.blocked_direction:
            if maid.current_action != "idle" and not maid.play_action("idle"):
                return False
            if maid.inactivity_timer.isActive():
                maid._stop_inactivity_timer(reset_stage=True)
            return True
        if maid.current_action != "move" and not maid.play_action("move", force_loop=True):
            return False
        maid._set_facing_by_direction(dx)
        x = maid.x() + max(-12, min(dx, 12))
        maid.move(max(area.left(), min(x, area.right() - maid.width() + 1)), maid.y())
        return True
