"""Loopback timing editor. All times edited here use the soundtrack file clock."""
import json
import math
import secrets
import subprocess
import threading
import webbrowser
from pathlib import Path

from audio.review_audio import audio_for_review, playback_grid, practice_backing
from audio.pcm import wav_bytes
from core.project import calibration_state, compact_note, notes_by_phrase, read_project
from core.media import project_media
from core.store import fingerprint, snapshot, project_lock, save_midi_project, write_json, write_project
from exports.jianpu import label as score_label
from exports.midi import HARMONICA_SYNTH, MIDI_LENGTHS, MIDI_SUBDIVISION, MIDI_TONES, midi_bytes, standard_midi
from exports.subtitles import make_ass

from .local_web import API_ERRORS, STATIC_DIR, LocalHandler, loopback_server, static_files


MIXER_TRACKS = ("original", "backing", "midi", "click")
# 网页合成音没有独立的 GM Program。省略工程的 midi_program 时，网页用口琴1，MIDI 文件仍用 GM 22。


# 浏览器按从 1 开始的音符序号提交起止秒数。修改作用于读出的工程对象，通过整曲检查后才落盘。
def backup_project(doc, keep=20):
    # 每次保存前把当前 notes.json 复制到 backups/，只保留最近 keep 份。
    import time as _time
    folder = doc.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"notes_{stamp}.json"
    index = 1
    while target.exists():
        target = folder / f"notes_{stamp}-{index}.json"
        index += 1
    target.write_bytes(doc.read_bytes())
    files = sorted(folder.glob("notes_*.json"))
    for old in files[:-max(1, keep)]:
        try:
            old.unlink()
        except OSError:
            pass


def apply_edits(data, changes):
    if not isinstance(changes, list) or len(changes) > len(data["notes"]):
        raise ValueError("无效的音符修改数量")
    seen = set()
    for c in changes:
        idx = c["note"]
        if type(idx) is not int or not 1 <= idx <= len(data["notes"]) or idx in seen:
            raise ValueError("无效或重复的音符序号")
        seen.add(idx)
        start, end = c["start"], c["end"]
        if not all(type(t) in (float, int) and math.isfinite(t) for t in (start, end)):
            raise ValueError("起止时间必须为有限数值")
        n = data["notes"][idx-1]
        start, end = round(start, 4), round(end, 4)
        if (start, end) == (n["start"], n["end"]):
            continue
        n.update(start=start, end=end)
        # 有谱面拍位的工程同步更新拍数，导出 MIDI 时仍按谱面网格表述人工改动后的时值。
        zero, beat = data.get("rhythm_zero"), data.get("beat_seconds")
        if zero is not None and beat:
            n["beat_start"] = round((start-zero)/beat, 6)
            n["beats"] = score_beats(end-start, beat)
    validate_notes(data)


def validate_notes(data):
    # 先检查相邻音符和音轨边界，再调用实际字幕生成器检查百分秒舍入后的重叠和零时长。
    prior = 0.
    for idx, n in enumerate(data["notes"], 1):
        if not prior <= n["start"] < n["end"] <= data["duration"]:
            raise ValueError(f"第 {idx} 个音与相邻音重叠或超出音频范围")
        prior = n["end"]
    make_ass(data, max(2.4, 3*data.get("beat_seconds", .5)), 160)


def score_beats(seconds, beat):
    # 起止秒数各舍入到四位小数。贴住下一音时，容许一个存储单位的误差。
    duration = seconds / beat
    steps = round(duration * MIDI_SUBDIVISION)
    standard = steps / MIDI_SUBDIVISION
    if steps in MIDI_LENGTHS and abs(seconds - standard * beat) <= .0001 + 1e-9:
        return standard
    return round(duration, 6)


