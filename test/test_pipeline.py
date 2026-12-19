import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from audio.evaluate_timing import f1, midi_notes
from core.project import FORMAT_VERSION

SONG = ROOT / "demo" / "sarabande"
REFERENCE_RATE = 44100  # MusicNet 标注坐标对应原始 WAV 采样率。


class PipelineSmokeTest(unittest.TestCase):
    def test_sarabande_midi_and_exports(self):
        with (SONG / "reference.csv").open(encoding="ascii", newline="") as stream:
            reference = [(int(row["note"]), int(row["start_time"]) / REFERENCE_RATE,
                          int(row["end_time"]) / REFERENCE_RATE) for row in csv.DictReader(stream)]
        with tempfile.TemporaryDirectory(prefix="harmonica_sarabande_") as directory:
            out = Path(directory)
            result = subprocess.run(
                [sys.executable, str(ROOT / "src" / "harmonica.py"), "auto", str(SONG),
                 "--out", str(out), "--no-video", "--export", "jianpu,alpha", "--fps", "10",
                 "--style", "大字", "--badge"],
                capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            predicted = midi_notes((out / "melody.mid").read_bytes())
            self.assertEqual([note[0] for note in predicted], [note[0] for note in reference])
            self.assertGreaterEqual(f1(predicted, reference, tolerance=.05), .90)
            self.assertGreaterEqual(f1(predicted, reference, check_end=True, tolerance=.10), .85)

            self.assertEqual(json.loads((out / "notes.json").read_text(encoding="utf-8"))["format_version"], FORMAT_VERSION)
            self.assertTrue((out / "run.log").is_file())
            self.assertTrue(list(out.glob("* 简谱.pdf")))
            self.assertTrue(list(out.glob("* 简谱_*.png")))
            frames = list((out / "sarabande PNG序列").glob("*.png"))
            self.assertGreaterEqual(len(frames), 90)

            # --style / --badge 真正生效，并保存在 render.json（不再写进 notes.json）。
            notes = json.loads((out / "notes.json").read_text(encoding="utf-8"))
            self.assertNotIn("layout", notes)
            saved = json.loads((out / "render.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["layout"]["font_size"], 72)
            self.assertEqual(saved["layout"]["row_gap"], 122)   # --style 大字 的行距
            self.assertTrue(saved["badge"])
            ass_text = (out / "score.ass").read_text(encoding="utf-8-sig")
            self.assertIn(r"\fs72", ass_text)
            self.assertIn("♩=", ass_text)      # --badge 也真正写进了字幕

            # 只改渲染参数：沿用已保存的时间，不重新分析（签名不含 layout/badge）。
            again = subprocess.run(
                [sys.executable, str(ROOT / "src" / "harmonica.py"), "auto", str(SONG),
                 "--out", str(out), "--no-video", "--fps", "10", "--style", "紧凑"],
                capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertIn("Using saved timing", again.stdout)
            changed = json.loads((out / "render.json").read_text(encoding="utf-8"))
            self.assertEqual(changed["layout"]["font_size"], 52)
            self.assertTrue(changed["badge"])  # 本次没给 --badge/--no-badge：沿用已保存值


if __name__ == "__main__":
    unittest.main()
