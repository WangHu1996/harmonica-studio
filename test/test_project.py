import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core import project


class ProjectHelpersTest(unittest.TestCase):
    def test_song_name(self):
        self.assertEqual(project.song_name("可不可以", r"E:\songs\可不可以"), "可不可以")
        self.assertEqual(project.song_name("  ", r"E:\songs\可不可以"), "可不可以")
        self.assertEqual(project.song_name("", ""), "未命名")

    def test_output_dir(self):
        self.assertEqual(project.output_dir(r"E:\songs\A", r"E:\out"), Path(r"E:\out"))
        with tempfile.TemporaryDirectory() as tmp:
            song = Path(tmp)
            self.assertEqual(project.output_dir(song, ""), song)
            legacy = song / "自动出谱"
            legacy.mkdir()
            (legacy / "notes.json").touch()
            self.assertEqual(project.output_dir(song, ""), legacy)
            (song / "notes.json").touch()
            self.assertEqual(project.output_dir(song, ""), song)

    def test_calibrated_roundtrip(self):
        from exports.midi import project_midi_bytes

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            doc = out / "notes.json"
            midi = out / "melody.mid"
            table = out / "notes.csv"
            self.assertFalse(project.read_calibrated(out))
            data = {"notes": [{"phrase": 2, "start": .5, "end": .75, "pitch": 60},
                              {"phrase": 5, "start": 1., "end": 1.5, "pitch": 64}],
                    "duration": 2., "beat_seconds": .5, "calibrated_phrases": [2]}
            doc.write_text(json.dumps(data), encoding="utf-8")
            midi.write_bytes(b"previous MIDI")
            self.assertFalse(project.read_calibrated(out))
            self.assertFalse(project.set_calibrated(out, True))
            self.assertEqual(json.loads(doc.read_text(encoding="utf-8")), data)
            self.assertEqual(midi.read_bytes(), b"previous MIDI")
            data["calibrated_phrases"].append(5)
            doc.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(project.set_calibrated(out, True))
            self.assertTrue(project.read_calibrated(out))
            self.assertEqual(project.read_project(doc)["format_version"], project.FORMAT_VERSION)
            self.assertEqual(midi.read_bytes(), project_midi_bytes({**data, "format_version": project.FORMAT_VERSION}))
            self.assertFalse(table.exists())
            self.assertTrue(project.set_calibrated(out, False))
            self.assertEqual(project.read_calibration(out), (False, True))
            self.assertEqual(project.read_project(doc)["format_version"], project.FORMAT_VERSION)
            self.assertEqual(midi.read_bytes(), project_midi_bytes(data))
            self.assertFalse(table.exists())

    def test_csv_export_uses_the_latest_saved_notes(self):
        from core.workflow import export_notes_csv, write_json

        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "notes.json"
            table = doc.with_suffix(".csv")
            data = {"notes": [{"phrase": 2, "label": "1", "start": .5, "end": .75,
                              "pitch": 60, "backing_pitch": 62}], "calibrated_phrases": [2]}
            write_json(doc, data)
            self.assertFalse(table.exists())
            self.assertEqual(export_notes_csv(doc), table)
            with table.open(encoding="utf-8-sig", newline="") as stream:
                original = next(csv.DictReader(stream))
            self.assertEqual(original["乐句"], "2")
            self.assertEqual(original["MIDI 音高"], "62")
            self.assertEqual(original["乐句校准"], "已确认")
            before = table.read_bytes()
            data["notes"][0]["start"] = .625
            write_json(doc, data)
            self.assertEqual(table.read_bytes(), before)
            saved = doc.read_bytes()
            export_notes_csv(doc)
            with table.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["起音（秒）"], "0.625")
            self.assertEqual(doc.read_bytes(), saved)

    def test_failed_calibration_save_preserves_existing_midi(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            doc = out / "notes.json"
            midi = out / "melody.mid"
            data = {"notes": [{"phrase": 1, "start": .5, "end": .75, "pitch": 60}],
                    "duration": 2., "calibrated_phrases": [1]}
            doc.write_text(json.dumps(data), encoding="utf-8")
            midi.write_bytes(b"previous MIDI")
            with patch("core.store.write_json", side_effect=OSError("write failed")):
                self.assertFalse(project.set_calibrated(out, True))
            self.assertFalse(project.read_calibrated(out))
            self.assertEqual(midi.read_bytes(), b"previous MIDI")

    def test_compact_project_drops_unused_fields_and_keeps_calibration(self):
        data = {"calibrated": True, "manually_reviewed": [2], "review_notes": [1],
                "version": 1, "notation": "compact", "original_duration": 8.,
                "alignment_anchors": [[1., 2.]], "original_to_backing_map": [[0., 1.], [1., 2.]],
                "layout": {"font_size": 60, "note_advance": .9}, "notes": [
                    {"phrase": 2, "original_start": 1., "original_end": 1.5, "start": 2., "pitch_match": .4},
                    {"phrase": 5, "pitch": 60, "backing_pitch": 60, "score_start": 3., "start": 4.},
                    {"phrase": 2, "pitch": 62, "backing_pitch": 65, "beat_start": 10., "start": 6.},
                ]}
        cleaned = project.compact_project(data)
        self.assertEqual(cleaned, {
            "format_version": project.FORMAT_VERSION,
            "calibrated": True, "calibrated_phrases": [2, 5, 6], "timing_edited": True,
            "original_to_backing_map": [[0., 1.], [1., 2.]], "notes": [
                {"phrase": 2, "start": 2.},
                {"phrase": 5, "pitch": 60, "start": 4.},
                {"phrase": 6, "pitch": 62, "backing_pitch": 65, "beat_start": 10., "start": 6.},
            ],
        })
        self.assertEqual(project.compact_project(cleaned), cleaned)

    def test_unsupported_format_cannot_be_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            doc = out / "notes.json"
            payload = b'{"format_version": "v2.0", "notes": []}'
            doc.write_bytes(payload)
            with self.assertRaisesRegex(ValueError, "v2.0"):
                project.read_project(doc)
            self.assertFalse(project.set_calibrated(out, False))
            self.assertEqual(doc.read_bytes(), payload)

    def test_timing_changes_clear_confirmation(self):
        from web.review import apply_calibration

        original = [{"phrase": 1, "start": 0.}, {"phrase": 2, "start": 1.}]
        data = {"notes": [original[0], {"phrase": 2, "start": 1.25}],
                "calibrated": True, "calibrated_phrases": [1, 2]}
        with self.assertRaisesRegex(ValueError, "确认所有乐句"):
            apply_calibration(data, {"calibrated": True}, original, False)
        apply_calibration(data, {}, original, False)
        self.assertEqual(data["calibrated_phrases"], [1])
        self.assertFalse(data["calibrated"])
        self.assertTrue(data["timing_edited"])
        apply_calibration(data, {"calibrated_phrases": [1, 2], "calibrated": True}, data["notes"], False)
        self.assertTrue(data["calibrated"])
        apply_calibration(data, {}, data["notes"], True)
        self.assertEqual(data["calibrated_phrases"], [])
        self.assertFalse(data["calibrated"])

    def test_enharmonic_change_preserves_calibration_and_midi(self):
        from exports.midi import project_midi_bytes
        from web.review import apply_calibration, apply_structure

        original = [{"phrase": 1, "start": .5, "end": .75, "pitch": 59,
                     "label": "b1", "backing_pitch": 71, "beat_start": 1., "beats": .5}]
        data = {"notes": original, "duration": 2., "beat_seconds": .5, "rhythm_zero": 0.,
                "calibrated": True, "calibrated_phrases": [1]}
        midi = project_midi_bytes(data)
        apply_structure(data, [dict(original[0], label="(7)")])
        apply_calibration(data, {}, original, False)
        self.assertEqual(data["notes"], [dict(original[0], label="(7)")])
        self.assertEqual(project.calibration_state(data), ({1}, True, True))
        self.assertTrue(data["timing_edited"])
        self.assertEqual(project_midi_bytes(data), midi)

    def test_resized_note_at_rounded_boundary_saves_standard_beats(self):
        from exports.midi import standard_midi
        from web.review import apply_edits, apply_structure

        start, end, beat, zero = 62.3303, 62.6385, .411, .0638
        original = [{"phrase": 1, "start": start, "end": 62.5358, "pitch": 66,
                     "label": "#4", "beat_start": 151.5, "beats": .5},
                    {"phrase": 1, "start": end, "end": 62.9468, "pitch": 65,
                     "label": "4", "beat_start": 152.249878, "beats": .750122}]
        for whole_table in (False, True):
            with self.subTest(whole_table=whole_table):
                data = {"notes": [n.copy() for n in original], "duration": 70.,
                        "beat_seconds": beat, "rhythm_zero": zero, "beat_phase": zero}
                if whole_table:
                    apply_structure(data, [dict(original[0], end=end), original[1]])
                else:
                    apply_edits(data, [{"note": 1, "start": start, "end": end}])
                self.assertEqual(data["notes"], [dict(original[0], end=end, beats=.75), original[1]])
                events = standard_midi(data, 60/beat, zero)["events"]
                self.assertEqual(events[0]["beats"], .75)
                self.assertAlmostEqual(events[0]["end"], events[1]["start"])

    def test_last_folder(self):
        original = project.LAST_FILE
        with tempfile.TemporaryDirectory() as tmp:
            project.LAST_FILE = Path(tmp) / ".last.json"
            try:
                self.assertEqual(project.load_last(), "")
                self.assertTrue(project.save_last(r"E:\songs\A"))
                self.assertEqual(project.load_last(), r"E:\songs\A")
            finally:
                project.LAST_FILE = original


if __name__ == "__main__":
    unittest.main()
