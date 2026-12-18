import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import io
import subprocess
import unittest
from unittest.mock import patch

import mido
import numpy as np

from audio.alignment import RATE, audio_features
from audio.pitch_only import decode
from audio.review_audio import _warp
from exports.midi import DEFAULT_MIDI_PROGRAM, MIDI_LENGTHS, PPQ, midi_bytes, standard_midi


class ReviewAudioTests(unittest.TestCase):
    def test_microphone_practice_slows_backing_without_transposing(self):
        import wave
        from audio.review_audio import practice_backing

        samples = np.sin(2*np.pi*440*np.arange(RATE*3)/RATE)
        for speed in (.5, .75):
            with self.subTest(speed=speed), patch("audio.review_audio.decode", return_value=samples):
                wav = practice_backing(Path("伴奏.wav"), speed)
                with wave.open(io.BytesIO(wav)) as stream:
                    pcm = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
                frequency = np.argmax(abs(np.fft.rfft(pcm))) * RATE / len(pcm)
                self.assertAlmostEqual(frequency, 440, delta=2)
                self.assertAlmostEqual(len(pcm)/RATE, 3/speed, delta=.01)

    def test_bpm_multiplier_preserves_timing_and_calibration(self):
        from web.review import apply_grid, apply_structure

        notes = [
            dict(start=.5994, end=1.3054, pitch=57, label="(6)", phrase=1, beat_start=1.5, beats=2.),
            dict(start=1.3054, end=2.3644, pitch=64, label="3", phrase=1, beat_start=3.5, beats=3.),
        ]
        data = dict(notes=[n.copy() for n in notes], beat_seconds=.353, beat_phase=.069907,
                    rhythm_zero=.0699, duration=3., calibrated=True, calibrated_phrases=[1])
        grid = dict(bpm=60/.353, phase=.069907, adjustment=0.)
        original = standard_midi(data, grid["bpm"], grid["phase"])["events"]
        apply_grid(data, dict(grid, bpm=grid["bpm"]/2))
        # 同时修改记法时，前端将提交包含旧拍位的完整音符表。
        apply_structure(data, notes)
        self.assertEqual([n["beat_start"] for n in data["notes"]], [.75, 1.75])
        self.assertEqual([n["beats"] for n in data["notes"]], [1., 1.5])
        self.assertTrue(data["calibrated"])
        self.assertEqual(data["calibrated_phrases"], [1])
        events = standard_midi(data, grid["bpm"]/2, grid["phase"])["events"]
        for before, after in zip(original, events):
            self.assertEqual((before["start"], before["end"]), (after["start"], after["end"]))
        apply_grid(data, grid)
        self.assertEqual(data["notes"], notes)

    def test_bpm_multiplier_preserves_legacy_midi_grid(self):
        from web.review import apply_grid

        data = dict(duration=4., beat_seconds=.4, beat_phase=.17, notes=[
            dict(start=.42, end=.69, pitch=60, phrase=1),
            dict(start=.87, end=1.26, pitch=62, phrase=1)])
        original = standard_midi(data, 150, .17)["events"]
        apply_grid(data, dict(bpm=75, phase=.17, adjustment=0.))
        events = standard_midi(data, 75, .17)["events"]
        for before, after in zip(original, events):
            self.assertAlmostEqual(before["start"], after["start"])
            self.assertAlmostEqual(before["end"], after["end"])

    @unittest.skipUnless(sys.platform == "win32", "Windows 控制台行为")
    def test_preview_audio_uses_ffmpeg_without_console(self):
        pcm = np.sin(2 * np.pi * 440 * np.arange(RATE) / RATE).astype("<f4").tobytes()
        with patch("audio.alignment.ffmpeg", return_value="ffmpeg"), \
                patch("audio.pitch_only.ffmpeg", return_value="ffmpeg"), \
                patch.object(subprocess, "check_output", return_value=pcm) as run:
            decode(Path("伴奏.wav"))
            audio_features(Path("原曲.wav"))
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_practice_uses_midi_pitches_and_time_relative_to_each_phrase(self):
        from web.review import practice_score

        data = {"duration": 4., "beat_seconds": .5, "rhythm_zero": .25, "notes": [
            {"phrase": 2, "pitch": 66, "backing_pitch": 68, "label": "#4", "beat_start": 1., "beats": .5},
            {"phrase": 2, "pitch": 72, "label": "[1]", "beat_start": 2., "beats": 1.},
            {"phrase": 7, "pitch": 67, "label": "5", "beat_start": 5., "beats": 1.},
        ]}
        self.assertEqual(practice_score(data), [
            {"id": 2, "start": .75, "notes": [
                {"start": 0., "end": .25, "pitch": 68, "written_pitch": 66, "key": 3, "label": "#4", "hold": False},
                {"start": .5, "end": 1., "pitch": 72, "written_pitch": 72, "key": 5, "label": "[1]", "hold": True},
            ]},
            {"id": 7, "start": 2.75, "notes": [
                {"start": 0., "end": .5, "pitch": 67, "written_pitch": 67, "key": 3, "label": "5", "hold": True},
            ]},
        ])

    def test_practice_repeats_stay_on_one_key_across_phrases(self):
        from web.review import practice_score

        data = {"duration": 16., "beat_seconds": .5, "rhythm_zero": 0., "notes": [
            dict(phrase=1 if i < 9 else 2, pitch=60, backing_pitch=72, label="1", beat_start=i, beats=1.)
            for i in range(16)
        ]}
        phrases = practice_score(data)
        self.assertEqual(practice_score(data), phrases)
        keys = [note["key"] for phrase in phrases for note in phrase["notes"]]
        self.assertEqual(len(set(keys)), 1)
        self.assertIn(keys[0], (3, 4))
        self.assertTrue(all(note["pitch"] == 72 for phrase in phrases for note in phrase["notes"]))

    def test_practice_six_key_melody_patterns(self):
        from web.review import practice_keys

        scale = [60, 62, 64, 65, 67, 69, 67, 65, 64, 62, 60]
        self.assertEqual(practice_keys(scale), [1, 2, 3, 4, 5, 6, 5, 4, 3, 2, 1])
        motif = practice_keys([60, 62, 64] * 3)
        self.assertEqual(motif, motif[:3] * 3)
        self.assertEqual(practice_keys([]), [])
        chromatic = practice_keys(list(range(60, 76)))
        self.assertTrue(all(1 <= key <= 6 for key in chromatic))
        self.assertTrue(all(a != b for a, b in zip(chromatic, chromatic[1:])))

    def test_practice_holds_only_phrase_end_or_at_least_three_beats(self):
        from web.review import practice_score

        data = {"duration": 8., "beat_seconds": .5, "rhythm_zero": 0., "notes": [
            dict(phrase=phrase, pitch=pitch, label=label, beat_start=start, beats=beats)
            for phrase, pitch, label, start, beats in [
                (1, 60, "1", 0., 2.), (1, 62, "2", 2., 3.), (1, 64, "3", 5., .5),
                (1, 0, "0", 5.5, 2.), (2, 65, "4", 8., .5), (2, 67, "5", 8.5, 1.),
            ]
        ]}
        phrases = practice_score(data)
        self.assertEqual([[n["hold"] for n in p["notes"]] for p in phrases],
                         [[False, True, True], [False, True]])

    def test_midi_keeps_backing_zero_and_grid(self):
        # 参考拍在 0.2 秒，第一音是该拍之前的弱起。第二音带有少许时间抖动。
        data = {"duration":2., "notes": [
            {"phrase":1, "pitch":60, "backing_pitch":65, "start":.077, "end":.14},
            {"phrase":1, "pitch":62, "backing_pitch":67, "start":.711, "end":1.2},
        ]}
        midi = mido.MidiFile(file=io.BytesIO(midi_bytes(data, 120, .7)))
        self.assertEqual(midi.ticks_per_beat, PPQ)
        self.assertEqual(midi.tracks[1][1].program, DEFAULT_MIDI_PROGRAM)
        self.assertEqual([(m.time, m.tempo) for m in midi.tracks[0] if m.type=="set_tempo"],
                         [(0, 20000), (PPQ-3*120, 500000)])
        elapsed = 0.
        events = []
        for event in midi:
            elapsed += event.time
            if event.type in {"note_on", "note_off"}:
                events.append((event.note, elapsed))
        for (pitch, actual), (expected_pitch, expected) in zip(events, [(65,.075),(65,.575),(67,.7),(67,1.2)]):
            self.assertEqual(pitch, expected_pitch)
            self.assertAlmostEqual(actual, expected, delta=.0006)
        self.assertEqual(len(events), 4)

        selected = mido.MidiFile(file=io.BytesIO(midi_bytes({**data, "midi_program": 73}, 120, .7)))
        self.assertEqual(selected.tracks[1][1].program, 73)
        self.assertEqual([event for event in selected if event.type != "program_change"],
                         [event for event in midi if event.type != "program_change"])

    def test_standard_midi_prefers_inter_onset_length_but_keeps_rests_and_phrase_end(self):
        # 第一音人声提早收音，第二音之后有明确休止，最后一音按长音收拢。
        data = {"duration":4., "notes": [
            {"phrase":1, "pitch":60, "start":.501, "end":.61},
            {"phrase":1, "pitch":61, "start":.751, "end":.87},
            {"phrase":1, "pitch":62, "start":2.122, "end":2.24},
            {"phrase":1, "pitch":65, "start":2.25, "end":3.06},
        ]}
        plan = standard_midi(data,120,0.)["events"]
        self.assertEqual([e["start"] for e in plan],[.5,.75,2.125,2.25])
        self.assertEqual([e["beats"] for e in plan],[.5,.25,.25,1.5])
        self.assertTrue(all(n["length"] in MIDI_LENGTHS for n in plan))

    def test_grid_keeps_same_cell_attacks_in_order(self):
        data = {"duration":1., "notes":[
            {"phrase":1,"pitch":p,"start":t,"end":t+.01}
            for p,t in [(60,.25),(61,.27),(62,.28)]
        ]}
        plan = standard_midi(data,120,0.)["events"]
        self.assertEqual([n["grid"] for n in plan],[3,4,5])
        self.assertTrue(all(a["end"] <= b["start"] for a,b in zip(plan,plan[1:])))

    def test_warp_aligns_duration_without_transposing(self):
        phase = np.arange(3*RATE) / RATE
        tone = np.sin(2*np.pi*440*phase).astype(np.float32)*.5
        start, audio = _warp(tone, np.array([0.,1.,3.]), np.array([.25,1.55,3.55]))
        self.assertEqual(start,.25)
        self.assertEqual(len(audio),int(3.30*RATE))
        middle = audio[RATE//2:RATE]
        peak = np.argmax(abs(np.fft.rfft(middle*np.hanning(len(middle)))))
        self.assertAlmostEqual(peak*RATE/len(middle),440,delta=4)


    def test_repeated_notes_get_a_gap(self):
        # 连续两个同音：前一个音尾留缝，试听和导出都能听出重新起音，记谱时值不变。
        data = {"duration": 2., "beat_seconds": .5, "rhythm_zero": 0., "meter": 4., "beat_phase": 0.,
                "notes": [
                    {"pitch": 60, "start": 0., "end": .125, "phrase": 1, "beat_start": 0., "beats": .25},
                    {"pitch": 60, "start": .125, "end": .5, "phrase": 1, "beat_start": .25, "beats": .5},
                ]}
        plan = standard_midi(data, 120, 0.)
        first, second = plan["events"]
        self.assertLess(first["end"], second["start"])
        self.assertAlmostEqual(second["start"]-first["end"], .025, places=3)
        self.assertEqual(first["beats"], .25)
        midi = mido.MidiFile(file=io.BytesIO(midi_bytes(data, 120, 0.)))
        onsets = []
        elapsed = 0
        for event in midi.tracks[1]:
            elapsed += event.time
            onsets.append(elapsed)
        self.assertGreater(len(onsets), 2)


if __name__ == "__main__":
    unittest.main()

