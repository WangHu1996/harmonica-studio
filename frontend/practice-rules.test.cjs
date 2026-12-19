// 练习评分纯规则（vm 加载随页面发布的 practice-rules.js，不需要 DOM）。
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync(require.resolve("../src/web/static/practice-rules.js"), "utf8");
const rules = vm.compileFunction(script + "\nreturn PracticeRules;", ["window"])({});

test("timingGrade 按时间窗分级，超出判 Miss", () => {
  for (const [delta, grade] of [[0, "Perfect"], [35, "Perfect"], [-35, "Perfect"],
    [36, "Good"], [80, "Good"], [-81, "Normal"], [150, "Normal"], [151, "Miss"], [-999, "Miss"]]) {
    assert.equal(rules.timingGrade(delta, rules.headWindows), grade, "head " + delta);
  }
  assert.equal(rules.timingGrade(90, rules.tailWindows), "Perfect");
  assert.equal(rules.timingGrade(91, rules.tailWindows), "Good");
  assert.equal(rules.timingGrade(220, rules.tailWindows), "Normal");
  assert.equal(rules.timingGrade(221, rules.tailWindows), "Miss");
});

test("timingDetail 显示早/晚毫秒或对拍", () => {
  assert.equal(rules.timingDetail(0), "对拍");
  assert.equal(rules.timingDetail(.4), "对拍");
  assert.equal(rules.timingDetail(42.4), "晚 42 ms");
  assert.equal(rules.timingDetail(-42.4), "早 42 ms");
});

test("scoreTotal: 满分 1,000,000，多按按每音满分扣百分比", () => {
  assert.equal(rules.scoreTotal(null), 0);
  assert.equal(rules.scoreTotal(undefined), 0);
  assert.equal(rules.scoreTotal({points: 200, extra: 0, heads: ["Perfect", "Perfect"]}), 1_000_000);
  assert.equal(rules.scoreTotal({points: 175, extra: 1, heads: ["Perfect", "Good"]}), 850_000);
  assert.equal(rules.scoreTotal({points: 0, extra: 1, heads: ["Miss"]}), 0);
});

test("duration 取最晚收音时间", () => {
  assert.equal(rules.duration([]), 0);
  assert.equal(rules.duration([{end: .5}, {end: 1.25}, {end: .2}]), 1.25);
});

test("rankFor 以满分比例取等级", () => {
  assert.equal(rules.rankFor(1), "SSS");
  assert.equal(rules.rankFor(.98), "SSS");
  assert.equal(rules.rankFor(.97), "SS");
  assert.equal(rules.rankFor(.9), "S");
  assert.equal(rules.rankFor(.85), "A");
  assert.equal(rules.rankFor(.65), "C");
  assert.equal(rules.rankFor(.5), "D");
  assert.equal(rules.rankFor(0), "D");
});

test("keyboardKey: D F G H J K → 1..6，其他键 0", () => {
  ["KeyD", "KeyF", "KeyG", "KeyH", "KeyJ", "KeyK"].forEach((code, i) =>
    assert.equal(rules.keyboardKey(code), i + 1));
  for (const code of ["KeyL", "KeyA", "Digit1", "Enter", "Space", ""]) {
    assert.equal(rules.keyboardKey(code), 0, code);
  }
});

test("judgement 权重表与常量保持一致", () => {
  assert.deepEqual(rules.judgementValues, {Perfect: 1, Good: .75, Normal: .5, Miss: 0});
  assert.equal(rules.headWeight + rules.tailWeight, 100);
  assert.equal(rules.keyColors.length, rules.keyLetters.length);
  assert.equal(rules.headWindows.length, rules.timingGrades.length);
  assert.equal(rules.rankFor(1), rules.ranks[0][1]);
});

function grading() {
  return {points: 0, extra: 0, heads: [], counts: {Perfect: 0, Good: 0, Normal: 0, Miss: 0},
    combo: 0, maxCombo: 0, nextMiss: 0};
}

test("applyHead 写入起音判定、连击与得分（长按音权重不同）", () => {
  const g = grading();
  const notes = [{start: 0, end: .5, hold: false}, {start: 1, end: 2, hold: true}];
  rules.applyHead(g, notes, 0, "Perfect");      // 非长按：weight=100 → +100
  assert.equal(g.points, 100);
  assert.equal(g.combo, 1);
  assert.equal(g.maxCombo, 1);
  assert.equal(g.counts.Perfect, 1);
  assert.equal(g.heads[0], "Perfect");
  rules.applyHead(g, notes, 1, "Good");         // 长按：weight=80 → +60
  assert.equal(g.points, 160);
  assert.equal(g.combo, 2);
  assert.equal(g.maxCombo, 2);
  rules.applyHead(g, notes, 1, "Miss");         // 连击清零，分数不变
  assert.equal(g.points, 160);
  assert.equal(g.combo, 0);
  assert.equal(g.maxCombo, 2);
  rules.applyHead(g, notes, 0, "Normal");       // +50
  assert.equal(g.points, 210);
  assert.equal(g.combo, 1);
});

test("applyTail 只加收音分（tailWeight），不改变连击", () => {
  const g = grading();
  g.points = 100;
  g.combo = 3;
  rules.applyTail(g, "Good");                   // +20 * .75 = 15
  assert.equal(g.points, 115);
  assert.equal(g.combo, 3);
  rules.applyTail(g, "Miss");
  assert.equal(g.points, 115);
});

