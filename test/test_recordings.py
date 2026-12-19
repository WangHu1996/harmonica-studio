import hashlib
import io
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from audio.native_capture import CapturedAudio, NativeCapture, calibration_track, estimate_delay, guide_track
from audio.recording import RATE, assemble, mixdown, settings
from core.workflow import project_lock, write_project
from web.recordings import RecordingProject, device_preferences
from web.review import practice_score


class RecordingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.doc = self.root / "notes.json"
        self.data = dict(duration=3., beat_seconds=.5, beat_phase=0., rhythm_zero=0.,
                         calibrated=True, calibrated_phrases=[3, 7, 8], notes=[
                             dict(phrase=phrase, start=.5+i*.5, end=1.+i*.5, pitch=69,
                                  label="6", beat_start=i+1, beats=1.)
                             for i, phrase in enumerate([3, 7, 8])])
        write_project(self.doc, self.data)
        self.revision = hashlib.sha256(self.doc.read_bytes()).hexdigest()
        self.project = RecordingProject(self.doc, self.root / "backing.wav", practice_score)

    def request(self, action, samples=None, **fields):
        return self.project.request(dict(action=action, revision=self.revision, **fields),
                                    samples.tobytes() if samples is not None else None)

    @patch("audio.engine.available", return_value=False)
    def test_native_channel_and_last_short_block(self, _available):
        import sounddevice as sd
        guide = np.ones((6, 2), dtype="float32") * .1
        device = dict(hostapi=0, max_input_channels=2, max_output_channels=2)
        config = dict(input=0, output=1, channel=2, rate=RATE, block=128)
        with patch.object(sd, "query_devices", return_value=device), \
                patch.object(sd, "query_hostapis", return_value=dict(name="test")), \
                patch.object(sd, "Stream") as stream:
            cap = NativeCapture(config, guide, 0)
            callback = stream.call_args.kwargs["callback"]
            block = np.zeros((4, 2), dtype="float32")
            block[:, 1] = .3
            output = np.empty_like(block)
            status = SimpleNamespace(input_overflow=True, output_underflow=False)
            callback(block, output, 4, None, status)
            status.input_overflow = False
            block[2:, 1] = 1
            with self.assertRaises(sd.CallbackStop):
                callback(block, output, 4, None, status)
            np.testing.assert_allclose(cap.audio, .3)
            np.testing.assert_allclose(output[:2], .1)
            np.testing.assert_allclose(output[2:], 0)
            self.assertEqual((cap.position, cap.overruns), (6, 1))
            self.assertAlmostEqual(cap.peak, .3)
            self.assertAlmostEqual(cap.poll()["rms"], .3)
            cap.close()
            self.assertFalse(cap.result().samples.flags.writeable)
            stream.return_value.close.assert_called_once()

    @patch("audio.engine.available", return_value=False)
    def test_device_request_to_saved_take_and_playback(self, _available):
        """只替换声卡驱动，实际运行声卡回调、状态轮询、工程保存与回听重采样。"""
        import sounddevice as sd
        device = dict(hostapi=0, max_input_channels=2, max_output_channels=2)
        with patch.object(sd, "query_devices", return_value=device), \
                patch.object(sd, "query_hostapis", return_value=dict(name="test")), \
                patch.object(sd, "Stream") as stream:
            job = self.request("start", first=1, last=1, input=0, output=1, channel=2, rate=44100, block=512)
            callback = stream.call_args.kwargs["callback"]
            block = np.zeros((512, 2), dtype="float32")
            block[:, 1] = -.25
            output = np.empty_like(block)
            status = SimpleNamespace(input_overflow=False, output_underflow=False)
            for _ in range(230):
                callback(block, output, 512, None, status)
            info = self.request("poll", session=job["session"])
            self.assertAlmostEqual(info["position"], 230*512/44100-job["lead"])
            self.assertEqual((info["peak"], info["rms"], info["level"]), (.25, .25, .25))
            saved = self.request("finish", session=job["session"])
            stream.return_value.close.assert_called_once()
        path = self.project.take_path(saved["added"])
        info = sf.info(path)
        self.assertEqual((info.samplerate, info.channels, info.subtype), (44100, 1, "FLOAT"))
        self.assertEqual(info.frames, 230*512-round((job["lead"]-1.25)*44100))
        replay = self.request("play", first=1, last=1, take=saved["added"])
        pcm, rate = sf.read(io.BytesIO(replay))
        # 本例三个相邻音均为 A4。练习谱在同音重奏前留 25 ms，回听遵循该选区。
        self.assertEqual((rate, len(pcm)), (48000, round((.5-.025)*48000)))
        np.testing.assert_allclose(pcm, -.25, atol=.001)

    def test_early_finish_retries_busy_project_and_keeps_complete_phrase(self):
        audio = CapturedAudio(np.zeros(int(.7*RATE), dtype="float32"), RATE, 0, 0)
        cap = SimpleNamespace(result=lambda: audio, close=lambda: None)
        self.project.active = dict(session="abc", capture=cap, measuring=False, delay=0, spans=[
            dict(id=3, start=.5, end=1.), dict(id=7, start=1., end=1.5)])
        with patch("web.recordings.project_lock", side_effect=[BlockingIOError(), project_lock(self.root)]):
            result = self.request("finish", session="abc")
        self.assertEqual([s["id"] for s in result["state"]["takes"][0]["spans"]], [3])
        self.assertIsNone(self.project.active)

    def test_recover_after_abrupt_process_exit(self):
        import subprocess
        key = "c"*24
        # 子进程直接退出，不执行 close 或 finally，验证日志和系统锁确可用于重启恢复。
        code = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from web.recovery import Journal
