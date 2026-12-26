"""待办文件存储：兼容旧格式、约束容量并原子替换，失败时保留原文件。"""

import os
from datetime import date, timedelta

from PyQt6.QtCore import QStandardPaths

from src.core.json_store import JsonStoreError, atomic_write_json, read_json_file


from src.domain.todo import (  # noqa: F401 - 部分名称供 UI 和测试经由 todo_store 引用
    MAX_TODO_TEXT_CHARS, MAX_TODOS_PER_DATE, MAX_TODO_DATES, MAX_TOTAL_TODOS,
    # 兼容旧的私有名称；统一规则供 UI、读盘和写盘共同使用。
    normalize_ddl as _normalize_ddl_time,
    normalize_task as _normalize_task_item,
    task_sort_key as _task_sort_key,
)


MAX_TODO_FILE_BYTES = 2 * 1024 * 1024


class TodoDataLimitError(ValueError):
    """待保存内容超出容量或结构限制。"""


def _get_app_data_dir():
    data_dir = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppDataLocation
    )
    if not data_dir:
        data_dir = os.path.join(os.path.expanduser("~"), ".digitmaid")
    os.makedirs(data_dir, exist_ok=True)
    return data_dir


def get_todo_data_path():
    return os.path.join(_get_app_data_dir(), "todo_items.json")


def _build_default_items():
    today = date.today()
    items = {}

    def add_items(target_date, task_list):
        key = target_date.isoformat()
        bucket = items.setdefault(key, [])
        for task in task_list:
            normalized = _normalize_task_item(task)
            if normalized is not None:
                bucket.append(normalized)

    add_items(
        today,
        [
            "整理今天最重要的三件事",
            "补充水分并按时休息",
            "收尾后做10分钟复盘",
        ],
    )
    add_items(today + timedelta(days=1), ["检查明天日程准备情况"])
    add_items(today + timedelta(days=3), ["整理桌面和下载目录"])

    first_day = today.replace(day=1)
    if first_day != today:
        add_items(first_day, ["拆分本月目标并标记优先级"])

    return items


def _normalize_items(items_by_date, *, strict_limits=False):
    normalized = {}
    if not isinstance(items_by_date, dict):
        if strict_limits:
            raise TodoDataLimitError("待办数据必须按日期组织")
        return normalized

    total_items = 0
    for date_index, (date_key, values) in enumerate(items_by_date.items()):
        if date_index >= MAX_TODO_DATES:
            if strict_limits:
                raise TodoDataLimitError(f"待办日期不能超过 {MAX_TODO_DATES} 个")
            break

        raw_date_key = str(date_key).strip()
        if len(raw_date_key) != 10:
            if strict_limits:
                raise TodoDataLimitError(f"待办日期无效: {raw_date_key[:32]}")
            continue
        try:
            normalized_date = date.fromisoformat(raw_date_key).isoformat()
        except ValueError:
            if strict_limits:
                raise TodoDataLimitError(f"待办日期无效: {raw_date_key[:32]}") from None
            continue

        if strict_limits and normalized_date in normalized:
            raise TodoDataLimitError(f"待办日期重复: {normalized_date}")

        if isinstance(values, str):
            raw_items = [values]
        elif isinstance(values, list):
            raw_items = values
        else:
            if strict_limits:
                raise TodoDataLimitError(f"{normalized_date} 的待办必须是列表")
            continue

        existing_items = normalized.get(normalized_date, [])
        available_slots = MAX_TODOS_PER_DATE - len(existing_items)
        if len(raw_items) > available_slots:
            if strict_limits:
                raise TodoDataLimitError(
                    f"单日待办不能超过 {MAX_TODOS_PER_DATE} 项"
                )
            raw_items = raw_items[:available_slots]

        cleaned_items = []
        for item in raw_items:
            normalized_item = _normalize_task_item(item)
            if normalized_item is None:
                if strict_limits:
                    raise TodoDataLimitError(f"{normalized_date} 包含无效待办")
                continue
            if total_items >= MAX_TOTAL_TODOS:
                if strict_limits:
                    raise TodoDataLimitError(
                        f"待办总数不能超过 {MAX_TOTAL_TODOS} 项"
                    )
                return normalized
            cleaned_items.append(normalized_item)
            total_items += 1

        if cleaned_items:
            normalized[normalized_date] = sorted(
                [*existing_items, *cleaned_items],
                key=_task_sort_key,
            )

    return normalized


