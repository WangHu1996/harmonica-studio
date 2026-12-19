"use strict";
// 练习评分的纯规则：时间窗、得分、等级、键位映射。
// 唯一源文件：`npm run build` 生成 src/web/static/practice-rules.js（全局 PracticeRules）。
var PracticeRules;
(function (PracticeRules) {
    PracticeRules.keyLetters = 'DFGHJK';
    PracticeRules.keyColors = ['#ff929f', '#ffba75', '#ffe27d', '#6fdcba', '#7ccfff', '#c3a6ff'];
    PracticeRules.timingGrades = ['Perfect', 'Good', 'Normal'];
    PracticeRules.headWindows = [35, 80, 150];
    PracticeRules.tailWindows = [90, 150, 220];
    PracticeRules.headWeight = 80, PracticeRules.tailWeight = 20, PracticeRules.extraPenalty = 5;
    PracticeRules.maximumScore = 1000000;
    PracticeRules.judgementValues = { Perfect: 1, Good: .75, Normal: .5, Miss: 0 };
    PracticeRules.judgementColors = { Perfect: '#ffe287', Good: '#9deacf', Normal: '#bfceff', Miss: '#ff9da6' };
    PracticeRules.ranks = [[.98, 'SSS'], [.95, 'SS'], [.9, 'S'], [.8, 'A'], [.7, 'B'], [.6, 'C'], [0, 'D']];
    /** 误差绝对值落在哪个时间窗内（ms）；超出最后一个窗口判 Miss。 */
    function timingGrade(delta, windows) {
        const index = windows.findIndex(limit => Math.abs(delta) <= limit);
        return PracticeRules.timingGrades[index] ?? 'Miss';
    }
    PracticeRules.timingGrade = timingGrade;
    function timingDetail(delta) {
        const ms = Math.round(Math.abs(delta));
        return ms ? `${delta < 0 ? '早' : '晚'} ${ms} ms` : '对拍';
    }
    PracticeRules.timingDetail = timingDetail;
    /** 百分制练习得分：剩 1,000,000 满分制；多按扣 extraPenalty 分（每音满分）。 */
    function scoreTotal(grading) {
        if (!grading)
            return 0;
        const points = grading.points - PracticeRules.extraPenalty * grading.extra;
        return Math.round(PracticeRules.maximumScore * Math.max(0, points) / ((PracticeRules.headWeight + PracticeRules.tailWeight) * grading.heads.length));
    }
    PracticeRules.scoreTotal = scoreTotal;
    function duration(notes) {
        return notes.reduce((end, note) => Math.max(end, note.end), 0);
    }
    PracticeRules.duration = duration;
    /** 按满分比例取等级（0–1）。 */
    function rankFor(fraction) {
        const found = PracticeRules.ranks.find(([minimum]) => fraction >= minimum);
        return found ? found[1] : 'D';
    }
    PracticeRules.rankFor = rankFor;
    /** KeyboardEvent.code → 1..6（D F G H J K），其他键返回 0。 */
    function keyboardKey(code) {
        return code.startsWith('Key') && code.length === 4 ? PracticeRules.keyLetters.indexOf(code[3]) + 1 : 0;
    }
    PracticeRules.keyboardKey = keyboardKey;
    /** 把 index 音的起音判定写入 grading（分数/连击/计数）；不含 DOM 反馈。 */
    function applyHead(grading, notes, index, grade) {
        grading.heads[index] = grade;
        grading.counts[grade]++;
        grading.combo = grade === 'Miss' ? 0 : grading.combo + 1;
        grading.maxCombo = Math.max(grading.combo, grading.maxCombo);
        const weight = notes[index].hold ? PracticeRules.headWeight : PracticeRules.headWeight + PracticeRules.tailWeight;
        grading.points += weight * (PracticeRules.judgementValues[grade] ?? 0);
    }
    PracticeRules.applyHead = applyHead;
    /** 收音判定只加 tailWeight 的分数（不改变连击）。 */
    function applyTail(grading, grade) {
        grading.points += PracticeRules.tailWeight * (PracticeRules.judgementValues[grade] ?? 0);
    }
    PracticeRules.applyTail = applyTail;
    /** 推进超时未按的起音：返回应判 Miss 的音序号并把 nextMiss 向前推。 */
    function overdueHeads(grading, notes, time, speed, windows = PracticeRules.headWindows) {
        const missed = [];
        while (grading.nextMiss < notes.length) {
            const index = grading.nextMiss;
            if ((time - notes[index].start) * 1000 / speed <= windows[windows.length - 1])
                break;
            grading.nextMiss++;
            if (!grading.heads[index])
                missed.push(index);
        }
        return missed;
    }
    PracticeRules.overdueHeads = overdueHeads;
    /** 这次按键是否落在可判定时间范围（不早于最后一个起音窗、不晚于截止）。 */
    function pressAllowed(time, speed, deadline) {
        return !(time * 1000 / speed < -PracticeRules.headWindows[PracticeRules.headWindows.length - 1] || time >= deadline);
    }
    PracticeRules.pressAllowed = pressAllowed;
    /**
     * press 的纯判定：扫描 chart.notes 里同键的音，先在未判定的音里找误差最小的命中（≤ 最后时间窗），
     * 同时记录同键里最近的音（未命中时用它发声）。不修改 grading、不触发任何反馈。
     */
    function pressDecision(notes, grading, key, time, speed) {
        let hit = -1, best = Infinity, sameKey = -1, nearest = Infinity;
        const window = PracticeRules.headWindows[PracticeRules.headWindows.length - 1];
        notes.forEach((note, index) => {
            if (note.key !== key)
                return;
            const error = Math.abs((time - note.start) * 1000 / speed);
            if (error < nearest) {
                sameKey = index;
                nearest = error;
            }
            if (!grading.heads[index] && error <= window && error < best) {
                hit = index;
                best = error;
            }
        });
        if (hit >= 0) {
            const delta = (time - notes[hit].start) * 1000 / speed;
            return { hit, sameKey, grade: timingGrade(delta, PracticeRules.headWindows), detail: timingDetail(delta), target: hit };
        }
        return { hit: -1, sameKey, grade: null, detail: null, target: sameKey >= 0 ? sameKey : 0 };
    }
    PracticeRules.pressDecision = pressDecision;
    /** release 的纯判定：长按音已松开时相对目标收音时刻的误差 → 收音等级/说明。 */
    function tailDecision(played, notes, speed) {
        const delta = (played.end - notes[played.hit].end) * 1000 / speed;
        return { grade: timingGrade(delta, PracticeRules.tailWindows), detail: timingDetail(delta) };
    }
    PracticeRules.tailDecision = tailDecision;
})(PracticeRules || (PracticeRules = {}));
