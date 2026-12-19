// 节奏模板纯逻辑（vm 加载随页面发布的 template-store.js，ScoreFormat 由测试注入）。
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const scoreScript = fs.readFileSync(require.resolve("../src/web/static/score-format.js"), "utf8");
const scoreFormat = vm.compileFunction(scoreScript + "\nreturn ScoreFormat;", ["window"])({});
const storeScript = fs.readFileSync(require.resolve("../src/web/static/template-store.js"), "utf8");
const store = vm.compileFunction(storeScript + "\nreturn TemplateStore;", ["ScoreFormat", "window"])(scoreFormat, {});

function memoryStorage() {
  const data = {};
  return {data, getItem: key => (key in data ? data[key] : null), setItem: (key, value) => { data[key] = value; }};
}

test("parse 只接受 JSON 数组，其余落回空表", () => {
  assert.deepEqual(store.parse(null), []);
  assert.deepEqual(store.parse("{bad"), []);
  assert.deepEqual(store.parse('{"a":1}'), []);
  assert.deepEqual(store.parse("[]"), []);
  assert.deepEqual(store.parse('[{"name":"x","notes":[]}]'), [{name: "x", notes: []}]);
});

test("read/write 通过注入的 storage；抛出异常时返回安全值", () => {
  const storage = memoryStorage();
  assert.deepEqual(store.read(storage), []);
  const list = [{name: "第一句", notes: [{o: 0, b: 1}]}];
  assert.equal(store.write(storage, list), true);
  assert.deepEqual(store.read(storage), list);
  assert.equal(storage.data[store.KEY], JSON.stringify(list));
  const broken = {getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); }};
  assert.deepEqual(store.read(broken), []);
  assert.equal(store.write(broken, list), false);
});

test("rhythmOf 以句首为 0 提取相对拍位与时值", () => {
  const steps = store.rhythmOf([{start: 1, end: 1.5}, {start: 1.5, end: 2.25}], 120);
  assert.deepEqual(steps, [{o: 0, b: 1}, {o: 1, b: 1.5}]);
});

test("applyRhythm 写回起止、保留音高、限制在时长内并忽略多余步骤", () => {
  const targets = [{start: 5, end: 6, pitch: 60}, {start: 6, end: 6.5, pitch: 62}];
  store.applyRhythm(targets, [{o: 0, b: .5}, {o: 1, b: 1}, {o: 2, b: 1}], 120, 7);
  assert.deepEqual(targets, [{start: 5, end: 5.25, pitch: 60}, {start: 5.5, end: 6, pitch: 62}]);
  store.applyRhythm(targets, [{o: 0, b: 8}], 120, 7);   // 超过时长时夹到 duration
  assert.equal(targets[0].end, 7);
});
