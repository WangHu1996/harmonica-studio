"""正式录音与混音使用原始音频的时间轴。内部一律为 48 kHz 浮点采样。"""

import numpy as np
from scipy import signal

from .engine import AudioEngine, Track, monitor
from .pcm import MIX_RATE as RATE, mono_pcm, stereo, wav

PAD = .75
MIX_DEFAULTS = dict(voice=0., backing=-6., wet=15., decay=1.6, predelay=25., fade=30.,
                    realtime=0., low=0., mid=0., high=0., threshold=-18., ratio=1.)
LIMITS = dict(voice=(-60, 12), backing=(-60, 12), wet=(0, 100),
              decay=(.3, 5), predelay=(0, 150), fade=(5, 100), realtime=(0, 1),
              low=(-12, 12), mid=(-12, 12), high=(-12, 12), threshold=(-60, 0), ratio=(1, 12))


def settings(values):
    result = dict(MIX_DEFAULTS)
    for key, (low, high) in LIMITS.items():
        value = float(values.get(key, result[key]))
        if not low <= value <= high:
            raise ValueError("混音参数超出范围")
        result[key] = value
    return result


def impulse(config):
    """固定随机种子的立体声衰减脉冲，试听与文件渲染共用相同的房间响应。"""
    decay = config["decay"]
    rng = np.random.default_rng(27)
    t = np.arange(round(decay*RATE)) / RATE
    tail = rng.standard_normal((len(t), 2))
    tail = signal.sosfilt(signal.butter(2, [140, 6800], fs=RATE, btype="bandpass", output="sos"), tail, axis=0)
    tail *= (10**(-3*t/decay))[:, None]
    tail /= np.linalg.norm(tail, axis=0)
    return np.pad(tail.astype("float32"), ((round(config["predelay"]*.001*RATE), 0), (0, 0)))


def mix_gains(config):
    def gain(db):
        return 0. if db <= -60 else 10**(db/20)
    voice = gain(config["voice"])
    return dict(voice=voice, backing=gain(config["backing"]), wet=voice*config["wet"]/100)


def insert_settings(config):
    if not config.get("realtime"):
        return None
    if AudioEngine is None:
        raise ValueError("此工程使用实时效果，请安装 C++ 扩展或切回卷积混响。")
    return dict(config, level=1., wet=config["wet"]/100)


def mix_tracks(dry, backing, config, *, live=False):
    """预先算好单位增益的立体声混响返回。定位到任意帧仍带有该处应有的尾音。"""
    gains = mix_gains(config)
    tracks = dict(voice=Track(dry, gains["voice"]), backing=Track(backing, gains["backing"]))
    if insert_settings(config):
        return tracks
    if live or gains["wet"]:
        response = impulse(config)
        wet = np.empty((len(dry), 2), dtype=np.float32)
        for channel in range(2):
            wet[:, channel] = signal.oaconvolve(dry, response[:, channel])[:len(dry)]
        tracks["wet"] = Track(wet, gains["wet"])
    return tracks


def mixdown(dry, backing, config):
    tracks = mix_tracks(dry, backing, config)
    if AudioEngine is not None:
        mixer = AudioEngine(RATE, len(dry))
        for track in tracks.values():
            track.attach(mixer, RATE)
        if config.get("realtime"):
            monitor(mixer, insert_settings(config))
        result = mixer.render()
    else:
        result = np.zeros((len(dry), 2), dtype=np.float32)
        for track in tracks.values():
            samples = track.samples[:len(dry)]
            if samples.ndim == 1:
                samples = samples[:, None]
            result[:len(samples)] += samples*track.gain
    # 仅在可能削波时整体衰减，保留两轨相对音量和动态。
    peak = float(np.max(np.abs(result)))
    scale = min(1., .99/max(peak, 1e-8))
    return result * scale, scale


