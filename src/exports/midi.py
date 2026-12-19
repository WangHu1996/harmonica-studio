"""Build standard MIDI events for file export, playback and phrase practice."""
import io
import math

import mido

PPQ = 960
MIDI_SUBDIVISION = 8
DEFAULT_MIDI_PROGRAM = 22
HARMONICA_SYNTH = -1
# (General MIDI 编号, 音色名称, 试听采样是否循环延音)
MIDI_TONES = (
    (22, "口琴2", True), (0, "三角钢琴", False), (21, "手风琴", True),
    (24, "古典吉他", False), (40, "小提琴", True), (65, "中音萨克斯", True),
    (71, "单簧管", True), (73, "长笛", True),
)
# 单位是每拍八格。含常见附点，较长的音保留整拍或附点的标准写法。
MIDI_LENGTHS = (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128)


def midi_pitch(note):
    return int(note.get("backing_pitch", note["pitch"]))


def _ordered_grid(values, last):
    # 减去音符序号，把「每个音至少隔一格」转成单调拟合。
    # 合并相邻冲突块比把每次冲突都向后挤更能保留原有节奏位置。
    blocks = []
    for i, value in enumerate(values):
        blocks.append((value-i, 1))
        while len(blocks) > 1 and blocks[-2][0]/blocks[-2][1] > blocks[-1][0]/blocks[-1][1]:
            right, n = blocks.pop()
            left, m = blocks.pop()
            blocks.append((left+right, m+n))
    base = [max(0, min(last-len(values)+1, round(total/count)))
            for total, count in blocks for _ in range(count)]
    return [value+i for i, value in enumerate(base)]


def _separate_repeats(events, beat, step):
    """相邻同音之间留一点缝隙，让试听和导出都能听出重新起音；谱面时值不变。"""
    for a, b in zip(events, events[1:]):
        if a["pitch"] != b["pitch"] or b["start"] - a["end"] > .02:
            continue
        gap = min(.025, .2*(b["start"]-a["start"]))
        end = b["start"]-gap
        if end <= a["start"]+.02:
            continue
        a["end"] = end
        if "ticks" in a:
            a["ticks"] = max(1, round((end-a["start"])*PPQ/beat))
        else:
            a["length"] = max(1, round((end-a["start"])/step))
            a["end"] = a["start"]+a["length"]*step


def standard_midi(data, bpm, phase):
    """返回试听和导出共用的起音格、标准音长和音高。"""
    # 参考谱给出的拍位是精确时值，直接采用；其余工程才按拍格量化起音并猜音长。
    if data.get("rhythm_zero") is not None and all("beat_start" in n and "beats" in n for n in data["notes"]):
        beat = 60/bpm
        origin = float(data["rhythm_zero"])
        notes = data["notes"]
        events = []
        for i, note in enumerate(notes):
            tick = round(note["beat_start"]*PPQ)
            following = round(notes[i+1]["beat_start"]*PPQ)-tick if i+1<len(notes) else round(note["beats"]*PPQ)
            ticks = max(0, min(round(note["beats"]*PPQ), following))
            start = origin+tick*beat/PPQ
            events.append(dict(start=start, end=start+ticks*beat/PPQ, beats=ticks/PPQ,
                               tick=tick, ticks=ticks, pitch=midi_pitch(note)))
        _separate_repeats(events, beat, beat/MIDI_SUBDIVISION)
        return dict(origin=origin, beat_index=0, events=events, exact=True,
                    lead_beats=max(1, round(float(data.get("meter", 4)))))
    beat = 60 / bpm
    step = beat/MIDI_SUBDIVISION
    first_beat = phase % beat
    if min(first_beat, beat-first_beat) < 1e-7:
        first_beat = 0.
    subbeats = math.floor(first_beat/step+1e-7)
    origin = max(0., first_beat - subbeats*step)
    if origin < 1e-7:
        origin = 0.
    notes = data["notes"]
    slots = max(1, math.floor((data["duration"]-origin)/step+1e-7))
    if len(notes) > slots:
        raise ValueError("全曲的拍格不足以容纳所有音符，请先核对 BPM。")
    starts = _ordered_grid([(n["start"]-origin)/step for n in notes], slots-1)
    events = []
    for i, (note, tick) in enumerate(zip(notes, starts)):
        next_tick = starts[i+1] if i+1<len(starts) else slots
        space = next_tick-tick
        held = (note["end"]-note["start"])/step
        same_phrase = i+1<len(notes) and note["phrase"] == notes[i+1]["phrase"]
        rest = (notes[i+1]["start"]-note["end"])/beat if same_phrase else 0.
        # 句中以相邻起音的间隔为主。只有两拍以上的明确空白才按收音留休止。
        # 句尾据原有音长取最接近的标准值，且不能延伸到后一句的起点。
        wanted = space if same_phrase and rest < 2 else held
        length = min((n for n in MIDI_LENGTHS if n<=space), key=lambda n:(abs(n-wanted), n))
        start = origin+tick*step
        events.append(dict(start=start, end=start+length*step, beats=length/MIDI_SUBDIVISION,
                           grid=tick, length=length, pitch=midi_pitch(note)))
    _separate_repeats(events, beat, step)
    return dict(origin=origin, beat_index=subbeats, events=events)


def project_midi_bytes(data):
    return midi_bytes(data, 60 / data.get("beat_seconds", .5), data.get("beat_phase", 0.))


def midi_bytes(data, bpm, phase):
    """保留音轨零点。第一格前如有少量留白，以短速度段接到正常拍网格。"""
    plan = standard_midi(data, bpm, phase)
    step_ticks = PPQ//MIDI_SUBDIVISION
    lead = plan["origin"]
    exact = plan.get("exact", False)
    beat_index = plan["beat_index"]
    # 有谱面拍位时把前奏压缩成整数小节，之后每个小节线都落在整小节上。
    first_tick = plan["lead_beats"]*PPQ if exact and lead else (PPQ - beat_index*step_ticks if lead else 0)
    midi = mido.MidiFile(ticks_per_beat=PPQ)
    clock = midi.add_track("Tempo")
    if exact:
        clock.append(mido.MetaMessage("time_signature", numerator=max(1, round(float(data.get("meter", 4)))),
                                      denominator=4))
    if lead:
        clock.append(mido.MetaMessage("set_tempo", tempo=max(1, round(lead*1e6*PPQ/first_tick))))
    clock.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=first_tick))
    if exact:
        clock.append(mido.MetaMessage("marker", text="Bar 1"))
    else:
        clock.append(mido.MetaMessage("marker", text="First full beat", time=beat_index*step_ticks))
    part = midi.add_track("Harmonica")
    part.append(mido.Message("program_change", program=data.get("midi_program", DEFAULT_MIDI_PROGRAM)))
    last = 0
    for note in plan["events"]:
        if exact:
            start, end = first_tick + note["tick"], first_tick + note["tick"] + note["ticks"]
        else:
            start = first_tick + note["grid"]*step_ticks
            end = start + note["length"]*step_ticks
        pitch = note["pitch"]
        if not 0 <= pitch <= 127:
            raise ValueError("谱面音高超出 MIDI 可表示的范围。")
        part.append(mido.Message("note_on", note=pitch, velocity=82, time=start-last))
        part.append(mido.Message("note_off", note=pitch, time=end-start))
        last = end
    output = io.BytesIO()
    midi.save(file=output)
    return output.getvalue()

