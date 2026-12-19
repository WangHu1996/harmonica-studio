"""Local score-guided alignment from neural note attacks and spectral evidence."""
import numpy as np
from scipy import signal
from scipy.ndimage import maximum_filter1d, uniform_filter1d

from .features import beat_grid, difference_audio, model_features
from .pitch_only import BASE, STEP

try:
    from ._harmonica_native import path as _native_path
except ImportError:
    _native_path = None


# onsets 的一行对应 10 毫秒。返回递增的整数帧号，让后续算法只在候选起音处比较整份谱。
def _candidates(onsets, beat, phase, regular):
    length = len(onsets)
    last = length - 8  # note_times needs at least six frames after an attack
    peaks = signal.find_peaks(onsets.max(axis=1), distance=7, prominence=.12, height=.44)[0]
    if regular:
        step = beat / (2 * STEP)
        grid = np.arange((phase / STEP) % step, last + 1, step)
        ticks = np.rint(grid).astype(int)
        # 规则节拍下以半拍为网格，同时保留明显偏离网格的强起音，以容纳切分节奏。
        distance = abs((peaks - grid[0] + step / 2) % step - step / 2) if len(grid) else peaks
        peaks = peaks[(distance > max(7, step * .28)) & (onsets[peaks].max(axis=1) > .62)]
    else:
        # 节拍线索较弱时，用约 120 毫秒的均匀候选补充实测峰值，减少对固定节奏的依赖。
        ticks = np.arange(0, last + 1, 12)
    return np.unique(np.clip(np.r_[0, ticks, peaks], 0, last))


def _path(emission, holds, ticks, keys, shifts, trace=False):
    if _native_path is not None:
        return _native_path(np.ascontiguousarray(emission, dtype=np.float64),
                            np.ascontiguousarray(holds, dtype=np.float64),
                            np.ascontiguousarray(ticks, dtype=np.int64),
                            np.ascontiguousarray(keys, dtype=np.int64),
                            np.ascontiguousarray(shifts, dtype=np.int64), bool(trace))
    return _path_numpy(emission, holds, ticks, keys, shifts, trace)


def _path_numpy(emission, holds, ticks, keys, shifts, trace=False):
    """Maximise ordered note attacks; allow rests of any length between phrases."""
    candidates = np.arange(len(ticks))
    # prev 的行是候选时刻，列是整谱移调方案；每轮迭代消费一个谱音，强制保持原谱音序。
    prev = emission[ticks[:, None], keys[0] + shifts]
    links = []
    min_distance = np.searchsorted(ticks, ticks - 7, side="right") - 1
    for previous, current in zip(keys, keys[1:]):
        # 前缀最大值允许从较早的音跨过长休止；下方另对邻近候选计算持续发声的收益。
        prefix = np.maximum.accumulate(prev, axis=0)
        best = prefix[min_distance.clip(0)] - .9
        best[min_distance < 0] = -np.inf
        if trace:
            source = np.maximum.accumulate(np.where(prev[:, 0] == prefix[:, 0], candidates, 0))
            parent = source[min_distance.clip(0)]
        # holds 是逐音高的时间前缀和，两帧相减即可估计前一个音在这段间隔里是否一直在响。
        integral = holds[ticks[:, None], previous + shifts]
        for lag in range(1, min(18, len(ticks) - 1) + 1):
            elapsed = ticks[lag:] - ticks[:-lag]
            value = prev[:-lag] + np.clip(integral[lag:] - integral[:-lag], -.9, .75)
            value -= .0017 * np.maximum(elapsed[:, None] - 150, 0)
            value[elapsed < 7] = -np.inf
            if trace:
                take = value[:, 0] > best[lag:, 0]
                np.copyto(parent[lag:], candidates[:-lag], where=take)
            np.maximum(best[lag:], value, out=best[lag:])
        prev = best + emission[ticks[:, None], current + shifts]
        if trace:
            links.append(parent)
    # 首轮只取各移调的全曲最高分；确定移调后才为单列保存父指针，并回溯逐音起点。
    if not trace:
        return prev.max(axis=0)
    end = prev[:, 0].argmax()
    if not np.isfinite(prev[end, 0]):
        raise ValueError("Recording too short for the supplied score.")
    path = [end]
    for parent in reversed(links):
        path.append(parent[path[-1]])
    return ticks[path[::-1]]


def estimate(notes, original, backing, offset, features, requested_shift, bpm, earliest=0):
    wave = difference_audio(original, backing, offset) if offset is not None else original
    beat, phase, periodicity = beat_grid(original, bpm)
    model, attacks = model_features(wave, np.arange(len(features)) * STEP)
    # Basic Pitch 输出的第 0 列是 MIDI 21；谐波矩阵的第 0 列是 BASE。两种列编号需换算。
    keys = np.array([n["pitch"] - 21 for n in notes])
    shift_min = max(-36, BASE + 1 - min(keys) - 21)
    shift_max = min(36, BASE + features.shape[1] - 2 - max(keys) - 21)
    shifts = np.arange(shift_min, shift_max + 1)
    if requested_shift != "auto":
        shifts = shifts[shifts == int(requested_shift)]
    if not len(shifts):
        raise ValueError("Score and requested shift fall outside the supported melody register.")
    near = maximum_filter1d(attacks, 9, axis=0)
    frames = np.minimum(np.arange(len(model)) + 10, len(model)-1)
    sustain = uniform_filter1d(model, 14, axis=0)[frames]
    before = model[np.maximum(np.arange(len(model))-6, 0)]
    harmonic = np.clip(features / np.maximum(features.max(axis=1, keepdims=True), .01), 0, 1)
    # 融合起音附近的峰、随后持续发声的能量和起音前后的增量；随后把声学谐波证据加到对应音区。
    evidence = 1.9 * near + 1.65 * sustain + .85 * (sustain - before)
    band = slice(BASE-21, BASE-21+features.shape[1])
    evidence[:, band] += .30 * harmonic[frames]
    holds = np.vstack([np.zeros(model.shape[1]), np.cumsum(np.clip(model-.26, -.14, .16)*.028, axis=0)])
    regular = periodicity >= .30
    ticks = _candidates(attacks, beat, phase, regular)
    first = round(earliest / STEP)
    ticks = ticks[ticks >= first]
    if len(ticks) < len(notes):
        ticks = np.unique(np.r_[ticks, np.arange(first, len(model)-7, 7)])
    if len(ticks) < len(notes):
        raise ValueError("Too little recording remains after the detected instrumental intro.")
    scores = _path(evidence, holds, ticks, keys, shifts)
    choice = int(np.argmax(scores))
    shift = int(shifts[choice])
    path = _path(evidence, holds, ticks, keys, np.array([shift]), trace=True)
    anchors = []
    for i, (frame, pitch) in enumerate(zip(path, keys + shift)):
        lo = max(0, frame-5, (path[i-1]+frame)//2+1 if i else 0)
        hi = min(len(model)-7, frame+6, (frame+path[i+1])//2 if i+1<len(path) else len(model)-7)
        hi = max(lo+1, hi)
        j = lo + attacks[lo:hi, pitch].argmax()
        # 在局部找到同音高的起音峰，取峰位置与候选帧的中间值，避免一次弱测量大幅改变时间。
        t = int(round((frame+j)/2))
        t = max(t, anchors[-1][1]+7 if anchors else first)
        anchors.append((i+1, t))
    if anchors[-1][1] + 6 >= len(features):
        raise ValueError("The recording is too short to fit the score attacks.")
    return [(n, round(t*STEP,2)) for n,t in anchors], shift, beat, phase, periodicity

