"""无谱模式。先在原曲时间轴提取单声部，创建工程时再转换到伴奏时间轴。"""
import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks

from .alignment import RATE, audio_features, mapping, pitch_shift, transpose
from .features import beat_grid, difference_audio, model_features
from .pitch_only import STEP, shared_offset
from .pcm import decode
from .quantize import quantize


def label(pitch):
    octave, key = divmod(pitch-60, 12)
    left, right = ("(", ")") if octave < 0 else ("[", "]")
    names = ("1", "#1", "2", "#2", "3", "4", "#4", "5", "#5", "6", "#6", "7")
    return left*abs(octave) + names[key] + right*abs(octave)


def melody_path(frames, attacks, low, high):
    """Viterbi 选择单音或休止。惩罚突然的大跳，明显起音时允许更换音高。"""
    band = slice(low-21, high-20)
    energy = uniform_filter1d(frames[:, band], 5, axis=0)
    onset = attacks[:, band]
    keys = np.arange(low, high+1)
    count = len(keys)
    # 最后一列为静音。用独立的休止状态避免在句内换气处强行填音。
    cost = np.full((count+1, count+1), .75)
    cost[:count, :count] = 1.35 + .075*np.abs(keys[:, None]-keys)
    np.fill_diagonal(cost, 0)
    emission = np.column_stack((energy-.24+.14*onset, np.zeros(len(energy))))
    source = np.zeros_like(emission, dtype=np.int16)
    scores = emission[0]
    for i in range(1, len(energy)):
        transition = scores[:, None]-cost
        transition[:, :count] += np.minimum(.7, onset[i])[None, :]
        transition[np.arange(count), np.arange(count)] -= np.minimum(.7, onset[i])
        source[i] = transition.argmax(axis=0)
        scores = transition.max(axis=0)+emission[i]
    path = np.empty(len(energy), dtype=int)
    path[-1] = scores.argmax()
    for i in range(len(path)-1, 0, -1):
        path[i-1] = source[i, path[i]]
    edges = np.r_[0, np.flatnonzero(np.diff(path))+1, len(path)]
    for a, b in zip(edges, edges[1:]):
        key = path[a]
        if key == count or b-a < 6:
            continue
        # 持续同音只有出现独立起音峰才拆开，防止把颤音切成很多短音。
        peaks, _ = find_peaks(onset[a:b, key], height=.62, prominence=.34, distance=12)
        cuts = [a, *(a+p for p in peaks if 10 <= p <= b-a-8), b]
        for start, end in zip(cuts, cuts[1:]):
            yield int(start), int(end), int(keys[key])


class Song:
    def __init__(self, original, backing):
        self.original = original
        self.backing = backing
        self.wave = decode(original)
        self.single = original.samefile(backing)
        self.target = self.wave if self.single else decode(backing)
        self.offset = 0 if self.single else shared_offset(self.wave, self.target)
        self.duration = len(self.wave)/RATE

    def recognize(self, start, end, low, high, cancel):
        # 取少量前后文，减少模型在窗边漏掉首音的情况。输出仍严格裁在手工边界内。
        a = max(0, round((start-.4)*RATE))
        b = min(len(self.wave), round((end+.4)*RATE))
        wave = self.wave[a:b]
        if cancel and not self.single and self.offset is not None:
            left = max(0, a+self.offset)
            right = max(left, b+self.offset)
            if left < len(self.target) and right>left:
                wave = difference_audio(wave, self.target[left:right], a+self.offset-left)
        if np.max(np.abs(wave)) < .0001:
            return []
        times = np.arange(0, len(wave)/RATE, STEP)
        frame, onset = model_features(wave, times)
        notes = []
        for first, last, pitch in melody_path(frame, onset, low, high):
            x = round(max(start, a/RATE+first*STEP), 4)
            y = round(min(end, a/RATE+last*STEP), 4)
            if y-x >= .055:
                notes.append(dict(start=x, end=y, pitch=pitch))
        return notes

    def project(self, phrases, bpm=None, snap=True):
        beat, phase, _ = beat_grid(self.target, bpm)
        phase %= beat
        duration = len(self.target)/RATE
        data = dict(duration=duration, beat_seconds=beat, beat_phase=phase, rhythm_zero=phase,
                    source_shift=0, meter=4, calibrated=False, calibrated_phrases=[], notes=[])
        shift = 0
        if self.offset is not None:
            data["common_offset_seconds"] = self.offset/RATE
            def convert(t):
                return t+self.offset/RATE
        else:
            # 不同剪辑或不同调的伴奏，沿用有谱流程中的音级特征对齐。
            original, _ = audio_features(self.original)
            target, _ = audio_features(self.backing)
            shift = pitch_shift("auto", original, target)
            relation = mapping(transpose(original, shift), target)
            data["original_to_backing_map"] = [axis.tolist() for axis in relation]
            def convert(t):
                return float(np.interp(t, *relation))

        for i, phrase in enumerate(phrases, 1):
            if not phrase["notes"]:
                raise ValueError(f"第 {i} 句还没有旋律，请先识别或手工补音。")
            for note in phrase["notes"]:
                start = round(convert(note["start"]), 4)
                end = round(convert(note["end"]), 4)
                if start < 0 or end > duration+.0001 or end-start < .015:
                    raise ValueError(f"第 {i} 句超出伴奏重叠范围或无法对齐，请检查音轨，或用原曲作伴奏。")
                pitch = note["pitch"]+shift
                data["notes"].append(dict(start=start, end=min(end, duration), pitch=pitch,
                                          label=label(pitch), phrase=i))
        if snap:
            quantize(data["notes"], beat, phase)
        for note in data["notes"]:
            note["start"] = max(0., note["start"])
            note["end"] = min(duration, note["end"])
            if note["end"]-note["start"] < .01:
                raise ValueError("音符超出拍网格范围，请取消吸附后再创建。")
            note["beat_start"] = round((note["start"]-phase)/beat, 6)
            note["beats"] = round((note["end"]-note["start"])/beat, 6)
        data["intro_seconds"] = max(0., round(3*beat-data["notes"][0]["start"], 2))
        return data
