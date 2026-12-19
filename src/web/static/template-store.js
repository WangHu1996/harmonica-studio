"use strict";
// 节奏模板：模板数据的解析、读写与拍位换算。localStorage 由调用方注入（Node 测试可传入假存储）。
// `npm run build` 生成 src/web/static/template-store.js（全局 TemplateStore）；运行时依赖 ScoreFormat。
var TemplateStore;
(function (TemplateStore) {
    TemplateStore.KEY = 'harmonicaTemplates';
    function parse(raw) {
        try {
            const list = JSON.parse(raw ?? 'null');
            return Array.isArray(list) ? list : [];
        }
        catch (_) {
            return [];
        }
    }
    TemplateStore.parse = parse;
    function read(storage) {
        try {
            return parse(storage.getItem(TemplateStore.KEY));
        }
        catch (_) {
            return [];
        }
    }
    TemplateStore.read = read;
    function write(storage, list) {
        try {
            storage.setItem(TemplateStore.KEY, JSON.stringify(list));
            return true;
        }
        catch (_) {
            return false;
        }
    }
    TemplateStore.write = write;
    /** 从一句音符提取相对拍位/时值（拍为单位，四位小数）。 */
    function rhythmOf(notes, bpm) {
        const beat = 60 / bpm, base = notes[0].start;
        return notes.map(n => ({ o: ScoreFormat.round((n.start - base) / beat),
            b: ScoreFormat.round((n.end - n.start) / beat) }));
    }
    TemplateStore.rhythmOf = rhythmOf;
    /** 把模板拍位套到目标句（保留目标音高），结果直接写回 targets；长度不足的位置忽略。 */
    function applyRhythm(targets, steps, bpm, duration) {
        const beat = 60 / bpm, base = targets[0].start;
        steps.forEach((step, i) => {
            const note = targets[i];
            if (!note)
                return;
            note.start = ScoreFormat.round(base + step.o * beat);
            note.end = Math.min(ScoreFormat.round(note.start + Math.max(beat * .125, step.b * beat)), duration);
        });
    }
    TemplateStore.applyRhythm = applyRhythm;
})(TemplateStore || (TemplateStore = {}));
