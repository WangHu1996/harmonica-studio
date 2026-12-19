"""Single-window browser UI for local projects and export jobs."""
from collections import deque
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser

from core import commands, media, project, store, workflow
from exports.fonts import DEFAULT_SCORE_FONT, available_score_fonts

from . import video_preview
from .local_web import API_ERRORS, LocalHandler, loopback_server, static_files


FIELDS = ("folder", "out", "original", "score", "backing", "background", "record", "title")
ASSET_FIELDS = ("score", "original", "backing", "record", "background")
PICKERS = {
    "folder": ("选择歌曲目录", ()),
    "out": ("选择输出目录", ()),
    "score": ("选择简谱 TXT", (".txt",)),
    "original": ("选择原曲", media.AUDIO),
    "backing": ("选择伴奏", media.AUDIO),
    "record": ("选择演奏录音", media.AUDIO),
    "background": ("选择背景图或视频", media.IMAGES | media.VIDEOS),
}
EXPORTS = {"sheet", "sheet_png", "video", "record", "alpha"}
JOBS = EXPORTS | {"midi", "csv", "preview", "clip", "export"}
APP_ROOT = Path(__file__).resolve().parents[2]
# 可选：素材库放在仓库之外时用 HARMONICA_RESOURCE_ROOT 指定；默认使用仓库根（与相对路径的歌曲目录一致）。
RESOURCE_ROOT = Path(os.environ.get("HARMONICA_RESOURCE_ROOT") or APP_ROOT).expanduser()
DEFAULT_SETTINGS = dict(style="默认", font_size=60, size="1920x1080", fps=30, fit="cover",
                        badge=True, channel="png", score_font=DEFAULT_SCORE_FONT)


def path_text(value):
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("路径或歌名格式无效。")
    return value.strip().strip('"')


def detect_project(folder):
    """Leave ambiguous assets empty so the user can choose them in the page."""
    if not folder:
        raise ValueError("请输入歌曲目录。")
    root = Path(folder).expanduser()
    if not root.is_absolute() and not root.is_dir() and (RESOURCE_ROOT / root).is_dir():
        root = RESOURCE_ROOT / root
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"找不到歌曲文件夹：{root}")
    options = {key: "" for key in FIELDS}
    out = project.output_dir(root, "")
    doc = project.notes_path(out)
    if out == root and (doc.is_file() or (out / "melody.mid").is_file()):
        root = project.source_dir(doc)
    options.update(folder=str(root), out=str(out), title=root.name)
    files = sorted(p for p in root.iterdir() if p.is_file())
    takes = media.recording_files(files)
    if takes:
        options["record"] = str(takes[0])
    texts = media.score_candidates(root, files)
    if len(texts) == 1:
        options["score"] = str(texts[0])
    saved = {}
    if doc.is_file():
        try:
            saved = project.read_project(doc)
        except (OSError, ValueError):
            pass
    options.update({key: str(path) for key, path in media.project_media(doc, saved, root).items()})
    if isinstance(saved.get("title"), str) and saved["title"]:
        options["title"] = saved["title"]
    return options


def browse(kind, directory):
    if kind not in PICKERS:
        raise ValueError("未知素材类型。")
    folder = Path(directory).expanduser().resolve() if directory else Path.home()
    if folder.is_file():
        folder = folder.parent
    if not folder.is_dir():
        raise ValueError(f"找不到目录：{folder}")
    _, suffixes = PICKERS[kind]
    items = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
    return dict(directory=str(folder), parent=str(folder.parent), entries=[
        dict(name=p.name, path=str(p), directory=p.is_dir()) for p in items
        if p.is_dir() or (suffixes and p.suffix.lower() in suffixes and p.is_file())])


