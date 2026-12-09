import io
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src.config.loader import load_notion_sync_config
from src.domain.todo_sync import RemoteTask, SyncTask, apply_local_ops, flatten_local_items, plan_sync
from src.function.notion_sync import run_sync_round
from src.services.notion_client import NotionClient, NotionError, TodoPropertyMapper

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
LATER = T0 + timedelta(hours=1)


def task(text="写报告", date="2026-11-07", ddl="14:00", completed=False):
    return SyncTask(date, ddl, text, completed)


def remote(page_id, sync_task, edited=T0):
    return {page_id: RemoteTask(page_id, sync_task, edited)}


class PlanSyncTests(unittest.TestCase):
    def test_new_local_task_is_created_remotely(self):
        plan = plan_sync([task()], {}, {}, T0)
        self.assertEqual(plan.remote_ops, [("create", task())])
        self.assertEqual(plan.local_ops, [])

    def test_new_remote_task_is_added_locally(self):
        plan = plan_sync([], remote("p1", task()), {}, T0)
        self.assertEqual(plan.local_ops, [("add", task())])
        self.assertEqual(plan.base, {"p1": task()})

    def test_first_sync_links_identical_tasks_without_duplicates(self):
        plan = plan_sync([task()], remote("p1", task()), {}, T0)
        self.assertEqual((plan.remote_ops, plan.local_ops), ([], []))
        self.assertEqual(plan.base, {"p1": task()})

    def test_local_completion_updates_remote(self):
        done = task(completed=True)
        plan = plan_sync([done], remote("p1", task()), {"p1": task()}, LATER)
        self.assertEqual(plan.remote_ops, [("update", "p1", done)])
        self.assertEqual(plan.base["p1"], done)

    def test_remote_edit_replaces_local_task(self):
        moved = task(date="2026-11-08", ddl="09:00")
        plan = plan_sync([task()], remote("p1", moved), {"p1": task()}, T0)
        self.assertEqual(plan.local_ops, [("remove", task()), ("add", moved)])
        self.assertEqual(plan.remote_ops, [])

    def test_conflict_uses_latest_side(self):
        local_done = task(completed=True)
        remote_moved = task(ddl="16:00")
        newer_remote = plan_sync([local_done], remote("p1", remote_moved, LATER), {"p1": task()}, T0)
        self.assertEqual(newer_remote.base["p1"], remote_moved)
        newer_local = plan_sync([local_done], remote("p1", remote_moved, T0), {"p1": task()}, LATER)
        self.assertEqual(newer_local.remote_ops, [("update", "p1", local_done)])

    def test_local_delete_trashes_unchanged_remote(self):
        plan = plan_sync([], remote("p1", task()), {"p1": task()}, LATER)
        self.assertEqual(plan.remote_ops, [("trash", "p1")])
        self.assertEqual(plan.base, {})

    def test_local_text_edit_becomes_trash_and_create(self):
        edited = task(text="写周报")
        plan = plan_sync([edited], remote("p1", task()), {"p1": task()}, LATER)
        self.assertEqual(plan.remote_ops, [("trash", "p1"), ("create", edited)])

    def test_remote_edit_survives_local_delete(self):
        moved = task(ddl="18:00")
        plan = plan_sync([], remote("p1", moved), {"p1": task()}, LATER)
        self.assertEqual(plan.local_ops, [("add", moved)])
        self.assertEqual(plan.remote_ops, [])

    def test_remote_delete_removes_unchanged_local(self):
        plan = plan_sync([task()], {}, {"p1": task()}, LATER)
        self.assertEqual(plan.local_ops, [("remove", task())])
        self.assertEqual(plan.remote_ops, [])

    def test_remote_delete_recreates_locally_changed_task(self):
        done = task(completed=True)
        plan = plan_sync([done], {}, {"p1": task()}, LATER)
        self.assertEqual(plan.remote_ops, [("create", done)])


