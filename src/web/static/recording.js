'use strict';

// 录音版本和校时表分别校验版本，防止两个工作台相互覆盖确认结果。
let album = null, recorderBusy = false, nativeSession = null, finishRequested = false;
let hardware = [], studioAudio, mixPlayer, mixFrame, roomRequest = 0;
let audioProfile = {};
// 滑杆字段与纯换算的唯一来源是 frontend/audio-controls.ts（构建为 audio-controls.js）。
const fxFields = AudioControls.FX_FIELDS;
const insertFields = AudioControls.INSERT_FIELDS;
const mixFields = AudioControls.mixFields();

function liveFx() {
  const raw = Object.fromEntries(fxFields.map(([name])=>[name,el('fx-'+name).valueAsNumber]));
  return AudioControls.liveParams(raw, el('listenInput').checked);
}

function recRange() {
  const first = el('phrase').selectedIndex+1;
  return {first,last:first+el('lastPhrase').selectedIndex};
}

async function recordRequest(action, params = {}, samples = null) {
  const request = {action,revision:score.revision,generation:album?.generation,...recRange(),...params};
  const headers = {'X-Review-Key':score.token};
  if (samples) headers['X-Take'] = JSON.stringify(request);
  const response = await fetch('recordings',{method:'POST',headers,body:samples || JSON.stringify(request)});
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Error(error.error || '录音请求失败，请检查工程与设备。');
  }
  if (response.headers.get('content-type') === 'audio/wav') {
    return studioAudio.decodeAudioData(await response.arrayBuffer());
  }
  return response.json();
}

function recMessage(message) {
  el('recordStatus').textContent = message;
}

async function studioAction(fn, message = recMessage) {
  if (recorderBusy || loading || game) return;
  recorderBusy = true;
  controls();
  try {
    await fn();
  } catch (error) {
    message(error.message);
  } finally {
    recorderBusy = false;
    controls();
  }
}

function currentTake() {
  return album?.takes.find(item => item.id === el('takeList').value);
}

function refreshRecordingControls(locked) {
  const visible = micMode() && !!chart;
  el('recorder').hidden = el('mixPanel').hidden = !visible;
  const last = attempt();
  el('savePractice').hidden = !visible || !last || !!last.saved || last.speed !== 1;
  if (!visible) return;
  for (const input of document.querySelectorAll('#recorder button,#recorder select,#recorder input,#mixPanel button,#mixPanel input,#savePractice')) {
    if (input.closest('#liveEffects')) continue;
    input.disabled = locked || !album;
  }
  el('mixEffect').disabled = locked || !album;
  el('mixEffect').options[1].disabled = !score.native_audio;
  el('copyMonitor').disabled = !score.native_audio || !album || (locked && !mixPlayer?.native);
  el('liveEffects').hidden = !score.native_audio;
  el('nativeStop').disabled = !nativeSession;
  el('takeRefresh').disabled = locked;
  el('nativeBegin').disabled = el('measureDelay').disabled = locked || !hardware.length || !album;
  for (const id of ['takePlay','takeChoose','takeDelete','takeAdjust','takeDelay','takeList']) {
    el(id).disabled = locked || !currentTake();
  }
  const choice = album?.choices[chart.first];
  const previous = score.phrases[el('phrase').selectedIndex-1];
  const prior = previous && album?.choices[previous.id];
  el('takeCut').disabled = el('takeShift').disabled = locked || !choice || !prior || prior.take===choice.take;
  for (const id of ['mixPlay','mixPhrase','dryExport','mixExport']) {
    el(id).disabled = locked || !album || !Object.keys(album.choices).length;
  }
  if (mixPlayer) {
    for (const input of document.querySelectorAll('#mixPanel input:not(#mix-fade),#mixPlay,#mixPhrase')) input.disabled = false;
  }
}

