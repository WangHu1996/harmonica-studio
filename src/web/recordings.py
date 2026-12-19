"""录音工程独立于 MIDI 校准表。所有修改在工程锁内执行，音频文件只接受内部生成的名称。"""
import json
import secrets
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import numpy as np
import soundfile as sf
from audio import engine

from audio import native_capture
from . import recovery
from audio.pcm import MIX_RATE as RATE, read_take, stereo, wav
from audio.recording import assemble, impulse, mixdown, settings
from core.project import calibration_state
from core.store import snapshot, project_lock, write_binary, write_json

DEVICE_FILE = Path(__file__).resolve().parents[2] / "local" / "audio-devices.json"


def device_preferences(config=None, delay=None):
    """工作台重启后端口会改变，设备与往返延迟按设备名持久化到本地。"""
    DEVICE_FILE.parent.mkdir(exist_ok=True)
    with project_lock(DEVICE_FILE.parent):
        profile = json.loads(DEVICE_FILE.read_text(encoding="utf-8")) if DEVICE_FILE.exists() else {}
        if config:
            selected = audio_config(config)
            names = {key: str(config[key])[:256] for key in ("name", "api", "outputName")}
            profile["selected"] = {**selected, **names}
            key = json.dumps([names["api"], names["name"], names["outputName"], selected["channel"],
                              selected["rate"], selected["block"]], ensure_ascii=False, separators=(",", ":"))
            profile.setdefault("delays", {})[key] = bounded(delay, -500, 500)
            write_json(DEVICE_FILE, profile)
        return profile


def phrase_spans(phrases):
    return [dict(id=p["id"], start=p["start"], end=p["start"]+p["notes"][-1]["end"]) for p in phrases]


def bounded(value, low, high):
    number = float(value)
    if not low <= number <= high:
        raise ValueError("数值超出允许范围")
    return number


def audio_config(req):
    config = {key: int(req[key]) for key in ("rate", "channel", "input", "output", "block")}
    if config["rate"] not in (44100, 48000) or config["block"] not in (128, 256, 512, 1024):
        raise ValueError("无效的采样率或缓冲区")
    if min(config["input"], config["output"]) < 0:
        raise ValueError("请选择录音和播放设备")
    return config


