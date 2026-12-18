"""Prepare aligned recordings and WAV playback for the timing editor."""
import io
import math
import wave

import numpy as np

from .alignment import RATE, audio_features, mapping, pitch_shift, transpose
from .pitch_only import decode

LISTEN_RATE = RATE


def _warp(samples, source, target):
    # DTW 的两边都可以有平台。取同一目标时刻对应的源区间中点。
    unique, first, count = np.unique(target, return_index=True, return_counts=True)
    mids = (source[first] + source[first + count - 1]) * .5
    origin = max(0, math.ceil(unique[0] * RATE))
    end = math.floor(unique[-1] * RATE)
    if end <= origin:
        raise ValueError("原曲和伴奏的时间映射没有有效重叠。")

    # 波形相似叠接（WSOLA）。在映射位置附近找与上一窗尾部最接近的波形，
    # 再交叉淡化。这样变化的是局部速度，单个窗口内的采样率和音高照旧。
    hop = RATE // 50
    search = RATE // 80
    length = end - origin
    padded = np.pad(samples, (hop + search, 2 * hop + search))
    result = np.empty(length + hop, dtype=np.float32)
    fade = np.linspace(0, 1, hop, endpoint=False, dtype=np.float32)
    tail = None
    steps = np.arange(0, length, hop)
    expected = np.rint(np.interp((steps + origin) / RATE, unique, mids) * RATE).astype(int)
    for output, center in zip(steps, expected):
        nominal = int(np.clip(center, 0, len(samples)-1)) + hop + search
        start = nominal
        if tail is not None and np.dot(tail, tail) > 1e-8:
            region = padded[nominal-search:nominal+search+hop]
            power = np.r_[0., np.cumsum(region.astype(float)**2)]
            strength = np.correlate(region, tail, mode="valid") / np.sqrt(
                np.maximum(power[hop:] - power[:-hop], 1e-8) * np.dot(tail, tail))
            strength -= .12 * abs(np.arange(len(strength)) - search) / search
            start += int(strength.argmax()) - search
        clip = padded[start:start + 2*hop]
        result[output:output+hop] = clip[:hop] if tail is None else clip[:hop]*fade + tail*(1-fade)
        tail = clip[hop:]
    return origin / RATE, result[:length]


def practice_backing(path, speed):
    """口琴慢练时拉长伴奏，保留原调，便于按同一张谱吹奏。"""
    samples = decode(path)
    source = np.array([0., len(samples) / RATE])
    _, stretched = _warp(samples, source, source/speed)
    return wav_bytes(stretched)


def audio_for_review(data, original, backing):
    """返回可播放波形与其零点在成片音轨中的位置。浏览器只播放重叠区。"""
    soundtrack = decode(backing)
    if not original.is_file():
        raise ValueError(f"找不到原曲：{original}")
    if original.samefile(backing):
        return soundtrack, None, 0., "single"
    raw = decode(original)
    relation = data.get("original_to_backing_map")
    if relation is not None:
        origin, aligned = _warp(raw, *map(np.asarray, relation))
        return soundtrack, aligned, origin, "warp"
    delta = data.get("common_offset_seconds")
    if delta is not None:
        return soundtrack, raw, float(delta), "offset"
    # 没有缓存的对齐结果时，直接从两条音轨重新对齐。
    source, _ = audio_features(original)
    target, _ = audio_features(backing)
    shift = pitch_shift("auto", source, target)
    relation = mapping(transpose(source, shift), target)
    origin, aligned = _warp(raw, *relation)
    return soundtrack, aligned, origin, "warp"


def playback_grid(data, soundtrack):
    beat = data.get("beat_seconds", .5)
    phase = data.get("beat_phase")
    if phase is None:
        try:
            from .features import beat_grid
            _, phase, _ = beat_grid(soundtrack, 60 / beat)
        except ImportError:
            phase = 0.
    return {"bpm": 60 / beat, "phase": phase % beat if "beat_phase" not in data else phase,
            "adjustment": data.get("review_sync_seconds", 0.)}


def wav_bytes(samples):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, LISTEN_RATE, 0, "NONE", "PCM"))
        wav.writeframes((np.clip(samples, -1., 1.) * 32767).astype("<i2").tobytes())
    return stream.getvalue()
