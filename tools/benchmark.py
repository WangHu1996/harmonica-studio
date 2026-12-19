"""本机离线基准。固定音频和随机种子，不打开声卡，也不访问用户工程。"""
import argparse
import json
from pathlib import Path
import platform
import statistics
import sys
import time

import numpy as np
import scipy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from audio import engine, meter, pcm
from audio.features import beat_grid
from audio.recording import assemble, mixdown, settings
from core.project import read_project
from exports.midi import project_midi_bytes


def measure(operation, runs, batch=1):
    operation()  # 预热依赖和文件缓存
    elapsed = []
    for _ in range(runs):
        start = time.perf_counter_ns()
        for _ in range(batch):
            operation()
        elapsed.append((time.perf_counter_ns()-start)/1e6/batch)
    return dict(median_ms=statistics.median(elapsed), p95_ms=float(np.percentile(elapsed, 95)), batch=batch)


def callback_benchmark(decoded, dry, backing):
    """复用缓冲区，模拟 48 kHz 输出，包含 16 kHz 原曲重采样及两条同速轨道。"""
    import sounddevice as sd
    core = engine.AudioEngine(48000, len(dry))
    engine.Track(decoded, rate=16000).attach(core, 48000)
    engine.Track(dry, .25).attach(core, 48000)
    engine.Track(backing).attach(core, 48000)
    ffi = sd._ffi
    callback = ffi.cast("PaStreamCallback*", core.callback)
    handle = ffi.cast("void*", core.userdata)
    output = ffi.new("float[]", 1024)

    def run():
        core.heartbeat()
        core.seek(48000)
        if callback(ffi.NULL, output, 512, ffi.NULL, 0, handle):
            raise RuntimeError("模拟音频流意外停止")
    return run


def benchmark(runs):
    demo = ROOT / "demo/sarabande"
    audio = demo / "original.flac"
    project = demo / "out/notes.json"
    decoded = pcm.decode(audio)
    dry = pcm.mono_pcm(decoded, pcm.ANALYSIS_RATE)
    backing = np.random.default_rng(2026).normal(0, .03, (len(dry), 2)).astype("float32")
    mix = settings({})
    spans = [dict(id=i, start=i, end=i+1) for i in range(9)]
    choices = {str(i): dict(take=str(i%2)) for i in range(9)}
    block = dry[:4800]
    tests = {
        "decode_16k": (lambda: pcm.decode(audio), 1),
        "beat_grid": (lambda: beat_grid(decoded), 1),
        "resample_16k_to_48k": (lambda: pcm.mono_pcm(decoded, pcm.ANALYSIS_RATE), 1),
        "join_9_phrases": (lambda: assemble(len(dry), spans, choices, lambda key: (dry, 0), mix), 1),
        "stereo_reverb": (lambda: mixdown(dry, backing, mix), 1),
        "read_project_and_midi": (lambda: project_midi_bytes(read_project(project)), 10),
        "meter_4800_numpy": (lambda: meter.numpy_levels(block), 500),
        "meter_4800_selected": (lambda: meter.levels(block), 500),
    }
    if engine.available():
        tests["callback_512_three_tracks"] = (callback_benchmark(decoded, dry, backing), 100)
    return dict(python=platform.python_version(), platform=platform.platform(), numpy=np.__version__,
                scipy=scipy.__version__, backend=meter.BACKEND, seconds=len(decoded)/pcm.ANALYSIS_RATE,
                runs=runs, timings={name: measure(fn, runs, batch) for name, (fn, batch) in tests.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs 必须为正数")
    report = json.dumps(benchmark(args.runs), indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report+"\n", encoding="utf-8")
    print(report)
