'use strict';

const el = id => document.getElementById(id);
const canvas = el('timeline');
const paint = canvas.getContext('2d');
const round = t => Math.round(t * 10000) / 10000;
const clamp = (n, a, b) => Math.min(b, Math.max(a, n));
const message = text => { el('status').textContent = text; };
const PITCH_NAMES = ['C','C♯','D','E♭','E','F','F♯','G','G♯','A','B♭','B'];
const DEGREE_SEMITONES = [0, 2, 4, 5, 7, 9, 11];

let data, token, revision, alignment, origin, buffers, context, grid, savedGrid, hasMidi;
let ranges = [], row = 0, selected = 0, confirmed, calibrated, baseline, history = [], rowOf = [];
let picked = new Set();
let structureDirty = false;
let clipboard = null;
let marquee = null;
let position = 0, playback = null, busy = false;
let playRequest = 0;
let midiCache = null;
let midiProgram;
const midiTones = new Map(), midiSamples = new Map();
let structureVersion = 0;
let redoStack = [];
let autoSaveTimer = null;
let drag = null;
let zoomX = 1, zoomY = 1;
let pitchView = false;
// 自由视图：平移后固定一个时间窗，不再跟着当前乐句；选句或「回到本句」时清空。
let free = null;
const mixer = {};
// 拖动音符时长度只取这些标准时值（单位：拍），与 MIDI 导出的时值表一致。
const DURATIONS = [0.125, 0.25, 0.375, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8];
// 起止时间各保留四位小数。相邻拍点最多相差一个存储单位，吸附后仍贴住真实边界。
const TIME_ROUNDING = .0001 + 1e-9;

function setupMixer(levels) {
  const limiter = context.createDynamicsCompressor();
  limiter.threshold.value = -5;
  limiter.knee.value = 8;
  limiter.ratio.value = 8;
  limiter.connect(context.destination);
  for (const name of ['original','backing','midi','click']) {
    const slider = el('volume-'+name);
    const gain = context.createGain();
    gain.connect(limiter);
    mixer[name] = gain;
    if (levels[name] !== undefined) slider.value = levels[name];
    gain.gain.value = Number(slider.value)/100;
    el('level-'+name).textContent = slider.value+'%';
    slider.oninput = () => {
      const level = Number(slider.value)/100;
      const active = playback && (name === el('track').value || (name === 'midi' && playback.events) ||
                                 (name === 'click' && el('click').checked));
      if (active) {
        gain.gain.setTargetAtTime(level,context.currentTime,.012);
      } else {
        gain.gain.cancelScheduledValues(0);
        gain.gain.value = level;
      }
      el('level-'+name).textContent = slider.value+'%';
    };
    slider.onchange = async () => {
      const volumes = Object.fromEntries(Object.keys(mixer).map(track=>[track,Number(el('volume-'+track).value)]));
      try {
        const response = await fetch('mixer',{method:'POST',keepalive:true,
          headers:{'Content-Type':'application/json','X-Review-Key':token},body:JSON.stringify(volumes)});
        if (!response.ok) throw Error((await response.json()).error);
      } catch (error) { message(error.message); }
    };
  }
}

function midiEvents() {
  const payload = {revision, changes:changes(), grid, v:structureVersion};
  if (structureDirty) payload.notes = data.notes;
  const key = JSON.stringify(payload);
  if (midiCache?.key === key) return midiCache.promise;
  const entry = {key, events:null};
  midiCache = entry;
  entry.promise = fetch('midi-preview',{method:'POST',
    headers:{'Content-Type':'application/json','X-Review-Key':token},body:key}).then(async response => {
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    entry.events = result.events;
    return entry.events;
  }).catch(error => {
    if (midiCache === entry) midiCache = null;
    throw error;
  });
  return entry.promise;
}

// 增删音后让 MIDI 预览跟着重算，不用再点一次才刷新。
function refreshMidi() {
  midiEvents().then(() => { showMidiLength(); draw(); }).catch(() => {});
}

function updateCalib() {
  const locked = busy;
  const bar = el('phraseTimeline');
  const total = timelineEnd();
  if (bar.children.length !== ranges.length) {
    bar.replaceChildren(...ranges.map((_, index) => {
      const button = document.createElement('button');
      button.textContent = index + 1;
      button.onclick = () => choose(ranges[index][0]);
      return button;
    }));
  }
  let count = 0;
  for (const [index, button] of [...bar.children].entries()) {
    const first = data.notes[ranges[index][0]], last = data.notes[ranges[index].at(-1)];
    const done = confirmed.has(first.phrase);
    if (done) count++;
    const left = clamp(first.start, 0, total), right = clamp(last.end, left, total);
    button.style.setProperty('--phrase-start', 100*left/total+'%');
    button.style.setProperty('--phrase-width', 100*(right-left)/total+'%');
    button.dataset.confirmed = done;
    button.title = `第 ${index+1} 句 · ${first.start.toFixed(2)}–${last.end.toFixed(2)} 秒 · ${done ? '已确认' : '待确认'}`;
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-current', index === row);
    button.disabled = locked;
  }
  const current = bar.children[row];
  const done = current?.dataset.confirmed === 'true';
  el('currentPhrase').textContent = `第 ${row+1} 句`;
  el('confirmRow').textContent = done ? '取消本句确认' : '确认本句';
  el('confirmRow').setAttribute('aria-pressed', done);
  el('confirmRow').disabled = locked;
  el('phraseProgress').textContent = `已确认 ${count} / ${ranges.length} 句`;
  el('calibState').textContent = calibrated ? '整曲已校准' : '整曲未校准';
  el('calibOn').disabled = locked || calibrated || !ranges.length || count !== ranges.length;
  el('calibOff').disabled = locked || !calibrated;
  const canPractice = calibrated && hasMidi && !locked;
  for (const id of ['practiceTab', 'practicePhrase']) {
    const link = el(id);
    link.setAttribute('aria-disabled', String(!canPractice));
    if (canPractice) link.href = id === 'practiceTab' ? 'practice' : `practice#phrase=${data.notes[ranges[row][0]].phrase}`;
    else link.removeAttribute('href');
  }
}

function showMidiLength() {
  const note = data.notes[selected], normalized = midiCache?.events?.[selected];
  el('current').textContent = '第 ' + (selected+1) + ' 音 · ' + note.start.toFixed(3) + '–' +
    note.end.toFixed(3) + ' 秒 · MIDI 时值 ' + (normalized ? normalized.beats + ' 拍' : '…') + pitchDetails(note);
}

function timelineEnd() {
  return Math.min(data.duration, buffers.backing.duration);
}

function overlapBounds(adjustment = grid.adjustment) {
  if (!buffers.original) return [0, timelineEnd()];
  const referenceZero = origin + adjustment;
  return [Math.max(0, referenceZero),
          Math.min(timelineEnd(), referenceZero + buffers.original.duration)];
}

function currentTime() {
  return playback ? Math.min(playback.end, playback.start + Math.max(0, context.currentTime - playback.clock) * playback.rate) : position;
}

function snap(time) {
  const div = Number(el('snap').value);
  const step = 60 / grid.bpm / div;
  return round(div ? grid.phase + Math.round((time - grid.phase) / step) * step : time);
}

function nearestGridInside(time, lo, hi) {
  const div = Number(el('snap').value);
  if (!div) return round(clamp(time, lo, hi));
  const step = 60 / grid.bpm / div;
  const nearest = clamp(Math.round((time-grid.phase)/step),
                        Math.ceil((lo-grid.phase)/step), Math.floor((hi-grid.phase)/step));
  const snapped = round(grid.phase + nearest * step);
  if (snapped < lo-.00005 || snapped > hi+.00005) throw Error('此处没有可用拍点，请选更细的拍格。');
  return snapped;
}

// 拖动音符时的吸附：位置按当前拍格，长度按标准时值，并限制在相邻音之间。
function gridTime(time) {
  const div = Number(el('snap').value);
  if (!div) return time;
  const step = 60 / grid.bpm / div;
  return grid.phase + Math.round((time - grid.phase) / step) * step;
}

function fitLength(seconds, space) {
  const beat = 60/grid.bpm;
  const wanted = seconds/beat;
  const fits = DURATIONS.filter(value => value*beat <= space+TIME_ROUNDING);
  if (!fits.length) return space;
  const value = fits.reduce((best, v) => Math.abs(v-wanted) < Math.abs(best-wanted) ? v : best);
  return Math.min(space, value*beat);
}

function displayedBeatLength(note) {
  const beat = 60/grid.bpm, length = note.end-note.start;
  return DURATIONS.find(value => Math.abs(value*beat-length) <= TIME_ROUNDING) ?? round(length/beat);
}

function roundedEnd(time, limit) {
  const end = round(time);
  return end-limit <= TIME_ROUNDING ? Math.min(end, limit) : end;
}

