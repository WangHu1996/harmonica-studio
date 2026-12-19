"""工程文件相关的纯函数：路径推导、校准标记、最近打开记录。

notes.json（时间工程）只保存时间与校准事实；排版/渲染设置从 v1.1 起移到同目录的
render.json（见 core.render_settings）。旧版 v1.0 仍可读取：read_project 会把其中
的 layout 一次性搬到 render.json，再把数据升级到当前 FORMAT_VERSION。
"""
import json
from itertools import groupby
from pathlib import Path

LAST_FILE = Path(__file__).resolve().parents[2] / ".last.json"
FORMAT_VERSION = "v1.1"
PROJECT_FIELDS = (
    "format_version", "title", "calibrated", "calibrated_phrases",
    "duration", "beat_seconds", "meter", "source_shift", "midi_program",
    "original", "backing", "background", "intro_seconds", "beat_phase", "rhythm_zero",
    "common_offset_seconds", "original_to_backing_map", "review_sync_seconds",
    "timing_edited", "auto_inputs", "notes",
)
NOTE_FIELDS = frozenset({"pitch", "label", "phrase", "start", "end", "beat_start", "beats", "backing_pitch"})


def _upgrade_v1_0(data):
    """v1.0 → v1.1：layout 迁出 notes.json，交回调用方转存 render.json。"""
    upgraded = dict(data)
    upgraded["format_version"] = "v1.1"
    layout = upgraded.pop("layout", None)
    return upgraded, layout if isinstance(layout, dict) else None


# 每个旧版本 → 升级一步的函数；返回 (升级后的数据, 被移出的旧 layout 或 None)。
MIGRATIONS = {"v1.0": _upgrade_v1_0}


def migrate(data):
    """把旧格式逐版升级到 FORMAT_VERSION，返回 (数据副本, 被移出的 layout 或 None)。

    没有 format_version 的早期文件按 v1.0 处理。
    """
    if not isinstance(data, dict):
        raise ValueError("notes.json 的顶层必须是 JSON 对象。")
    version = data.get("format_version") or "v1.0"
    migrated = dict(data)
    layout = None
    seen = set()
    while version != FORMAT_VERSION:
        step = MIGRATIONS.get(version)
        if step is None or version in seen:
            raise ValueError(f"不支持 notes.json 格式版本 {version!r}，当前支持 {FORMAT_VERSION}。")
        seen.add(version)
        migrated, moved = step(migrated)
        layout = moved if moved is not None else layout
        version = migrated.get("format_version")
    return migrated, layout


def song_name(title, folder):
    """歌名：优先手填，其次文件夹名，最后兜底“未命名”。"""
    text = (title or "").strip()
    if text:
        return text
    return Path(folder).name if folder else "未命名"


def output_dir(folder, out):
    """优先用手填路径，其次用已有工程目录。新歌曲直接写入歌曲目录。"""
    text = (out or "").strip()
    if text:
        return Path(text).expanduser()
    root = Path(folder).expanduser()
    candidates = (root, root / "自动出谱", root / "out")
    return next((path for name in ("notes.json", "melody.mid") for path in candidates
                 if (path / name).is_file()), root)


def source_dir(doc):
    """旧工程的素材在输出目录的上一级，入库工程则与 notes.json 同级。"""
    root = doc.parent
    return root.parent if root.name in ("自动出谱", "out") else root


def notes_path(out):
    return Path(out) / "notes.json"


def validate_format(data):
    """检查顶层与版本：接受当前版本，也接受可逐版迁移的旧版本（不修改数据）。"""
    if not isinstance(data, dict):
        raise ValueError("notes.json 的顶层必须是 JSON 对象。")
    version = data.get("format_version") or "v1.0"
    if version != FORMAT_VERSION and version not in MIGRATIONS:
        raise ValueError(f"不支持 notes.json 格式版本 {version!r}，当前支持 {FORMAT_VERSION}。")
    return data


def read_project(path):
    """读取并升级 notes.json；v1.0 的 layout 会在同目录转存为 render.json。"""
    path = Path(path)
    data, legacy_layout = migrate(json.loads(path.read_text(encoding="utf-8-sig")))
    if legacy_layout is not None:
        from .render_settings import adopt_legacy
        adopt_legacy(path.parent, legacy_layout)
    return data


def order_project(data):
    return {key: data[key] for key in PROJECT_FIELDS if key in data}


def notes_by_phrase(notes):
    return {phrase: list(group) for phrase, group in groupby(notes, key=lambda n: n.get("phrase", 1))}


def calibration_state(data):
    phrases = set(notes_by_phrase(data.get("notes", [])))
    overall = data.get("calibrated") is True
    confirmed = set(data.get("calibrated_phrases", phrases if overall else ())) & phrases
    ready = bool(phrases) and confirmed == phrases
    return confirmed, ready, overall and ready


def compact_note(note):
    result = {key: value for key, value in note.items() if key in NOTE_FIELDS}
    if result.get("backing_pitch") == result.get("pitch"):
        result.pop("backing_pitch", None)
    return result


def compact_project(data):
    """只保存当前工作流读取的工程和音符字段。"""
    validate_format(data)
    result = {key: data[key] for key in PROJECT_FIELDS if data.get(key) is not None}
    result["format_version"] = FORMAT_VERSION
    notes = [compact_note(note) for note in data.get("notes", [])]
    result["notes"] = notes
    if isinstance(result.get("auto_inputs"), dict):
        result["auto_inputs"] = {key: value for key, value in result["auto_inputs"].items()
                                 if key in ("files", "bpm", "source_shift")}
    confirmed, _, overall = calibration_state(data)
    if data.get("manually_reviewed"):
        result["timing_edited"] = True
    # 旧版在句中复制到后面时可能把一个编号拆成两段。分配独立编号，保留原有分句。
    seen = set()
    next_id = max(notes_by_phrase(notes), default=0) + 1
    for phrase, group in groupby(notes, key=lambda n: n.get("phrase", 1)):
        if phrase in seen:
            for note in group:
                note["phrase"] = next_id
            if phrase in confirmed:
                confirmed.add(next_id)
            next_id += 1
        seen.add(phrase)
    result.update(calibrated_phrases=sorted(confirmed), calibrated=overall)
    return order_project(result)


def read_calibration(out):
    try:
        data = read_project(notes_path(out))
        _, ready, calibrated = calibration_state(data)
        return calibrated, ready
    except (OSError, ValueError, TypeError):
        return False, False


def read_calibrated(out):
    return read_calibration(out)[0]


def set_calibrated(out, value):
    """只在全曲乐句都已确认时允许标记整体校准。"""
    from .store import project_lock, save_midi_project, write_project

    path = notes_path(out)
    if not path.is_file():
        return False
    try:
        with project_lock(path.parent):
            data = compact_project(read_project(path))
            if value and not calibration_state(data)[1]:
                return False
            data["calibrated"] = bool(value)
            if value:
                save_midi_project(path, data)
            else:
                write_project(path, data)
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError):
        return False
    return True


def load_last():
    try:
        return json.loads(LAST_FILE.read_text(encoding="utf-8")).get("folder", "")
    except (OSError, ValueError):
        return ""


def save_last(folder):
    try:
        LAST_FILE.write_text(json.dumps({"folder": (folder or "").strip()}, ensure_ascii=False),
                             encoding="utf-8")
        return True
    except OSError:
        return False