class RecordingProject:
    def __init__(self, doc, backing, score_fn):
        self.doc = Path(doc)
        self.backing = backing
        self.score_fn = score_fn
        self.root = self.doc.parent / "recordings"
        self.manifest = self.root / "recording.json"
        self.lock = threading.RLock()
        self.active = None
        self.practice = None

    def remember(self, token, raw, rate, zero, frames, speed):
        with self.lock:
            self.practice = dict(token=token, samples=raw[zero:], rate=rate, zero=zero, frames=frames, speed=speed)

    def practice_audio(self, token):
        with self.lock:
            if not self.practice or self.practice["token"] != token:
                raise ValueError("本次练习已被替换，请重新录制")
            return self.practice

    def analysis_path(self, key):
        return self.take_path(key).with_suffix(".pitch.npz")

    def save_frames(self, key, rate, frames):
        # 派生缓存损坏或写入失败时可从浮点 WAV 重建，不能影响录音保存。
        from core.store import atomic_output
        try:
            stat = self.take_path(key).stat()
            rows = np.asarray(frames, dtype=np.float64).reshape(-1, 3)
            with atomic_output(self.analysis_path(key), "wb") as stream:
                np.savez_compressed(stream, rows=rows, version=engine.ANALYSIS_VERSION, rate=rate,
                                    stamp=stat.st_mtime_ns, size=stat.st_size)
        except (OSError, ValueError):
            pass

    def analyze(self, item, spans):
        import zipfile
        if not engine.available() or not all(p in item["spans"] for p in spans):
            raise ValueError("无法分析该选区")
        key, rate = item["id"], item["rate"]
        path = self.take_path(key)
        stat = path.stat()
        try:
            with np.load(self.analysis_path(key), allow_pickle=False) as cached:
                if (int(cached["version"]) != engine.ANALYSIS_VERSION or int(cached["rate"]) != rate
                        or int(cached["stamp"]) != stat.st_mtime_ns or int(cached["size"]) != stat.st_size):
                    raise ValueError("缓存过期")
                rows = cached["rows"]
                if rows.ndim != 2 or rows.shape[1] != 3:
                    raise ValueError("缓存格式无效")
                frames = [(int(i), None if np.isnan(p) else float(p), float(v)) for i,p,v in rows]
        except (OSError, ValueError, EOFError, KeyError, zipfile.BadZipFile):
            samples, actual = sf.read(path, dtype="float32")
            if actual != rate or samples.ndim != 1:
                raise ValueError("录音采样率或通道不符")
            frames = engine.pitch_frames(samples, rate)
            self.save_frames(key, rate, frames)
        origin = spans[0]["start"]-item["spans"][0]["start"]+item["lead"]+item["delay"]/1000
        zero = round(origin*rate)
        duration = spans[-1]["end"]-spans[0]["start"]
        return dict(rate=rate, hop=engine.HOP, frames=[(i-zero, p, v) for i,p,v in frames
                    if -.24*rate <= i-zero <= (duration+.45)*rate])

    def read(self):
        if self.manifest.exists():
            state = json.loads(self.manifest.read_text(encoding="utf-8"))
            state["mix"] = settings(state.get("mix", {}))
            return state
        return dict(version=1, generation=0, takes=[], choices={}, mix=settings({}))

    def save(self, state):
        self.root.mkdir(exist_ok=True)
        state["generation"] += 1
        write_json(self.manifest, state)

    def take_path(self, key):
        if not isinstance(key, str) or len(key) != 24 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("录音编号无效")
        return self.root / "takes" / (key+".wav")

    def find(self, state, key):
        item = next((t for t in state["takes"] if t["id"] == key), None)
        if not item or not self.take_path(key).is_file():
            raise ValueError("录音已不存在，请刷新页面。")
        return item

    def add_take(self, state, spans, samples, rate, lead, delay, source, overruns=0, recovery_id=None):
        if not len(samples) or not np.isfinite(samples).all():
            raise ValueError("没有可保存的录音")
        end = spans[0]["start"] + len(samples)/rate-lead-delay/1000
        covered = [p for p in spans if p["end"] <= end+.025]
        if not covered:
            raise ValueError("还没有录完一句，请至少录完首句再保存。")
        key = secrets.token_hex(12)
        item = dict(id=key, created=time.strftime("%m-%d %H:%M:%S"), source=source, rate=rate,
                    lead=lead, delay=delay, spans=covered, overruns=overruns,
                    peak=float(np.abs(samples).max()), length=len(samples)/rate)
        if recovery_id:
            item["recovery"] = recovery_id
        path = self.take_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_binary(path, wav(samples, rate=rate))
        state["takes"].append(item)
        try:
            self.save(state)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return dict(state=state, added=key)

    def read_audio(self, item):
        samples = read_take(self.take_path(item["id"]), item["rate"])
        origin = item["spans"][0]["start"]-item["lead"]-item["delay"]/1000
        return samples, round(origin*RATE)

    def playback(self, item, spans):
        if not all(p in item["spans"] for p in spans):
            raise ValueError("该版本未覆盖所选乐句，或谱面时间已改变。")
        samples, origin = self.read_audio(item)
        first = round(spans[0]["start"]*RATE)
        last = round(spans[-1]["end"]*RATE)
        result = np.zeros(last-first, dtype="float32")
        a, b = max(first, origin), min(last, origin+len(samples))
        if b > a:
            result[a-first:b-first] = samples[a-origin:b-origin]
        return wav(result)

    def take_segment(self, item, spans, start, end):
        """按文件原采样率读取回听区间，避免点一个音也要转换整曲和编解码 WAV。"""
        if not all(p in item["spans"] for p in spans):
            raise ValueError("录音版本不覆盖当前选区")
        rate = item["rate"]
        offset = spans[0]["start"]-item["spans"][0]["start"]+item["lead"]+item["delay"]/1000
        first = round((offset+start)*rate)
        count = round((end-start)*rate)
        if not 0 < count <= (spans[-1]["end"]-spans[0]["start"]+3)*rate:
            raise ValueError("回听范围无效")
        data = np.zeros(count, dtype="float32")
        with sf.SoundFile(self.take_path(item["id"])) as source:
            if source.channels != 1 or source.samplerate != rate:
                raise ValueError("录音采样率或通道不符")
            if first < len(source) and first+count > 0:
                source.seek(max(0, first))
                source.read(out=data[max(0, -first):])
        return data, rate

    def dry(self, state, spans, duration):
        def load(key):
            return self.read_audio(self.find(state, key))

        for p in spans:
            choice = state["choices"].get(str(p["id"]))
            if choice and p not in self.find(state, choice["take"])["spans"]:
                raise ValueError("乐句时间已改变，请取消旧确认并重新选择录音。")
        return assemble(round(duration*RATE), spans, state["choices"], load, settings(state["mix"]))

    def native_start(self, req, spans, beat):
        config = audio_config(req)
        measuring = req["action"] == "calibrate"
        delay = bounded(req.get("delay", 0), -500, 500)
        capture = native_capture.open_session(
            config, measuring=measuring, backing=self.backing if req.get("backing") else None,
            start=spans[0]["start"], end=spans[-1]["end"], beat=beat, volume=bounded(req.get("volume", .65), 0, 1.5))
        session = secrets.token_hex(12)
        self.active = dict(session=session, capture=capture, measuring=measuring, delay=delay, spans=spans)
        if not measuring:
            try:
                info = dict(rate=config["rate"], zero=capture.zero, device=config, spans=spans,
                            delay=delay, created=time.strftime("%m-%d %H:%M:%S"))
                self.active["journal"] = recovery.Journal(self.root, session, info)
            except BaseException:
                self.cancel()
                raise
        # 浏览器异常退出也要释放设备，不依赖页面的最后一个请求。
        threading.Thread(target=self.watch, args=(session,), daemon=True).start()
        return dict(session=session, lead=capture.lead)

    def watch(self, session):
        while True:
            time.sleep(.5)
            with self.lock:
                if not self.active or self.active["session"] != session:
                    return
                journal = self.active.get("journal")
                if journal:
                    try:
                        journal.append(self.active["capture"])
                    except OSError:
                        self.cancel()
                        return
                if self.active["capture"].expired():
                    self.cancel()
                    return

    def cancel(self):
        with self.lock:
            if self.active:
                job, self.active = self.active, None
                journal = job.get("journal")
                try:
                    job["capture"].close()
                    if journal:
                        journal.append(job["capture"])
                finally:
                    if journal:
                        journal.close()

    def native_poll(self, req):
        job = self.active
        if not job or job["session"] != req["session"]:
            raise ValueError("录音已停止，请重新开始。")
        cap = job["capture"]
        if req["action"] == "poll":
            if not job["measuring"] and req.get("fx") and cap.engine is not None:
                native_capture.engine.monitor(cap.engine, req["fx"])
            status = cap.poll()
            if status is not None:
                return dict(running=True, **status)
        self.cancel()
        if req["action"] == "cancel":
            return dict(cancelled=True)
        if job["measuring"]:
            return dict(delay=cap.measured_delay())
        captured = cap.result()
        with ExitStack() as stack:
            # 短暂占锁时等待，长时间占锁则保留分段日志供下次恢复。
            for retry in range(31):
                try:
                    stack.enter_context(project_lock(self.doc.parent))
                    break
                except BlockingIOError:
                    if retry == 30:
                        self.root.mkdir(exist_ok=True)
                        raise ValueError("工程仍被占用，录音已暂存，请刷新版本列表恢复。")
                    time.sleep(.1)
            # 录制期间若其他窗口改了 MIDI，仍按开始录制时的乐句保存原始音频。
            # 采用和拼接时会再核对乐句时间，避免覆盖新校准。
            delay = job["delay"]
            samples, lead = captured.take()
            state = self.read()
            if any(t.get("recovery") == job["session"] for t in state["takes"]):
                raise ValueError("录音已由其他窗口恢复，请刷新列表")
            result = self.add_take(state, job["spans"], samples, captured.rate, lead, delay,
                                   "声卡", captured.overruns, job["session"])
            if "journal" in job:
                recovery.discard(job["journal"].folder)
            return result

    def recover(self, req, state, spans):
        key = req["id"]
        with recovery.open_log(self.root, key) as (folder, info, raw):
            action = req["action"]
            if action == "listen_recovery":
                return wav(recovery.read_samples(raw), rate=info["rate"])
            result = dict(state=state)
            if action == "recover":
                if any(t.get("recovery") == key for t in state["takes"]):
                    raise ValueError("这段录音已恢复，请刷新版本列表")
                if not all(span in spans for span in info["spans"]):
                    raise ValueError("谱面时间已变，保留恢复文件。请还原录制时的工程后再恢复。")
                audio = native_capture.CapturedAudio(recovery.read_samples(raw), info["rate"], info["zero"], 0)
                samples, lead = audio.take()
                result = self.add_take(state, info["spans"], samples, audio.rate, lead,
                                       info["delay"], "恢复", recovery_id=key)
        recovery.discard(folder)
        return result

    def request(self, req, payload=None):
        with self.lock:
            action = req["action"]
            if action in ("poll", "finish", "cancel"):
                return self.native_poll(req)
            if self.active:
                raise ValueError("录音设备正在使用，请先停止。")
            if action == "devices":
                return dict(devices=native_capture.devices(), profile=device_preferences())
            if action == "profile":
                return device_preferences(req["config"], req["delay"])
            with project_lock(self.doc.parent):
                data, revision = snapshot(self.doc)
                if revision != req["revision"]:
                    raise ValueError("校准工程已变化，请刷新练习页。")
                if not calibration_state(data)[2]:
                    raise ValueError("请先确认整曲校准。")
                spans = phrase_spans(self.score_fn(data))
                first, last = int(req.get("first", 1)), int(req.get("last", len(spans)))
                if not 1 <= first <= last <= len(spans):
                    raise ValueError("乐句范围无效")
                selected = spans[first-1:last]
                state = self.read()
                if action == "state":
                    return dict(state=state, pending=recovery.pending(self.root, state))
                if action in ("listen_recovery", "recover", "discard_recovery"):
                    return self.recover(req, state, spans)
                if action in ("start", "calibrate"):
                    return self.native_start(req, selected, data["beat_seconds"])
                if action == "take_segment":
                    return self.take_segment(self.find(state, req["take"]), selected, req["start"], req["end"])
                if action == "analysis":
                    return self.analyze(self.find(state, req["take"]), selected)
                if action in ("practice_audio", "save_practice"):
                    clip = self.practice_audio(req["temporary"])
                    if action == "practice_audio":
                        return wav(clip["samples"], rate=clip["rate"])
                    if clip["speed"] != 1:
                        raise ValueError("只有原速练习可保存为版本")
                    rate = clip["rate"]
                    result = self.add_take(state, selected, clip["samples"], rate, 0., 0., "练习")
                    self.save_frames(result["added"], rate, [(i-clip["zero"],p,v) for i,p,v in clip["frames"]])
                    self.practice = None
                    return result
                if action == "upload":
                    rate = int(req["rate"])
                    audio = np.frombuffer(payload, dtype="<f4")
                    if not 8000 <= rate <= 192000 or len(audio)/rate > selected[-1]["end"]-selected[0]["start"]+3:
                        raise ValueError("录音时长或采样率无效")
                    return self.add_take(state, selected, audio, rate, 0., 0., "练习")
                if action == "play":
                    return self.playback(self.find(state, req["take"]), selected)
                if action == "backing":
                    if not self.backing:
                        raise ValueError("工程缺少伴奏。")
                    return wav(stereo(self.backing))
                if action == "impulse":
                    return wav(impulse(settings(req["mix"])))
                if req.get("generation") != state["generation"]:
                    raise ValueError("录音工程已由其他窗口更新，请刷新版本列表。")
                if action in ("choose", "clear"):
                    if action == "choose":
                        item = self.find(state, req["take"])
                        if not all(p in item["spans"] for p in selected):
                            raise ValueError("请选取该版本已完整录制的乐句。")
                    for phrase in selected:
                        key = str(phrase["id"])
                        if action == "clear":
                            state["choices"].pop(key, None)
                        else:
                            state["choices"][key] = dict(take=item["id"], shift=0.)
                elif action == "delete":
                    item = self.find(state, req["take"])
                    if any(c["take"] == item["id"] for c in state["choices"].values()):
                        raise ValueError("该版本已被采用，请先取消对应乐句的确认。")
                    state["takes"].remove(item)
                    self.save(state)
                    self.take_path(item["id"]).unlink(missing_ok=True)
                    self.analysis_path(item["id"]).unlink(missing_ok=True)
                    return dict(state=state)
                elif action == "adjust":
                    item = self.find(state, req["take"])
                    item["delay"] = bounded(req["delay"], -500, 500)
                elif action == "cut":
                    choice = state["choices"].get(str(selected[0]["id"]))
                    previous = state["choices"].get(str(spans[first-2]["id"])) if first>1 else None
                    if not choice or not previous or previous["take"] == choice["take"]:
                        raise ValueError("只有相邻两句采用不同版本时才有拼接点。")
                    choice["shift"] = bounded(req["shift"], -500, 500)
                    _, cuts = self.dry(state, spans, data["duration"])
                    if str(selected[0]["id"]) not in cuts:
                        raise ValueError("两句没有重叠录音，已各自淡出和淡入。")
                elif action == "settings":
                    state["mix"] = settings(req["mix"])
                elif action in ("preview", "dry", "mix", "mix_input"):
                    dry, cuts = self.dry(state, spans, data["duration"])
                    if action == "mix_input":
                        return dry
                    if action == "preview":
                        return wav(dry)
                    scale = 1.
                    if action == "mix":
                        if not self.backing:
                            raise ValueError("工程缺少伴奏。")
                        dry, scale = mixdown(dry, stereo(self.backing), settings(state["mix"]))
                    path = self.root / ("整曲干音.wav" if action == "dry" else "整曲混音.wav")
                    write_binary(path, wav(dry, "FLOAT" if action == "dry" else "PCM_24"))
                    return dict(path=str(path), scale=scale, cuts=cuts)
                else:
                    raise ValueError("未知的录音操作")
                self.save(state)
                return dict(state=state)