def save_todo_items_by_date(items_by_date):
    try:
        normalized = _normalize_items(items_by_date, strict_limits=True)
        payload = {"items_by_date": normalized}
        data_path = get_todo_data_path()
        atomic_write_json(data_path, payload, max_bytes=MAX_TODO_FILE_BYTES)
        return True
    except (JsonStoreError, OSError, TypeError, ValueError):
        return False


def load_todo_items_by_date():
    try:
        data_path = get_todo_data_path()
    except OSError:
        return _build_default_items()
    if not os.path.exists(data_path):
        default_items = _build_default_items()
        save_todo_items_by_date(default_items)
        return default_items

    try:
        payload = read_json_file(data_path, max_bytes=MAX_TODO_FILE_BYTES)
        if isinstance(payload, dict) and isinstance(payload.get("items_by_date", {}), dict):
            # 文件存在时允许返回空字典，避免用户清空待办后被默认模板覆盖。
            return _normalize_items(payload.get("items_by_date", {}))
    except JsonStoreError:
        pass

    # 保留损坏或过大的原文件供用户恢复，不用默认模板覆盖它。
    default_items = _build_default_items()
    return default_items


def _normalize_date_key(raw_date):
    raw = str(raw_date or "").strip()
    if len(raw) != 10:
        return None
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def _format_task_summary(date_key, task):
    ddl = task.get("ddl", "")
    prefix = f"{date_key} {ddl}".strip() if ddl else date_key
    suffix = "（已完成）" if task.get("completed") else ""
    return f"{prefix} {task.get('text', '')}{suffix}".strip()


def list_todo_items(*, start_date=None, end_date=None, include_completed=True, query=""):
    """按日期范围和关键词查询待办，返回按日期与时间排好序的列表。"""
    start_key = _normalize_date_key(start_date) if start_date else None
    if start_date and start_key is None:
        return []
    end_key = _normalize_date_key(end_date) if end_date else None
    if end_date and end_key is None:
        return []

    needle = str(query or "").strip().casefold()
    items_by_date = load_todo_items_by_date()
    results = []
    for date_key in sorted(items_by_date.keys()):
        if start_key is not None and date_key < start_key:
            continue
        if end_key is not None and date_key > end_key:
            continue
        tasks = items_by_date.get(date_key, [])
        for raw_task in tasks:
            task = _normalize_task_item(raw_task)
            if task is None:
                continue
            if not include_completed and task["completed"]:
                continue
            if needle and needle not in task["text"].casefold():
                continue
            results.append(
                {
                    "date": date_key,
                    "ddl": task["ddl"],
                    "text": task["text"],
                    "completed": task["completed"],
                }
            )
    return results


def find_matching_todo_items(
    date_key,
    match_text,
    *,
    match_ddl=None,
    include_completed=True,
    items_by_date=None,
):
    """按日期、内容与可选 DDL 查找待办；优先精确匹配，未命中再做子串匹配。"""
    normalized_date = None
    if date_key is not None and str(date_key).strip():
        normalized_date = _normalize_date_key(date_key)
        if normalized_date is None:
            return []

    target_text = str(match_text or "").strip().casefold()
    if not target_text:
        return []

    normalized_ddl = None
    if match_ddl is not None and str(match_ddl).strip():
        normalized_ddl = _normalize_ddl_time(match_ddl)
        if not normalized_ddl:
            return []

    data = load_todo_items_by_date() if items_by_date is None else items_by_date
    date_keys = [normalized_date] if normalized_date is not None else sorted(data.keys())

    exact_matches = []
    partial_matches = []
    for key in date_keys:
        tasks = data.get(key, [])
        for index, raw_task in enumerate(tasks):
            task = _normalize_task_item(raw_task)
            if task is None:
                continue
            if not include_completed and task["completed"]:
                continue
            if normalized_ddl is not None and task["ddl"] != normalized_ddl:
                continue
            task_text = task["text"].casefold()
            record = {
                "date": key,
                "index": index,
                "ddl": task["ddl"],
                "text": task["text"],
                "completed": task["completed"],
            }
            if task_text == target_text:
                exact_matches.append(record)
            elif target_text in task_text:
                partial_matches.append(record)
    return exact_matches if exact_matches else partial_matches