def splice_point(previous, current, left, right, shift, fade):
    """在两段共有的句间区域寻找安静处，用户可相对自动位置前后微调。"""
    lo = max(previous["start"], current["start"])
    hi = min(previous["end"], current["end"])
    if lo >= hi:
        return None
    middle = (left+right)//2
    begin = max(lo, left-round(.06*RATE), middle-round(.35*RATE))
    end = min(hi, right+round(.06*RATE), middle+round(.35*RATE))
    cut = middle
    if begin < end:
        def cost(i):
            value = 0.
            for part in (previous, current):
                a = max(lo, i-fade//2)-part["start"]
                b = min(hi, i+fade//2)-part["start"]
                value += float(np.mean(part["samples"][a:b]**2))
            return value, abs(i-middle)
        cut = min(range(begin, end, max(1, RATE//200)), key=cost)
    return max(lo, min(hi, cut+round(shift*RATE/1000)))


def assemble(length, phrases, choices, load, config):
    """连续乐句采用同一条录音时保留原始连奏。不同录音才在交界处交叉淡化。"""
    groups = []
    for i, phrase in enumerate(phrases):
        choice = choices.get(str(phrase["id"]))
        if not choice:
            continue
        if groups and groups[-1]["last"] == i-1 and groups[-1]["take"] == choice["take"]:
            groups[-1]["last"] = i
        else:
            groups.append(dict(first=i, last=i, take=choice["take"], shift=choice.get("shift", 0)))
    if not groups:
        raise ValueError("请先确认至少一句录音")
    result = np.zeros(length, dtype=np.float32)
    fade = round(config["fade"]*RATE/1000)
    previous = None
    cuts = {}
    for group in groups:
        i, j = group["first"], group["last"]
        first = round(phrases[i]["start"]*RATE)
        last = round(phrases[j]["end"]*RATE)
        # 未确认的乐句留白。保留少量句前呼吸与句尾余音，避免混入相邻的其他乐句。
        lo = max(0, first-round(.55*RATE))
        hi = min(length, last+round(.55*RATE))
        if i:
            neighbor = phrases[i-1]
            overlap = min(.55, (neighbor["end"]-neighbor["start"])/2) if str(neighbor["id"]) in choices else 0
            lo = max(lo, round((neighbor["end"]-overlap)*RATE))
        if j+1 < len(phrases):
            neighbor = phrases[j+1]
            overlap = min(.55, (neighbor["end"]-neighbor["start"])/2) if str(neighbor["id"]) in choices else 0
            hi = min(hi, round((neighbor["start"]+overlap)*RATE))
        samples, origin = load(group["take"])
        lo, hi = max(lo, origin), min(hi, origin+len(samples))
        if hi <= lo:
            raise ValueError("录音与乐句没有重叠，请检查延迟设置")
        part = dict(start=lo, end=hi, samples=samples[lo-origin:hi-origin].copy(), last=j)
        part["fade_in"] = min(fade//2, (hi-lo)//3)
        if previous:
            left = round(phrases[previous["last"]]["end"]*RATE)
            cut = splice_point(previous, part, left, first, group["shift"], fade)
            if cut is not None:
                begin = max(lo, previous["start"])
                end = min(hi, previous["end"])
                width = min(fade, end-begin, (previous["end"]-previous["start"])//2)
                a = max(begin, min(end-width, cut-width//2))
                b = a+width
                previous["end"] = b
                part["samples"] = part["samples"][a-lo:]
                part["start"] = a
                part["fade_in"] = b-a
                cuts[str(phrases[i]["id"])] = (a+b)/(2*RATE)
            write_part(result, previous, part["fade_in"] if cut is not None else fade//2)
        previous = part
    write_part(result, previous, fade//2)
    return result, cuts


def write_part(result, part, fade_out):
    start, end = part["start"], part["end"]
    clip = part["samples"][:end-start]
    for edge, count in ((clip, part["fade_in"]), (clip[::-1], fade_out)):
        size = min(count, len(clip)//2)
        if size:
            edge[:size] *= np.linspace(0, 1, size, dtype=np.float32)
    result[start:end] += clip

