"""渲染设置（展示层）与时间工程分离：每个工程目录的 render.json。

notes.json 只保存时间与校准事实；字号、位置、行距、角标、视频几何与将来的特效参数
都保存在 render.json。render.json 是可选文件：不存在时按下面的代码默认值解析。
修改渲染设置不需要重新分析音频，也不会改变 auto_inputs 签名。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

RENDER_FILE = "render.json"
RENDER_VERSION = 1

# 新建自动工程的排版默认值，坐标基于 1920×1080。row_gap 是两行中心距。
LAYOUT = dict(placement="center", font_size=60, y=873, row_gap=103, accidental_scale=.65)
# 排版样式模板：只覆盖字号/位置/行距，其余逻辑不变。
STYLES = {
    "默认": {},
    "大字": dict(font_size=72, y=850, row_gap=122),
    "紧凑": dict(font_size=52, y=890, row_gap=92),
    "靠下": dict(font_size=62, y=880, row_gap=100),
}
# 可保存在 render.json 的 layout 字段；score_font 是字体清单里的 key（见 exports.fonts）。
LAYOUT_FIELDS = frozenset({"placement", "font_size", "x", "y", "row_gap", "accidental_scale", "score_font"})
VIDEO_DEFAULTS = dict(fps=30, size="1920x1080", fit="cover")
VIDEO_FIELDS = frozenset(VIDEO_DEFAULTS)
# 命令行/界面可显式覆盖的渲染参数。None 表示「本次未指定」，沿用已保存值或默认值。
OVERLAY_KEYS = ("style", "font_size", "x", "y", "placement", "score_font", "badge", "fps", "size", "fit")


def defaults():
    """完整的一份默认渲染设置（render.json 不存在时使用）。"""
    return {"version": RENDER_VERSION, "layout": dict(LAYOUT), "badge": False,
            "video": dict(VIDEO_DEFAULTS), "effects": {}}


def normalize(data):
    """把已读取的 render.json 补齐默认值，只保留认识的字段；未知字段忽略。"""
    result = defaults()
    if not isinstance(data, dict):
        raise ValueError("render.json 的顶层必须是 JSON 对象。")
    version = data.get("version", RENDER_VERSION)
    if version != RENDER_VERSION:
        raise ValueError(f"不支持 render.json 版本 {version!r}，当前支持 {RENDER_VERSION}。")
    if isinstance(data.get("layout"), dict):
        result["layout"].update({k: v for k, v in data["layout"].items() if k in LAYOUT_FIELDS})
    if "badge" in data:
        result["badge"] = bool(data["badge"])
    if isinstance(data.get("video"), dict):
        result["video"].update({k: v for k, v in data["video"].items() if k in VIDEO_FIELDS})
    if isinstance(data.get("effects"), dict):
        result["effects"] = dict(data["effects"])
    if data.get("style") in STYLES:
        result["style"] = data["style"]
    return result


def load(out_dir):
    """读取工程目录的 render.json；不存在时返回默认设置。"""
    path = Path(out_dir) / RENDER_FILE
    if not path.is_file():
        from .project import migrate
        doc = path.with_name("notes.json")
        if doc.is_file():
            _, layout = migrate(json.loads(doc.read_text(encoding="utf-8-sig")))
            if layout is not None:
                return legacy_settings(layout)
        return defaults()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"无法读取渲染设置 {path}：{exc}") from exc
    return normalize(raw)


def save(out_dir, settings):
    """原子写入 render.json（先写临时文件再替换）。"""
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".render-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, folder / RENDER_FILE)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def ensure(out_dir):
    """没有 render.json 时写入一份默认设置（新工程用）。"""
    if not (Path(out_dir) / RENDER_FILE).exists():
        save(out_dir, defaults())


def adopt_legacy(out_dir, layout, badge=None):
    """一次性迁移：v1.0 工程的 layout 原本在 notes.json 里，转存到 render.json。

    已有 render.json 时不动它。返回是否写入。
    """
    if (Path(out_dir) / RENDER_FILE).exists():
        return False
    save(out_dir, legacy_settings(layout, badge))
    return True


def legacy_settings(layout, badge=None):
    settings = defaults()
    if isinstance(layout, dict):
        settings["layout"].update({k: v for k, v in layout.items() if k in LAYOUT_FIELDS})
        if badge is None and "badge" in layout:
            badge = layout["badge"]
    if badge is not None:
        settings["badge"] = bool(badge)
    return settings


def subtitle_layout(settings):
    """给 make_ass / badge_event 用的 layout：把顶层 badge 并进 layout 字典。"""
    return {**settings["layout"], "badge": bool(settings["badge"])}


def from_args(args):
    """从 argparse 结果取出渲染相关参数（缺省属性为 None）。"""
    return {key: getattr(args, key, None) for key in OVERLAY_KEYS}


def resolve(saved=None, overrides=None):
    """合并渲染设置，唯一入口。

    优先级：overrides 中显式的非 None 值 > saved（render.json）> 代码默认值。
    返回完整的设置字典（version/layout/badge/video/effects/style），可直接 save。
    """
    saved = normalize(saved or {})
    overrides = dict(overrides or {})
    layout = dict(LAYOUT)
    layout.update(saved["layout"])
    chosen_style = overrides.get("style")
    if chosen_style is not None:
        if chosen_style not in STYLES:
            raise ValueError(f"未知的排版样式：{chosen_style!r}")
        # 样式模板覆盖它所定义的字段（与旧版 preview/studio 的叠加顺序一致）。
        layout.update(STYLES[chosen_style])
    for key in LAYOUT_FIELDS:
        if overrides.get(key) is not None:
            layout[key] = overrides[key]
    video = dict(saved["video"])
    for key in VIDEO_FIELDS:
        if overrides.get(key) is not None:
            video[key] = int(overrides[key]) if key == "fps" else overrides[key]
    badge = saved["badge"] if overrides.get("badge") is None else bool(overrides["badge"])
    result = {"version": RENDER_VERSION, "layout": layout, "badge": badge, "video": video,
              "effects": dict(saved["effects"])}
    style = chosen_style if chosen_style is not None else saved.get("style")
    if style is not None:
        result["style"] = style
    return result
