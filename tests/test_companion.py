import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from src.config.loader import load_agent_prompt, load_ai_config
from src.domain.companion import (
    CompanionContext,
    ConversationMemory,
    build_system_prompt,
    describe_context,
    in_quiet_hours,
    parse_reply,
    wrap_user_message,
)
from src.services.llm_client import LLMClient, LLMError
from src.ui import companion as companion_module
from src.ui.companion import CompanionManager

APP = QApplication.instance() or QApplication([])


class ReplyParsingTests(unittest.TestCase):
    def test_json_reply_with_allowed_action(self):
        reply = parse_reply('{"say": "早上好，主人", "action": "talk"}')
        self.assertEqual((reply.say, reply.action), ("早上好，主人", "talk"))

    def test_code_fence_and_surrounding_text_are_tolerated(self):
        reply = parse_reply('好的\n```json\n{"say": "去喝水", "action": "sweat"}\n```')
        self.assertEqual((reply.say, reply.action), ("去喝水", "sweat"))

    def test_unknown_action_is_dropped(self):
        self.assertIsNone(parse_reply('{"say": "嗨", "action": "rm -rf"}').action)

    def test_plain_text_falls_back_to_speech_without_action(self):
        reply = parse_reply("今天也要加油哦")
        self.assertEqual((reply.say, reply.action), ("今天也要加油哦", None))

    def test_long_speech_is_truncated(self):
        reply = parse_reply(json.dumps({"say": "啊" * 500, "action": "idle"}))
        self.assertLessEqual(len(reply.say), 120)
        self.assertTrue(reply.say.endswith("…"))

    def test_action_parenthetical_is_stripped_and_recovered(self):
        reply = parse_reply('{"say": "看在你诚心求的份上！（动作：special）", "action": "special"}')
        self.assertEqual((reply.say, reply.action), ("看在你诚心求的份上！", "special"))
        plain = parse_reply("本小姐能帮你查资料。（动作: special）")
        self.assertEqual((plain.say, plain.action), ("本小姐能帮你查资料。", "special"))
        english = parse_reply("好的，马上办。(action: talk)")
        self.assertEqual((english.say, english.action), ("好的，马上办。", "talk"))


