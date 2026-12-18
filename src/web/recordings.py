"""录音工程独立于 MIDI 校准表。所有修改在工程锁内执行，音频文件只接受内部生成的名称。"""
import hashlib
import io
import json
import secrets
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import numpy as np
import soundfile as sf

from audio import native_capture
from audio.recording import RATE, PAD, assemble, impulse, mixdown, mono_pcm, settings, stereo, wav
from core.project import calibration_state, read_project
from core.workflow import project_lock, write_binary, write_json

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

    def read(self):
        if self.manifest.exists():
            return json.loads(self.manifest.read_text(encoding="utf-8"))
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

    def add_take(self, state, spans, samples, rate, lead, delay, source, overruns=0):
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
        path = self.take_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = io.BytesIO()
        sf.write(payload, samples, rate, format="WAV", subtype="FLOAT")
        write_binary(path, payload.getvalue())
        state["takes"].append(item)
        try:
            self.save(state)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return dict(state=state, added=key)

    def read_audio(self, item):
        samples, rate = sf.read(self.take_path(item["id"]), dtype="float32")
        if samples.ndim != 1 or rate != item["rate"]:
            raise ValueError("录音格式与工程记录不符")
        origin = item["spans"][0]["start"]-item["lead"]-item["delay"]/1000
        return mono_pcm(samples, rate), round(origin*RATE)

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
        rate = config["rate"]
        measuring = req["action"] == "calibrate"
        if measuring:
            guide, zero = native_capture.calibration_track(rate), 0
        else:
            backing = self.backing if req.get("backing") else None
            guide, zero = native_capture.guide_track(backing, spans[0]["start"], spans[-1]["end"],
                                                    beat, rate, bounded(req.get("volume", .65), 0, 1.5))
        delay = bounded(req.get("delay", 0), -500, 500)
        import sounddevice as sd
        try:
            capture = native_capture.NativeCapture(config, guide, zero)
        except sd.PortAudioError as exc:
            raise ValueError(f"无法启动声卡，请检查设备、通道和采样率。{exc}") from exc
        session = secrets.token_hex(12)
        self.active = dict(session=session, capture=capture, measuring=measuring, delay=delay, spans=spans)
        # 浏览器异常退出也要释放设备，不依赖页面的最后一个请求。
        threading.Thread(target=self.watch, args=(session,), daemon=True).start()
        return dict(session=session, lead=zero/rate)

    def watch(self, session):
        while True:
            time.sleep(2)
            with self.lock:
                if not self.active or self.active["session"] != session:
                    return
                if time.monotonic()-self.active["capture"].heartbeat > 10:
                    self.cancel()
                    return

    def cancel(self):
        with self.lock:
            if self.active:
                job, self.active = self.active, None
                job["capture"].close()

    def native_poll(self, req):
        job = self.active
        if not job or job["session"] != req["session"]:
            raise ValueError("录音已停止，请重新开始。")
        cap = job["capture"]
        cap.heartbeat = time.monotonic()
        if req["action"] == "poll" and cap.stream.active:
            pos = cap.position
            level = float(np.max(np.abs(cap.audio[max(0, pos-cap.rate//10):pos]), initial=0))
            return dict(running=True, position=(pos-cap.zero)/cap.rate, peak=cap.peak, level=level,
                        overruns=cap.overruns, samples=cap.audio[max(0, pos-2048):pos].tolist())
        self.cancel()
        if req["action"] == "cancel":
            return dict(cancelled=True)
        if cap.error:
            raise ValueError(cap.error)
        if job["measuring"]:
            return dict(delay=native_capture.estimate_delay(cap.guide, cap.audio[:cap.position], cap.rate))
        with ExitStack() as stack:
            # 停录后无法重新采集。短暂占锁时等待，长时间占锁则另存原始音频供恢复。
            for retry in range(31):
                try:
                    stack.enter_context(project_lock(self.doc.parent))
                    break
                except BlockingIOError:
                    if retry == 30:
                        self.root.mkdir(exist_ok=True)
                        recovery = self.root / f"待恢复-{job['session']}.wav"
                        sf.write(recovery, cap.audio[:cap.position], cap.rate, subtype="FLOAT")
                        raise ValueError(f"工程仍被占用，含倒数段的原始录音已另存到 {recovery}")
                    time.sleep(.1)
            # 录制期间若其他窗口改了 MIDI，仍按开始录制时的乐句保存原始音频。
            # 采用和拼接时会再核对乐句时间，避免覆盖新校准。
            delay = job["delay"]
            begin = max(0, cap.zero-round((PAD+.5)*cap.rate))
            return self.add_take(self.read(), job["spans"], cap.audio[begin:cap.position],
                                 cap.rate, (cap.zero-begin)/cap.rate, delay, "声卡", cap.overruns)

    def check_revision(self, revision):
        if hashlib.sha256(self.doc.read_bytes()).hexdigest() != revision:
            raise ValueError("校准工程已变化，请刷新练习页。")

    def request(self, req, payload=None):
        with self.lock:
            action = req["action"]
            if action in ("poll", "finish", "cancel"):
                return self.native_poll(req)
            if self.active:
                raise ValueError("录音设备正在使用，请先停止。")
            if action == "devices":
                import sounddevice as sd
                try:
                    return dict(devices=native_capture.devices(), profile=device_preferences())
                except sd.PortAudioError as exc:
                    raise ValueError(f"无法枚举声卡。{exc}") from exc
            if action == "profile":
                return device_preferences(req["config"], req["delay"])
            with project_lock(self.doc.parent):
                self.check_revision(req["revision"])
                data = read_project(self.doc)
                if not calibration_state(data)[2]:
                    raise ValueError("请先确认整曲校准。")
                spans = phrase_spans(self.score_fn(data))
                first, last = int(req.get("first", 1)), int(req.get("last", len(spans)))
                if not 1 <= first <= last <= len(spans):
                    raise ValueError("乐句范围无效")
                selected = spans[first-1:last]
                state = self.read()
                if action == "state":
                    return dict(state=state)
                if action in ("start", "calibrate"):
                    return self.native_start(req, selected, data["beat_seconds"])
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
                elif action in ("preview", "dry", "mix"):
                    dry, cuts = self.dry(state, spans, data["duration"])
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