function updateVersions(preferred) {
  if (!album || !chart) return;
  const {first,last} = recRange();
  const selected = score.phrases.slice(first-1,last);
  const covers = (take,phrase) => take.spans.some(p => p.id === phrase.id &&
    Math.abs(p.start-phrase.start)<.00001 && Math.abs(p.end-phrase.start-duration(phrase.notes))<.00001);
  const options = [];
  let confirmed = 0;
  const buttons = el('rangeTrack').querySelectorAll('.phrase');
  score.phrases.forEach((phrase,i) => {
    const approved = album.choices[phrase.id];
    const done = approved && album.takes.some(t => t.id===approved.take && covers(t,phrase));
    if (done) confirmed++;
    if (micMode()) {
      buttons[i].dataset.take = done ? 'confirmed' : album.takes.some(t => covers(t,phrase)) ? 'pending' : 'empty';
    } else delete buttons[i].dataset.take;
  });
  el('recordProgress').textContent = '录音已确认 '+confirmed+' / '+score.phrases.length+' 句';
  const list = el('takeList');
  const wanted = preferred || list.value;
  album.takes.forEach((take,i) => {
    if (!selected.every(phrase => covers(take,phrase))) return;
    const adopted = selected.every(p => album.choices[p.id]?.take === take.id);
    const text = (adopted ? '✓ ' : '')+'Take '+(i+1)+' · '+take.created+' · '+take.source+
      (take.overruns ? ' · 有丢帧' : '')+(take.peak >= .999 ? ' · 峰值过高' : '');
    options.unshift(new Option(text,take.id));
  });
  list.replaceChildren(...(options.length ? options : [new Option('选区暂无完整版本','')]));
  const chosen = options.find(o => o.value === wanted) || options.find(o => o.text.startsWith('✓'));
  if (chosen) list.value = chosen.value;
  el('takeDelay').value = currentTake()?.delay ?? 0;
  el('takeShift').value = album.choices[chart.first]?.shift ?? 0;
  refreshRecordingControls(loading || recorderBusy || !!game || !!mixPlayer);
}

function setAlbum(result) {
  album = result.state;
  updateVersions(result.added);
}

async function refreshAlbum() {
  const result = await recordRequest('state');
  setAlbum(result);
  showRecovery(result.pending ?? []);
  el('mixEffect').value = String(album.mix.realtime || 0);
  for (const [key] of mixFields)
    el('mix-'+key).value = album.mix[key] ?? fxFields.find(f=>f[0]===key)?.[5];
  updateMixValues();
  el('mixSeek').max = score.duration;
  updateMixClock();
  recMessage('选中乐句查看版本，确认后纳入整曲。');
}

function hardwareConfig() {
  return {input:Number(el('recInput').value),output:Number(el('recOutput').value),
    channel:Number(el('recChannel').value),rate:Number(el('recRate').value),block:Number(el('recBlock').value)};
}

function selectedDevice() {
  const config = hardwareConfig();
  const input = hardware.find(d => d.id===config.input);
  const output = hardware.find(d => d.id===config.output);
  return {...config,name:input.name,api:input.api,outputName:output.name};
}

function restoreDelay() {
  const d = selectedDevice();
  const key = JSON.stringify([d.api,d.name,d.outputName,d.channel,d.rate,d.block]);
  el('recDelay').value = audioProfile.delays?.[key] ?? 0;
}

async function saveDevice() {
  audioProfile = await recordRequest('profile',{config:selectedDevice(),delay:el('recDelay').valueAsNumber});
}

function deviceOptions(devices,preferred) {
  return devices.map(d => new Option(d.api+' · '+d.name,d.id,false,d.id===preferred?.id));
}

function updateChannels() {
  const input = hardware.find(d => d.id===Number(el('recInput').value));
  if (!input) return;
  const outputs = hardware.filter(d => d.api===input.api && d.outputs);
  const model = input.name.match(/\((.+)\)$/)?.[1];
  // 录音时的伴奏和倒数提示音从「输出」播放；默认跟随系统默认输出设备（通常就是耳机/音箱），
  // 没有可用的默认输出时再退回同型号声卡。
  const defaultOut = outputs.find(d => d.default_out) || outputs.find(d => model && d.name.endsWith('('+model+')')) || outputs[0];
  el('recOutput').replaceChildren(...deviceOptions(outputs,defaultOut));
  el('recChannel').replaceChildren(...Array.from({length:input.inputs},(_,i)=>new Option(i+1,i+1)));
  el('recRate').value = input.rate===44100 ? 44100 : 48000;
  restoreDelay();
}