class ContextTests(unittest.TestCase):
    def test_context_mentions_time_todos_and_overdue(self):
        context = CompanionContext(
            now=datetime(2026, 12, 8, 14, 30), todos_today=("15:00 交作业",), overdue=("09:00 晨会",), idle_minutes=12)
        text = describe_context(context)
        self.assertIn("2026-12-08 星期二 14:30", text)
        self.assertIn("15:00 交作业", text)
        self.assertIn("09:00 晨会", text)
        self.assertIn("12 分钟", text)

    def test_unshared_todos_are_not_mentioned(self):
        text = describe_context(CompanionContext(now=datetime(2026, 1, 1, 9, 0), todos_shared=False))
        self.assertNotIn("待办", text)

    def test_user_text_is_wrapped_and_bounded(self):
        content = wrap_user_message(CompanionContext(now=datetime(2026, 1, 1, 9, 0)), "你" * 2000)
        self.assertIn("[主人说]", content)
        self.assertLess(len(content), 800)

    def test_system_prompt_combines_agent_persona_and_protocol(self):
        prompt = build_system_prompt("# 角色\n傲娇的桌宠", "叫我队长", {"idle": "站着"})
        self.assertIn("傲娇的桌宠", prompt)
        self.assertIn("叫我队长", prompt)
        self.assertIn("idle：站着", prompt)
        self.assertNotIn("special", prompt)
        # 输出协议总在最后，用户改人设不会把它覆盖掉
        self.assertLess(prompt.index("叫我队长"), prompt.index('{"say"'))

    def test_missing_agent_file_falls_back_to_builtin_persona(self):
        self.assertIn("维维美", build_system_prompt("", "", {"idle": "站着"}))

    def test_project_agent_file_is_loaded(self):
        text = load_agent_prompt()
        self.assertIn("本小姐", text)
        self.assertNotIn('{"say"', text)  # 协议不该写在可编辑的人设里

    def test_action_only_reply_is_accepted(self):
        reply = parse_reply('{"say": "", "action": "walk"}')
        self.assertEqual((reply.say, reply.action), ("", "walk"))
        self.assertEqual(parse_reply('{"say": "", "action": "fly"}').say, '{"say": "", "action": "fly"}')

    def test_stickers_are_optional_and_allowlisted(self):
        for invalid in (None, "none", "../x.png", "https://example.org/image.png", [], {}):
            raw = json.dumps({"say": "好", "action": "smile", "sticker": invalid})
            self.assertIsNone(parse_reply(raw).sticker)
        self.assertEqual(parse_reply('{"say":"哈！","action":"cheer"}').sticker, "laugh")
        self.assertEqual(parse_reply('{"say":"哈！","action":"cheer","sticker":"proud"}').sticker, "proud")
        self.assertIsNone(parse_reply('{"say":"","action":"cheer","sticker":"proud"}').sticker)
        self.assertIsNone(parse_reply(json.dumps({"say": "长" * 80, "action": "cheer"})).sticker)
        self.assertIsNone(parse_reply('{"say":"好","action":[]}').action)

    def test_proactive_prompt_reports_speech_cooldown(self):
        now = datetime(2026, 1, 1, 9, 0)
        self.assertIn("say 必须留空", wrap_user_message(CompanionContext(now=now, speech_on_cooldown=True), None))
        self.assertIn("50 分钟前", wrap_user_message(CompanionContext(now=now, minutes_since_spoke=50), None))
        self.assertNotIn("分钟前", wrap_user_message(CompanionContext(now=now, minutes_since_spoke=50), "你好"))

    def test_quiet_hours_cross_midnight(self):
        self.assertTrue(in_quiet_hours(datetime(2026, 1, 1, 23, 45), "23:30-08:00"))
        self.assertTrue(in_quiet_hours(datetime(2026, 1, 1, 7, 59), "23:30-08:00"))
        self.assertFalse(in_quiet_hours(datetime(2026, 1, 1, 12, 0), "23:30-08:00"))
        self.assertFalse(in_quiet_hours(datetime(2026, 1, 1, 12, 0), ""))

    def test_memory_keeps_recent_alternating_turns(self):
        memory = ConversationMemory(max_turns=2)
        for index in range(5):
            memory.record(f"u{index}", f"a{index}")
        messages = memory.messages_with("now")
        self.assertEqual([m["content"] for m in messages], ["u3", "a3", "u4", "a4", "now"])
        self.assertEqual(messages[0]["role"], "user")


class AIConfigTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private.yaml"
            path.write_text(text, encoding="utf-8")
            return load_ai_config(path)

    def test_defaults_point_to_deepseek(self):
        config = self.load("other: 1\n")
        self.assertTrue(config["stickers"])
        self.assertFalse(self.load("ai:\n  stickers: false\n")["stickers"])
        self.assertTrue(config["enabled"])
        self.assertEqual(config["base_url"], "https://api.deepseek.com/anthropic")
        self.assertEqual(config["model"], "deepseek-v4-flash")

    def test_switch_provider_by_address_and_model(self):
        config = self.load("ai:\n  base_url: https://example.com/anthropic/\n  model: other-model\n")
        self.assertEqual(config["base_url"], "https://example.com/anthropic")
        self.assertEqual(config["model"], "other-model")

    def test_trailing_v1_is_removed_because_sdk_appends_it(self):
        config = self.load("ai:\n  base_url: https://models.sjtu.edu.cn/api/v1/\n  model: deepseek-chat\n")
        self.assertEqual(config["base_url"], "https://models.sjtu.edu.cn/api")

    def test_insecure_remote_url_disables_ai(self):
        for url in ("http://example.com", "http://localhost.evil.com", "ftp://x"):
            with self.subTest(url=url):
                self.assertFalse(self.load(f"ai:\n  base_url: {url}\n")["enabled"])
        self.assertTrue(self.load("ai:\n  base_url: http://127.0.0.1:8080\n")["enabled"])

    def test_explicit_disable_and_bounds(self):
        config = self.load("ai:\n  enabled: false\n  max_tokens: 999999\n  quiet_hours: nonsense\n")
        self.assertFalse(config["enabled"])
        self.assertEqual(config["max_tokens"], 400)
        self.assertEqual(config["quiet_hours"], "")


