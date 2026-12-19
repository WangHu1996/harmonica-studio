'use strict';
const $ = id => document.getElementById(id);
const canvas = $('wave'), ctx = canvas.getContext('2d');
const audio = new AudioContext();
let state, source, buffer, token, revision, duration, phrases = [], current = -1, selected = -1;
let start = 0, end = 0, cursor = 0, left = 0, right = 0, drag = null, busy = false;
let waveform, playback, animation, dirty = false, playSerial = 0;
const historyStack = [];
const phrase = () => phrases[current];
const note = () => phrase()?.notes[selected];
const clamp = t => Math.min(duration,Math.max(0,Math.round(t*10000)/10000));
const label = pitch => {
  const octave = Math.floor((pitch-60)/12);
  const name = ['1','#1','2','#2','3','4','#4','5','#5','6','#6','7'][pitch%12];
  return (octave<0?'(':'[').repeat(Math.abs(octave))+name+(octave<0?')':']').repeat(Math.abs(octave));
};
function message(text, error=false) {
  $('info').textContent = text;
  $('info').className = error ? 'error' : 'muted';
}
async function api(action, params={}) {
  const response = await fetch('/studio/transcribe',{method:'POST',keepalive:params.control?.action==='stop',headers:{'X-Studio-Key':state.key},
    body:JSON.stringify({action,project_id:state.project_id,token,revision,...params})});
  if (!response.ok) throw Error((await response.json()).error || '扒谱请求失败');
  return action==='audio' ? audio.decodeAudioData(await response.arrayBuffer()) : response.json();
}
async function run(fn) {
  if (busy) return;
  busy = $('panel').disabled = true;
  try { await fn(); }
  catch (error) { message(error.message,true); }
  finally {
    busy = false;
    $('panel').disabled = !buffer;
    if (buffer) render();
  }
}
function range(a,b) {
  start = clamp(a); end = clamp(b);
  $('a').value = start; $('b').value = end;
}
function choose(i) {
  stop();
  current = i;
  selected = phrase()?.notes.length ? 0 : -1;
  if (phrase()) {
    range(phrase().start,phrase().end);
    cursor = start;
    if (start<left || end>right) zoom();
  }
  render();
}
function snapshot() {
  return JSON.stringify({phrases,current,selected,start,end});
}
function restore(saved) {
  const data = JSON.parse(saved);
  phrases = data.phrases;
  current = data.current;
  selected = data.selected;
  range(data.start,data.end);
}
async function change(fn, undo=false, continuous=false) {
  if (!continuous) stop();
  const before = snapshot();
  dirty = true;
  $('saveState').textContent = '正在保存…';
  try {
    fn();
    const result = await api('save',{phrases});
    revision = result.revision;
    if (undo) historyStack.pop();
    else {
      historyStack.push(before);
      if (historyStack.length>40) historyStack.shift();
    }
    $('saveState').textContent = '草稿已保存';
    message('已保存 '+phrases.length+' 句，可继续划句或核对旋律。');
  } catch (error) {
    restore(before);
    $('saveState').textContent = '本次更改未保存';
    throw error;
  } finally { dirty = false; }
}
window.addEventListener('beforeunload',e=>{ if (dirty) {e.preventDefault();e.returnValue='';} });

