// 校时页的纯数值/音名规则（四位小数舍入、标准拍长选择、音名）。
// 唯一源文件：`npm run build` 生成 src/web/static/score-format.js（普通脚本，全局 ScoreFormat）。
namespace ScoreFormat {
  export const PITCH_NAMES = ['C', 'C♯', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'G♯', 'A', 'B♭', 'B'];
  // 拖动音符时长度只取这些标准时值（单位：拍），与 MIDI 导出的时值表一致。
  export const DURATIONS = [0.125, 0.25, 0.375, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8];
  // 起止时间各保留四位小数。相邻拍点最多相差一个存储单位，吸附后仍贴住真实边界。
  export const TIME_ROUNDING = .0001 + 1e-9;

  export function round(t: number): number {
    return Math.round(t * 10000) / 10000;
  }

  export function pitchName(pitch: number): string {
    return PITCH_NAMES[pitch % 12] + (Math.floor(pitch / 12) - 1);
  }

  /** 显示用的拍长：接近标准时值时取标准值，否则按 60/bpm 折算成拍。 */
  export function beatLength(length: number, bpm: number): number {
    const beat = 60 / bpm;
    return DURATIONS.find(value => Math.abs(value * beat - length) <= TIME_ROUNDING) ?? round(length / beat);
  }

  /** 舍入后的收音时间；超过边界不到一个存储单位时贴住边界。 */
  export function roundedEnd(time: number, limit: number): number {
    const end = round(time);
    return end - limit <= TIME_ROUNDING ? Math.min(end, limit) : end;
  }

  export interface Grid {
    bpm: number;
    phase: number;
  }

  /** 时间吸附到当前拍格（div = 每拍格数，0 = 不吸附），结果保留四位小数。 */
  export function snapTime(time: number, grid: Grid, div: number): number {
    const step = 60 / grid.bpm / div;
    return round(div ? grid.phase + Math.round((time - grid.phase) / step) * step : time);
  }

  /** [lo, hi] 内离 time 最近的拍点（限制在区间内）；没有可用拍点时抛错。 */
  export function nearestGridInside(time: number, lo: number, hi: number, grid: Grid, div: number): number {
    const clampTo = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
    if (!div) return round(clampTo(time, lo, hi));
    const step = 60 / grid.bpm / div;
    const nearest = clampTo(Math.round((time - grid.phase) / step),
                            Math.ceil((lo - grid.phase) / step), Math.floor((hi - grid.phase) / step));
    const snapped = round(grid.phase + nearest * step);
    if (snapped < lo - .00005 || snapped > hi + .00005) throw Error('此处没有可用拍点，请选更细的拍格。');
    return snapped;
  }

  /** 拖动时的位置吸附（不取整）；div=0 时原样返回。 */
  export function dragTime(time: number, grid: Grid, div: number): number {
    if (!div) return time;
    const step = 60 / grid.bpm / div;
    return grid.phase + Math.round((time - grid.phase) / step) * step;
  }

  /** 拖动时的长度吸附：在标准时值里选离 wanted 最近、且不超过 space 的一个。 */
  export function fitLength(seconds: number, space: number, bpm: number): number {
    const beat = 60 / bpm;
    const wanted = seconds / beat;
    const fits = DURATIONS.filter(value => value * beat <= space + TIME_ROUNDING);
    if (!fits.length) return space;
    const value = fits.reduce((best, v) => Math.abs(v - wanted) < Math.abs(best - wanted) ? v : best);
    return Math.min(space, value * beat);
  }

  export const DEGREE_SEMITONES = [0, 2, 4, 5, 7, 9, 11];

  /** 同一音高的简谱写法：自然音优先，其次升号、降号；八度用 ()/[] 包裹。 */
  export function noteSpellings(pitch: number): string[] {
    const labels: string[] = [];
    for (const [sign, shift] of [['', 0], ['#', 1], ['b', -1]] as [string, number][]) {
      for (const [degree, semitones] of DEGREE_SEMITONES.entries()) {
        const octave = (pitch - 60 - semitones - shift) / 12;
        if (!Number.isInteger(octave)) continue;
        const label = sign + (degree + 1);
        const brackets = octave < 0 ? '()' : '[]';
        const level = Math.abs(octave);
        labels.push(brackets[0].repeat(level) + label + brackets[1].repeat(level));
      }
    }
    return labels;
  }

  /** 去掉八度括号，把 ♯♭ 归一成 #b（比较显示写法用）。 */
  export function spellingText(label: string): string {
    return String(label).replace(/[()（）\[\]【】]/g, '').replace(/♯/g, '#').replace(/♭/g, 'b');
  }

  /** 从音符的谱面写法与音高推出带八度点的显示文字（旧谱的分组写法也能给出八度点）。 */
  export function noteLabel(note: {pitch: number; label: string}): string {
    const raw = spellingText(note.label);
    const match = raw.match(/^([#b]?)([1-7])$/);
    const shift = match?.[1] === '#' ? 1 : match?.[1] === 'b' ? -1 : 0;
    let octave = match ? (note.pitch - 60 - DEGREE_SEMITONES[Number(match[2]) - 1] - shift) / 12 : NaN;
    if (!Number.isInteger(octave)) {
      const label = String(note.label);
      octave = (label.match(/[\[【]/g)?.length ?? 0) - (label.match(/[(（]/g)?.length ?? 0);
    }
    const text = raw.replace(/#/g, '♯').replace(/b/g, '♭');
    return text + '\u0307'.repeat(Math.max(0, octave)) + '\u0323'.repeat(Math.max(0, -octave));
  }

  export function midiPitch(note: {pitch: number; backing_pitch?: number}): number {
    return note.backing_pitch ?? note.pitch;
  }

  /** 移调时谱面音高与 MIDI 音高的共同允许区间（都限制在 0..127）。 */
  export function transposeLimits(note: {pitch: number; backing_pitch?: number}): [number, number] {
    const midi = midiPitch(note);
    return [-Math.min(note.pitch, midi), 127 - Math.max(note.pitch, midi)];
  }

  /** 无结构变化时的逐音提交列表：与基线起止不同的音（序号从 1 起）。 */
  export function changedTimes(notes: {start: number; end: number}[],
                               baselineTimes: number[][]): {note: number; start: number; end: number}[] {
    return notes.flatMap((n, i) => {
      const [start, end] = baselineTimes[i];
      return start !== n.start || end !== n.end ? [{note: i + 1, start: n.start, end: n.end}] : [];
    });
  }
}
