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
from audio.recording import mix_gains, mix_tracks, settings, insert_settings
from audio.review_audio import practice_backing, practice_percent
from .local_web import STATIC_DIR
from .recordings import device_preferences, bounded, audio_config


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
            if isinstance(name, int):
                # 只保留最近一个拉伸版本，避免连续调速堆积整首 PCM。
                raw = practice_backing(self.recordings.backing, name/100)
                for old in list(self.cache):
                    if isinstance(old, int):
                        del self.cache[old]
            else:
                sources = self.audio()[0]
                raw = sources["/original" if name == "original" and "/original" in sources else "/soundtrack"]
            self.cache[name] = sf.read(io.BytesIO(raw), dtype="float32")[0]
        return self.cache[name]

    def prepare(self, req):
        scene = req["scene"]
        if self.wave is not None and scene != "transcribe":
            raise ValueError("扒谱页只允许原曲试听")
        if scene not in ("review", "reference", "transcribe", "take", "mix", "keyboard", "microphone", "practice_take"):
            raise ValueError("未知的播放场景")
        if scene == "mix":
            dry = self.recordings.request(dict(req, action="mix_input"))
            backing = self.source("master") if self.recordings.backing else np.empty((0, 2), dtype="float32")
            return mix_tracks(dry, backing, settings(req["mix"]), live=True), len(dry)/MIX_RATE
        start = bounded(req["start"], -12, self.duration+3)
        end = bounded(req["end"], start+.001, self.duration+3)
        speed = float(req.get("speed", 1))
        practice = scene in ("reference", "keyboard", "microphone", "practice_take")
        if practice:
            percent = practice_percent(speed)
        elif speed not in (.5, .75, 1.) or (scene == "take" and speed != 1):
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
            elif practice and speed != 1:
                if layer != "backing":
                    raise ValueError("慢练仅支持伴奏音轨")
                name, factor, offset = percent, 1, offset/speed
            tracks[layer] = engine.Track(self.source(name), gain(layer), rate, offset, factor)
        if scene == "practice_take":
            take = self.recordings.practice_audio(req["temporary"])
            if speed != take["speed"]:
                raise ValueError("练习录音速度不匹配")
            tracks["voice"] = engine.Track(take["samples"], 1., take["rate"], start/speed)
        if scene == "take":
            samples, rate = self.recordings.request(dict(req, action="take_segment", start=start, end=end))
            tracks["voice"] = engine.Track(samples, 1., rate)
        if req.get("notes"):
            samples = voices.melody(req["notes"], start, seconds, speed, int(req.get("program", -1)),
                                    STATIC_DIR / "midi_tones", preserve=practice or req.get("preserve"), plain=scene=="transcribe")
            tracks["midi"] = engine.Track(samples, gain("midi"))
        if scene in ("keyboard", "microphone"):
            # 倒数三拍，之后伴奏与输入按同一声卡时钟推进。
            beat = bounded(req["beat"], .1, 4)
            samples = voices.metronome(start, -start/speed, speed, beat, 0)
            tracks["click"] = engine.Track(samples)
        elif req.get("beat"):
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
            device = audio_config(req["device"]) if req["scene"]=="microphone" else None
            keyboard = None
            if req["scene"]=="keyboard":
                keyboard = voices.keyboard(int(req["program"]), STATIC_DIR / "midi_tones", 1.)
            fx = insert_settings(settings(req["mix"])) if req["scene"]=="mix" else req.get("fx") if device else None
            if device:
                rate = device["rate"]
                self.speed = float(req.get("speed", 1))
                delay = bounded(req.get("delay", 0), -.5, .5)
                self.zero = max(0, round((-float(req["start"])/self.speed+delay)*rate))
                self.frames = []
            self.player = engine.Player(tracks, seconds, start, device_preferences(), device=device,
                                        keyboard=keyboard, fx=fx)
            self.session = secrets.token_hex(12)
            self.heartbeat = time.monotonic()
            threading.Thread(target=self.watch, args=(self.session,), daemon=True).start()
            return dict(session=self.session, position=start, running=True)
        if not self.player or self.session != req.get("session"):
            return dict(running=False)
        self.heartbeat = time.monotonic()
        if action == "finish" and self.player.device:
            # 先冻结写指针，再取最后一个未轮询的区间。关闭后引擎仍持有原始数组。
            player = self.player
            self.close()
            return dict(running=False, capture=self.chunk(player, True))
        if action == "stop":
            self.close()
            return dict(running=False)
        if action == "key":
            self.player.engine.key(int(req["key"]), int(req["pitch"]), int(req["seq"]))
            return dict(running=True)
        if action == "poll":
            if self.player.insert and "mix" in req:
                engine.monitor(self.player.engine, insert_settings(settings(req["mix"])))
            if self.player.device and "fx" in req:
                engine.monitor(self.player.engine, req["fx"])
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
        if self.player.device:
            result["capture"] = self.chunk(self.player, not result["running"])
        if not result["running"]:
            self.close()
        return result

    def chunk(self, player, final):
        chunk = player.capture()
        chunk["zero"] = self.zero
        if self.recordings is None:
            return chunk
        self.frames.extend(chunk["frames"])
        if final and chunk["end"] > self.zero:
            # 只保留最近一次练习；直接转交 NumPy 视图，网页无需再上传干音。
            token = secrets.token_hex(12)
            self.recordings.remember(token, player.engine.samples[:chunk["end"]], player.rate,
                                     self.zero, self.frames, self.speed)
            chunk["temporary"] = token
            self.frames = []
        return chunk
