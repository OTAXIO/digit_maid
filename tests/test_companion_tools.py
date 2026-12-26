import base64
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.config.loader import load_ai_config
from src.domain.companion import STICKERS
from src.domain.companion_tools import build_tools_prompt_section, resolve_enabled_tools
from src.domain.pet_games import PetGames
from src.function import todo_store
from src.services.llm_client import LLMClient
from src.services.web_search import (
    SearchResponse,
    SearchResult,
    WebSearchError,
    WebpageContent,
    fetch_webpage,
    parse_bing_results,
    parse_duckduckgo_results,
    search_web,
    validate_public_url,
)
from src.ui import companion as companion_module
from src.ui.chat_bar import ChatBar
from src.ui.companion import CompanionManager
from src.ui.companion_tools import CompanionToolRuntime
from src.ui.maid_window import MaidWindow
from src.ui.theme import chat_theme

APP = QApplication.instance() or QApplication([])


class TodoCrudTests(unittest.TestCase):
    def _patch_store(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name, "todo.json")
        patcher = patch.object(todo_store, "get_todo_data_path", return_value=str(path))
        patcher.start()
        self.addCleanup(patcher.stop)
        todo_store.save_todo_items_by_date({})
        return path

    def test_add_list_update_complete_and_delete_todo(self):
        self._patch_store()
        ok, msg, added = todo_store.add_todo_item("2026-12-14", "开组会", ddl="15:00")
        self.assertTrue(ok, msg)
        self.assertEqual(added, {"date": "2026-12-14", "ddl": "15:00", "text": "开组会", "completed": False})

        # 重复未完成待办会被拒绝，避免模型重复写入
        ok_dup, _, _ = todo_store.add_todo_item("2026-12-14", "开组会", ddl="15:00")
        self.assertFalse(ok_dup)

        # 非法日期/时间被拒绝
        self.assertFalse(todo_store.add_todo_item("tomorrow", "测试")[0])
        self.assertFalse(todo_store.add_todo_item("2026-12-14", "测试", ddl="25:99")[0])

        todo_store.add_todo_item("2026-12-15", "提交论文初稿", ddl="18:30")
        listed = todo_store.list_todo_items(start_date="2026-12-14", end_date="2026-12-15")
        self.assertEqual(len(listed), 2)
        self.assertEqual(listed[0]["text"], "开组会")

        # 修改日期与时间
        ok_upd, _, updated = todo_store.update_todo_item(
            "2026-12-14", "组会", new_date="2026-12-16", new_ddl="16:30", new_text="课题组周会"
        )
        self.assertTrue(ok_upd)
        self.assertEqual(updated["date"], "2026-12-16")
        self.assertEqual(updated["ddl"], "16:30")
        self.assertEqual(updated["text"], "课题组周会")

        # 标记完成
        ok_done, _, done_item = todo_store.set_todo_completed_by_match("2026-12-16", "周会", completed=True)
        self.assertTrue(ok_done)
        self.assertTrue(done_item["completed"])
        active_only = todo_store.list_todo_items(include_completed=False)
        self.assertEqual([item["text"] for item in active_only], ["提交论文初稿"])

        # 删除并清理空日期桶
        ok_del, _, removed = todo_store.delete_todo_item("2026-12-16", "课题组周会")
        self.assertTrue(ok_del)
        self.assertEqual(removed["text"], "课题组周会")
        self.assertNotIn("2026-12-16", todo_store.load_todo_items_by_date())

    def test_ambiguous_match_refuses_update_or_delete(self):
        self._patch_store()
        todo_store.add_todo_item("2026-12-14", "上午复习算法", ddl="09:00")
        todo_store.add_todo_item("2026-12-14", "晚上复习算法", ddl="20:00")
        ok_del, msg, _ = todo_store.delete_todo_item("2026-12-14", "复习算法")
        self.assertFalse(ok_del)
        self.assertIn("匹配到多条", msg)
        self.assertEqual(len(todo_store.list_todo_items()), 2)


