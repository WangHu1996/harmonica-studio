// 练习评分的纯规则：时间窗、得分、等级、键位映射。
// 唯一源文件：`npm run build` 生成 src/web/static/practice-rules.js（全局 PracticeRules）。
namespace PracticeRules {
  export const keyLetters = 'DFGHJK';
  export const keyColors = ['#ff929f', '#ffba75', '#ffe27d', '#6fdcba', '#7ccfff', '#c3a6ff'];
  export const timingGrades = ['Perfect', 'Good', 'Normal'];
  export const headWindows = [35, 80, 150];
  export const tailWindows = [90, 150, 220];
  export const headWeight = 80, tailWeight = 20, extraPenalty = 5;
  export const maximumScore = 1_000_000;
  export const judgementValues: Record<string, number> = {Perfect: 1, Good: .75, Normal: .5, Miss: 0};
  export const judgementColors: Record<string, string> =
    {Perfect: '#ffe287', Good: '#9deacf', Normal: '#bfceff', Miss: '#ff9da6'};
  export const ranks: [number, string][] =
    [[.98, 'SSS'], [.95, 'SS'], [.9, 'S'], [.8, 'A'], [.7, 'B'], [.6, 'C'], [0, 'D']];

  /** 误差绝对值落在哪个时间窗内（ms）；超出最后一个窗口判 Miss。 */
  export function timingGrade(delta: number, windows: number[]): string {
    const index = windows.findIndex(limit => Math.abs(delta) <= limit);
    return timingGrades[index] ?? 'Miss';
  }

  export function timingDetail(delta: number): string {
    const ms = Math.round(Math.abs(delta));
    return ms ? `${delta < 0 ? '早' : '晚'} ${ms} ms` : '对拍';
  }

  export interface Grading {
    points: number;
    extra: number;
    heads: string[];
  }

  /** 百分制练习得分：剩 1,000,000 满分制；多按扣 extraPenalty 分（每音满分）。 */
  export function scoreTotal(grading?: Grading | null): number {
    if (!grading) return 0;
    const points = grading.points - extraPenalty * grading.extra;
    return Math.round(maximumScore * Math.max(0, points) / ((headWeight + tailWeight) * grading.heads.length));
  }

  export function duration(notes: {end: number}[]): number {
    return notes.reduce((end, note) => Math.max(end, note.end), 0);
  }

  /** 按满分比例取等级（0–1）。 */
  export function rankFor(fraction: number): string {
    const found = ranks.find(([minimum]) => fraction >= minimum);
    return found ? found[1] : 'D';
  }

  /** KeyboardEvent.code → 1..6（D F G H J K），其他键返回 0。 */
  export function keyboardKey(code: string): number {
    return code.startsWith('Key') && code.length === 4 ? keyLetters.indexOf(code[3]) + 1 : 0;
  }

  export interface GradingState {
    points: number;
    extra: number;
    heads: string[];
    counts: Record<string, number>;
    combo: number;
    maxCombo: number;
    nextMiss: number;
  }

  export interface NoteLike {
    start: number;
    end: number;
    hold?: boolean;
  }

  /** 把 index 音的起音判定写入 grading（分数/连击/计数）；不含 DOM 反馈。 */
  export function applyHead(grading: GradingState, notes: NoteLike[], index: number, grade: string): void {
    grading.heads[index] = grade;
    grading.counts[grade]++;
    grading.combo = grade === 'Miss' ? 0 : grading.combo + 1;
    grading.maxCombo = Math.max(grading.combo, grading.maxCombo);
    const weight = notes[index].hold ? headWeight : headWeight + tailWeight;
    grading.points += weight * (judgementValues[grade] ?? 0);
  }

  /** 收音判定只加 tailWeight 的分数（不改变连击）。 */
  export function applyTail(grading: GradingState, grade: string): void {
    grading.points += tailWeight * (judgementValues[grade] ?? 0);
  }

  /** 推进超时未按的起音：返回应判 Miss 的音序号并把 nextMiss 向前推。 */
  export function overdueHeads(grading: GradingState, notes: NoteLike[], time: number,
                               speed: number, windows: number[] = headWindows): number[] {
    const missed: number[] = [];
    while (grading.nextMiss < notes.length) {
      const index = grading.nextMiss;
      if ((time - notes[index].start) * 1000 / speed <= windows[windows.length - 1]) break;
      grading.nextMiss++;
      if (!grading.heads[index]) missed.push(index);
    }
    return missed;
  }

  export interface PlayNote extends NoteLike {
    key?: number;
    pitch?: number;
    label?: string;
    written_pitch?: number;
  }

  export interface PressDecision {
    hit: number;          // 命中的音序号；-1 表示多按
    sameKey: number;      // 同键里最近的音序号（给发声目标用）；无同键音为 -1
    grade: string | null; // 命中时的起音等级；多按为 null
    detail: string | null;
    target: number;       // 发声目标音序号：命中 → 命中音；否则最近同键音；再否则 0
  }

  /** 这次按键是否落在可判定时间范围（不早于最后一个起音窗、不晚于截止）。 */
  export function pressAllowed(time: number, speed: number, deadline: number): boolean {
    return !(time * 1000 / speed < -headWindows[headWindows.length - 1] || time >= deadline);
  }

  /**
   * press 的纯判定：扫描 chart.notes 里同键的音，先在未判定的音里找误差最小的命中（≤ 最后时间窗），
   * 同时记录同键里最近的音（未命中时用它发声）。不修改 grading、不触发任何反馈。
   */
  export function pressDecision(notes: PlayNote[], grading: GradingState, key: number,
                                time: number, speed: number): PressDecision {
    let hit = -1, best = Infinity, sameKey = -1, nearest = Infinity;
    const window = headWindows[headWindows.length - 1];
    notes.forEach((note, index) => {
      if (note.key !== key) return;
      const error = Math.abs((time - note.start) * 1000 / speed);
      if (error < nearest) { sameKey = index; nearest = error; }
      if (!grading.heads[index] && error <= window && error < best) { hit = index; best = error; }
    });
    if (hit >= 0) {
      const delta = (time - notes[hit].start) * 1000 / speed;
      return {hit, sameKey, grade: timingGrade(delta, headWindows), detail: timingDetail(delta), target: hit};
    }
    return {hit: -1, sameKey, grade: null, detail: null, target: sameKey >= 0 ? sameKey : 0};
  }

  /** release 的纯判定：长按音已松开时相对目标收音时刻的误差 → 收音等级/说明。 */
  export function tailDecision(played: {hit: number; end: number; hold?: boolean},
                               notes: PlayNote[], speed: number): {grade: string; detail: string} {
    const delta = (played.end - notes[played.hit].end) * 1000 / speed;
    return {grade: timingGrade(delta, tailWindows), detail: timingDetail(delta)};
  }
}
