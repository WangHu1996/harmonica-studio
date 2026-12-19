"use strict";
// 校时页的纯数值/音名规则（四位小数舍入、标准拍长选择、音名）。
// 唯一源文件：`npm run build` 生成 src/web/static/score-format.js（普通脚本，全局 ScoreFormat）。
var ScoreFormat;
(function (ScoreFormat) {
    ScoreFormat.PITCH_NAMES = ['C', 'C♯', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'G♯', 'A', 'B♭', 'B'];
    // 拖动音符时长度只取这些标准时值（单位：拍），与 MIDI 导出的时值表一致。
    ScoreFormat.DURATIONS = [0.125, 0.25, 0.375, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8];
    // 起止时间各保留四位小数。相邻拍点最多相差一个存储单位，吸附后仍贴住真实边界。
    ScoreFormat.TIME_ROUNDING = .0001 + 1e-9;
    function round(t) {
        return Math.round(t * 10000) / 10000;
    }
    ScoreFormat.round = round;
    function pitchName(pitch) {
        return ScoreFormat.PITCH_NAMES[pitch % 12] + (Math.floor(pitch / 12) - 1);
    }
    ScoreFormat.pitchName = pitchName;
    /** 显示用的拍长：接近标准时值时取标准值，否则按 60/bpm 折算成拍。 */
    function beatLength(length, bpm) {
        const beat = 60 / bpm;
        return ScoreFormat.DURATIONS.find(value => Math.abs(value * beat - length) <= ScoreFormat.TIME_ROUNDING) ?? round(length / beat);
    }
    ScoreFormat.beatLength = beatLength;
    /** 舍入后的收音时间；超过边界不到一个存储单位时贴住边界。 */
    function roundedEnd(time, limit) {
        const end = round(time);
        return end - limit <= ScoreFormat.TIME_ROUNDING ? Math.min(end, limit) : end;
    }
    ScoreFormat.roundedEnd = roundedEnd;
    /** 时间吸附到当前拍格（div = 每拍格数，0 = 不吸附），结果保留四位小数。 */
    function snapTime(time, grid, div) {
        const step = 60 / grid.bpm / div;
        return round(div ? grid.phase + Math.round((time - grid.phase) / step) * step : time);
    }
    ScoreFormat.snapTime = snapTime;
    /** [lo, hi] 内离 time 最近的拍点（限制在区间内）；没有可用拍点时抛错。 */
    function nearestGridInside(time, lo, hi, grid, div) {
        const clampTo = (value, low, high) => Math.min(high, Math.max(low, value));
        if (!div)
            return round(clampTo(time, lo, hi));
        const step = 60 / grid.bpm / div;
        const nearest = clampTo(Math.round((time - grid.phase) / step), Math.ceil((lo - grid.phase) / step), Math.floor((hi - grid.phase) / step));
        const snapped = round(grid.phase + nearest * step);
        if (snapped < lo - .00005 || snapped > hi + .00005)
            throw Error('此处没有可用拍点，请选更细的拍格。');
        return snapped;
    }
    ScoreFormat.nearestGridInside = nearestGridInside;
    /** 拖动时的位置吸附（不取整）；div=0 时原样返回。 */
    function dragTime(time, grid, div) {
        if (!div)
            return time;
        const step = 60 / grid.bpm / div;
        return grid.phase + Math.round((time - grid.phase) / step) * step;
    }
    ScoreFormat.dragTime = dragTime;
    /** 拖动时的长度吸附：在标准时值里选离 wanted 最近、且不超过 space 的一个。 */
    function fitLength(seconds, space, bpm) {
        const beat = 60 / bpm;
        const wanted = seconds / beat;
        const fits = ScoreFormat.DURATIONS.filter(value => value * beat <= space + ScoreFormat.TIME_ROUNDING);
        if (!fits.length)
            return space;
        const value = fits.reduce((best, v) => Math.abs(v - wanted) < Math.abs(best - wanted) ? v : best);
        return Math.min(space, value * beat);
    }
    ScoreFormat.fitLength = fitLength;
    ScoreFormat.DEGREE_SEMITONES = [0, 2, 4, 5, 7, 9, 11];
    /** 同一音高的简谱写法：自然音优先，其次升号、降号；八度用 ()/[] 包裹。 */
    function noteSpellings(pitch) {
        const labels = [];
        for (const [sign, shift] of [['', 0], ['#', 1], ['b', -1]]) {
            for (const [degree, semitones] of ScoreFormat.DEGREE_SEMITONES.entries()) {
                const octave = (pitch - 60 - semitones - shift) / 12;
                if (!Number.isInteger(octave))
                    continue;
                const label = sign + (degree + 1);
                const brackets = octave < 0 ? '()' : '[]';
                const level = Math.abs(octave);
                labels.push(brackets[0].repeat(level) + label + brackets[1].repeat(level));
            }
        }
        return labels;
    }
    ScoreFormat.noteSpellings = noteSpellings;
    /** 去掉八度括号，把 ♯♭ 归一成 #b（比较显示写法用）。 */
    function spellingText(label) {
        return String(label).replace(/[()（）\[\]【】]/g, '').replace(/♯/g, '#').replace(/♭/g, 'b');
    }
    ScoreFormat.spellingText = spellingText;
    /** 从音符的谱面写法与音高推出带八度点的显示文字（旧谱的分组写法也能给出八度点）。 */
    function noteLabel(note) {
        const raw = spellingText(note.label);
        const match = raw.match(/^([#b]?)([1-7])$/);
        const shift = match?.[1] === '#' ? 1 : match?.[1] === 'b' ? -1 : 0;
        let octave = match ? (note.pitch - 60 - ScoreFormat.DEGREE_SEMITONES[Number(match[2]) - 1] - shift) / 12 : NaN;
        if (!Number.isInteger(octave)) {
            const label = String(note.label);
            octave = (label.match(/[\[【]/g)?.length ?? 0) - (label.match(/[(（]/g)?.length ?? 0);
        }
        const text = raw.replace(/#/g, '♯').replace(/b/g, '♭');
        return text + '\u0307'.repeat(Math.max(0, octave)) + '\u0323'.repeat(Math.max(0, -octave));
    }
    ScoreFormat.noteLabel = noteLabel;
    function midiPitch(note) {
        return note.backing_pitch ?? note.pitch;
    }
    ScoreFormat.midiPitch = midiPitch;
    /** 移调时谱面音高与 MIDI 音高的共同允许区间（都限制在 0..127）。 */
    function transposeLimits(note) {
        const midi = midiPitch(note);
        return [-Math.min(note.pitch, midi), 127 - Math.max(note.pitch, midi)];
    }
    ScoreFormat.transposeLimits = transposeLimits;
    /** 无结构变化时的逐音提交列表：与基线起止不同的音（序号从 1 起）。 */
    function changedTimes(notes, baselineTimes) {
        return notes.flatMap((n, i) => {
            const [start, end] = baselineTimes[i];
            return start !== n.start || end !== n.end ? [{ note: i + 1, start: n.start, end: n.end }] : [];
        });
    }
    ScoreFormat.changedTimes = changedTimes;
})(ScoreFormat || (ScoreFormat = {}));
