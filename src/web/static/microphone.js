'use strict';

// 采用 YIN 的累积归一化差分，取第一个可信的周期谷值，避免把泛音当成基频。
function detectPitch(samples, rate) {
  const stride = Math.max(1, Math.floor(rate / 12000));
  const signal = new Float32Array(Math.floor(samples.length / stride));
  for (let i = 0; i < signal.length; i++) {
    let sum = 0;
    for (let j = 0; j < stride; j++) sum += samples[i*stride+j];
    signal[i] = sum / stride;
  }
  const hz = rate / stride;
  const limit = Math.min(Math.floor(signal.length/2), Math.ceil(hz/95));
  const diff = new Float32Array(limit+1);
  let total = 0;
  let periodicHz = null;
  for (let lag = 1; lag <= limit; lag++) {
    let error = 0;
    for (let i = 0; i < signal.length-limit; i++) {
      const delta = signal[i] - signal[i+lag];
      error += delta*delta;
    }
    total += error;
    diff[lag] = total ? error*lag/total : 1;
    const mid = lag-1;
    if (mid < Math.max(2, Math.floor(hz/2300))) continue;
    const a = diff[mid-1], b = diff[mid], c = diff[lag];
    if (b < .18 && b < a && b <= c) {
      const period = mid + .5*(a-c)/(a-2*b+c);
      periodicHz = hz / period;
      break;
    }
  }
  const frequency = dominantFrequency(signal,hz,periodicHz);
  return frequency ? 69 + 12*Math.log2(frequency / 440) : null;
}

// 多个声部一起进入麦克风时，差分法可能选中共同的低频周期。
// 若该频率确实有基音就保留它，否则只采纳能量集中的主峰，不借用目标音猜测。
function dominantFrequency(signal,rate,periodicHz) {
  const size = signal.length;
  let power = 0;
  for (let i = 0; i < size; i++) {
    signal[i] *= .5-.5*Math.cos(2*Math.PI*i/size);
    power += signal[i]*signal[i];
  }
  function energy(hz) {
    const coefficient = 2*Math.cos(2*Math.PI*hz/rate);
    let prev = 0, older = 0;
    for (let i = 0; i < size; i++) {
      const value = signal[i]+coefficient*prev-older;
      older = prev;
      prev = value;
    }
    return prev*prev + older*older - coefficient*prev*older;
  }
  const base = periodicHz ? energy(periodicHz) : 0;
  if (base > power*size*.08) return periodicHz;
  const step = rate/(2*size);
  let peak = 0, frequency = 0;
  for (let hz = 95; hz <= 2300; hz += step) {
    const value = energy(hz);
    if (value > peak) { peak = value; frequency = hz; }
  }
  if (!peak || peak < power*size*.055 || base > peak*.12) return periodicHz;
  const left = energy(frequency-step), right = energy(frequency+step);
  return frequency + step*.5*(left-right)/(left-2*peak+right);
}

function pitchText(pitch) {
  if (pitch == null) return '—';
  const midi = Math.round(pitch);
  return ['C','C♯','D','D♯','E','F','F♯','G','G♯','A','A♯','B'][midi%12] + (Math.floor(midi/12)-1);
}

let captureModule;
async function openMicrophone(context) {
  if (!navigator.mediaDevices?.getUserMedia || !context.audioWorklet) {
    throw Error('当前窗口无法录音，请用新版 Edge 打开本地工作台。');
  }
  if (!captureModule) {
    captureModule = context.audioWorklet.addModule('mic-capture.js').catch(error => {
      captureModule = null;
      throw error;
    });
  }
  await captureModule;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio:{
      channelCount:1, echoCancellation:false, noiseSuppression:false, autoGainControl:false
    }});
    const source = context.createMediaStreamSource(stream);
    const processor = new AudioWorkletNode(context, 'practice-capture', {channelCount:1, channelCountMode:'explicit'});
    const track = stream.getAudioTracks()[0];
    return {
      track,
      start(callback) {
        processor.port.onmessage = event => callback(event.data);
        source.connect(processor).connect(context.destination);
      },
      close() {
        track.onended = null;
        stream.getTracks().forEach(item => item.stop());
        source.disconnect();
        processor.disconnect();
        processor.port.onmessage = null;
        processor.port.postMessage('stop');
        processor.port.close();
      }
    };
  } catch (error) {
    stream?.getTracks().forEach(item => item.stop());
    const messages = {
      NotAllowedError:'麦克风访问被拒绝，请在系统或浏览器中允许麦克风后重试。',
      NotFoundError:'没有找到麦克风，请连接录音设备后重试。',
      NotReadableError:'麦克风无法启动，请检查设备是否被其他程序独占。'
    };
    throw Error(messages[error.name] || '麦克风启动失败：' + error.message);
  }
}

