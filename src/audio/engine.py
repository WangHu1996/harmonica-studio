"""原生音频引擎适配层。设备枚举和打开交给 sounddevice，实时回调直接运行 C++。"""
import os
from dataclasses import dataclass

import numpy as np

from .pcm import MIX_RATE

AudioEngine = None
if os.getenv("HARMONICA_DISABLE_NATIVE") != "1":
    try:
        from ._harmonica_native import AudioEngine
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


class Player:
    """一个播放会话只有一个声卡时钟。控制线程按帧定位，回调在下个缓冲块边界执行。"""
    def __init__(self, tracks, seconds, start, profile):
        config = output_settings(profile)
        self.rate = config["samplerate"]
        self.duration = seconds
        self.names = list(tracks)
        self.engine = AudioEngine(self.rate, round(seconds*self.rate), config["channels"])
        for track in tracks.values():
            track.attach(self.engine, self.rate)
        self.seek(start)
        self.stream = open_stream(self.engine, "output", **config)
        try:
            self.engine.heartbeat()
            self.stream.start()
        except Exception:
            self.stream.close()
            raise

    def seek(self, seconds):
        if not 0 <= seconds <= self.duration:
            raise ValueError("播放位置超出选段")
        self.engine.seek(round(seconds*self.rate))

    def gains(self, values):
        for i, name in enumerate(self.names):
            if name in values:
                self.engine.gain(i, float(values[name]))

    def status(self):
        self.engine.heartbeat()
        active = self.stream.active
        status = self.engine.status()
        latency = self.stream.latency if active else 0.
        return dict(running=active, position=max(0., status["position"]/self.rate-latency),
                    overruns=status["overruns"], expired=status["expired"])

    def close(self):
        try:
            if self.stream.active:
                self.stream.abort()
        finally:
            self.stream.close()

