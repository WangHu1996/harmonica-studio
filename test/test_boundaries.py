"""跨模块契约。所有工程读写都使用临时目录。"""
import io
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from audio import meter, pcm
from core import project, store


class BoundaryTests(unittest.TestCase):
    def test_selected_backend_matches_numpy(self):
        rng = np.random.default_rng(21)
        for length in (0, 1, 128, 256, 512, 4410, 4800):
            block = rng.normal(size=length*2).astype("float32")[::2]
            reference = meter.numpy_levels(block)
            np.testing.assert_allclose(meter.levels(block), reference, rtol=1e-10)
            if meter.native_levels:
                np.testing.assert_allclose(meter.native_levels(block.copy()), reference, rtol=1e-10)
        with self.assertRaises(ValueError):
            meter.levels(np.zeros((32, 2)))

    def test_selected_frames_and_preview_format(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "源.wav"
            samples = np.zeros((pcm.MIX_RATE*2, 2), dtype="float32")
            samples[pcm.MIX_RATE+12] = [-.5, .75]
            sf.write(path, samples, pcm.MIX_RATE, subtype="FLOAT")
            clip = pcm.stereo(path, start_frame=pcm.MIX_RATE, frames=128)
            np.testing.assert_array_equal(clip, samples[pcm.MIX_RATE:pcm.MIX_RATE+128])
            self.assertEqual(clip.dtype, np.float32)
            mono = pcm.decode(path)
            self.assertEqual(mono.shape, (2*pcm.ANALYSIS_RATE,))
            info = sf.info(io.BytesIO(pcm.wav_bytes(mono)))
            self.assertEqual((info.samplerate, info.channels, info.subtype), (16000, 1, "PCM_16"))
            self.assertEqual(sf.info(io.BytesIO(pcm.wav(clip, rate=44100))).samplerate, 44100)

    def test_read_consistent_revision_and_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            doc = Path(directory) / "notes.json"
            data = dict(duration=1., notes=[dict(start=.1, end=.5, pitch=60, label="1", phrase=1)])
            with store.project_lock(doc.parent):
                store.save_midi_project(doc, project.compact_project(data))
            saved, revision = store.snapshot(doc)
            self.assertEqual(saved, project.read_project(doc))
            self.assertEqual(store.fingerprint(doc), revision)
            saved["title"] = "新标题"
            with store.project_lock(doc.parent):
                store.write_project(doc, saved)
            self.assertNotEqual(revision, store.snapshot(doc)[1])