function octaveName(offset) {
  return offset === 12 ? '高八度' : offset === -12 ? '低八度' : '谱面八度';
}

// 只在整段范围选择一个八度。单个吹错八度的音仍按其实际偏差评分。
function choosePitchOffset(notes, frames, fallback = 0, state = {index:0, votes:[0,0,0]}) {
  for (const frame of frames) {
    if (frame.pitch == null) continue;
    while (state.index < notes.length && frame.time >= notes[state.index].end) state.index++;
    const note = notes[state.index];
    if (!note || frame.time < note.start) continue;
    const delta = frame.pitch-note.written_pitch;
    const offset = 12*Math.round(delta/12);
    if (Math.abs(offset) > 12 || Math.abs(delta-offset) > .65) continue;
    state.votes[1+offset/12] += frame.length;
  }
  const total = state.votes.reduce((sum,weight) => sum+weight,0);
  for (const [index, weight] of state.votes.entries()) {
    if (weight >= .1 && weight > total*.6) return (index-1)*12;
  }
  return fallback;
}

function beginRecording(run, context, microphone) {
  const rate = context.sampleRate;
  const frames = [];
  const octaveState = {index:0, votes:[0,0,0]};
  const inputDelay = microphone.track.getSettings().latency || 0;
  const delay = inputDelay + (context.outputLatency || 0);
  // 只保留所选段的单声道音频。回放时直接使用录音速度，防止慢练被二次变速。
  const buffer = context.createBuffer(1, Math.ceil((run.end/run.speed+.45)*rate), rate);
  const pcm = buffer.getChannelData(0);
  const window = new Float32Array(2048);
  run.capture = {microphone, buffer, frames, written:0, offset:run.offset};
  microphone.track.onended = () => {
    if (game !== run) return;
    stop();
    status('麦克风已断开，请重新连接后再试。');
  };
  microphone.start(({start, samples}) => {
    if (game !== run) return;
    const offset = start-run.start-delay;
    const index = Math.round(offset*rate);
    const first = Math.max(0, -index), last = Math.min(samples.length, pcm.length-index);
    if (first < last) {
      pcm.set(samples.subarray(first,last), index+first);
      run.capture.written = index+last;
    }
    window.copyWithin(0, samples.length);
    window.set(samples, window.length-samples.length);
    let energy = 0;
    for (const sample of samples) energy += sample*sample;
    const level = Math.sqrt(energy/samples.length);
    const pitch = level > .004 ? detectPitch(window,rate) : null;
    el('micLevel').value = Math.min(1,level*7);
    el('micPitch').textContent = pitchText(pitch);
    const time = offset*run.speed;
    if (time >= -.24*run.speed && time <= run.deadline) {
      const frame = {time, pitch, level, length:samples.length/rate*run.speed};
      frames.push(frame);
      if (el('micOctave').value === 'auto') {
        run.capture.offset = choosePitchOffset(run.notes,[frame],run.offset,octaveState);
      }
    }
  });
}

// 每帧只归入一个目标音。允许提前或延后进入，邻音交界优先归给音高相符的音。
function gradeRecording(notes, frames, speed, offset = 0) {
  const tolerance = .24*speed;
  const results = notes.map(() => ({correct:0, voiced:0, first:null, last:null, peak:0, pitches:new Map()}));
  let cursor = 0;
  for (const frame of frames) {
    if (frame.pitch == null) continue;
    while (cursor < notes.length && notes[cursor].end < frame.time-tolerance) cursor++;
    let best = Infinity, index = -1;
    for (let i = cursor; i < notes.length && notes[i].start <= frame.time+tolerance; i++) {
      const note = notes[i];
      const distance = Math.max(0, note.start-frame.time, frame.time-note.end);
      const matches = Math.abs(frame.pitch-note.written_pitch-offset) <= .65;
      const cost = distance + (matches ? 0 : tolerance);
      if (cost < best) { best = cost; index = i; }
    }
    if (index < 0) continue;
    const result = results[index];
    result.voiced += frame.length;
    const midi = Math.round(frame.pitch);
    result.pitches.set(midi, (result.pitches.get(midi) ?? 0) + frame.length);
    frame.match = Math.abs(frame.pitch-notes[index].written_pitch-offset) <= .65;
    if (!frame.match) continue;
    if (result.first == null) {
      result.first = frame.time;
      // 同音连吹时检查短暂停气或音量回落，避免持续一口气拿到每个音的起音分。
      const previous = results[index-1];
      if (previous?.last != null && notes[index-1].written_pitch === notes[index].written_pitch) {
        result.connected = frame.time-previous.last < .035*speed &&
          Math.min(previous.lastLevel,frame.level) > previous.peak*.45;
      }
    }
    result.last = frame.time+frame.length;
    result.lastLevel = frame.level;
    result.peak = Math.max(result.peak,frame.level);
    result.correct += frame.length;
  }
  let points = 0, hits = 0;
  results.forEach((result,i) => {
    const note = notes[i], length = note.end-note.start;
    const coverage = result.correct/length;
    const onset = result.first == null ? Infinity : Math.abs(result.first-note.start)/speed;
    // 短暂换气和自然收音都留余量。极短的偶然命中不计作吹完整个音。
    const confidence = Math.min(1,coverage/.3);
    const accuracy = result.voiced ? result.correct/result.voiced : 0;
    const timing = result.connected ? 0 : Math.max(0, Math.min(1,(.24-onset)/.14));
    const duration = Math.min(1,coverage/.7, Math.max(0, (1.65-coverage)/.4));
    result.points = Math.round((50*accuracy+20*timing)*confidence + 30*duration);
    result.coverage = coverage;
    result.detected = [...result.pitches].sort((a,b) => b[1]-a[1])[0]?.[0];
    result.onset = onset;
    points += result.points;
    if (coverage >= .3) hits++;
  });
  return {results, hits, offset, total:Math.round(points/notes.length)};
}

