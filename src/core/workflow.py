"""One-folder workflow for printed harmonica scores."""
import argparse
import csv
import io
import json
import math
import os
from pathlib import Path
import time

from audio.pitch_only import align_recordings
from exports.midi import project_midi_bytes
from exports.subtitles import badge_event, make_ass, video

from . import render_settings
from .media import (AUDIO, IMAGES, VIDEOS, STYLE_PREVIEW, project_media, recording_files,
                    resolve_inputs as _assets, score_candidates, score_title_warning)
from .project import FORMAT_VERSION, calibration_state, compact_project, output_dir, read_project
# 保留既有脚本使用的 workflow 接口，实际实现统一由 store 提供。
from .store import (atomic_output, backup_midi_project, check_midi_generation, fingerprint as _fingerprint,
                    project_lock, save_midi_project, write_binary, write_json, write_project)
# 渲染设置（layout/样式/视频几何）从 render.json 读取；这里重新导出以兼容既有调用。
from .render_settings import LAYOUT, STYLES


# 向主程序注册 auto 和 review；生成工程与人工校时可以分两次运行。
def _slug(name):
    # 歌名会进文件名：去掉 Windows 不允许的字符，空名回退到“未命名”。
    text = "".join(c for c in str(name) if c not in '\\/:*?"<>|').strip()
    return text or "未命名"


LOG_PATH = [None]


def _log(text):
    path = LOG_PATH[0]
    if path is None:
        return
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{time.strftime('%H:%M:%S')}] {text}\n")
    except OSError:
        pass


def _progress(percent, text=""):
    # 网页工作台按行读取这段进度；同时写进工程的 run.log。
    _log(f"{int(percent)}% {text}".rstrip())
    print(f"PROGRESS {int(percent)} {text}".rstrip(), flush=True)


def register(commands):
    auto = commands.add_parser("auto", help="song folder -> timed compact score and video, offline")
    auto.add_argument("folder", type=Path)
    auto.add_argument("--out", type=Path, help="default: existing project directory or the song folder")
    for key in ("score", "original", "backing", "background"):
        auto.add_argument("--" + key, type=Path, help="input path, relative to song folder or absolute")
    auto.add_argument("--no-quantize", action="store_true", help="keep raw audio timing instead of snapping to the beat grid")
    auto.add_argument("--no-video", action="store_true", help="export timing, ASS and MIDI only")
    auto.add_argument("--background-video", type=Path, help="looping video used as the background")
    auto.add_argument("--alpha", action="store_true", help="also export score_alpha.mov (ProRes 4444 + alpha)")
    auto.add_argument("--alpha-preview", action="store_true", help="also export score_alpha.webm (VP9 + alpha)")
    auto.add_argument("--alpha-png", action="store_true", help="also export a PNG sequence with alpha")
    auto.add_argument("--record", type=Path, help="recording used as the audio for the recording video")
    auto.add_argument("--title", help="song name used in output file names (default: folder name)")
    # 渲染参数默认都不写进 argv（None）：未指定时沿用 render.json 里的值，再回退到代码默认。
    auto.add_argument("--style", choices=tuple(STYLES), help="layout preset (saved to render.json)")
    auto.add_argument("--font-size", type=int, help="override the score font size")
    auto.add_argument("--fps", type=int, help="video frame rate (default 30)")
    auto.add_argument("--size", help="video size like 1920x1080 or 3840x2160")
    auto.add_argument("--badge", action="store_true", default=None, help="keep a BPM/key badge on screen")
    auto.add_argument("--no-badge", dest="badge", action="store_false", help="turn the BPM/key badge off")
    auto.add_argument("--all", action="store_true", help="also export the jianpu PDF and the PNG sequence")
    auto.add_argument("--export", help="comma list: jianpu,video,record,alpha")
    auto.add_argument("--fit", choices=("cover", "contain", "stretch", "blur", "tile",
                             "铺满（裁切）", "完整（黑边）", "拉伸", "模糊铺底", "平铺"),
                      help="how the background image fills the frame")
    auto.add_argument("--reanalyze", action="store_true", help="recompute an automatic project without manual edits")
    auto.add_argument("--midi-write", choices=("new", "replace"), help=argparse.SUPPRESS)
    auto.add_argument("--bpm", type=float, help="override detected count-in tempo")
    auto.add_argument("--source-shift", type=int, help="override detected score-to-recording shift in semitones")
    review = commands.add_parser("review", help="open the offline timing editor")
    review.add_argument("project", type=Path, help="output folder or notes.json")
    review.add_argument("--original", type=Path, help="reference recording for an older project without an original path")
    review.add_argument("--no-browser", action="store_true", help="print the local URL without opening it")
    review.add_argument("--practice", action="store_true", help="open the keyboard practice page")