function midiPitch(note) {
  return note.backing_pitch ?? note.pitch;
}

function pitchName(pitch) {
  return PITCH_NAMES[pitch % 12] + (Math.floor(pitch / 12) - 1);
}

function pitchDetails(note) {
  const pitch = midiPitch(note);
  if (!pitchView) return '';
  const written = pitch === note.pitch ? '' : `谱面 ${pitchName(note.pitch)} · `;
  return ` · ${written}试听 ${pitchName(pitch)}（MIDI ${pitch}）`;
}

function timeToX(time, view) {
  return view.gutter + (time-view.start)*view.width/(view.end-view.start);
}

function xToTime(x, view) {
  return view.start + (x-view.gutter)*(view.end-view.start)/view.width;
}

function noteTop(note, view) {
  return view.lanes ? view.bar + (view.lanes.high - midiPitch(note))*view.lanes.step + 1 : view.bar;
}

function hitNote(x, y, view, preferSelectedEdge = false) {
  if (x < view.gutter || y < view.bar || y > view.noteBottom) return -1;
  let exact = -1, near = -1, best = 6;
  for (const i of view.indices) {
    const n = data.notes[i];
    const top = noteTop(n, view);
    if (view.lanes && (y < top-1 || y >= top+view.barHeight+1)) continue;
    if (preferSelectedEdge && i === selected && onNoteEdge(n, x, view)) return i;
    const x0 = timeToX(n.start, view), x1 = timeToX(n.end, view);
    if (x >= x0 && x <= x1) {
      // 相邻两音共享边界时取左边那个，这样拖右边缘改的是前一个音的时值。
      if (exact < 0) exact = i;
    } else if (x >= x0-4 && (x <= x1+4 || onNoteEdge(n, x, view))) {
      const distance = Math.abs(x-(x0+x1)/2);
      if (near < 0 || distance < best) { near = i; best = distance; }
    }
  }
  return exact >= 0 ? exact : near;
}

// 音符条右边缘的拖动感应区，宽音块最多 12 像素。
function onNoteEdge(note, x, view) {
  const right = timeToX(note.end, view);
  const span = right - timeToX(note.start, view);
  const grip = clamp(span*.4, 5, 12);
  return x >= right-Math.min(grip, span/2) && x <= right+grip;
}

// 拖动过程中同步下面的时值输入、当前音信息和选中高亮，不重建整行按钮。
function syncFields() {
  const n = data.notes[selected], beat = 60/grid.bpm;
  if (!n) return;
  el('beatStart').value = round((n.start-grid.phase)/beat);
  el('beatLength').value = displayedBeatLength(n);
  el('current').textContent = '第 ' + (selected+1) + ' 音 · ' + n.start.toFixed(3) + '–' +
    n.end.toFixed(3) + ' 秒 · ' + ((n.end-n.start)/beat).toFixed(3) + ' 拍' + pitchDetails(n);
  for (const b of el('notes').children) {
    b.setAttribute('aria-pressed', String(Number(b.dataset.index) === selected));
  }
}

function validateNotes() {
  let last = 0;
  for (const [i,n] of data.notes.entries()) {
    if (!Number.isFinite(n.start) || !Number.isFinite(n.end) || n.start < last ||
        Math.round(n.end*100) <= Math.round(n.start*100) || n.end > data.duration) {
      throw Error('第 ' + (i+1) + ' 音与相邻音重叠或时值太短，请调整起止或细分拍。');
    }
    last = n.end;
  }
}

function capture() {
  return { times: data.notes.map(n => [n.start, n.end]), confirmed: [...confirmed], calibrated, midiProgram, grid: {...grid},
           picked: [...picked], notes: JSON.parse(JSON.stringify(data.notes)), changed: structureDirty };
}

function restore(snapshot) {
  data.notes = JSON.parse(JSON.stringify(snapshot.notes));
  confirmed = new Set(snapshot.confirmed);
  calibrated = snapshot.calibrated;
  midiProgram = snapshot.midiProgram;
  grid = {...snapshot.grid};
  position = clamp(position, 0, timelineEnd());
  picked = new Set(snapshot.picked || []);
  structureDirty = !!snapshot.changed;
  rebuildRanges();
  selected = Math.min(selected, data.notes.length-1);
  row = rowOf[selected];
  draw();
}

function invalidateEditedPhrases(before) {
  const byPhrase = notes => {
    const groups = new Map();
    for (const note of notes) {
      if (!groups.has(note.phrase)) groups.set(note.phrase, []);
      // 同音记法只改变显示，节奏和音高确认可以保留。
      groups.get(note.phrase).push({...note, label:undefined});
    }
    return groups;
  };
  const previous = byPhrase(before.notes), current = byPhrase(data.notes);
  for (const phrase of new Set([...previous.keys(), ...current.keys()])) {
    if (JSON.stringify(previous.get(phrase)) !== JSON.stringify(current.get(phrase))) {
      confirmed.delete(phrase);
      calibrated = false;
    }
  }
}

function rebuildRanges() {
  ranges = []; rowOf = [];
  data.notes.forEach((n, i) => {
    if (!i || data.notes[i-1].phrase !== n.phrase) ranges.push([]);
    ranges.at(-1).push(i);
    rowOf[i] = ranges.length-1;
  });
}

function pickedIndices() {
  return picked.size ? [...picked].sort((a,b)=>a-b) : (selected >= 0 ? [selected] : []);
}

// 删除所选（或当前音）；保存时按整表提交，序号会重新排列。
function deletePicked() {
  if (busy) return;
  const gone = new Set(pickedIndices());
  if (!gone.size || gone.size >= data.notes.length) return;
  const before = capture();
  data.notes = data.notes.filter((_, i) => !gone.has(i));
  invalidateEditedPhrases(before);
  picked.clear();
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = Math.min(row, ranges.length-1);
  selected = ranges[row][0];
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已删除 ${gone.size} 个音，点「保存校时」生效。`);
}

// 复制所选到本句后面：整段平移一个“句长 + 一拍”，后面要有足够空拍。
function duplicatePicked() {
  if (busy) return;
  const src = pickedIndices();
  if (!src.length) return;
  const first = src[0], last = src[src.length-1];
  const beat = 60/grid.bpm;
  const span = data.notes[last].end - data.notes[first].start;
  const shift = span + beat;
  const next = last+1 < data.notes.length ? data.notes[last+1].start : data.duration;
  if (data.notes[last].end + shift > next - 1e-6) {
    message('后面没有足够空拍放副本，先删掉多余音符或把后面的音往后移。');
    return;
  }
  const before = capture();
  const phrase = Math.max(...data.notes.map(n => n.phrase)) + 1;
  const copies = src.map(i => ({
    ...JSON.parse(JSON.stringify(data.notes[i])),
    start: round(data.notes[i].start + shift),
    end: round(data.notes[i].end + shift),
    phrase,
  }));
  const split = data.notes[last].phrase;
  for (let i = last+1; data.notes[i]?.phrase === split; i++) data.notes[i].phrase = phrase + 1;
  data.notes.splice(last+1, 0, ...copies);
  invalidateEditedPhrases(before);
  picked = new Set(copies.map((_, k) => last+1+k));
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[last+1];
  selected = last+1;
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已复制 ${copies.length} 个音到后面，点「保存校时」生效。`);
}

// 列出同一音高的简谱写法，优先自然音，其次升号、降号。
function noteSpellings(pitch) {
  const labels = [];
  for (const [sign, shift] of [['',0], ['#',1], ['b',-1]]) {
    for (const [degree, semitones] of DEGREE_SEMITONES.entries()) {
      const octave = (pitch-60-semitones-shift)/12;
      if (!Number.isInteger(octave)) continue;
      const label = sign + (degree+1);
      const brackets = octave < 0 ? '()' : '[]';
      const level = Math.abs(octave);
      labels.push(brackets[0].repeat(level) + label + brackets[1].repeat(level));
    }
  }
  return labels;
}

function setNotePitch(note, original, semitones) {
  const pitch = original.pitch + semitones;
  note.label = semitones ? noteSpellings(pitch)[0] : original.label;
  if (original.backing_pitch !== undefined) note.backing_pitch = original.backing_pitch + semitones;
  note.pitch = pitch;
}

// 保持谱面音高和 MIDI 音高之间的移调，并同时限制在 MIDI 的有效范围。
function transposeLimits(note) {
  const midi = midiPitch(note);
  return [-Math.min(note.pitch, midi), 127 - Math.max(note.pitch, midi)];
}

function transpose(semitones) {
  if (busy || drag) return;
  const ids = pickedIndices();
  if (!ids.length) return;
  edit(() => {
    for (const i of ids) {
      const note = data.notes[i];
      const delta = clamp(semitones, ...transposeLimits(note));
      if (!delta) continue;
      setNotePitch(note, note, delta);
      structureDirty = true;
    }
  });
  refreshMidi();
}