function drawRecording(context, width, height, notes, time, frames, beat, offset) {
  const line = width*.24;
  const scale = width / Math.max(3.5, Math.min(7,beat*8));
  const x = t => line + (t-time)*scale;
  const top = height*.26, bottom = height*.59;
  context.fillStyle = '#203c46';
  context.fillRect(0,top,width,bottom-top);
  context.font = '14px sans-serif';
  context.fillStyle = '#bfd7dd';
  context.fillText('简谱',14,top-14);
  context.fillText('吹奏',14,bottom+38);
  context.textAlign = 'center';
  let target;
  for (const note of notes) {
    const left = x(note.start), right = x(note.end);
    if (right < 0 || left > width) continue;
    const active = note.start <= time && time < note.end;
    if (active) target = note;
    context.fillStyle = active ? '#ffdc82' : note.end <= time ? '#72bba9' : '#d8edf1';
    context.fillRect(left+1,top+8,Math.max(2,right-left-3),bottom-top-16);
    context.fillStyle = '#142e36';
    context.font = 'bold 30px sans-serif';
    context.fillText(note.label,(left+right)/2,(top+bottom)/2+10,Math.max(8,right-left-6));
  }
  el('targetPitch').textContent = target ? pitchText(target.written_pitch+offset) : '—';
  el('octaveStatus').textContent = octaveName(offset);
  let index = 0;
  for (const frame of frames) {
    if (frame.pitch == null || x(frame.time) < -10 || x(frame.time) > width) continue;
    while (index < notes.length && notes[index].end <= frame.time) index++;
    const note = notes[index];
    const match = frame.match ?? (note && frame.time >= note.start && Math.abs(frame.pitch-note.written_pitch-offset) <= .65);
    context.fillStyle = match ? '#70dfbd' : '#ffad79';
    context.fillRect(x(frame.time),bottom+52,Math.ceil(frame.length*scale)+1,20);
  }
  context.fillStyle = '#ffd370';
  context.fillRect(line-1,top-22,2,bottom-top+110);
}

// 已由本机声卡按帧采集。音频与音高帧使用相同的倒数和延迟补偿，只补偿一次。
function beginNativePractice(run, rate, delay) {
  const zero = Math.round((-run.from/run.speed + delay)*rate);
  const buffer = audio.createBuffer(1,Math.ceil((run.end/run.speed+.45)*rate),rate);
  const pcm = buffer.getChannelData(0);
  const state = {index:0,votes:[0,0,0]};
  const capture = run.capture = {microphone:{close:()=>run.native.stop()},buffer,frames:[],written:0,offset:run.offset};
  run.native.monitor = liveFx;
  run.native.capture = chunk => {
    if (game!==run) return;
    const raw = atob(chunk.pcm);
    const data = new Float32Array(Uint8Array.from(raw,x=>x.charCodeAt(0)).buffer);
    const index = chunk.start-zero;
    const first = Math.max(0,-index), last = Math.min(data.length,pcm.length-index);
    if (last>first) {
      pcm.set(data.subarray(first,last),index+first);
      capture.written = index+last;
    }
    for (const [i,pitch,level] of chunk.frames) {
      const time = (i-zero)/rate*run.speed;
      el('micLevel').value = Math.min(1,level*7);
      el('micPitch').textContent = pitchText(pitch);
      if (time<-.24*run.speed || time>run.deadline) continue;
      const frame = {time,pitch,level,length:512/rate*run.speed};
      capture.frames.push(frame);
      if (el('micOctave').value==='auto')
        capture.offset = choosePitchOffset(run.notes,[frame],run.offset,state);
    }
  };
}
