"use strict";
// 校时页音符条的几何与命中检测：纯计算，不读写 DOM / canvas。
// `npm run build` 生成 src/web/static/review-geometry.js（全局 ReviewGeometry）；
// 运行时使用 ScoreFormat.midiPitch 与 Timeline.timeToX。
var ReviewGeometry;
(function (ReviewGeometry) {
    /** 音高视图（lanes）下音符条的顶边 y；普通视图就是 view.bar。 */
    function noteTop(note, view) {
        return view.lanes ? view.bar + (view.lanes.high - ScoreFormat.midiPitch(note)) * view.lanes.step + 1 : view.bar;
    }
    ReviewGeometry.noteTop = noteTop;
    /** 音符条右边缘的拖动感应区，宽音块最多 12 像素。 */
    function onNoteEdge(note, x, view) {
        const right = Timeline.timeToX(note.end, view);
        const span = right - Timeline.timeToX(note.start, view);
        const grip = Math.min(12, Math.max(5, span * .4));
        return x >= right - Math.min(grip, span / 2) && x <= right + grip;
    }
    ReviewGeometry.onNoteEdge = onNoteEdge;
    /**
     * 命中检测：返回音符序号或 -1。优先精确落在音块内的音（共享边界取左边那个），
     * 其次返回 4px 邻域内离音块中心最近的音；preferSelectedEdge 时先检查选中音的右边缘。
     */
    function hitNote(notes, x, y, view, selected, preferSelectedEdge = false) {
        if (x < view.gutter || y < view.bar || y > view.noteBottom)
            return -1;
        let exact = -1, near = -1, best = 6;
        for (const i of view.indices) {
            const n = notes[i];
            const top = noteTop(n, view);
            if (view.lanes && (y < top - 1 || y >= top + view.barHeight + 1))
                continue;
            if (preferSelectedEdge && i === selected && onNoteEdge(n, x, view))
                return i;
            const x0 = Timeline.timeToX(n.start, view), x1 = Timeline.timeToX(n.end, view);
            if (x >= x0 && x <= x1) {
                // 相邻两音共享边界时取左边那个，这样拖右边缘改的是前一个音的时值。
                if (exact < 0)
                    exact = i;
            }
            else if (x >= x0 - 4 && (x <= x1 + 4 || onNoteEdge(n, x, view))) {
                const distance = Math.abs(x - (x0 + x1) / 2);
                if (near < 0 || distance < best) {
                    near = i;
                    best = distance;
                }
            }
        }
        return exact >= 0 ? exact : near;
    }
    ReviewGeometry.hitNote = hitNote;
})(ReviewGeometry || (ReviewGeometry = {}));