// 波形仅在缩放或窗口变化时重算。播放时只叠加选区、分句和播放头。
function waveView(width) { return {start:left,end:right,gutter:0,width}; }
function buildWave() {
  if (!buffer) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.max(1,Math.round(canvas.clientWidth*ratio));
  canvas.height = Math.round(canvas.clientHeight*ratio);
  waveform = document.createElement('canvas');
  const w = waveform.width = canvas.width, h = waveform.height = canvas.height;
  const g = waveform.getContext('2d');
  g.fillStyle = '#173745'; g.fillRect(0,0,w,h);
  g.fillStyle = '#9ac5cd';
  const {low,high} = Timeline.peaks(buffer,waveView(w));
  for (let x=0;x<w;x++) {
    const peak = Math.max(-low[x],high[x]);
    const size = Math.min(.32,peak*.47)*h;
    g.fillRect(x,h*.5-size,1,2*size+1);
  }
  g.font = 12*ratio+'px sans-serif';
  for (let i=0;i<8;i++) g.fillText((left+i*(right-left)/8).toFixed(2)+'s',i*w/8+4,h-7*ratio);
  draw();
}
function draw() {
  if (!waveform) return;
  const w=canvas.width,h=canvas.height, view=waveView(w), x=t=>Timeline.timeToX(t,view);
  ctx.drawImage(waveform,0,0);
  ctx.font = 12*(devicePixelRatio||1)+'px sans-serif';
  phrases.forEach((p,i)=>{
    ctx.fillStyle = p.notes.length ? '#409684' : '#547387';
    ctx.fillRect(x(p.start),0,x(p.end)-x(p.start)-1,h*.15);
    ctx.fillStyle = 'white';
    ctx.fillText(i+1,x(p.start)+2,h*.115);
  });
  ctx.fillStyle = '#75ecce42';
  ctx.fillRect(x(start),0,x(end)-x(start),h);
  ctx.fillStyle = '#97f9df';
  for (const t of [start,end]) ctx.fillRect(x(t),0,2,h);
  ctx.fillStyle = '#ffd179'; ctx.fillRect(x(cursor),0,3,h);
  $('clock').textContent = cursor.toFixed(2)+' / '+duration.toFixed(2)+' 秒';
}
function zoom() {
  if (end<=start) return;
  left = Math.max(0,start-.7); right = Math.min(duration,end+.7);
  buildWave();
}
function render() {
  const p=phrase(), n=note();
  $('heading').textContent = '2　识别与核对'+(p?' · 第 '+(current+1)+' 句':'');
  $('progress').textContent = phrases.filter(item=>item.notes.length).length+' / '+phrases.length+' 句已有旋律';
  $('phrases').replaceChildren(...phrases.map((item,i)=>{
    const b = document.createElement('button');
    b.textContent = (i+1)+' · '+item.start.toFixed(2)+'s';
    b.className = current===i ? 'active' : item.notes.length ? 'ready' : '';
    b.onclick = ()=>choose(i);
    return b;
  }));
  $('notes').replaceChildren(...(p?.notes || []).map((item,i)=>{
    const b = document.createElement('button'), length = document.createElement('small');
    b.className = selected===i ? 'active' : '';
    b.textContent = label(item.pitch);
    length.textContent = (item.end-item.start).toFixed(2);
    b.append(length);
    b.onclick = ()=>{selected=i;render();audition(item);};
    return b;
  }));
  if (!p?.notes.length) $('notes').textContent = p ? '等待识别，也可以手工起谱。' : '先在波形上划出第一句。';
  for (const id of ['resize','remove','one']) $(id).disabled = !p;
  for (const id of ['solo','both','drop']) $(id).disabled = !n;
  document.querySelectorAll('[data-delta]').forEach(b=>b.disabled=!n);
  $('split').disabled = !n || n.end-n.start<.1;
  $('seed').disabled = !p || !!p.notes.length;
  $('undo').disabled = !historyStack.length;
  $('all').disabled = !phrases.some(p=>!p.notes.length);
  $('create').disabled = state.calibrated || !phrases.length || phrases.some(p=>!p.notes.length);
  draw();
}

