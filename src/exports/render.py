"""FFmpeg 渲染计划：把画面图层、滤镜链和编码参数集中在这一处。

subtitles.video()（成片/透明通道/PNG 序列）与 subtitles.preview()（静帧）
都从这里取 ffmpeg 命令；以后加特效图层或短片段预览时只扩展这里，
不再把滤镜串散落在各个函数里。时间换算统一走 core.timeline.Timeline。
"""
from __future__ import annotations

import subprocess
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


def run_with_progress(cmd, total, progress, cwd):
    """Run ffmpeg and report real progress from -progress pipe:1."""
    if progress is None:
        subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.DEVNULL, **NO_WINDOW)
        return
    full = cmd[:5] + ["-progress", "pipe:1", "-nostats"] + cmd[5:]
    proc = subprocess.Popen(full, cwd=cwd,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            **NO_WINDOW)
    for line in proc.stdout:
        key, _, value = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and total:
            try:
                done = int(value) / 1e6
            except ValueError:
                continue
            progress(min(1.0, max(0.0, done / total)))
        elif key == "out_time" and total:
            try:
                hours, minutes, seconds = value.split(":")
                done = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            except ValueError:
                continue
            progress(min(1.0, max(0.0, done / total)))
    error = proc.stderr.read()
    if proc.wait() != 0:
        raise RuntimeError(f"FFmpeg 渲染失败：{error[-400:]}")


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


def still_layer(spec: RenderSpec, time, *, background=None, background_video=None, work=None) -> Layer:
    """静帧预览的基础画面：按时间点取背景视频的一帧，或给图片/底色加时间戳。"""
    if background_video:
        return Layer("background-video",
                     ("-ss", f"{time:.3f}", "-copyts", "-i", str(Path(background_video).resolve())),
                     fit_chain(spec.fit, spec.width, spec.height))
    if background:
        source = Path(background)
        if fit_name(spec.fit) == "tile":
            source = tile_image(source, spec.width, spec.height, work)
            chain = f"scale={spec.width}:{spec.height},setsar=1"
        else:
            chain = fit_chain(spec.fit, spec.width, spec.height)
        return Layer("background-image",
                     ("-itsoffset", f"{time:.3f}", "-loop", "1", "-framerate", "30", "-i",
                      str(source.resolve())), chain)
    return Layer("colour",
                 ("-itsoffset", f"{time:.3f}", "-f", "lavfi", "-i",
                  f"color=c=0x192631:s={spec.width}x{spec.height}:r=30"), "")


def video_filter(layer: Layer, spec: RenderSpec) -> str:
    """成片的视频滤镜：统一帧率 → 基础图层滤镜 → 最后烧录 ASS（简谱永远在最上层）。"""
    parts = [f"setpts=PTS-STARTPTS,fps={spec.fps}"]
    if layer.filter:
        parts.append(layer.filter)
    parts.append(ASS_FILTER)
    return ",".join(parts)


def audio_filter(spec: RenderSpec) -> str:
    clock = spec.clock
    text = f"aresample={clock.rate},asetpts=N/SR/TB,"
    # 老版 FFmpeg（本机配置的 2017 构建）的 adelay 不接受 0 延迟：片头为零时省略。
    if clock.origin:
        text += f"adelay={clock.origin}S,"
    text += f"apad=whole_len={spec.audio_length},atrim=end_sample={spec.audio_length}"
    return text


def decode_audio(backing, work):
    """把成片音轨解码成 48 kHz 浮点 WAV；与封装分开做，避免部分 MP3 尾标签被旧版 FFmpeg 当坏包。"""
    subprocess.run([ffmpeg(), "-v", "error", "-nostdin", "-y", "-i", str(Path(backing).resolve()),
                    "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "pcm_f32le", "backing.wav"],
                   cwd=work, check=True, **NO_WINDOW)


def opaque_command(work, spec: RenderSpec, *, background=None, background_video=None) -> list:
    """成片（背景/简谱/音频）的 ffmpeg 命令。cwd=work，backing.wav 由 decode_audio 生成。"""
    layer = background_layer(spec, background=background, background_video=background_video, work=work)
    return [ffmpeg(), "-v", "error", "-nostdin", "-y", *layer.inputs, "-i", "backing.wav",
            "-map", "0:v:0", "-map", "1:a:0", "-vf", video_filter(layer, spec),
            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-af", audio_filter(spec), "-c:a", "aac", "-b:a", "256k",
            "-t", f"{spec.frames / spec.fps:.9f}", "-movflags", "+faststart", "complete.mp4"]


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


def still_command(work, spec: RenderSpec, *, time, background=None, background_video=None) -> list:
    """单帧预览的 ffmpeg 命令，输出 work/preview.png。"""
    layer = still_layer(spec, time, background=background, background_video=background_video, work=work)
    parts = [layer.filter, ASS_FILTER] if layer.filter else [ASS_FILTER]
    return [ffmpeg(), "-v", "error", "-nostdin", "-y", *layer.inputs, "-vf", ",".join(parts),
            "-frames:v", "1", "preview.png"]
