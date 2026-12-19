"use strict";
// 录音试听 / 整曲混音滑杆的字段定义与纯参数换算。
// 唯一源文件：`npm run build` 生成 src/web/static/audio-controls.js（普通脚本），
// 页面通过全局 AudioControls 使用；Node 测试见 audio-controls.test.cjs。
var AudioControls;
(function (AudioControls) {
    // 监听与录音插入效果的滑杆：name 与 C++ live::Monitor 的参数名对应。
    AudioControls.FX_FIELDS = [
        ["level", "监听音量", 0, 100, 1, 20, "%"], ["low", "低频", -12, 12, .5, 0, "dB"],
        ["mid", "中频", -12, 12, .5, 0, "dB"], ["high", "高频", -12, 12, .5, 0, "dB"],
        ["threshold", "压缩阈值", -60, 0, 1, -18, "dB"], ["ratio", "压缩比", 1, 12, .5, 1, ":1"],
        ["wet", "混响量", 0, 100, 1, 12, "%"], ["decay", "混响时间", .3, 5, .1, 1.5, "s"]
    ];
    // 整曲混音滑杆：前 6 项是混音专属，再从插入效果里取 low..threshold 五项并去掉默认值那一列。
    AudioControls.MIX_BASE = [
        ["voice", "口琴", -60, 12, .5, "dB"], ["backing", "伴奏", -60, 12, .5, "dB"],
        ["wet", "混响量", 0, 100, 1, "%"], ["decay", "混响时间", .3, 5, .1, "s"],
        ["predelay", "预延迟", 0, 150, 1, "ms"], ["fade", "交叉淡化", 5, 100, 1, "ms"]
    ];
    AudioControls.INSERT_FIELDS = AudioControls.FX_FIELDS.slice(1, 6)
        .map(([name, title, min, max, step, , unit]) => [name, title, min, max, step, unit]);
    function mixFields() {
        return AudioControls.MIX_BASE.concat(AudioControls.INSERT_FIELDS);
    }
    AudioControls.mixFields = mixFields;
    /** 监听滑杆 → C++ Monitor 参数：level 是 0–1 的增益（未勾选监听时为 0），wet 是 0–1 比例。 */
    function liveParams(raw, listening) {
        const fx = { ...raw };
        fx.level = listening ? fx.level / 100 : 0;
        fx.wet /= 100;
        return fx;
    }
    AudioControls.liveParams = liveParams;
    function dbText(peak) {
        return peak > 0 ? (20 * Math.log10(peak)).toFixed(1) + " dBFS" : "静音";
    }
    AudioControls.dbText = dbText;
    function dbGain(db) {
        return db <= -60 ? 0 : 10 ** (db / 20);
    }
    AudioControls.dbGain = dbGain;
    /** 混音电平：voice/backing 是绝对增益，wet 已乘过 voice（native.gains 的约定）。 */
    function mixGains(mix) {
        const voice = dbGain(mix.voice);
        return { voice, backing: dbGain(mix.backing), wet: voice * mix.wet / 100 };
    }
    AudioControls.mixGains = mixGains;
})(AudioControls || (AudioControls = {}));
