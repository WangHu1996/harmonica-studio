"""播放会话。浏览器仅传时间、音符和控制值，音频素材由本地工程解析。"""
import io
from pathlib import Path
import secrets
import threading
import time

import numpy as np
import soundfile as sf

from audio import engine, voices
from audio.pcm import ANALYSIS_RATE, MIX_RATE, stereo
from audio.recording import mix_gains, mix_tracks, settings
from audio.review_audio import practice_backing
from .local_web import STATIC_DIR
from .recordings import device_preferences, bounded


class Playback:
    def __init__(self, duration, *, audio=None, recordings=None, wave=None):
        self.duration = duration
        self.audio = audio
        self.recordings = recordings
        self.wave = wave
        self.player = None
        self.lock = threading.RLock()
        self.session = None
        self.cache = {}
        self.heartbeat = 0.

    def close(self):
        with self.lock:
            if self.player:
                player, self.player = self.player, None
                self.session = None
                player.close()

    def watch(self, session):
        while True:
            time.sleep(1)
            with self.lock:
                if self.session != session:
                    return
                if time.monotonic()-self.heartbeat > 9:
                    self.close()
                    return

    def source(self, name):
        if name == "master":
            path = Path(self.recordings.backing)
            info = path.stat()
            key = (path, info.st_mtime_ns, info.st_size)
            if name not in self.cache or self.cache[name][0] != key:
                self.cache[name] = (key, stereo(path))
            return self.cache[name][1]
        if name not in self.cache:
            if self.wave is not None:
                return self.wave
            if name in ("slow50", "slow75"):
                raw = practice_backing(self.recordings.backing, int(name[-2:])/100)
            else:
                sources = self.audio()[0]
                raw = sources["/original" if name == "original" and "/original" in sources else "/soundtrack"]
            self.cache[name] = sf.read(io.BytesIO(raw), dtype="float32")[0]
        return self.cache[name]

    def prepare(self, req):
        scene = req["scene"]
        if self.wave is not None and scene != "transcribe":
            raise ValueError("扒谱页只允许原曲试听")
        if scene not in ("review", "reference", "transcribe", "take", "mix"):
            raise ValueError("未知的播放场景")
        if scene == "mix":
            dry = self.recordings.request(dict(req, action="mix_input"))
            backing = self.source("master") if self.recordings.backing else np.empty((0, 2), dtype="float32")
            return mix_tracks(dry, backing, settings(req["mix"]), live=True), len(dry)/MIX_RATE
        start = bounded(req["start"], -3, self.duration+3)
        end = bounded(req["end"], start+.001, self.duration+3)
        speed = float(req.get("speed", 1))
        if speed not in (.5, .75, 1.):
            raise ValueError("无效的试听速度")
        seconds = (end-start)/speed
        tracks = {}
        levels = req.get("gains", {})

        def gain(name):
            return bounded(levels.get(name, 1), 0, 1.5)

        layer = req.get("layer", "off")
        if layer in ("original", "backing"):
            name = layer
            rate, factor = ANALYSIS_RATE, speed
            offset = start + bounded(req.get("offset", 0), -self.duration-30, self.duration+30)
            if scene == "take":
                name, rate = "master", MIX_RATE
            elif scene == "reference" and req.get("preserve") and speed != 1:
                name, factor, offset = "slow"+str(round(speed*100)), 1, offset/speed
            tracks[layer] = engine.Track(self.source(name), gain(layer), rate, offset, factor)
        if scene == "take":
            payload = self.recordings.request(dict(req, action="play"))
            samples, rate = sf.read(io.BytesIO(payload), dtype="float32")
            tracks["voice"] = engine.Track(samples, 1., rate, start)
        if req.get("notes"):
            samples = voices.melody(req["notes"], start, seconds, speed, int(req.get("program", -1)),
                                    STATIC_DIR / "midi_tones", preserve=req.get("preserve"), plain=scene=="transcribe")
            tracks["midi"] = engine.Track(samples, gain("midi"))
        if req.get("beat"):
            samples = voices.metronome(start, seconds, speed, float(req["beat"]), float(req["phase"]))
            tracks["click"] = engine.Track(samples, gain("click"))
        if not tracks:
            raise ValueError("没有选中可播放的音轨")
        return tracks, seconds

    def request(self, req):
        if not engine.available():
            raise ValueError("原生音频扩展不可用")
        import sounddevice as sd

        with self.lock:
            try:
                return self.control(req)
            except sd.PortAudioError as error:
                self.close()
                raise ValueError(f"无法使用播放设备。{error}") from error

    def control(self, req):
        action = req["action"]
        if action == "play":
            self.close()
            if self.recordings and self.recordings.active:
                raise ValueError("请先停止录音")
            tracks, seconds = self.prepare(req)
            start = bounded(req.get("seek", 0), 0., seconds)
            self.player = engine.Player(tracks, seconds, start, device_preferences())
            self.session = secrets.token_hex(12)
            self.heartbeat = time.monotonic()
            threading.Thread(target=self.watch, args=(self.session,), daemon=True).start()
            return dict(session=self.session, position=start, running=True)
        if not self.player or self.session != req.get("session"):
            return dict(running=False)
        self.heartbeat = time.monotonic()
        if action == "stop":
            self.close()
            return dict(running=False)
        if action == "poll":
            if "seek" in req:
                self.player.seek(float(req["seek"]))
            if "gain" in req:
                self.player.gains(req["gain"])
        elif action == "seek":
            self.player.seek(float(req["position"]))
        elif action == "pause":
            self.player.engine.pause(bool(req["paused"]))
        elif action == "gain":
            values = mix_gains(settings(req["mix"])) if "mix" in req else req["gains"]
            self.player.gains(values)
        else:
            raise ValueError("未知播放操作")
        result = self.player.status()
        if not result["running"]:
            self.close()
        return result
