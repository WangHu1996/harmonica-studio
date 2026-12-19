import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core import project, render_settings


class RenderSettingsTest(unittest.TestCase):
    def test_resolve_precedence(self):
        # 默认值
        base = render_settings.resolve()
        self.assertEqual(base["layout"]["font_size"], 60)
        self.assertFalse(base["badge"])
        self.assertEqual(base["video"], {"fps": 30, "size": "1920x1080", "fit": "cover"})
        # 显式覆盖 → 写入后的保存值；未指定的继续生效
        saved = render_settings.resolve(base, {"style": "大字", "fps": 60, "size": "3840x2160",
                                               "fit": "contain"})
        self.assertEqual(saved["layout"]["font_size"], 72)
        self.assertEqual(saved["layout"]["y"], 850)
        self.assertEqual(saved["layout"]["row_gap"], 122)
        plain = render_settings.resolve(saved, {})
        self.assertEqual(plain["layout"]["font_size"], 72)
        self.assertEqual(plain["video"]["fps"], 60)
        self.assertEqual(plain["video"]["size"], "3840x2160")
        self.assertEqual(plain["video"]["fit"], "contain")
        self.assertEqual(render_settings.resolve(saved, {"fit": "tile"})["video"]["fit"], "tile")
        # 新的样式预设先覆盖，随后显式字号再覆盖
        again = render_settings.resolve(saved, {"style": "紧凑", "font_size": 70})
        self.assertEqual(again["layout"]["font_size"], 70)
        self.assertEqual(again["layout"]["row_gap"], 92)
        # badge 显式 False 能覆盖已保存的 True
        self.assertTrue(render_settings.resolve(saved, {"badge": True})["badge"])
        self.assertFalse(render_settings.resolve({**saved, "badge": True}, {"badge": False})["badge"])

    def test_unknown_style_rejected(self):
        with self.assertRaises(ValueError):
            render_settings.resolve(None, {"style": "不存在"})

    def test_normalize_ignores_unknown_fields_and_rejects_versions(self):
        data = {"version": 1, "layout": {"font_size": 72, "future": 1},
                "video": {"fps": 24, "x": 1}, "badge": True, "effects": {"spectrum": {}}}
        normalized = render_settings.normalize(data)
        self.assertEqual(normalized["layout"]["font_size"], 72)
        self.assertNotIn("future", normalized["layout"])
        self.assertEqual(normalized["video"], {"fps": 24, "size": "1920x1080", "fit": "cover"})
        self.assertEqual(normalized["effects"], {"spectrum": {}})
        with self.assertRaises(ValueError):
            render_settings.normalize({"version": 99})

    def test_save_load_roundtrip_and_ensure(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertEqual(render_settings.load(out), render_settings.defaults())
            render_settings.ensure(out)
            self.assertTrue((out / render_settings.RENDER_FILE).is_file())
            custom = render_settings.resolve(render_settings.load(out), {"font_size": 80, "badge": True})
            render_settings.save(out, custom)
            self.assertEqual(render_settings.load(out), custom)
            render_settings.ensure(out)  # 已有文件时不能被默认值覆盖
            self.assertEqual(render_settings.load(out)["layout"]["font_size"], 80)


class LegacyMigrationTest(unittest.TestCase):
    LEGACY = {"format_version": "v1.0", "duration": 2., "title": "歌",
              "notes": [{"pitch": 60, "label": "1", "phrase": 1, "start": .5, "end": 1.}],
              "layout": {"font_size": 72, "y": 850, "row_gap": 122, "badge": True, "note_advance": .9}}
    UNVERSIONED = {k: v for k, v in LEGACY.items() if k != "format_version"}

    def write(self, out, data):
        (out / "notes.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_v1_0_layout_moves_to_render_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.write(out, self.LEGACY)
            data = project.read_project(out / "notes.json")
            self.assertEqual(data["format_version"], project.FORMAT_VERSION)
            self.assertNotIn("layout", data)
            saved = render_settings.load(out)
            self.assertFalse((out / "render.json").exists())
            from core.store import write_project
            write_project(out / "notes.json", data)
            self.assertTrue((out / "render.json").exists())
            self.assertEqual(render_settings.load(out), saved)
            self.assertEqual(saved["layout"]["font_size"], 72)
            self.assertEqual(saved["layout"]["y"], 850)
            self.assertTrue(saved["badge"])
            self.assertNotIn("note_advance", saved["layout"])
            # 再次读取不覆盖已经存在的 render.json
            saved["layout"]["font_size"] = 80
            render_settings.save(out, saved)
            project.read_project(out / "notes.json")
            self.assertEqual(render_settings.load(out)["layout"]["font_size"], 80)

    def test_read_without_writing_and_failed_save_rollback(self):
        from core import store
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.write(out, self.LEGACY)
            doc = out / "notes.json"
            raw = doc.read_bytes()
            with patch.object(render_settings,"save",side_effect=AssertionError("只读")):
                data = project.read_project(doc)
                self.assertTrue(render_settings.load(out)["badge"])
            with patch.object(store,"write_json",side_effect=OSError("模拟磁盘故障")):
                with self.assertRaises(OSError):
                    store.write_project(doc,data)
            self.assertFalse((out/"render.json").exists())
            self.assertEqual(doc.read_bytes(),raw)

    def test_unversioned_is_treated_as_v1_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.write(out, self.UNVERSIONED)
            data = project.read_project(out / "notes.json")
            self.assertEqual(data["format_version"], project.FORMAT_VERSION)
            self.assertEqual(render_settings.load(out)["layout"]["font_size"], 72)

    def test_unknown_version_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.write(out, {"format_version": "v9.0", "notes": []})
            with self.assertRaisesRegex(ValueError, "v9.0"):
                project.read_project(out / "notes.json")
            self.assertFalse((out / render_settings.RENDER_FILE).exists())

    def test_compact_project_drops_layout_and_uses_current_version(self):
        cleaned = project.compact_project(dict(self.LEGACY))
        self.assertEqual(cleaned["format_version"], project.FORMAT_VERSION)
        self.assertNotIn("layout", cleaned)
        self.assertEqual(cleaned["notes"][0]["pitch"], 60)


if __name__ == "__main__":
    unittest.main()