from web.review import practice_score
from web.recordings import phrase_spans
from core.project import read_project
doc=Path(sys.argv[1])
spans=phrase_spans(practice_score(read_project(doc)))
log=Journal(doc.parent/'recordings',sys.argv[2],dict(rate=48000,zero=0,delay=0,created='test',spans=spans))
log.append(SimpleNamespace(audio=np.full(48000,.5,dtype='float32'),position=48000,_sync=lambda:None))
os._exit(0)
"""
        subprocess.run([sys.executable,"-c",code,str(self.doc),key],
                       cwd=Path(__file__).resolve().parents[1]/"src",check=True)
        self.assertEqual(self.request("state")["pending"][0]["id"],key)
        saved = self.request("recover",id=key)
        block,rate = self.request("take_segment",take=saved["added"],start=.1,end=.3,first=1,last=1)
        self.assertEqual(len(block),9600)
        np.testing.assert_array_equal(block,.5)

    def test_legacy_mix_missing_fields(self):
        self.project.save(dict(generation=0,takes=[],choices={},mix=dict(voice=-3,wet=22)))
        mix = self.request("state")["state"]["mix"]
        self.assertEqual((mix["threshold"],mix["ratio"],mix["voice"],mix["wet"]),(-18,1,-3,22))

    def test_recovery_after_interruption_and_discard(self):
        from web.recovery import Journal
        from web.recordings import phrase_spans
        spans = phrase_spans(practice_score(self.data))
        samples = np.full(RATE, .23, dtype="float32")
        meta = dict(rate=RATE, zero=0, delay=0., created="test", spans=spans)
        for key in ["a"*24,"b"*24]:
            journal = Journal(self.project.root,key,meta)
            cap = SimpleNamespace(audio=samples,position=1234,_sync=lambda:None)
            journal.append(cap)
            self.assertNotIn(key,[r["id"] for r in self.request("state")["pending"]])
            cap.position = RATE
            journal.append(cap)
            journal.close()
        self.project = RecordingProject(self.doc,None,practice_score)
        self.assertEqual(len(self.request("state")["pending"]),2)
        audio,rate = sf.read(io.BytesIO(self.request("listen_recovery",id="a"*24)))
        np.testing.assert_array_equal(audio,samples)
        self.request("discard_recovery",id="b"*24)
        result = self.request("recover",id="a"*24)
        self.assertEqual(len(result["state"]["takes"]),1)
        self.assertEqual(result["state"]["choices"],{})
        self.assertEqual(self.request("state")["pending"],[])

    def test_native_practice_analysis_survives_save_and_calibration(self):
        from audio import engine
        if not engine.available():
            self.skipTest("需要原生音高分析")
        raw = np.sin(np.arange(60000)*440*2*np.pi/44100).astype("float32")
        frames = engine.pitch_frames(raw,44100)
        self.project.remember("test",raw,44100,5000,frames,1)
        result = self.request("save_practice",temporary="test",first=1,last=1)
        key = result["added"]
        with patch("audio.engine.pitch_frames",side_effect=AssertionError("重复分析")):
            first = self.request("analysis",take=key,first=1,last=1)
            self.assertEqual(first["frames"][0],(frames[0][0]-5000,*frames[0][1:]))
            self.request("adjust",take=key,delay=10,generation=1)
            adjusted = self.request("analysis",take=key,first=1,last=1)
            self.assertEqual(adjusted["frames"][0][0],first["frames"][0][0]-441)

    def test_take_selection_reopen_and_export(self):
        first = self.request("upload", np.full(RATE*2, .2, dtype="float32"), rate=RATE)
        second = self.request("upload", np.full(22050, .5, dtype="float32"), rate=44100, first=2, last=2)
        with self.assertRaisesRegex(ValueError, "刷新"):
            self.request("choose", take=first["added"], generation=1)
        self.request("choose", take=first["added"], generation=2)
        self.request("choose", take=second["added"], generation=3, first=2, last=2)
        self.project = RecordingProject(self.doc, self.root / "backing.wav", practice_score)
        manifest = self.request("state")["state"]
        self.assertEqual(len(manifest["takes"]), 2)
        self.assertEqual(manifest["choices"]["7"]["take"], second["added"])
        with self.assertRaisesRegex(ValueError, "已被采用"):
            self.request("delete", take=first["added"], generation=4)
        result = self.request("dry", generation=4)
        dry, rate = sf.read(result["path"])
        self.assertEqual((len(dry), rate), (3*RATE, RATE))
        self.assertEqual(sf.info(result["path"]).subtype, "FLOAT")
        np.testing.assert_allclose(dry[[int(t*rate) for t in (.75, 1.25, 1.75)]], [.2, .5, .2], atol=.002)
        self.assertLess(np.max(np.abs(np.diff(dry))), .01)
        self.assertEqual(len(result["cuts"]), 2)
        with patch("web.recordings.stereo", return_value=np.zeros((3*RATE, 2), dtype="float32")):
            mixed = self.request("mix", generation=4)
        info = sf.info(mixed["path"])
        self.assertEqual((info.channels, info.samplerate, info.subtype), (2, RATE, "PCM_24"))
        self.assertEqual(self.revision, hashlib.sha256(self.doc.read_bytes()).hexdigest())
        self.request("clear", generation=4, first=2, last=2)
        self.request("delete", take=second["added"], generation=5)
        self.assertFalse(self.project.take_path(second["added"]).exists())
        self.assertTrue(self.project.take_path(first["added"]).exists())

    def test_partial_take_and_non_destructive_delay(self):
        pcm = np.zeros(RATE, dtype="float32")
        pcm[int(.12*RATE)] = .5
        result = self.request("upload", pcm, rate=RATE)
        key = result["added"]
        self.assertEqual(len(result["state"]["takes"][0]["spans"]), 2)
        original = self.project.take_path(key).read_bytes()
        self.request("adjust", generation=1, take=key, delay=80)
        payload = self.request("play", take=key, first=1, last=1)
        samples, _ = sf.read(io.BytesIO(payload))
        self.assertEqual(np.argmax(samples), round(.04*RATE))
        self.assertEqual(original, self.project.take_path(key).read_bytes())
        with self.assertRaisesRegex(ValueError, "完整录制"):
            self.request("choose", generation=2, take=key)
        with self.assertRaisesRegex(ValueError, "首句"):
            self.request("upload", pcm[:100], rate=RATE)
        with self.assertRaisesRegex(ValueError, "无效"):
            self.project.take_path("../notes.json")

    def test_measurement_rejects_silence_and_matches_delayed_pulses(self):
        for rate in (44100, 48000):
            guide = calibration_track(rate)
            captured = np.roll(guide[:, 0], round(rate*.071))
            self.assertAlmostEqual(estimate_delay(guide, captured, rate), 71., delta=.02)
            with self.assertRaisesRegex(ValueError, "回录信号"):
                estimate_delay(guide, np.zeros_like(captured), rate)
            audio, zero = guide_track(None, .5, 1., .5, rate, .65)
            self.assertEqual(zero, 2*rate)
            self.assertTrue(np.all(audio[zero:] == 0))

    def test_guide_seek_keeps_phrase_on_first_beat(self):
        path = self.root / "backing.wav"
        audio = np.zeros(6*RATE, dtype="float32")
        audio[4*RATE] = .8
        sf.write(path, audio, RATE)
        for rate in (44100, 48000):
            guide, zero = guide_track(path, 4., 5., .5, rate, 1.)
            self.assertEqual(int(np.argmax(guide[:, 0])), zero)

    def test_splice_preserves_same_take_and_leaves_unselected_gap(self):
        spans = [dict(id=i, start=i, end=i+1) for i in range(3)]
        source = np.full(3*RATE, .4, dtype="float32")
        choices = {str(i): dict(take="A") for i in range(3)}
        dry, cuts = assemble(len(source), spans, choices, lambda key: (source, 0), settings({}))
        self.assertFalse(cuts)
        np.testing.assert_array_equal(dry[RATE:RATE*2], source[RATE:RATE*2])
        del choices["1"]
        dry, _ = assemble(len(source), spans, choices, lambda key: (source, 0), settings({}))
        self.assertEqual(dry[int(1.5*RATE)], 0.)

    def test_mix_stereo_reverb_and_overload(self):
        dry = np.zeros(RATE, dtype="float32")
        dry[0] = .9
        backing = np.zeros((RATE, 2), dtype="float32")
        backing[:, 1] = .2
        out, scale = mixdown(dry, backing, settings(dict(wet=0, backing=0)))
        self.assertLess(scale, 1.)
        self.assertLessEqual(float(abs(out).max()), .99001)
        self.assertTrue(np.all(out[1:, 0] == 0))
        wet, _ = mixdown(dry, backing, settings(dict(wet=25, backing=-60, predelay=40)))
        self.assertGreater(np.std(wet[RATE//10:]), 0.)
        self.assertLess(abs(wet[1:RATE//30]).max(), 1e-6)

    def test_device_profiles_are_separate(self):
        config = dict(input=1, output=2, rate=48000, block=256, channel=1, api="WASAPI",
                      name="Mic", outputName="Headphones")
        with patch("web.recordings.DEVICE_FILE", self.root / "devices.json"):
            device_preferences(config, 45)
            device_preferences(dict(config, block=512), 57)
            profiles = device_preferences()
            self.assertEqual(sorted(profiles["delays"].values()), [45, 57])
            self.assertEqual(profiles["selected"]["block"], 512)