def apply_structure(data, notes):
    """整表替换：校时页增删音符后，按浏览器给出的完整音符列表重写工程。"""
    if not isinstance(notes, list) or not 1 <= len(notes) <= 4000:
        raise ValueError("无效的音符列表")
    keep = []
    phrases = set()
    previous = {(n["start"], n["end"]): n for n in data["notes"]}
    zero, beat = data.get("rhythm_zero"), data.get("beat_seconds")
    for i, n in enumerate(notes, 1):
        if not isinstance(n, dict):
            raise ValueError(f"第 {i} 个音格式无效")
        start, end = n.get("start"), n.get("end")
        if not all(type(t) in (float, int) and math.isfinite(t) for t in (start, end)):
            raise ValueError(f"第 {i} 个音的起止时间必须为有限数值")
        label = str(n.get("label", "")).strip()
        if not label or any(x in label for x in "{}\\\r\n"):
            raise ValueError(f"第 {i} 个音缺少可显示的音名")
        pitch = n.get("pitch")
        if type(pitch) is not int or not 0 <= pitch <= 127:
            raise ValueError(f"第 {i} 个音的音高无效")
        item = compact_note(n)
        item.update(start=round(start, 4), end=round(end, 4), label=label, pitch=pitch)
        item["phrase"] = item.get("phrase") if type(item.get("phrase")) is int else 1
        phrase = item["phrase"]
        if not keep or keep[-1]["phrase"] != phrase:
            if phrase in phrases:
                raise ValueError("同一乐句的音符必须连续。")
            phrases.add(phrase)
        if zero is not None and beat:
            old = previous.get((item["start"], item["end"]), {})
            item["beat_start"] = old.get("beat_start", round((item["start"]-zero)/beat, 6))
            item["beats"] = old.get("beats", score_beats(item["end"]-item["start"], beat))
        keep.append(item)
    data["notes"] = keep
    validate_notes(data)


def rescale_beats(data, old_beat, new_beat, old_phase):
    """更换记谱拍长时保留音频秒数，已有的精确拍位按比例换算。"""
    notes = data["notes"]
    if data.get("rhythm_zero") is None or not all("beat_start" in n and "beats" in n for n in notes):
        # 旧工程只有秒数。先固定原先试听的 MIDI 网格，防止换倍率后重新量化导致移音。
        plan = standard_midi(data, 60 / old_beat, old_phase)
        data["rhythm_zero"] = plan["origin"]
        for note, event in zip(notes, plan["events"]):
            note["beat_start"] = event["grid"] / MIDI_SUBDIVISION
            note["beats"] = event["beats"]
    factor = old_beat / new_beat
    for note in notes:
        note["beat_start"] *= factor
        note["beats"] *= factor
    data["timing_edited"] = True


def apply_grid(data, grid, previous_grid=None):
    bpm, phase, adjustment = (grid[key] for key in ("bpm", "phase", "adjustment"))
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (bpm, phase, adjustment)):
        raise ValueError("BPM、拍点和音轨微调必须是有限数值。")
    if not 20 <= bpm <= 400 or not 0 <= phase <= data["duration"] or abs(adjustment) > data["duration"]:
        raise ValueError("检查 BPM（20–400）、参考拍和音轨微调范围。")
    beat = data.get("beat_seconds", .5)
    new_beat = beat if bpm == 60/beat else 60/bpm
    if new_beat != beat:
        old_phase = previous_grid["phase"] if previous_grid else data.get("beat_phase", 0.)
        rescale_beats(data, beat, new_beat, old_phase)
    data.update(beat_seconds=new_beat, beat_phase=phase, review_sync_seconds=adjustment)


def apply_calibration(data, request, previous_notes, grid_changed):
    previous, current = notes_by_phrase(previous_notes), notes_by_phrase(data["notes"])
    changed = set(previous) | set(current)
    if not grid_changed:
        # 同音记法只影响谱面显示，保留该句及整曲的确认状态。
        changed = {phrase for phrase in changed
                   if [dict(n, label=None) for n in previous.get(phrase, ())]
                   != [dict(n, label=None) for n in current.get(phrase, ())]}
    confirmed = request.get("calibrated_phrases", sorted(set(data["calibrated_phrases"]) - changed))
    if not isinstance(confirmed, list) or any(type(p) is not int or p not in current for p in confirmed):
        raise ValueError("确认列表中含有无效的乐句。")
    confirmed = set(confirmed)
    ready = bool(current) and confirmed == current.keys()
    edited = bool(changed) or grid_changed
    overall = request.get("calibrated", data["calibrated"] and ready and not edited)
    if type(overall) is not bool:
        raise ValueError("整曲校准状态无效。")
    if overall and not ready:
        raise ValueError("请先确认所有乐句，再确认整曲已校准。")
    data.update(calibrated_phrases=sorted(confirmed), calibrated=overall)
    # 记法也是人工修改，避免下一次自动分析覆盖。
    if edited or previous != current:
        data["timing_edited"] = True