// 原曲与参考旋律使用同一 Web Audio 时钟，循环时重新安排每个音的包络。
function tone(pitch,at,length) {
  const osc = audio.createOscillator(), gain = audio.createGain();
  osc.frequency.value = 440*2**((pitch-69)/12);
  osc.type = 'triangle';
  gain.gain.setValueAtTime(0,at);
  gain.gain.linearRampToValueAtTime(.18,at+Math.min(.01,length/3));
  gain.gain.setValueAtTime(.18,at+length*.75);
  gain.gain.linearRampToValueAtTime(0,at+length);
  osc.connect(gain).connect(audio.destination);
  osc.start(at); osc.stop(at+length);
  return osc;
}
function stop() {
  playSerial++;
  NativeAudio.stop();
  cancelAnimationFrame(animation);
  if (playback) {
    for (const node of playback.nodes) node.stop();
    playback = null;
  }
  $('play').textContent = '播放原曲';
  for (const b of $('notes').children) b.classList.remove('playing');
}
async function audition(n) {
  stop(); audio.resume(); cursor = n.start; draw();
  const request = playSerial;
  const native = await NativeAudio.play({scene:'transcribe',start:0,end:.36,
    notes:[{start:0,end:.36,pitch:n.pitch}]},.36);
  if (!native && request===playSerial) tone(n.pitch,audio.currentTime,.36);
}
async function play(mode) {
  stop(); audio.resume();
  const p = phrase(), melody = mode==='solo' || mode==='both';
  const a = melody ? p.start : mode==='listen' ? start : cursor>=duration ? 0 : cursor;
  const b = melody ? p.end : mode==='listen' ? end : duration;
  if (b<=a) return message('请先选择一个有效的时间段。',true);
  const request = playSerial;
  const native = await NativeAudio.play({scene:'transcribe',start:a,end:b,
    layer:mode==='solo'?'off':'original',notes:melody?p.notes:[]},b-a);
  if (playSerial!==request) return;
  const at = audio.currentTime+.03, nodes = [];
  if (!native && mode!=='solo') {
    source = audio.createBufferSource();
    source.buffer = buffer;
    source.connect(audio.destination);
    source.start(at,a,b-a); nodes.push(source);
  }
  if (!native && melody) for (const n of p.notes) nodes.push(tone(n.pitch,at+n.start-a,n.end-n.start));
  playback = {nodes,native};
  $('play').textContent='暂停';
  function tick() {
    cursor = Math.min(b,a+(native ? native.read() : Math.max(0,audio.currentTime-at)));
    draw();
    if (p && p===phrase()) p.notes.forEach((n,i)=>$('notes').children[i]?.classList.toggle('playing',cursor>=n.start && cursor<n.end));
    if (native ? native.finished : cursor>=b) {
      stop();
      if (mode!=='play' && $('loop').checked) play(mode);
    } else animation=requestAnimationFrame(tick);
  }
  tick();
}
$('play').onclick=()=>playback?stop():play('play');
for (const id of ['listen','solo','both']) $(id).onclick=()=>play(id);
$('zoom').onclick=zoom;
$('full').onclick=()=>{left=0;right=duration;buildWave();};
for (const id of ['a','b']) $(id).onchange=()=>{range($('a').valueAsNumber||0,$('b').valueAsNumber||0);draw();};
function pointer(e) {
  return clamp(Timeline.xToTime(e.offsetX,waveView(canvas.clientWidth)));
}
canvas.onpointerdown=e=>{
  if (busy) return;
  stop(); document.activeElement?.blur(); canvas.setPointerCapture(e.pointerId);
  drag={x:e.offsetX,t:pointer(e)};cursor=drag.t;draw();
};
canvas.onpointermove=e=>{
  if (!drag || Math.abs(e.offsetX-drag.x)<3) return;
  const t=pointer(e);
  range(Math.min(drag.t,t),Math.max(drag.t,t));draw();
};
canvas.onpointerup=canvas.onpointercancel=()=>{drag=null;};
window.addEventListener('resize',buildWave);
window.addEventListener('keydown',e=>{
  if (busy || !buffer || e.repeat || ['INPUT','SELECT'].includes(e.target.tagName)) return;
  if (e.code==='Space') {e.preventDefault();$('play').click();}
  if (e.code==='BracketLeft') range(cursor,cursor);
  if (e.code==='BracketRight') range(start,cursor);
  if (e.code==='KeyS') {
    if (cursor-start<.1) return message('请先按 [ 标记这一句的起点。',true);
    const boundary=clamp(cursor);
    run(()=>change(()=>{
      addPhrase(start,boundary);
      range(boundary,boundary);
    },false,true));
  }
  draw();
});
function addPhrase(a,b) {
  const p = {start:a,end:b,notes:[]};
  phrases.push(p);
  phrases.sort((x,y)=>x.start-y.start);
  current=phrases.indexOf(p);
  selected=-1;
}
for (const id of ['add','resize','remove','undo','drop','split','seed']) $(id).onclick=()=>run(()=>change(()=>{
  if (id==='undo') return restore(historyStack.at(-1));
  if (id==='remove') {phrases.splice(current,1);current=selected=-1;return;}
  if (id==='drop') {phrase().notes.splice(selected,1);selected=Math.min(selected,phrase().notes.length-1);return;}
  if (id==='split') {
    const n=note(), middle=clamp((n.start+n.end)/2);
    phrase().notes.splice(selected,1,{...n,end:middle},{...n,start:middle});selected++;return;
  }
  if (id==='seed') {
    phrase().notes.push({start:phrase().start,end:phrase().end,pitch:60});selected=0;return;
  }
  if (end-start<.1) throw Error('请先在波形上拖出至少 0.1 秒的选段。');
  if (id==='add') return addPhrase(start,end);
  const p = phrase();
  if (p.notes.some(n=>n.start<start || n.end>end)) throw Error('边界会截掉已有音符，请先删掉越界音符或扩大范围。');
  p.start=start; p.end=end;
  phrases.sort((a,b)=>a.start-b.start);
  current=phrases.indexOf(p);selected=p.notes.length?0:-1;
},id==='undo'));
document.querySelectorAll('[data-delta]').forEach(b=>b.onclick=()=>run(async()=>{
  await change(()=>{note().pitch+=Number(b.dataset.delta);});
  audition(note());
}));
async function recognize(i) {
  const p=phrases[i];
  message('正在本地识别第 '+(i+1)+' / '+phrases.length+' 句…');
  const [low,high]=$('range').value.split(',').map(Number);
  const result=await api('recognize',{start:p.start,end:p.end,low,high,cancel:$('cancel').checked});
  if (result.notes.length) await change(()=>{
    p.notes=result.notes;
    if (current===i) selected=0;
  });
  else message('未找到清晰旋律，可切换音域、关闭伴奏抑制或手工起谱。',true);
}
$('one').onclick=()=>run(async()=>{
  if (phrase().notes.length && !confirm('重新识别会替换本句已改的音，继续吗？')) return;
  stop();await recognize(current);
});
$('all').onclick=()=>run(async()=>{
  stop();
  for (let i=0;i<phrases.length;i++) if (!phrases[i].notes.length) await recognize(i);
  const empty=phrases.findIndex(p=>!p.notes.length);
  choose(empty<0?0:empty);
  message(empty<0?'识别完成。选择乐句并叠听原曲核对。':'部分乐句没有识别到旋律，请切换音域或手工补音。',empty>=0);
});
$('create').onclick=()=>run(async()=>{
  stop();
  const replace=state.ready || state.midi;
  if (replace && !confirm('已有 MIDI 或时间表。将先备份，再用当前草稿重建。继续吗？')) return;
  message('正在对齐伴奏并生成旋律工程…');
  const result=await api('create',{bpm:$('bpm').value,snap:$('snap').checked,replace});
  location.assign(result.url);
});
run(async()=>{
  state=await (await fetch('/studio/state')).json();
  $('song').textContent=state.fields.title;
  if (state.review) {$('editor').hidden=false;$('editor').href=state.review;}
  if (state.calibrated) $('guard').textContent='已有整曲校准记录。可以试扒和保存草稿，生成新工程请切换输出目录。';
  const info=await api('open');
  token=info.token; duration=right=info.duration;
  NativeAudio.setup(info.native_audio,token,control=>api('engine',{control}));
  revision=info.draft.revision;phrases=info.draft.phrases;
  $('cancel').checked=info.cancel;$('cancel').disabled=!info.cancel;
  $('alignment').textContent=info.single?'仅使用原曲，复杂伴奏可能干扰识别。':info.cancel?
    '已检测到两轨的固定偏移。可以抑制伴奏，突出人声或独奏。':'两轨无法直接相减，先从原曲识别，生成时再对齐伴奏。';
  buffer=await api('audio');
  buildWave();choose(phrases.length?0:-1);
  message(phrases.length?'已恢复扒谱草稿。':'无需简谱。播放原曲，先选一段主旋律。');
});