class LocalOpsTests(unittest.TestCase):
    def test_apply_is_idempotent_and_keeps_other_items(self):
        items = {"2026-11-07": [{"ddl": "14:00", "text": "写报告", "completed": False},
                                {"ddl": "", "text": "其他", "completed": False}]}
        moved = task(date="2026-11-08")
        ops = [("remove", task()), ("add", moved), ("set_completed", task(text="其他", ddl="", completed=True))]
        once = apply_local_ops(items, ops)
        self.assertEqual(once, apply_local_ops(once, ops))
        self.assertEqual(once["2026-11-08"], [{"ddl": "14:00", "text": "写报告", "completed": False}])
        self.assertEqual(once["2026-11-07"], [{"ddl": "", "text": "其他", "completed": True}])
        self.assertEqual(items["2026-11-07"][0]["text"], "写报告")

    def test_flatten_skips_invalid_items(self):
        flat = flatten_local_items({"2026-11-07": [{"ddl": "9:5", "text": "a"}, {"text": ""}]})
        self.assertEqual(flat, [SyncTask("2026-11-07", "09:05", "a", False)])


class MapperTests(unittest.TestCase):
    def setUp(self):
        self.mapper = TodoPropertyMapper()

    def page(self, start, title="开会", done=False, **extra):
        return {"id": "p1", "last_edited_time": "2026-11-01T00:00:00.000Z", **extra, "properties": {
            "名称": {"title": [{"plain_text": title}]},
            "日期": {"date": {"start": start} if start else None},
            "完成": {"checkbox": done},
        }}

    def test_round_trip_with_time(self):
        properties = self.mapper.to_properties(task())
        start = properties["日期"]["date"]["start"]
        parsed = self.mapper.from_page(self.page(start, "写报告"))
        self.assertEqual(parsed.task, task())

    def test_date_only_and_skipped_pages(self):
        self.assertEqual(self.mapper.from_page(self.page("2026-11-07", done=True)).task,
                         SyncTask("2026-11-07", "", "开会", True))
        self.assertIsNone(self.mapper.from_page(self.page(None)))
        self.assertIsNone(self.mapper.from_page(self.page("2026-11-07", in_trash=True)))
        self.assertIsNone(self.mapper.from_page(self.page("2026-11-07", title="  ")))

    def test_validate_reports_missing_properties(self):
        with self.assertRaisesRegex(NotionError, "完成"):
            self.mapper.validate({"名称": "title", "日期": "date"})
        self.mapper.validate({"名称": "title", "日期": "date", "完成": "checkbox", "其他": "url"})


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class ClientTests(unittest.TestCase):
    def test_retries_after_rate_limit(self):
        calls, sleeps = [], []

        def opener(request, timeout):
            calls.append(request.get_method())
            if len(calls) == 1:
                raise urllib.error.HTTPError(request.full_url, 429, "rate", {"Retry-After": "2"}, io.BytesIO(b"{}"))
            return FakeResponse(b'{"id": "ok"}')

        client = NotionClient("secret", opener=opener, sleep=sleeps.append, clock=lambda: 1000.0)
        self.assertEqual(client.request("GET", "/users/me"), {"id": "ok"})
        self.assertEqual(len(calls), 2)
        self.assertIn(2.0, sleeps)

    def test_auth_error_is_readable(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 401, "no", {}, io.BytesIO(b'{"message": "bad"}'))

        client = NotionClient("secret", opener=opener, sleep=lambda s: None)
        with self.assertRaisesRegex(NotionError, "令牌无效"):
            client.request("GET", "/users/me")


class FakeNotion:
    def __init__(self):
        self.pages, self.counter = {}, 0
        self.mapper = TodoPropertyMapper()

    def resolve_data_source(self, database_id):
        return "ds"

    def property_types(self, data_source_id):
        return {"名称": "title", "日期": "date", "完成": "checkbox"}

    def query_all(self, data_source_id):
        return [page for page in self.pages.values() if not page.get("in_trash")]

    def create_page(self, data_source_id, properties):
        self.counter += 1
        page_id = f"p{self.counter}"
        self.pages[page_id] = {"id": page_id, "last_edited_time": "2026-11-01T00:00:00Z", "properties": properties}
        return page_id

    def update_page(self, page_id, properties):
        self.pages[page_id]["properties"] = properties

    def trash_page(self, page_id):
        self.pages[page_id]["in_trash"] = True


