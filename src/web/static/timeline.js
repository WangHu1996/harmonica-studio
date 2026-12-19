"use strict";
// 唯一源文件。npm run build 生成供工作台和独立校时服务直接加载的普通脚本。
var Timeline;
(function (Timeline) {
    function timeToX(time, view) {
        const span = view.end - view.start;
        return span > 0 ? view.gutter + (time - view.start) * view.width / span : view.gutter;
    }
    Timeline.timeToX = timeToX;
    function xToTime(x, view) {
        return view.width > 0 ? view.start + (x - view.gutter) * (view.end - view.start) / view.width : view.start;
    }
    Timeline.xToTime = xToTime;
    /** 以 CSS 像素绘图，高分屏的位图尺寸仅在大小改变时调整。 */
    function surface(canvas, size = canvas.getBoundingClientRect()) {
        const { width, height } = size;
        const ratio = window.devicePixelRatio || 1;
        const w = Math.max(1, Math.round(width * ratio));
        const h = Math.max(1, Math.round(height * ratio));
        if (canvas.width !== w || canvas.height !== h) {
            canvas.width = w;
            canvas.height = h;
        }
        const paint = canvas.getContext("2d");
        if (!paint)
            throw Error("无法创建时间轴画布");
        paint.setTransform(ratio, 0, 0, ratio, 0, 0);
        paint.clearRect(0, 0, width, height);
        return { paint, width, height };
    }
    Timeline.surface = surface;
    // 每条只读音轨只缓存最近的视窗。播放头移动时无需再次扫描音频，
    // 切换工程后 WeakMap 不会阻止 AudioBuffer 释放。
    const cache = new WeakMap();
    function peaks(track, view, origin = 0) {
        const start = view.start - origin;
        const end = view.end - origin;
        const width = Math.max(1, Math.ceil(view.width));
        const hit = cache.get(track);
        if (hit && hit.start === start && hit.end === end && hit.width === width)
            return hit;
        const samples = track.getChannelData(0);
        const low = new Float32Array(width), high = new Float32Array(width);
        const first = start * track.sampleRate;
        const step = (end - start) * track.sampleRate / width;
        for (let x = 0; x < width; x++) {
            const a = Math.max(0, Math.floor(first + x * step));
            const b = Math.min(samples.length, Math.ceil(first + (x + 1) * step));
            let min = 0, max = 0;
            for (let i = a; i < b; i++) {
                min = Math.min(min, samples[i]);
                max = Math.max(max, samples[i]);
            }
            low[x] = min;
            high[x] = max;
        }
        const result = { start, end, width, low, high };
        cache.set(track, result);
        return result;
    }
    Timeline.peaks = peaks;
    function drawWave(paint, track, view, origin, y, amplitude, color) {
        const { width, low, high } = peaks(track, view, origin);
        paint.strokeStyle = color;
        paint.beginPath();
        for (let i = 0; i < width; i++) {
            const x = view.gutter + i + .5;
            paint.moveTo(x, y + low[i] * amplitude);
            paint.lineTo(x, y + high[i] * amplitude + .3);
        }
        paint.stroke();
    }
    Timeline.drawWave = drawWave;
    /** 声卡状态轮询与绘图分开。设备掉线后最多预测 300ms，画面不倒退。 */
    class PlaybackClock {
        constructor(position, anchor) {
            this.position = position;
            this.anchor = anchor;
            this.shown = position;
        }
        sync(seconds, receivedMs) {
            const predicted = this.position + (receivedMs - this.anchor) / 1000;
            const drift = seconds - predicted;
            this.position = Math.abs(drift) > .1 ? seconds : predicted + drift * .2;
            this.anchor = receivedMs;
        }
        read(nowMs) {
            const elapsed = (nowMs - this.anchor) / 1000;
            this.shown = Math.max(this.shown, this.position + Math.min(.3, elapsed));
            return this.shown;
        }
    }
    Timeline.PlaybackClock = PlaybackClock;
})(Timeline || (Timeline = {}));