def notes_csv_bytes(data):
    confirmed, _, calibrated = calibration_state(data)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("乐句", "简谱", "谱面音高", "MIDI 音高", "起音（秒）", "收音（秒）",
                     "起音拍位", "时值（拍）", "乐句校准", "整曲校准"))
    overall = "已校准" if calibrated else "未校准"
    for note in data["notes"]:
        phrase = note.get("phrase", 1)
        writer.writerow((phrase, note.get("label"), note["pitch"], note.get("backing_pitch", note["pitch"]),
                         note["start"], note["end"], note.get("beat_start"), note.get("beats"),
                         "已确认" if phrase in confirmed else "待确认", overall))
    return stream.getvalue().encode("utf-8-sig")


def export_notes_csv(doc):
    """把磁盘上最新保存的工程导出成同目录的 CSV。"""
    target = doc.with_suffix(".csv")
    with project_lock(doc.parent):
        data = read_project(doc)
        write_binary(target, notes_csv_bytes(data))
    return target


def run(args):
    args.quantize = not getattr(args, "no_quantize", False)
    inputs = _assets(args)
    _progress(5, '已找到素材')
    if args.bpm is not None and (not math.isfinite(args.bpm) or args.bpm <= 0):
        raise ValueError("BPM must be positive.")
    out = (args.out or output_dir(args.folder, "")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    # 生成过程与校时页的保存请求使用同一把工程锁。
    with project_lock(out):
        if getattr(args, "midi_write", None):
            check_midi_generation(out, args.midi_write)
        _generate(args, inputs, out)


def _generate(args, inputs, out):
    LOG_PATH[0] = out / "run.log"
    _log(f"开始：{args.folder} -> {out}")
    title = _slug(getattr(args, "title", None) or args.folder.name)
    score, original, backing, background = inputs
    warning = score_title_warning(args.folder.resolve(), score, original)
    if warning:
        _log(warning)
        print(warning, flush=True)
    hashes = {p: _fingerprint(p) for p in {score, original, backing, background} if p is not None}
    # 签名按谱、原曲、成片音轨、背景的固定顺序记录内容指纹，还记录 BPM 与移调覆盖值。
    signature = dict(files=[hashes.get(p) for p in (score, original, backing, background)],
                     bpm=args.bpm, source_shift=args.source_shift)
    doc = out / "notes.json"
    saved = doc.exists()
    migrated = False
    if saved:
        on_disk = json.loads(doc.read_text(encoding="utf-8-sig")).get("format_version") or "v1.0"
        stored = read_project(doc)      # v1.0 的 layout 会在这时转存到 render.json
        data = compact_project(stored)
        migrated = on_disk != FORMAT_VERSION or data != stored or tuple(data) != tuple(stored)
        protected = data.get("timing_edited") or data["calibrated_phrases"]
        if args.reanalyze and ("auto_inputs" not in data or protected):
            raise ValueError("Keep the edited timing: choose a new --out for fresh analysis.")
        if not args.reanalyze and data.get("auto_inputs") != signature:
            old = data.get("auto_inputs") or {}
            same_inputs = all(old.get(key) == signature.get(key) for key in ("files", "bpm", "source_shift"))
            # 网页已确认替换时，可用更正后的谱面重算无人工校时的工程。落盘前会备份旧产物。
            confirmed_replace = getattr(args, "midi_write", None) == "replace"
            if not protected and (confirmed_replace or (same_inputs and old.get("files"))):
                print("Inputs changed: recomputing timing.", flush=True)
                args.reanalyze = True
            else:
                raise ValueError("Inputs or settings differ from the saved project. Choose a new --out directory.")
    # 已有匹配工程直接使用保存的起止时间；重新分析前会检查手工核对记录。
    reuse = saved and not args.reanalyze
    if reuse:
        print("Using saved timing and manual edits.", flush=True)
    else:
        args.score, args.original, args.backing = score, original, backing
        args.do, args.score_on_original = "C4", False
        args.same_timeline, args.backing_shift = original == backing, "auto"
        args.source_shift = "auto" if args.source_shift is None else str(args.source_shift)
        print("Estimating tempo, register and note times locally...", flush=True)
        _progress(10, '正在分析音频')
        try:
            data, _ = align_recordings(args, {}, automatic=True)
        except (ImportError, FileNotFoundError) as exc:
            raise ValueError(f"Check the local automatic-mode dependencies in README.md: {exc}") from exc
        _progress(70, '逐音时间已算好')
        data.update(auto_inputs=signature, title=title)
        # 只补足首音前缺少的倒数时间。如果音频前奏已经有三拍，新增静音为零。
        data["intro_seconds"] = max(0., round(3*data["beat_seconds"] - data["notes"][0]["start"], 2))
    assets = {"backing": backing, "original": original}
    if background:
        assets["background"] = background
    moved = False
    for key, path in assets.items():
        try:
            relative = os.path.relpath(path, out)
        except ValueError:  # different Windows volumes
            relative = str(path)
        moved |= data.get(key) != relative
        data[key] = relative
    # 渲染设置：显式参数（CLI/界面）> render.json > 代码默认；解析结果写回 render.json。
    # 这些参数不参与 auto_inputs 签名，改动它们不会触发重新分析。
    render = render_settings.resolve(render_settings.load(out), render_settings.from_args(args))
    render_settings.save(out, render)
    layout = render_settings.subtitle_layout(render)
    size, fps, fit = (render["video"][key] for key in ("size", "fps", "fit"))
    # lead 指字幕预显，intro_seconds 指新增静音。后者同时参与字幕时间和音频延迟计算。
    lead = max(2.4, 3*data["beat_seconds"])
    ass = out / "score.ass"
    data["title"] = title
    body = make_ass(data, lead, 160, layout)
    body += badge_event(data, data["duration"] + float(data.get("intro_seconds") or 0), layout)
    _progress(78, '字幕已生成')
    guarded_midi = getattr(args, "midi_write", None)
    if guarded_midi:
        backup = backup_midi_project(out)
        if backup:
            print(f"已备份旧工程文件：{backup}", flush=True)
        save_midi_project(doc, compact_project(data))
    elif not reuse or moved or migrated:
        write_project(doc, compact_project(data))
    with atomic_output(ass, "w", encoding="utf-8-sig") as stream:
        stream.write(body)
    if not guarded_midi:
        # 自动工程也导出与成片音轨同零点的 MIDI；有参考谱时按谱面拍位写精确时值。
        write_binary(out / "melody.mid", project_midi_bytes(data))
    print(f"BPM {60/data['beat_seconds']:.2f}, source shift {data['source_shift']:+d}, "
          f"{len(data['notes'])} notes.\n{doc}", flush=True)
    _progress(84, 'MIDI 已导出')
    print(out / "melody.mid", flush=True)
    intro = data.get("intro_seconds", 0)
    wanted = set()
    if getattr(args, "export", None):
        wanted = {part.strip() for part in args.export.split(",") if part.strip()}
    elif getattr(args, "all", False):
        wanted = {"jianpu", "video", "record", "alpha"}
    if getattr(args, "alpha", False) or getattr(args, "alpha_preview", False) or getattr(args, "alpha_png", False):
        _progress(86, '正在导出字幕通道视频')
        if args.alpha:
            master = out / f"{title} 透明通道.mov"
            video(ass, None, master, data["duration"], intro=intro, alpha=True,
                  size=size, fps=fps,
                  progress=lambda f: _progress(86 + int(2 * f), f'透明通道 {f*100:.0f}%'))
            print(master, flush=True)
        if args.alpha_preview:
            preview = out / f"{title} 透明通道.webm"
            video(ass, None, preview, data["duration"], intro=intro, preview=True,
                  size=size, fps=fps,
                  progress=lambda f: _progress(87 + int(1 * f), f'透明通道 {f*100:.0f}%'))
            print(preview, flush=True)
        if getattr(args, "alpha_png", False):
            folder = out / f"{title} PNG序列"
            video(ass, None, folder, data["duration"], intro=intro, png=True,
                  size=size, fps=fps,
                  progress=lambda f: _progress(94 + int(5 * f), f'PNG 序列 {f*100:.0f}%'))
            print(folder, flush=True)
    if "jianpu" in wanted:
        from exports.jianpu import render_file as _render_sheet
        _progress(0, '一键导出：简谱（PNG + PDF）')
        print('导出简谱（PNG + PDF）…', flush=True)
        _render_sheet(doc, out, title, pdf=True)
    if not args.no_video:
        _progress(86, '一键导出 2/4：伴奏视频')
        _progress(90, '正在压制视频')
        is_video = background is not None and background.suffix.lower() in VIDEOS
        clip = out / f"{title} 伴奏视频.mp4"
        video(ass, backing, clip, data["duration"],
              None if is_video else background, intro,
              background_video=background if is_video else None,
              size=size, fps=fps, fit=fit,
              progress=lambda f: _progress(int(f * 100) if wanted else 86 + int(6 * f),
                                           f'正在压制视频 {f*100:.0f}%'))
        print(clip, flush=True)
    record = getattr(args, "record", None)
    if record is not None:
        record = record if record.is_absolute() else (args.folder / record)
        record = record.resolve()
        if not record.is_file():
            raise ValueError(f"录音文件不存在：{record}")
        clip = out / f"{title} 录音视频.mp4"
        _progress(88, '正在压制录音视频')
        is_video_bg = background is not None and background.suffix.lower() in VIDEOS
        video(ass, record, clip, data["duration"],
              None if is_video_bg else background, intro,
              background_video=background if is_video_bg else None,
              size=size, fps=fps, fit=fit,
              progress=lambda f: _progress(int(f * 100) if wanted else 92 + int(3 * f),
                                           f'录音视频 {f*100:.0f}%'))
        print(clip, flush=True)
    if "alpha" in wanted:
        _progress(0, '一键导出：透明 PNG 序列')
        print('导出透明 PNG 序列…', flush=True)
        video(ass, None, out / f"{title} PNG序列", data["duration"], intro=intro, png=True,
              size=size, fps=fps,
              progress=lambda f: _progress(int(f * 100) if wanted else 96 + int(3 * f),
                                           f'PNG 序列 {f*100:.0f}%'))
        print(out / f"{title} PNG序列", flush=True)
    _progress(100, '完成')


