"""Export a timed project as a printable numbered (简谱) score.

The rhythm uses the same `beat_start`/`beats` fields as the video and MIDI, so the printed
sheet matches what is heard. Output is one PNG per A4 page, drawn with Pillow.
"""
from functools import lru_cache
from itertools import groupby
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont

from core.project import read_project, source_dir

from .fonts import SCORE_FONT, score_typeface
from .subtitles import value_marks

PAGE = (1240, 1754)          # A4 at 150 dpi
MARGIN = 84
EM = 54                      # digit size in pixels
SMALL = 24
TITLE = 44
NOTE_LEFT = MARGIN + 124
BAR_GAP = .65                 # 小节线和留白所占的字号倍数
BEAT_EPSILON = 1e-6

@lru_cache(maxsize=16)
def font(size, path=SCORE_FONT):
    return ImageFont.truetype(str(path), max(1, size))


def label(note):
    raw = str(note.get("label", "")).strip("()（）[]【】")
    digit = next((c for c in raw if c in "1234567"), "0")
    # 升降号沿用紧凑谱的 # / b。
    acc = "#" if any(c in raw for c in "#♯") else "b" if any(c in raw for c in "b♭") else ""
    degrees = (0, 2, 4, 5, 7, 9, 11)
    pitch = int(note.get("pitch", 60))
    octave = (pitch - 60 - degrees[int(digit) - 1] - (acc == "#") + (acc == "b")) // 12
    return digit, acc, octave


