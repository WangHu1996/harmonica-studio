"""共享音频边界。帧号始终以目标采样率计，单声道为 (帧,)，立体声为 (帧, 2)。"""
import io
import math
import subprocess

import numpy as np
import soundfile as sf
from scipy import signal

from core.ffmpeg import NO_WINDOW, ffmpeg

ANALYSIS_RATE = 16000
MIX_RATE = 48000


def read_pcm(path, *, rate, channels, start_frame=0, frames=None):
    """解码第一条音轨为只读 float32。起点含、终点不含，文件末尾允许不足指定帧数。"""
    if rate <= 0 or channels not in (1, 2) or start_frame < 0 or (frames is not None and frames <= 0):
        raise ValueError("采样率、声道数或选段范围无效")
    seek = ["-ss", str(start_frame/rate)] if start_frame else []
    duration = ["-t", str(frames/rate)] if frames is not None else []
    payload = subprocess.check_output([ffmpeg(), "-v", "error", "-nostdin", *seek, "-i", str(path),
                                       *duration, "-map", "0:a:0", "-vn", "-ac", str(channels),
                                       "-ar", str(rate), "-f", "f32le", "-"], **NO_WINDOW)
    samples = np.frombuffer(payload, dtype="<f4")
    if not np.isfinite(samples).all():
        raise ValueError(f"音轨中含有非法采样值：{path}")
    return samples if channels == 1 else samples.reshape(-1, channels)


def decode(path, *, minimum=ANALYSIS_RATE):
    """音高识别和预听共用单声道。色度分析允许更短的输入。"""
    samples = read_pcm(path, rate=ANALYSIS_RATE, channels=1)
    if len(samples) < minimum or np.max(np.abs(samples), initial=0) < 1e-6:
        raise ValueError(f"No usable audio in {path}")
    return samples


def stereo(path, *, start_frame=0, frames=None):
    return read_pcm(path, rate=MIX_RATE, channels=2, start_frame=start_frame, frames=frames)


def wav(samples, subtype="FLOAT", *, rate=MIX_RATE):
    """默认导出浮点混音素材。保留原始 Take 时由调用方显式传声卡采样率。"""
    stream = io.BytesIO()
    sf.write(stream, samples, rate, format="WAV", subtype=subtype)
    return stream.getvalue()


def wav_bytes(samples):
    """浏览器预听保留原来的 16 位整数转换规则。"""
    return wav((np.clip(samples, -1., 1.) * 32767).astype("<i2"), "PCM_16", rate=ANALYSIS_RATE)


def read_take(path, expected_rate):
    """读回工作台保存的单声道录音。校验原始格式后再转换到混音采样率。"""
    samples, rate = sf.read(path, dtype="float32")
    if samples.ndim != 1 or rate != expected_rate:
        raise ValueError("录音格式与工程记录不符")
    return mono_pcm(samples, rate)


def mono_pcm(payload, rate):
    samples = np.frombuffer(payload, dtype="<f4")
    if not len(samples) or not np.isfinite(samples).all() or not 8000 <= rate <= 192000:
        raise ValueError("录音采样数据无效")
    if rate == MIX_RATE:
        return samples
    divisor = math.gcd(rate, MIX_RATE)
    return signal.resample_poly(samples, MIX_RATE//divisor, rate//divisor)