async function findDevices() {
  const {devices,profile} = await recordRequest('devices');
  audioProfile = profile;
  hardware = devices;
  const inputs = hardware.filter(d => d.inputs && hardware.some(o => o.api===d.api && o.outputs));
  const preferred = inputs.find(d => d.api==='Windows WASAPI' && d.default_in) || inputs.find(d => d.default_in);
  el('recInput').replaceChildren(...deviceOptions(inputs,preferred));
  if (!inputs.length) {
    hardware = [];
    throw Error('没有可用的全双工声卡，仍可保存原速练习录音。');
  }
  updateChannels();
  const saved = profile.selected || {};
  const match = inputs.find(d => d.name===saved.name && d.api===saved.api);
  if (match) {
    el('recInput').value = match.id;
    updateChannels();
    const outputDevice = devices.find(d => d.api===match.api && d.outputs && d.name===saved.outputName);
    // 旧版本会自动选同型号接口的输出；若那台不是系统默认输出（通常才是用户实际在听的耳机/音箱），
    // 保留新的默认输出，避免录音时听不到伴奏和提示音。
    const model = match.name.match(/\((.+)\)$/)?.[1];
    const sameModel = outputDevice && model && outputDevice.name.endsWith('('+model+')');
    const systemOut = devices.find(d => d.api===match.api && d.outputs && d.default_out);
    if (outputDevice && !(sameModel && systemOut && systemOut.id !== outputDevice.id))
      el('recOutput').value = outputDevice.id;
    el('recChannel').value = Math.min(match.inputs,saved.channel);
    el('recRate').value = saved.rate;
    el('recBlock').value = saved.block;
    restoreDelay();
  }
}

async function openRecorder() {
  await refreshAlbum();
  await findDevices();
}

function ensureStudioAudio() {
  studioAudio ??= new AudioContext({sampleRate:48000});
  return studioAudio.resume();
}

// 单音回听、整句回听和混音共用原始伴奏，换谱时由 loadScore 清理。
function studioBacking() {
  const key = 'studio-48000';
  if (!backingBuffers.has(key)) {
    backingBuffers.set(key,recordRequest('backing').catch(error => {
      backingBuffers.delete(key);
      throw error;
    }));
  }
  return backingBuffers.get(key);
}

// 载入历史 Take 时复用录音练习的逐帧评分、单音回听与时间轴。
async function loadVersion(take) {
  await ensureStudioAudio();
  let buffer = null;
  const frames = [];
  if (score.native_audio) {
    const data = await recordRequest('analysis',{take:take.id});
    for (const [i,pitch,level] of data.frames)
      frames.push({time:i/data.rate,pitch,level,length:data.hop/data.rate});
  } else {
    buffer = await recordRequest('play',{take:take.id});
    const samples = buffer.getChannelData(0), rate = buffer.sampleRate;
    for (let i=0; i+2048<=samples.length; i+=512) {
      const block = samples.subarray(i,i+2048);
      let power = 0;
      for (const value of block) power += value*value;
      const level = Math.sqrt(power/block.length);
      const pitch = level>.004 ? detectPitch(block,rate) : null;
      frames.push({time:(i+1024)/rate,pitch,level,length:512/rate});
      if (i%(512*150)===0) await new Promise(resolve=>setTimeout(resolve,0));
    }
  }
  recording = {key:chart.key,first:chart.first,last:chart.last,notes:chart.notes,buffer,frames,speed:1,
               end:chart.end,saved:take.id};
  scoreTake(recording);
  renderResult();
  draw();
}

async function savePractice() {
  const take = attempt();
  let result;
  if (take.temporary) {
    result = await recordRequest('save_practice',{temporary:take.temporary});
  } else {
    const rate = take.buffer.sampleRate;
    const samples = take.buffer.getChannelData(0).subarray(0,Math.round(take.end*rate));
    result = await recordRequest('upload',{rate},samples);
  }
  take.saved = result.added;
  take.temporary = null;
  setAlbum(result);
  selectSavedRange(result.added);
  if (!attempt()) await loadVersion(currentTake());
  recMessage('已保存原速练习录音，确认采用后会加入整曲。');
}

function selectSavedRange(id) {
  const take = album.takes.find(t => t.id===id);
  el('phrase').value = take.spans[0].id;
  chooseRange(String(take.spans.at(-1).id));
  updateVersions(id);
}

function dbText(peak) {
  return AudioControls.dbText(peak);
}

