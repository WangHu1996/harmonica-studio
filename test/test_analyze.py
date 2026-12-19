import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from audio import auto_align, pitch_only

try:
    from audio import _harmonica_native as native
except ImportError:  # 没有扩展时整组跳过
    native = None


@unittest.skipUnless(native is not None, "需要 C++ 分析扩展")
class AnalyzeParityTests(unittest.TestCase):
    """C++ 分析与 NumPy 回退实现的结果对照。"""

    def test_salience_matches_numpy(self):
        rng = np.random.default_rng(7)
        rate, seconds = 16000, 2
        n = rate * seconds
        x = (rng.standard_normal(n) * .05 + .3 * np.sin(2 * np.pi * 440 * np.arange(n) / rate)).astype("float32")
        y = (rng.standard_normal(n) * .05 + .2 * np.sin(2 * np.pi * 440 * np.arange(n) / rate + .3)).astype("float32")
        for offset in (None, 0, 37, -21):
            expected = pitch_only._salience_numpy(x, y, offset)
            actual = pitch_only.salience(x, y, offset)
            self.assertEqual([a.shape for a in expected], [b.shape for b in actual])
            for a, b in zip(expected, actual):
                np.testing.assert_allclose(b, a, atol=1e-9, rtol=0)

    def test_note_times_matches_numpy(self):
        rng = np.random.default_rng(11)
        frames, pitches, count = 600, 59, 10
        rel = np.clip(rng.random((frames, pitches)) * .8, 0, 1)
        loud = np.clip(rng.random(frames), 0, 1)
        attack = rng.random(frames + 1)
        keys = [int(v) for v in rng.integers(10, 45, count)]
        earliest = .5
        fixed = {3: 100, 7: 250}
        expected = pitch_only._note_times_numpy(rel, loud, attack, keys, fixed, earliest, frames)
        columns = np.array([fixed.get(i + 1, -1) for i in range(count)], dtype=np.int64)
        rows = native.note_times(np.ascontiguousarray(rel), np.ascontiguousarray(loud),
                                 np.ascontiguousarray(attack), np.asarray(keys, dtype=np.int64),
                                 earliest, columns)
        actual = [(float(r[0]), float(r[1]), round(float(r[2]), 3)) for r in rows]
        self.assertEqual(len(expected), len(actual))
        for a, b in zip(expected, actual):
            self.assertAlmostEqual(a[0], b[0], places=9)
            self.assertAlmostEqual(a[1], b[1], places=9)
            self.assertAlmostEqual(a[2], b[2], places=9)

    def test_note_times_fallback_path(self):
        # 走 Python 回退分支（模拟没有扩展的环境），结果应与原生一致。
        saved = pitch_only._native_note_times
        pitch_only._native_note_times = None
        try:
            rng = np.random.default_rng(5)
            frames, pitches, count = 400, 59, 6
            rel = np.clip(rng.random((frames, pitches)) * .8, 0, 1)
            loud = np.clip(rng.random(frames), 0, 1)
            attack = rng.random(frames + 1)
            keys = [int(v) for v in rng.integers(10, 45, count)]
            notes = [dict(pitch=k + pitch_only.BASE) for k in keys]
            features = rel.copy()
            got = pitch_only.note_times(notes, features, loud, np.zeros(frames), earliest=0)
            self.assertEqual(len(got), count)
        finally:
            pitch_only._native_note_times = saved

    def test_path_matches_numpy(self):
        rng = np.random.default_rng(3)
        frames, pitches, ticks_n, count = 800, 97, 120, 6
        emission = rng.random((frames, pitches)) * 2
        holds = np.vstack([np.zeros(pitches), np.cumsum(rng.random((frames, pitches)) * .1, axis=0)])
        ticks = np.unique(np.r_[0, np.sort(rng.choice(frames - 8, ticks_n - 1, replace=False))]).astype(np.int64)
        keys = rng.integers(5, 60, count).astype(np.int64)
        shifts = np.array([-2, 0, 3], dtype=np.int64)
        expected = auto_align._path_numpy(emission, holds, ticks, keys, shifts)
        actual = auto_align._path(emission, holds, ticks, keys, shifts)
        np.testing.assert_allclose(actual, expected, atol=1e-9, rtol=0)
        single = np.array([0], dtype=np.int64)
        expected_path = auto_align._path_numpy(emission, holds, ticks, keys, single, trace=True)
        actual_path = auto_align._path(emission, holds, ticks, keys, single, trace=True)
        np.testing.assert_array_equal(actual_path, expected_path)


if __name__ == "__main__":
    unittest.main()
