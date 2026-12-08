"""待办与外部日历的三方合并规则：只做纯计算，不访问网络、文件或 Qt。

本地待办没有稳定 ID，因此以「日期 + 时间 + 正文」作为身份，完成状态是可同步的属性。
修改正文、时间或日期在远端表现为「归档旧页面 + 新建页面」。上一次同步结果（base）
记录每个远端页面对应的内容，用它判断哪一侧发生了变化。
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from src.domain.todo import normalize_task


@dataclass(frozen=True)
class SyncTask:
    date: str
    ddl: str
    text: str
    completed: bool

    @property
    def key(self):
        return (self.date, self.ddl, self.text)

    def to_dict(self):
        return {"date": self.date, "ddl": self.ddl, "text": self.text, "completed": self.completed}

    @classmethod
    def from_dict(cls, raw):
        if not isinstance(raw, dict):
            return None
        normalized = normalize_task(raw)
        date_key = str(raw.get("date", "")).strip()
        if normalized is None or len(date_key) != 10:
            return None
        return cls(date_key, normalized["ddl"], normalized["text"], normalized["completed"])


@dataclass(frozen=True)
class RemoteTask:
    page_id: str
    task: SyncTask
    edited_at: datetime


@dataclass
class SyncPlan:
    # ("create", SyncTask) / ("update", page_id, SyncTask) / ("trash", page_id)
    remote_ops: list = field(default_factory=list)
    # ("add", SyncTask) / ("remove", SyncTask) / ("set_completed", SyncTask)
    local_ops: list = field(default_factory=list)
    # 不依赖远端写入结果即可确定的新 base；create 成功后由执行方补充。
    base: dict = field(default_factory=dict)


def flatten_local_items(items_by_date):
    tasks = []
    for date_key, raw_tasks in items_by_date.items():
        for raw_task in raw_tasks or []:
            task = SyncTask.from_dict({**raw_task, "date": date_key}) if isinstance(raw_task, dict) else None
            if task is not None:
                tasks.append(task)
    return tasks


def plan_sync(local_tasks, remote_tasks, base, local_modified_at: Optional[datetime]):
    """计算一轮同步。两侧同时修改同一事项时，按最后修改时间决定以哪一侧为准。"""
    plan = SyncPlan()
    local_pool = defaultdict(list)
    for task in local_tasks:
        local_pool[task.key].append(task)

    def take_local(key, prefer_completed=None):
        candidates = local_pool.get(key)
        if not candidates:
            return None
        for index, candidate in enumerate(candidates):
            if prefer_completed is None or candidate.completed == prefer_completed:
                return candidates.pop(index)
        return candidates.pop(0)

    def remote_is_newer(remote):
        return local_modified_at is None or remote.edited_at > local_modified_at

    for page_id in sorted(base):
        previous = base[page_id]
        remote = remote_tasks.get(page_id)
        local = take_local(previous.key, previous.completed)
        if remote is not None and local is not None:
            remote_changed = remote.task != previous
            local_changed = local.completed != previous.completed
            if remote_changed and (not local_changed or remote_is_newer(remote)):
                if remote.task != local:
                    plan.local_ops.append(("remove", local))
                    plan.local_ops.append(("add", remote.task))
                plan.base[page_id] = remote.task
            elif local_changed:
                plan.remote_ops.append(("update", page_id, local))
                plan.base[page_id] = local
            else:
                plan.base[page_id] = previous
        elif remote is not None:
            # 本地已删除（或改了正文/时间）：远端未动就跟着删除，远端也改过则保留远端版本。
            if remote.task == previous:
                plan.remote_ops.append(("trash", page_id))
            else:
                plan.local_ops.append(("add", remote.task))
                plan.base[page_id] = remote.task
        elif local is not None:
            # 远端已删除：本地未改就跟着删除，本地改过完成状态则重新上传。
            if local == previous:
                plan.local_ops.append(("remove", local))
            else:
                plan.remote_ops.append(("create", local))

    for page_id in sorted(remote_tasks):
        if page_id in base:
            continue
        remote = remote_tasks[page_id]
        local = take_local(remote.task.key, remote.task.completed)
        if local is None:
            plan.local_ops.append(("add", remote.task))
            plan.base[page_id] = remote.task
        elif local.completed == remote.task.completed or remote_is_newer(remote):
            # 首次连接或同步记录丢失时，按内容关联已有的同名事项，避免重复。
            if local.completed != remote.task.completed:
                plan.local_ops.append(("set_completed", remote.task))
            plan.base[page_id] = remote.task
        else:
            plan.remote_ops.append(("update", page_id, local))
            plan.base[page_id] = local

    for candidates in local_pool.values():
        for local in candidates:
            plan.remote_ops.append(("create", local))
    return plan


def apply_local_ops(items_by_date, local_ops):
    """把远端带来的变化写进按日期组织的待办；操作按内容匹配，重复执行也不会出错。"""
    result = {date_key: [dict(task) for task in tasks] for date_key, tasks in items_by_date.items()}

    def find(task, completed=None):
        for index, raw in enumerate(result.get(task.date, [])):
            if (raw.get("ddl", ""), raw.get("text", "")) == (task.ddl, task.text) and (
                completed is None or (raw.get("completed") is True) == completed
            ):
                return index
        return None

    for op in local_ops:
        kind, task = op[0], op[1]
        if kind == "remove":
            index = find(task, task.completed)
            if index is None:
                index = find(task)
            if index is not None:
                result[task.date].pop(index)
                if not result[task.date]:
                    del result[task.date]
        elif kind == "add":
            if find(task, task.completed) is None:
                result.setdefault(task.date, []).append(
                    {"ddl": task.ddl, "text": task.text, "completed": task.completed})
        elif kind == "set_completed":
            index = find(task, not task.completed)
            if index is not None:
                result[task.date][index]["completed"] = task.completed
    return result
