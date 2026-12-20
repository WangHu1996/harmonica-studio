"""每个工程独立的练习档案。摘要、轨迹和单声道声音一次提交，正式录音不参与。"""
import json
import math
import secrets
import sqlite3
import time
import zlib
from contextlib import closing

import numpy as np

from audio.pcm import wav
from audio.review_audio import practice_percent


def unpack(body, header):
    """浏览器把 JSON 与 Float32 单声道 PCM 拼接，避免大录音的 Base64 开销。"""
    size = int(header or len(body))
    if not 0 < size <= min(len(body), 32_000_000):
        raise ValueError("练习资料大小无效")
    request = json.loads(body[:size])
    if not isinstance(request, dict):
        raise ValueError("练习请求无效")
    return request, memoryview(body)[size:]


def prepare(req, raw, recordings, revision, duration):
    item = req["item"]
    session = item["session"]
    if session["revision"] != revision or session["version"] != 1:
        raise ValueError("谱面已更新，请刷新后再练习")
    mode = session["input"]
    percent = practice_percent(session["speed"])
    total = item["points"]
    if mode not in ("microphone", "keyboard") or not isinstance(total, int) or not 0 <= total <= (
            100 if mode == "microphone" else 1000000):
        raise ValueError("练习分数无效")
    first, last = int(item["first"]), int(item["last"])
    if not 1 <= first <= last or not isinstance(session["events"], list) or not item["targets"]:
        raise ValueError("练习范围无效")
    info = dict(id=secrets.token_hex(12), created=int(time.time()*1000), revision=revision,
                first=first, last=last, input=mode, percent=percent, points=total, rules=1,
                complete=item["complete"] is True, offset=item.get("offset", 0))
    sound = None
    if mode == "microphone":
        if req.get("temporary"):
            clip = recordings.practice_audio(req["temporary"])
            if clip["speed"] != session["speed"]:
                raise ValueError("临时录音速度已变化")
            samples, rate = clip["samples"], clip["rate"]
        else:
            samples, rate = np.frombuffer(raw, dtype="<f4"), int(req["rate"])
        if not 8000 <= rate <= 192000 or not 0 < len(samples) <= rate*(duration/session["speed"]+5):
            raise ValueError("录音时长或采样率无效")
        if not math.isfinite(item["end"]) or item["end"] <= 0 or not np.isfinite(samples).all():
            raise ValueError("练习声音无效")
        # 历史回听使用 16 位，原速正式版本仍通过原始录音单独保存。
        sound = wav(samples, "PCM_16", rate=rate)
    payload = zlib.compress(json.dumps(item, allow_nan=False, separators=(",", ":")).encode(), 1)
    return info, payload, sound


def request(doc, recordings, revision, duration, req, raw=b""):
    action = req["action"]
    path = doc.parent / "practice-history.sqlite3"
    if action == "list" and not path.exists():
        return []
    if action == "save":
        info, payload, sound = prepare(req, raw, recordings, revision, duration)
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts(
                id TEXT PRIMARY KEY, info TEXT NOT NULL, payload BLOB NOT NULL, sound BLOB)""")
            if action == "save":
                db.execute("INSERT INTO attempts VALUES(?,?,?,?)",
                           (info["id"], json.dumps(info), payload, sound))
                return info
            if action == "list":
                return [json.loads(row[0]) for row in db.execute("SELECT info FROM attempts ORDER BY rowid DESC")]
            key = req["id"]
            if action == "delete":
                return dict(deleted=db.execute("DELETE FROM attempts WHERE id=?", (key,)).rowcount)
            if action not in ("load", "audio"):
                raise ValueError("未知的练习历史操作")
            query = "SELECT sound FROM attempts WHERE id=?" if action == "audio" else (
                "SELECT payload FROM attempts WHERE id=?")
            row = db.execute(query, (key,)).fetchone()
            if not row or not row[0]:
                raise ValueError("记录或音频不存在")
            return row[0] if action == "audio" else json.loads(zlib.decompress(row[0]))
    except (sqlite3.Error, zlib.error) as exc:
        raise ValueError(f"练习历史读写失败：{exc}") from exc