def add_todo_item(date_key, text, ddl=""):
    """新增一条待办并原子落盘；返回 (是否成功, 说明, 规范化条目或 None)。"""
    normalized_date = _normalize_date_key(date_key)
    if normalized_date is None:
        return False, "日期格式无效，请使用 YYYY-MM-DD", None

    raw_ddl = str(ddl or "").strip()
    normalized_ddl = _normalize_ddl_time(raw_ddl) if raw_ddl else ""
    if raw_ddl and not normalized_ddl:
        return False, "截止时间格式无效，请使用 HH:MM", None

    normalized_task = _normalize_task_item({"ddl": normalized_ddl, "text": text, "completed": False})
    if normalized_task is None:
        return False, f"待办内容不能为空、不能包含控制字符，且不超过 {MAX_TODO_TEXT_CHARS} 字", None

    items_by_date = load_todo_items_by_date()
    bucket = list(items_by_date.get(normalized_date, []))
    for existing in bucket:
        item = _normalize_task_item(existing)
        if (
            item is not None
            and not item["completed"]
            and item["ddl"] == normalized_task["ddl"]
            and item["text"] == normalized_task["text"]
        ):
            record = {"date": normalized_date, **item}
            return False, f"该日期已存在相同待办：{_format_task_summary(normalized_date, item)}", record

    bucket.append(normalized_task)
    items_by_date[normalized_date] = bucket
    if not save_todo_items_by_date(items_by_date):
        return False, "保存待办失败，可能已达到数量上限或数据目录不可写", None

    record = {"date": normalized_date, **normalized_task}
    return True, f"已添加待办：{_format_task_summary(normalized_date, normalized_task)}", record


def _select_single_match(matches):
    if not matches:
        return None, "未找到匹配的待办事项"
    if len(matches) > 1:
        options = "；".join(_format_task_summary(item["date"], item) for item in matches[:5])
        more = f" 等 {len(matches)} 条" if len(matches) > 5 else ""
        return None, f"匹配到多条待办，请指定更准确的日期、时间或完整内容：{options}{more}"
    return matches[0], ""


def update_todo_item(
    date_key,
    match_text,
    *,
    match_ddl=None,
    new_date=None,
    new_ddl=None,
    new_text=None,
    completed=None,
):
    """修改单条匹配的待办并原子落盘；返回 (是否成功, 说明, 更新后条目或 None)。"""
    items_by_date = load_todo_items_by_date()
    matches = find_matching_todo_items(
        date_key,
        match_text,
        match_ddl=match_ddl,
        include_completed=True,
        items_by_date=items_by_date,
    )
    target, error = _select_single_match(matches)
    if target is None:
        return False, error, None

    old_date = target["date"]
    dest_date = old_date
    if new_date is not None and str(new_date).strip():
        dest_date = _normalize_date_key(new_date)
        if dest_date is None:
            return False, "新日期格式无效，请使用 YYYY-MM-DD", None

    dest_ddl = target["ddl"]
    if new_ddl is not None:
        raw_new_ddl = str(new_ddl).strip()
        if not raw_new_ddl:
            dest_ddl = ""
        else:
            parsed = _normalize_ddl_time(raw_new_ddl)
            if not parsed:
                return False, "新截止时间格式无效，请使用 HH:MM", None
            dest_ddl = parsed

    dest_text = target["text"] if new_text is None else str(new_text).strip()
    dest_completed = target["completed"] if completed is None else bool(completed)
    updated_task = _normalize_task_item({"ddl": dest_ddl, "text": dest_text, "completed": dest_completed})
    if updated_task is None:
        return False, f"新待办内容无效或超过 {MAX_TODO_TEXT_CHARS} 字", None

    old_bucket = list(items_by_date.get(old_date, []))
    if target["index"] >= len(old_bucket):
        return False, "待办列表已变化，请重试", None
    old_bucket.pop(target["index"])
    if old_bucket:
        items_by_date[old_date] = old_bucket
    else:
        items_by_date.pop(old_date, None)

    dest_bucket = list(items_by_date.get(dest_date, []))
    dest_bucket.append(updated_task)
    items_by_date[dest_date] = dest_bucket

    if not save_todo_items_by_date(items_by_date):
        return False, "保存修改失败，请检查内容或数据目录权限", None

    record = {"date": dest_date, **updated_task}
    return True, f"已更新待办：{_format_task_summary(dest_date, updated_task)}", record


