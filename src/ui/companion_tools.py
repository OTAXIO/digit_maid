"""AI 桌宠工具运行时：把模型的工具调用安全映射到联网搜索、日程、应用启动与截屏。"""

from __future__ import annotations

import json
import os
from concurrent.futures import CancelledError
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6.QtCore import QStandardPaths

from src.domain.companion_tools import (
    DEFAULT_TOOL_PERMISSIONS,
    TOOLS_BY_NAME,
    ToolSpec,
    build_anthropic_tools,
    resolve_enabled_tools,
)
from src.domain.pet_games import PetGames
from src.function.todo_store import (
    add_todo_item,
    delete_todo_item,
    find_matching_todo_items,
    list_todo_items,
    set_todo_completed_by_match,
    update_todo_item,
)
from src.services.app_launcher import load_launch_paths, open_application
from src.services.screenshot import capture_screen_content
from src.services.web_search import WebSearchError, fetch_webpage, search_web
from src.ui.theme.dialogs import ask_confirmation


def _format_todo_line(item: dict[str, Any]) -> str:
    ddl = item.get("ddl") or "全天"
    state = "已完成" if item.get("completed") else "未完成"
    return f"{item['date']} {ddl} | {item['text']} [{state}]"


def _desktop_screenshot_dir() -> str:
    desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    return desktop or os.path.join(str(Path.home()), "Desktop")


