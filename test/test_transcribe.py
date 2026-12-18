"""无谱入口使用独立的临时工程，不能读入现成简谱来辅助推理。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from audio.transcribe import Song, label, melody_path
from core import project, workflow
from web.studio import Studio


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root / "original.flac"
        shutil.copy(ROOT / "demo/sarabande/original.flac", self.original)
        self.studio = Studio(str(self.root))
        self.token = None

    def call(self, action, **more):
        result = self.studio.transcribe(dict(project_id=self.studio.session, token=self.token,
                                             action=action, **more))
        if action == "open":
            self.token = result["token"]
        return result

    def test_unscored_audio_to_two_phrases(self):
        info = self.call("open")
        self.assertTrue(info["single"])
        self.assertTrue(self.call("audio").startswith(b"RIFF"))
        self.assertFalse(self.studio.fields["score"])
        rows = []
        for start, end in [(.35, 5.06), (5.06, info["duration"])]:
            notes = self.call("recognize", start=start, end=end, low=45, high=90, cancel=False)["notes"]
            rows.append(dict(start=start, end=end, notes=notes))
        pitches = [n["pitch"] for p in rows for n in p["notes"]]
        self.assertEqual(pitches, [69, 71, 72, 76, 68, 69, 65, 64, 66, 68, 69, 71, 74, 77, 76, 74, 71, 72, 69, 71])
        self.call("save", phrases=rows, revision=0)
        self.assertFalse((self.root / "notes.json").exists())
        self.studio = Studio(str(self.root))
        self.assertEqual(self.call("open")["draft"]["phrases"], rows)
        self.call("create", revision=1, bpm=80)
        data = project.read_project(self.root / "notes.json")
        self.assertEqual(list(project.notes_by_phrase(data["notes"])), [1, 2])
        self.assertFalse(data["calibrated"])
        self.assertEqual(data["beat_seconds"], .75)
        self.assertTrue((self.root / "melody.mid").is_file())
        with self.assertRaisesRegex(ValueError, "已有"):
            self.call("create", revision=1)
        self.call("create", revision=1, replace=True, snap=False)
        self.assertTrue(list((self.root / "backups").glob("*/melody.mid")))
        data.update(calibrated=True, calibrated_phrases=[1, 2])
        workflow.write_project(self.root / "notes.json", data)
        with self.assertRaisesRegex(ValueError, "已校准"):
            self.call("create", revision=1, replace=True)

    def test_draft_guard_and_bounds(self):
        self.call("open")
        p = dict(start=1., end=3., notes=[])
        with self.assertRaisesRegex(ValueError, "重叠"):
            self.call("save", phrases=[p, p], revision=0)
        self.call("save", phrases=[p], revision=0)
        with self.assertRaisesRegex(ValueError, "其他窗口"):
            self.call("save", phrases=[], revision=0)
        with self.assertRaisesRegex(ValueError, "没有旋律"):
            self.call("create", revision=1)

    def test_offset_preserves_original_times(self):
        rng = np.random.default_rng(0)
        backing = self.root / "backing.wav"
        samples = rng.normal(0, .1, 16000*4)
        sf.write(self.original, samples, 16000)
        sf.write(backing, np.pad(samples, (3200, 0)), 16000)
        song = Song(self.original, backing)
        item = dict(start=.6, end=1.1, pitch=59)
        data = song.project([dict(notes=[item])], snap=False)
        self.assertEqual(data["common_offset_seconds"], .2)
        self.assertEqual(data["notes"][0]["start"], .8)
        self.assertEqual(item["start"], .6)
        self.assertEqual(data["notes"][0]["label"], "(7)")
        self.assertEqual(label(78), "[#4]")

    def test_repeated_attack_and_silence(self):
        frames = np.zeros((120, 88))
        onset = frames.copy()
        frames[10:90, 39] = .85
        onset[50, 39] = .9
        result = list(melody_path(frames, onset, 45, 90))
        self.assertEqual([n[2] for n in result], [60, 60])
        self.assertEqual(result[1][0], 50)
        self.assertLess(result[-1][1], 100)