def picker_start(kind, value, song_folder):
    """返回选择窗口的初始目录和文件名。尚未创建的路径从最近存在的父目录开始。"""
    home = RESOURCE_ROOT if RESOURCE_ROOT.is_dir() else APP_ROOT
    song = Path(song_folder).expanduser() if song_folder else home
    if value:
        path = Path(value).expanduser()
        path = (home if kind == "folder" else song) / path
        path = path.resolve()
        if path.is_file() and path.suffix.lower() in PICKERS[kind][1]:
            return path.parent, path.name
        for candidate in (path, *path.parents):
            if candidate.is_dir():
                return candidate, ""
    return (song.resolve() if song.is_dir() else home), ""


def pick_path(kind, value, song_folder):
    if kind not in PICKERS:
        raise ValueError("未知素材类型。")
    title, suffixes = PICKERS[kind]
    directory, filename = picker_start(kind, value, song_folder)
    if os.name == "nt":
        try:
            result = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("native_picker.py")),
                 title, str(directory), filename, *sorted(suffixes)],
                capture_output=True, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {"path": json.loads(result.stdout) or None}
        except (OSError, subprocess.CalledProcessError, ValueError):
            # 本机 Python 缺少 Tk 或桌面不可用时，仍可通过网页浏览。
            pass
    return {"directory": str(directory)}


def artifact_paths(out):
    return sorted(p for p in out.iterdir() if (
        p.is_file() and (p.name in ("notes.json", "notes.csv", "melody.mid", "score.ass", media.STYLE_PREVIEW)
                         or p.suffix.lower() in (".mp4", ".mov", ".webm", ".pdf")
                         or p.match("*简谱_*.png"))
        or (p.is_dir() and p.name.endswith("PNG序列")))) if out.is_dir() else []


def open_local_path(path):
    directory = path.is_dir()
    if not directory and not path.is_file():
        raise ValueError(f"找不到文件或目录：{path}")
    if os.name == "nt":
        if directory:
            from .explorer import show_in_explorer
            show_in_explorer(path.resolve())
        else:
            os.startfile(str(path))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def validate_settings(values):
    settings = {key: values.get(key, value) for key, value in DEFAULT_SETTINGS.items()}
    if (settings["style"] not in workflow.STYLES or settings["fit"] not in commands.FITS
            or settings["channel"] not in ("png", "mov", "webm") or settings["size"] not in
            ("1920x1080", "1280x720", "2560x1440", "3840x2160") or type(settings["badge"]) is not bool
            or settings["score_font"] not in available_score_fonts()
            or type(settings["font_size"]) is not int or not 18 <= settings["font_size"] <= 120
            or type(settings["fps"]) is not int or settings["fps"] not in (24, 25, 30, 50, 60)):
        raise ValueError("请检查字体、字号、分辨率、帧率和视频样式。")
    return settings


