"""命令行、工作台和校时服务共用的工程素材解析。"""
from pathlib import Path

from .project import source_dir


AUDIO = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aif", ".aiff"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEOS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
# 自己吹的录音只当音轨用，不参与“原曲/伴奏”的自动识别。
BACKGROUND_TAGS = ("封面", "背景", "cover", "background", "壁纸", "wallpaper")
SCORE_IMAGE_TAGS = ("谱", "tab", "score", "简谱", "吉他", "五线")
STYLE_PREVIEW = "样式预览.png"
TAKE_TAGS = ("录音", "口琴", "harmonica", "record", "take", "演奏")


# 候选文件数量有歧义或缺文件时，提示使用者用对应参数指定。
def _one(files, role):
    if len(files) != 1:
        names = ", ".join(p.name for p in files) or "(none)"
        raise ValueError(f"Specify --{role} explicitly. Candidates: {names}")
    return files[0]


def score_title_warning(folder, score, original):
    """同一系列的曲名明确不同时提醒核对。通用文件名和用户自定义别名仍可使用。"""
    if not score or not original:
        return ""
    name = folder.name.casefold()
    audio_names = {name, f"{name} 原曲", f"{name} 原曲+伴奏", f"{name} original"}
    if original.stem.casefold() not in audio_names:
        return ""
    series, _, title = folder.name.partition(" ")
    score_series, _, score_title = score.stem.partition(" ")
    score_title = score_title.strip()
    if not title or not score_title or series.casefold() != score_series.casefold():
        return ""
    if score_title.casefold() in {"谱子", "简谱", "曲谱", "口琴谱", "score", "tab"}:
        return ""
    if title.casefold() in score_title.casefold() or score_title.casefold() in title.casefold():
        return ""
    return f"谱子文件名是《{score_title}》，原曲文件名是《{title}》。请核对是否为同一首曲子。"


def score_candidates(folder, files):
    """优先同名谱子。其余 TXT 只有一个时也支持自动选择。"""
    texts = [path for path in files if path.suffix.lower() == ".txt"]
    named = [path for path in texts if path.stem.casefold() == folder.name.casefold()]
    return named or texts


def recording_files(files):
    return [p for p in files if p.suffix.lower() in AUDIO and any(t in p.stem.lower() for t in TAKE_TAGS)]


def _audio_assets(files, original=None, backing=None):
    audio = [p for p in files if p.suffix.lower() in AUDIO]
    takes = recording_files(audio)
    if takes and len(takes) < len(audio):
        audio = [p for p in audio if p not in takes]
    if original is None and backing is None and len(audio) == 1:
        # 包括入库时命名为「原曲+伴奏」的单音轨。
        return audio[0], audio[0]
    explicit_original = original is not None
    # 显式路径优先，其次用文件名标记识别伴奏，最后才在剩余音频中找原曲。
    if backing is None:
        candidates = [p for p in audio if p != original and
                      any(tag in p.stem.lower() for tag in ("伴奏", "backing", "off vocal", "karaoke"))]
        if candidates:
            backing = _one(candidates, "backing")
    if original is None:
        candidates = [p for p in audio if p != backing]
        named = [p for p in candidates if any(tag in p.stem.lower() for tag in ("原曲", "original"))]
        original = _one(named or candidates, "original")
    if backing is None and len(audio) > 1 and not explicit_original:
        remaining = [p for p in audio if p != original]
        if remaining:
            raise ValueError("Multiple recordings: specify --original and --backing, or just --original to use it alone.")
    return original, backing or original


def _background_asset(files):
    images = [p for p in files if p.suffix.lower() in IMAGES and p.name != STYLE_PREVIEW]
    # 曲谱扫描件常和背景图放在一起；优先名字带「封面/背景」的图，并排除文件名含「谱」的谱面扫描。
    named = [p for p in images if any(tag in p.stem.lower() for tag in BACKGROUND_TAGS)]
    rest = [p for p in images if p not in named and not any(tag in p.stem.lower() for tag in SCORE_IMAGE_TAGS)]
    return _one(named or rest, "background") if named or rest else None


def resolve_inputs(args):
    root = args.folder.resolve()
    # 只扫描歌曲目录的顶层文件，避免把旧输出目录里的文本识别成输入谱。
    files = sorted(p for p in root.iterdir() if p.is_file())

    def explicit(path):
        asset = (root / path).resolve()
        if not asset.is_file():
            raise ValueError(f"Missing input file: {asset}")
        return asset

    score = explicit(args.score) if args.score else _one(score_candidates(root, files), "score")
    original, backing = _audio_assets(files, explicit(args.original) if args.original else None,
                                     explicit(args.backing) if args.backing else None)
    background = getattr(args, "background_video", None) or args.background
    return score, original, backing, explicit(background) if background else _background_asset(files)


def project_media(doc, data, folder=None):
    """读取工程素材路径，并在歌曲搬迁后按本目录的文件补齐旧路径。"""
    doc = doc.resolve()
    root = folder.resolve() if folder is not None else source_dir(doc)
    media = {}
    for key in ("original", "backing", "background"):
        value = data.get(key)
        if not isinstance(value, str) or not value:
            continue
        saved = Path(value.replace("\\", "/"))
        candidates = (doc.parent / saved, root / saved.name)
        for candidate in candidates:
            if candidate.is_file():
                media[key] = candidate.resolve()
                break
    if not data.get("original") and "backing" in media:
        media["original"] = media["backing"]
    files = sorted(path for path in root.iterdir() if path.is_file()) if root.is_dir() else []
    if "original" not in media or "backing" not in media:
        takes = recording_files(files)
        try:
            original, backing = _audio_assets([p for p in files if p not in takes],
                                             media.get("original"), media.get("backing"))
            media.update(original=original, backing=backing)
        except ValueError:
            pass  # 未识别的音轨留空，工作台可继续显示已识别的素材。
    if "background" not in media:
        try:
            background = _background_asset(files)
            if background:
                media["background"] = background
        except ValueError:
            pass
    return media