// 声卡按缓冲块推进，状态请求也有抖动。两次回报之间用单调时钟绘制，
// 只用声卡位置校时，不把画面时间写入录音或评分。
function nativeTimeline(lead, delay) {
  const frames = [], octaveState = {index:0,votes:[0,0,0]};
  const base = micOffset(chart.notes);
  const clock = new Timeline.PlaybackClock(-lead,performance.now());
  let offset = base, animation;
  function render() {
    const shown = clock.read(performance.now());
    const {paint,width,height} = surface(canvas);
    drawRecording(paint,width,height,chart.notes,shown,frames,score.beat,offset);
    animation = requestAnimationFrame(render);
  }
  animation = requestAnimationFrame(render);
  return {
    sync(t, pitch, received) {
      clock.sync(t,received);
      const time = t-delay/1000;
      const last = frames.at(-1);
      if (last && time<=last.time) return;
      if (last) last.length = Math.min(.15,time-last.time);
      const frame = {time,pitch,length:.07};
      frames.push(frame);
      // 只保留屏幕附近的音高轨迹，整曲评分在保存后用完整 WAV 计算。
      while (frames[0].time < time-3) frames.shift();
      if (el('micOctave').value==='auto') {
        offset = choosePitchOffset(chart.notes,[frame],base,octaveState);
      }
    },
    stop() { cancelAnimationFrame(animation); }
  };
}

async function captureNative(measure) {
  stopRecovery();
  const config = hardwareConfig();
  await saveDevice();
  finishRequested = false;
  recMessage(measure ? '正在准备扫频…' : '正在准备原速伴奏和声卡…');
  const start = await recordRequest(measure ? 'calibrate' : 'start',{...config,
    delay:el('recDelay').valueAsNumber, backing:el('backing').checked,volume:Number(el('backingVolume').value)/100});
  nativeSession = start.session;
  const timeline = measure ? null : nativeTimeline(start.lead,el('recDelay').valueAsNumber);
  controls();
  try {
    while (nativeSession) {
      await new Promise(resolve => setTimeout(resolve,65));
      const info = await recordRequest(finishRequested ? (measure ? 'cancel' : 'finish') : 'poll',{session:nativeSession,fx:measure?null:liveFx()});
      const received = performance.now();
      if (!info.running) {
        timeline?.stop();
        nativeSession = null;
        if (info.cancelled) return recMessage('已取消测量。');
        if (measure) {
          el('recDelay').value = info.delay;
          await saveDevice();
          return recMessage('测得往返延迟 '+info.delay+' ms，已应用到这组设备。');
        }
        setAlbum(info);
        selectSavedRange(info.added);
        const take = currentTake();
        recMessage('录音已保存，正在分析…');
        await loadVersion(take);
        recMessage('已保存 '+take.rate+' Hz 浮点 WAV，峰值 '+dbText(take.peak)+
          (take.overruns ? '，发现 '+take.overruns+' 次缓冲异常，建议增大缓冲。' : '。可试听并确认采用。'));
        return;
      }
      el('micLevel').value = Math.min(1,info.level*3);
      const pitch = 'pitch' in info ? info.pitch :
        (info.level>.004 && info.samples.length===2048 ? detectPitch(info.samples,config.rate) : null);
      el('micPitch').textContent = pitchText(pitch);
      if (measure) {
        recMessage('正在回录扫频，请保持安静…');
        continue;
      }
      const t = info.position;
      const label = t<0 ? '倒数 '+Math.ceil(-t/score.beat) : '正式录音 '+recordingTime(t);
      recMessage(label+' · 峰值 '+dbText(info.peak)+(info.peak>=.999 ? ' · 请降低输入增益' : ''));
      timeline.sync(t,pitch,received);
    }
  } finally {
    timeline?.stop();
    if (nativeSession) recordRequest('cancel',{session:nativeSession}).catch(()=>{});
    nativeSession = null;
    el('micLevel').value = 0;
    el('micPitch').textContent = '—';
    draw();
  }
}

async function changeTake(action) {
  const take = currentTake();
  if (action==='delete' && !confirm('删除这个未采用的录音版本及其 WAV 文件？')) return;
  const result = await recordRequest(action,{take:take?.id,delay:el('takeDelay').valueAsNumber,
                                              shift:el('takeShift').valueAsNumber});
  setAlbum(result);
  if (action==='adjust') await loadVersion(currentTake());
  if (action==='choose' && recording?.saved!==take.id) await loadVersion(currentTake());
  if (action==='delete' && recording?.saved===take.id) {
    recording = null;
    renderResult();
    draw();
  }
  const labels = {choose:'已确认所选乐句。',clear:'已取消所选乐句的确认。',delete:'录音版本已删除。',
                  adjust:'补偿已应用到此版本，可回听对齐效果。',cut:'拼接点已更新，试听混音可核对衔接。'};
  recMessage(labels[action]);
}

