"""双行简谱的 ASS 字幕生成：时间轴事件、行调度、时值记号与常驻角标。

这里只负责字幕文本（make_ass / badge_event）；成片与透明通道的 FFmpeg 命令
由 exports.render 提供，字体清单在 exports.fonts。
"""
import math
from core.timeline import Timeline
import shutil
import tempfile
from itertools import groupby
from fractions import Fraction
from pathlib import Path



from .fonts import (DEFAULT_SCORE_FONT, SCORE_FONT, SCORE_FONTS,
                   available_score_fonts, score_typeface)

ASS_FILTER = "ass=score.ass:fontsdir=fonts"


# ASS 的逻辑画布是 1920×1080；下面的字幕坐标、描边宽度与字号都以这套坐标为基准。
HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Notes,{family},80,&H00F5F0E8,&H00F5F0E8,&H00332119,&H88000000,-1,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


# ASS 的事件时间精确到百分秒。动画标签的持续时间使用毫秒，需另行换算。
def clock(cs):
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def event(layer, a, b, tags, text):
    return f"Dialogue: {layer},{clock(a)},{clock(b)},Notes,,0,0,0,,{{{tags}}}{text}"


# 把时值拆成简谱记号：减时线条数、附点、延音线条数。录音里吸附不到标准值的时值不加记号。
def value_marks(beats):
    quarter = Fraction(beats).limit_denominator(64)
    if abs(float(quarter) - beats) > 0.018:
        return 0, 0, 0
    if quarter.denominator == 1 and quarter >= 2:
        return 0, 0, int(quarter) - 1
    if quarter == Fraction(3, 2):
        return 0, 1, 0
    for lines in range(4):
        base = Fraction(1, 2 ** lines)
        if quarter == base:
            return lines, 0, 0
        if quarter == base * Fraction(3, 2):
            return lines, 1, 0
    return 0, 0, 0


