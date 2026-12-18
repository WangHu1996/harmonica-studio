// 音频线程只分块和标记时间。输出保持静音，避免把麦克风回送到扬声器。
class PracticeCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new Float32Array(1024);
    this.used = 0;
    this.active = true;
    this.port.onmessage = () => { this.active = false; };
  }

  process(inputs) {
    if (!this.active) return false;
    const input = inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      this.block[this.used++] = input[i];
      if (this.used === this.block.length) {
        const start = (currentFrame + i + 1 - this.used) / sampleRate;
        this.port.postMessage({start, samples: this.block}, [this.block.buffer]);
        this.block = new Float32Array(1024);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor('practice-capture', PracticeCapture);
