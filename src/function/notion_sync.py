"""Notion 同步的一轮流程与同步记录持久化；不含 Qt，可在后台线程运行。

同步记录（notion_sync_state.json）与待办文件放在同一应用数据目录：
- base：上次同步后每个 Notion 页面对应的待办，用于判断哪一侧改动过；
- pending_local_ops：远端带来、但尚未写入本地文件的变化（例如面板正打开时），
  先持久化再应用，避免程序退出后被误判成「本地删除」而反向删掉 Notion 页面。
"""

import os
from datetime import datetime, timezone

from src.core.json_store import JsonStoreError, atomic_write_json, read_json_file
from src.domain.todo_sync import SyncTask, apply_local_ops, flatten_local_items, plan_sync
from src.function.todo_store import (
    _get_app_data_dir, get_todo_data_path, load_todo_items_by_date, save_todo_items_by_date,
)
from src.services.notion_client import NotionError

STATE_VERSION = 1
MAX_STATE_BYTES = 4 * 1024 * 1024


def get_state_path():
    return os.path.join(_get_app_data_dir(), "notion_sync_state.json")


def empty_state(database_id=""):
    return {"version": STATE_VERSION, "database_id": database_id, "data_source_id": "",
            "base": {}, "pending_local_ops": []}


def load_state(database_id):
    try:
        payload = read_json_file(get_state_path(), max_bytes=MAX_STATE_BYTES)
    except (JsonStoreError, OSError):
        return empty_state(database_id)
    if not isinstance(payload, dict) or payload.get("version") != STATE_VERSION:
        return empty_state(database_id)
    if payload.get("database_id") != database_id:
        # 换了数据库就重新按内容关联，旧页面 ID 已无意义；未应用的本地变化仍保留。
        fresh = empty_state(database_id)
        fresh["pending_local_ops"] = payload.get("pending_local_ops") or []
        return fresh
    return payload


def save_state(state):
    atomic_write_json(get_state_path(), state, max_bytes=MAX_STATE_BYTES)


def _decode_base(raw_base):
    base = {}
    for page_id, raw_task in (raw_base or {}).items():
        task = SyncTask.from_dict(raw_task)
        if task is not None:
            base[str(page_id)] = task
    return base


def _decode_ops(raw_ops):
    ops = []
    for raw in raw_ops or []:
        if isinstance(raw, list) and len(raw) == 2 and raw[0] in ("add", "remove", "set_completed"):
            task = SyncTask.from_dict(raw[1])
            if task is not None:
                ops.append((raw[0], task))
    return ops


def local_modified_at():
    try:
        return datetime.fromtimestamp(os.path.getmtime(get_todo_data_path()), timezone.utc)
    except OSError:
        return None


def apply_pending_local_ops(state):
    """在 UI 线程、待办面板关闭时调用。成功写盘（或无需写盘）后清空待应用列表。"""
    ops = _decode_ops(state.get("pending_local_ops"))
    if not ops:
        state["pending_local_ops"] = []
        return True
    items = load_todo_items_by_date()
    updated = apply_local_ops(items, ops)
    if updated != items and not save_todo_items_by_date(updated):
        return False
    state["pending_local_ops"] = []
    save_state(state)
    return True


def run_sync_round(client, mapper, state, local_items, local_mtime):
    """执行一轮同步并返回新的同步记录与统计；远端写入失败时抛出 NotionError，不保存任何记录。

    中途失败也能自愈：已新建的页面下轮按内容重新关联，已更新/删除的页面与本地一致。
    """
    data_source_id = state.get("data_source_id") or client.resolve_data_source(state["database_id"])
    mapper.validate(client.property_types(data_source_id))

    remote = {}
    for page in client.query_all(data_source_id):
        parsed = mapper.from_page(page)
        if parsed is not None:
            remote[parsed.page_id] = parsed

    plan = plan_sync(flatten_local_items(local_items), remote, _decode_base(state.get("base")), local_mtime)
    base = dict(plan.base)
    stats = {"created": 0, "updated": 0, "trashed": 0, "local": len(plan.local_ops)}
    for op in plan.remote_ops:
        if op[0] == "create":
            page_id = client.create_page(data_source_id, mapper.to_properties(op[1]))
            base[page_id] = op[1]
            stats["created"] += 1
        elif op[0] == "update":
            client.update_page(op[1], mapper.to_properties(op[2]))
            stats["updated"] += 1
        elif op[0] == "trash":
            client.trash_page(op[1])
            stats["trashed"] += 1

    new_state = empty_state(state["database_id"])
    new_state["data_source_id"] = data_source_id
    new_state["base"] = {page_id: task.to_dict() for page_id, task in base.items()}
    new_state["pending_local_ops"] = list(state.get("pending_local_ops") or []) + [
        [kind, task.to_dict()] for kind, task in plan.local_ops]
    return new_state, stats


__all__ = [
    "NotionError", "apply_pending_local_ops", "empty_state", "get_state_path", "load_state",
    "local_modified_at", "run_sync_round", "save_state",
]
