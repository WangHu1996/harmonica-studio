"""PortAudio 全双工采集。伴奏、提示音和输入共用同一条采样时钟。"""
import time
from dataclasses import dataclass

import numpy as np
from scipy import signal

from . import engine
from .meter import levels
from .pcm import MIX_RATE as RATE, stereo
from .recording import PAD


def devices():
    import sounddevice as sd

    try:
        apis = sd.query_hostapis()
        entries = sd.query_devices()
    except sd.PortAudioError as exc:
        raise ValueError(f"无法枚举声卡。{exc}") from exc
    result = []
    for item in entries:
        api = apis[item["hostapi"]]
        index = item["index"]
        result.append(dict(id=index, name=item["name"], api=api["name"], rate=int(item["default_samplerate"]),
                           inputs=item["max_input_channels"], outputs=item["max_output_channels"],
                           default_in=api["default_input_device"] == index,
                           default_out=api["default_output_device"] == index))
    return result


def guide_track(backing, start, end, beat, rate, volume):
    # 提前一小节播放伴奏和四次提示音，首音前保留可供拼接的余量。
    lead = max(1.5, 4*beat)
    zero = round(lead*rate)
    guide = np.zeros((zero + round((end-start+PAD+.6)*rate), 2), dtype="float32")
    if backing is not None:
        first = round(start*RATE)
        begin = max(0, first-round(lead*RATE))
        # 分句重录只解码倒数、选区和句尾余量，避免每次启动都读取整首歌。
        stop = first+round((end-start+PAD)*RATE)
        part = stereo(backing, start_frame=begin, frames=stop-begin)
        if rate != RATE:
            part = signal.resample_poly(part, rate, RATE, axis=0)
        offset = max(0, zero-round((first-begin)*rate/RATE))
        part = part[:len(guide)-offset]
        guide[offset:offset+len(part)] = part*volume
    t = np.arange(round(.055*rate))/rate
    for i in (4, 3, 2, 1):
        pos = zero-round(i*beat*rate)
        click = .14*np.sin(2*np.pi*(1175 if i == 4 else 880)*t)*np.exp(-70*t)
        guide[pos:pos+len(t)] += click[:, None]
    np.clip(guide, -1, 1, out=guide)
    return guide, zero


def calibration_track(rate):
    # 三组扫频便于排除偶发噪声；只接受多个测量一致的结果。
    t = np.arange(round(.08*rate))/rate
    pulse = .14*signal.chirp(t, 450, t[-1], 4800)*np.hanning(len(t))
    guide = np.zeros((rate*3, 2), dtype="float32")
    for section in range(3):
        pos = section*rate + rate//4
        guide[pos:pos+len(t)] = pulse[:, None]
    return guide


