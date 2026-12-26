import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from src.config.base import clear_bundled_config_cache, preload_bundled_configs
from src.config.loader import load_agent_prompt, load_ai_config
from src.config.menu_loader import load_menu_config

from src.config import (
    ConfigError,
    load_animation_config,
    load_dialog_theme,
    load_todo_reminder_config,
)


class ConfigLoaderTests(unittest.TestCase):
    def _write(self, directory: str, name: str, content: str) -> Path:
        path = Path(directory, name)
        path.write_text(content, encoding="utf-8")
        return path

    def test_utf8_bom_does_not_hide_first_key(self):
        # 记事本／PowerShell 5.1 保存的文件带 BOM，第一个段落不能因此被忽略。
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "private.yaml")
            path.write_text("ai:\n  model: bom-model\n", encoding="utf-8-sig")
            self.assertEqual(load_ai_config(path)["model"], "bom-model")

    def test_unsafe_yaml_constructor_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "theme.yaml",
                "!!python/object/apply:os.system ['echo unsafe']",
            )
            with self.assertRaises(ConfigError):
                load_dialog_theme(path)

    def test_yaml_aliases_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "theme.yaml",
                "theme: &base\n  menu_style: circular\ncopy: *base\n",
            )
            with self.assertRaises(ConfigError):
                load_dialog_theme(path)

    def test_duplicate_yaml_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "theme.yaml",
                "menu_style: list\nmenu_style: circular\n",
            )
            with self.assertRaisesRegex(ConfigError, "键名重复"):
                load_dialog_theme(path)

    def test_non_finite_yaml_numbers_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "todo.yaml",
                "desktop_guard_hours: 1.0e999\n",
            )
            with self.assertRaisesRegex(ConfigError, "有限值"):
                load_todo_reminder_config(path)

    def test_excessive_yaml_nesting_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            lines = [f"{'  ' * depth}level_{depth}:" for depth in range(35)]
            lines.append(f"{'  ' * 35}value: true")
            path = self._write(directory, "deep.yaml", "\n".join(lines))
            with self.assertRaisesRegex(ConfigError, "嵌套过深"):
                load_dialog_theme(path)

    def test_oversized_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory, "large.yaml", "key: " + "x" * (256 * 1024))
            with self.assertRaisesRegex(ConfigError, "配置文件过大"):
                load_dialog_theme(path)

    def test_animation_paths_are_confined_to_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "animations.yaml",
                """
base_dir: ../../private
fall_mode: direct
idle_mode: lazy
actions:
  idle: relax.gif
  unsafe: ../secret.gif
loops:
  idle: true
""",
            )
            config = load_animation_config(path)
            self.assertEqual(config["base_dir"], "resource/wisdel/皮肤素材/可用素材")
            self.assertEqual(config["fall_mode"], "direct")
            self.assertEqual(config["idle_mode"], "lazy")
            self.assertEqual(config["actions"], {"idle": "relax.gif"})
            self.assertTrue(config["loops"]["idle"])

    def test_theme_values_are_normalized(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "theme.yaml",
                "outline_button_text: true\nmenu_style: circular\nnested:\n  ignored: true\n",
            )
            self.assertEqual(
                load_dialog_theme(path),
                {"outline_button_text": "true", "menu_style": "circular"},
            )

    def test_todo_reminder_values_are_bounded_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "todo.yaml",
                "desktop_guard_hours: 3.5\npopup_reminder_hours: -1\nsnooze_minutes: 45\n",
            )
            self.assertEqual(
                load_todo_reminder_config(path),
                {
                    "desktop_guard_hours": 3.5,
                    "popup_reminder_hours": 1.0,
                    "snooze_minutes": 45,
                },
            )

    def test_programmatic_nan_reminder_value_uses_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "todo.yaml",
                "desktop_guard_hours: 2\npopup_reminder_hours: 1\nsnooze_minutes: 30\n",
            )
            with patch(
                "src.config.loader.load_yaml_mapping",
                return_value={"desktop_guard_hours": float("nan")},
            ):
                config = load_todo_reminder_config(path)
            self.assertEqual(config["desktop_guard_hours"], 2.0)

    def test_bundled_configs_survive_meipass_temp_cleanup(self):
        with tempfile.TemporaryDirectory() as bundle_dir, tempfile.TemporaryDirectory() as exe_dir:
            cfg_dir = Path(bundle_dir, "config")
            cfg_dir.mkdir()
            (cfg_dir / "menu.yaml").write_text(
                "menus:\n  APP:\n    记事本:\n      launch:\n        - notepad.exe\n  TOOL: {}\n",
                encoding="utf-8",
            )
            (cfg_dir / "dialog_style.yaml").write_text("menu_style: list\n", encoding="utf-8")
            (cfg_dir / "agent.md").write_text("内置维维美设定", encoding="utf-8")

            private_file = Path(exe_dir, "private.yaml")
            private_file.write_text("ai:\n  model: first-model\n", encoding="utf-8")

            clear_bundled_config_cache()
            self.addCleanup(clear_bundled_config_cache)
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", bundle_dir, create=True), \
                 patch.object(sys, "executable", str(Path(exe_dir, "DigitMaid.exe"))):
                preload_bundled_configs()
                # 模拟系统清理 %TEMP%\_MEIxxxxxx 目录
                shutil.rmtree(cfg_dir)

                menu = load_menu_config()
                self.assertEqual(menu.launch_paths(), {"记事本": ["notepad.exe"]})
                self.assertEqual(load_dialog_theme()["menu_style"], "list")
                self.assertEqual(load_agent_prompt(), "内置维维美设定")

                # exe 旁的 private.yaml 不缓存，修改后可立即读到新值
                self.assertEqual(load_ai_config()["model"], "first-model")
                private_file.write_text("ai:\n  model: updated-model\n", encoding="utf-8")
                self.assertEqual(load_ai_config()["model"], "updated-model")


if __name__ == "__main__":
    unittest.main()
