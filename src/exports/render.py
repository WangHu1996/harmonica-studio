"""FFmpeg 渲染计划：把画面图层、滤镜链和编码参数集中在这一处。

subtitles.video()（成片/透明通道/PNG 序列）与 subtitles.preview()（静帧）
都从这里取 ffmpeg 命令；以后加特效图层或短片段预览时只扩展这里，
不再把滤镜串散落在各个函数里。时间换算统一走 core.timeline.Timeline。
"""
from __future__ import annotations

import math
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from core.ffmpeg import NO_WINDOW, ffmpeg
from core.timeline import Timeline

ASS_FILTER = "ass=score.ass:fontsdir=fonts"

FIT_ALIASES = {"铺满（裁切）": "cover", "铺满": "cover", "完整（黑边）": "contain",
               "完整": "contain", "拉伸": "stretch", "模糊铺底": "blur", "模糊": "blur",
               "平铺": "tile"}


def fit_name(fit):
    text = (fit or "cover").strip()
    return FIT_ALIASES.get(text, text.lower())


def fit_chain(fit, width, height):
    """Background fitting: contain / cover / stretch / blur."""
    fit = fit_name(fit)
    if fit == "stretch":
        return f"scale={width}:{height},setsar=1"
    if fit == "cover":
        return (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1")
    if fit == "blur":
        return (f"split=2[bg0][fg0];"
                f"[bg0]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},gblur=sigma=24[bg];"
                f"[fg0]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    return (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")


def tile_image(source, width, height, work):
    """平铺：把图片缩到半幅，重复 2×2 铺满画布，输出一张临时 PNG。"""
    from PIL import Image
    half = (max(2, width // 2), max(2, height // 2))
    tile = Image.open(source).convert("RGB").resize(half)
    canvas = Image.new("RGB", (width, height))
    for y in (0, half[1]):
        for x in (0, half[0]):
            canvas.paste(tile, (x, y))
    target = Path(work) / "tiled.png"
    canvas.save(target)
    return target


class Cancelled(RuntimeError):
    """用户取消预览。临时文件由调用方清理。"""


def run_with_progress(cmd, total, progress, cwd, cancel=None):
    if cancel is not None and cancel.is_set():
        raise Cancelled("预览已取消")
    if cancel is None and progress is None:
        subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.DEVNULL, **NO_WINDOW)
        return
    # 解码长音频和循环视频在产生第一帧前也能取消。
    proc = subprocess.Popen(cmd[:5]+["-progress","pipe:1","-nostats"]+cmd[5:], cwd=cwd,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **NO_WINDOW)
    done = threading.Event()

    def watch():
        while not done.wait(.08):
            if cancel.is_set() and proc.poll() is None:
                proc.kill()
                return

    thread = threading.Thread(target=watch, daemon=True)
    if cancel is not None:
        thread.start()
    try:
        with proc:
            errors = []
            for raw in proc.stdout:
                line = raw.decode("utf8", "replace").strip()
                if line.startswith(("out_time_ms=", "out_time_us=")) and total and progress:
                    value = line.partition("=")[2]
                    if value.isdigit():
                        progress(min(1., int(value)/1e6/total))
                elif line.startswith("out_time=") and total and progress:
                    try:
                        h, m, sec = line[9:].split(":")
                        seconds = int(h)*3600 + int(m)*60 + float(sec)
                    except ValueError:
                        continue
                    progress(min(1., max(0., seconds/total)))
                elif "=" not in line:
                    errors = errors[-8:] + [line]
            code = proc.wait()
        if cancel is not None and cancel.is_set():
            raise Cancelled("预览已取消")
        if code:
            raise RuntimeError("FFmpeg 渲染失败。"+" ".join(errors)[-500:])
    finally:
        done.set()
        if cancel is not None:
            thread.join()


@dataclass(frozen=True)
class RenderSpec:
    """一次渲染的画幅、帧率、时长和片头。帧数/采样数统一由 Timeline 换算。"""
    width: int
    height: int
    fps: int
    duration: float
    intro: float = 0.
    fit: str = "cover"

    @classmethod
    def from_args(cls, size="1920x1080", fps=30, duration=0., intro=0., fit="cover"):
        width, height = (int(v) for v in str(size).lower().split("x"))
        if width <= 0 or height <= 0:
            raise ValueError(f"无效的输出画面尺寸：{size!r}")
        return cls(width=width, height=height, fps=int(fps), duration=float(duration),
                   intro=float(intro), fit=fit)

    @property
    def clock(self) -> Timeline:
        return Timeline(fps=self.fps, intro=self.intro)

    @property
    def frames(self) -> int:
        return self.clock.frames(self.duration)

    @property
    def audio_length(self) -> int:
        clock = self.clock
        return clock.origin + clock.sample(self.duration)


@dataclass(frozen=True)
class Layer:
    """一个视频图层：ffmpeg 输入参数（含 -i）与作用在该输入视频流上的滤镜链。

    以后加频谱/粒子等叠加层时，新增 Layer 的输入与滤镜，再由命令构造函数
    用 overlay 把它们串起来即可；单层（当前情况）仍是单条 -vf 链。
    """
    name: str
    inputs: tuple
    filter: str = ""


def background_layer(spec: RenderSpec, *, background=None, background_video=None, work=None) -> Layer:
    """成片的基础画面：背景视频、背景图片（可平铺）或纯色底。"""
    if background_video:
        return Layer("background-video",
                     ("-stream_loop", "-1", "-i", str(Path(background_video).resolve())),
                     fit_chain(spec.fit, spec.width, spec.height) + ",format=yuv420p")
    if background:
        source = Path(background)
        if fit_name(spec.fit) == "tile":
            source = tile_image(source, spec.width, spec.height, work)
            chain = f"scale={spec.width}:{spec.height},setsar=1,format=yuv420p"
        else:
            chain = fit_chain(spec.fit, spec.width, spec.height) + ",format=yuv420p"
        return Layer("background-image",
                     ("-loop", "1", "-framerate", str(spec.fps), "-i", str(source.resolve())), chain)
    return Layer("colour",
                 ("-f", "lavfi", "-i",
                  f"color=c=0x192631:s={spec.width}x{spec.height}:r={spec.fps}"), "")


@dataclass(frozen=True)
class FrameRange:
    """成片帧号区间 [first, stop)。音频边界按绝对帧号换算，避免重复舍入。"""
    first: int
    stop: int

    @classmethod
    def select(cls, spec, start, seconds):
        if not math.isfinite(start) or start < 0 or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("请输入有效的预览起点和时长。")
        first = math.floor(start*spec.fps + 1e-8)
        if first >= spec.frames:
            raise ValueError("预览起点已超出成片。")
        return cls(first, min(spec.frames, first+max(1,round(seconds*spec.fps))))


def still_layer(spec, time, **kwargs):
    return background_layer(spec, **kwargs)


@dataclass(frozen=True)
class Overlay:
    """成片坐标中的图片或循环视频。列表顺序由底到顶，位置以输出像素计。"""
    path: Path
    x: int = 0
    y: int = 0
    video: bool = False
    opacity: float = 1.

    def __post_init__(self):
        if not 0 <= self.opacity <= 1 or not all(type(i) is int for i in (self.x, self.y)):
            raise ValueError("无效的图层位置或透明度")


def _frame_chain(spec, span, moving):
    """所有活动图层从同一绝对帧裁切，静态层可直接跳过前段。"""
    parts = [f"setpts=PTS-STARTPTS,fps={spec.fps}"]
    if span:
        # 视频循环与成片使用同一解码序列，先丢弃区间外的帧再做缩放和绘制。
        # 静态图与纯色直接设置绝对时间，不需要解码起点之前的帧。
        first = span.first if moving else 0
        parts.append(f"trim=start_frame={first}:end_frame={first+span.stop-span.first}")
        parts.append(f"setpts=PTS-STARTPTS+{span.first}")
    return ",".join(parts)


def _base_chain(layer, spec, span):
    chain = _frame_chain(spec, span, layer.name == "background-video")
    return chain + ("," + layer.filter if layer.filter else "")


def _finish(span):
    # ASS 在绝对成片时间上绘制。最后才把样片的第一帧归零。
    return ASS_FILTER + (",setpts=PTS-STARTPTS" if span else "")


def video_filter(layer: Layer, spec: RenderSpec, span=None) -> str:
    return _base_chain(layer, spec, span) + "," + _finish(span)


def _composition(layer, spec, span, overlays):
    """静帧、片段、整片共享输入顺序与合成图。输入路径只作参数，不拼入表达式。"""
    inputs = list(layer.inputs)
    if not overlays:
        return inputs, ["-map", "0:v:0", "-vf", video_filter(layer, spec, span)]
    graph = ["[0:v]" + _base_chain(layer, spec, span) + "[scene0]"]
    for i, item in enumerate(overlays, 1):
        inputs.extend(["-stream_loop", "-1"] if item.video else ["-loop", "1", "-framerate", str(spec.fps)])
        inputs.extend(["-i", str(Path(item.path).resolve())])
        chain = _frame_chain(spec, span, item.video)
        graph.append(f"[{i}:v]{chain},format=rgba,colorchannelmixer=aa={item.opacity}[element{i}]")
        graph.append(f"[scene{i-1}][element{i}]overlay=x={item.x}:y={item.y}:shortest=1[scene{i}]")
    graph.append(f"[scene{len(overlays)}]" + _finish(span) + "[picture]")
    return inputs, ["-filter_complex", ";".join(graph), "-map", "[picture]"]


def audio_filter(spec: RenderSpec, span=None) -> str:
    clock = spec.clock
    text = f"aresample={clock.rate},asetpts=N/SR/TB,"
    # 老版 FFmpeg（本机配置的 2017 构建）的 adelay 不接受 0 延迟：片头为零时省略。
    if clock.origin:
        text += f"adelay={clock.origin}S|{clock.origin}S,"
    text += f"apad=whole_len={spec.audio_length},atrim=end_sample={spec.audio_length}"
    if span:
        text += (f",atrim=start_sample={clock.video_sample(span.first)}:"
                 f"end_sample={clock.video_sample(span.stop)},asetpts=PTS-STARTPTS")
    return text


def decode_audio(backing, work, cancel=None, until=None):
    """把成片音轨解码成浮点 WAV；与封装分开做，避免部分 MP3 尾标签被旧版 FFmpeg 当坏包。"""
    limit = ["-t", f"{until:.9f}"] if until else []
    run_with_progress([ffmpeg(), "-v", "error", "-nostdin", "-y", "-i", str(Path(backing).resolve()), *limit,
                    "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "pcm_f32le", "backing.wav"],
                   0, None, work, cancel)


def opaque_command(work, spec: RenderSpec, *, background=None, background_video=None, span=None, overlays=()) -> list:
    """成片（背景/简谱/音频）的 ffmpeg 命令。cwd=work，backing.wav 由 decode_audio 生成。"""
    layer = background_layer(spec, background=background, background_video=background_video, work=work)
    inputs, picture = _composition(layer, spec, span, overlays)
    return [ffmpeg(), "-v", "error", "-nostdin", "-y", *inputs, "-i", "backing.wav",
            *picture, "-map", f"{1+len(overlays)}:a:0",
            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-af", audio_filter(spec, span), "-c:a", "aac", "-b:a", "256k",
            "-t", f"{((span.stop-span.first) if span else spec.frames) / spec.fps:.9f}", "-movflags", "+faststart", "complete.mp4"]


def score_channel_command(work, spec: RenderSpec, *, png=False, preview=False) -> list:
    """透明纯谱子通道：ProRes 4444 母版 / VP9 预览 / PNG 序列。"""
    work = Path(work)
    source = ["-f", "lavfi", "-i", f"color=c=black:s={spec.width}x{spec.height}:r={spec.fps}"]
    graph = (f"[0:v]{ASS_FILTER},split[base][matte];"
             "[matte]format=gray,lutyuv=y='min(val*4,255)'[alpha];"
             "[base][alpha]alphamerge[out]")
    common = [ffmpeg(), "-v", "error", "-nostdin", "-y", *source, "-filter_complex", graph,
              "-map", "[out]"]
    if png:
        return common + ["-c:v", "png", "-pix_fmt", "rgba", "-compression_level", "3",
                         "-start_number", "0", "-frames:v", str(spec.frames),
                         str(work / "frames" / "score_alpha_%05d.png")]
    encoder = (["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-crf", "32", "-b:v", "0",
                "-auto-alt-ref", "0"] if preview else
               ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"])
    target = "alpha.webm" if preview else "alpha.mov"
    return common + [*encoder, "-an", "-frames:v", str(spec.frames), target]


def still_command(work, spec: RenderSpec, *, time, background=None, background_video=None, overlays=()) -> list:
    """单帧预览的 ffmpeg 命令，输出 work/preview.png。"""
    layer = still_layer(spec, time, background=background, background_video=background_video, work=work)
    if not math.isfinite(time) or time < 0:
        raise ValueError("预览位置无效")
    first = math.floor(time*spec.fps+1e-8)
    inputs, picture = _composition(layer, spec, FrameRange(first,first+1), overlays)
    return [ffmpeg(), "-v", "error", "-nostdin", "-y", *inputs, *picture,
            "-frames:v", "1", "preview.png"]
