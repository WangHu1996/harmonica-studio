// 直接测试随工作台发布的脚本，无需 DOM 模拟框架。
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync(require.resolve("../src/web/static/timeline.js"), "utf8");
module.exports = vm.compileFunction(script + "\nreturn Timeline;", ["window"])({devicePixelRatio:2});