function mixMessage(message) {
  el('mixStatus').textContent = message;
}

function updateMixValues() {
  const mix = {realtime:Number(el('mixEffect').value)};
  for (const [name] of insertFields) el('mix-'+name).parentElement.hidden = !mix.realtime;
  el('copyMonitor').hidden = !mix.realtime;
  for (const field of mixFields) {
    const name = field[0], unit = field.at(-1);
    const value = el('mix-'+name).valueAsNumber;
    mix[name] = value;
    el('value-'+name).textContent = value===-60 && ['voice','backing'].includes(name) ? '静音' : value+' '+unit;
  }
  const gains = AudioControls.mixGains(mix);
  if (mixPlayer?.native) {
    if (mix.realtime) mixPlayer.native.mix(mix);
    mixPlayer.native.gains(gains);
  } else if (mixPlayer) {
    const at = studioAudio.currentTime;
    mixPlayer.voice.gain.setTargetAtTime(gains.voice,at,.012);
    mixPlayer.backing.gain.setTargetAtTime(gains.backing,at,.012);
    mixPlayer.wet.gain.setTargetAtTime(mix.wet/100,at,.012);
  }
  return mix;
}

function updateMixClock() {
  const seek = el('mixSeek');
  el('mixClock').textContent = recordingTime(seek.valueAsNumber)+' / '+recordingTime(Number(seek.max));
}

function stopMix() {
  if (!mixPlayer) return;
  cancelAnimationFrame(mixFrame);
  roomRequest++;
  if (mixPlayer.native) mixPlayer.native.stop();
  else {
    for (const node of mixPlayer.sources) node.stop();
    mixPlayer.master.disconnect();
  }
  mixPlayer = null;
  el('mixPlay').textContent = '试听混音';
  controls();
}

function playMixAt(time) {
  const player = mixPlayer;
  if (!player) return;
  if (player.native) {
    player.native.seek(time);
    return;
  }
  cancelAnimationFrame(mixFrame);
  for (const node of player.sources) node.stop();
  if (player.sources.length) {
    // 跳转后不保留上一个播放位置的混响尾音。
    const room = studioAudio.createConvolver();
    room.normalize = false;
    room.buffer = player.room.buffer;
    player.voice.disconnect(player.room);
    player.room.disconnect();
    player.voice.connect(room).connect(player.wet);
    player.room = room;
  }
  player.sources = [];
  const start = studioAudio.currentTime+.05;
  for (const name of ['voice','backing']) {
    const buffer = player.buffers[name];
    if (!buffer || time >= buffer.duration) continue;
    const source = studioAudio.createBufferSource();
    source.buffer = buffer;
    source.connect(player[name]);
    source.start(start,time);
    player.sources.push(source);
  }
  function tick() {
    if (player !== mixPlayer) return;
    const position = time+Math.max(0,studioAudio.currentTime-start);
    if (position>=score.duration) {
      stopMix();
      el('mixSeek').value = 0;
    } else {
      el('mixSeek').value = position;
      mixFrame = requestAnimationFrame(tick);
    }
    updateMixClock();
  }
  tick();
}

async function saveMix() {
  const mix = updateMixValues();
  if (Object.keys(mix).some(name => mix[name]!==album.mix[name])) {
    setAlbum(await recordRequest('settings',{mix}));
  }
}

