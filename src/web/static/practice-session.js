"use strict";
// 练习核心只认识谱面秒。负值表示预备拍，0 为范围首音，暂停与绘制不推进时间。
var PracticeSession;
(function (PracticeSession) {
    function speedOf(percent) {
        if (!Number.isInteger(percent) || percent < 50 || percent > 100)
            throw Error("请输入 50 到 100 的整数速度百分比。");
        return percent / 100;
    }
    PracticeSession.speedOf = speedOf;
    function backingPath(speed) {
        const percent = Math.round(100 * speed);
        if (speedOf(percent) !== speed)
            throw Error("无效的练习倍率");
        return percent === 100 ? "soundtrack" : "soundtrack-" + percent;
    }
    PracticeSession.backingPath = backingPath;
    // 事件只含标量。历史可序列化，永远不引用 AudioBuffer、设备或 DOM。
    class Journal {
        constructor(meta) {
            this.meta = meta;
            this.events = [];
            this.listeners = new Set();
        }
        subscribe(listener) {
            this.listeners.add(listener);
            return () => this.listeners.delete(listener);
        }
        emit(time, data) {
            const event = Object.freeze({ ...data, time });
            this.events.push(event);
            for (const listener of this.listeners)
                listener(event);
        }
        snapshot() {
            // 采集可能按块迟到。只在结束时排序，同一时刻保留事件写入顺序。
            return Object.freeze({ ...this.meta, version: 1,
                events: Object.freeze(this.events.slice().sort((a, b) => a.time - b.time)) });
        }
    }
    PracticeSession.Journal = Journal;
    // 拖动回放时从任意时刻开始消费事件，半开区间避免相邻帧重复触发。
    function lowerBound(rows, time, stamp) {
        let lo = 0, hi = rows.length;
        while (lo < hi) {
            const mid = (lo + hi) >>> 1;
            if (stamp(rows[mid]) < time)
                lo = mid + 1;
            else
                hi = mid;
        }
        return lo;
    }
    PracticeSession.lowerBound = lowerBound;
    function between(events, start, end) {
        return events.slice(lowerBound(events, start, e => e.time), lowerBound(events, end, e => e.time));
    }
    PracticeSession.between = between;
    // 仅保留当前页面最近几次，不改变正式录音和临时麦克风音频的生命周期。
    class History {
        constructor() {
            this.entries = [];
        }
        add(journal) {
            const entry = journal.snapshot();
            this.entries.unshift(entry);
            this.entries.length = Math.min(12, this.entries.length);
            return entry;
        }
        list(range, input) {
            return this.entries.filter(item => item.range === range && item.input === input);
        }
        clear() { this.entries.length = 0; }
    }
    PracticeSession.History = History;
    /** 切换范围、速度、判定八度或谱面版本后不沿用别组的最高分。 */
    function bestOf(rows, key) {
        return rows.filter(r => r.complete && r.input === key.input && r.percent === key.percent &&
            r.revision === key.revision && r.first === key.first && r.last === key.last &&
            r.offset === key.offset && r.rules === key.rules)
            .reduce((best, r) => !best || r.points > best.points ? r : best, undefined);
    }
    PracticeSession.bestOf = bestOf;
    /** 长按按音头与收音的实际权重比较，多按罚分只计入整段总分。 */
    function keyboardScores(notes, events, values, head, tail) {
        const scores = notes.map(() => 0);
        for (const event of events) {
            if (event.kind !== "head" && event.kind !== "tail")
                continue;
            const i = event.index;
            if (!notes[i])
                continue;
            const weight = event.kind === "tail" ? tail : notes[i].hold ? head : head + tail;
            scores[i] += weight * (values[event.grade] ?? 0);
        }
        return scores;
    }
    PracticeSession.keyboardScores = keyboardScores;
    /** 只读取当前时刻之前的采集数据。累计有效音长，短暂换气期间保留已有进度。 */
    function feedback(frames, note, time, offset, speed) {
        let voiced = 0, first = Infinity, sum = 0, weight = 0;
        const target = note.written_pitch + offset;
        for (let i = lowerBound(frames, note.start, f => f.time); i < frames.length; i++) {
            const f = frames[i];
            if (f.time > time || f.time >= note.end)
                break;
            if (f.pitch == null)
                continue;
            const error = f.pitch - target;
            if (Math.abs(error) <= .65) {
                first = Math.min(first, f.time);
                voiced += Math.min(f.length, time - f.time, note.end - f.time);
            }
            if (time - f.time <= .09 * speed) {
                const w = Math.exp((f.time - time) / (.035 * speed));
                sum += error * w;
                weight += w;
            }
        }
        const cents = weight ? Math.round(sum * 100 / weight) : null;
        return { cents, hit: cents !== null && Math.abs(cents) <= 65,
            flash: Math.max(0, 1 - (time - first) / (.28 * speed)),
            charge: Math.min(1, voiced / Math.max(.001, (note.end - note.start) * .7)) };
    }
    PracticeSession.feedback = feedback;
    function lane(width, time, beat) {
        const line = width * .24;
        const scale = width / Math.max(3.5, Math.min(7, beat * 8));
        const x = (stamp) => line + (stamp - time) * scale;
        return { line, scale, x, left: time - (line + 10) / scale, right: time + (width - line) / scale };
    }
    PracticeSession.lane = lane;
})(PracticeSession || (PracticeSession = {}));