def row_schedule(groups, total, lead, fade):
    # 两项分别保存上、下行最早可复用的百分秒。同一位置要等上上句淡出，另一位置可提前预读。
    free = [0, 0]
    lead_cs = round(lead * 100)
    for i, group in enumerate(groups):
        start, end = group[0][0], group[-1][1]
        preview = max(0, start - lead_cs)
        if i and start - groups[i - 1][-1][1] <= lead_cs:
            preview = min(preview, groups[i - 1][0][0])
        preview = max(preview, free[i % 2])
        # 行尾可延续到收音后以完成淡出，但还要给同一行位置的下一句腾出时间。
        tail = min(round(fade / 10), total - end)
        if i + 2 < len(groups):
            tail = min(tail, (groups[i + 2][0][0] - end) // 2)
        finish = end + tail
        free[i % 2] = finish
        yield preview, finish, min(fade, (start - preview) * 10), tail * 10


def row_symbols(group, notes, beat_cs):
    """一行里的所有符号：音符，以及够长的休止（用 0 表示）。"""
    symbols = []
    for j, (a, b, *_) in enumerate(group):
        n = notes[j]
        symbols.append(dict(a=a, b=b, note=n, beats=n.get("beats", 1.),
                            rest=False))
        if j+1 < len(group):
            gap = (group[j+1][0]-b)/beat_cs
            if gap >= .70:
                symbols.append(dict(a=b, b=group[j+1][0], note=None, beats=gap, rest=True))
    return symbols


def symbol_row(symbols, size, cx, available):
    """按时值排版：半拍挤在一起，长音按拍数拉开，附点再多占一点。"""
    def advance(sym):
        beats = min(max(float(sym["beats"]), .125), 4.0)
        _, dots, _ = value_marks(sym["beats"])
        # 基准宽度 + 每拍 0.55 个字号：两个半拍之间几乎没有空格，长音后面自然留出空隙。
        return .62 + .55 * beats + .30 * dots
    widths = [advance(sym) for sym in symbols]
    positions = [0.]
    for i in range(1, len(symbols)):
        positions.append(positions[-1] + widths[i-1])
    label = "" if symbols[0]["rest"] else str(symbols[0]["note"]["label"])
    first_left = .58 if any(c in label for c in "#♯b♭") else .29
    em_width = first_left + positions[-1] + widths[-1] + .31
    fitted = min(size, math.floor(available / em_width))
    if fitted < 18:
        raise ValueError("The printed row is too wide. Reduce the margins or split the phrase.")
    width = fitted * em_width
    first = cx - width / 2 + first_left * fitted
    centers = [round(first + p * fitted) for p in positions]
    return fitted, centers, round(cx + width / 2)


# 简谱记号：减时线在数字与低八度点之间，附点是数字右侧的小圆，延音线是数字后面的短横线。
# 每个记号先画一圈放大的深色块再盖主色块，等于给细线加一圈黑边。
# 返回 (类别, 标签, 绘制指令)：矩形（减时线、延音线）可以横向扫色，圆点整颗变色。
def mark_glyphs(x, y, size, beats, color="&HFFFAF6&"):
    lines, dots, dashes = value_marks(beats)
    radius = max(2, round(size*.06))
    top = y + round(size*.40)
    items = []

    def block(x0, y0, w, h):
        items.append(("rect", rf"\an7\pos({x0-1},{y0-1})\p1\bord0\shad0\1c&H00332119&",
                      f"m 0 0 l {w+2} 0 {w+2} {h+2} 0 {h+2}"))
        items.append(("rect", rf"\an7\pos({x0},{y0})\p1\bord0\shad0\1c{color}",
                      f"m 0 0 l {w} 0 {w} {h} 0 {h}"))

    for level in range(lines):
        block(x-round(size*.30), top+round(size*.075*level), round(size*.60), max(2, round(size*.055)))
    for _ in range(dots):
        items.append(("dot", rf"\an7\pos({x+round(size*.34)-radius-1},{y-radius-1})\p1\bord0\shad0\1c&H00332119&",
                      circle_path(radius+1)))
        items.append(("dot", rf"\an7\pos({x+round(size*.34)-radius},{y-radius})\p1\bord0\shad0\1c{color}",
                      circle_path(radius)))
    for k in range(dashes):
        block(x+round(size*(.36+.48*k)), y-round(size*.028), round(size*.40), max(2, round(size*.056)))
    return items


# 用四段三次贝塞尔曲线画实心圆。倒数点和八度点共用几何形状，字号变化时按半径缩放。
def circle_path(radius):
    r = radius
    k = round(.5523*r)
    return (f"m {r} 0 b {r+k} 0 {2*r} {r-k} {2*r} {r} "
            f"b {2*r} {r+k} {r+k} {2*r} {r} {2*r} "
            f"b {r-k} {2*r} 0 {r+k} 0 {r} b 0 {r-k} {r-k} 0 {r} 0")


def compact_ass(groups, schedule, data, settings):
    size, cx, y = (settings.get(k, v) for k,v in (("font_size",56), ("x",960), ("y",854)))
    score_font = settings.get("score_font")
    beat = round(settings.get("beat_seconds", .5)*100)
    if not 18 <= size <= 120 or beat <= 0:
        raise ValueError("Use a font size between 18 and 120 and a positive beat duration.")
    notes = data["notes"]
    placement = settings.get("placement", "center")
    if placement not in ("center", "karaoke"):
        raise ValueError("Use center or karaoke for the row placement.")
    half_width = min(cx, 1920-cx) - max(168, round(size*1.9))
    if half_width <= 0:
        raise ValueError("The rows extend outside the picture. Move --x towards the centre.")
    row_gap = settings.get("row_gap", round(size*2.27))
    accidental_scale = settings.get("accidental_scale", .51)
    if y < 1.65*size or y+row_gap+size > 1080:
        raise ValueError("The rows extend beyond the 1920x1080 canvas. Adjust size/y.")
    events = []
    offset = 0
    requested_size = size
    for i,(group,(preview,finish,fade_in,fade_out)) in enumerate(zip(groups,schedule)):
        symbols = row_symbols(group, notes[offset:offset+len(group)], beat)
        size, centers, line_end = symbol_row(symbols, requested_size, cx, 2*half_width)
        if placement == "karaoke":
            shift = max(0, cx + half_width - line_end)
            shift = -shift if i % 2 == 0 else shift
            centers = [x+shift for x in centers]
        row_y = y + (i%2)*row_gap
        previous_end = groups[i-1][-1][1] if i else 0
        entrance = group[0][0]
        # 首句或前面留白达到 2.8 拍时显示入口提示。预览时间不足三拍时，只画来得及显示的点。
        if (not i or entrance-previous_end >= 2.8*beat) and beat >= 5:
            start = max(previous_end, preview, entrance - 4 * beat)
            radius = max(3, round(size * .12))
            for beats_left in (2, 1, 0):
                end = entrance - (beats_left + 1) * beat
                if end <= start:
                    continue
                # 和卡拉 OK 一样：最后一个点消失后再空一拍才起吹，不是点消失的瞬间起吹。
                x = centers[0] - round(size * (1.0 + .42 * beats_left)) - radius
                tags = (rf"\an7\pos({x},{row_y-radius})\p1\bord1.6\shad0\1c&HFFFAF6&"
                        rf"\fad(0,{min(60, (end-start)*10)})")
                events.append(event(3, start, end, tags, circle_path(radius)))
        # 原谱模式：数字按拍排布，长音写延音线、短音画减时线、附点写在数字右侧；够长的空当写成 0。
        for sym, x in zip(symbols, centers):
            a, b = sym["a"], sym["b"]
            if sym["rest"]:
                rest = rf"\an5\pos({x},{row_y})\fs{size}\bord2\shad0\1c&H8FA3AD&"
                events.append(event(2,preview,finish,rest+rf"\fad({fade_in},{fade_out})","0"))
                for kind,geometry,text in mark_glyphs(x,row_y,size,sym["beats"],color="&H8FA3AD&"):
                    events.append(event(2,preview,finish,
                                        geometry+rf"\fad({fade_in},{fade_out})",text))
                continue
            n = sym["note"]
            raw = str(n["label"]).strip("()（）[]【】")
            digit = next((c for c in raw if c in "1234567"), None)
            if digit is None:
                raise ValueError(f"Expected a numbered pitch, found {raw!r}.")
            accidental = "♯" if any(c in raw for c in "#♯") else "♭" if any(c in raw for c in "b♭") else ""
            if "\u0307" in raw or "\u0323" in raw:
                octave = raw.count("\u0307")-raw.count("\u0323")
            else:
                octave = (int(n["pitch"]) - 60
                          - (0,2,4,5,7,9,11)[int(digit)-1] - (accidental=="♯") + (accidental=="♭")) // 12
            text_glyphs = [(rf"\an5\pos({x},{row_y})\fs{size}", digit)]
            if accidental:
                # Liberation Sans Bold 缺少降号，固定用随附字体绘制该符号。
                glyph_font = r"\fnNoto Sans CJK SC" if score_font == "liberation" and accidental == "♭" else ""
                position = rf"\an5\pos({x-round(size*.40)},{row_y-round(size*.13)})"
                text_glyphs.append((position + rf"\fs{round(size*accidental_scale)}" + glyph_font, accidental))
            radius = max(5,round(size*.135))
            # 低八度点要落在减时线下面：有减时线时把点整体下移，让线在数字和点之间。
            lines, dots, dashes = value_marks(sym["beats"])
            low_dy = .66 + .06*max(0, lines-1)
            dot_glyphs = []
            for dot in range(abs(octave)):
                dy = (round(size*low_dy) + dot*(2*radius+4)) if octave < 0 else -(round(size*.61) + dot*(2*radius+4))
                dot_glyphs.append((rf"\an7\pos({x-radius},{row_y+dy-radius})\p1", circle_path(radius), x, row_y+dy))
            x0 = x-round(size*(.58 if accidental else .29))
            # 裁剪框要盖住延音线和附点，扫色才能把后面的记号也染上。
            x1 = x+round(size*(.31 + .48*dashes + .34*dots))
            span = max(1, x1-x0)

            def moment(cx):
                return a + round(min(max((cx-x0)/span,0.),1.)*(b-a))

            extent = max(row_gap//2, abs(octave)*(2*radius+4)+size)
            y0,y1 = row_y-extent,row_y+extent
            sweep = rf"\clip({x0},{y0},{x0},{y1})\t(0,{(b-a)*10},\clip({x0},{y0},{x1},{y1}))"
            for geometry,text in text_glyphs:
                base = geometry + rf"\bord2.5\shad0\1c&HFFFAF6&\fad({fade_in},{fade_out})"
                events.append(event(2,preview,finish,base,text))
                color = geometry + rf"\bord0\shad0\1c&H70DCFF&\fad(0,{fade_out})" + sweep
                events.append(event(3,a,finish,color,text))
            # 圆点（八度点、附点）不跟着裁剪框切一半，扫到它时整颗变金。
            for geometry,text,dot_x,dot_y in dot_glyphs:
                events.append(event(2,preview,finish,
                                    geometry+rf"\bord2.5\shad0\1c&HFFFAF6&\fad({fade_in},{fade_out})",text))
                events.append(event(3,moment(dot_x),finish,
                                    geometry+rf"\bord0\shad0\1c&H70DCFF&\fad(0,{fade_out})",text))
            # 减时线和延音线随数字横扫；附点整颗变色。
            for kind,geometry,text in mark_glyphs(x,row_y,size,sym["beats"]):
                events.append(event(2,preview,finish,
                                    geometry+rf"\fad({fade_in},{fade_out})",text))
            dot_x = x+round(size*.34)+max(2,round(size*.06))
            for kind,geometry,text in mark_glyphs(x,row_y,size,sym["beats"],color="&H70DCFF&"):
                if kind == "dot":
                    events.append(event(3,moment(dot_x),finish,
                                        geometry+rf"\fad(0,{fade_out})",text))
                else:
                    events.append(event(3,a,finish,
                                        geometry+rf"\fad(0,{fade_out})"+sweep,text))
        offset += len(group)
    family, _ = score_typeface(score_font)
    return HEADER.format(family=family) + "\n".join(events) + "\n"


def make_ass(data, lead, fade, layout=None):
    if not math.isfinite(lead) or lead < 0 or fade < 0:
        raise ValueError("Preview and fade must be nonnegative.")
    notes = data["notes"]
    if not notes:
        raise ValueError("No notes to render.")
    intro = data.get("intro_seconds", 0)
    if not math.isfinite(intro) or intro < 0:
        raise ValueError("The silent lead-in must be a finite, nonnegative duration.")
    clock = Timeline(intro=intro)
    checked, prior = [], clock.subtitle(0)
    for i, n in enumerate(notes, 1):
        # 把片头和工程时间相加后仅做一次 ASS 百分秒舍入。
        a, b = clock.subtitle(n["start"]), clock.subtitle(n["end"])
        if a < prior or b <= a:
            raise ValueError(f"Check note {i}: invalid, overlapping or sub-centisecond interval.")
        label = str(n["label"])
        if not label or any(x in label for x in "{}\\\r\n"):
            raise ValueError(f"Check note {i}: use a plain text label.")
        checked.append((a, b, label,
                        n["phrase"], n.get("beats", 1), n.get("beat_start")))
        prior = b
    groups = [list(group) for _, group in groupby(checked, key=lambda n: n[3])]
    total = clock.subtitle(data["duration"])
    if checked[-1][1] > total:
        raise ValueError("Last note ends after the backing track.")
    # 行调度共用；所有音符都交给 compact_ass 排版。
    schedule = list(row_schedule(groups, total, lead, fade))
    # layout 由调用方传入（来自 core.render_settings.resolve 的结果），不再从 notes.json 读取。
    settings = {**(layout or {}), "beat_seconds": data.get("beat_seconds", .5)}
    return compact_ass(groups, schedule, data, settings)


from .render import (ASS_FILTER, RenderSpec, FrameRange, Cancelled, decode_audio, fit_chain as _fit_chain,
                     fit_name as _fit_name, opaque_command, run_with_progress as _run_with_progress,
                     score_channel_command, still_command, tile_image as _tile_image)


def _stage_ass(ass, work):
    # FFmpeg 在临时目录中使用相对路径，避免盘符、中文和空格进入滤镜表达式。
    folder = Path(work)
    fonts = folder / "fonts"
    fonts.mkdir()
    body = Path(ass).read_text(encoding="utf-8-sig")
    for _, family, path in SCORE_FONTS.values():
        if path == SCORE_FONT or (f"Style: Notes,{family}," in body and path.is_file()):
            shutil.copyfile(path, fonts / path.name)
    shutil.copyfile(ass, folder / "score.ass")


def video(ass, backing, output, duration, background=None, intro=0, alpha=False,
          preview=False, background_video=None, png=False, size="1920x1080", fps=30,
          fit="cover", progress=None, clip=None, cancel=None, overlays=()):
    """Burn the score. alpha/preview renders a transparent score-only channel; otherwise an opaque MP4."""
    output = output.resolve()
    spec = RenderSpec.from_args(size=size, fps=fps, duration=duration, intro=intro, fit=fit)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        _stage_ass(ass, work)
        if alpha or preview or png:
            if png:
                (Path(work) / "frames").mkdir()
            _run_with_progress(score_channel_command(work, spec, png=png, preview=preview),
                               duration + intro, progress, work)
            if png:
                dest = Path(output)
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.move(str(Path(work) / "frames"), str(dest))
            else:
                target = "alpha.webm" if preview else "alpha.mov"
                (Path(work) / target).replace(output)
            return
        span = FrameRange.select(spec,*clip) if clip else None
        # 只解码到样片终点，保留重采样滤波器的边界余量。
        until = max(.1, span.stop/spec.fps - intro + .1) if span else None
        decode_audio(backing, work, cancel, until)
        _run_with_progress(opaque_command(work, spec, background=background,
                                          background_video=background_video, span=span, overlays=overlays),
                           (span.stop-span.first)/spec.fps if span else duration+intro, progress, work, cancel)
        if cancel is not None and cancel.is_set():
            raise Cancelled("预览已取消")
        # 只有 FFmpeg 完整退出才替换目标视频；渲染中的半成品位于临时目录。
        (Path(work) / "complete.mp4").replace(output)


def preview(ass, output, time, background=None, background_video=None, size="1920x1080",
            fit="cover", fps=30, cancel=None, overlays=()):
    """Render one frame of the score for a quick look at the current style."""
    output = output.resolve()
    spec = RenderSpec.from_args(size=size, fps=fps, duration=0., intro=0., fit=fit)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        _stage_ass(ass, work)
        _run_with_progress(still_command(work, spec, time=time, background=background,
                                     background_video=background_video, overlays=overlays),
                       0, None, work, cancel)
        if cancel is not None and cancel.is_set():
            raise Cancelled("预览已取消")
        result = Path(work) / "preview.png"
        if not result.is_file():
            raise ValueError("未生成静帧，请检查背景素材和预览时间。")
        result.replace(output)


def badge_event(data, end_seconds, layout=None):
    """常驻角标：♩=BPM · 1=调。只有 layout['badge'] 为真时才生成（设置来自 render.json）。"""
    if not (layout or {}).get("badge"):
        return ""
    beat = data.get("beat_seconds")
    bpm = 60 / float(beat) if beat else 0
    names = ("C", "#C", "D", "#D", "E", "F", "#F", "G", "#G", "A", "#A", "B")
    key = names[int(data.get("source_shift") or 0) % 12]
    parts = [str(data.get("title") or ""), f"♩={bpm:.0f}" if bpm else "", f"1={key}"]
    text = " · ".join(part for part in parts if part)
    seconds = max(0.0, float(end_seconds))
    stamp = f"{int(seconds // 3600)}:{int(seconds % 3600 // 60):02d}:{seconds % 60:05.2f}"
    return (f"Dialogue: 0,0:00:00.00,{stamp},Notes,,0,0,0,,"
            f"{{\\an7\\pos(40,40)\\fnNoto Sans CJK SC\\fs34\\b0\\c&HFFFFFF&\\bord2}}{text}\n")