PRACTICE_KEY_COUNT = 6
PRACTICE_HOLD_BEATS = 3


def practice_keys(pitches):
    """全曲统一按音高安排落轨，连续同音共用一个键。"""
    if not pitches:
        return []
    # 将连打看成一个音，避免重复次数影响前后旋律的走向。
    runs = [p for i, p in enumerate(pitches) if not i or pitches[i-1] != p]
    lanes = range(1, PRACTICE_KEY_COUNT + 1)
    low, high = min(runs), max(runs)
    center = (PRACTICE_KEY_COUNT + 1) / 2
    # 窄音域集中在中间，宽音域压缩到六轨。相同音高始终有相同的首选位置。
    scale = (PRACTICE_KEY_COUNT - 1) / max(10, high - low)
    targets = [center + (pitch - (low + high) / 2) * scale for pitch in runs]
    costs = {key: (key - targets[0]) ** 2 for key in lanes}
    parents = []
    for i in range(1, len(runs)):
        interval = runs[i] - runs[i-1]
        # 级进走相邻轨，跳进允许跨轨。用整段旋律选择路径，长音阶到边界时可提前折返。
        step = min(3, max(1, round(abs(interval) / 2))) * (1 if interval > 0 else -1)
        next_costs = {}
        previous = {}
        for key in lanes:
            choices = []
            for last in lanes:
                if key == last:
                    continue
                move = key - last
                reversal = 10 if move * step < 0 else 0
                choices.append((costs[last] + reversal + abs(move - step), last))
            cost, previous[key] = min(choices)
            next_costs[key] = cost + (key - targets[i]) ** 2
        parents.append(previous)
        costs = next_costs

    path = [min(lanes, key=costs.get)]
    for previous in reversed(parents):
        path.append(previous[path[-1]])
    keys = []
    for i, pitch in enumerate(pitches):
        if not i or pitches[i-1] != pitch:
            key = path.pop()
        keys.append(key)
    return keys


def practice_score(data):
    """从 MIDI 时间表生成全曲练习谱，保留每个音的实际音高。"""
    beat = data.get("beat_seconds", .5)
    events = standard_midi(data, 60 / beat, data.get("beat_phase", 0.))["events"]
    phrases = {}
    for note, event in zip(data["notes"], events):
        degree, _, _ = score_label(note)
        if degree != "0" and event["end"] > event["start"]:
            phrases.setdefault(note["phrase"], []).append(dict(
                start=event["start"], end=event["end"], pitch=event["pitch"], written_pitch=note["pitch"],
                label=note["label"],
                hold=event["beats"] >= PRACTICE_HOLD_BEATS))
    result = []
    pitches = [n["pitch"] for notes in phrases.values() for n in notes]
    keys = iter(practice_keys(pitches))
    for phrase, notes in phrases.items():
        start = notes[0]["start"]
        notes[-1]["hold"] = True
        for note in notes:
            note["key"] = next(keys)
            note["start"] -= start
            note["end"] -= start
        result.append(dict(id=phrase, start=start, notes=notes))
    return result


