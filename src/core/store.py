"""工程持久化边界。一次读改写只由调用方获取一次工程锁。"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from exports.midi import project_midi_bytes

from .project import calibration_state, compact_project, order_project, read_project


def snapshot(doc):
    """从同一份原始字节生成工作副本和版本，避免两次读取之间时间表被替换。"""
    raw = Path(doc).read_bytes()
    return compact_project(json.loads(raw.decode("utf-8-sig"))), hashlib.sha256(raw).hexdigest()


@contextmanager
def atomic_output(path, mode, **options):
    stream = tempfile.NamedTemporaryFile(mode, dir=path.parent, delete=False, **options)
    temporary = Path(stream.name)
    try:
        with stream:
            yield stream
        # Windows 上目标文件正被校时页或杀毒软件读取时，改名会短暂报“拒绝访问”，重试几次再放弃。
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 5:
                    raise ValueError(f"无法写入 {path}，请先关闭正在读取它的校时页或其他程序。") from None
                time.sleep(.2)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    with atomic_output(path, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def write_project(path, data):
    # 调用方持有工程锁。先保留旧排版，再替换时间工程；失败只回滚本次创建的文件。
    from . import project, render_settings
    path = Path(path)
    created = False
    if path.is_file() and not (path.parent / render_settings.RENDER_FILE).exists():
        _, layout = project.migrate(json.loads(path.read_text(encoding="utf-8-sig")))
        if layout is not None:
            created = render_settings.adopt_legacy(path.parent, layout)
    try:
        write_json(path, order_project(data))
    except BaseException:
        if created:
            (path.parent / render_settings.RENDER_FILE).unlink(missing_ok=True)
        raise


def write_binary(path, payload):
    with atomic_output(path, "wb") as stream:
        stream.write(payload)


def save_midi_project(doc, data):
    """调用方持有工程锁。工程写入失败时恢复旧 MIDI。"""
    payload = project_midi_bytes(data)
    target = doc.with_name("melody.mid")
    try:
        previous = target.read_bytes()
    except FileNotFoundError:
        previous = None
    if previous == payload:
        write_project(doc, data)
        return
    write_binary(target, payload)
    try:
        write_project(doc, data)
    except (OSError, ValueError, TypeError):
        if previous is None:
            target.unlink(missing_ok=True)
        else:
            write_binary(target, previous)
        raise


def check_midi_generation(out, mode):
    doc = out / "notes.json"
    ready = doc.is_file()
    if ready and calibration_state(read_project(doc))[2]:
        raise ValueError("整曲 MIDI 已校准，不能重新生成。可使用新的输出目录。")
    if mode != "replace" and (ready or (out / "melody.mid").is_file()):
        raise ValueError("输出目录已有 MIDI 或时间表，请确认备份后再生成。")


def backup_midi_project(out):
    """在工程锁内备份上一次生成的文件。时间戳和随机后缀允许连续生成。"""
    paths = [out / name for name in ("melody.mid", "notes.json", "score.ass")]
    if not any(path.is_file() for path in paths[:2]):
        return None
    folder = out / "backups"
    folder.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory(prefix=".midi-", dir=folder) as temporary:
        staged = Path(temporary)
        for path in paths:
            if path.is_file():
                shutil.copy2(path, staged / path.name)
        target = folder / f"midi-{stamp}-{staged.name.removeprefix('.midi-')}"
        staged.rename(target)
    return target


# 分块计算文件内容的 SHA-256；只改文件名或移动目录不会改变内容指纹。
def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def project_lock(directory):
    # 锁由操作系统持有，句柄关闭时释放；磁盘上留有 .workflow.lock 并不表示仍有任务运行。
    with (directory / ".workflow.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError("工程正在生成或保存，请完成后重试。") from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BlockingIOError("工程正在生成或保存，请完成后重试。") from exc
        yield