class _FakeAnthropicHandler(BaseHTTPRequestHandler):
    status = 200
    reject_thinking = False
    reply_text = '{"say": "你好呀", "action": "talk"}'
    requests = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if self.reject_thinking and "thinking" in body:
            self.status_override = 400
            payload = {"type": "error", "error": {"type": "invalid_request_error", "message": "unknown field"}}
        elif self.status == 200:
            payload = {
                "id": "msg_test", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": self.reply_text}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        else:
            payload = {"type": "error", "error": {"type": "authentication_error", "message": "secret detail"}}
        data = json.dumps(payload).encode()
        self.send_response(getattr(self, "status_override", self.status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class LLMClientTests(unittest.TestCase):
    """用真实 SDK 打本机假服务，覆盖请求格式、地址拼接和错误归类。"""

    def setUp(self):
        _FakeAnthropicHandler.status = 200
        _FakeAnthropicHandler.reject_thinking = False
        _FakeAnthropicHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAnthropicHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/anthropic"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def client(self):
        return LLMClient("sk-test", base_url=self.base_url, model="deepseek-v4-flash", max_tokens=200, timeout=5)

    def test_round_trip_through_sdk(self):
        text = self.client().complete("system", [{"role": "user", "content": "hi"}])
        self.assertEqual(text, '{"say": "你好呀", "action": "talk"}')
        request = _FakeAnthropicHandler.requests[0]
        self.assertEqual(request["path"], "/anthropic/v1/messages")
        self.assertEqual(request["auth"], "Bearer sk-test")
        self.assertEqual(request["body"]["thinking"], {"type": "disabled"})
        self.assertEqual(request["body"]["system"], "system")
        self.assertEqual(request["body"]["max_tokens"], 200)

    def test_gateway_rejecting_thinking_is_retried_without_it(self):
        _FakeAnthropicHandler.reject_thinking = True
        client = self.client()
        for _ in range(2):
            self.assertIn("你好呀", client.complete("system", [{"role": "user", "content": "hi"}]))
        sent = [("thinking" in r["body"]) for r in _FakeAnthropicHandler.requests]
        self.assertEqual(sent, [True, False, False])  # 被拒一次后不再发送

    def test_auth_error_is_described_without_server_detail(self):
        _FakeAnthropicHandler.status = 401
        with self.assertRaises(LLMError) as caught:
            self.client().complete("system", [{"role": "user", "content": "hi"}])
        self.assertIn("密钥无效", str(caught.exception))
        self.assertNotIn("secret detail", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_connection_error_is_described(self):
        with socket.socket() as probe:  # 取一个当前没人监听的端口
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        client = LLMClient("sk-test", base_url=f"http://127.0.0.1:{port}", model="m", timeout=5)
        with self.assertRaises(LLMError) as caught:
            client.complete("system", [{"role": "user", "content": "hi"}])
        self.assertIn("连不上", str(caught.exception))


class _FakeDialogue:
    def __init__(self):
        self.messages = []
        self.current_bubble = None

    def show_message(self, title, content, duration_ms=0):
        self.messages.append((title, content))

    def say(self, content, duration_ms=0, sticker=None):
        self.messages.append(("维维美", content))


class _FakeMaid:
    def __init__(self):
        from PyQt6.QtCore import QObject

        self.qobject = QObject()
        self.dialogue_system = _FakeDialogue()
        self.current_action = "idle"
        self.played = []
        self.anim_cfg = {"actions": {}}

    def play_action(self, name, force_loop=None):
        self.played.append((name, force_loop))
        self.current_action = name
        return True


class _ScriptedClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, messages, *, cancelled=None):
        self.calls.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class CompanionManagerTests(unittest.TestCase):
    def make(self, replies, **config):
        maid = _FakeMaid()
        client = _ScriptedClient(replies)
        settings = dict(companion_module.DEFAULT_AI_CONFIG, share_todos=False, **config)
        folder = tempfile.mkdtemp()
        with patch.object(companion_module, "load_secret", return_value="sk-test"):
            manager = CompanionManager(
                maid.qobject, config=settings, client_factory=lambda *a, **k: client, data_dir=folder,
                clock=lambda: datetime(2026, 12, 8, 15, 0))
        manager.maid = maid  # QObject 父对象只用于生命周期；行为走假桌宠
        return manager, maid, client

    def wait_idle(self, manager):
        deadline = time.monotonic() + 3
        while manager.is_busy and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        self.assertFalse(manager.is_busy)

    def test_user_question_shows_reply_and_plays_action(self):
        manager, maid, client = self.make(['{"say": "交给本小姐", "action": "special"}'])
        self.assertTrue(manager.available)
        self.assertTrue(manager.ask("帮我加油"))
        self.assertEqual(maid.played[0], ("think", True))
        self.wait_idle(manager)
        self.assertEqual(maid.dialogue_system.messages[-1], ("维维美", "交给本小姐"))
        self.assertEqual(maid.played[-1], ("special", False))
        self.assertIn("[主人说]\n帮我加油", client.calls[0][-1]["content"])
        self.assertEqual(len(manager.memory), 1)

    def test_stickers_disabled_or_proactive_keeps_text_and_action(self):
        for enabled, user in [(False, True), (True, False)]:
            manager, _, _ = self.make([], stickers=enabled)
            replies = []
            manager.reply_presented.connect(lambda reply, _, results=replies: results.append(reply))
            manager._present(parse_reply('{"say":"好","action":"smile","sticker":"smug"}'), user)
            self.assertEqual(replies[0].say, "好")
            self.assertEqual(replies[0].action, "smile")
            self.assertIsNone(replies[0].sticker)
            self.assertNotIn('"sticker"', manager.proactive_system_prompt)
            self.assertEqual('"sticker"' in manager.system_prompt, enabled)
            manager.stop()

    def test_failure_is_reported_for_user_but_silent_when_proactive(self):
        manager, maid, _ = self.make([LLMError("请求超时"), LLMError("请求超时")])
        manager.ask("在吗")
        self.wait_idle(manager)
        self.assertIn("请求超时", maid.dialogue_system.messages[-1][1])
        self.assertEqual(maid.current_action, "idle")
        count = len(maid.dialogue_system.messages)
        manager.speak_proactively()
        self.wait_idle(manager)
        self.assertEqual(len(maid.dialogue_system.messages), count)
        self.assertEqual(len(manager.memory), 0)

    def test_proactive_speech_has_cooldown_but_user_replies_do_not(self):
        line = '{"say": "喂，在干嘛", "action": "talk"}'
        manager, maid, _ = self.make([line, line, line, line], speak_cooldown_minutes=45)
        manager.speak_proactively()
        self.wait_idle(manager)
        self.assertEqual(maid.dialogue_system.messages[-1][1], "喂，在干嘛")
        count = len(maid.dialogue_system.messages)
        maid.current_action = "idle"
        manager.speak_proactively()  # 冷却期内：只做动作
        self.wait_idle(manager)
        self.assertEqual(len(maid.dialogue_system.messages), count)
        self.assertEqual(maid.played[-1], ("talk", False))
        manager.ask("你好")  # 回答主人不受冷却限制
        self.wait_idle(manager)
        self.assertEqual(len(maid.dialogue_system.messages), count + 1)

    def test_walk_uses_the_pets_wander_routine(self):
        manager, maid, _ = self.make(['{"say": "", "action": "walk"}'])
        walked = []
        maid._enter_wander_stage = lambda: walked.append(True)
        manager.speak_proactively()
        self.wait_idle(manager)
        self.assertEqual(walked, [True])
        self.assertEqual(maid.dialogue_system.messages, [])

    def test_go_actions_walk_to_a_real_target(self):
        from PyQt6.QtCore import QRect

        class _Screen:
            def availableGeometry(self):
                return QRect(0, 0, 1920, 1040)

        targets = []
        manager, maid, client = self.make(['{"say": "哼，去就去", "action": "go_left"}',
                                      '{"say": "", "action": "go_center"}'])
        maid.x = lambda: 1500
        maid.width = lambda: 200
        maid.screen = lambda: _Screen()
        maid.walk_to = lambda x: targets.append(x) or True
        manager.ask("去旁边")
        self.wait_idle(manager)
        self.assertEqual(targets, [1500 - 672])  # 屏幕宽度的 35%
        self.assertIn("屏幕最右边", client.calls[0][-1]["content"])
        manager.speak_proactively()
        self.wait_idle(manager)
        self.assertEqual(targets[-1], _Screen().availableGeometry().center().x() - 100)

    def test_chat_mode_pauses_autonomous_ticks(self):
        manager, _, client = self.make(['{"say": "", "action": "sit"}'])
        manager._next_proactive_at = 0
        manager.set_chat_mode(True)
        manager._on_tick()
        self.assertEqual(client.calls, [])

    def test_proactive_tick_respects_quiet_hours_and_busy_pet(self):
        manager, maid, client = self.make(['{"say": "休息一下吧", "action": "sit"}'], quiet_hours="14:00-16:00")
        manager._next_proactive_at = 0
        manager._on_tick()
        self.assertEqual(client.calls, [])  # 安静时段
        manager.config["quiet_hours"] = ""
        maid.current_action = "move"
        manager._on_tick()
        self.assertEqual(client.calls, [])  # 正在走动
        maid.current_action = "idle"
        manager._on_tick()
        self.wait_idle(manager)
        self.assertEqual(maid.played[-1], ("sit", True))
        self.assertIsNotNone(manager._next_proactive_at)

    def test_missing_key_keeps_companion_unavailable(self):
        maid = _FakeMaid()
        with patch.object(companion_module, "load_secret", return_value=None):
            manager = CompanionManager(maid.qobject, config=dict(companion_module.DEFAULT_AI_CONFIG),
                                       data_dir=tempfile.mkdtemp())
        self.assertFalse(manager.available)
        self.assertFalse(manager.ask("hi"))
        self.assertEqual(manager.status, "未设置密钥")


if __name__ == "__main__":
    unittest.main()


class WalkToTests(unittest.TestCase):
    """用真实桌宠窗口验证 walk_to：走到目标后站定，而不是在原地来回走。"""

    def test_maid_walks_all_the_way_and_stops(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from src.ui.maid_window import MaidWindow

        app = QApplication.instance() or QApplication([])
        with patch("src.ui.todo_reminder.load_todo_items_by_date", return_value={}), \
             patch("src.ui.todo_panel.load_todo_items_by_date", return_value={}), \
             patch("src.ui.todo_reminder.QTimer.singleShot"):
            maid = MaidWindow()
        self.addCleanup(maid.deleteLater)
        area = maid.screen().availableGeometry()
        maid.move(area.right() - maid.width() - 10, maid.y())
        target = area.left() + 40
        self.assertTrue(maid.walk_to(target))
        self.assertEqual(maid.current_action, "move")
        for _ in range(2000):
            if maid._walk_goal_x is None:
                break
            maid._on_wander_tick()
        app.processEvents()
        # 换成 idle 帧时窗口按脚底居中微调几像素
        self.assertLessEqual(abs(maid.x() - target), 10)
        self.assertEqual(maid.current_action, "idle")
        self.assertFalse(maid.wander_timer.isActive())
        self.assertFalse(maid.walk_to(target))  # 已经在目标处
        maid.inactivity_timer.stop()