class CompanionToolRuntime:
    """封装权限校验、删除确认和本地服务联动。线程调度交给 CompanionRequest。"""

    def __init__(
        self,
        maid_window,
        *,
        config: dict[str, Any],
        confirm_handler: Optional[Callable[[str, str], bool]] = None,
        web_search_fn=search_web,
        fetch_webpage_fn=fetch_webpage,
        list_apps_fn=load_launch_paths,
        open_app_fn=open_application,
        screenshot_fn=capture_screen_content,
        pet_show=None,
        focus_timer=None,
    ):
        self.maid = maid_window
        self.config = config
        self._confirm_handler = confirm_handler
        self._web_search_fn = web_search_fn
        self._fetch_webpage_fn = fetch_webpage_fn
        self._list_apps_fn = list_apps_fn
        self._open_app_fn = open_app_fn
        self._screenshot_fn = screenshot_fn
        self._pet_show = pet_show
        self._focus_timer = focus_timer

        permissions = dict(DEFAULT_TOOL_PERMISSIONS)
        raw_tools_cfg = config.get("tools")
        if isinstance(raw_tools_cfg, dict):
            for key in DEFAULT_TOOL_PERMISSIONS:
                if key in raw_tools_cfg and isinstance(raw_tools_cfg[key], bool):
                    permissions[key] = raw_tools_cfg[key]
        self.permissions = permissions
        self.enabled_specs: tuple[ToolSpec, ...] = resolve_enabled_tools(
            permissions,
            share_todos=bool(config.get("share_todos", True)),
        )
        self._enabled_by_name: dict[str, ToolSpec] = {spec.name: spec for spec in self.enabled_specs}
        self.games = PetGames() if "play_game" in self._enabled_by_name else None
        self.anthropic_tools: list[dict[str, Any]] = build_anthropic_tools(self.enabled_specs)

    @property
    def confirm_todo_delete(self) -> bool:
        return bool(self.permissions.get("confirm_todo_delete", True))

    def status_label_for(self, tool_name: str) -> str:
        spec = TOOLS_BY_NAME.get(tool_name)
        return spec.status_label if spec is not None else "正在执行操作……"

    def requires_ui_thread(self, tool_name):
        spec = self._enabled_by_name.get(tool_name)
        return spec is not None and spec.requires_ui_thread

    def execute(self, tool_name: str, args: dict[str, Any], *, cancelled=None) -> tuple[bool, str, str]:
        """执行单个工具调用，返回 (ok, 给用户看的简短回执, 给模型看的详细结果)。"""
        spec = self._enabled_by_name.get(tool_name)
        if spec is None:
            return False, f"未开启工具权限：{tool_name}", f"工具 {tool_name} 未启用或不存在，请不要调用。"

        payload = args if isinstance(args, dict) else {}
        if cancelled and cancelled():
            raise CancelledError
        if tool_name == "delete_todo":
            return self._exec_delete_todo(payload, cancelled)
        return self._dispatch(tool_name, payload)

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> tuple[bool, str, str]:
        if tool_name in ("play_game", "pet_show", "focus_timer"):
            try:
                if tool_name == "play_game":
                    message = self.games.play(args)
                else:
                    controller = self._pet_show if tool_name == "pet_show" else self._focus_timer
                    if controller is None:
                        raise ValueError("桌宠尚未准备好。")
                    message = controller.command(args)
            except ValueError as exc:
                return False, str(exc), str(exc)
            return True, message, message
        if tool_name == "web_search":
            return self._exec_web_search(args)
        if tool_name == "fetch_webpage":
            return self._exec_fetch_webpage(args)
        if tool_name == "list_todos":
            return self._exec_list_todos(args)
        if tool_name == "add_todo":
            return self._exec_add_todo(args)
        if tool_name == "update_todo":
            return self._exec_update_todo(args)
        if tool_name == "complete_todo":
            return self._exec_complete_todo(args)
        if tool_name == "list_apps":
            return self._exec_list_apps()
        if tool_name == "open_app":
            return self._exec_open_app(args)
        if tool_name == "take_screenshot":
            return self._exec_take_screenshot(args)
        return False, f"未知工具：{tool_name}", f"不支持工具：{tool_name}"

    # ---------- 联网搜索 ----------
    def _exec_web_search(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        query = str(args.get("query", "")).strip()
        if not query:
            return False, "搜索关键词为空", "请提供非空的搜索关键词 query。"
        search_cfg = self.config.get("web_search") if isinstance(self.config.get("web_search"), dict) else {}
        default_limit = int(search_cfg.get("max_results", 5))
        raw_limit = args.get("max_results", default_limit)
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            limit = default_limit
        provider = str(search_cfg.get("provider", "auto"))
        timeout = float(search_cfg.get("timeout_seconds", 12))
        try:
            response = self._web_search_fn(query, max_results=limit, provider=provider, timeout=timeout)
        except WebSearchError as exc:
            return False, f"联网搜索失败：{query}", str(exc)

        if not response.results:
            return True, f"联网搜索「{query}」无结果", f"使用 {response.provider} 搜索「{query}」，未找到匹配结果。"

        lines = [f"搜索词：{response.query}（来源：{response.provider}，共 {len(response.results)} 条）"]
        for index, item in enumerate(response.results, start=1):
            lines.append(f"{index}. {item.title}\n   URL: {item.url}\n   摘要: {item.snippet or '（无摘要）'}")
        return True, f"已联网搜索「{query}」（{len(response.results)} 条）", "\n".join(lines)

    def _exec_fetch_webpage(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        url = str(args.get("url", "")).strip()
        if not url:
            return False, "网页地址为空", "请提供完整的 http 或 https 网址。"
        raw_max = args.get("max_chars", 2500)
        try:
            max_chars = int(raw_max)
        except (TypeError, ValueError):
            max_chars = 2500
        search_cfg = self.config.get("web_search") if isinstance(self.config.get("web_search"), dict) else {}
        timeout = float(search_cfg.get("timeout_seconds", 12))
        try:
            page = self._fetch_webpage_fn(url, max_chars=max_chars, timeout=timeout)
        except WebSearchError as exc:
            return False, "读取网页失败", str(exc)

        label = page.title or page.url
        if len(label) > 36:
            label = label[:35] + "…"
        body = page.text or "（页面未提取到可读正文）"
        detail = f"标题：{page.title or '（无标题）'}\n网址：{page.url}\n正文：\n{body}"
        return True, f"已读取网页：{label}", detail

    # ---------- 日程面板同步辅助（UI 线程内执行） ----------
    def _visible_todo_panel(self):
        actions = getattr(self.maid, "maid_actions", None)
        panel = getattr(actions, "todo_panel", None) if actions is not None else None
        if panel is not None and getattr(panel, "isVisible", lambda: False)():
            return panel
        return None

    def _flush_panel_editor_if_open(self) -> tuple[bool, str]:
        panel = self._visible_todo_panel()
        if panel is None:
            return True, ""
        save_editor = getattr(panel, "_save_current_editor", None)
        if save_editor is not None and not save_editor():
            return False, "待办面板里有一条正在编辑但格式无效的内容，请主人先修正后再修改日程。"
        return True, ""

    def _after_todo_mutated(self) -> None:
        panel = self._visible_todo_panel()
        if panel is not None:
            reload_fn = getattr(panel, "reload_data", None)
            if reload_fn is not None:
                reload_fn()
        reminder = getattr(self.maid, "todo_reminder_manager", None)
        if reminder is not None:
            refresh = getattr(reminder, "refresh_desktop_guard", None)
            if refresh is not None:
                refresh()
        sync_manager = getattr(self.maid, "notion_sync_manager", None)
        if sync_manager is not None and panel is None:
            request_sync = getattr(sync_manager, "request_sync", None)
            if request_sync is not None:
                request_sync()

    # ---------- 日程 CRUD ----------
    def _exec_list_todos(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        ok_flush, flush_err = self._flush_panel_editor_if_open()
        if not ok_flush:
            return False, "待办面板草稿未保存", flush_err
        items = list_todo_items(
            start_date=args.get("start_date") or None,
            end_date=args.get("end_date") or None,
            include_completed=args.get("include_completed", True) is not False,
            query=str(args.get("query", "")),
        )
        if not items:
            return True, "未查到符合条件的日程", "没有查到符合条件的日程。"
        shown = items[:40]
        lines = [_format_todo_line(item) for item in shown]
        if len(items) > len(shown):
            lines.append(f"……共 {len(items)} 条，已显示前 {len(shown)} 条。")
        return True, f"已查询日程（{len(items)} 条）", "\n".join(lines)

    def _exec_add_todo(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        ok_flush, flush_err = self._flush_panel_editor_if_open()
        if not ok_flush:
            return False, "待办面板草稿未保存", flush_err
        ok, message, record = add_todo_item(
            args.get("date", ""),
            args.get("text", ""),
            ddl=args.get("ddl", ""),
        )
        if ok:
            self._after_todo_mutated()
            return True, message, json.dumps({"ok": True, "message": message, "item": record}, ensure_ascii=False)
        return False, message, message

    def _exec_update_todo(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        ok_flush, flush_err = self._flush_panel_editor_if_open()
        if not ok_flush:
            return False, "待办面板草稿未保存", flush_err
        completed = args.get("completed")
        if completed is not None and not isinstance(completed, bool):
            completed = None
        ok, message, record = update_todo_item(
            args.get("date"),
            args.get("match_text", ""),
            match_ddl=args.get("match_ddl"),
            new_date=args.get("new_date"),
            new_ddl=args.get("new_ddl"),
            new_text=args.get("new_text"),
            completed=completed,
        )
        if ok:
            self._after_todo_mutated()
            return True, message, json.dumps({"ok": True, "message": message, "item": record}, ensure_ascii=False)
        return False, message, message

    def _exec_complete_todo(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        ok_flush, flush_err = self._flush_panel_editor_if_open()
        if not ok_flush:
            return False, "待办面板草稿未保存", flush_err
        completed = args.get("completed", True) is not False
        ok, message, record = set_todo_completed_by_match(
            args.get("date"),
            args.get("match_text", ""),
            match_ddl=args.get("match_ddl"),
            completed=completed,
        )
        if ok:
            self._after_todo_mutated()
            return True, message, json.dumps({"ok": True, "message": message, "item": record}, ensure_ascii=False)
        return False, message, message

    def _confirm_delete_dialog(self, target: dict[str, Any]) -> bool:
        ddl_label = target["ddl"] or "全天（无具体时间）"
        state_label = "已完成" if target.get("completed") else "未完成"
        description = (
            f"日期：{target['date']}\n"
            f"时间：{ddl_label}\n"
            f"内容：{target['text']}\n"
            f"状态：{state_label}\n\n"
            "删除后无法撤销，确认删除吗？"
        )
        if self._confirm_handler is not None:
            return bool(self._confirm_handler("确认删除这条日程？", description))
        parent = self.maid if hasattr(self.maid, "windowFlags") else None
        return ask_confirmation(
            parent,
            "确认删除这条日程？",
            description,
            confirm_text="确认删除",
            cancel_text="取消",
        )

    def _exec_delete_todo(self, args: dict[str, Any], cancelled) -> tuple[bool, str, str]:
        ok_flush, flush_err = self._flush_panel_editor_if_open()
        if not ok_flush:
            return False, "待办面板草稿未保存", flush_err

        date_key = args.get("date")
        match_text = args.get("match_text", "")
        match_ddl = args.get("match_ddl")
        matches = find_matching_todo_items(date_key, match_text, match_ddl=match_ddl, include_completed=True)
        if not matches:
            return False, "未找到要删除的日程", "未找到匹配的待办事项，请先调用 list_todos 确认日期和内容。"
        if len(matches) > 1:
            candidates = "\n".join(_format_todo_line(item) for item in matches[:6])
            return (
                False,
                f"匹配到 {len(matches)} 条相似日程，未删除",
                f"匹配到多条相似日程，请向主人确认或补充更准确的日期/时间/完整标题后再删除：\n{candidates}",
            )

        target = matches[0]
        if self.confirm_todo_delete and not self._confirm_delete_dialog(target):
            return (
                False,
                f"已取消删除：{target['date']} {target['text']}",
                "主人在确认弹窗里取消了删除操作，未删除任何日程，请尊重主人决定并简短回应。",
            )

        # 确认弹窗会运行嵌套事件循环，期间本轮请求可能已停止。
        if cancelled and cancelled():
            raise CancelledError
        ok, message, removed = delete_todo_item(
            target["date"],
            target["text"],
            match_ddl=target["ddl"] or None,
        )
        if ok:
            self._after_todo_mutated()
            return True, message, json.dumps({"ok": True, "message": message, "item": removed}, ensure_ascii=False)
        return False, message, message

    # ---------- 桌宠本地能力 ----------
    def _exec_list_apps(self) -> tuple[bool, str, str]:
        apps = self._list_apps_fn() or {}
        names = sorted(apps.keys())
        if not names:
            return True, "未配置可启动应用", "当前 menu.yaml 和 private.yaml 中没有配置可启动的应用。"
        return True, f"已列出 {len(names)} 个可启动应用", "已配置的可启动应用：" + "、".join(names)

    def _exec_open_app(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        app_name = str(args.get("app_name", "")).strip()
        if not app_name:
            return False, "应用名称为空", "请提供要启动的应用名称 app_name。"
        result = self._open_app_fn(app_name)
        ok = str(result).startswith("已启动")
        return ok, str(result), str(result)

    def _exec_take_screenshot(self, args: dict[str, Any]) -> tuple[bool, str, str]:
        save_to = str(args.get("save_to", "default")).strip().lower()
        save_dir = _desktop_screenshot_dir() if save_to == "desktop" else None
        result = self._screenshot_fn(save_dir)
        ok = str(result).startswith("屏幕已截图")
        return ok, str(result), str(result)