async function previewMix(time) {
  stopRecovery();
  await ensureStudioAudio();
  await saveMix();
  mixMessage('正在拼接已确认乐句并加载原始伴奏…');
  if (album.mix.realtime && !NativeAudio.enabled()) throw Error('实时效果需要将试听输出切换为 C++ 声卡。');
  const native = await NativeAudio.play({scene:'mix',revision:score.revision,generation:album.generation,
    mix:album.mix,seek:time>=score.duration ? 0 : time},score.duration);
  if (native) {
    mixPlayer = {native};
    el('mixPlay').textContent = '暂停试听';
    mixMessage(album.mix.realtime ? 'C++ 实时混音 · 调整 EQ、压缩和混响会同步更新试听。' : 'C++ 混音试听 · 音量和混响量实时生效，修改混响时间或预延迟后重新计算。');
    function tick() {
      if (mixPlayer?.native !== native) return;
      const position = native.read();
      if (native.finished) {
        stopMix();
        el('mixSeek').value = 0;
      } else {
        el('mixSeek').value = position;
        mixFrame = requestAnimationFrame(tick);
      }
      updateMixClock();
    }
    tick();
    return;
  }
  if (album.mix.realtime) throw Error('C++ 声卡未能启动，请检查输出设备，或选择卷积混响。');
  const [voice,backing,room] = await Promise.all([
    recordRequest('preview'),score.has_backing ? studioBacking() : null,
    recordRequest('impulse',{mix:album.mix})
  ]);
  const ctx = studioAudio;
  const player = {buffers:{voice,backing},sources:[],voice:ctx.createGain(),backing:ctx.createGain(),
                  master:ctx.createGain(),wet:ctx.createGain(),room:ctx.createConvolver()};
  player.room.normalize = false;
  player.room.buffer = room;
  player.voice.connect(player.master);
  player.voice.connect(player.room).connect(player.wet).connect(player.master);
  player.backing.connect(player.master);
  player.master.connect(ctx.destination);
  mixPlayer = player;
  updateMixValues();
  playMixAt(time>=score.duration ? 0 : time);
  el('mixPlay').textContent = '暂停试听';
  mixMessage('可实时调整两轨音量和混响，拖动时间轴定位。');
}

async function refreshRoom() {
  if (!mixPlayer || album.mix.realtime) return;
  if (mixPlayer.native) {
    const now = mixPlayer.native.read();
    stopMix();
    await studioAction(()=>previewMix(now),mixMessage);
    return;
  }
  const id = ++roomRequest;
  try {
    const buffer = await recordRequest('impulse',{mix:updateMixValues()});
    if (id === roomRequest && mixPlayer) mixPlayer.room.buffer = buffer;
  } catch (error) { mixMessage(error.message); }
}

async function exportAudio(action) {
  await saveMix();
  mixMessage('正在生成 WAV…');
  const result = await recordRequest(action);
  const reduction = result.scale<1 ? ' · 防削波衰减 '+(-20*Math.log10(result.scale)).toFixed(1)+' dB' : '';
  const missing = score.phrases.filter(p=>!album.choices[p.id]).length;
  mixMessage('已导出 '+result.path + reduction + (missing ? ' · '+missing+' 句未确认，口琴轨留白' : ''));
}

let recoverySource;
function stopRecovery() {
  recoverySource?.stop();
  recoverySource = null;
  el('listenRecovery').textContent = '试听';
}

function showRecovery(items) {
  stopRecovery();
  el('recoveries').hidden = !items.length;
  el('pendingTake').replaceChildren(...items.map(t=>
    new Option(t.created+' · 第 '+t.first+' 句起 · '+t.seconds+' 秒', t.id)));
}

