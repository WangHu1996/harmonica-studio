"""Offline pitch-class alignment. All feature indices refer to frame centres."""

import numpy as np

from .pcm import ANALYSIS_RATE as RATE, decode

# 分析前统一解码为 16 kHz 单声道。相邻色度帧间隔 640 个采样点，即 40 毫秒。
HOP = 640
STEP = HOP / RATE


def audio_features(path):
    audio = decode(path, minimum=HOP * 4)
    size = 4096
    padded = np.pad(audio, (size // 2, size // 2))
    frames = np.lib.stride_tricks.sliding_window_view(padded, size)[::HOP]
    freq = np.fft.rfftfreq(size, 1 / RATE)
    bins = np.flatnonzero((freq >= 55) & (freq <= 3200))
    # 将频率换成 MIDI 音高并对 12 取余。同音名的不同八度累加到同一列，便于比较不同编配。
    classes = np.rint(69 + 12 * np.log2(freq[bins] / 440)).astype(int) % 12
    window = np.hanning(size)
    chroma = np.zeros((len(frames), 12), dtype=np.float32)
    for i in range(0, len(frames), 192):
        spectrum = np.abs(np.fft.rfft(frames[i:i + 192] * window))
        peaks = (spectrum[:, bins] > spectrum[:, bins - 1]) & (spectrum[:, bins] >= spectrum[:, bins + 1])
        weights = peaks * spectrum[:, bins] ** 0.75
        for pc in range(12):
            chroma[i:i + len(spectrum), pc] = weights[:, classes == pc].sum(axis=1)
    return normalize(chroma), len(audio) / RATE


# 每帧单位化，减少音量差异的影响；额外一列标记静音，让两段留白也能互相对应。
def normalize(chroma):
    norms = np.linalg.norm(chroma, axis=1)
    if norms.max() <= 0:
        raise ValueError("No pitched content found.")
    silent = norms < norms.max() * 0.008
    chroma = chroma / np.maximum(norms[:, None], 1e-10)
    chroma[silent] = 0
    return np.column_stack((chroma, silent)).astype(np.float32)


# 移调只循环移动前十二列音级能量，最后的静音标志保持原位置。
def transpose(features, semitones):
    return np.column_stack((np.roll(features[:, :12], semitones, axis=1), features[:, 12]))


def pitch_shift(value, x, y):
    if value != "auto":
        return int(value)
    # 在缩短的时间轴上尝试十二种移调，按对齐代价选优。仅凭色度可判别调性差，无法区分相差整八度的旋律。
    stride = max(5, int(np.ceil(max(len(x), len(y)) / 200)))
    def reduced(f):
        idx = np.arange(0, len(f), stride)
        pooled = np.add.reduceat(f, idx, axis=0)
        return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-8)
    source, target = reduced(x), reduced(y)
    if min(len(source), len(target)) < 3:
        return 0
    choices = []
    for shift in range(-5, 7):
        rolled = transpose(source, shift)
        pairs = path(rolled, target, True, True)
        distance = 1 - (rolled[pairs[:, 0]] * target[pairs[:, 1]]).sum(axis=1)
        steps = np.diff(pairs, axis=0)
        penalty = 0.24 * np.sum(steps.sum(axis=1) == 1)
        choices.append(((distance.sum() + penalty) / len(source), abs(shift), shift))
    return min(choices)[2]


def path(x, y, open_left, open_right):
    # 动态时间规整（DTW）的横、纵步允许两段音乐在同一音上停留不同帧数；对角步表示一起前进。
    # 前缀最小值用于一次求出整行的横向候选，pointers 保存回溯方向。
    cost = np.clip(1 - np.einsum("ik,jk->ij", x, y), 0, 1)
    gap = 0.24
    prev = cost[0].astype(float) if open_left else np.cumsum(cost[0] + gap, dtype=float) - gap
    pointers = np.zeros(cost.shape, dtype=np.uint8)
    if not open_left:
        pointers[0, 1:] = 2
    for i in range(1, len(x)):
        diag = np.r_[np.inf, prev[:-1]]
        up = prev + gap
        base = np.minimum(diag, up) + cost[i]
        prefix = np.cumsum(cost[i] + gap, dtype=float)
        row = prefix + np.minimum.accumulate(base - prefix)
        pointers[i] = np.where(row < base - 1e-8, 2, np.where(up < diag, 1, 0))
        prev = row
    i, j = len(x) - 1, int(prev.argmin()) if open_right else len(y) - 1
    pairs = [(i, j)]
    while i or (j and not open_left):
        move = pointers[i, j]
        i -= int(move != 2)
        j -= int(move != 1)
        pairs.append((i, j))
    return np.asarray(pairs[::-1])


# 一个源帧可能经过多个目标帧，取目标区间的中点，把整条路径压缩成可插值的映射。
def frame_map(pairs):
    rows, first, count = np.unique(pairs[:, 0], return_index=True, return_counts=True)
    return rows, (pairs[first, 1] + pairs[first + count - 1, 1]) * 0.5


def segment(x, y, open_left, open_right):
    # 距离矩阵规模较大时先降采样找粗路径，再沿粗路径分段用原始分辨率细对齐。
    if len(x) * len(y) <= 900_000:
        return path(x, y, open_left, open_right)
    stride = max(5, int(np.ceil(max(len(x), len(y)) / 1200)))
    ix = np.unique(np.r_[np.arange(0, len(x), stride), len(x) - 1])
    iy = np.unique(np.r_[np.arange(0, len(y), stride), len(y) - 1])
    coarse = path(x[ix], y[iy], open_left, open_right)
    rows, cols = frame_map(coarse)
    cuts = np.r_[np.arange(0, len(x) - 1, 200), len(x) - 1]
    targets = np.interp(cuts, ix[rows], np.interp(cols, np.arange(len(iy)), iy)).round().astype(int)
    targets[0] = max(0, targets[0] - 2 * stride) if open_left else 0
    targets[-1] = min(len(y) - 1, targets[-1] + 2 * stride) if open_right else len(y) - 1
    pieces = []
    for k, (a, b) in enumerate(zip(cuts, cuts[1:])):
        c, d = targets[k:k + 2]
        p = path(x[a:b + 1], y[c:d + 1], open_left and k == 0, open_right and k == len(cuts) - 2)
        pieces.append(p + [a, c])
    return np.vstack(pieces)


def mapping(x, y, anchors=(), origin=0.0):
    """Return a monotone seconds map. Anchors are pairs of absolute seconds."""
    fixed = []
    # 外部锚点用绝对秒数。先减源侧 origin，再转为帧号；两侧都必须严格递增。
    for a, b in anchors:
        i, j = round((a - origin) / STEP), round(b / STEP)
        if not (0 <= i < len(x) and 0 <= j < len(y)):
            raise ValueError(f"Anchor outside audio/score range: {[a, b]}")
        if fixed and (i <= fixed[-1][0] or j <= fixed[-1][1]):
            raise ValueError("Anchors must increase strictly on both timelines.")
        fixed.append((i, j))
    left = not fixed or fixed[0][0] != 0
    right = not fixed or fixed[-1][0] != len(x) - 1
    bounds = ([(0, 0)] if left else []) + fixed + ([(len(x) - 1, len(y) - 1)] if right else [])
    pieces = []
    for k, ((a, c), (b, d)) in enumerate(zip(bounds, bounds[1:])):
        p = segment(x[a:b + 1], y[c:d + 1], left and k == 0, right and k == len(bounds) - 2)
        pieces.append(p + [a, c])
    if not pieces:
        raise ValueError("Alignment needs a longer source segment.")
    pairs = np.vstack(pieces)
    rows, cols = frame_map(pairs)
    for i, j in fixed:
        cols[i] = j
    # 将路径及人工锚点合并为单调不减的秒数表，调用方用 np.interp 映射任意音符边界。
    cols = np.maximum.accumulate(cols)
    return rows * STEP + origin, cols * STEP