def split_at_bars(start, duration, meter):
    pos, end = start, start + duration
    while end - pos > BEAT_EPSILON:
        bar = int((pos + BEAT_EPSILON) // meter)
        stop = min(end, (bar + 1) * meter)
        yield bar, stop - pos
        pos = stop


def rest_values(duration):
    table = (4.0, 3.0, 2.0, 1.5, 1.0, .75, .5, .375, .25, .125)
    out, left = [], duration
    while left + BEAT_EPSILON >= .125:
        value = next(v for v in table if v <= left + BEAT_EPSILON)
        out.append(value)
        left -= value
    return out


def append_rests(bars, start, end, meter):
    for bar, length in split_at_bars(start, end - start, meter):
        for value in rest_values(length):
            bars.setdefault(bar, []).append(dict(digit="0", acc="", oct=0, beats=value, tie=False))


def phrase_measures(data, meter, beat_seconds):
    """Yield each phrase's measure fragments in score order."""
    zero = data.get("rhythm_zero")
    if zero is None:
        zero = data.get("beat_phase") or 0.
    notes = []
    for note in sorted(data["notes"], key=lambda note: note["start"]):
        start = note.get("beat_start")
        if start is None:
            start = (note["start"] - zero) / beat_seconds
        length = note.get("beats")
        if length is None:
            length = (note["end"] - note["start"]) / beat_seconds
        if not math.isfinite(start) or not BEAT_EPSILON < length < math.inf:
            raise ValueError("简谱音符的起音拍位或时值无效。")
        notes.append((note, start, length))
    if not notes:
        raise ValueError("简谱需要至少一个音符。")

    # 略过首音前的整小节，并保留首音所在小节的前置休止。
    offset = int((notes[0][1] + BEAT_EPSILON) // meter) * meter
    phrases = [list(group) for _, group in groupby(notes, key=lambda item: item[0].get("phrase", 1))]
    for index, phrase in enumerate(phrases):
        bars = {}
        beat = phrase[0][1] - offset if index else 0.
        for note, start, length in phrase:
            start -= offset
            if start - beat > .24:
                append_rests(bars, beat, start, meter)
            digit, acc, octave = label(note)
            pieces = list(split_at_bars(start, length, meter))
            for piece_index, (bar, piece) in enumerate(pieces):
                bars.setdefault(bar, []).append(dict(digit=digit, acc=acc, oct=octave, beats=piece,
                                                     tie=piece_index < len(pieces) - 1))
            beat = max(beat, start + length)
        if index + 1 < len(phrases):
            # 句间休止接在前句末尾，下一句换行时直接从首音开始。
            next_start = phrases[index + 1][0][1] - offset
            append_rests(bars, beat, next_start, meter)
            beat = max(beat, next_start)
        # 一个乐句可能在小节中间结束，同一小节的后半段接在下一句。
        yield [(bar, marks, (bar + 1) * meter <= beat + BEAT_EPSILON)
               for bar, marks in sorted(bars.items())]


def symbol_width(sym):
    lines, dots, dashes = value_marks(sym["beats"])
    return .95 + .55 * dashes + .30 * dots + (.34 if sym["acc"] else 0.)


def measure_rows(measures, available):
    widths = [sum(map(symbol_width, marks)) + (BAR_GAP if barline else 0.)
              for _, marks, barline in measures]
    total = sum(widths)
    # 略宽时微缩字号，尽量让一句完整显示在同一行。
    if measures and total * .88 <= available:
        yield measures, total
        return
    row, width = [], 0.
    for measure, measure_width in zip(measures, widths):
        if row and width + measure_width > available:
            yield row, width
            row, width = [], 0.
        row.append(measure)
        width += measure_width
    if row:
        yield row, width


def draw_symbol(draw, x, y, em, sym, typeface):
    """Draw one numbered symbol centred at x, baseline centred at y. Returns its width."""
    lines, dots, dashes = value_marks(sym["beats"])
    w = em * symbol_width(sym)
    cx = x + em * .48
    if sym["acc"]:
        draw.text((cx - em * .44, y), sym["acc"], font=font(round(em * .55), typeface),
                  fill=(20, 20, 20), anchor="mm")
    draw.text((cx, y), sym["digit"], font=font(round(em), typeface), fill=(20, 20, 20), anchor="mm")
    r = max(2, round(em * .07))
    for k in range(abs(sym["oct"])):
        dy = (y - em * .60 - k * (2 * r + 3)) if sym["oct"] > 0 else (y + em * .74 + k * (2 * r + 3))
        draw.ellipse((cx - r, dy - r, cx + r, dy + r), fill=(20, 20, 20))
    for k in range(lines):
        top = y + em * .50 + k * em * .09
        draw.rectangle((cx - em * .24, top, cx + em * .24, top + max(2, em * .05)), fill=(20, 20, 20))
    if dots:
        draw.ellipse((cx + em * .36, y - em * .02, cx + em * .36 + max(2, em * .10), y - em * .02 + max(2, em * .10)),
                     fill=(20, 20, 20))
    for k in range(dashes):
        left = cx + em * (.44 + .55 * k)
        draw.rectangle((left, y - em * .05, left + em * .42, y + em * .02), fill=(20, 20, 20))
    if sym.get("tie"):
        draw.arc((cx - em * .12, y - em * .70, cx + em * .22, y - em * .30), 200, 340, fill=(20, 20, 20), width=2)
    return w


def render(data, out_dir, title=None, score_font=None):
    _, typeface = score_typeface(score_font)
    meter = float(data.get("meter") or 4.0)
    beat_seconds = float(data.get("beat_seconds") or .5)
    if not (BEAT_EPSILON < meter < math.inf and 0. < beat_seconds < math.inf):
        raise ValueError("简谱拍号和每拍时长必须为正数。")
    title = title or "简谱"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    em = float(EM)
    avail = PAGE[0] - MARGIN - NOTE_LEFT
    pages = []
    page_no = 1

    def new_page(first=False):
        img = Image.new("RGB", PAGE, "white")
        draw = ImageDraw.Draw(img)
        if first:
            # 歌名居中放大，调号/速度/拍号另起一行小字靠左，再留出一段空白给正曲。
            draw.text((PAGE[0] / 2, 62), title, font=font(TITLE + 16), fill=(15, 15, 15), anchor="mt")
            names = ("C", "#C", "D", "#D", "E", "F", "#F", "G", "#G", "A", "#A", "B")
            tonic = names[int(data.get("source_shift") or 0) % 12]
            meta = f"1 = {tonic}        速度 {60 / beat_seconds:.0f}        {int(meter)}/4"
            draw.text((MARGIN, 170), meta, font=font(SMALL), fill=(60, 60, 60))
            return img, draw, 292
        draw.text((MARGIN, 34), title, font=font(SMALL), fill=(110, 110, 110))
        draw.text((PAGE[0] - MARGIN - 130, 34), f"第 {page_no} 页", font=font(SMALL), fill=(110, 110, 110))
        return img, draw, MARGIN + 50

    img, draw, y = new_page(first=True)
    for phrase, measures in enumerate(phrase_measures(data, meter, beat_seconds), start=1):
        for index, (row, width) in enumerate(measure_rows(measures, avail / em)):
            first_row = index == 0
            gap = em * .45 if first_row and phrase > 1 else 0.
            page_break = y + gap + em * 1.1 > PAGE[1] - MARGIN
            if page_break:
                path = out_dir / f"{title} 简谱_{page_no}.png"
                img.save(path)
                pages.append(path)
                page_no += 1
                img, draw, y = new_page()
            else:
                y += gap
            caption = f"第 {phrase} 句" if first_row else (f"第 {phrase} 句续" if page_break else "")
            draw_line(draw, row, y, min(em, avail / width), typeface, caption)
            y += em * 2.25

    path = out_dir / f"{title} 简谱_{page_no}.png"
    img.save(path)
    pages.append(path)
    return pages


def draw_line(draw, measures, y, em, typeface, caption):
    if caption:
        draw.text((MARGIN, y - 15), caption, font=font(22), fill=(36, 79, 99), anchor="lm")
    draw.text((MARGIN, y + 16 if caption else y), f"小节 {measures[0][0] + 1}", font=font(18),
              fill=(100, 110, 110), anchor="lm")
    x = NOTE_LEFT
    for _, notes, barline in measures:
        for sym in notes:
            x += draw_symbol(draw, x, y, em, sym, typeface)
        if barline:
            draw.line((x + em * .18, y - em * .70, x + em * .18, y + em * .70), fill=(45, 45, 45), width=2)
            x += em * BAR_GAP


def _save_pdf(pages, target):
    # 关闭每个源 PNG 文件，以便 Windows 上立即清理仅用于生成 PDF 的临时目录。
    images = []
    try:
        for page in pages:
            with Image.open(page) as image:
                images.append(image.convert("RGB"))
        first, *rest = images
        first.save(target, save_all=True, append_images=rest, resolution=150)
    finally:
        for image in images:
            image.close()


def render_file(json_path, out_dir=None, title=None, pdf=False, *, png=True, score_font=None):
    path = Path(json_path)
    data = read_project(path)
    title = title or data.get("title") or source_dir(path).name
    folder = Path(out_dir) if out_dir else path.parent
    target = folder / f"{title} 简谱.pdf"
    if pdf and not png:
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder) as temporary:
            _save_pdf(render(data, temporary, title, score_font), target)
        return [target]
    pages = render(data, folder, title, score_font)
    if pdf:
        _save_pdf(pages, target)
        pages.append(target)
    return pages