function bindRecorder() {
  el('pendingTake').onchange = stopRecovery;
  el('listenRecovery').onclick = () => studioAction(async () => {
    if (recoverySource) return stopRecovery();
    await ensureStudioAudio();
    const buffer = await recordRequest('listen_recovery',{id:el('pendingTake').value});
    const node = recoverySource = studioAudio.createBufferSource();
    node.buffer = buffer;
    node.connect(studioAudio.destination);
    node.onended = () => { if (recoverySource===node) stopRecovery(); };
    node.start();
    el('listenRecovery').textContent = '停止试听';
  });
  for (const action of ['recover','discard_recovery']) {
    el(action).onclick = () => studioAction(async () => {
      if (action==='discard_recovery' && !confirm('永久丢弃选中的中断录音？')) return;
      stopRecovery();
      const result = await recordRequest(action,{id:el('pendingTake').value});
      await refreshAlbum();
      if (result.added) selectSavedRange(result.added);
      recMessage(result.added ? '已恢复为未确认版本，请回听后再确认。' : '已丢弃中断录音。');
    });
  }
  el('listenInput').checked = false;
  for (const [name,title,min,max,step,value,unit] of fxFields) {
    const label = document.createElement('label'), input = document.createElement('input');
    const display = document.createElement('output');
    Object.assign(input,{type:'range',id:'fx-'+name,min,max,step,value});
    input.oninput = ()=>{ display.textContent = input.value+unit; };
    input.oninput();
    label.append(title,input,display);
    el('liveSliders').append(label);
  }
  // 原生试听和正式录音共享设备配置。仅用户主动更改后保存，不在枚举时改写默认设备。
  const persist = () => {
    if (hardware.length) saveDevice().catch(error => recMessage(error.message));
  };
  el('recInput').onchange = () => { updateChannels(); persist(); };
  for (const id of ['recOutput','recRate','recBlock','recChannel']) {
    el(id).onchange = () => { restoreDelay(); persist(); };
  }
  el('recDelay').onchange = persist;
  el('recRefresh').onclick = () => studioAction(findDevices);
  el('takeRefresh').onclick = () => studioAction(refreshAlbum);
  el('nativeBegin').onclick = () => studioAction(()=>captureNative(false));
  el('measureDelay').onclick = () => studioAction(()=>captureNative(true));
  el('nativeStop').onclick = () => { finishRequested = true; };
  el('savePractice').onclick = () => studioAction(savePractice);
  el('takeList').onchange = () => { el('takeDelay').value = currentTake().delay; };
  el('takePlay').onclick = async () => {
    const take = currentTake();
    let loaded = false;
    await studioAction(async () => {
      recMessage('正在读取录音版本…');
      await loadVersion(take);
      recMessage('已载入所选版本。');
      loaded = true;
    });
    if (loaded) playClip(0,recording.end);
  };
  for (const [id,action] of Object.entries({takeChoose:'choose',takeClear:'clear',takeDelete:'delete',
                                           takeAdjust:'adjust',takeCut:'cut'})) {
    el(id).onclick = () => studioAction(()=>changeTake(action));
  }
  for (const [name,title,min,max,step] of mixFields) {
    const label = document.createElement('label');
    const input = document.createElement('input');
    const value = document.createElement('output');
    Object.assign(input,{type:'range',id:'mix-'+name,min,max,step});
    value.id = 'value-'+name;
    input.oninput = updateMixValues;
    if (name==='decay' || name==='predelay') input.onchange = refreshRoom;
    label.append(title,input,value);
    el('mixSliders').append(label);
  }
  el('mixEffect').onchange = () => {
    // 卷积与插入式效果不能在同一次播放中互换，切换后需要重新开始试听。
    const playing = !!mixPlayer;
    if (playing) stopMix();
    updateMixValues();
    if (playing) mixMessage('已切换口琴效果，请重新试听混音。');
  };
  el('copyMonitor').onclick = () => {
    // 把「耳机监听与实时效果」的参数复制到整曲混音，跳过只影响耳机的监听音量。
    for (const [name] of fxFields) {
      if (name === 'level') continue;
      const target = el('mix-'+name);
      if (target) target.value = el('fx-'+name).value;
    }
    el('mix-predelay').value = 0; // 监听支路无预延迟
    el('mixEffect').value = '1';
    const playing = !!mixPlayer;
    if (playing) stopMix();
    updateMixValues();
    mixMessage(playing ? '已复制监听参数，请重新试听混音。' : '已复制监听参数。');
  };
  el('mixPlay').onclick = () => {
    if (mixPlayer) return stopMix();
    studioAction(()=>previewMix(el('mixSeek').valueAsNumber),mixMessage);
  };
  el('mixPhrase').onclick = () => {
    if (mixPlayer) playMixAt(chart.start);
    else studioAction(()=>previewMix(chart.start),mixMessage);
  };
  el('mixSeek').oninput = () => {
    updateMixClock();
    if (mixPlayer) playMixAt(el('mixSeek').valueAsNumber);
  };
  el('mixSave').onclick = () => studioAction(async () => {
    await saveMix();
    mixMessage('已保存混音设置。');
  },mixMessage);
  el('dryExport').onclick = () => studioAction(()=>exportAudio('dry'),mixMessage);
  el('mixExport').onclick = () => studioAction(()=>exportAudio('mix'),mixMessage);
  window.addEventListener('pagehide',() => {
    if (!nativeSession) return;
    fetch('recordings',{method:'POST',headers:{'X-Review-Key':score.token},keepalive:true,
      body:JSON.stringify({action:'cancel',session:nativeSession})}).catch(()=>{});
  });
}

