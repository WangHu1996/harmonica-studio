"""工作台的无谱草稿。只有用户明确创建工程时才写 notes.json 和 MIDI。"""
import hashlib
import json
import os
import secrets

from audio.transcribe import Song
from audio.engine import available
from .playback import Playback
from audio.pcm import wav_bytes
from core import project, store, workflow


def bounds(row, duration):
    start, end = float(row["start"]), float(row["end"])
    if not 0 <= start < end <= duration+.0001 or end-start < .1:
        raise ValueError("乐句必须在原曲内，长度至少 0.1 秒。")
    return start, end


def validate(phrases, duration):
    if not isinstance(phrases, list) or len(phrases) > 1000:
        raise ValueError("无效的乐句列表。")
    prior = 0.
    count = 0
    for i, row in enumerate(phrases, 1):
        start, end = bounds(row, duration)
        if start < prior:
            raise ValueError(f"第 {i} 句与前一句重叠。")
        prior = end
        cursor = start
        for note in row["notes"]:
            if type(note["pitch"]) is not int or not 21 <= note["pitch"] <= 108:
                raise ValueError("音高超出了可编辑范围。")
            if not cursor <= note["start"] < note["end"] <= end+.0001:
                raise ValueError(f"第 {i} 句音符重叠或越界。")
            cursor = note["end"]
            count += 1
    if count > 4000:
        raise ValueError("最多支持 4000 个音符。")


class Transcription:
    def __init__(self, studio):
        self.fields = studio.fields.copy()
        self.out = studio.out()
        original = studio.asset("original")
        backing = studio.asset("backing") or original
        if not self.out or not original or not original.is_file() or not backing.is_file():
            raise ValueError("请先选择原曲。没有伴奏时可勾选「用原曲作伴奏」。")
        self.assets = dict(original=original.resolve(), backing=backing.resolve())
        self.song = Song(**self.assets)
        self.player = Playback(self.song.duration, wave=self.song.wave)
        self.token = secrets.token_hex(12)
        # 草稿绑定两条音轨，移动歌曲目录后仍可读回。
        signature = "".join(store.fingerprint(p) for p in self.assets.values())
        self.key = hashlib.sha256(signature.encode()).hexdigest()[:16]
        self.file = self.out / f"扒谱草稿-{self.key}.json"

    def read(self):
        if self.file.exists():
            return json.loads(self.file.read_text(encoding="utf-8"))
        return dict(revision=0, phrases=[])

    def request(self, studio, req):
        song = self.song
        action = req["action"]
        if action == "open":
            return dict(token=self.token, native_audio=available(), duration=song.duration, draft=self.read(),
                        cancel=not song.single and song.offset is not None, single=song.single)
        if req.get("token") != self.token:
            raise ValueError("素材已更换，请重新打开扒谱页。")
        if action == "engine":
            return self.player.request(req["control"])
        if action == "audio":
            return wav_bytes(song.wave)
        if action == "recognize":
            start, end = bounds(req, song.duration)
            low, high = int(req["low"]), int(req["high"])
            if not 21 <= low <= high <= 108 or end-start > 90:
                raise ValueError("请检查音域，超过 90 秒的选段请拆成短句。")
            return dict(notes=song.recognize(start, end, low, high, req["cancel"]))
        self.out.mkdir(parents=True, exist_ok=True)
        with store.project_lock(self.out):
            draft = self.read()
            if draft["revision"] != req["revision"]:
                raise ValueError("其他窗口已修改草稿，请刷新页面。")
            if action == "save":
                validate(req["phrases"], song.duration)
                draft.update(phrases=req["phrases"], revision=draft["revision"]+1)
                store.write_json(self.file, draft)
                return dict(revision=draft["revision"])
            if action != "create" or not draft["phrases"]:
                raise ValueError("请先划分乐句。")
            validate(draft["phrases"], song.duration)
            bpm = float(req["bpm"]) if req.get("bpm") else None
            if bpm is not None and not 20 <= bpm <= 320:
                raise ValueError("BPM 应在 20 到 320 之间。")
            store.check_midi_generation(self.out, "replace" if req.get("replace") is True else "new")
            data = song.project(draft["phrases"], bpm, req.get("snap", True))
            data.update(title=project.song_name(self.fields["title"], self.fields["folder"]),
                        layout=workflow.LAYOUT.copy())
            for key, path in {**self.assets, "background": studio.asset("background")}.items():
                if path:
                    try:
                        data[key] = os.path.relpath(path, self.out)
                    except ValueError:
                        data[key] = str(path)
            from .review import validate_notes
            validate_notes(data)
            store.backup_midi_project(self.out)
            store.save_midi_project(project.notes_path(self.out), project.compact_project(data))
            if studio.editor:
                studio.editor.close_recording()
                studio.editor = None
            return dict(url=f"/session/{studio.session}/")