class WebSearchServiceTests(unittest.TestCase):
    def test_parse_bing_results_decodes_redirect_url(self):
        target = "https://example.org/docs/guide?a=1"
        encoded = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
        html = f"""
        <ol id="b_results">
          <li class="b_algo">
            <h2><a href="https://cn.bing.com/ck/a?u=a1{encoded}&amp;ntb=1">Python 官方指南</a></h2>
            <div class="b_caption"><p>这是一段 <strong>Bing</strong> 摘要。</p></div>
          </li>
        </ol>
        """
        results = parse_bing_results(html, limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "Python 官方指南")
        self.assertEqual(results[0].url, target)
        self.assertEqual(results[0].snippet, "这是一段 Bing 摘要。")

    def test_parse_duckduckgo_results_decodes_uddg(self):
        html = """
        <div class="result">
          <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F">Python Docs</a>
          <a class="result__snippet">Official Python documentation.</a>
        </div>
        """
        results = parse_duckduckgo_results(html, limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].url, "https://docs.python.org/3/")
        self.assertEqual(results[0].snippet, "Official Python documentation.")

    def test_auto_provider_falls_back_from_bing_to_duckduckgo(self):
        seen_urls = []

        def fake_fetcher(url, **kwargs):
            seen_urls.append(url)
            if "bing.com" in url:
                raise WebSearchError("网络请求超时")
            return (
                url,
                "text/html; charset=utf-8",
                '<a class="result__a" href="https://example.com/news">新闻标题</a>'
                '<div class="result__snippet">最新消息摘要</div>',
            )

        response = search_web("今日天气", provider="auto", fetcher=fake_fetcher)
        self.assertEqual(len(seen_urls), 2)
        self.assertEqual(response.provider, "duckduckgo")
        self.assertEqual(response.results[0].title, "新闻标题")

    def test_validate_public_url_blocks_private_and_local_targets(self):
        for bad in (
            "file:///etc/passwd",
            "http://localhost:8000",
            "http://127.0.0.1/admin",
            "http://192.168.1.10/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(WebSearchError):
                    validate_public_url(bad)

        # 域名解析到内网 IP 同样被拒绝
        with self.assertRaises(WebSearchError):
            validate_public_url(
                "https://internal.example.com/secret",
                resolver=lambda host, port: [(2, 1, 6, "", ("10.0.0.5", port))],
            )

        ok = validate_public_url(
            "https://example.com/page",
            resolver=lambda host, port: [(2, 1, 6, "", ("93.184.216.34", port))],
        )
        self.assertEqual(ok, "https://example.com/page")

    def test_fetch_webpage_strips_scripts_and_truncates(self):
        html = (
            "<html><head><title>测试页面</title><style>body{color:red}</style></head>"
            "<body><script>alert(1)</script><h1>主标题</h1><p>" + ("内容" * 300) + "</p></body></html>"
        )
        page = fetch_webpage(
            "https://example.com/article",
            max_chars=250,
            fetcher=lambda url, **kw: (url, "text/html; charset=utf-8", html),
        )
        self.assertEqual(page.title, "测试页面")
        self.assertIn("主标题", page.text)
        self.assertNotIn("alert(1)", page.text)
        self.assertNotIn("color:red", page.text)
        self.assertTrue(page.truncated)
        self.assertLessEqual(len(page.text), 252)


class ToolPermissionsAndConfigTests(unittest.TestCase):
    def test_share_todos_false_disables_all_todo_tools(self):
        specs = resolve_enabled_tools({"web_search": True, "todo_write": True, "todo_delete": True}, share_todos=False)
        names = {spec.name for spec in specs}
        self.assertIn("web_search", names)
        self.assertNotIn("list_todos", names)
        self.assertNotIn("add_todo", names)
        self.assertNotIn("delete_todo", names)

    def test_config_parses_tools_and_web_search_options(self):
        yaml_text = (
            "ai:\n"
            "  tools:\n"
            "    todo_delete: false\n"
            "    screenshot: false\n"
            "    games: false\n"
            "    performance: false\n"
            "    focus_timer: false\n"
            "  web_search:\n"
            "    provider: duckduckgo\n"
            "    max_results: 7\n"
            "    timeout_seconds: 15\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "private.yaml")
            path.write_text(yaml_text, encoding="utf-8")
            config = load_ai_config(path)
        self.assertFalse(config["tools"]["todo_delete"])
        self.assertFalse(config["tools"]["screenshot"])
        for key in ("games", "performance", "focus_timer"):
            self.assertFalse(config["tools"][key])
        self.assertTrue(config["tools"]["web_search"])
        self.assertEqual(config["web_search"]["provider"], "duckduckgo")
        self.assertEqual(config["web_search"]["max_results"], 7)
        self.assertEqual(config["web_search"]["timeout_seconds"], 15)

    def test_prompt_section_mentions_confirmation_policy(self):
        specs = resolve_enabled_tools()
        section = build_tools_prompt_section(specs, confirm_todo_delete=True)
        self.assertIn("web_search", section)
        self.assertIn("delete_todo", section)
        self.assertIn("弹窗请主人确认", section)


class _ToolLoopFakeHandler(BaseHTTPRequestHandler):
    reject_tools = False
    requests = []
    responses = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append(body)
        if self.reject_tools and "tools" in body:
            status = 400
            payload = {"type": "error", "error": {"type": "invalid_request_error", "message": "tools not supported"}}
        else:
            status = 200
            payload = type(self).responses.pop(0)
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class LLMClientToolLoopTests(unittest.TestCase):
    def setUp(self):
        _ToolLoopFakeHandler.reject_tools = False
        _ToolLoopFakeHandler.requests = []
        _ToolLoopFakeHandler.responses = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _ToolLoopFakeHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/anthropic"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_tool_use_round_trip_returns_final_reply_and_events(self):
        _ToolLoopFakeHandler.responses = [
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "deepseek-v4-flash",
                "content": [
                    {"type": "tool_use", "id": "call_1", "name": "web_search", "input": {"query": "上海天气"}},
                ],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 10},
            },
            {
                "id": "msg_2",
                "type": "message",
                "role": "assistant",
                "model": "deepseek-v4-flash",
                "content": [{"type": "text", "text": '{"say": "今天上海晴，18度，记得带外套。", "action": "talk"}'}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 20, "output_tokens": 15},
            },
        ]
        client = LLMClient("sk-test", base_url=self.base_url, model="deepseek-v4-flash", max_tokens=400, timeout=5)
        executed = []
        text, events = client.complete_with_tools(
            "sys",
            [{"role": "user", "content": "查一下上海天气"}],
            tools=[{"name": "web_search", "description": "search", "input_schema": {"type": "object"}}],
            execute_tool=lambda name, args: (executed.append((name, args)) or (True, "已联网搜索「上海天气」", "晴 18度")),
        )
        self.assertIn("今天上海晴", text)
        self.assertEqual(executed, [("web_search", {"query": "上海天气"})])
        self.assertEqual(events, [{"tool": "web_search", "ok": True, "summary": "已联网搜索「上海天气」"}])
        # 第二轮请求带回 tool_result
        second_messages = _ToolLoopFakeHandler.requests[1]["messages"]
        self.assertEqual(second_messages[-1]["role"], "user")
        self.assertEqual(second_messages[-1]["content"][0]["type"], "tool_result")
        self.assertEqual(second_messages[-1]["content"][0]["tool_use_id"], "call_1")
        self.assertGreaterEqual(_ToolLoopFakeHandler.requests[0]["max_tokens"], 1024)

    def test_gateway_rejecting_tools_degrades_gracefully(self):
        _ToolLoopFakeHandler.reject_tools = True
        _ToolLoopFakeHandler.responses = [
            {
                "id": "msg_fallback",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [{"type": "text", "text": '{"say": "普通回复", "action": "idle"}'}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 5, "output_tokens": 5},
            }
        ]
        client = LLMClient("sk-test", base_url=self.base_url, model="m", max_tokens=200, timeout=5)
        client._send_thinking = False
        text, events = client.complete_with_tools(
            "sys",
            [{"role": "user", "content": "你好"}],
            tools=[{"name": "web_search", "description": "search", "input_schema": {"type": "object"}}],
            execute_tool=lambda *a: (True, "", ""),
        )
        self.assertIn("普通回复", text)
        self.assertEqual(events, [])
        self.assertFalse(client._supports_tools)