// 节奏模板：存相对拍位与时值，套用时保留目标句的音高。
const TEMPLATE_KEY = 'harmonicaTemplates';
function loadTemplates() {
  try {
    const list = JSON.parse(localStorage.getItem(TEMPLATE_KEY));
    return Array.isArray(list) ? list : [];
  } catch (_) { return []; }
}
function saveTemplates(list) {
  try {
    localStorage.setItem(TEMPLATE_KEY, JSON.stringify(list));
    return true;
  } catch (_) {
    message('无法更新节奏模板，请检查浏览器存储设置。');
    return false;
  }
}
function updateTemplateControls() {
  const unavailable = busy || el('templates').value === '';
  el('templates').disabled = unavailable;
  el('applyTemplate').disabled = unavailable;
  el('deleteTemplate').disabled = unavailable;
  el('saveTemplate').disabled = busy;
}

function renderTemplates(list, selectedIndex = 0) {
  const select = el('templates');
  const options = list.map((tpl, index) => new Option(tpl.name, String(index)));
  select.replaceChildren(...(options.length ? options : [new Option('（还没有模板）', '')]));
  select.selectedIndex = Math.min(selectedIndex, select.options.length - 1);
  updateTemplateControls();
}

function saveTemplate() {
  if (busy || drag) return;
  const notes = ranges[row].map(i => data.notes[i]);
  const beat = 60 / grid.bpm, base = notes[0].start;
  const rhythm = notes.map(n => ({o: round((n.start - base) / beat), b: round((n.end - n.start) / beat)}));
  const list = loadTemplates();
  list.push({name: `第 ${row+1} 句（${notes.length} 音）`, notes: rhythm});
  if (!saveTemplates(list)) return;
  renderTemplates(list, list.length - 1);
  message(`已把第 ${row+1} 句的节奏存为模板。`);
}

function deleteTemplate() {
  if (busy || drag) return;
  const list = loadTemplates(), index = el('templates').selectedIndex;
  if (!list[index]) return;
  const [removed] = list.splice(index, 1);
  if (!saveTemplates(list)) return;
  renderTemplates(list, index);
  (list.length ? el('templates') : el('saveTemplate')).focus();
  message(`已删除模板「${removed.name}」。`);
}

function applyTemplate() {
  if (busy || drag) return;
  const template = loadTemplates()[el('templates').selectedIndex];
  if (!template) { message('先存一个模板。'); return; }
  const targets = ranges[row].map(i => data.notes[i]);
  const beat = 60 / grid.bpm, base = targets[0].start;
  edit(() => template.notes.forEach((step, i) => {
    const note = targets[i];
    if (!note) return;
    note.start = round(base + step.o * beat);
    note.end = Math.min(round(note.start + Math.max(beat * .125, step.b * beat)), data.duration);
  }), `已套用「${template.name}」到第 ${row+1} 句。`);
}

