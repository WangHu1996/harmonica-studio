"""正式录音日志。控制线程增量写单声道 float32，进程退出后按完整采样帧恢复。"""
import json
import os
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from core.store import project_lock, write_json


def validate(key):
    if not isinstance(key, str) or len(key) != 24 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("无效的恢复编号")
    return key


class Journal:
    def __init__(self, root, key, metadata):
        self.folder = Path(root) / "recovery" / validate(key)
        self.folder.mkdir(parents=True)
        self.guard = project_lock(self.folder)
        self.guard.__enter__()
        self.written = 0
        try:
            write_json(self.folder / "info.json", metadata)
            self.stream = (self.folder / "input.f32").open("xb")
        except BaseException:
            self.guard.__exit__(None, None, None)
            raise

    def append(self, capture):
        # 只读取已由回调发布的区间，不触碰回调正在写入的样本。
        capture._sync()
        end = capture.position
        if end > self.written:
            self.stream.write(memoryview(capture.audio[self.written:end]).cast("B"))
            self.stream.flush()
            self.written = end

    def close(self):
        try:
            with self.stream:
                os.fsync(self.stream.fileno())
        finally:
            self.guard.__exit__(None, None, None)


def discard(folder):
    for name in ("info.json", "input.f32", ".workflow.lock"):
        (folder / name).unlink(missing_ok=True)
    try:
        folder.rmdir()
    except OSError:
        pass  # 未知文件留在原位，绝不递归删除。


@contextmanager
def open_log(root, key):
    folder = root / "recovery" / validate(key)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("恢复文件不存在")
    with project_lock(folder):
        info = json.loads((folder / "info.json").read_text(encoding="utf8"))
        raw = folder / "input.f32"
        if info["rate"] not in (44100, 48000) or not info["spans"]:
            raise ValueError("恢复文件格式无效")
        yield folder, info, raw


def pending(root, state):
    results = []
    for entry in sorted((root / "recovery").glob("*/info.json")):
        key = entry.parent.name
        try:
            with open_log(root, key) as (folder, info, raw):
                count = raw.stat().st_size // 4
                committed = any(t.get("recovery") == key for t in state["takes"])
                if not committed and count:
                    results.append(dict(id=key, created=info["created"], first=info["spans"][0]["id"],
                                        seconds=round(count/info["rate"], 2)))
            if committed or not count:
                discard(folder)
        except (OSError, KeyError, ValueError, TypeError):
            continue  # 其他窗口仍在录制，或日志损坏。保留原始文件。
    return results


def read_samples(raw):
    return np.fromfile(raw, dtype="<f4", count=raw.stat().st_size//4)