class _FakePanel:
    def __init__(self, visible=True):
        self._visible = visible
        self.saved_drafts = 0
        self.reloaded = 0

    def isVisible(self):
        return self._visible

    def _save_current_editor(self):
        self.saved_drafts += 1
        return True

    def reload_data(self):
        self.reloaded += 1


class _FakeActions:
    def __init__(self, panel):
        self.todo_panel = panel


class _FakeReminder:
    def __init__(self):
        self.refreshed = 0

    def refresh_desktop_guard(self):
        self.refreshed += 1


class _FakeNotionSync:
    def __init__(self):
        self.sync_requests = 0

    def request_sync(self):
        self.sync_requests += 1


class _FakeDialogue:
    def __init__(self):
        self.messages = []
        self.current_bubble = None

    def show_message(self, title, content, duration_ms=0):
        self.messages.append((title, content))

    def say(self, content, duration_ms=0, sticker=None):
        self.messages.append(("维维美", content))


class _FakeMaid:
    def __init__(self, panel_visible=True):
        self.qobject = QObject()
        self.dialogue_system = _FakeDialogue()
        self.current_action = "idle"
        self.played = []
        self.anim_cfg = {"actions": {}}
        self.panel = _FakePanel(visible=panel_visible)
        self.maid_actions = _FakeActions(self.panel)
        self.todo_reminder_manager = _FakeReminder()
        self.notion_sync_manager = _FakeNotionSync()

    def play_action(self, name, force_loop=None):
        self.played.append((name, force_loop))
        self.current_action = name
        return True


