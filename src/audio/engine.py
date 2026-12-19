"""原生音频引擎适配层。设备枚举和打开交给 sounddevice，实时回调直接运行 C++。"""
import os
import base64
from core.timeline import Timeline
from dataclasses import dataclass

import numpy as np

from .pcm import MIX_RATE

AudioEngine = None
if os.getenv("HARMONICA_DISABLE_NATIVE") != "1":
    try:
        from ._harmonica_native import AudioEngine, pitch
    except ImportError:
        pass  # 支持没有扩展或仍安装旧版电平模块的环境。


def available():
    if AudioEngine is None:
        return False
    try:
        import sounddevice as sd
        return hasattr(sd, "_StreamBase") and hasattr(sd, "_ffi")
    except (ImportError, OSError):
        return False


def open_stream(engine, kind, **params):
    import sounddevice as sd

    # _StreamBase 是 sounddevice 为封装库提供的原生回调入口。CFFI 只传函数和对象地址，
    # 不创建 Python 回调。流持有引擎，直到 Pa_CloseStream 完成才可释放轨道和录音内存。
    stream = sd._StreamBase(kind, callback=engine.callback, userdata=sd._ffi.cast("void *", engine.userdata),
                            wrap_callback=None, dtype="float32", **params)
    stream.engine_owner = engine
    return stream


@dataclass(frozen=True)
class Track:
    samples: np.ndarray
    gain: float = 1.
    rate: int = MIX_RATE
    offset: float = 0.  # 时间轴零点对应的源音频秒数。负值在开头补静音。
    speed: float = 1.

    def attach(self, engine, rate):
        pcm = np.require(self.samples, dtype=np.float32, requirements=["C", "A"])
        engine.add(pcm, self.gain, self.rate*self.speed/rate, self.offset*self.rate)


def output_settings(profile):
    """设备序号会随热插拔改变，用已保存的驱动和设备名匹配，未设置则沿用系统默认。"""
    import sounddevice as sd

    saved = profile.get("selected", {})
    devices = sd.query_devices()
    apis = sd.query_hostapis()
    device = next((d for d in devices if d["max_output_channels"] and d["name"] == saved.get("outputName")
                   and apis[d["hostapi"]]["name"] == saved.get("api")), None)
    if device is None:
        device = sd.query_devices(kind="output")
        # Windows 的 MME 默认值常有较大的输出延迟。仅在名称匹配时改用同一设备的 WASAPI。
        for api in apis:
            index = api["default_output_device"]
            if api["name"] == "Windows WASAPI" and index >= 0 and devices[index]["name"].startswith(device["name"]):
                device = devices[index]
                break
        saved = {}
    wasapi = apis[device["hostapi"]]["name"] == "Windows WASAPI"
    return dict(device=device["index"], channels=min(2, device["max_output_channels"]), latency="low",
                samplerate=int(saved.get("rate", device["default_samplerate"])),
                blocksize=int(saved.get("block", 512)), extra_settings=sd.WasapiSettings(auto_convert=True) if wasapi else None)


def duplex_settings(device):
    import sounddevice as sd
    entry, output = device["input"], device["output"]
    inputs = sd.query_devices(entry, "input")
    outputs = sd.query_devices(output, "output")
    channel = device["channel"]-1
    if inputs["hostapi"] != outputs["hostapi"] or not 0 <= channel < inputs["max_input_channels"]:
        raise ValueError("请使用同一驱动下的输入、输出和有效输入通道。")
    api = sd.query_hostapis(inputs["hostapi"])["name"]
    extra = sd.WasapiSettings(auto_convert=True) if api == "Windows WASAPI" else None
    count = min(inputs["max_input_channels"], max(2, channel+1))
    return dict(device=(entry, output), samplerate=device["rate"], blocksize=device["block"],
                channels=(count, min(2, outputs["max_output_channels"])), extra_settings=extra)


def monitor(core, fx):
    core.effects(*(float(fx.get(key, default)) for key, default in (
        ("level", 0), ("low", 0), ("mid", 0), ("high", 0),
        ("threshold", -18), ("ratio", 1), ("wet", 0), ("decay", 1.5), ("predelay", 0))))


class Player:
    """一个播放会话只有一个声卡时钟。控制线程按帧定位，回调在下个缓冲块边界执行。"""
    def __init__(self, tracks, seconds, start, profile, *, device=None, keyboard=None, fx=None):
        config = duplex_settings(device) if device else output_settings(profile)
        self.rate = config["samplerate"]
        self.duration = seconds
        self.names = list(tracks)
        self.timeline = Timeline(self.rate)
        self.device = device
        self.sent = self.analyzed = 0
        inputs, outputs = config["channels"] if device else (0, config["channels"])
        self.engine = AudioEngine(self.rate, self.timeline.sample(seconds), outputs, inputs,
                                  device["channel"]-1 if device else 0)
        if device:
            monitor(self.engine, fx or {})
        if keyboard:
            self.engine.keyboard(*keyboard)
        for track in tracks.values():
            track.attach(self.engine, self.rate)
        self.insert = bool(not device and fx)
        if self.insert:
            monitor(self.engine, fx)
        if not device:
            self.seek(start)
        self.stream = open_stream(self.engine, "duplex" if device else "output", **config)
        try:
            self.engine.heartbeat()
            self.stream.start()
        except Exception:
            self.stream.close()
            raise

    def seek(self, seconds):
        if not 0 <= seconds <= self.duration:
            raise ValueError("播放位置超出选段")
        self.engine.seek(self.timeline.sample(seconds))

    def gains(self, values):
        for i, name in enumerate(self.names):
            if name in values:
                self.engine.gain(i, float(values[name]))

    def status(self):
        self.engine.heartbeat()
        active = self.stream.active
        status = self.engine.status()
        latency = self.stream.latency if active else 0.
        if isinstance(latency, tuple):
            latency = latency[1]
        return dict(running=active, position=max(0., self.timeline.seconds(status["position"])-latency),
                    overruns=status["overruns"], expired=status["expired"])

    def capture(self):
        # 按写指针增量传输，轮询抖动不会改变采样落点。音高窗 2048，步长 512。
        end = self.engine.status()["position"]
        samples = self.engine.samples
        frames = []
        while self.analyzed+2048 <= end:
            i = self.analyzed
            window = samples[i:i+2048]
            level = float(np.sqrt(np.mean(window**2)))
            frames.append((i+1024, pitch(window, self.rate) or None, level))
            self.analyzed += 512
        start, self.sent = self.sent, end
        return dict(start=start, rate=self.rate, frames=frames,
                    pcm=base64.b64encode(samples[start:end].tobytes()).decode("ascii"))

    def close(self):
        try:
            if self.stream.active:
                self.stream.abort()
        finally:
            self.stream.close()

