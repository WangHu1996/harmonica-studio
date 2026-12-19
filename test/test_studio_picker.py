import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from web import studio
from exports import subtitles
from exports.jianpu import font, render_file
from exports.subtitles import available_score_fonts, make_ass, score_typeface


class StudioPickerTests(unittest.TestCase):
    def test_song_picker_prefers_the_resource_library_when_available(self):
        with tempfile.TemporaryDirectory() as temporary:
            library = Path(temporary).resolve() / "harmonica-resource"
            with patch.object(studio, "RESOURCE_ROOT", library):
                self.assertEqual(studio.picker_start("folder", "", ""), (studio.APP_ROOT, ""))
                library.mkdir()
                self.assertEqual(studio.picker_start("folder", "", ""), (library, ""))

    def test_picker_resolves_relative_assets_and_uncreated_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            song = Path(temporary).resolve()
            assets = song / "素材"
            assets.mkdir()
            (assets / "口琴谱.txt").touch()
            self.assertEqual(studio.picker_start("score", "素材/口琴谱.txt", str(song)), (assets, "口琴谱.txt"))
            self.assertEqual(studio.picker_start("out", "素材/输出/新目录", str(song)), (assets, ""))

    def test_windows_picker_returns_selection_and_cancellation(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(studio, "os", SimpleNamespace(name="nt")), \
                patch.object(studio.subprocess, "run") as run:
            run.return_value.stdout = b'"E:/song/score.txt"'
            self.assertEqual(studio.pick_path("score", "", temporary), {"path": "E:/song/score.txt"})
            self.assertEqual(run.call_args.args[0][-1], ".txt")
            run.return_value.stdout = b"null"
            self.assertEqual(studio.pick_path("folder", "", temporary), {"path": None})

    def test_native_unavailable_retains_web_browser(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(studio, "os", SimpleNamespace(name="nt")), \
                patch.object(studio.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "picker")):
            self.assertEqual(studio.pick_path("out", "", temporary), {"directory": str(Path(temporary).resolve())})

    def test_midi_without_timing_file_is_detected(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary).resolve() / "out"
            out.mkdir()
            (out / "melody.mid").touch()
            state = studio.Studio(temporary).snapshot()
            self.assertEqual(state["fields"]["out"], str(out))
            self.assertTrue(state["midi"])
            self.assertFalse(state["ready"])
            self.assertIsNone(state["review"])

    def test_archived_song_resolves_moved_assets_without_a_score_txt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "流行" / "嘉宾"
            nested = root / "自动出谱"
            nested.mkdir(parents=True)
            (nested / "notes.json").write_text("{}", encoding="utf-8")
            doc = root / "notes.json"
            saved = json.dumps({"original": r"..\旧原曲.mp3", "backing": r"..\旧伴奏.mp3"})
            doc.write_text(saved, encoding="utf-8")
            for name in ("嘉宾 原曲.mp3", "嘉宾 伴奏.mp3", "嘉宾 录音.mp3", "嘉宾 简谱.pdf", "melody.mid"):
                (root / name).touch()

            app = studio.Studio(str(root))
            state = app.snapshot()
            self.assertEqual(state["fields"]["out"], str(root))
            self.assertEqual(state["fields"]["score"], "")
            self.assertEqual(state["fields"]["original"], str(root / "嘉宾 原曲.mp3"))
            self.assertEqual(state["fields"]["backing"], str(root / "嘉宾 伴奏.mp3"))
            self.assertEqual(state["fields"]["record"], str(root / "嘉宾 录音.mp3"))
            self.assertEqual({p["name"] for p in state["files"]}, {
                "嘉宾 原曲.mp3", "嘉宾 伴奏.mp3", "嘉宾 录音.mp3", "嘉宾 简谱.pdf", "melody.mid", "notes.json"
            })
            self.assertEqual(doc.read_text(encoding="utf-8"), saved)

            picked = root.parent / "选中的背景.png"
            picked.touch()
            app.update_fields({"background": str(picked), "out": str(nested)})
            changed = {p["name"] for p in app.snapshot()["files"]}
            self.assertIn(picked.name, changed)
            self.assertNotIn("嘉宾 简谱.pdf", changed)

    def test_archive_with_one_track_uses_it_for_original_and_backing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "notes.json").write_text('{"original": "../old.mp3", "backing": "../old.mp3"}', encoding="utf-8")
            track = root / "Dear Friends 原曲+伴奏.mp3"
            track.touch()
            (root / "Dear Friends 录音.mp3").touch()
            state = studio.Studio(str(root)).snapshot()
            self.assertEqual(state["fields"]["original"], str(track))
            self.assertEqual(state["fields"]["backing"], str(track))
            self.assertEqual(sum(file["name"] == track.name for file in state["files"]), 1)

    def test_mismatched_score_title_warns_and_clears_when_a_new_score_is_selected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "白色相簿2 最後に残るもの"
            root.mkdir()
            (root / "白色相簿2 誰かが傷ついても.txt").touch()
            (root / f"{root.name} 原曲+伴奏.mp3").touch()
            app = studio.Studio(str(root))
            self.assertIn("誰かが傷ついても", app.snapshot()["score_warning"])
            same_name = root / f"{root.name}.txt"
            same_name.touch()
            self.assertEqual(studio.detect_project(str(root))["score"], str(same_name.resolve()))
            corrected = root / f"{root.name} 简谱.txt"
            corrected.touch()
            app.update_fields({"score": str(corrected)})
            self.assertEqual(app.snapshot()["score_warning"], "")
            app.update_fields({"score": "谱子.txt"})
            self.assertEqual(app.snapshot()["score_warning"], "")


class StudioExportTests(unittest.TestCase):
    project = dict(duration=2., notes=[
        {"pitch": 60, "label": "1", "phrase": 1, "start": .5, "end": 1., "beat_start": 1., "beats": 1.}
    ])

    def test_export_typeface_is_used_in_ass(self):
        for key in available_score_fonts():
            ass = make_ass(self.project, 2., 160, {"score_font": key})
            self.assertIn(f"Style: Notes,{score_typeface(key)[0]},", ass)

    def test_bundled_liberation_bold_is_available_outside_windows(self):
        with patch("exports.fonts.os", SimpleNamespace(name="posix")):
            self.assertEqual(available_score_fonts()["liberation"], "Liberation Sans Bold")
            family, path = score_typeface("liberation")
            self.assertEqual(font(60, path).getname(), (family, "Bold"))
            project = {**self.project, "notes": [{**self.project["notes"][0], "pitch": 61, "label": "b2"}]}
            ass = make_ass(project, 2., 160, {"score_font": "liberation"})
            flats = [line for line in ass.splitlines() if line.endswith("}♭")]
            self.assertTrue(flats)
            self.assertTrue(all(r"\fnNoto Sans CJK SC" in line for line in flats))

    def test_pdf_only_does_not_create_png_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            doc = root / "notes.json"
            doc.write_text(json.dumps(self.project), encoding="utf-8")
            paths = render_file(doc, root, "样例", pdf=True, png=False)
            self.assertEqual([path.suffix for path in paths], [".pdf"])
            self.assertTrue(paths[0].read_bytes().startswith(b"%PDF-"))
            self.assertEqual(list(root.glob("*.png")), [])