class _ToolScriptedClient:
    """模拟支持 complete_with_tools 的 LLM 客户端，用于测试主线程桥接与交互。"""

    def __init__(self, tool_calls, final_reply):
        self.tool_calls = list(tool_calls)
        self.final_reply = final_reply
        self.complete_calls = []
        self.tool_results = []

    def complete(self, system, messages):
        self.complete_calls.append((system, messages))
        return self.final_reply

    def complete_with_tools(
        self,
        system,
        messages,
        *,
        tools,
        execute_tool,
        max_rounds=5,
        on_tool_start=None,
        on_tool_done=None,
    ):
        events = []
        for name, args in self.tool_calls:
            if on_tool_start:
                on_tool_start(name, args)
            ok, summary, content = execute_tool(name, args)
            self.tool_results.append((name, ok, summary, content))
            events.append({"tool": name, "ok": ok, "summary": summary})
            if on_tool_done:
                on_tool_done(name, ok, summary)
        return self.final_reply, events


class CompanionToolsIntegrationTests(unittest.TestCase):
    def _patch_todo_file(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name, "todo.json")
        patcher = patch.object(todo_store, "get_todo_data_path", return_value=str(path))
        patcher.start()
        self.addCleanup(patcher.stop)
        todo_store.save_todo_items_by_date({})
        return path

    def _make_manager(self, client, *, panel_visible=False, confirm_result=True):
        maid = _FakeMaid(panel_visible=panel_visible)
        confirm_prompts = []
        config = dict(companion_module.DEFAULT_AI_CONFIG)
        config["tools"] = dict(companion_module.DEFAULT_AI_CONFIG["tools"])
        folder = tempfile.mkdtemp()

        def confirm_fn(title, desc):
            confirm_prompts.append((threading.current_thread() is threading.main_thread(), title, desc))
            return confirm_result

        with patch.object(companion_module, "load_secret", return_value="sk-test"):
            manager = CompanionManager(
                maid.qobject,
                config=config,
                client_factory=lambda *a, **k: client,
                data_dir=folder,
                clock=lambda: datetime(2026, 12, 13, 10, 0),
            )
        manager.maid = maid
        manager.tool_runtime = CompanionToolRuntime(
            maid,
            config=config,
            run_on_ui_thread=manager._invoke_on_ui_thread,
            confirm_handler=confirm_fn,
            web_search_fn=lambda q, **kw: SearchResponse(
                query=q,
                provider="bing",
                results=(SearchResult("示例结果", "https://example.com", "这是搜索摘要"),),
            ),
            fetch_webpage_fn=lambda url, **kw: WebpageContent(url, "示例页", "正文内容", False),
            list_apps_fn=lambda: {"记事本": ["notepad.exe"]},
            open_app_fn=lambda name: f"已启动{name}" if name == "记事本" else f"未配置应用: {name}",
            screenshot_fn=lambda save_dir=None: "屏幕已截图，保存为: C:/shot.png",
        )
        return manager, maid, confirm_prompts

    def _wait_idle(self, manager):
        deadline = time.monotonic() + 4
        while manager.is_busy and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        APP.processEvents()
        self.assertFalse(manager.is_busy)

    def test_add_todo_executes_directly_and_syncs_ui_and_notion(self):
        self._patch_todo_file()
        client = _ToolScriptedClient(
            [("add_todo", {"date": "2026-12-14", "text": "交实验报告", "ddl": "17:00"})],
            '{"say": "好啦，明天 17:00 交实验报告记下了。", "action": "talk"}',
        )
        manager, maid, _ = self._make_manager(client, panel_visible=False)
        manager.ask("帮我加一个明天下午5点交实验报告的日程")
        self._wait_idle(manager)

        items = todo_store.list_todo_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "交实验报告")
        self.assertEqual(maid.todo_reminder_manager.refreshed, 1)
        self.assertEqual(maid.notion_sync_manager.sync_requests, 1)
        self.assertIn("记下了", maid.dialogue_system.messages[-1][1])

    def test_add_todo_reloads_open_panel_without_triggering_notion_sync(self):
        self._patch_todo_file()
        client = _ToolScriptedClient(
            [("add_todo", {"date": "2026-12-14", "text": "买牛奶", "ddl": ""})],
            '{"say": "记好了。", "action": "talk"}',
        )
        manager, maid, _ = self._make_manager(client, panel_visible=True)
        manager.ask("明天买牛奶")
        self._wait_idle(manager)

        self.assertEqual(maid.panel.saved_drafts, 1)
        self.assertEqual(maid.panel.reloaded, 1)
        self.assertEqual(maid.notion_sync_manager.sync_requests, 0)

    def test_delete_todo_requires_ui_confirmation_and_respects_cancel(self):
        self._patch_todo_file()
        todo_store.add_todo_item("2026-12-14", "临时会议", ddl="14:00")

        # 用户取消删除
        client_cancel = _ToolScriptedClient(
            [("delete_todo", {"date": "2026-12-14", "match_text": "临时会议"})],
            '{"say": "哼，那本小姐就留着啦。", "action": "sit"}',
        )
        manager, maid, prompts = self._make_manager(client_cancel, confirm_result=False)
        manager.ask("删掉明天临时会议")
        self._wait_idle(manager)

        self.assertEqual(len(prompts), 1)
        self.assertTrue(prompts[0][0])  # 确认弹窗一定在主线程弹出
        self.assertIn("临时会议", prompts[0][2])
        self.assertEqual(len(todo_store.list_todo_items()), 1)  # 未删除

        # 用户确认删除
        client_confirm = _ToolScriptedClient(
            [("delete_todo", {"date": "2026-12-14", "match_text": "临时会议"})],
            '{"say": "已经帮你删掉啦。", "action": "talk"}',
        )
        manager2, maid2, prompts2 = self._make_manager(client_confirm, confirm_result=True)
        manager2.ask("删掉明天临时会议")
        self._wait_idle(manager2)

        self.assertEqual(len(prompts2), 1)
        self.assertEqual(todo_store.list_todo_items(), [])
        self.assertEqual(maid2.notion_sync_manager.sync_requests, 1)

    def test_web_search_open_app_and_screenshot_tools_work(self):
        self._patch_todo_file()
        client = _ToolScriptedClient(
            [
                ("web_search", {"query": "Python 3.13"}),
                ("list_apps", {}),
                ("open_app", {"app_name": "记事本"}),
                ("take_screenshot", {"save_to": "default"}),
            ],
            '{"say": "都办妥了。", "action": "special"}',
        )
        manager, _, _ = self._make_manager(client)
        statuses = []
        recorded_events = []
        manager.tool_status_changed.connect(statuses.append)
        manager.tool_events_recorded.connect(recorded_events.append)

        manager.ask("帮我查一下 Python 3.13，顺便打开记事本并截屏")
        self._wait_idle(manager)

        self.assertTrue(all(item[1] for item in client.tool_results))
        self.assertTrue(any("联网搜索" in s for s in statuses))
        self.assertEqual(len(recorded_events), 1)
        self.assertEqual(len(recorded_events[0]), 4)

    def test_proactive_mode_never_uses_tools(self):
        self._patch_todo_file()
        client = _ToolScriptedClient(
            [("add_todo", {"date": "2026-12-14", "text": "不该执行"})],
            '{"say": "", "action": "walk"}',
        )
        manager, _, _ = self._make_manager(client)
        manager.speak_proactively()
        self._wait_idle(manager)

        self.assertEqual(len(client.complete_calls), 1)
        self.assertEqual(client.tool_results, [])
        self.assertEqual(todo_store.list_todo_items(), [])

    def test_chat_bar_shows_tool_status_and_receipts(self):
        self._patch_todo_file()
        client = _ToolScriptedClient(
            [("web_search", {"query": "PyQt6"})],
            '{"say": "PyQt6 是 Python 的 Qt6 绑定。", "action": "talk"}',
        )
        manager, _, _ = self._make_manager(client)

        folder = tempfile.mkdtemp()
        settings = QSettings(os.path.join(folder, "bar.ini"), QSettings.Format.IniFormat)
        with patch.object(chat_theme, "_settings", lambda: settings):
            chat_theme._current = None
            bar = ChatBar(manager, settings=settings)
            self.addCleanup(bar.deleteLater)
            bar.open()
            bar.input.setPlainText("查一下 PyQt6")
            bar.submit()
            self._wait_idle(manager)
            transcript = bar.transcript.text()
            self.assertIn("✓ 已联网搜索「PyQt6」", transcript)
            self.assertIn("PyQt6 是 Python 的 Qt6 绑定", transcript)


