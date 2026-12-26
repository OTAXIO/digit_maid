import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.config.loader import load_animation_config  # noqa: E402
from src.core.paths import resource_path  # noqa: E402
from src.ui.sprite_player import SpriteLibrary, SpritePlayer  # noqa: E402

HD_DIR = resource_path("wisdel", "hd")
GIF_DIR = resource_path("wisdel", "皮肤素材", "可用素材")


class SpriteLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.library = SpriteLibrary(HD_DIR, GIF_DIR)

    def test_every_configured_action_has_an_asset(self):
        config = load_animation_config()
        for action, names in config["actions"].items():
            for name in [item.strip() for item in names.split(",")]:
                self.assertTrue(self.library.available(name), f"{action}: {name}")

    def test_sheet_frames_stay_inside_canvas_and_rest_on_ground(self):
        clip = self.library.clip("idle")
        self.assertIsNotNone(clip)
        self.assertGreater(len(clip.frames), 10)
        lowest = 0
        for frame in clip.frames:
            self.assertGreaterEqual(frame.x, 0)
            self.assertLessEqual(frame.x + frame.image.width(), clip.canvas.width())
            self.assertLessEqual(frame.y + frame.image.height(), clip.canvas.height())
            lowest = max(lowest, frame.y + frame.image.height())
        self.assertEqual(clip.anchor.y(), lowest)

    def test_gif_fallback_estimates_anchor_inside_canvas(self):
        clip = self.library.clip("hide.gif")
        self.assertIsNotNone(clip)
        self.assertTrue(0 <= clip.anchor.x() <= clip.canvas.width())
        self.assertTrue(0 < clip.anchor.y() <= clip.canvas.height())

    def test_cache_is_bounded(self):
        library = SpriteLibrary(HD_DIR, GIF_DIR, cache_limit=2)
        for name in ("idle", "move", "sit"):
            library.clip(name)
        self.assertEqual(len(library._cache), 2)
        self.assertNotIn("idle", library._cache)

    def test_missing_manifest_means_no_sheet_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            library = SpriteLibrary(Path(folder), None)
            self.assertFalse(library.available("idle"))
            self.assertIsNone(library.clip("idle"))


class SpritePlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.clip = SpriteLibrary(HD_DIR, None).clip("sweat")

    def test_looping_player_wraps_around(self):
        player = SpritePlayer(self.clip, loop=True)
        player.start()
        for _ in range(player.frameCount()):
            player._advance()
        self.assertEqual(player.currentFrameNumber(), 0)
        self.assertTrue(player.is_running())
        player.stop()

    def test_single_shot_player_finishes_once(self):
        player = SpritePlayer(self.clip, loop=False)
        finished = []
        player.finished.connect(lambda: finished.append(True))
        player.start()
        for _ in range(player.frameCount() + 3):
            player._advance()
        self.assertEqual(finished, [True])
        self.assertFalse(player.is_running())

    def test_invalid_player_does_not_start(self):
        player = SpritePlayer(None)
        self.assertFalse(player.isValid())
        player.start()
        self.assertFalse(player.is_running())
        self.assertIsNone(player.current_frame())


if __name__ == "__main__":
    unittest.main()
