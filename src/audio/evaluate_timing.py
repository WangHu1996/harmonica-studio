"""用完成校准的歌曲留一验证。默认只读工程，显式 --save-profile 才写统计文件。"""
from copy import deepcopy
import io
from types import SimpleNamespace

import mido
import numpy as np

from core.project import calibration_state, read_project
from core.media import resolve_inputs
from core.store import write_json
from exports.midi import midi_bytes

from .pitch_only import align_recordings
from .quantize import quantize
from .rhythm_prior import apply_profile, fit_profile


def midi_notes(blob):
    """用 MIDI 的实际速度事件换算秒，保留前奏及同音重新起音的间隔。"""
    clock = 0.
    active, result = {}, []
    for msg in mido.MidiFile(file=io.BytesIO(blob)):
        clock += msg.time
        if msg.type == "note_on" and msg.velocity:
            active[msg.channel, msg.note] = clock
        elif msg.type in ("note_on", "note_off"):
            start = active.pop((msg.channel, msg.note))
            result.append((msg.note, start, clock))
    return result


def f1(predicted, target, check_end=False, tolerance=.05):
    """每个同音高分组求最多的一对一有序匹配，漏音和多音都进 F1 分母。"""
    count = 0
    for pitch in {n[0] for n in target}:
        pred = [n for n in predicted if n[0] == pitch]
        gold = [n for n in target if n[0] == pitch]
        previous = [0] * (len(gold) + 1)
        for _, start, end in pred:
            row = [0]
            for j, (_, onset, offset) in enumerate(gold):
                match = abs(start-onset) <= tolerance and (not check_end or abs(end-offset) <= tolerance)
                row.append(max(previous[j+1], row[-1], previous[j] + int(match)))
            previous = row
        count += previous[-1]
    return 2 * count / (len(predicted) + len(target))


def export(data):
    return midi_bytes(data, 60 / data["beat_seconds"], data.get("beat_phase", 0.))


def samples(folder):
    result = []
    # 新库按分类/歌曲入库，旧库可能把定稿单独存放在 out 或自动出谱。
    from core.project import source_dir, output_dir
    seen = set()
    for doc in sorted(folder.rglob("notes.json")):
        if any(part.lower() in {"backups", "recordings", ".git", ".venv"} for part in doc.relative_to(folder).parts):
            continue
        song = source_dir(doc.resolve())
        if output_dir(song, "") != doc.parent.resolve() or not doc.with_name("melody.mid").is_file():
            continue
        data = read_project(doc)
        if not calibration_state(data)[2]:
            continue
        gold = midi_notes(doc.with_name("melody.mid").read_bytes())
        if gold != midi_notes(export(data)):
            raise ValueError(f"{doc.parent} 的 MIDI 与校准工程不同，请确认哪份是定稿。")
        signature = tuple(gold)
        if signature not in seen:
            seen.add(signature)
            result.append((song, data, gold))
    return result


def timing_inputs(folder):
    # 与 auto 共用素材发现与声学对齐，关闭最后一步量化，两个方法共享同一次预测。
    args = SimpleNamespace(folder=folder, original=None, backing=None, score=None, background=None,
                           do="C4", score_on_original=False, source_shift="auto", bpm=None,
                           backing_shift="auto", quantize=False)
    args.score, args.original, args.backing, _ = resolve_inputs(args)
    args.same_timeline = args.original == args.backing
    return args


def fresh_timing(folder):
    return align_recordings(timing_inputs(folder), {}, automatic=True)


def compare(raw, strength, gold, profile):
    beat, phase = raw["beat_seconds"], raw["beat_phase"]
    results = []
    for learned in (False, True):
        data = deepcopy(raw)
        applied = learned and apply_profile(data["notes"], beat, phase, data["duration"], strength, profile)
        if not applied:
            quantize(data["notes"], beat, phase)
        data.update(rhythm_zero=round(phase, 4), meter=4.)
        pred = midi_notes(export(data))
        results.append([f1(pred, gold), f1(pred, gold, check_end=True)])
    return results


def evaluate_folder(root, save_profile=None):
    songs = samples(root)
    if len(songs) < 2:
        raise ValueError("留一验证至少需要两首已校准歌曲")
    rows = []
    for i, (folder, _, gold) in enumerate(songs):
        profile = fit_profile([d for j, (_, d, _) in enumerate(songs) if j != i])
        try:
            args = timing_inputs(folder)
        except (ValueError, FileNotFoundError) as exc:
            print(f"{folder.name} 跳过有谱评估，仍参与节奏统计。{exc}", flush=True)
            continue
        raw, strength = align_recordings(args, {}, automatic=True)
        old, new = compare(raw, strength, gold, profile)
        rows.append([*old, *new])
        print(f"{folder.name} ({len(gold)} 音) 起音 {old[0]:.1%} -> {new[0]:.1%}，"
              f"起止同时命中 {old[1]:.1%} -> {new[1]:.1%}", flush=True)
    print(f"已校准定稿 {len(songs)} 首，完成有谱评估 {len(rows)} 首。")
    if rows:
        old_start, old_both, new_start, new_both = np.mean(rows, axis=0)
        print(f"逐曲平均 F1（±50 ms） 起音 {old_start:.1%} -> {new_start:.1%}，"
          f"起止同时命中 {old_both:.1%} -> {new_both:.1%}")
    if save_profile:
        profile = fit_profile([d for _, d, _ in songs])
        write_json(save_profile, profile)
