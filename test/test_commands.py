import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core import commands


class CommandsTest(unittest.TestCase):
    def test_auto_minimal(self):
        argv = commands.auto_argv(["py"], "song", "out")
        self.assertEqual(argv[:5], ["py", "auto", "song", "--out", "out"])
        self.assertNotIn("--style", argv)      # 未指定 -> 交给 render.json / 默认值
        self.assertNotIn("--badge", argv)
        self.assertNotIn("--fps", argv)

    def test_auto_full(self):
        argv = commands.auto_argv(
            ["py"], "song", "out", score="s.txt", original="o.mp3", backing="b.mp3",
            background="bg.mp4", background_video=True, title="歌", font_size="72",
            fps="60", size="3840x2160", fit="模糊铺底", badge=True,
            export="jianpu,alpha", record="r.mp3", no_video=True)
        text = " ".join(argv)
        for token in ("--score s.txt", "--original o.mp3", "--backing b.mp3",
                      "--background-video bg.mp4", "--title 歌", "--font-size 72",
                      "--fps 60", "--size 3840x2160", "--fit 模糊铺底", "--badge",
                      "--export jianpu,alpha", "--record r.mp3", "--no-video"):
            self.assertIn(token, text)

    def test_auto_skips_empty(self):
        argv = commands.auto_argv(["py"], "song", "out", score="", title=None)
        self.assertNotIn("--score", argv)
        self.assertNotIn("--title", argv)

    def test_render_and_jianpu(self):
        self.assertEqual(commands.render_argv(["py"], "n.json", mode="alpha_png"),
                         ["py", "render", "n.json", "--alpha-png"])
        self.assertEqual(commands.jianpu_argv(["py"], "out", pdf=True),
                         ["py", "jianpu", "out", "--pdf"])

    def test_preview(self):
        argv = commands.preview_argv(["py"], "n.json", badge=True, background="bg.png")
        self.assertIn("--badge", argv)
        self.assertIn("--background bg.png", " ".join(argv))

    def test_explicit_false_badge_overrides_saved_setting(self):
        argv = commands.auto_argv(["py"], "song", "out", badge=False)
        self.assertIn("--no-badge", argv)


if __name__ == "__main__":
    unittest.main()