def estimate_delay(guide, recorded, rate):
    pulse = guide[rate//4:rate//4+round(.08*rate), 0]
    delays = []
    for section in range(3):
        begin = section*rate+rate//4
        samples = recorded[begin:begin+round(.58*rate)]
        if len(samples) < len(pulse):
            continue
        corr = abs(signal.correlate(samples, pulse, mode="valid", method="fft"))
        lag = int(np.argmax(corr))
        segment = samples[lag:lag+len(pulse)]
        norm = float(np.linalg.norm(segment)*np.linalg.norm(pulse))
        if norm > 1e-6 and corr[lag]/norm > .22:
            delays.append(1000*lag/rate)
    if len(delays) >= 2:
        center = np.median(delays)
        good = [n for n in delays if abs(n-center) < 6]
        if len(good) >= 2:
            return round(float(np.mean(good)), 2)
    raise ValueError("回录信号不足或延迟不稳定，请让麦克风靠近播放设备，或手动填写毫秒数。")


@dataclass(frozen=True)
class CapturedAudio:
    """已停录的只读视图。zero 为首个目标音相对于原始缓冲起点的帧数。"""
    samples: np.ndarray
    rate: int
    zero: int
    overruns: int

    def take(self):
        begin = max(0, self.zero-round((PAD+.5)*self.rate))
        return self.samples[begin:], (self.zero-begin)/self.rate


def open_session(config, *, measuring, backing, start, end, beat, volume):
    """设备、提示轨和计时由音频层管理，调用方只负责会话编号和落盘。"""
    import sounddevice as sd

    rate = config["rate"]
    if measuring:
        guide, zero = calibration_track(rate), 0
    else:
        guide, zero = guide_track(backing, start, end, beat, rate, volume)
    try:
        return NativeCapture(config, guide, zero)
    except sd.PortAudioError as exc:
        raise ValueError(f"无法启动声卡，请检查设备、通道和采样率。{exc}") from exc


class NativeCapture:
    def __init__(self, config, guide, zero):
        import sounddevice as sd

        rate = config["rate"]
        channel = config["channel"]-1
        entry, output = config["input"], config["output"]
        inputs = sd.query_devices(entry, "input")
        outputs = sd.query_devices(output, "output")
        if inputs["hostapi"] != outputs["hostapi"] or not 0 <= channel < inputs["max_input_channels"]:
            raise ValueError("请使用同一驱动下的输入、输出和有效输入通道。")
        api = sd.query_hostapis(inputs["hostapi"])["name"]
        extra = sd.WasapiSettings(auto_convert=True) if api == "Windows WASAPI" else None
        self.guide = guide
        self.zero = zero
        self.rate = rate
        self.position = 0
        self.engine = None
        self.overruns = 0
        self.peak = 0.
        self.heartbeat = time.monotonic()
        self.error = None
        channels = min(2, outputs["max_output_channels"])

        def callback(indata, outdata, frames, timing, status):
            # 回调内不读盘、不做频谱分析，所有缓冲区在打开设备前分配。
            outdata.fill(0)
            if time.monotonic()-self.heartbeat > 8:
                self.error = "录音页已断开，设备已停止。"
                raise sd.CallbackAbort
            if status.input_overflow or status.output_underflow:
                self.overruns += 1
            start = self.position
            end = min(start+frames, len(guide))
            count = end-start
            self.audio[start:end] = indata[:count, channel]
            outdata[:count] = guide[start:end, :channels]
            self.peak = max(self.peak, float(np.max(np.abs(indata[:count, channel]), initial=0)))
            self.position = end
            if end == len(guide):
                raise sd.CallbackStop

        input_count = min(inputs["max_input_channels"], max(2, channel+1))
        params = dict(device=(entry, output), samplerate=rate, blocksize=config["block"],
                      channels=(input_count, channels), extra_settings=extra)
        if engine.available():
            self.engine = engine.AudioEngine(rate, len(guide), channels, input_count, channel)
            self.engine.add(np.ascontiguousarray(guide, dtype=np.float32))
            self.audio = self.engine.samples
            self.stream = engine.open_stream(self.engine, "duplex", **params)
            self.engine.heartbeat()
        else:
            self.audio = np.zeros(len(guide), dtype="float32")
            self.stream = sd.Stream(dtype="float32", callback=callback, **params)
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            raise

    @property
    def lead(self):
        return self.zero/self.rate

    def expired(self):
        return time.monotonic()-self.heartbeat > 10

    def _sync(self):
        if self.engine is None:
            return
        info = self.engine.status()
        self.position = info["position"]
        self.overruns = info["overruns"]
        self.peak = info["peak"]
        if info["expired"]:
            self.error = "录音页已断开，设备已停止。"

    def poll(self):
        """仅在控制线程读取已写完的帧。返回 None 表示采集已结束。"""
        self.heartbeat = time.monotonic()
        if not self.stream.active:
            return None
        if self.engine is not None:
            self.engine.heartbeat()
            self._sync()
        pos = self.position
        level, rms = levels(self.audio[max(0, pos-self.rate//10):pos])
        return dict(position=(pos-self.zero)/self.rate, peak=self.peak, level=level, rms=rms,
                    overruns=self.overruns, samples=self.audio[max(0, pos-2048):pos].tolist())

    def result(self):
        self._sync()
        if self.error:
            raise ValueError(self.error)
        samples = self.audio[:self.position].view()
        samples.flags.writeable = False
        return CapturedAudio(samples, self.rate, self.zero, self.overruns)

    def measured_delay(self):
        capture = self.result()
        return estimate_delay(self.guide, capture.samples, self.rate)

    def close(self):
        try:
            if self.stream.active:
                self.stream.abort()
        finally:
            self.stream.close()

