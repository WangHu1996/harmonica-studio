"""将 MIDI、点击和扒谱参考音预渲染成 PCM 轨。无需在声卡线程内加载音色或分配内存。"""
from functools import lru_cache

import numpy as np

from exports.midi import HARMONICA_SYNTH, MIDI_TONES
from .pcm import MIX_RATE as RATE, read_pcm


@lru_cache(maxsize=3)
def _bank(path):
    return read_pcm(path, rate=RATE, channels=1)


def melody(events, start, seconds, speed, program, folder, *, preserve=False, plain=False):
    """复用网页音色的分区、循环段和起落音包络。选区从长音中间开始时保留采样偏移。"""
    sustain = dict((p, loop) for p, _, loop in MIDI_TONES)
    bank = None
    if program != HARMONICA_SYNTH:
        if program not in sustain:
            raise ValueError("未知的 MIDI 音色")
        bank = _bank(folder / f"{program}.mp3")
    result = np.zeros(round(seconds*RATE), dtype=np.float32)
    if len(events) > 4000:
        raise ValueError("试听音符过多")
    budget = 4*len(result)
    for n in events:
        begin, end, pitch = float(n["start"]), float(n["end"]), int(n["pitch"])
        if not 0 <= pitch <= 127 or not np.isfinite([begin, end]).all():
            raise ValueError("无效的试听音符")
        a = max(0, round((begin-start)*RATE/speed))
        b = min(len(result), round((end-start)*RATE/speed))
        if b <= a:
            continue
        budget -= b-a
        if budget < 0 or b-a > 120*RATE:
            raise ValueError("音符过长或重叠过多")
        t = np.arange(b-a)/RATE
        factor = 1. if preserve else speed
        duration = len(t)/RATE
        if bank is None:
            phase = t * 440 * 2**((pitch-69)/12) * factor
            triangle = 1 - 4*np.abs((phase+.25) % 1 - .5)
            wave = .18*triangle if plain else .31*triangle+.075*np.sin(4*np.pi*phase)
            attack, release = min(.012, duration*.35), min(.04, duration*.30)
        else:
            octave = max(0, min(7, int(np.floor((pitch-24)/12+.5))))
            ratio = 2**((pitch-24-12*octave)/12)
            offset = (max(0., start-begin) + t*factor)*ratio
            if sustain[program]:
                repeat = offset >= 1.65
                offset[repeat] = .65+(offset[repeat]-.65) % 1.
            else:
                count = np.searchsorted(offset, 2.)
                if not count:
                    continue
                b, t, offset = a+count, t[:count], offset[:count]
                duration = len(t)/RATE
            pos = (2*octave+offset)*RATE
            i = np.minimum(pos.astype(int), len(bank)-2)
            wave = .86*(bank[i]+(bank[i+1]-bank[i])*(pos-i))
            attack, release = min(.006, duration/4), min(.04, duration/3)
        result[a:b] += wave*np.minimum(1., np.minimum(t/attack, (duration-t)/release))
    return result


def metronome(start, seconds, speed, beat, phase):
    if not .1 <= beat <= 10 or not np.isfinite(phase):
        raise ValueError("节拍参数无效")
    result = np.zeros(round(seconds*RATE), dtype=np.float32)
    t = np.arange(round(.035*RATE))/RATE
    tick = .22*np.sin(2*np.pi*1175*t)*np.minimum(1., np.minimum(t/.012, (.035-t)/.0105))
    first = phase+np.ceil((start-phase)/beat-1e-6)*beat
    for stamp in np.arange(first, start+seconds*speed, beat):
        a = max(0, round((stamp-start)*RATE/speed))
        if a < len(result):
            result[a:a+len(t)] += tick[:len(result)-a]
    return result


def keyboard(program, folder, speed):
    if program == HARMONICA_SYNTH:
        return np.empty(0, dtype="float32"), False, speed
    loops = {p: loop for p, _, loop in MIDI_TONES}
    if program not in loops:
        raise ValueError("未知的键盘音色")
    return _bank(folder / f"{program}.mp3"), bool(loops[program]), speed
