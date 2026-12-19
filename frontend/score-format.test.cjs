// 校时页纯数值规则（与 timeline.test.cjs 相同的 vm 加载方式，不需要 DOM）。
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync(require.resolve("../src/web/static/score-format.js"), "utf8");
const format = vm.compileFunction(script + "\nreturn ScoreFormat;", ["window"])({});

test("round 保留四位小数", () => {
  assert.equal(format.round(.123456), .1235);
  assert.equal(format.round(1), 1);
  assert.ok(Math.abs(format.round(-.00004)) === 0);   // -0 与 0 等价
});

test("pitchName 以 MIDI 60 = C4 为基准", () => {
  assert.equal(format.pitchName(60), "C4");
  assert.equal(format.pitchName(61), "C♯4");
  assert.equal(format.pitchName(69), "A4");
  assert.equal(format.pitchName(70), "B♭4");
  assert.equal(format.pitchName(48), "C3");
});

test("beatLength 优先匹配标准时值，否则折算为拍", () => {
  assert.equal(format.beatLength(.5, 120), 1);        // 120 BPM 一拍 = .5 秒
  assert.equal(format.beatLength(.375, 120), .75);
  assert.equal(format.beatLength(.126, 120), .252);    // 不是标准时值：.126 / .5
  assert.equal(format.beatLength(.123, 120), .246);    // round 到四位小数
});

test("roundedEnd 超过边界不到一个存储单位时贴住边界", () => {
  assert.equal(format.roundedEnd(1.00004, 1), 1);
  assert.equal(format.roundedEnd(1.0002, 1), 1.0002);
  assert.equal(format.roundedEnd(.99994, 1), .9999);
});

test("snapTime 按拍格吸附并保留四位小数", () => {
  const grid = {bpm: 120, phase: .1};
  assert.equal(format.snapTime(.31, grid, 4), .35);   // 步长 .125，(.31-.1)/.125→2
  assert.equal(format.snapTime(.21, grid, 4), .225);   // →1
  assert.equal(format.snapTime(.31, grid, 0), .31);    // div=0 不吸附
});

test("dragTime 不取整，div=0 原样返回", () => {
  const grid = {bpm: 120, phase: .1};
  const step = 60 / grid.bpm / 3;
  assert.equal(format.dragTime(.31, grid, 3), .1 + step);   // 0.2666… 不四舍五入
  assert.equal(format.dragTime(.31, grid, 0), .31);
});

test("nearestGridInside 限制在区间内，无拍点时抛错", () => {
  const grid = {bpm: 120, phase: 0};
  assert.equal(format.nearestGridInside(.2, .2, .5, grid, 4), .25);
  assert.equal(format.nearestGridInside(.32, .3, .5, grid, 4), .375);
  assert.equal(format.nearestGridInside(9, .2, .5, grid, 0), .5);   // 不吸附时只 clamp+round
  assert.throws(() => format.nearestGridInside(.28, .26, .30, grid, 4), /没有可用拍点/);
});

test("fitLength 选离 wanted 最近且不超过 space 的标准时值", () => {
  assert.equal(format.fitLength(.126, 10, 120), .125);   // beat=.5，最近 .25 拍
  assert.equal(format.fitLength(.126, .1, 120), .0625);  // 只放得下 .125 拍
  assert.equal(format.fitLength(.5, .01, 120), .01);     // 一个标准时值都放不下 → 用满 space
});

test("noteSpellings 列同音写法：自然音优先，其次升号、降号", () => {
  assert.deepEqual(format.noteSpellings(60), ["1", "(#7)"]);
  assert.deepEqual(format.noteSpellings(61), ["#1", "b2"]);
  assert.deepEqual(format.noteSpellings(72), ["[1]", "#7"]);
  assert.equal(format.spellingText("(#7)"), "#7");
  assert.equal(format.spellingText("【1】"), "1");
  assert.equal(format.spellingText("b2"), "b2");
});

test("noteLabel 按音高补八度点（含旧谱分组写法）", () => {
  assert.equal(format.noteLabel({pitch: 60, label: "1"}), "1");
  assert.equal(format.noteLabel({pitch: 62, label: "2"}), "2");
  assert.equal(format.noteLabel({pitch: 48, label: "(1)"}), "1\u0323");
  assert.equal(format.noteLabel({pitch: 61, label: "#1"}), "♯1");
});

test("midiPitch / transposeLimits 同时约束谱面与 MIDI 音高", () => {
  assert.equal(format.midiPitch({pitch: 60}), 60);
  assert.equal(format.midiPitch({pitch: 60, backing_pitch: 62}), 62);
  assert.deepEqual(format.transposeLimits({pitch: 60}), [-60, 67]);
  assert.deepEqual(format.transposeLimits({pitch: 70, backing_pitch: 75}), [-70, 52]);
});

test("changedTimes 只列出与基线起止不同的音（序号从 1 起）", () => {
  const notes = [{start: .5, end: 1}, {start: 2, end: 3}, {start: 4, end: 5}];
  assert.deepEqual(format.changedTimes(notes, [[.5, 1], [2.1, 3], [4, 5]]),
    [{note: 2, start: 2, end: 3}]);
  assert.deepEqual(format.changedTimes(notes, [[.5, 1], [2, 3], [4, 5]]), []);
});

