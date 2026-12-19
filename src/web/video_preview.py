"""导出页预览专用的成片时间轴、音源列表和可定位的 MP4 响应。"""
from itertools import groupby
from pathlib import Path

from core import project, media
from core.timeline import Timeline


def sources(doc, fields, data):
    root = Path(fields["folder"] or doc.parent).expanduser()
    record = fields.get("record")
    return dict(backing=media.project_media(doc, data, root).get("backing"),
                record=root / Path(record).expanduser() if record else None,
                mix=doc.parent / "recordings" / "整曲混音.wav")


def describe(doc, fields):
    data = project.read_project(doc)
    intro = data.get("intro_seconds", 0.)
    phrases = []
    for _, group in groupby(data["notes"], lambda n:n["phrase"]):
        notes = list(group)
        phrases.append(dict(start=notes[0]["start"]+intro, end=notes[-1]["end"]+intro,
                            label=" ".join(str(n["label"]) for n in notes[:6])))
    tracks = {key:path.name for key,path in sources(doc,fields,data).items() if path and path.is_file()}
    clock = Timeline(intro=intro)
    return dict(duration=data["duration"]+intro, intro=intro, phrases=phrases, tracks=tracks,
                samples=clock.origin+clock.sample(data["duration"]), rate=clock.rate)


def serve_clip(handler, stream):
    """支持浏览器拖动视频进度条，按单段 Range 发送，不将整个视频读进内存。"""
    size = stream.seek(0, 2)
    start, end = 0, size-1
    header = handler.headers.get("Range")
    if header:
        try:
            unit, value = header.split("=", 1)
            left, right = value.split("-", 1)
            if unit != "bytes" or "," in value:
                raise ValueError
            if left:
                start = int(left)
                if right:
                    end = min(end, int(right))
            else:
                start = max(0, size-int(right))
            if not 0 <= start <= end < size:
                raise ValueError
        except ValueError:
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{size}")
            handler.end_headers()
            return
    handler.send_response(206 if header else 200)
    handler.send_header("Content-Type","video/mp4")
    handler.send_header("Accept-Ranges","bytes")
    handler.send_header("Cache-Control","no-store")
    if header:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    remaining = end-start+1
    handler.send_header("Content-Length",str(remaining))
    handler.end_headers()
    stream.seek(start)
    try:
        while remaining:
            chunk = stream.read(min(remaining, 256*1024))
            if not chunk:
                break
            handler.wfile.write(chunk)
            remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        pass
