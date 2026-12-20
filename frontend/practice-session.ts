// 练习核心只认识谱面秒。负值表示预备拍，0 为范围首音，暂停与绘制不推进时间。
namespace PracticeSession {
  export function speedOf(percent: number): number {
    if (!Number.isInteger(percent) || percent < 50 || percent > 100)
      throw Error("请输入 50 到 100 的整数速度百分比。");
    return percent / 100;
  }

  export function backingPath(speed: number): string {
    const percent = Math.round(100 * speed);
    if (speedOf(percent) !== speed) throw Error("无效的练习倍率");
    return percent === 100 ? "soundtrack" : "soundtrack-" + percent;
  }

  export type Input = "keyboard" | "microphone";
  type Signal =
    | {kind: "press" | "release"; key: number; pitch: number; index: number}
    | {kind: "head" | "tail"; key: number; index: number; grade: string; detail?: string}
    | {kind: "pitch"; pitch: number | null; level: number; length: number};
  type Event = Readonly<Signal & {time: number}>;
  interface Metadata {
    revision: string;
    range: string;
    input: Input;
    speed: number;
    origin: number;
  }

  // 事件只含标量。历史可序列化，永远不引用 AudioBuffer、设备或 DOM。
  export class Journal {
    private events: Event[] = [];
    private listeners = new Set<(event: Event) => void>();
    constructor(private readonly meta: Metadata) {}

    subscribe(listener: (event: Event) => void) {
      this.listeners.add(listener);
      return () => this.listeners.delete(listener);
    }

    emit(time: number, data: Signal) {
      const event = Object.freeze({...data, time});
      this.events.push(event);
      for (const listener of this.listeners) listener(event);
    }

    snapshot() {
      // 采集可能按块迟到。只在结束时排序，同一时刻保留事件写入顺序。
      return Object.freeze({...this.meta, version: 1,
        events: Object.freeze(this.events.slice().sort((a,b) => a.time-b.time))});
    }
  }

  // 拖动回放时从任意时刻开始消费事件，半开区间避免相邻帧重复触发。
  export function lowerBound<T>(rows: readonly T[], time: number, stamp: (row: T) => number) {
    let lo = 0, hi = rows.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (stamp(rows[mid]) < time) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  export function between(events: readonly Event[], start: number, end: number) {
    return events.slice(lowerBound(events,start,e => e.time), lowerBound(events,end,e => e.time));
  }

  // 仅保留当前页面最近几次，不改变正式录音和临时麦克风音频的生命周期。
  export class History {
    private entries: ReturnType<Journal["snapshot"]>[] = [];
    add(journal: Journal) {
      const entry = journal.snapshot();
      this.entries.unshift(entry);
      this.entries.length = Math.min(12, this.entries.length);
      return entry;
    }
    list(range: string, input: Input) {
      return this.entries.filter(item => item.range === range && item.input === input);
    }
    clear() { this.entries.length = 0; }
  }

  interface RecordInfo {
    revision: string; first: number; last: number; input: Input; percent: number;
    offset: number; rules: number; points: number; complete: boolean;
  }

  /** 切换范围、速度、判定八度或谱面版本后不沿用别组的最高分。 */
  export function bestOf(rows: RecordInfo[], key: Omit<RecordInfo,"points"|"complete">) {
    return rows.filter(r => r.complete && r.input === key.input && r.percent === key.percent &&
      r.revision === key.revision && r.first === key.first && r.last === key.last &&
      r.offset === key.offset && r.rules === key.rules)
      .reduce<RecordInfo | undefined>((best,r) => !best || r.points > best.points ? r : best, undefined);
  }

  /** 长按按音头与收音的实际权重比较，多按罚分只计入整段总分。 */
  export function keyboardScores(notes: {hold: boolean}[], events: readonly Event[],
                                 values: Record<string,number>, head: number, tail: number) {
    const scores=notes.map(()=>0);
    for (const event of events) {
      if (event.kind!=="head" && event.kind!=="tail") continue;
      const i=event.index;
      if (!notes[i]) continue;
      const weight = event.kind==="tail" ? tail : notes[i].hold ? head : head+tail;
      scores[i] += weight*(values[event.grade] ?? 0);
    }
    return scores;
  }

  type Frame = {time: number; pitch: number | null; length: number};
  type Note = {start: number; end: number; written_pitch: number};

  /** 只读取当前时刻之前的采集数据。累计有效音长，短暂换气期间保留已有进度。 */
  export function feedback(frames: Frame[], note: Note, time: number, offset: number, speed: number) {
    let voiced = 0, first = Infinity, sum = 0, weight = 0;
    const target = note.written_pitch + offset;
    for (let i = lowerBound(frames,note.start,f=>f.time); i<frames.length; i++) {
      const f = frames[i];
      if (f.time > time || f.time >= note.end) break;
      if (f.pitch == null) continue;
      const error = f.pitch - target;
      if (Math.abs(error) <= .65) {
        first = Math.min(first, f.time);
        voiced += Math.min(f.length, time-f.time, note.end-f.time);
      }
      if (time-f.time <= .09*speed) {
        const w = Math.exp((f.time-time)/(.035*speed));
        sum += error*w;
        weight += w;
      }
    }
    const cents = weight ? Math.round(sum*100/weight) : null;
    return {cents, hit: cents !== null && Math.abs(cents)<=65,
      flash: Math.max(0,1-(time-first)/(.28*speed)),
      charge: Math.min(1, voiced/Math.max(.001,(note.end-note.start)*.7))};
  }

  export function lane(width: number, time: number, beat: number) {
    const line = width * .24;
    const scale = width / Math.max(3.5, Math.min(7,beat*8));
    const x = (stamp: number) => line + (stamp-time)*scale;
    return {line, scale, x, left: time-(line+10)/scale, right: time+(width-line)/scale};
  }
}
