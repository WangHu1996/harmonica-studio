// 唯一源文件。npm run build 生成供工作台和独立校时服务直接加载的普通脚本。
namespace Timeline {
  /** 时间以秒计，宽度只含绘图区。允许越界坐标，方便拖出选区和裁剪音符。 */
  export interface View {
    start: number;
    end: number;
    width: number;
    gutter: number;
  }

  export function timeToX(time: number, view: View): number {
    const span = view.end - view.start;
    return span > 0 ? view.gutter + (time - view.start) * view.width / span : view.gutter;
  }

  export function xToTime(x: number, view: View): number {
    return view.width > 0 ? view.start + (x - view.gutter) * (view.end - view.start) / view.width : view.start;
  }

  /** 以 CSS 像素绘图，高分屏的位图尺寸仅在大小改变时调整。 */
  export function surface(canvas: HTMLCanvasElement, size: Pick<DOMRect, 'width' | 'height'> = canvas.getBoundingClientRect()) {
    const {width, height} = size;
    const ratio = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(width * ratio));
    const h = Math.max(1, Math.round(height * ratio));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const paint = canvas.getContext("2d");
    if (!paint) throw Error("无法创建时间轴画布");
    paint.setTransform(ratio, 0, 0, ratio, 0, 0);
    paint.clearRect(0, 0, width, height);
    return {paint, width, height};
  }

  interface Track {
    sampleRate: number;
    getChannelData(channel: number): Float32Array;
  }

  interface Envelope {
    start: number;
    end: number;
    width: number;
    low: Float32Array;
    high: Float32Array;
  }

  // 每条只读音轨只缓存最近的视窗。播放头移动时无需再次扫描音频，
  // 切换工程后 WeakMap 不会阻止 AudioBuffer 释放。
  const cache = new WeakMap<Track, Envelope>();

  export function peaks(track: Track, view: View, origin = 0): Envelope {
    const start = view.start - origin;
    const end = view.end - origin;
    const width = Math.max(1, Math.ceil(view.width));
    const hit = cache.get(track);
    if (hit && hit.start === start && hit.end === end && hit.width === width) return hit;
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
    const result = {start, end, width, low, high};
    cache.set(track, result);
    return result;
  }

  export function drawWave(paint: CanvasRenderingContext2D, track: Track, view: View,
                           origin: number, y: number, amplitude: number, color: string) {
    const {width, low, high} = peaks(track, view, origin);
    paint.strokeStyle = color;
    paint.beginPath();
    for (let i = 0; i < width; i++) {
      const x = view.gutter + i + .5;
      paint.moveTo(x, y + low[i] * amplitude);
      paint.lineTo(x, y + high[i] * amplitude + .3);
    }
    paint.stroke();
  }

  /** 声卡状态轮询与绘图分开。设备掉线后最多预测 300ms，画面不倒退。 */
  export class PlaybackClock {
    private shown: number;
    constructor(private position: number, private anchor: number) {
      this.shown = position;
    }
    sync(seconds: number, receivedMs: number) {
      const predicted = this.position + (receivedMs - this.anchor) / 1000;
      const drift = seconds - predicted;
      this.position = Math.abs(drift) > .1 ? seconds : predicted + drift * .2;
      this.anchor = receivedMs;
    }
    read(nowMs: number): number {
      const elapsed = (nowMs - this.anchor) / 1000;
      this.shown = Math.max(this.shown, this.position + Math.min(.3, elapsed));
      return this.shown;
    }
  }
}