class PetGamesTests(unittest.TestCase):
    def test_random_results_and_score(self):
        games = PetGames()
        with patch("src.domain.pet_games.random.randint", side_effect=[3, 6]):
            self.assertIn("合计 9 点", games.play({"game": "dice", "count": 2}))
        with patch("src.domain.pet_games.random.choice", side_effect=["石头", "布", "剪刀", "正面", "面"]):
            for _ in range(3):
                result = games.play({"game": "rps", "hand": "布"})
            self.assertIn("1 胜 1 负 1 平", result)
            self.assertIn("正面", games.play({"game": "coin"}))
            self.assertIn("「面」", games.play({"game": "pick", "options": ["饭", "面"]}))

    def test_invalid_inputs_and_permissions(self):
        for args in ({"game": "dice", "sides": True}, {"game": "dice", "count": 11},
                     {"game": "pick", "options": ["面", " 面"]}, {"game": "rps"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                PetGames().play(args)
        disabled = {"games": False, "performance": False, "focus_timer": False}
        names = {s.name for s in resolve_enabled_tools(disabled)}
        self.assertFalse(names & {"play_game", "pet_show", "focus_timer"})


class PetActivitiesTests(unittest.TestCase):
    def setUp(self):
        config = dict(companion_module.DEFAULT_AI_CONFIG, enabled=False, share_todos=False)
        with patch("src.ui.maid_window.NotionSyncManager"), patch("src.ui.todo_reminder.QTimer.singleShot"), \
                patch("src.ui.companion.load_ai_config", return_value=config):
            self.maid = MaidWindow()
        self.maid.user_scale = 1.0
        self.maid._apply_clip_geometry()
        self.maid._place_on_ground_initially()
        self.maid.play_action("idle")
        self.maid.show()
        self.manager = self.maid.companion
        self.client = _ToolScriptedClient([], '{"say":"好！","action":"sleep"}')
        self.manager._client = self.client
        self.show = self.manager.pet_show
        self.bar = ChatBar(self.manager, self.maid)
        self.bar.open()
        self.controls = self.bar.activities

    def tearDown(self):
        self.manager.stop()
        self.bar.close()
        self.bar.deleteLater()
        self.maid.shutdown_controller.finished = True
        self.maid.todo_reminder_manager.stop()
        self.maid.dialogue_system.hide_dialogue()
        self.maid.close()
        self.maid.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _send(self, calls):
        self.client.tool_calls = calls
        self.bar.submit()
        deadline = time.monotonic() + 4
        while self.manager.is_busy and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(self.manager.is_busy)
        self.assertEqual(len(self.client.tool_results), len(calls))
        self.assertTrue(all(result[1] for result in self.client.tool_results), self.client.tool_results)

    def test_chat_to_real_walk_turn_and_expression(self):
        self.controls.examples[0].click()
        self.assertIn("转身", self.bar.input.toPlainText())
        self.assertFalse(self.controls.examples[1].isEnabled())
        steps = ["go_center", "turn", "cheer", "sit"]
        self._send([("pet_show", {"mode": "perform", "steps": steps})])
        self.assertIn("开始表演", self.bar.transcript.text())
        self.show._advance()
        self.assertEqual(self.maid.current_action, "move")
        for _ in range(500):
            if self.maid._walk_goal_x is None:
                break
            self.maid._on_wander_tick()
        before = self.maid.is_flipped
        self.show._advance()
        self.assertNotEqual(before, self.maid.is_flipped)
        for action in ["cheer", "sit", "idle"]:
            self.show._advance()
            self.assertEqual(self.maid.current_action, action)
        self.assertFalse(self.show.active)
        self.assertTrue(self.maid.inactivity_timer.isActive())

    def test_follow_stops_on_click_and_timeout(self):
        with patch("src.ui.pet_activities.QCursor") as cursor:
            start = self.maid.body_center_global().x()
            cursor.pos.return_value = QPoint(start + 200, 10)
            self.show.command({"mode": "follow"})
            self.assertGreater(self.maid.body_center_global().x(), start)
            self.assertTrue(self.controls.stop_button.isVisible())
            QTest.mouseClick(self.maid, Qt.MouseButton.LeftButton)
            self.assertFalse(self.show.active)
            self.assertFalse(self.show.timer.isActive())
            self.maid.play_action("idle")
            self.show.command({"mode": "follow"})
            self.show.follow_until = time.monotonic() - 1
            self.show._advance()
            self.assertEqual(self.maid.current_action, "idle")
            self.assertFalse(self.show.active)

    def test_follow_rests_at_window_edge_until_pointer_reverses(self):
        with patch("src.ui.pet_activities.QCursor") as cursor:
            area = self.maid.screen().availableGeometry()
            cursor.pos.return_value = area.topLeft()
            self.show.command({"mode": "follow"})
            for _ in range(60):
                self.show._advance()
            self.assertEqual(self.maid.current_action, "idle")
            movie = self.maid.current_movie
            for _ in range(5):
                self.show._advance()
                self.assertIs(movie, self.maid.current_movie)
            cursor.pos.return_value = area.topRight()
            self.show._advance()
            self.assertEqual(self.maid.current_action, "move")

    def test_focus_and_game_from_same_request(self):
        self.bar.input.setPlainText("猜拳我出布，然后计时提醒我喝水")
        focus = self.manager.focus
        start = {"operation": "start", "seconds": 60, "label": "喝水"}
        self._send([("play_game", {"game": "rps", "hand": "布"}), ("focus_timer", start)])
        self.assertIn("你的战绩", self.bar.transcript.text())
        self.assertIn("喝水", self.controls.progress.text())
        with self.assertRaises(ValueError):
            focus.command(start)
        self.controls.pause_button.click()
        self.assertIn("已暂停", focus.status())
        self.bar.close()
        self.assertFalse(self.controls.clock.isActive())
        self.bar.open()
        self.controls.pause_button.click()
        self.assertTrue(focus.timer.isActive())
        focus.timer.start(10)
        QTest.qWait(80)
        self.assertFalse(focus.active)
        self.assertIn("时间到啦！喝水", self.bar.transcript.text())
        focus.command(start)
        self.controls.cancel_button.click()
        self.assertFalse(focus.active)

    def test_invalid_commands_preserve_active_show(self):
        self.show.command({"mode": "perform", "steps": ["smile"]})
        for args in ({"mode": "perform", "steps": ["turn"] * 9}, {"mode": "follow", "seconds": -1},
                     {"mode": "perform", "steps": ["die"]}):
            with self.assertRaises(ValueError):
                self.show.command(args)
        self.assertEqual(self.maid.current_action, "smile")
        self.controls.stop_button.click()
        self.assertEqual(self.maid.current_action, "idle")

    def test_show_and_timer_run_independently(self):
        self.show.command({"mode": "perform", "steps": ["turn", "smile"]})
        self.manager.focus.command({"operation": "start", "seconds": 60, "label": "起身休息" * 10})
        APP.processEvents()
        self.assertIn("表演", self.controls.progress.text())
        self.assertIn(":", self.controls.progress.text())
        self.controls.pause_button.click()
        self.assertTrue(self.show.active)
        self.controls.stop_button.click()
        self.assertTrue(self.manager.focus.active)
        self.manager.stop()
        self.assertFalse(self.manager.focus.active)
        self.assertFalse(self.controls.clock.isActive())

    def test_tool_receipt_survives_failure_of_final_reply(self):
        execute = self.client.complete_with_tools

        def timeout(*args, **kwargs):
            execute(*args, **kwargs)
            raise companion_module.LLMError("模拟超时")

        self.client.complete_with_tools = timeout
        self.bar.input.setPlainText("一分钟后提醒我休息")
        self._send([("focus_timer", {"operation": "start", "seconds": 60, "label": "休息"})])
        self.assertTrue(self.manager.focus.active)
        self.assertIn("✓ 休息", self.bar.transcript.text())
        self.assertIn("模拟超时", self.bar.transcript.text())

    def test_chat_only_gateway_hides_examples_but_preserves_local_controls(self):
        self.client.supports_tools = False
        self.bar._sync_state()
        self.assertFalse(self.controls.isVisible())
        self.assertIn("仅可聊天", self.bar.status_label.text())
        self.manager.focus.command({"operation": "start", "seconds": 60})
        self.assertTrue(self.controls.cancel_button.isVisible())
        self.controls.cancel_button.click()
        self.assertFalse(self.controls.isVisible())

    def test_stop_cannot_be_undone_by_final_reply(self):
        self.show.command({"mode": "perform", "steps": ["shout"]})
        self.bar.input.setPlainText("停止表演")
        self._send([("pet_show", {"mode": "stop"})])
        self.assertEqual(self.maid.current_action, "idle")
        self.assertFalse(self.show.active)

    def test_timed_show_finishes_without_manual_advance(self):
        self.show.command({"mode": "perform", "steps": ["turn"]})
        QTest.qWait(600)
        self.assertFalse(self.show.active)
        self.assertEqual(self.maid.current_action, "idle")

    def test_six_stickers_reach_bubble_and_chat_without_html_injection(self):
        for key, (number, description) in STICKERS.items():
            with self.subTest(sticker=key):
                self.client.final_reply = json.dumps({"say": "再来<img src='x'>", "action": "idle", "sticker": key})
                self.bar.input.setPlainText("发张表情")
                self._send([])
                bubble = self.maid.dialogue_system.current_bubble
                self.assertEqual(bubble.sticker.accessibleName(), description)
                self.assertFalse(bubble.sticker.pixmap().isNull())
                self.assertIn(f"vivi-{number}.png", self.bar.transcript.text())
                self.assertNotIn("<img src='x'>", self.bar.transcript.text())
                QTest.mouseClick(bubble, Qt.MouseButton.LeftButton)
                self.assertIn("&lt;img", bubble.label.text())
        self.bar._apply_theme()
        self.assertEqual(self.bar.transcript.text().count("<img "), 6)

    def test_missing_sticker_falls_back_to_text(self):
        with patch("src.ui.stickers.resource_path", return_value=Path("missing-vivi-sticker.png")):
            self.client.final_reply = '{"say":"再来","action":"smile","sticker":"laugh"}'
            self.bar.input.setPlainText("发张表情")
            self._send([])
            self.assertIsNone(self.maid.dialogue_system.current_bubble.sticker)
            self.assertIn("再来", self.bar.transcript.text())
            self.assertNotIn("<img ", self.bar.transcript.text())


if __name__ == "__main__":
    unittest.main()