class Studio:
    def __init__(self, initial):
        self.lock = threading.RLock()
        self.picker_lock = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        self.fields = dict.fromkeys(FIELDS, "")
        self.settings = DEFAULT_SETTINGS.copy()
        self.session = secrets.token_urlsafe(12)
        self.editor = None
        self.transcription = None
        self.job = None
        self.closing = False
        self.cancel_preview = threading.Event()
        self.clip = None
        self.clip_dir = None
        self.preview_options = {}
        self.logs = deque(maxlen=120)
        if initial:
            try:
                self.fields = detect_project(initial)
            except (OSError, ValueError):
                self.fields["folder"] = initial

    def out(self):
        return Path(self.fields["out"]).expanduser().resolve() if self.fields["out"] else None

    def asset(self, key):
        value = self.fields[key]
        if value:
            return Path(self.fields["folder"] or ".").expanduser() / Path(value).expanduser()

    def files(self):
        out = self.out()
        files = {f"out/{p.name}": p for p in artifact_paths(out) if p.resolve().parent == out} if out else {}
        if out:
            for name in ("整曲干音.wav", "整曲混音.wav"):
                path = out / "recordings" / name
                if path.is_file() and path.resolve() == path:
                    files[f"recordings/{name}"] = path
        listed = {p.resolve() for p in files.values()}
        for key in ASSET_FIELDS:
            asset = self.asset(key)
            if asset and asset.is_file():
                path = asset.resolve()
                if path not in listed:
                    files[f"{key}/{path.name}"] = path
                    listed.add(path)
        return files

    def idle(self):
        if self.closing:
            raise ValueError("本地工作台正在停止。")
        if self.job and self.job["running"]:
            raise ValueError("请等待当前任务完成。")

    def prepare_shutdown(self):
        self.idle()
        if self.editor:
            self.editor.close_recording()
        if self.transcription:
            self.transcription.player.close()
        self.closing = True

    def select(self, folder):
        self.idle()
        fields = detect_project(path_text(folder))
        self.update_fields(fields)
        project.save_last(fields["folder"])

    def update_fields(self, fields):
        self.idle()
        updated = {**self.fields, **{key: path_text(value) for key, value in fields.items() if key in FIELDS}}
        folder = Path(updated["folder"]).expanduser() if updated["folder"] else None
        if updated["out"]:
            out = Path(updated["out"]).expanduser()
            updated["out"] = str((folder / out if folder and not out.is_absolute() else out).resolve())
        elif folder:
            updated["out"] = str(project.output_dir(folder.resolve(), ""))
        if (updated["folder"], updated["out"]) != (self.fields["folder"], self.fields["out"]):
            if self.editor:
                self.editor.close_recording()
            self.session = secrets.token_urlsafe(12)
            self.editor = None
            self.clip = None
            self.job = None
        if updated != self.fields:
            if self.transcription:
                self.transcription.player.close()
            self.transcription = None
        self.fields = updated

    def transcribe(self, req):
        from .transcribe import Transcription
        self.idle()
        if req.get("project_id") != self.session:
            raise ValueError("工程已切换，请返回工程页。")
        if self.transcription is None:
            self.transcription = Transcription(self)
        return self.transcription.request(self, req)

    def snapshot(self):
        out = self.out()
        ready = bool(out and project.notes_path(out).is_file())
        midi = bool(out and (out / "melody.mid").is_file())
        calibrated = ready and project.read_calibrated(out)
        url = f"/session/{self.session}/"
        files = self.files()
        preview = files.get(f"out/{media.STYLE_PREVIEW}")
        preview_url = f"/studio/preview?project={self.session}&v={preview.stat().st_mtime_ns}" if preview else None
        folder = Path(self.fields["folder"]).expanduser() if self.fields["folder"] else None
        record = self.asset("record")
        return dict(key=self.token, project_id=self.session, fields=self.fields.copy(), settings=self.settings.copy(),
                    score_fonts=available_score_fonts(), ready=ready, clip=self.clip,
                    timeline_version=str(project.notes_path(out).stat().st_mtime_ns) if ready else None,
                    score_warning=media.score_title_warning(folder, self.asset("score"), self.asset("original"))
                    if folder else "",
                    midi=midi, calibrated=calibrated, review=url if midi and ready else None,
                    practice=url+"practice" if midi and calibrated else None,
                    files=[dict(id=key, name=path.name) for key, path in files.items()], preview=preview_url,
                    folder_exists=bool(folder and folder.is_dir()), out_exists=bool(out and out.is_dir()),
                    record_exists=bool(record and record.is_file()),
                    job=dict(self.job, logs=list(self.logs)) if self.job else None)

    def review_handler(self, session):
        if session != self.session:
            raise ValueError("工程已切换，请返回工程页。")
        out = self.out()
        if not out or not project.notes_path(out).is_file() or not (out / "melody.mid").is_file():
            raise ValueError("请先生成 MIDI。")
        if self.editor is None:
            from .review import build_handler
            folder = Path(self.fields["folder"]) if self.fields["folder"] else None
            self.editor = build_handler(out, studio=True, folder=folder)
        return self.editor

    def launch(self, kind, selected, replace=False, options=None):
        self.idle()
        if kind not in JOBS:
            raise ValueError("未知任务。")
        out = self.out()
        if not out or (kind != "midi" and not project.notes_path(out).is_file()):
            raise ValueError("请先打开工程并生成 MIDI。")
        midi_mode = "replace" if replace is True else "new"
        if kind == "midi":
            if not self.fields["folder"] or not Path(self.fields["folder"]).expanduser().is_dir():
                raise ValueError("请先打开歌曲目录。")
            store.check_midi_generation(out, midi_mode)
        if kind == "export" and (not isinstance(selected, list) or not selected or set(selected) - EXPORTS):
            raise ValueError("请至少选择一种导出产物。")
        self.preview_options = options or {}
        if not isinstance(self.preview_options, dict):
            raise ValueError("无效的预览设置")
        self.cancel_preview.clear()
        self.logs.clear()
        self.job = dict(kind=kind, running=True, progress=0, message="正在准备…", error=None)
        threading.Thread(target=self.run_job,
                         args=(kind, out, self.fields.copy(), self.settings.copy(), selected, midi_mode),
                         daemon=True).start()

    def progress(self, percent, message):
        with self.lock:
            self.job.update(progress=int(percent), message=message)

    def run_job(self, kind, out, fields, settings, selected, midi_mode):
        try:
            if kind == "midi":
                self.generate(out, fields, settings, midi_mode)
            elif kind == "clip":
                # 样片只读工程，渲染及媒体文件都在临时目录，避免阻塞编辑器保存。
                self.export(out, fields, settings, [kind])
            elif kind == "csv":
                target = workflow.export_notes_csv(project.notes_path(out))
                with self.lock:
                    self.logs.append(str(target))
            else:
                with store.project_lock(out):
                    self.export(out, fields, settings, selected if kind == "export" else [kind])
        except Exception as exc:
            with self.lock:
                if self.cancel_preview.is_set():
                    self.job.update(running=False, message="预览已取消")
                else:
                    self.logs.append(str(exc))
                    self.job.update(running=False, error=str(exc), message="任务未完成")
        else:
            with self.lock:
                if kind == "midi":
                    if self.editor:
                        self.editor.close_recording()
                    self.editor = None
                self.job.update(running=False, progress=100, message="已完成")

    def generate(self, out, fields, settings, midi_mode):
        root = Path(fields["folder"]).expanduser().resolve()
        background = fields["background"]
        doc = project.notes_path(out)
        entry = Path(__file__).resolve().parents[1] / "harmonica.py"
        argv = commands.auto_argv([sys.executable, "-u", str(entry)],
                                  root, out, score=fields["score"], original=fields["original"],
                                  backing=fields["backing"], title=fields["title"], background=background,
                                  background_video=Path(background).suffix.lower() in media.VIDEOS,
                                  no_video=True, **{k: v for k, v in settings.items()
                                                     if k not in ("channel", "score_font")})
        argv.extend(["--midi-write", midi_mode])
        if doc.is_file():
            inputs = project.read_project(doc).get("auto_inputs") or {}
            for key in ("bpm", "source_shift"):
                if inputs.get(key) is not None:
                    argv.extend(["--" + key.replace("_", "-"), str(inputs[key])])
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            for line in process.stdout:
                line = line.rstrip()
                if line.startswith("PROGRESS "):
                    _, value, *labels = line.split(" ", 2)
                    label = labels[0] if labels else ""
                    self.progress(int(value), label)
                else:
                    with self.lock:
                        self.logs.append(line)
            if process.wait():
                raise ValueError(self.logs[-1] if self.logs else "MIDI 生成失败。")

    def export(self, out, fields, settings, tasks):
        from exports.jianpu import render_file
        from exports.subtitles import badge_event, make_ass, preview, video

        doc = project.notes_path(out)
        data = project.read_project(doc)
        title = workflow._slug(fields["title"] or data.get("title") or out.parent.name)
        duration, intro = data["duration"], data.get("intro_seconds", 0.)
        root = Path(fields["folder"] or out.parent).expanduser()
        background = root / Path(fields["background"]).expanduser() if fields["background"] else None
        if background and not background.is_file() and any(task in ("preview", "clip", "video", "record") for task in tasks):
            raise ValueError(f"找不到背景文件：{background}")
        motion = background is not None and background.suffix.lower() in media.VIDEOS
        picture, background_video = (None, background) if motion else (background, None)
        from core import render_settings
        # 渲染设置：界面的显式值 > 工程的 render.json > 代码默认（排版/几何统一走 resolve）。
        overrides = {key: settings.get(key) for key in
                     ("style", "font_size", "score_font", "badge", "size", "fps", "fit")}
        render = render_settings.resolve(render_settings.load(out), overrides)
        layout = render_settings.subtitle_layout(render)
        size, fps, fit = (render["video"][key] for key in ("size", "fps", "fit"))
        stages = {"clip": "生成带声样片", "sheet": "导出简谱 PDF", "sheet_png": "导出简谱图片", "video": "生成伴奏视频",
                  "record": "生成录音视频", "alpha": "导出透明字幕通道", "preview": "生成样式预览"}
        record = root / Path(fields["record"]).expanduser() if fields["record"] else None
        if self.preview_options.get("use_mix") is True:
            record = out / "recordings" / "整曲混音.wav"
        if "record" in tasks and (not record or not record.is_file()):
            raise ValueError("请先选择录音文件。")
        backing = None
        if "video" in tasks:
            backing = media.project_media(doc, data, root).get("backing")
            if backing is None:
                raise ValueError("在歌曲目录中找不到用于导出视频的伴奏。")
        with tempfile.TemporaryDirectory(prefix="harmonica-render-") as temporary:
            ass = Path(temporary) / "score.ass"
            if any(task not in ("sheet", "sheet_png") for task in tasks):
                render_data = {**data, "title": title}
                body = make_ass(render_data, max(2.4, 3*data.get("beat_seconds", .5)), 160, layout)
                body += badge_event(render_data, duration+intro, layout)
                ass.write_text(body, encoding="utf-8-sig")
                if any(task in ("video", "record", "alpha") for task in tasks):
                    with store.atomic_output(out / "score.ass", "w", encoding="utf-8-sig") as stream:
                        stream.write(body)
            for index, task in enumerate(tasks):
                label = stages[task]
                self.progress(100*index/len(tasks), label)
                if task in ("sheet", "sheet_png"):
                    outputs = render_file(doc, out, title, pdf=task == "sheet", png=task == "sheet_png",
                                          score_font=settings["score_font"])
                elif task in ("preview", "clip"):
                    from exports.render import FrameRange, RenderSpec, Cancelled
                    spec = RenderSpec.from_args(size, fps, duration, intro, fit)
                    default = min(data["notes"][0]["start"]+intro+.5, (spec.frames-1)/fps)
                    start = float(self.preview_options.get("start", default))
                    length = float(self.preview_options.get("seconds", 5))
                    if not 0 < length <= 10:
                        raise ValueError("样片时长应在 0 到 10 秒之间。")
                    span = FrameRange.select(spec, start, length)
                    if task == "preview":
                        target = out / media.STYLE_PREVIEW
                        preview(ass, target, start, picture, background_video, size, fit, fps, self.cancel_preview)
                        outputs = [target]
                    else:
                        source = self.preview_options.get("source", "backing")
                        track = video_preview.sources(doc,fields,data).get(source)
                        if not track or not track.is_file():
                            raise ValueError("所选音源不存在，请检查歌曲目录或先导出整曲混音。")
                        if not self.clip_dir:
                            self.clip_dir = tempfile.TemporaryDirectory(prefix="harmonica-clips-")
                        key = secrets.token_hex(12)
                        target = Path(self.clip_dir.name) / (key+".mp4")
                        video(ass,track,target,duration,picture,intro=intro,background_video=background_video,
                              size=size,fps=fps,fit=fit,clip=(start,length),cancel=self.cancel_preview,
                              progress=lambda f:self.progress(f*100,label))
                        with self.lock:
                            if self.cancel_preview.is_set():
                                target.unlink(missing_ok=True)
                                raise Cancelled("已取消")
                            self.clip = dict(url=f"/studio/clip?project={self.session}&v={key}", key=key,
                                             start=span.first/fps, end=span.stop/fps, source=track.name,
                                             size=size, fps=fps)
                            for old in target.parent.glob("*.mp4"):
                                if old != target:
                                    try:
                                        old.unlink()
                                    except OSError:
                                        pass  # Windows 播放器可能仍在读取上一段
                        outputs = [f"{track.name} · {size} · {fps} fps"]
                else:
                    options = dict(size=size, fps=fps, intro=intro,
                                   progress=lambda f: self.progress(100*(index+f)/len(tasks), label))
                    if task == "alpha":
                        channel = settings["channel"]
                        target = out / (f"{title} PNG序列" if channel == "png" else f"{title} 透明通道.{channel}")
                        video(ass, None, target, duration, png=channel == "png", alpha=channel == "mov",
                              preview=channel == "webm", **options)
                    else:
                        target = out / f"{title} {'录音' if task == 'record' else '伴奏'}视频.mp4"
                        video(ass, record if task == "record" else backing, target, duration,
                              picture, background_video=background_video, fit=fit, **options)
                    outputs = [target]
                with self.lock:
                    self.logs.extend(str(path) for path in outputs)