// 在播放头处插入一个指定音高的音；时值取「时值」输入框，找不到就按半拍。
function insertNote() {
  if (busy) return;
  const raw = el('newPitch').value.trim();
  if (!/[1-7]/.test(raw)) { message('请输入音高，例如 5、#4、(6 或 [1。'); return; }
  const digit = Number(raw.match(/[1-7]/)[0]);
  let octave = 0;
  for (const c of raw) {
    if ('(（'.includes(c)) octave -= 1;
    else if ('[【'.includes(c)) octave += 1;
  }
  const alter = /[#♯]/.test(raw) ? 1 : /[b♭]/.test(raw) ? -1 : 0;
  const pitch = 60 + DEGREE_SEMITONES[digit - 1] + alter + 12 * octave;
  if (pitch < 0 || pitch > 127) { message('插入音高超出 MIDI 范围。'); return; }
  const beatSeconds = 60 / grid.bpm;
  const start = round(clamp(position, 0, data.duration));
  const beats = Number(el('beatLength').value) || .5;
  const end = round(start + Math.max(beatSeconds * .125, beats * beatSeconds));
  if (end > data.duration) { message('插入位置太靠后，超出了音频长度。'); return; }
  const clash = data.notes.some(n => start < n.end - 1e-6 && end > n.start + 1e-6);
  if (clash) { message('这里已有音符，先把播放头移到空拍处再插入。'); return; }
  const cut = data.notes.findIndex(n => n.start > start);
  const at = cut < 0 ? data.notes.length : cut;
  const phrase = data.notes[at-1]?.phrase ?? data.notes[at]?.phrase ?? 1;
  // 试听移调来自已有谱面与伴奏音高之差。忽略旧版插入时漏写移调的音。
  const adjacent = [data.notes[at-1], data.notes[at]];
  const reference = adjacent.find(n => n?.phrase === phrase && n.backing_pitch !== undefined)
    ?? data.notes.find(n => n.phrase === phrase && n.backing_pitch !== undefined)
    ?? data.notes.find(n => n.backing_pitch !== undefined);
  const backingPitch = pitch + (reference ? midiPitch(reference)-reference.pitch : 0);
  if (backingPitch < 0 || backingPitch > 127) { message('插入后的试听音高超出 MIDI 范围。'); return; }
  const before = capture();
  const note = {pitch, label: raw, start, end, phrase};
  if (backingPitch !== pitch) note.backing_pitch = backingPitch;
  data.notes.splice(at, 0, note);
  invalidateEditedPhrases(before);
  picked = new Set([at]);
  selected = at;
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[at];
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已在 ${start.toFixed(2)} 秒插入 ${noteLabel(note)}，点「保存校时」生效。`);
}

// 剪贴板：保存选中音的相对起音与时长，粘贴时整体平移到播放头。
function copySelection() {
  const ids = pickedIndices();
  if (!ids.length) return;
  const base = data.notes[ids[0]].start;
  clipboard = { notes: ids.map(i => ({
    offset: round(data.notes[i].start - base),
    length: round(data.notes[i].end - data.notes[i].start),
    note: JSON.parse(JSON.stringify(data.notes[i])),
  })) };
  message(`已复制 ${ids.length} 个音，Ctrl+V 粘贴到播放头。`);
}

function pasteClipboard() {
  if (!clipboard || !clipboard.notes.length) { message('剪贴板还是空的。'); return; }
  const at = round(clamp(position, 0, data.duration));
  const index = data.notes.findIndex(n => n.start > at);
  const cut = index < 0 ? data.notes.length : index;
  // 落在某一句内部时沿用这一句的编号；只有两句之间的空档才开新句。
  const phrase = data.notes[cut-1]?.phrase ?? data.notes[cut]?.phrase ?? 1;
  const items = clipboard.notes.map(c => ({...c.note,
    start: round(at + c.offset), end: round(at + c.offset + c.length), phrase,
  }));
  if (items.at(-1).end > data.duration) { message('粘贴位置太靠后，超出了音频长度。'); return; }
  const busyAt = data.notes.some(n => items.some(it => it.start < n.end - 1e-6 && it.end > n.start + 1e-6));
  if (busyAt) { message('这里已有音符，先把播放头移到空拍处再粘贴。'); return; }
  const before = capture();
  data.notes.splice(cut, 0, ...items);
  invalidateEditedPhrases(before);
  picked = new Set(items.map((_, k) => cut+k));
  structureDirty = true;
  structureVersion += 1;
  redoStack.length = 0;
  rebuildRanges();
  row = rowOf[cut];
  selected = cut;
  history.push(before);
  renderRow(); renderControls(); draw();
  refreshMidi();
  message(`已粘贴 ${items.length} 个音，点「保存校时」生效。`);
}

function changes() {
  if (structureDirty || baseline.notes.length !== data.notes.length) return [];
  return data.notes.flatMap((n, i) => {
    const [start, end] = baseline.times[i];
    return start !== n.start || end !== n.end
      ? [{note:i+1, start:n.start, end:n.end}] : [];
  });
}

function gridChanged() {
  return Object.keys(grid).some(k => grid[k] !== savedGrid[k]);
}

function dirty() {
  return structureDirty || gridChanged() || changes().length > 0 || midiProgram !== baseline.midiProgram ||
    calibrated !== baseline.calibrated ||
    confirmed.size !== baseline.confirmed.length || baseline.confirmed.some(phrase => !confirmed.has(phrase));
}

function spellingText(label) {
  return String(label).replace(/[()（）\[\]【】]/g, '').replaceAll('♯', '#').replaceAll('♭', 'b');
}

function renderSpelling(note) {
  const select = el('noteSpelling');
  const labels = noteSpellings(note.pitch);
  const written = spellingText(note.label);
  const current = labels.find(label => spellingText(label) === written);
  select.replaceChildren(...labels.map(label => new Option(label, label)));
  if (!current) select.prepend(new Option(note.label, ''));
  select.value = current ?? '';
  select.disabled = busy || !!drag || picked.size > 1 || select.options.length < 2;
}

function noteLabel(n) {
  // 从谱面音高推导八度，旧谱的分组写法（如 (67)）也能给每个音画出八度点。
  const raw = spellingText(n.label);
  const match = raw.match(/^([#b]?)([1-7])$/);
  const shift = match?.[1] === '#' ? 1 : match?.[1] === 'b' ? -1 : 0;
  let octave = match ? (n.pitch-60-DEGREE_SEMITONES[Number(match[2])-1]-shift)/12 : NaN;
  if (!Number.isInteger(octave)) {
    const label = String(n.label);
    octave = (label.match(/[\[【]/g)?.length ?? 0) - (label.match(/[(（]/g)?.length ?? 0);
  }
  const text = raw.replaceAll('#', '♯').replaceAll('b', '♭');
  return text + '\u0307'.repeat(Math.max(0, octave)) + '\u0323'.repeat(Math.max(0, -octave));
}

// 切换乐句时更新音符按钮与校准状态。
function renderRow(updateFields = true) {
  const n = data.notes[selected], indices = ranges[row];
  const beat = 60 / grid.bpm;
  if (updateFields) {
    el('beatStart').value = round((n.start-grid.phase)/beat);
    el('beatLength').value = displayedBeatLength(n);
  }
  renderSpelling(n);
  const box = el('notes');
  box.replaceChildren(...indices.map(i => {
    const b = document.createElement('button');
    b.textContent = noteLabel(data.notes[i]);
    b.dataset.index = i;
    b.setAttribute('aria-pressed', String(i === selected));
    b.onclick = () => choose(i);
    return b;
  }));
  updateCalib();
  const pendingMidi = midiEvents();
  showMidiLength();
  pendingMidi.then(() => { showMidiLength(); draw(); }, () => { showMidiLength(); });
}

function renderControls(updateFields = true) {
  renderRow(updateFields);
  el('phase').value = grid.phase.toFixed(3);
  el('bpm').value = Number(grid.bpm.toFixed(5));
  el('halfBpm').disabled = busy || grid.bpm / 2 < 20;
  el('doubleBpm').disabled = busy || grid.bpm * 2 > 400;
  el('adjustment').value = grid.adjustment.toFixed(3);
  el('midiProgram').value = midiProgram;
  const locked = busy;
  updateTemplateControls();
  el('deleteSel').disabled = locked || !data.notes.length;
  el('duplicateSel').disabled = locked || !data.notes.length;
  for (const id of ['beatStart','beatLength','applyBeats','shiftLeft','shiftRight','quantize',
                     'bpm','phase','snap','setPhase','adjustment','earlier','later','resetOffset','midi',
                     'listen','single','speed','track','midiProgram','click','synth','seek','rhythmView','pitchView']) el(id).disabled = locked;
  el('synth').disabled = locked || el('track').value === 'off';
  el('save').disabled = locked || !dirty();
  el('undo').disabled = locked || !history.length;
  el('redo').disabled = locked || !redoStack.length;
  const [start,end] = overlapBounds();
  const timing = alignment === 'offset' ? '自动偏移 ' + (origin >= 0 ? '+' : '') + origin.toFixed(3) + ' 秒'
    : alignment === 'warp' ? '已按时间映射拉齐原曲' : '单音轨';
  el('alignmentStatus').textContent = timing + ' · 重叠 ' + start.toFixed(2) + '–' + end.toFixed(2) + ' 秒';
  draw();
}

// 播放位置所在（或即将进入）的乐句序号；用于播放时让波形视图跟着走。
function rowAt(time) {
  for (let i = 0; i < data.notes.length; i++) {
    if (data.notes[i].start <= time && time < data.notes[i].end) return rowOf[i];
  }
  for (let i = 0; i < data.notes.length; i++) if (data.notes[i].start > time) return rowOf[i];
  // 最后一个音之后仍停在本句，避免定位到尾部时视图跳回第 1 句。
  return rowOf.length ? rowOf[rowOf.length-1] : -1;
}

function follow(time) {
  // 手动平移查看空拍时先不抢视图，定位或开始播放后会退出自由视图再恢复随动。
  if (!playback || busy || free || !el('follow').checked) return;
  showRow(time);
}

// 把视图和选中音换到 time 所在的乐句，不打断播放。
function showRow(time) {
  const next = rowAt(time);
  if (next < 0 || next === row) return;
  free = null;
  row = next;
  const group = ranges[row];
  selected = group.find(i => data.notes[i].start <= time && time < data.notes[i].end) ?? group[0];
  renderRow();
}

function choose(i, seekThere = true) {
  if (busy || drag || marquee) return;
  free = null;
  selected = i;
  row = rowOf[i];
  if (seekThere) {
    stop();
    position = clamp(data.notes[i].start, 0, timelineEnd());
    draw();
  }
  renderControls();
}

function stop() {
  playRequest++;
  if (!playback) return;
  position = currentTime();
  cancelAnimationFrame(playback.animation);
  playback.nodes.forEach(node => { try { node.stop(); } catch (_) {} });
  playback = null;
  el('play').textContent = '播放';
}

function seek(time, resume = true) {
  const end = playback?.end;
  const wasPlaying = !!playback;
  stop();
  position = clamp(time, 0, timelineEnd());
  // 自由视图里定位到窗口外（比如拖进度条）时回到乐句视图，播放头才看得到。
  const [va,vb] = viewport();
  if (free && (position < va || position > vb)) {
    free = null;
    showRow(position);
  } else if (!wasPlaying && !busy && el('follow').checked) {
    showRow(position);
  }
  if (end && resume) play(position, Math.max(position+.02, end));
  else draw();
}

function connectSoftTone(nodes, frequency, start, duration, volume, type, output) {
  if (duration <= .001) return;
  const osc = context.createOscillator(), gain = context.createGain();
  osc.type = type;
  osc.frequency.value = frequency;
  const attack = Math.min(.012, duration * .35);
  const release = Math.min(.04, duration * .3);
  gain.gain.setValueAtTime(0, start);
  gain.gain.linearRampToValueAtTime(volume, start + attack);
  gain.gain.setValueAtTime(volume, start + duration - release);
  gain.gain.linearRampToValueAtTime(0, start + duration);
  osc.connect(gain).connect(output);
  osc.start(start);
  osc.stop(start + duration);
  nodes.push(osc);
}

function loadMidiTone(program) {
  if (!midiSamples.has(program)) {
    const request = loadAudio(`/midi-tone/${program}`).catch(() => {
      midiSamples.delete(program);
      throw Error('无法加载所选 MIDI 音色，请重试。');
    });
    midiSamples.set(program, request);
  }
  return midiSamples.get(program);
}

async function play(start, end) {
  stop();
  // 自由视图下开始播放或「播放本句」时回到乐句视图，避免播放头跑出当前窗口。
  if (free) { free = null; showRow(start); }
  const request = playRequest;
  try {
    const layer = el('track').value;
    const synth = layer === 'off' || el('synth').checked;
    const program = midiProgram;
    const tone = midiTones.get(program);
    const [events, sample] = await Promise.all([synth ? midiEvents() : null,
      synth && !tone.synth ? loadMidiTone(program) : null, context.resume()]);
    if (request !== playRequest) return;
    if (events && program !== midiProgram) return play(start, end);
    const max = timelineEnd();
    start = clamp(start, 0, max);
    end = clamp(end ?? max, 0, max);
    if (end - start < .01) { message('当前位置已到试听边界。'); return; }
    const rate = Number(el('speed').value);
    const clock = context.currentTime + .045;
    const nodes = [];
    const useOriginal = layer === 'original' && !!buffers.original;
    const buffer = useOriginal ? buffers.original : buffers.backing;
    const zero = useOriginal ? origin + grid.adjustment : 0;
    const soundStart = Math.max(start, zero), soundEnd = Math.min(end, zero + buffer.duration);
    if (layer !== 'off' && soundEnd > soundStart) {
      const track = context.createBufferSource();
      track.buffer = buffer;
      track.playbackRate.value = rate;
      track.connect(mixer[layer]);
      track.start(clock+(soundStart-start)/rate, soundStart-zero);
      track.stop(clock+(soundEnd-start)/rate);
      nodes.push(track);
    }
    if (events) {
      for (const n of events) {
        if (n.start >= end) break;
        const left = Math.max(start, n.start), right = Math.min(end, n.end);
        if (right <= left) continue;
        const p = useOriginal ? n.pitch - (data.backing_shift || 0) : n.pitch;
        const at = clock+(left-start)/rate, len = (right-left)/rate;
        const voice = startMidiVoice(context, mixer.midi, tone, sample, p, at, len, left-n.start, rate);
        if (voice) nodes.push(...voice.sources);
      }
    }
    if (el('click').checked) {
      const beat = 60 / grid.bpm;
      for (let k = Math.ceil((start-grid.phase)/beat - 1e-6); ; k++) {
        const t = grid.phase + k * beat;
        if (t >= end) break;
        connectSoftTone(nodes, 1175, clock+Math.max(0,t-start)/rate, .035, .22, 'sine',mixer.click);
      }
    }
    playback = {nodes, start, end, rate, clock, events};
    el('play').textContent = '暂停';
    const animate = () => {
      if (currentTime() >= end) {
        stop();
        draw();
      } else {
        draw();
        playback.animation = requestAnimationFrame(animate);
      }
    };
    animate();
  } catch (error) {
    if (request === playRequest) message(error.message);
  }
}

async function listenNotes(first, last, before, after) {
  const synth = el('track').value === 'off' || el('synth').checked;
  const request = ++playRequest;
  try {
    const [events] = await Promise.all([synth ? midiEvents() : data.notes, context.resume()]);
    if (request !== playRequest) return;
    play(Math.min(data.notes[first].start,events[first].start)-before,
         Math.max(data.notes[last].end,events[last].end)+after);
  } catch (error) { message(error.message); }
}

function viewport() {
  const min = 0, max = timelineEnd();
  if (free) {
    const span = Math.max(.12, Math.min(free.b-free.a, max-min));
    const a = clamp(free.a, min, max-span);
    return [a, a+span];
  }
  const group = ranges[row];
  const beat = 60/grid.bpm;
  let a = data.notes[group[0]].start - 1.2*beat, b = data.notes[group.at(-1)].end + beat;
  if (b <= min || a >= max) {
    a = position - 3*beat;
    b = position + 5*beat;
  }
  a = clamp(a,min,Math.max(min,max-.25));
  b = clamp(b,a+.001,max);
  // 播放头刚好落在本句窗口外（比如拖到句尾之后几拍）时把窗口扩一点，看得见播放头。
  if (position > b && position - b < 8*beat) {
    b = Math.min(max, position + beat/2);
  } else if (position < a && a - position < 8*beat) {
    a = Math.max(min, position - beat/2);
  }
  if (zoomX > 1) {
    const span = (b-a)/zoomX;
    // 播放时窗口跟着播放头滚动；停下时保持当前中心，播放头移出窗口才跟随。
    let center = playback || position < a || position > b ? position : (a+b)/2;
    center = clamp(center, a+span/2, b-span/2);
    a = center-span/2;
    b = center+span/2;
  }
  return [a,b];
}

// 音高视图按当前乐句排半音行，拖动时固定范围，避免网格跟着音块移动。
function pitchLanes(indices) {
  const pitches = (indices.length ? indices : [selected]).map(i => midiPitch(data.notes[i]));
  const low = Math.max(0, Math.min(...pitches) - 6), high = Math.min(127, Math.max(...pitches) + 6);
  const step = clamp(360 / (high-low+1), 9, 18)*zoomY;
  return {low, high, step};
}

function canvasView() {
  const rect = canvas.getBoundingClientRect();
  const [start,end] = drag ? [drag.startTime, drag.endTime] : viewport();
  const indices = free ? data.notes.flatMap((n, i) => n.end > start && n.start < end ? [i] : []) : ranges[row];
  const s = zoomY;
  const bar = (pitchView && !buffers.original ? 78 : 126)*s, gutter = pitchView ? 44 : 0;
  const lanes = pitchView ? (drag?.lanes ?? pitchLanes(indices)) : null;
  const noteBottom = lanes ? bar + (lanes.high-lanes.low+1)*lanes.step : bar+35*s;
  return {rect, start, end, indices, gutter, width: Math.max(1, rect.width-gutter), lanes,
          height: Math.round(lanes ? noteBottom : 172*s), ruler: 18*s, top: 12*s, headTop: 15*s,
          wave1: 47*s, wave2: 96*s, amp: 28*s, label1: 29*s, label2: 80*s,
          bar, barHeight: lanes ? lanes.step-2 : 31*s, noteBottom, midi: 159*s};
}

// 横向：时间轴比例（1× 显示整句，越大看得越细）；纵向：波形和音符条高度。
function setZoomX(value) {
  const next = clamp(Math.round(value*20)/20, 1, 8);
  if (free) {
    const [a,b] = viewport(), center = (a+b)/2, span = (b-a)*zoomX/next;
    free = {a: center-span/2, b: center+span/2};
  }
  zoomX = next;
  el('zoomLabel').textContent = zoomX.toFixed(1)+'×';
  draw();
}

// 自由平移：按窗口宽度的比例左右看，能看到乐句之间的空拍。
function pan(fraction) {
  const [a,b] = viewport(), span = b-a, min = 0, max = timelineEnd();
  const start = clamp(a + fraction*span, min, max-span);
  free = {a: start, b: start+span};
  draw();
}

function setZoomY(value) {
  zoomY = clamp(Math.round(value*20)/20, .75, 2.5);
  el('heightLabel').textContent = Math.round(zoomY*100)+'%';
  draw();
}

function setPitchView(value) {
  if (busy || drag || marquee) return;
  pitchView = value;
  el('rhythmView').setAttribute('aria-pressed', !value);
  el('pitchView').setAttribute('aria-pressed', value);
  el('timelineHelp').textContent = value ? '横拖改起音，纵拖按半音改音高，拖右边缘改时值。'
    : '横拖音块改起音，拖右边缘改时值。';
  showMidiLength();
  draw();
}

function moveNoteTimes(d, seconds) {
  const inside = new Set(d.indices);
  let low = -Infinity, high = Infinity;
  for (const i of d.indices) {
    const [start, end] = d.before.times[i];
    if (!inside.has(i-1)) low = Math.max(low, (data.notes[i-1]?.end ?? 0) - start);
    if (!inside.has(i+1)) high = Math.min(high, (data.notes[i+1]?.start ?? data.duration) - end);
  }
  const wanted = gridTime(d.start+seconds) - d.start;
  const offset = clamp(wanted, low, Math.max(low, high));
  for (const i of d.indices) {
    const [start, end] = d.before.times[i];
    Object.assign(data.notes[i], {start:round(start+offset), end:round(end+offset)});
  }
}

function moveNotePitches(d, pixels) {
  let low = -Infinity, high = Infinity;
  for (const i of d.indices) {
    const note = d.before.notes[i];
    const [min, max] = transposeLimits(note);
    low = Math.max(low, min);
    high = Math.min(high, max);
    if (d.visible.has(i)) {
      const pitch = midiPitch(note);
      low = Math.max(low, d.lanes.low - pitch);
      high = Math.min(high, d.lanes.high - pitch);
    }
  }
  const delta = clamp(Math.round(-pixels/d.lanes.step), low, high);
  for (const i of d.indices) setNotePitch(data.notes[i], d.before.notes[i], delta);
}

function drawWave(buffer, zero, a, b, width, y, color, amp, left) {
  const samples = buffer.getChannelData(0), rate = buffer.sampleRate;
  paint.strokeStyle = color;
  paint.beginPath();
  for (let px = 0; px < width; px++) {
    const start = Math.max(0, Math.floor((a+(b-a)*px/width-zero)*rate));
    const end = Math.min(samples.length, Math.ceil((a+(b-a)*(px+1)/width-zero)*rate));
    if (end <= start) continue;
    let lo = 0, hi = 0, step = Math.max(1, Math.floor((end-start)/16));
    for (let i = start; i < end; i += step) { lo = Math.min(lo,samples[i]); hi = Math.max(hi,samples[i]); }
    paint.moveTo(left+px+.5,y+lo*amp);
    paint.lineTo(left+px+.5,y+hi*amp+.3);
  }
  paint.stroke();
}

function drawPitchLanes(view) {
  const {low, high, step} = view.lanes;
  const selectedPitch = midiPitch(data.notes[selected]);
  paint.font = `${clamp(step-3, 8, 11)}px sans-serif`;
  for (let pitch = high; pitch >= low; pitch--) {
    const y = view.bar + (high-pitch)*step;
    const black = PITCH_NAMES[pitch % 12].length > 1;
    paint.fillStyle = black ? '#e9eff1' : '#f8fafb';
    paint.fillRect(0, y, view.rect.width, step);
    paint.fillStyle = pitch === selectedPitch ? '#cee1e8' : black ? '#c7d5db' : '#e7eef1';
    paint.fillRect(0, y, view.gutter, step);
    paint.fillStyle = pitch % 12 === 0 ? '#a3b9c2' : '#d9e4e8';
    paint.fillRect(0, y, view.rect.width, 1);
    if (step >= 11 || pitch % 12 === 0 || pitch === selectedPitch) {
      paint.fillStyle = '#24434f';
      paint.fillText(pitchName(pitch), 7, y + step*.73);
    }
  }
}

function draw() {
  if (!buffers || !data) return;
  const t = currentTime();
  follow(t);
  const slider = el('seek');
  slider.value = t;
  slider.style.setProperty('--played', 100*t/timelineEnd()+'%');
  el('position').textContent = t.toFixed(3) + ' 秒';
  for (const b of el('notes').children) {
    const i = Number(b.dataset.index);
    const n = playback?.events?.[i] ?? data.notes[i];
    b.classList.toggle('sounding', n.start <= t && t < n.end);
  }
  const L = canvasView(), a = L.start, b = L.end;
  const width = Math.max(1, Math.round(L.rect.width));
  const ratio = window.devicePixelRatio || 1;
  canvas.style.height = L.height+'px';
  if (canvas.width !== Math.round(width*ratio) || canvas.height !== Math.round(L.height*ratio)) {
    canvas.width = Math.round(width*ratio);
    canvas.height = Math.round(L.height*ratio);
  }
  paint.setTransform(ratio,0,0,ratio,0,0);
  paint.clearRect(0,0,width,L.height);
  if (L.lanes) drawPitchLanes(L);
  paint.save();
  paint.beginPath(); paint.rect(L.gutter,0,L.width,L.height); paint.clip();
  const scale = value => timeToX(value, L);
  const beat = 60/grid.bpm, div = Number(el('snap').value)||1;
  const step = beat/div;
  for (let k = Math.ceil((a-grid.phase)/step); grid.phase+k*step <= b; k++) {
    const time = grid.phase+k*step, x = scale(time);
    const whole = k%div === 0;
    paint.strokeStyle = whole ? '#92a8b1' : '#dae4e7';
    paint.beginPath(); paint.moveTo(x,L.ruler); paint.lineTo(x,L.height); paint.stroke();
    if (whole && beat*L.width/(b-a)>=30) {
      paint.fillStyle = '#4b6470'; paint.font = Math.round(10*zoomY)+'px sans-serif';
      paint.fillText(time.toFixed(2), x+2, L.top);
    }
  }
  drawWave(buffers.original || buffers.backing, buffers.original ? origin+grid.adjustment : 0,
           a,b,L.width,L.wave1,'#36637b',L.amp,L.gutter);
  if (buffers.original) drawWave(buffers.backing,0,a,b,L.width,L.wave2,'#7a8880',L.amp,L.gutter);
  paint.fillStyle = '#334c58'; paint.font = Math.round(12*zoomY)+'px sans-serif';
  paint.fillText('原曲',L.gutter+6,L.label1);
  if (buffers.original) paint.fillText('伴奏',L.gutter+6,L.label2);
  for (const i of L.indices) {
    const n = data.notes[i], left = scale(n.start), length = scale(n.end)-left;
    const top = noteTop(n, L);
    if (left+length<L.gutter || left>width || top<L.bar || top>=L.noteBottom) continue;
    paint.fillStyle = i===selected ? '#244f63' : picked.has(i) ? '#6f9fb2' : '#d7e5e9';
    paint.fillRect(left,top,Math.max(2,length-1),L.barHeight);
    // 右边缘画一条浅色把手，提示这里可以拖动改时值。
    if (length > 9) {
      paint.fillStyle = 'rgba(255,255,255,.45)';
      paint.fillRect(left+length-4, top+2, 3, Math.max(2, L.barHeight-4));
    }
    paint.fillStyle = i===selected ? '#fff' : '#172e3a';
    paint.font = Math.round(L.lanes ? Math.min(11*zoomY, L.barHeight-2) : 11*zoomY)+'px sans-serif';
    if (length>14 && L.barHeight>=9) {
      paint.fillText(noteLabel(n),left+4,top+L.barHeight*(L.lanes ? .77 : .65),length-5);
    }
    const standard = midiCache?.events?.[i];
    if (standard && (el('synth').checked || el('track').value === 'off')) {
      paint.fillStyle = '#357d75';
      const midiY = L.lanes ? top+L.barHeight-2 : L.midi;
      paint.fillRect(scale(standard.start),midiY,Math.max(2,scale(standard.end)-scale(standard.start)-1),
                     L.lanes ? 2 : Math.max(3, 4*zoomY));
    }
  }
  if (marquee) {
    const mx = Math.min(marquee.x0, marquee.x1), mw = Math.abs(marquee.x1-marquee.x0);
    const my = Math.min(marquee.y0, marquee.y1), mh = Math.abs(marquee.y1-marquee.y0);
    paint.fillStyle = 'rgba(95,147,166,.22)';
    paint.fillRect(mx, my, mw, mh);
    paint.strokeStyle = 'rgba(60,110,130,.7)';
    paint.strokeRect(mx+.5, my+.5, mw, mh);
  }
  if (t>=a && t<=b) {
    paint.strokeStyle = '#b34833';
    paint.beginPath(); paint.moveTo(scale(t),L.headTop); paint.lineTo(scale(t),L.height); paint.stroke();
  }
  paint.restore();
}

function edit(change, success = '修改已暂存，可立即叠听 MIDI。') {
  const old = capture();
  try {
    change();
    validateNotes();
    invalidateEditedPhrases(old);
    history.push(old);
    redoStack.length = 0;
    message(success);
  } catch (error) { restore(old); message(error.message); }
  renderControls();
}

function changeGrid(next, keepCalibration = false) {
  const nextGrid = {...grid, ...next};
  if (!(nextGrid.bpm >= 20 && nextGrid.bpm <= 400 && nextGrid.phase >= 0 &&
        nextGrid.phase <= data.duration && Number.isFinite(nextGrid.adjustment))) {
    message('请检查 BPM（20–400）、参考拍和原曲微调。');
    renderControls(false);
    return;
  }
  const [a,b] = overlapBounds(nextGrid.adjustment);
  if (b-a < .10) { message('微调后两轨没有可用的重叠段。'); renderControls(false); return; }
  if (Object.keys(grid).every(key => grid[key] === nextGrid[key])) { renderControls(false); return; }
  const t = currentTime(), end = playback?.end;
  stop();
  history.push(capture());
  redoStack.length = 0;
  grid = nextGrid;
  if (!keepCalibration) {
    confirmed.clear();
    calibrated = false;
  }
  position = clamp(t, 0, timelineEnd());
  renderControls();
  if (end) play(position,end);
}

function multiplyBpm(factor) {
  if (busy || drag || marquee) return;
  // 用当前网格的完整精度计算，避免从输入框读回舍入后的 BPM。
  changeGrid({bpm: grid.bpm * factor}, true);
  message(`当前为 ${grid.bpm.toFixed(2)} BPM，音符时间保持原位。可开启节拍器试听，点「保存校时」写入工程。`);
}

function quantizePhrase() {
  const div = Number(el('snap').value);
  if (!div) { message('先选择需要的拍格。'); return; }
  const step = 60/grid.bpm/div;
  edit(() => {
    const ids = ranges[row];
    const times = ids.map(i => [snap(data.notes[i].start),snap(data.notes[i].end)]);
    for (const [j,i] of ids.entries()) {
      const [start, stop] = times[j];
      const next = times[j+1]?.[0] ?? data.notes[i+1]?.start ?? data.duration;
      Object.assign(data.notes[i], {start,end:Math.min(Math.max(stop,round(start+step)),next)});
    }
  });
}

async function saveOrExport(path, overall) {
  if (busy || drag) return;
  busy = true;
  stop();
  renderControls(false);
  const body = {revision, grid, midi_program:midiProgram};
  if (structureDirty || baseline.notes.length !== data.notes.length) {
    body.notes = data.notes;
  } else {
    body.changes = changes();
  }
  if (path === '/save') {
    body.calibrated_phrases = [...confirmed];
    if (overall !== undefined || !calibrated) body.calibrated = overall ?? false;
    body.backupCount = Number(el('backupCount').value) || 20;
  }
  try {
    const response = await fetch(path.slice(1),{method:'POST',headers:{'Content-Type':'application/json','X-Review-Key':token},
      body:JSON.stringify(body)});
    if (!response.ok) throw Error((await response.json()).error);
    if (path === '/midi') {
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = 'harmonica.mid';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url),10000);
      message('已下载标准节奏 MIDI，以成片音轨文件零点为基准。');
    } else {
      const result = await response.json();
      revision = result.revision;
      calibrated = result.calibrated;
      hasMidi = result.has_midi;
      confirmed = new Set(result.calibrated_phrases);
      structureDirty = false;
      baseline = capture();
      savedGrid = {...grid};
      history = [];
      redoStack.length = 0;
      message(overall === true ? '整曲已校准，melody.mid 已更新。'
        : result.midi_updated ? '校时已保存，melody.mid 已更新。' : '校时已保存。');
    }
  } catch (error) { message(error.message); } finally { busy = false; renderControls(false); }
}

function bind() {
  el('play').onclick = () => {
    if (playback) { stop(); draw(); return; }
    play(position >= timelineEnd()-.01 ? 0 : position);
  };
  el('listen').onclick = () => {
    const ids = ranges[row];
    const step = 60/grid.bpm;
    listenNotes(ids[0],ids.at(-1),step,step/2);
  };
  el('single').onclick = () => {
    listenNotes(selected,selected,.25,.2);
  };
  el('midiProgram').onchange = () => {
    const program = Number(el('midiProgram').value);
    if (busy || drag || program === midiProgram) {
      el('midiProgram').value = midiProgram;
      return;
    }
    history.push(capture());
    redoStack.length = 0;
    midiProgram = program;
    renderControls(false);
    if (playback?.events) play(currentTime(), playback.end);
  };
  for (const id of ['track','synth','click','speed']) {
    el(id).onchange = () => {
      el('synth').disabled = el('track').value === 'off';
      if (playback) play(currentTime(),playback.end);
    };
  }
  const slider = el('seek');
  let scrub = null;
  const seekAtPointer = event => {
    const {left, width} = slider.getBoundingClientRect();
    const radius = parseFloat(getComputedStyle(slider).getPropertyValue('--thumb'))/2;
    seek((event.clientX-left-radius)/Math.max(1, width-2*radius)*timelineEnd(), false);
  };
  slider.onpointerdown = event => {
    if (event.button !== 0 || slider.disabled || scrub) return;
    event.preventDefault();
    scrub = {id: event.pointerId, end: playback?.end};
    slider.focus({preventScroll:true});
    slider.setPointerCapture(event.pointerId);
    seekAtPointer(event);
  };
  slider.onpointermove = event => {
    if (scrub?.id === event.pointerId) seekAtPointer(event);
  };
  slider.oninput = () => seek(slider.valueAsNumber);
  const finishScrub = event => {
    if (scrub?.id !== event.pointerId) return;
    if (event.type === 'pointerup') seekAtPointer(event);
    const {end} = scrub;
    scrub = null;
    if (end && position < timelineEnd()-.01) play(position, Math.max(position+.02, end));
  };
  slider.onpointerup = slider.onpointercancel = slider.onlostpointercapture = finishScrub;
  el('rhythmView').onclick = () => setPitchView(false);
  el('pitchView').onclick = () => setPitchView(true);
  // 缩放：横向改时间轴比例，纵向改波形和音符条的高度。
  el('zoomIn').onclick = () => setZoomX(zoomX*1.25);
  el('zoomOut').onclick = () => setZoomX(zoomX/1.25);
  el('heightIn').onclick = () => setZoomY(zoomY+.25);
  el('heightOut').onclick = () => setZoomY(zoomY-.25);
  el('panLeft').onclick = () => pan(-.5);
  el('panRight').onclick = () => pan(.5);
  el('wrapRow').onclick = () => { free = null; draw(); };
  canvas.addEventListener('wheel', event => {
    if (drag || marquee) { event.preventDefault(); return; }
    if (event.ctrlKey || event.metaKey) {
      event.preventDefault();
      setZoomX(zoomX*(event.deltaY < 0 ? 1.25 : .8));
    } else if (event.shiftKey) {
      event.preventDefault();
      setZoomY(zoomY+(event.deltaY < 0 ? .25 : -.25));
    } else if (event.altKey) {
      event.preventDefault();
      pan(event.deltaY < 0 ? -.25 : .25);
    }
  }, {passive:false});
  canvas.addEventListener('dblclick', () => { setZoomX(1); setZoomY(1); });
  // 点空白处定位，音块中间按拖动方向编辑，右边缘专用于调整时值。
  canvas.addEventListener('pointerdown', event => {
    if (busy || drag || marquee || event.button !== 0) return;
    const view = canvasView();
    const x = event.clientX-view.rect.left, y = event.clientY-view.rect.top;
    if (x < view.gutter || y < view.bar || y > view.noteBottom) return;
    const multiple = event.shiftKey || event.ctrlKey || event.metaKey;
    const i = hitNote(x, y, view, !multiple && picked.size < 2);
    if (i < 0) {
      if (multiple) {
        marquee = {pointer: event.pointerId, x0: x, x1: x, y0: view.lanes ? y : view.bar,
                   y1: view.lanes ? y : view.noteBottom};
        canvas.setPointerCapture(event.pointerId);
        draw();
        event.preventDefault();
      }
      return;
    }
    if (multiple) {
      if (picked.has(i)) picked.delete(i); else picked.add(i);
      selected = i;
      row = rowOf[i];
      renderControls();
      event.preventDefault();
      return;
    }
    if (!picked.has(i)) picked.clear();
    stop();
    const note = data.notes[i];
    const indices = picked.size > 1 ? [...picked] : [i];
    const mode = indices.length === 1 && onNoteEdge(note, x, view) ? 'length' : pitchView ? null : 'move';
    drag = {i, mode, before: capture(), indices, visible: new Set(view.indices), lanes: view.lanes,
            edgeX: view.rect.left + timeToX(note.end, view),
            pointer: event.pointerId, x0: event.clientX, y0: event.clientY,
            startTime: view.start, endTime: view.end, width: view.width, start: note.start, end: note.end, moved: false};
    selected = i;
    row = rowOf[i];
    canvas.style.cursor = mode === 'length' ? 'col-resize' : 'grabbing';
    renderSpelling(note);
    syncFields();
    draw();
    canvas.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  canvas.addEventListener('pointermove', event => {
    if (marquee) {
      if (marquee.pointer !== event.pointerId) return;
      const view = canvasView();
      marquee.x1 = clamp(event.clientX-view.rect.left, view.gutter, view.rect.width);
      if (view.lanes) marquee.y1 = clamp(event.clientY-view.rect.top, view.bar, view.noteBottom);
      draw();
      return;
    }
    if (!drag) {
      const view = canvasView(), x = event.clientX-view.rect.left, y = event.clientY-view.rect.top;
      const multiple = event.shiftKey || event.ctrlKey || event.metaKey;
      const i = hitNote(x, y, view, !multiple && picked.size < 2);
      const group = picked.size > 1 && picked.has(i);
      canvas.style.cursor = i < 0 ? 'crosshair' : !group && onNoteEdge(data.notes[i], x, view) ? 'col-resize' : 'grab';
      return;
    }
    if (drag.pointer !== event.pointerId) return;
    const dx = event.clientX-drag.x0, dy = event.clientY-drag.y0;
    if (!drag.moved) {
      const travel = drag.mode ? Math.abs(dx) : Math.max(Math.abs(dx), Math.abs(dy));
      if (travel <= (drag.mode === 'length' ? 1 : 3)) return;
      drag.mode ??= Math.abs(dy) > Math.abs(dx) ? 'pitch' : 'move';
      drag.moved = true;
    }
    const dt = dx / drag.width * (drag.endTime-drag.startTime);
    if (drag.mode === 'pitch') {
      moveNotePitches(drag, dy);
    } else if (drag.mode === 'move') {
      moveNoteTimes(drag, dt);
    } else {
      const n = data.notes[drag.i];
      const hi = data.notes[drag.i+1]?.start ?? data.duration;
      // 按指针指向的拍点收音，抓在把手偏左或偏右时仍能拖到同一条拍线。
      const end = drag.end + (event.clientX-drag.edgeX)/drag.width*(drag.endTime-drag.startTime);
      n.end = roundedEnd(n.start+fitLength(end-n.start, hi-n.start), hi);
    }
    syncFields();
    draw();
  });
  canvas.addEventListener('pointerup', event => {
    if (busy) return;
    const view = canvasView();
    if (marquee) {
      if (marquee.pointer !== event.pointerId) return;
      const m = marquee;
      marquee = null;
      const lo = xToTime(Math.min(m.x0, m.x1), view), hi = xToTime(Math.max(m.x0, m.x1), view);
      const top = Math.min(m.y0, m.y1), bottom = Math.max(m.y0, m.y1);
      const hit = view.indices.filter(i => {
        const n = data.notes[i], y = noteTop(n, view);
        return n.end > lo && n.start < hi && y+view.barHeight > top && y < bottom;
      });
      if (hit.length) {
        hit.forEach(i => picked.add(i));
        selected = hit[0];
        row = rowOf[selected];
      }
      renderControls();
      message(hit.length ? `框选 ${hit.length} 个音。` : '框选范围内没有音。');
      return;
    }
    if (drag) {
      if (drag.pointer !== event.pointerId) return;
      const d = drag;
      drag = null;
      canvas.style.cursor = 'crosshair';
      if (d.moved) {
        try {
          validateNotes();
          const changed = d.indices.some(i => {
            const note = data.notes[i], previous = d.before.notes[i];
            return note.start !== previous.start || note.end !== previous.end || note.pitch !== previous.pitch;
          });
          if (changed) {
            if (d.mode === 'pitch') structureDirty = true;
            invalidateEditedPhrases(d.before);
            history.push(d.before);
            redoStack.length = 0;
            message(d.mode === 'pitch' ? `已调整 ${d.indices.length} 个音的音高，可立即叠听 MIDI。`
                                       : `已调整 ${d.indices.length} 个音的时间，可立即叠听 MIDI。`);
          }
        } catch (error) { restore(d.before); message(error.message); }
      } else {
        choose(d.i, false);
      }
      renderControls();
      return;
    }
    const x = event.clientX-view.rect.left;
    if (x >= view.gutter && !event.shiftKey && !event.ctrlKey && !event.metaKey) seek(xToTime(x, view), false);
  });
  const cancelCanvasDrag = event => {
    if (event.pointerId === drag?.pointer) {
      const before = drag.before;
      drag = null;
      canvas.style.cursor = 'crosshair';
      restore(before);
      renderControls();
    } else if (event.pointerId === marquee?.pointer) {
      marquee = null;
      draw();
    }
  };
  canvas.onpointercancel = canvas.onlostpointercapture = cancelCanvasDrag;
  for (const id of ['bpm','phase','adjustment']) el(id).onchange = () => changeGrid({[id]:el(id).valueAsNumber});
  el('halfBpm').onclick = () => multiplyBpm(.5);
  el('doubleBpm').onclick = () => multiplyBpm(2);
  el('setPhase').onclick = () => changeGrid({phase:round(currentTime())});
  el('earlier').onclick = () => changeGrid({adjustment:round(grid.adjustment-.01)});
  el('later').onclick = () => changeGrid({adjustment:round(grid.adjustment+.01)});
  el('resetOffset').onclick = () => changeGrid({adjustment:0});
  el('snap').onchange = () => draw();
  el('quantize').onclick = quantizePhrase;
  el('applyBeats').onclick = () => edit(() => {
    const beat = 60/grid.bpm;
    const start = grid.phase + el('beatStart').valueAsNumber * beat;
    const end = start + el('beatLength').valueAsNumber * beat;
    const limit = data.notes[selected+1]?.start ?? data.duration;
    Object.assign(data.notes[selected],{start:round(start),end:roundedEnd(end, limit)});
  });
  for (const [id,dir] of [['shiftLeft',-1],['shiftRight',1]]) {
    el(id).onclick = () => edit(() => {
      const n = data.notes[selected], div = Number(el('snap').value);
      const delta = dir*(div ? 60/grid.bpm/div : .01), len = n.end-n.start;
      const lo = data.notes[selected-1]?.end ?? 0;
      const hi = (data.notes[selected+1]?.start ?? data.duration) - len;
      const start = nearestGridInside(n.start+delta,lo,hi);
      Object.assign(n,{start,end:round(start+len)});
    });
  }
  el('confirmRow').onclick = () => {
    if (busy || drag) return;
    const phrase = data.notes[ranges[row][0]].phrase;
    if (confirmed.has(phrase)) {
      edit(() => { confirmed.delete(phrase); calibrated = false; }, `已取消第 ${row+1} 句确认。`);
    } else {
      edit(() => confirmed.add(phrase), `已确认第 ${row+1} 句。`);
    }
  };
  el('insertNote').onclick = insertNote;
  el('saveTemplate').onclick = saveTemplate;
  el('applyTemplate').onclick = applyTemplate;
  el('deleteTemplate').onclick = deleteTemplate;
  renderTemplates(loadTemplates());
  const scheduleAutoSave = () => {
    if (autoSaveTimer) clearInterval(autoSaveTimer);
    const minutes = Number(el('autoSave').value) || 0;
    if (minutes > 0) autoSaveTimer = setInterval(() => {
      if (!busy && dirty()) saveOrExport('/save');
    }, minutes * 60000);
  };
  el('autoSave').onchange = scheduleAutoSave;
  scheduleAutoSave();
  el('calibOn').onclick = () => saveOrExport('/save', true);
  el('calibOff').onclick = () => saveOrExport('/save', false);
  updateCalib();
  el('deleteSel').onclick = deletePicked;
  el('duplicateSel').onclick = duplicatePicked;
  el('undo').onclick = () => {
    if (!history.length) return;
    redoStack.push(capture());
    stop(); structureVersion += 1;
    restore(history.pop()); renderControls(); refreshMidi(); message('已撤销。');
  };
  el('redo').onclick = () => {
    if (!redoStack.length) return;
    history.push(capture());
    stop(); structureVersion += 1;
    restore(redoStack.pop()); renderControls(); refreshMidi(); message('已重做。');
  };
  el('pitchDown').onclick = () => transpose(-1);
  el('pitchUp').onclick = () => transpose(1);
  el('octDown').onclick = () => transpose(-12);
  el('octUp').onclick = () => transpose(12);
  el('noteSpelling').onchange = event => {
    const note = data.notes[selected], label = event.target.value;
    if (busy || drag || picked.size > 1 || !noteSpellings(note.pitch).includes(label)) return;
    edit(() => {
      note.label = label;
      structureDirty = true;
    }, `已改为 ${label}，点「保存校时」生效。`);
  };
  document.addEventListener('keydown',event=>{
    const typing = event.target instanceof Element && event.target.matches('input, select, textarea');
    if (typing) return;
    if (busy || drag || marquee) return;
    if (event.code === 'Delete' || event.code === 'Backspace') {
      event.preventDefault(); deletePicked();
    } else if ((event.ctrlKey || event.metaKey) && event.code === 'KeyC') {
      event.preventDefault(); copySelection();
    } else if ((event.ctrlKey || event.metaKey) && event.code === 'KeyV') {
      event.preventDefault(); pasteClipboard();
    } else if ((event.ctrlKey || event.metaKey) && event.code === 'KeyA') {
      event.preventDefault(); picked = new Set(ranges[row]); draw(); renderControls();
    } else if (event.code === 'Escape') {
      picked.clear(); draw(); renderControls();
    } else if (event.code === 'Space') {
      if (event.target instanceof Element && event.target.matches('button')) return;
      event.preventDefault();
      el('play').onclick();
    }
  });
  el('save').onclick = () => saveOrExport('/save');
  el('midi').onclick = () => saveOrExport('/midi');
  new ResizeObserver(draw).observe(canvas);
  addEventListener('beforeunload', event => {
    if (dirty()) { event.preventDefault(); event.returnValue = ''; }
  });
}

async function loadAudio(path) {
  const response = await fetch(path.slice(1));
  if (!response.ok) throw Error('无法读取试听音频。');
  return context.decodeAudioData(await response.arrayBuffer());
}

async function main() {
  const response = await fetch('project');
  const info = await response.json();
  if (!response.ok) throw Error(info.error);
  ({project:data,token,revision,alignment,origin,has_midi:hasMidi} = info);
  grid = info.grid;
  savedGrid = {...grid};
  calibrated = data.calibrated;
  confirmed = new Set(data.calibrated_phrases);
  for (const tone of info.midi_tones) midiTones.set(tone.program, tone);
  el('midiProgram').replaceChildren(...info.midi_tones.map(tone => new Option(tone.label, tone.program)));
  midiProgram = midiTones.has(data.midi_program) ? data.midi_program : info.default_midi_program;
  baseline = capture();
  rebuildRanges();
  context = new AudioContext();
  setupMixer(info.mixer || {});
  const [backing,original] = await Promise.all([loadAudio('/soundtrack'),
    alignment==='single' ? Promise.resolve(null) : loadAudio('/original')]);
  buffers = {backing,original};
  const [min,max] = overlapBounds();
  if (max-min < .10) {
    grid.adjustment = 0;
    if (overlapBounds()[1] - overlapBounds()[0] < .10) throw Error('自动对齐后没有可试听的重叠段，请核对原曲和伴奏。');
    message('已暂时恢复自动对齐。上次保存的微调超出试听重叠范围。');
  }
  el('track').value = 'original';
  el('track').querySelector('[value="backing"]').disabled = !original;
  el('trackAlignment').hidden = !original;
  el('meta').textContent = (data.original || data.backing).split(/[\\/]/).pop() + ' · 时间显示为成片音轨秒数';
  el('seek').max = timelineEnd();
  el('workspace').disabled = false;
  bind();
  const phrase = Number(new URLSearchParams(location.hash.slice(1)).get('phrase'));
  choose(Math.max(0, data.notes.findIndex(n => n.phrase === phrase)));
}

main().catch(error => message(error.message));

