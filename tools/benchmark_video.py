"""用演示工程与固定测试图测量真实 1080p30 编码，不修改歌曲文件。"""
import json
from pathlib import Path
import sys
import tempfile
import time

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from core.timeline import Timeline
from exports.subtitles import make_ass, video


def main():
    demo = ROOT / "demo" / "sarabande"
    data = json.loads((demo / "out" / "notes.json").read_text(encoding="utf8"))
    data.update(duration=10., intro_seconds=0.)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        image = root / "test.png"
        Image.linear_gradient("L").resize((1920,1080)).convert("RGB").save(image)
        ass = root / "score.ass"
        ass.write_text(make_ass(data,2.4,160), encoding="utf-8-sig")
        output = root / "test.mp4"
        start = time.perf_counter()
        video(ass,demo/"original.flac",output,10.,background=image,fps=30,size="1920x1080")
        elapsed = time.perf_counter()-start
        print(json.dumps(dict(seconds=elapsed, frames=Timeline().frames(10.), fps=300/elapsed,
                              output_bytes=output.stat().st_size),indent=2))


if __name__ == "__main__":
    main()
