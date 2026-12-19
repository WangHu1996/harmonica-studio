// 直接测试随工作台发布的脚本（与 timeline.test.cjs 相同的做法）：不依赖 DOM。
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync(require.resolve("../src/web/static/audio-controls.js"), "utf8");
const controls = vm.compileFunction(script + "\nreturn AudioControls;", ["window"])({});

test("监听滑杆字段与混音滑杆组合保持原有顺序和单位", () => {
  assert.equal(controls.FX_FIELDS.length, 8);
  assert.deepEqual(controls.FX_FIELDS[0], ["level", "监听音量", 0, 100, 1, 20, "%"]);
  assert.deepEqual(controls.FX_FIELDS.at(-1), ["decay", "混响时间", .3, 5, .1, 1.5, "s"]);
  assert.deepEqual(controls.INSERT_FIELDS.map(row => row[0]),
    ["low", "mid", "high", "threshold", "ratio"]);
  const mix = controls.mixFields();
  assert.equal(mix.length, 11);
  const byName = Object.fromEntries(mix.map(row => [row[0], row]));
  assert.deepEqual(byName.voice, ["voice", "口琴", -60, 12, .5, "dB"]);
  assert.deepEqual(byName.low, ["low", "低频", -12, 12, .5, "dB"]);
  assert.equal(byName.level, undefined);       // 监听音量只影响耳机，不进混音
  assert.equal(mix.at(-1).at(-1), ":1");        // updateMixValues 用 field.at(-1) 当单位
  assert.deepEqual(byName.threshold, ["threshold", "压缩阈值", -60, 0, 1, "dB"]);
  assert.notEqual(controls.mixFields(), mix);   // 每次新建数组，页面可随意追加
});

test("liveParams: 监听开关与百分比换算，不修改输入", () => {
  const raw = {level: 20, low: 1, mid: 0, high: -1, threshold: -18, ratio: 1, wet: 12, decay: 1.5};
  const on = controls.liveParams(raw, true);
  assert.equal(on.level, .2);
  assert.equal(on.wet, .12);
  const off = controls.liveParams(raw, false);
  assert.equal(off.level, 0);
  assert.equal(off.wet, .12);
  assert.equal(raw.level, 20);
  assert.equal(raw.wet, 12);
  assert.notEqual(on, raw);
});

test("dbText / dbGain 与原有显示和线性增益一致", () => {
  assert.equal(controls.dbText(0), "静音");
  assert.equal(controls.dbText(-1), "静音");
  assert.equal(controls.dbText(1), "0.0 dBFS");
  assert.equal(controls.dbText(.5), "-6.0 dBFS");
  assert.equal(controls.dbGain(-60), 0);
  assert.equal(controls.dbGain(-61), 0);
  assert.equal(controls.dbGain(0), 1);
  assert.ok(Math.abs(controls.dbGain(-6) - 10 ** (-6 / 20)) < 1e-12);
});

test("mixGains: wet 按 voice 增益缩放，静音时归零", () => {
  const gains = controls.mixGains({voice: 0, backing: -6, wet: 50});
  assert.equal(gains.voice, 1);
  assert.ok(Math.abs(gains.backing - .5011872336272722) < 1e-9);
  assert.equal(gains.wet, .5);
  assert.deepEqual(controls.mixGains({voice: -60, backing: -60, wet: 50}),
    {voice: 0, backing: 0, wet: 0});
});
