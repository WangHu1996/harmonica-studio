"""用模拟 PortAudio 设备调用真实 C++ 函数指针，不打开开发机的麦克风或扬声器。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from audio import engine, native_capture, recording, voices
from web.local_web import STATIC_DIR
from web.playback import Playback


class PracticeTempoTests(unittest.TestCase):
    def test_keyboard_reference_preserves_pitch_and_schedule(self):
        player = Playback(10)
        for value in (.49, .665, 1.01, float("nan")):
            with self.assertRaises(ValueError):
                player.prepare(dict(scene="reference",start=0,end=1,speed=value))
        with patch.object(player, "source", return_value=np.zeros(2000)) as source:
            tracks, seconds = player.prepare(dict(scene="reference",start=0,end=.73,
                offset=1.46,speed=.73,layer="backing",program=-1,
                notes=[dict(start=0,end=.73,pitch=69)]))
            source.assert_called_once_with(73)
            self.assertAlmostEqual(seconds,1.)
            self.assertAlmostEqual(tracks["backing"].offset,2.)
            self.assertEqual(tracks["backing"].speed,1.)
            self.assertEqual(np.argmax(abs(np.fft.rfft(tracks["midi"].samples))),440)


class SimulatedDevice:
    latency = 0.
    active = False

    def __init__(self, kind, *, channels, callback, userdata, **kwargs):
        import sounddevice as sd
        self.ffi = sd._ffi
        self.callback = self.ffi.cast("PaStreamCallback*", callback)
        self.userdata = userdata
        self.inputs, self.outputs = channels if kind == "duplex" else (0, channels)

    def start(self):
        self.active = True

    def block(self, frames, samples=None, flags=0):
        self.assert_active()
        ffi = self.ffi
        output = np.full((frames, self.outputs), np.nan, dtype=np.float32)
        data = ffi.NULL
        if samples is not None:
            assert samples.shape == (frames, self.inputs) and samples.dtype == np.float32
            data = ffi.cast("void*", samples.ctypes.data)
        code = self.callback(data, ffi.cast("void*", output.ctypes.data), frames, ffi.NULL, flags, self.userdata)
        self.active = code == 0
        return output

    def assert_active(self):
        if not self.active:
            raise AssertionError("inactive stream")

    def close(self):
        self.active = False

    abort = close


class AudioTests(unittest.TestCase):
    def test_voice_and_click(self):
        notes = [dict(start=.1, end=.4, pitch=69)]
        for program in (-1, 22):
            samples = voices.melody(notes, 0, .5, 1, program, STATIC_DIR / "midi_tones")
            self.assertTrue(np.isfinite(samples).all())
            self.assertTrue(np.all(samples[:4800] == 0))
            self.assertGreater(abs(samples).max(), .01)
            self.assertTrue(np.all(samples[19200:] == 0))
        slow = voices.melody(notes, 0, 1, .5, -1, None, preserve=True)
        frequency = np.argmax(abs(np.fft.rfft(slow)))
        self.assertEqual(frequency, 440)
        click = voices.metronome(.75, 1., 1., .5, 0)
        self.assertFalse(np.any(click[:12000]))
        self.assertGreater(np.max(click[12000:13000]), .1)

    def test_export_matches_numpy(self):
        rng = np.random.default_rng(635)
        voice = rng.normal(0, .35, 19200).astype("float32")
        backing = rng.normal(0, .3, (13000, 2)).astype("float32")
        config = recording.settings(dict(voice=2, backing=-4, wet=35))
        actual, scale = recording.mixdown(voice, backing, config)
        with patch("audio.recording.AudioEngine", None):
            expected, old_scale = recording.mixdown(voice, backing, config)
        np.testing.assert_allclose(actual, expected, atol=2e-6)
        self.assertAlmostEqual(scale, old_scale, places=5)


@unittest.skipUnless(engine.available(), "需要 C++ 音频模块")
class EngineTests(unittest.TestCase):
    def setUp(self):
        import sounddevice as sd
        for mock in (patch.object(sd, "_StreamBase", SimulatedDevice),
                     patch("audio.engine.output_settings", return_value=dict(channels=2, samplerate=48000)),
                     patch("web.playback.device_preferences", return_value={})):
            mock.start()
            self.addCleanup(mock.stop)

    def test_real_callback_duplex_and_short_final_block(self):
        import sounddevice as sd
        guide = np.linspace(-.4, .4, 600, dtype=np.float32).reshape(300, 2)
        device = dict(hostapi=0, max_input_channels=2, max_output_channels=2)
        config = dict(input=0, output=1, channel=2, rate=44100, block=256)
        with patch.object(sd, "query_devices", return_value=device), \
                patch.object(sd, "query_hostapis", return_value=dict(name="test")):
            cap = native_capture.NativeCapture(config, guide, 100)
        self.addCleanup(cap.close)
        block = np.full((256, 2), -.25, dtype=np.float32)
        block[:, 0] = .75
        np.testing.assert_array_equal(cap.stream.block(256, block, flags=2), guide[:256])
        info = cap.poll()
        self.assertEqual((info["peak"], info["rms"], info["overruns"]), (.25, .25, 1))
        self.assertAlmostEqual(info["position"], 156/44100)
        final = cap.stream.block(256, block)
        np.testing.assert_array_equal(final[:44], guide[256:])
        np.testing.assert_array_equal(final[44:], 0)
        self.assertIsNone(cap.poll())
        self.assertEqual(len(cap.result().samples), 300)
        np.testing.assert_array_equal(cap.result().samples, -.25)

    def test_transport_seek_pause_and_gain(self):
        voice = np.arange(1000, dtype=np.float32)/2000
        backing = np.full((1000, 2), [.1, -.1], dtype=np.float32)
        player = engine.Player({"voice":engine.Track(voice), "backing":engine.Track(backing)}, 1000/48000, 0, {})
        self.addCleanup(player.close)
        player.engine.pause(True)
        np.testing.assert_array_equal(player.stream.block(64), 0.)
        self.assertEqual(player.status()["position"], 0)
        player.seek(500/48000)
        player.engine.pause(False)
        np.testing.assert_allclose(player.stream.block(64), voice[500:564, None]+backing[:64])
        player.gains({"backing":0.})
        player.stream.block(256)
        np.testing.assert_allclose(player.stream.block(64)[:, 1], voice[820:884])
        self.assertAlmostEqual(player.status()["position"], 884/48000)

    def test_stale_session_cannot_stop_new_player(self):
        host = Playback(1., wave=np.ones(16000, dtype=np.float32))
        self.addCleanup(host.close)
        plan = dict(action="play", scene="transcribe", start=0, end=1, layer="original")
        old = host.request(plan)
        new = host.request(plan)
        host.request(dict(action="stop", session=old["session"]))
        self.assertTrue(host.player.stream.active)
        host.player.stream.block(512)
        poll = host.request(dict(action="poll", session=new["session"], seek=.5, gain={"original":.3}))
        self.assertTrue(poll["running"])
        np.testing.assert_allclose(host.player.stream.block(512)[-1], .3, atol=2e-7)  # float32 多相滤波累加误差
        host.request(dict(action="stop", session=new["session"]))
        self.assertIsNone(host.player)

    def test_resample_and_offset(self):
        core = engine.AudioEngine(48000, 48000)
        wave = np.sin(2*np.pi*440*np.arange(16000)/16000).astype("float32")
        engine.Track(wave, rate=16000, offset=-.01).attach(core, 48000)
        result = core.render()[:, 0]
        np.testing.assert_array_equal(result[:480], 0.)
        expected = np.sin(2*np.pi*440*np.arange(47520)/48000)
        # 排除起点的滤波边界，比较整段相位和幅度。
        np.testing.assert_allclose(result[544:], expected[64:], atol=.0004)

    def test_live_pitch_and_dry_monitor(self):
        for rate in (44100, 48000):
            for hz in (130.81, 440., 880., 1760.):
                wave = (.25*np.sin(2*np.pi*hz*np.arange(2048)/rate)).astype("float32")
                self.assertAlmostEqual(engine.pitch(wave, rate), 69+12*np.log2(hz/440), delta=.2)
        self.assertEqual(engine.pitch(wave*0, rate), 0)
        core = engine.AudioEngine(rate, 8192, 2, 1, 0)
        stream = engine.open_stream(core, "duplex", channels=(1,2))
        stream.start()
        np.testing.assert_array_equal(stream.block(2048, wave[:,None]), 0)
        engine.monitor(core, dict(level=.5, wet=.5, ratio=4, threshold=-24))
        self.assertGreater(abs(stream.block(2048, wave[:,None])).max(), .01)
        tail = stream.block(2048, wave[:,None]*0)
        self.assertGreater(abs(tail).max(), .001)
        np.testing.assert_array_equal(core.samples[:4096], np.tile(wave,2))
        np.testing.assert_array_equal(core.samples[4096:], 0)

    def test_live_keyboard_release_and_stale_press(self):
        for program in (-1,22):
            core = engine.AudioEngine(48000, 24000)
            core.keyboard(*voices.keyboard(program, STATIC_DIR / "midi_tones", 1))
            stream = engine.open_stream(core, "output", channels=2)
            stream.start()
            core.key(1,69,1)
            self.assertGreater(abs(stream.block(4096)).max(), .01)
            core.key(1,0,3)
            core.key(1,69,2)
            stream.block(2048)
            np.testing.assert_array_equal(stream.block(512),0)

    def test_short_tap_six_keys_and_overflow_release(self):
        core = engine.AudioEngine(48000, 48000)
        core.keyboard(*voices.keyboard(-1, STATIC_DIR / "midi_tones", 1))
        stream = engine.open_stream(core, "output", channels=2)
        stream.start()
        for key in range(1,7):
            core.key(key,60+key,1)
            core.key(key,0,2)
        self.assertGreater(abs(stream.block(512)).max(),.01)
        stream.block(2048)
        np.testing.assert_array_equal(stream.block(512),0)
        for seq in range(3,104):
            core.key(1,69 if seq%2 else 0,seq)
        stream.block(2048)
        np.testing.assert_array_equal(stream.block(512),0)

    def test_slow_practice_replay_uses_recorded_speed_once(self):
        from unittest.mock import Mock
        recordings = Mock(active=None)
        wave = np.arange(48000,dtype="float32")/48000
        recordings.practice_audio.return_value = dict(rate=48000,samples=wave,speed=.5)
        host = Playback(2.,recordings=recordings)
        self.addCleanup(host.close)
        host.request(dict(action="play",scene="practice_take",start=.125,end=.5,
                          temporary="test",speed=.5,layer="off"))
        np.testing.assert_array_equal(host.player.stream.block(512)[:,0],wave[12000:12512])

    def test_manual_stop_drains_unpolled_frames(self):
        from unittest.mock import Mock
        recordings = Mock(active=None)
        host = Playback(2., recordings=recordings)
        self.addCleanup(host.close)
        device = dict(input=0,output=1,channel=1,rate=48000,block=512)
        with patch("audio.engine.duplex_settings",return_value=dict(channels=(1,2),samplerate=48000)):
            session = host.request(dict(action="play",scene="microphone",start=-.5,end=1,
                                         beat=.5,device=device,delay=.01))["session"]
        stream = host.player.stream
        stream.block(24000,np.zeros((24000,1),dtype="float32"))
        first = host.request(dict(action="poll",session=session))["capture"]
        self.assertNotIn("pcm",first)
        tail = np.arange(2048,dtype="float32")[:,None]/2048
        stream.block(2048,tail)
        final = host.request(dict(action="finish",session=session))["capture"]
        self.assertEqual((final["start"],final["end"]),(24000,26048))
        token,raw,rate,zero,frames,speed = recordings.remember.call_args.args
        self.assertEqual(token,final["temporary"])
        self.assertEqual(zero,24480)
        np.testing.assert_array_equal(raw[zero:],tail[480:,0])
        self.assertEqual(len(frames),len(engine.pitch_frames(raw,rate)))
        self.assertFalse(host.request(dict(action="finish",session=session))["running"])
        recordings.remember.assert_called_once()

    def test_live_capture_incremental_and_final(self):
        host = Playback(1.)
        self.addCleanup(host.close)
        device = dict(input=0,output=1,channel=1,rate=48000,block=512)
        with patch("audio.engine.duplex_settings",return_value=dict(channels=(1,2),samplerate=48000)):
            result = host.request(dict(action="play",scene="microphone",start=-.5,end=.5,beat=.5,device=device))
        req = dict(action="poll",session=result["session"],fx=dict(level=.2))
        wave = (.3*np.sin(2*np.pi*440*np.arange(48000)/48000)).astype("float32")[:,None]
        host.player.stream.block(4352,wave[:4352])
        first = host.request(req)["capture"]
        self.assertEqual(first["start"],0)
        self.assertAlmostEqual(first["frames"][0][1],69,delta=.1)
        host.player.stream.block(43648,wave[4352:])
        last = host.request(req)
        self.assertFalse(last["running"])
        self.assertEqual(last["capture"]["start"],4352)
        self.assertEqual(last["capture"]["frames"][0][0],first["frames"][-1][0]+512)
        self.assertIsNone(host.player)

    def test_insert_mix_matches_stream_and_bypasses_backing(self):
        dry = (.1*np.sin(2*np.pi*300*np.arange(24000)/48000)).astype("float32")
        backing = np.full((24000,2), .03,dtype="float32")
        config = recording.settings(dict(realtime=1, low=4, ratio=3, threshold=-30, wet=40, backing=0))
        actual, scale = recording.mixdown(dry,backing,config)
        self.assertEqual(scale,1)
        self.assertGreater(abs(actual[:,0]-dry-.03).max(),.01)
        tracks = recording.mix_tracks(dry,backing,config,live=True)
        player = engine.Player(tracks,.5,0,{},fx=recording.insert_settings(config))
        self.addCleanup(player.close)
        result = np.vstack([player.stream.block(500) for _ in range(48)])
        np.testing.assert_allclose(result,actual,atol=1e-6)
        silent, _ = recording.mixdown(dry*0,backing,config)
        np.testing.assert_array_equal(silent,backing)

    def test_watchdog_without_python_polling(self):
        core = engine.AudioEngine(8000, 100000)
        core.add(np.ones(100000, dtype=np.float32))
        stream = engine.open_stream(core, "output", channels=2)
        stream.start()
        stream.block(64000)
        np.testing.assert_array_equal(stream.block(256), 0.)
        self.assertTrue(core.status()["expired"])
        self.assertFalse(stream.active)


class OutputSettingsTests(unittest.TestCase):
    def test_playback_uses_system_default_output(self):
        """试听不看正式录音保存的输出设备；它与浏览器一样走系统默认输出。"""
        import sounddevice as sd
        devices = [dict(index=0, name="Speakers", max_output_channels=2, default_samplerate=44100., hostapi=0),
                   dict(index=1, name="Speakers", max_output_channels=2, default_samplerate=48000., hostapi=1),
                   dict(index=2, name="Interface", max_output_channels=2, default_samplerate=44100., hostapi=1)]
        apis = [dict(name="MME", default_output_device=0), dict(name="Windows WASAPI", default_output_device=1)]
        profile = {"selected": {"outputName": "Interface", "api": "Windows WASAPI", "rate": 44100, "block": 256}}

        def query(device=None, kind=None):
            return devices[1] if kind == "output" else devices

        with patch.object(sd, "query_devices", side_effect=query), \
                patch.object(sd, "query_hostapis", return_value=apis), \
                patch.object(sd, "WasapiSettings", lambda **kw: None):
            cfg = engine.output_settings(profile)
        self.assertEqual((cfg["device"], cfg["samplerate"], cfg["blocksize"]), (1, 48000, 512))