def build_handler(project, original_override=None, *, studio=False, folder=None):
    from . import practice_history
    from .recordings import RecordingProject
    from .playback import Playback
    from audio.engine import available

    doc = (project / "notes.json" if project.is_dir() else project).resolve()
    initial = read_project(doc)
    media = project_media(doc, initial, folder)
    target = media.get("backing")
    recordings = RecordingProject(doc, target, practice_score)
    original = original_override.resolve() if original_override else media.get("original")
    # 保存需要本次会话的 token，以及页面读入工程时的文件版本。
    token = secrets.token_urlsafe(24)
    lock = threading.RLock()
    static = static_files((
        ("/", "review.html", "text/html; charset=utf-8"),
        ("/practice", "practice.html", "text/html; charset=utf-8"),
        ("/review.js", "review.js", "text/javascript; charset=utf-8"),
        ("/practice.js", "practice.js", "text/javascript; charset=utf-8"),
        ("/practice-timeline.js", "practice-timeline.js", "text/javascript; charset=utf-8"),
        ("/microphone.js", "microphone.js", "text/javascript; charset=utf-8"),
        ("/mic-capture.js", "mic-capture.js", "text/javascript; charset=utf-8"),
        ("/midi-sample.js", "midi-sample.js", "text/javascript; charset=utf-8"),
        ("/playback.js", "playback.js", "text/javascript; charset=utf-8"),
        ("/timeline.js", "timeline.js", "text/javascript; charset=utf-8"),
        ("/web-ui.css", "web-ui.css", "text/css; charset=utf-8"),
        ("/recording.js", "recording.js", "text/javascript; charset=utf-8"),
        ("/audio-controls.js", "audio-controls.js", "text/javascript; charset=utf-8"),
        ("/score-format.js", "score-format.js", "text/javascript; charset=utf-8"),
        ("/practice-session.js", "practice-session.js", "text/javascript; charset=utf-8"),
        ("/practice-history.js", "practice-history.js", "text/javascript; charset=utf-8"),
        ("/practice-lane.js", "practice-lane.js", "text/javascript; charset=utf-8"),
        ("/practice-rules.js", "practice-rules.js", "text/javascript; charset=utf-8"),
        ("/template-store.js", "template-store.js", "text/javascript; charset=utf-8"),
        ("/review-geometry.js", "review-geometry.js", "text/javascript; charset=utf-8"),
    ))
    if studio:
        for route in ("/", "/practice"):
            html, mime = static[route]
            static[route] = html.replace(b' data-studio hidden', b' data-studio'), mime
    audio = None

    def review_audio():
        nonlocal audio
        with lock:
            if audio is None:
                if not target or not original:
                    raise ValueError("在歌曲目录中找不到校准所需的原曲或伴奏。")
                soundtrack, reference, origin, kind = audio_for_review(initial, original, target)
                tracks = {"/soundtrack": wav_bytes(soundtrack)}
                if reference is not None:
                    tracks["/original"] = wav_bytes(reference)
                audio = tracks, playback_grid(initial, soundtrack), origin, kind
            return audio
    mixer_settings = doc.with_name("review-mixer.json")
    midi_file = doc.with_name("melody.mid")
    tones = [dict(program=program, label=label, sustain=sustain) for program, label, sustain in MIDI_TONES]
    tone_folder = STATIC_DIR / "midi_tones"
    tone_assets = {f"/midi-tone/{program}": tone_folder / f"{program}.mp3" for program, _, _ in MIDI_TONES}
    tones.insert(0, dict(program=HARMONICA_SYNTH, label="口琴1", synth=True))
    tone_programs = {tone["program"] for tone in tones}

    def project_grid(data):
        _, initial_grid, _, _ = review_audio()
        grid = dict(initial_grid, adjustment=data.get("review_sync_seconds", 0.))
        if "beat_phase" in data:
            grid.update(phase=data["beat_phase"], bpm=60/data["beat_seconds"])
        return grid

    def read_mixer():
        try:
            levels = json.loads(mixer_settings.read_text(encoding="utf-8"))
            return {name: levels[name] for name in MIXER_TRACKS
                    if type(levels[name]) is int and 0 <= levels[name] <= 150}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    player = Playback(initial["duration"], audio=review_audio, recordings=recordings)

    class Handler(LocalHandler):
        @staticmethod
        def close_recording():
            player.close()
            recordings.cancel()

        # 根路径返回本地页面，/project 返回时间表与版本，/soundtrack 和可选的 /original 供试听。
        def do_GET(self):
            if not self.local_only():
                return
            if self.path in static:
                body, mime = static[self.path]
                return self.reply(200, mime, body)
            if self.path in ("/soundtrack", "/original") or self.path.startswith("/soundtrack-"):
                try:
                    if self.path.startswith("/soundtrack-"):
                        if not target:
                            raise ValueError("找不到伴奏。")
                        percent = self.path[len("/soundtrack-"):]
                        if not percent.isdecimal() or len(percent) != 2:
                            raise ValueError("无效的练习速度")
                        speed = int(percent) / 100
                        return self.reply(200, "audio/wav", practice_backing(target, speed))
                    tracks, _, _, _ = review_audio()
                    return self.reply(200, "audio/wav", tracks[self.path])
                except API_ERRORS as exc:
                    return self.send_json(400, {"error": str(exc)})
            if self.path in tone_assets:
                try:
                    return self.reply(200, "audio/mpeg", tone_assets[self.path].read_bytes())
                except OSError:
                    return self.send_error(404)
            if self.path == "/project":
                try:
                    _, _, origin, kind = review_audio()
                    project_data, revision = snapshot(doc)
                    project_data.update(original=str(original), backing=str(target))
                    return self.send_json(200, dict(project=project_data, native_audio=available(), grid=project_grid(project_data), origin=origin, alignment=kind,
                                          mixer=read_mixer(), midi_tones=tones, default_midi_program=HARMONICA_SYNTH,
                                          has_midi=midi_file.is_file(),
                                          revision=revision, token=token))
                except API_ERRORS as exc:
                    return self.send_json(400, {"error": str(exc)})
            if self.path == "/practice-score":
                try:
                    with lock, project_lock(doc.parent):
                        data, revision = snapshot(doc)
                        if not midi_file.is_file() or not calibration_state(data)[2]:
                            return self.send_json(409, {"error": "请先生成 MIDI 并确认整曲已校准。"})
                        phrases = practice_score(data)
                    program = data.get("midi_program", HARMONICA_SYNTH)
                    return self.send_json(200, dict(phrases=phrases, native_audio=available(), token=token, duration=data["duration"],
                                                  beat=data.get("beat_seconds", .5),
                                                  hold_beats=PRACTICE_HOLD_BEATS,
                                                  midi_tones=tones, midi_program=program,
                                                  has_backing=bool(target and target.is_file()),
                                                  backing_level=read_mixer().get("backing", 65),
                                                  title=data.get("title") or (original.stem if original else doc.parent.name),
                                                  revision=revision))
                except API_ERRORS as exc:
                    return self.send_json(400, {"error": str(exc)})
            self.send_error(404)

        def do_POST(self):
            if self.path == "/practice-history":
                if not self.authorized("X-Review-Key", token):
                    return
                try:
                    limit = 32_000_000 + int((2*initial["duration"]+5)*192000*4)
                    body = self.read_body(limit, "练习历史")
                    req, raw = practice_history.unpack(body, self.headers.get("X-Metadata-Length"))
                    result = practice_history.request(doc, recordings, fingerprint(doc), initial["duration"], req, raw)
                    if isinstance(result, bytes):
                        return self.reply(200, "audio/wav", result)
                    return self.send_json(200, result)
                except API_ERRORS as exc:
                    return self.send_json(400, {"error": str(exc)})
            if self.path in ("/recordings", "/engine"):
                if not self.authorized("X-Review-Key", token):
                    return
                try:
                    upload = self.headers.get("X-Take")
                    limit = 2000000 if self.path == "/engine" else (int((initial["duration"]+4)*192000*4) if upload else 65536)
                    body = self.read_body(limit, "录音请求")
                    try:
                        request = json.loads(upload or body)
                    except ValueError as exc:
                        raise ValueError(f"录音请求格式无效：{exc}") from exc
                    if not isinstance(request, dict) or bool(upload) != (request.get("action") == "upload"):
                        raise ValueError("录音请求格式无效")
                    if self.path == "/engine":
                        return self.send_json(200, player.request(request))
                    if request["action"] in ("mix_input", "take_segment"):
                        raise ValueError("无效的录音请求")
                    if request["action"] in ("start", "calibrate"):
                        # 打开双工设备前原子地释放输出流，防止并发试听抢占设备。
                        with player.lock:
                            player.close()
                            result = recordings.request(request)
                    else:
                        result = recordings.request(request, body if upload else None)
                    if isinstance(result, bytes):
                        return self.reply(200, "audio/wav", result)
                    return self.send_json(200, result)
                except API_ERRORS as exc:
                    return self.send_json(400, {"error": str(exc)})
            if self.path not in ("/save", "/midi", "/midi-preview", "/mixer"):
                return self.send_error(404)
            if not self.authorized("X-Review-Key", token):
                return
            try:
                req = self.read_json(4000000)
                if self.path == "/mixer":
                    levels = {name: req[name] for name in MIXER_TRACKS}
                    if any(type(v) is not int or not 0 <= v <= 150 for v in levels.values()):
                        raise ValueError("试听音量应在 0% 到 150% 之间。")
                    with lock:
                        write_json(mixer_settings, levels)
                    return self.send_json(200, {})
                # 线程锁协调本服务的各个请求，工程锁协调其他进程；取锁后再读磁盘并比较版本。
                with lock, project_lock(doc.parent):
                    data, revision = snapshot(doc)
                    if req["revision"] != revision:
                        return self.send_json(409, {"error": "另一处已修改时间表，请刷新后重试。"})
                    saved_program = data.get("midi_program", HARMONICA_SYNTH)
                    program = req.get("midi_program", saved_program)
                    if "midi_program" in req:
                        if type(program) is not int or program not in tone_programs:
                            raise ValueError("请选择可用的 MIDI 音色。")
                        if program == HARMONICA_SYNTH:
                            data.pop("midi_program", None)
                        else:
                            data["midi_program"] = program
                    old_grid = project_grid(data)
                    apply_grid(data, req["grid"], old_grid)
                    bpm_changed = req["grid"]["bpm"] != old_grid["bpm"]
                    # BPM 换算已经保留音符时间。参考拍或音轨偏移改变时才需重新校准。
                    grid_changed = any(req["grid"][key] != old_grid[key] for key in ("phase", "adjustment"))
                    previous_notes = [n.copy() for n in data["notes"]]
                    if isinstance(req.get("notes"), list):
                        apply_structure(data, req["notes"])
                    else:
                        apply_edits(data, req["changes"])
                    if self.path == "/midi-preview":
                        return self.send_json(200, standard_midi(data, req["grid"]["bpm"], req["grid"]["phase"]))
                    if self.path == "/midi":
                        payload = midi_bytes(data, req["grid"]["bpm"], req["grid"]["phase"])
                        return self.reply(200, "audio/midi", payload, "harmonica.mid")
                    apply_calibration(data, req, previous_notes, grid_changed)
                    if original_override:
                        data["original"] = str(original)
                    backup_project(doc, int(req.get("backupCount") or 20))
                    midi_updated = req.get("calibrated") is True or (
                        data["calibrated"] and (bpm_changed or program != saved_program))
                    if midi_updated:
                        save_midi_project(doc, data)
                    else:
                        write_project(doc, data)
                    revision = fingerprint(doc)
                self.send_json(200, dict(revision=revision, calibrated=data["calibrated"], midi_updated=midi_updated,
                                         calibrated_phrases=data["calibrated_phrases"], has_midi=midi_file.is_file()))
            except API_ERRORS as exc:
                self.send_json(400, {"error": str(exc)})

    return Handler


def serve(project, no_browser, original_override=None, *, practice=False):
    # 绑定回环地址并由操作系统分配可用端口；终端打印的地址只用于本次校时。
    with loopback_server(build_handler(project, original_override)) as server:
        host = f"127.0.0.1:{server.server_port}"
        url = f"http://{host}/"
        print(f"{url}  (Ctrl+C to close)", flush=True)
        if not no_browser:
            webbrowser.open(url + ("practice" if practice else ""))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.RequestHandlerClass.close_recording()