class SyncRoundTests(unittest.TestCase):
    def test_round_trip_reaches_steady_state(self):
        notion, mapper = FakeNotion(), TodoPropertyMapper()
        local = {"2026-11-07": [{"ddl": "14:00", "text": "写报告", "completed": False}]}
        state = {"database_id": "db", "base": {}, "pending_local_ops": []}
        state, stats = run_sync_round(notion, mapper, state, local, T0)
        self.assertEqual(stats["created"], 1)
        self.assertEqual(list(state["base"]), ["p1"])
        state, stats = run_sync_round(notion, mapper, state, local, T0)
        self.assertEqual(stats, {"created": 0, "updated": 0, "trashed": 0, "local": 0})
        state, stats = run_sync_round(notion, mapper, state, {}, LATER)
        self.assertEqual(stats["trashed"], 1)
        self.assertTrue(notion.pages["p1"]["in_trash"])


class ConfigTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private.yaml"
            path.write_text(text, encoding="utf-8")
            return load_notion_sync_config(path)

    def test_missing_section_stays_disabled(self):
        self.assertFalse(self.load("snooze_minutes: 10\n")["enabled"])

    def test_missing_private_file_stays_disabled(self):
        self.assertFalse(load_notion_sync_config(Path(tempfile.gettempdir()) / "no-such-private.yaml")["enabled"])

    def test_frozen_build_reads_private_file_next_to_exe(self):
        from unittest.mock import patch
        from src.config.loader import private_config_path

        exe = Path(tempfile.gettempdir()) / "dmaid_wisdel_v2.2.exe"
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)):
            self.assertEqual(private_config_path(), exe.resolve().parent / "private.yaml")
        self.assertEqual(private_config_path().parent.name, "config")

    def test_committed_template_is_valid_and_disabled(self):
        template = Path(__file__).resolve().parents[1] / "config" / "private.example.yaml"
        config = load_notion_sync_config(template)
        self.assertFalse(config["enabled"])
        self.assertEqual(config["database_id"], "")
        self.assertEqual(config["title_property"], "名称")

    def test_valid_section(self):
        config = self.load(
            "notion_sync:\n  enabled: true\n  database_id: \"1A2B3C4D-1a2b-3c4d-5e6f-1a2b3c4d5e6f\"\n"
            "  interval_minutes: 9999\n  done_property: 已完成\n")
        self.assertTrue(config["enabled"])
        self.assertEqual(config["database_id"], "1a2b3c4d1a2b3c4d5e6f1a2b3c4d5e6f")
        self.assertEqual(config["interval_minutes"], 5)
        self.assertEqual(config["done_property"], "已完成")

    def test_enabled_without_valid_database_is_disabled(self):
        self.assertFalse(self.load("notion_sync:\n  enabled: true\n  database_id: abc\n")["enabled"])


@unittest.skipUnless(sys.platform == "win32", "DPAPI 仅在 Windows 可用")
class CredentialTests(unittest.TestCase):
    def test_dpapi_round_trip_never_stores_plaintext(self):
        from src.services import secret_store

        for spec, value in ((secret_store.NOTION_TOKEN, "ntn_example_token"),
                            (secret_store.LLM_API_KEY, "sk-example-key")):
            with self.subTest(spec=spec.label), tempfile.TemporaryDirectory() as folder,                     patch.dict(os.environ, {spec.env_var: ""}):
                secret_store.save_secret(folder, spec, value)
                raw = (Path(folder) / spec.filename).read_bytes()
                self.assertNotIn(value.encode(), raw)
                self.assertEqual(secret_store.load_secret(folder, spec), value)
                secret_store.delete_secret(folder, spec)
                self.assertIsNone(secret_store.load_secret(folder, spec))


if __name__ == "__main__":
    unittest.main()
