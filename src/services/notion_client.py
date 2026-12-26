"""Notion REST 接口的最小封装：只负责请求、限速重试和字段转换，不做合并决策。

使用标准库 urllib，避免为可选功能新增依赖。API 版本固定为 2025-09-03（查询走 data_sources）。
"""

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from src.domain.todo import MAX_TODO_TEXT_CHARS, normalize_task
from src.domain.todo_sync import RemoteTask, SyncTask

API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"
# 普通套餐每个连接平均每秒 3 次请求，这里留出余量。
MIN_REQUEST_INTERVAL = 0.35
MAX_RETRIES = 4


class NotionError(RuntimeError):
    """可直接展示给用户的中文错误。"""


def _local_tz():
    return datetime.now().astimezone().tzinfo


def parse_notion_time(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


class NotionClient:
    def __init__(self, token, *, opener=urllib.request.urlopen, sleep=time.sleep, clock=time.monotonic):
        self._token = token
        self._opener = opener
        self._sleep = sleep
        self._clock = clock
        self._last_request = None

    def request(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        for attempt in range(MAX_RETRIES + 1):
            if self._last_request is not None:
                wait = MIN_REQUEST_INTERVAL - (self._clock() - self._last_request)
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._clock()
            request = urllib.request.Request(f"{API_BASE}{path}", data=data, method=method, headers={
                "Authorization": f"Bearer {self._token}",
                "Notion-Version": NOTION_VERSION,
                "Content-Type": "application/json",
            })
            try:
                with self._opener(request, timeout=20) as response:
                    return json.loads(response.read().decode("utf-8") or "{}")
            except urllib.error.HTTPError as error:
                if error.code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES:
                    retry_after = error.headers.get("Retry-After") if error.headers else None
                    try:
                        delay = float(retry_after)
                    except (TypeError, ValueError):
                        delay = 2 ** attempt
                    self._sleep(min(max(delay, 0.5), 30))
                    continue
                raise NotionError(self._describe_http_error(error)) from None
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                if attempt < MAX_RETRIES:
                    self._sleep(2 ** attempt)
                    continue
                raise NotionError(f"无法连接 Notion：{getattr(error, 'reason', error)}") from None
        raise NotionError("Notion 请求多次重试仍失败")

    @staticmethod
    def _describe_http_error(error):
        try:
            message = json.loads(error.read().decode("utf-8")).get("message", "")
        except (ValueError, OSError, AttributeError):
            message = ""
        hints = {
            401: "令牌无效或已撤销",
            403: "令牌没有该数据库的访问权限",
            404: "找不到数据库：检查 ID，并确认已把数据库分享给该连接",
            429: "请求过于频繁",
        }
        hint = hints.get(error.code, f"HTTP {error.code}")
        return f"Notion 返回错误：{hint}" + (f"（{message[:200]}）" if message else "")

    def resolve_data_source(self, database_id):
        database = self.request("GET", f"/databases/{database_id}")
        sources = database.get("data_sources") or []
        if not sources:
            raise NotionError("该数据库没有可用的数据源")
        return sources[0]["id"]

    def property_types(self, data_source_id):
        source = self.request("GET", f"/data_sources/{data_source_id}")
        return {name: prop.get("type") for name, prop in (source.get("properties") or {}).items()}

    def query_all(self, data_source_id):
        pages, cursor = [], None
        while True:
            body = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            result = self.request("POST", f"/data_sources/{data_source_id}/query", body)
            pages.extend(result.get("results") or [])
            if not result.get("has_more"):
                return pages
            cursor = result.get("next_cursor")

    def create_page(self, data_source_id, properties):
        page = self.request("POST", "/pages", {
            "parent": {"type": "data_source_id", "data_source_id": data_source_id},
            "properties": properties,
        })
        return page["id"]

    def update_page(self, page_id, properties):
        self.request("PATCH", f"/pages/{page_id}", {"properties": properties})

    def trash_page(self, page_id):
        self.request("PATCH", f"/pages/{page_id}", {"in_trash": True})


class TodoPropertyMapper:
    """本地 {日期, 时间, 正文, 完成} 与数据库三个属性之间的转换。"""

    def __init__(self, title="名称", date="日期", done="完成"):
        self.title, self.date, self.done = title, date, done

    def validate(self, property_types):
        expected = {self.title: "title", self.date: "date", self.done: "checkbox"}
        problems = [
            f"「{name}」应为 {kind} 类型" + ("（缺少该属性）" if name not in property_types else "")
            for name, kind in expected.items() if property_types.get(name) != kind
        ]
        if problems:
            raise NotionError("Notion 数据库字段不匹配：" + "；".join(problems))

    def to_properties(self, task):
        if task.ddl:
            start = datetime.fromisoformat(f"{task.date}T{task.ddl}").replace(tzinfo=_local_tz()).isoformat()
        else:
            start = task.date
        return {
            self.title: {"title": [{"type": "text", "text": {"content": task.text}}]},
            self.date: {"date": {"start": start}},
            self.done: {"checkbox": task.completed},
        }

    def from_page(self, page):
        """无法表示为本地待办的页面（无日期、无标题等）返回 None，同步时视为不受管理。"""
        if page.get("in_trash") or page.get("archived") or page.get("is_archived"):
            return None
        properties = page.get("properties") or {}
        title = "".join(
            part.get("plain_text") or (part.get("text") or {}).get("content", "")
            for part in (properties.get(self.title) or {}).get("title") or []
        )
        date_value = (properties.get(self.date) or {}).get("date") or {}
        start = date_value.get("start")
        if not start:
            return None
        if "T" in start:
            moment = datetime.fromisoformat(start.replace("Z", "+00:00"))
            if moment.tzinfo is not None:
                moment = moment.astimezone(_local_tz())
            date_key, ddl = moment.date().isoformat(), moment.strftime("%H:%M")
        else:
            date_key, ddl = start[:10], ""
        completed = (properties.get(self.done) or {}).get("checkbox") is True
        normalized = normalize_task({"ddl": ddl, "text": " ".join(title.split())[:MAX_TODO_TEXT_CHARS],
                                     "completed": completed})
        if normalized is None:
            return None
        edited = page.get("last_edited_time")
        edited_at = parse_notion_time(edited) if edited else datetime.now(timezone.utc)
        task = SyncTask(date_key, normalized["ddl"], normalized["text"], normalized["completed"])
        return RemoteTask(page["id"], task, edited_at)