def delete_todo_item(date_key, match_text, *, match_ddl=None):
    """删除单条匹配的待办并原子落盘；返回 (是否成功, 说明, 被删除条目或 None)。"""
    items_by_date = load_todo_items_by_date()
    matches = find_matching_todo_items(
        date_key,
        match_text,
        match_ddl=match_ddl,
        include_completed=True,
        items_by_date=items_by_date,
    )
    target, error = _select_single_match(matches)
    if target is None:
        return False, error, None

    bucket = list(items_by_date.get(target["date"], []))
    if target["index"] >= len(bucket):
        return False, "待办列表已变化，请重试", None
    bucket.pop(target["index"])
    if bucket:
        items_by_date[target["date"]] = bucket
    else:
        items_by_date.pop(target["date"], None)

    if not save_todo_items_by_date(items_by_date):
        return False, "删除待办失败，请检查数据目录权限", None

    removed = {
        "date": target["date"],
        "ddl": target["ddl"],
        "text": target["text"],
        "completed": target["completed"],
    }
    return True, f"已删除待办：{_format_task_summary(target['date'], removed)}", removed


def set_todo_completed_by_match(date_key, match_text, *, match_ddl=None, completed=True):
    """按日期和内容标记单条待办完成/未完成；优先匹配目标状态相反的条目。"""
    items_by_date = load_todo_items_by_date()
    matches = find_matching_todo_items(
        date_key,
        match_text,
        match_ddl=match_ddl,
        include_completed=True,
        items_by_date=items_by_date,
    )
    desired = bool(completed)
    opposite = [item for item in matches if item["completed"] is not desired]
    if opposite:
        matches = opposite
    target, error = _select_single_match(matches)
    if target is None:
        return False, error, None
    if target["completed"] is desired:
        label = "已完成" if desired else "未完成"
        record = {
            "date": target["date"],
            "ddl": target["ddl"],
            "text": target["text"],
            "completed": target["completed"],
        }
        return True, f"该待办原本就是{label}：{_format_task_summary(target['date'], record)}", record

    bucket = list(items_by_date.get(target["date"], []))
    bucket[target["index"]] = {
        "ddl": target["ddl"],
        "text": target["text"],
        "completed": desired,
    }
    items_by_date[target["date"]] = bucket
    if not save_todo_items_by_date(items_by_date):
        return False, "更新待办状态失败，请检查数据目录权限", None

    updated = {
        "date": target["date"],
        "ddl": target["ddl"],
        "text": target["text"],
        "completed": desired,
    }
    verb = "已完成" if desired else "已恢复为未完成"
    return True, f"{verb}：{_format_task_summary(target['date'], updated)}", updated


def complete_todo_item(date_key, ddl, text):
    """Mark one exact active item completed without deleting its content."""

    return set_todo_item_completed(date_key, ddl, text, completed=True)


def set_todo_item_completed(date_key, ddl, text, *, completed):
    """Update the completed state of one matching item and persist it."""

    items_by_date = load_todo_items_by_date()
    raw_date = str(date_key).strip()
    if len(raw_date) != 10:
        return False
    try:
        normalized_date = date.fromisoformat(raw_date).isoformat()
    except ValueError:
        return False
    normalized_target = _normalize_task_item({"ddl": ddl, "text": text})
    if normalized_target is None:
        return False

    tasks = list(items_by_date.get(normalized_date, []))
    for index, raw_task in enumerate(tasks):
        normalized_task = _normalize_task_item(raw_task)
        if normalized_task is None:
            continue
        if (
            normalized_task["ddl"] != normalized_target["ddl"]
            or normalized_task["text"] != normalized_target["text"]
            or normalized_task["completed"] is bool(completed)
        ):
            continue
        tasks[index] = {
            "ddl": normalized_task["ddl"],
            "text": normalized_task["text"],
            "completed": bool(completed),
        }
        items_by_date[normalized_date] = tasks
        return save_todo_items_by_date(items_by_date)
    return False