def serve(initial="", no_browser=False, *, desktop=False):
    studio = Studio(initial or project.load_last())
    static = static_files((
        ("/", "studio.html", "text/html; charset=utf-8"),
        ("/studio.js", "studio.js", "text/javascript; charset=utf-8"),
        ("/video-preview.js", "video-preview.js", "text/javascript; charset=utf-8"),
        ("/studio.css", "studio.css", "text/css; charset=utf-8"),
        ("/transcribe", "transcribe.html", "text/html; charset=utf-8"),
        ("/transcribe.js", "transcribe.js", "text/javascript; charset=utf-8"),
        ("/playback.js", "playback.js", "text/javascript; charset=utf-8"),
        ("/timeline.js", "timeline.js", "text/javascript; charset=utf-8"),
        ("/web-ui.css", "web-ui.css", "text/css; charset=utf-8"),
    ))
    static["/export"] = static["/"]

    class Handler(LocalHandler):
        def review(self, callback):
            _, _, session, route = self.path.split("/", 3)
            with studio.lock:
                handler = studio.review_handler(session)
            self.path = "/" + route
            return getattr(handler, callback)(self)

        def do_GET(self):
            if not self.local_only():
                return
            url = urlsplit(self.path)
            try:
                if url.path in static:
                    body, mime = static[url.path]
                    return self.reply(200, mime, body)
                if url.path.startswith("/session/"):
                    return self.review("do_GET")
                if url.path == "/studio/state":
                    with studio.lock:
                        state = studio.snapshot()
                    return self.send_json(200, state)
                if url.path in ("/studio/clip", "/studio/timeline"):
                    query = parse_qs(url.query)
                    with studio.lock:
                        if query.get("project") != [studio.session]:
                            return self.send_error(404)
                        if url.path == "/studio/timeline":
                            out = studio.out()
                            if not out:
                                raise ValueError("请先打开工程。")
                            return self.send_json(200, video_preview.describe(project.notes_path(out), studio.fields))
                        if not studio.clip or query.get("v") != [studio.clip["key"]]:
                            return self.send_error(404)
                        path = Path(studio.clip_dir.name) / (studio.clip["key"]+".mp4")
                        stream = path.open("rb")
                    with stream:
                        return video_preview.serve_clip(self, stream)
                if url.path == "/studio/preview":
                    query = parse_qs(url.query)
                    with studio.lock:
                        if query.get("project") != [studio.session]:
                            return self.send_error(404)
                        out = studio.out()
                        target = out / media.STYLE_PREVIEW if out else None
                    if target is None or not target.is_file():
                        return self.send_error(404)
                    return self.reply(200, "image/png", target.read_bytes())
            except API_ERRORS as exc:
                return self.send_json(400, {"error": str(exc)})
            self.send_error(404)

        def do_POST(self):
            if not self.local_only():
                return
            try:
                if self.path.startswith("/session/"):
                    return self.review("do_POST")
                if self.headers.get("X-Studio-Key") != studio.token:
                    return self.send_error(403)
                limit = 2000000 if self.path == "/studio/transcribe" else 65536
                data = self.read_json(limit)
                if self.path == "/studio/transcribe":
                    with studio.lock:
                        result = studio.transcribe(data)
                    if isinstance(result, bytes):
                        return self.reply(200, "audio/wav", result)
                    return self.send_json(200, result)
                if self.path == "/studio/browse":
                    return self.send_json(200, browse(data["kind"], path_text(data.get("directory", ""))))
                if self.path == "/studio/pick":
                    with studio.lock:
                        studio.idle()
                        song_folder = studio.fields["folder"]
                    if not studio.picker_lock.acquire(blocking=False):
                        raise ValueError("本机已打开选择窗口，请先完成选择或取消。")
                    try:
                        result = pick_path(data["kind"], path_text(data.get("path", "")), song_folder)
                    finally:
                        studio.picker_lock.release()
                    return self.send_json(200, result)
                with studio.lock:
                    if self.path == "/studio/cancel-preview":
                        if (data.get("project_id")==studio.session and studio.job and studio.job["running"]
                                and studio.job["kind"] in ("preview","clip")):
                            studio.cancel_preview.set()
                    elif self.path == "/studio/open":
                        studio.select(data["folder"])
                        if data.get("reveal") is True:
                            open_local_path(Path(studio.fields["folder"]))
                    elif self.path == "/studio/job" and data["kind"] == "midi":
                        if data.get("project_id") != studio.session:
                            raise ValueError("工程已切换，请重新确认输出目录。")
                        studio.launch("midi", [], data.get("replace"))
                    elif self.path in ("/studio/config", "/studio/job"):
                        if "project_id" in data and data["project_id"] != studio.session:
                            raise ValueError("工程已切换，请重新选择素材。")
                        settings = validate_settings(data.get("settings", studio.settings))
                        studio.update_fields(data.get("fields", {}))
                        studio.settings = settings
                        if self.path == "/studio/job":
                            studio.launch(data["kind"], data.get("selected", []), options=data.get("preview"))
                    elif self.path == "/studio/show-folder":
                        out = studio.out()
                        if not out or not out.is_dir():
                            raise ValueError("输出目录尚未创建。")
                        open_local_path(out)
                    elif self.path == "/studio/open-artifact":
                        studio.idle()
                        if data.get("project_id") != studio.session:
                            raise ValueError("工程已切换，请从当前列表打开文件。")
                        path = studio.files().get(data["id"])
                        if path is None:
                            raise ValueError("找不到此工程文件。")
                        open_local_path(path)
                    elif self.path == "/studio/quit":
                        studio.prepare_shutdown()
                        self.send_json(200, {})
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                        return
                    else:
                        return self.send_error(404)
                    state = studio.snapshot()
                return self.send_json(200, state)
            except API_ERRORS as exc:
                return self.send_json(400, {"error": str(exc)})

    with loopback_server(Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        if sys.stdout is not None:
            print(url, flush=True)
        if desktop and sys.platform == "win32":
            from .desktop import show_window
            if show_window(server, studio, url):
                return
        if not no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
