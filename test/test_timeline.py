import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core.timeline import Timeline


class TimelineTests(unittest.TestCase):
    def test_sample_roundtrip(self):
        clock = Timeline(rate=48000)
        self.assertEqual(clock.sample(1.0), 48000)
        self.assertEqual(clock.seconds(48000), 1.0)
        self.assertEqual(clock.origin, 0)

    def test_intro_applies_only_to_output(self):
        clock = Timeline(rate=48000, intro=1.25)
        self.assertEqual(clock.origin, 60000)
        self.assertEqual(clock.seconds(60000), 0.0)
        self.assertEqual(clock.seconds(84000), 0.5)

    def test_units_share_origin(self):
        clock = Timeline(rate=48000, fps=30, intro=0.5)
        self.assertEqual(clock.frames(1.0), 45)
        self.assertEqual(clock.subtitle(0.0), 50)
        self.assertEqual(clock.subtitle(1.0), 150)
        self.assertEqual(clock.video_sample(15), 24000)

    def test_frames_round_up(self):
        clock = Timeline(rate=48000, fps=30)
        self.assertEqual(clock.frames(0.0), 0)
        self.assertEqual(clock.frames(0.001), 1)

    def test_rejects_invalid_settings(self):
        for kwargs in (dict(rate=0), dict(fps=0), dict(intro=-0.1)):
            with self.assertRaises(ValueError):
                Timeline(**kwargs)


if __name__ == "__main__":
    unittest.main()
