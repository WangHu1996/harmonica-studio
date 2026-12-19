// 校时页音符条几何/命中检测（vm 加载 timeline.js、score-format.js、review-geometry.js）。
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
function load(name, ret, ...args) {
  const script = fs.readFileSync(require.resolve("../src/web/static/" + name), "utf8");
  return vm.compileFunction(script + "\nreturn " + ret + ";", ["window", ...args.map((_, i) => "arg" + i)])({}, ...args);
}
const Timeline = load("timeline.js", "Timeline");
const ScoreFormat = load("score-format.js", "ScoreFormat");
const g = vm.compileFunction(
  fs.readFileSync(require.resolve("../src/web/static/review-geometry.js"), "utf8") + "\nreturn ReviewGeometry;",
  ["window", "Timeline", "ScoreFormat"])({}, Timeline, ScoreFormat);

// timeToX(t) = 40 + (t-0) * 400/4 = 40 + 100t
const view = {start: 0, end: 4, width: 400, gutter: 40, bar: 20, noteBottom: 200, indices: [0, 1]};
const notes = [{pitch: 60, start: .5, end: 1.5}, {pitch: 62, start: 1.5, end: 2.5}];

test("hitNote 精确命中音块；共享边界取左边那个", () => {
  assert.equal(g.hitNote(notes, 120, 50, view, 0), 0);
  assert.equal(g.hitNote(notes, 190, 50, view, 0), 0);   // 两音共享边界 190 → 取第一个
  assert.equal(g.hitNote(notes, 192, 50, view, 0), 1);
  assert.equal(g.hitNote(notes, 200, 50, view, 0), 1);
});

test("hitNote 4px 邻域取离中心最近的音，区域外返回 -1", () => {
  assert.equal(g.hitNote(notes, 86, 50, view, 0), 0);     // 左边界外 4px 内
  assert.equal(g.hitNote(notes, 294, 50, view, 0), 1);    // 右边界外 4px 内
  assert.equal(g.hitNote(notes, 20, 50, view, 0), -1);     // gutter 左侧
  assert.equal(g.hitNote(notes, 120, 5, view, 0), -1);     // 顶栏上方
  assert.equal(g.hitNote(notes, 120, 210, view, 0), -1);   // noteBottom 下方
  assert.equal(g.hitNote(notes, 390, 50, view, 0), -1);    // 邻域之外
});

test("onNoteEdge 右边缘感应区最多 12px，且不超过半宽", () => {
  assert.equal(g.onNoteEdge(notes[0], 190, view), true);   // span=100 → grip 12
  assert.equal(g.onNoteEdge(notes[0], 178, view), true);
  assert.equal(g.onNoteEdge(notes[0], 203, view), false);
  assert.equal(g.onNoteEdge(notes[0], 170, view), false);
  const narrow = {start: 0, end: 4, width: 40, gutter: 0};   // 每拍 10px → span 10 → grip 5
  assert.equal(g.onNoteEdge({pitch: 60, start: 1, end: 1.5}, 15, narrow), true);   // right=15
  assert.equal(g.onNoteEdge({pitch: 60, start: 1, end: 1.5}, 9, narrow), false);   // min(grip,span/2)=5 → 10..20
});

test("preferSelectedEdge 优先选中音的右边缘（否则落在后一个音上）", () => {
  assert.equal(g.hitNote(notes, 192, 50, view, 0, false), 1);   // 192 在第二个音内
  assert.equal(g.hitNote(notes, 192, 50, view, 0, true), 0);    // 选中第一个音：192 在它的右边缘感应区
});

test("音高视图按 lanes 计算 noteTop 并只在音条高度内命中", () => {
  const lanes = {...view, lanes: {high: 72, step: 10}, barHeight: 12};
  assert.equal(g.noteTop({pitch: 60}, lanes), 20 + (72 - 60) * 10 + 1);   // 141
  assert.equal(g.noteTop({pitch: 60}, view), 20);
  assert.equal(g.hitNote(notes, 120, 141, lanes, 0), 0);   // top..top+12 范围内
  assert.equal(g.hitNote(notes, 120, 100, lanes, 0), -1);  // 不在该音的条内
});