test("overdueHeads 推进 nextMiss，跳过已经判定过的音", () => {
  const notes = [{start: 0, end: .5}, {start: 1.5, end: 2}, {start: 3, end: 4}];
  const g = grading();
  assert.deepEqual(rules.overdueHeads(g, notes, .15, 1), []);   // 150ms 边界内：不判 Miss
  assert.equal(g.nextMiss, 0);
  assert.deepEqual(rules.overdueHeads(g, notes, 1, 1), [0]);
  assert.equal(g.nextMiss, 1);
  g.heads[1] = "Perfect";                                       // 已经按过的音不再返回
  assert.deepEqual(rules.overdueHeads(g, notes, 2.5, 1), []);
  assert.equal(g.nextMiss, 2);
  assert.deepEqual(rules.overdueHeads(g, notes, 3.16, 1), [2]);
  assert.equal(g.nextMiss, 3);
  assert.deepEqual(rules.overdueHeads(g, notes, 100, 1), []);
});

// ---- press / release 判定核心 ----
const playNotes = [
  {key: 1, start: 1, end: 1.5, hold: false, pitch: 60, label: "1"},
  {key: 1, start: 2, end: 3, hold: true, pitch: 62, label: "2"},
  {key: 2, start: 2.005, end: 2.5, hold: false, pitch: 64, label: "3"}
];
function playGrading(heads) {
  return {points: 0, extra: 0, heads, counts: {Perfect: 0, Good: 0, Normal: 0, Miss: 0},
    combo: 0, maxCombo: 0, nextMiss: 0};
}

test("pressAllowed：提前窗与 deadline 边界", () => {
  assert.equal(rules.pressAllowed(-.15, 1, 10), true);
  assert.equal(rules.pressAllowed(-.1501, 1, 10), false);
  assert.equal(rules.pressAllowed(9.999, 1, 10), true);
  assert.equal(rules.pressAllowed(10, 1, 10), false);
  assert.equal(rules.pressAllowed(-.29, 2, 10), true);    // speed 2：提前窗按 speed 缩放
  assert.equal(rules.pressAllowed(-.31, 2, 10), false);
});

test("pressDecision：命中误差最小的未判定同键音，给出等级与说明", () => {
  const g = playGrading([null, null, null]);
  let d = rules.pressDecision(playNotes, g, 1, 1.02, 1);
  assert.deepEqual(d, {hit: 0, sameKey: 0, grade: "Perfect", detail: "晚 20 ms", target: 0});
  d = rules.pressDecision(playNotes, g, 1, .9, 1);
  assert.equal(d.hit, 0);
  assert.equal(d.grade, "Normal");
  assert.equal(d.detail, "早 100 ms");
  d = rules.pressDecision(playNotes, g, 1, 2.1, 1);
  assert.equal(d.hit, 1);
  assert.equal(d.grade, "Normal");
  assert.equal(d.detail, "晚 100 ms");
});

test("pressDecision：窗外出界/已判定 → hit=-1，仍返回最近同键音做发声目标", () => {
  const g = playGrading([null, null, null]);
  let d = rules.pressDecision(playNotes, g, 1, 1.2, 1);
  assert.deepEqual(d, {hit: -1, sameKey: 0, grade: null, detail: null, target: 0});
  d = rules.pressDecision(playNotes, g, 1, 2.3, 1);       // 距音 2 是 300ms，也超出窗口；最近同键音是 1
  assert.deepEqual(d, {hit: -1, sameKey: 1, grade: null, detail: null, target: 1});
  d = rules.pressDecision(playNotes, g, 5, 1.02, 1);      // 没有同键音
  assert.deepEqual(d, {hit: -1, sameKey: -1, grade: null, detail: null, target: 0});
});

test("pressDecision：已判定的音不再命中，下一个未判定音仍可命中", () => {
  const g = playGrading(["Perfect", null, null]);
  let d = rules.pressDecision(playNotes, g, 1, 1.02, 1);
  assert.equal(d.hit, -1);
  assert.equal(d.sameKey, 0);
  assert.equal(d.grade, null);
  d = rules.pressDecision(playNotes, g, 1, 2.02, 1);
  assert.equal(d.hit, 1);
  assert.equal(d.sameKey, 1);
  assert.equal(d.grade, "Perfect");
});

test("pressDecision 的误差按 speed 换算（判定窗口随速度缩放）", () => {
  const g = playGrading([null, null, null]);
  const d = rules.pressDecision(playNotes, g, 1, .86, 2);   // (0.86-1)*1000/2 = -70 → Good
  assert.equal(d.hit, 0);
  assert.equal(d.grade, "Good");
  assert.equal(d.detail, "早 70 ms");
});

test("tailDecision：长按松开相对目标收音时刻给出等级", () => {
  assert.deepEqual(rules.tailDecision({hit: 1, end: 2.98, hold: true}, playNotes, 1),
    {grade: "Perfect", detail: "早 20 ms"});
  assert.deepEqual(rules.tailDecision({hit: 1, end: 3.1, hold: true}, playNotes, 1),
    {grade: "Good", detail: "晚 100 ms"});
  assert.deepEqual(rules.tailDecision({hit: 1, end: 2.1, hold: true}, playNotes, 1),
    {grade: "Miss", detail: "早 900 ms"});
  assert.equal(rules.tailDecision({hit: 1, end: 2.8, hold: true}, playNotes, 2).grade, "Good");
});

