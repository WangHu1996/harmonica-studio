'use strict';

const el = id => document.getElementById(id);
const canvas = el('fallingNotes');
const keys = [];
const tones = new Map(), attempts = new Map();
const keyLetters = 'DFGHJK';
const keyColors = ['#ff929f', '#ffba75', '#ffe27d', '#6fdcba', '#7ccfff', '#c3a6ff'];
const timingGrades = ['Perfect', 'Good', 'Normal'];
const headWindows = [35, 80, 150];
const tailWindows = [90, 150, 220];
const headWeight = 80, tailWeight = 20, extraPenalty = 5;
const maximumScore = 1_000_000;
const judgementValues = {Perfect: 1, Good: .75, Normal: .5, Miss: 0};
const judgementColors = {Perfect: '#ffe287', Good: '#9deacf', Normal: '#bfceff', Miss: '#ff9da6'};
const ranks = [[.98, 'SSS'], [.95, 'SS'], [.9, 'S'], [.8, 'A'], [.7, 'B'], [.6, 'C'], [0, 'D']];
const scoreFormat = new Intl.NumberFormat('zh-CN');
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
let score, chart, audio, output, backingGain, game, loading = false;
const backingBuffers = new Map();

function status(text) { el('status').textContent = text; }
let recording = null;
function micMode() { return el('inputMode').value === 'mic'; }
function micOffset(notes,frames = []) {
  const setting = el('micOctave').value;
  if (setting !== 'auto') return Number(setting);
  const shift = notes.length ? notes[0].pitch-notes[0].written_pitch : 0;
  return choosePitchOffset(notes,frames,Math.abs(shift) === 12 ? shift : 0);
}

function scoreTake(take) {
  const offset = micOffset(take.notes,take.frames);
  take.micGrade = gradeRecording(take.notes,take.frames,take.speed,offset);
}

function attempt() {
  if (micMode()) return recording?.key === chart?.key ? recording : null;
  return attempts.get(chart?.key);
}

function updateMode() {
  const mic = micMode();
  for (const id of ['keys','keyHud','keyHelp','keyCounts']) el(id).hidden = mic;
  el('micHelp').hidden = el('micHud').hidden = !mic;
  el('octaveControl').hidden = !mic;
  el('begin').textContent = mic ? '开始录音练习' : '开始练习';
  el('replay').textContent = mic ? '回放录音' : '回放我的演奏';
  canvas.setAttribute('aria-label', mic ? '横向口琴简谱与实际吹奏' : '落块练习区，从左到右为 D F G H J K');
  el('timingRules').textContent = mic
    ? '自动模式为整段选择一个吹奏八度。录音后可切换八度重新评分。满分 100，音准占 50%，允许偏差 65 音分。起音占 20%，前后 100 毫秒内满分，至 240 毫秒逐渐扣分。音长占 30%，吹足 70% 至 125% 即得满分。短暂换气可累计，少于 30% 的音按比例降低得分。'
    : `PERFECT / GOOD / NORMAL 的误差上限，起音为 ${headWindows.join(' / ')} ms，收音为 ${tailWindows.join(' / ')} ms。` +
      `句尾最后一个音和至少 ${score.hold_beats} 拍的音需要长按，起音占 ${headWeight}%，松键占 ${tailWeight}%。其他音点按，只判起音。` +
      `漏按和多按会中断连击，每次多按扣一个音满分的 ${extraPenalty}%。`;
}
function clock(run, eventTime = performance.now()) {
  if (run.native) return (run.from ?? 0)+run.native.read()*run.speed;
  // 对准实际播放到的采样位置，供落块和按键共用。
  const stamp = audio.getOutputTimestamp?.();
  const now = stamp?.performanceTime > 0 && audio.state === 'running'
    ? stamp.contextTime + (eventTime-stamp.performanceTime)/1000 : audio.currentTime;
  return (now-run.start)*run.speed;
}
function duration(notes) { return notes.reduce((end, note) => Math.max(end, note.end), 0); }

function timingGrade(delta, windows) {
  const index = windows.findIndex(limit => Math.abs(delta) <= limit);
  return timingGrades[index] ?? 'Miss';
}

function scoreTotal(grading) {
  if (!grading) return 0;
  const points = grading.points - extraPenalty*grading.extra;
  return Math.round(maximumScore*Math.max(0, points)/((headWeight+tailWeight)*grading.heads.length));
}

function renderLiveScore(grading = attempt()?.grading) {
  el('liveScore').textContent = scoreFormat.format(scoreTotal(grading));
  el('liveCombo').textContent = grading?.combo ?? 0;
}

function clearJudgements() {
  for (const id of ['headJudgement', 'tailJudgement']) {
    const display = el(id);
    display.getAnimations().forEach(animation => animation.cancel());
    display.hidden = true;
  }
}

function feedback(run, kind, grade, key, detail) {
  const display = el(`${kind}Judgement`);
  display.getAnimations().forEach(animation => animation.cancel());
  display.dataset.judgement = grade;
  display.firstElementChild.textContent = (kind === 'tail' ? '收音 ' : '') + grade.toUpperCase();
  display.lastElementChild.textContent = detail;
  display.hidden = false;
  const entry = reducedMotion.matches ? {opacity: 1} : {opacity: .55, transform: 'scale(1.12)'};
  const animation = display.animate([entry, {opacity: 1, offset: .17}, {opacity: 1, offset: .68}, {opacity: 0}],
    {duration: kind === 'head' ? 700 : 540});
  animation.onfinish = () => { display.hidden = true; };
  run.grading.flashes[key-1] = {color: judgementColors[grade], until: performance.now()+280};
}

function timingDetail(delta) {
  const ms = Math.round(Math.abs(delta));
  return ms ? `${delta < 0 ? '早' : '晚'} ${ms} ms` : '对拍';
}

function judgeHead(run, index, grade, detail) {
  const grading = run.grading;
  grading.heads[index] = grade;
  grading.counts[grade]++;
  grading.combo = grade === 'Miss' ? 0 : grading.combo+1;
  grading.maxCombo = Math.max(grading.combo, grading.maxCombo);
  const weight = run.notes[index].hold ? headWeight : headWeight+tailWeight;
  grading.points += weight*judgementValues[grade];
  feedback(run, 'head', grade, run.notes[index].key, detail);
  renderLiveScore(grading);
}

function missOverdueHeads(run, time) {
  const grading = run.grading;
  while (grading.nextMiss < run.notes.length) {
    const index = grading.nextMiss;
    if ((time-run.notes[index].start)*1000/run.speed <= headWindows.at(-1)) break;
    grading.nextMiss++;
    if (!grading.heads[index]) judgeHead(run, index, 'Miss', '漏按');
  }
}

function judgeTail(run, held, grade, detail) {
  held.tailJudged = true;
  run.grading.points += tailWeight*judgementValues[grade];
  feedback(run, 'tail', grade, held.played.key, detail);
  renderLiveScore(run.grading);
}

function controls() {
  const locked = loading || !!game || recorderBusy || !!mixPlayer, ready = !!chart;
  refreshRecordingControls(locked);
  el('micOctave').disabled = locked || !ready;
  for (const id of ['begin', 'reference', 'speed', 'phrase', 'lastPhrase', 'midiProgram','inputMode']) el(id).disabled = locked || !ready;
  el('backing').disabled = locked || !ready || !score.has_backing;
  el('backingVolume').disabled = !ready || !score.has_backing || !el('backing').checked;
  const replaying = micMode() && game?.mode === 'replay';
  const canReplay = (!locked || replaying) && !!attempt()?.notes.length;
  el('replay').disabled = !canReplay;
  el('wholeSong').disabled = locked || !ready;
  el('lastTakeRange').hidden = !micMode() || !recording || !!attempt();
  el('lastTakeRange').disabled = locked;
  for (const button of el('rangeTrack').children) button.disabled = locked || !ready;
  if (micMode()) {
    el('replay').textContent = replaying ? '暂停回放' : '回放录音';
    el('replayAll').disabled = el('replaySeek').disabled = !canReplay;
    for (const button of el('recordingTimeline').querySelectorAll('button')) button.disabled = !canReplay;
  }
  el('stop').disabled = !game;
  keys.forEach(button => { button.disabled = game?.mode !== 'practice'; });
}

function chooseRange(wantedEnd = el('lastPhrase').value) {
  const first = el('phrase').selectedIndex;
  const available = first < 0 ? [] : (score?.phrases.slice(first) ?? []);
  el('lastPhrase').replaceChildren(...available.map(({id}, i) => new Option(`第 ${first+i+1} 句`, id)));
  const endIndex = available.findIndex(({id}) => String(id) === wantedEnd);
  el('lastPhrase').selectedIndex = available.length ? Math.max(0, endIndex) : -1;
  const range = available.slice(0, el('lastPhrase').selectedIndex+1);
  if (range.length) {
    const {id, start} = range[0], last = range[range.length-1].id;
    // 各句起点都来自伴奏时间轴。以首句为零后保留后续乐句原有的间隔。
    const notes = range.flatMap((phrase,index) => {
      const offset = phrase.start-start;
      return phrase.notes.map(note => ({...note, phraseNumber:first+index+1, start:note.start+offset, end:note.end+offset}));
    });
    chart = {key:`${id}:${last}`, first:id, last, start, end:duration(notes), notes};
    showRange(first,first+range.length-1);
    const hash = new URLSearchParams({phrase:id});
    el('reviewTab').href = './#'+hash;
    if (last !== id) hash.set('end', last);
    history.replaceState(null, '', '#'+hash);
  } else {
    chart = null;
    el('reviewTab').href = './';
  }
  clearJudgements();
  updateVersions();
  renderLiveScore();
  renderResult();
  draw();
  controls();
}

async function loadScore() {
  const response = await fetch('practice-score');
  const fresh = await response.json();
  if (!response.ok) {
    score = null;
    recording = null;
    attempts.clear();
    el('phrase').replaceChildren();
    chooseRange();
    throw Error(fresh.error);
  }
  if (score?.revision !== fresh.revision) {
    attempts.clear();
    recording = null;
    const selection = new URLSearchParams(location.hash.slice(1));
    const wanted = selection.get('phrase');
    const program = el('midiProgram').value;
    if (!score) {
      el('backing').checked = fresh.has_backing;
      el('backingVolume').value = fresh.backing_level;
    }
    score = fresh;
    NativeAudio.setup(fresh.native_audio,fresh.token);
    album = null;
    backingBuffers.clear();
    updateBackingVolume();
    el('songTitle').textContent = score.title;
    updateMode();
    el('midiProgram').replaceChildren(...score.midi_tones.map(tone => new Option(tone.label, tone.program)));
    if (score.midi_tones.some(tone => String(tone.program) === program)) el('midiProgram').value = program;
    else if (score.midi_tones.some(tone => tone.program === score.midi_program)) el('midiProgram').value = score.midi_program;
    if (!score.has_backing) el('backing').checked = false;
    el('phrase').replaceChildren(...score.phrases.map(({id,notes}, index) =>
      new Option(`第 ${index+1} 句 · ${notes.length} 音`, String(id))));
    buildRangeTrack();
    const singleLink = score.phrases.some(item => String(item.id) === wanted);
    if (singleLink) el('phrase').value = wanted;
    chooseRange(singleLink ? selection.get('end') : String(score.phrases.at(-1)?.id));
    if (micMode() && chart) await refreshAlbum();
  }
  if (!chart) throw Error('这个工程没有可练习的简谱音符。');
}

async function bank(program) {
  if (!tones.has(program)) {
    const loaded = fetch(`midi-tone/${program}`).then(async response => {
      if (!response.ok) throw Error('无法读取练习音色。');
      return audio.decodeAudioData(await response.arrayBuffer());
    }).catch(error => { tones.delete(program); throw error; });
    tones.set(program, loaded);
  }
  return tones.get(program);
}

async function loadBacking(speed) {
  if (micMode() && speed===1 && attempt()?.saved) {
    await ensureStudioAudio();
    return studioBacking();
  }
  const path = micMode() && speed !== 1 ? 'soundtrack-'+speed*100 : 'soundtrack';
  if (!backingBuffers.has(path)) {
    const pending = fetch(path).then(async response => {
      if (!response.ok) throw Error('无法读取伴奏音轨。');
      return audio.decodeAudioData(await response.arrayBuffer());
    }).catch(error => { backingBuffers.delete(path); throw error; });
    backingBuffers.set(path, pending);
  }
  return backingBuffers.get(path);
}

function startBacking(run, buffer) {
  // 伴奏使用校准工程中的绝对时间。乐句音符则以首音为零，两者共享同一个播放时钟。
  const offset = Math.max(0, run.chart.start + (run.from ?? Math.min(0, run.notes[0].start)));
  const stretch = micMode() ? run.speed : 1;
  const end = Math.min(buffer.duration*stretch, run.chart.start + run.end);
  if (end <= offset) return;
  const track = audio.createBufferSource();
  track.buffer = buffer;
  track.playbackRate.value = run.speed/stretch;
  track.connect(backingGain);
  track.start(run.start + (offset-run.chart.start)/run.speed, offset/stretch, (end-offset)/stretch);
  run.nodes.push(track);
}

function updateBackingVolume() {
  const level = Number(el('backingVolume').value);
  el('backingLevel').value = level+'%';
  game?.native?.gains({backing:level/100});
  if (backingGain) backingGain.gain.setTargetAtTime(level/100, audio.currentTime, .015);
}

function clickAt(time, strong) {
  const oscillator = audio.createOscillator(), gain = audio.createGain();
  oscillator.frequency.value = strong ? 1175 : 880;
  gain.gain.setValueAtTime(.14, time);
  gain.gain.exponentialRampToValueAtTime(.001, time+.055);
  oscillator.connect(gain).connect(output);
  oscillator.start(time);
  oscillator.stop(time+.06);
  return oscillator;
}

async function start(mode, from, until) {
  if (game || loading || !chart || recorderBusy || mixPlayer) return;
  loading = true;
  controls();
  status('正在准备音频…');
  let microphone;
  try {
    if (!audio) {
      audio = new AudioContext();
      output = audio.createDynamicsCompressor();
      output.connect(audio.destination);
      backingGain = audio.createGain();
      backingGain.connect(output);
      updateBackingVolume();
    }
    await Promise.all([audio.resume(), loadScore()]);
    const last = attempt();
    if (mode === 'replay' && !last?.notes.length) {
      status('请先完成一次练习。');
      return;
    }
    const tone = score.midi_tones.find(tone => tone.program === Number(el('midiProgram').value));
    const speed = mode === 'replay' ? last.speed : Number(el('speed').value);
    const notes = mode === 'replay' ? last.notes : chart.notes;
    const practicing = mode === 'practice' || mode === 'record';
    const lead = practicing ? 3*score.beat : Math.max(0, -notes[0].start);
    const end = mode === 'replay' && micMode() ? until ?? last.end : Math.max(chart.end, duration(notes));
    const offset = micMode() ? last?.micGrade.offset ?? micOffset(notes) : 0;
    // 练习倒数、键盘和采集共用声卡时钟。浏览器后端保留原练习逻辑。
    let native = null;
    const saved = mode==='replay' && micMode() && last.saved && speed===1;
    const device = mode==='record' && hardware.length ? hardwareConfig() : null;
    const delay = device ? el('recDelay').valueAsNumber/1000 : 0;
    if (practicing && (mode==='practice' || device)) {
      const finish = end+(.45+Math.max(0,delay))*speed;
      native = await NativeAudio.play({
        scene:device?'microphone':'keyboard',start:-lead,end:finish,speed,offset:chart.start,
        layer:el('backing').checked?'backing':'off',gains:{backing:Number(el('backingVolume').value)/100},
        program:tone.program,preserve:!!device,beat:score.beat,device,fx:device?liveFx():null
      },(finish+lead)/speed);
      if (native) from = -lead;
    } else if (saved || mode==='reference' || (mode==='replay' && !micMode())) {
      const begin = from ?? -lead;
      native = await NativeAudio.play({
        scene:saved?'take':'reference',start:begin,end,speed,offset:chart.start,
        layer:el('backing').checked?'backing':'off',gains:{backing:Number(el('backingVolume').value)/100},
        program:tone.program,preserve:micMode(),revision:score.revision,...recRange(),take:last?.saved,
        notes:saved ? [] : notes.map(n=>({start:n.start,end:n.end,pitch:micMode()?n.written_pitch+offset:n.pitch}))
      },(end-begin)/speed);
      if (native) from = begin;
    }
    const [sample, backing] = native ? [null,null] : await Promise.all([
      tone.synth || (micMode() && mode !== 'reference') ? null : bank(tone.program),
      el('backing').checked ? loadBacking(speed) : null
    ]);
    if (!native && mode === 'record') {
      status('正在连接麦克风，请允许访问…');
      microphone = await openMicrophone(audio);
    }
    game = {mode, chart, notes, native, speed, offset, from, start:audio.currentTime+.08+(lead-(from ?? 0))/speed, sample, tone, end,
            deadline:end+(practicing ? .45 : .06)*speed,
            nodes:[], held:new Map(), recorded:[], frame:null};
    clearJudgements();
    if (native && !practicing) {
      game.frame = requestAnimationFrame(step);
      return;
    }
    if (backing) startBacking(game, backing);
    if (practicing) {
      if (native && device) {
        beginNativePractice(game,device.rate,delay);
      } else if (microphone) {
        beginRecording(game, audio, microphone);
      } else {
        game.grading = {heads: Array(notes.length).fill(null), nextMiss: 0,
          counts: {Perfect: 0, Good: 0, Normal: 0, Miss: 0}, points: 0, extra: 0, combo: 0, maxCombo: 0, flashes: []};
        renderLiveScore(game.grading);
      }
      el('results').hidden = true;
      if (!native) for (let beat = 3; beat > 0; beat--) game.nodes.push(clickAt(game.start-beat*score.beat/speed, beat === 3));
      canvas.focus({preventScroll:true});
    } else if (mode === 'replay' && micMode()) {
      const source = audio.createBufferSource();
      source.buffer = last.buffer;
      source.connect(output);
      const begin = from ?? 0;
      source.start(game.start+begin/speed, begin/speed, (end-begin)/speed);
      game.nodes.push(source);
    } else {
      for (const note of notes) {
        const voice = startMidiVoice(audio, output, tone, sample, micMode() ? note.written_pitch+offset : note.pitch,
          game.start + note.start/speed, (note.end-note.start)/speed, 0, micMode() ? 1 : speed);
        if (voice) game.nodes.push(...voice.sources);
      }
    }
    game.frame = requestAnimationFrame(step);
  } catch (error) {
    if (!game?.capture) microphone?.close();
    stop();
    status(error.message);
  } finally {
    loading = false;
    controls();
  }
}

function press(key, eventTime) {
  const run = game;
  if (run?.mode !== 'practice' || run.held.has(key)) return;
  const time = clock(run, eventTime), window = headWindows.at(-1);
  if (time*1000/run.speed < -window || time >= run.deadline) return;
  missOverdueHeads(run, time);
  let hit = -1, best = Infinity;
  let sameKey, nearest = Infinity;
  run.chart.notes.forEach((note, index) => {
    if (note.key !== key) return;
    const error = Math.abs((time-note.start)*1000/run.speed);
    if (error < nearest) { sameKey = note; nearest = error; }
    if (!run.grading.heads[index] && error <= window && error < best) { hit = index; best = error; }
  });
  if (hit >= 0) {
    const delta = (time-run.notes[hit].start)*1000/run.speed;
    judgeHead(run, hit, timingGrade(delta, headWindows), timingDetail(delta));
  } else {
    run.grading.extra++;
    run.grading.combo = 0;
    feedback(run, 'head', 'Miss', key, '多按');
    renderLiveScore(run.grading);
  }
  const target = run.notes[hit] ?? sameKey ?? run.notes[0];
  const {pitch, label} = target;
  const voice = run.native ? run.native.key(key,pitch) : startMidiVoice(audio, output, run.tone, run.sample, pitch, audio.currentTime, Infinity, 0, run.speed);
  const played = {key, pitch, label, start:time, end:time, hit, hold:hit >= 0 && target.hold};
  run.recorded.push(played);
  run.held.set(key, {played, voice});
  keys[key-1].setAttribute('aria-pressed', 'true');
}

function release(key, eventTime, scoreRelease = true) {
  const run = game, held = run?.held.get(key);
  if (!held) return;
  held.played.end = Math.max(held.played.start, clock(run, eventTime));
  held.voice?.release();
  run.held.delete(key);
  keys[key-1].setAttribute('aria-pressed', 'false');
  if (scoreRelease && !held.tailJudged && held.played.hold) {
    const delta = (held.played.end-run.notes[held.played.hit].end)*1000/run.speed;
    judgeTail(run, held, timingGrade(delta, tailWindows), timingDetail(delta));
  }
}

function stop(completed = false) {
  if (!game) return;
  const run = game;
  if (run.mode === 'replay' && micMode()) {
    positionReplay(completed ? run.end : Math.max(run.from ?? 0,clock(run)));
  }
  for (const key of run.held.keys()) release(key, undefined, false);
  run.native?.stop();
  cancelAnimationFrame(run.frame);
  run.nodes.forEach(node => node.stop());
  game = null;
  let recordingStatus;
  if (run.capture) {
    const {microphone, frames, buffer, written} = run.capture;
    microphone.close();
    el('micLevel').value = 0;
    el('micPitch').textContent = '—';
    const end = written / buffer.sampleRate * run.speed;
    if (end > 0) {
      const notes = run.notes.filter(n => n.start < end);
      recording = {key:run.chart.key, first:run.chart.first, last:run.chart.last, buffer, frames, speed:run.speed, end, notes};
      scoreTake(recording);
      recordingStatus = frames.some(frame => frame.pitch != null)
        ? '录音已结束，可回放本次吹奏。' : '未检测到稳定音高，请检查麦克风输入电平。';
    } else if (completed) {
      recordingStatus = '未收到麦克风数据，请检查系统录音设备。';
    }
  }
  if (completed && run.mode === 'practice') {
    attempts.set(run.chart.key, {notes:run.recorded, speed:run.speed, grading:run.grading});
  }
  if (!completed) clearJudgements();
  renderLiveScore();
  renderResult();
  status(recordingStatus ?? (completed && run.mode === 'practice' ? '练习完成。' : completed ? '播放完成。' : '已停止。'));
  controls();
  draw();
}

function step() {
  if (!game) return;
  const time = clock(game);
  if (game.mode === 'practice') {
    missOverdueHeads(game, time);
    for (const held of game.held.values()) {
      if (held.tailJudged || !held.played.hold) continue;
      const delta = (time-game.notes[held.played.hit].end)*1000/game.speed;
      if (delta > tailWindows.at(-1)) judgeTail(game, held, 'Miss', '松键过晚');
    }
  }
  if (game.native ? game.native.finished : time >= game.deadline) { stop(true); return; }
  if (game.mode === 'replay' && micMode()) positionReplay(Math.max(game.from ?? 0,Math.min(time,game.end)));
  if (game.mode === 'practice' || game.mode === 'record') {
    const prompt = game.mode === 'record' ? '录音中 · 跟随金线吹奏' : '跟着落块按键';
    const text = time < 0 ? `倒数 ${Math.min(3, Math.ceil(-time/score.beat))}` : prompt;
    if (el('status').textContent !== text) status(text);
  } else {
    const text = game.mode === 'reference' ? '正在播放基准' : '正在回放我的演奏';
    if (el('status').textContent !== text) status(text);
  }
  draw();
  if (game.mode !== 'practice' && game.mode !== 'record') drawComparison();
  game.frame = requestAnimationFrame(step);
}

const {surface} = Timeline;

function comparisonView(take,width) {
  const start = Math.min(0, take.notes[0]?.start ?? 0);
  const end = take.micGrade ? take.end : Math.max(duration(take.notes), chart.end, .1);
  return {start,end,gutter:comparisonLeft,width:Math.max(1,width-comparisonLeft-comparisonRight)};
}

function draw() {
  if (nativeSession) return;
  const {paint, width, height} = surface(canvas);
  if (micMode()) {
    const frames = game?.capture?.frames ?? (game?.mode === 'reference' ? [] : attempt()?.frames ?? []);
    const offset = game?.capture?.offset ?? game?.offset ?? attempt()?.micGrade.offset ?? micOffset(chart?.notes ?? []);
    const position = game ? clock(game) : attempt() ? replayPosition : 0;
    drawRecording(paint,width,height,chart?.notes ?? [],position,frames,score?.beat ?? .5,offset);
    return;
  }
  const lane = width/keyLetters.length, line = height-31;
  const time = game ? clock(game) : -1.25, scale = (line-12)/(2.1*(game?.speed || 1));
  const flashes = game?.grading?.flashes, now = performance.now();
  for (let i = 0; i < keyLetters.length; i++) {
    paint.fillStyle = game?.held.has(i+1) ? '#2c5659' : i%2 ? '#203a44' : '#1b323b';
    paint.fillRect(i*lane,0,lane,height);
    paint.fillStyle = '#455f68';
    paint.fillRect(i*lane,0,i === keyLetters.length/2 ? 3 : 1,height);
    const flash = flashes?.[i];
    if (flash?.until > now) {
      paint.fillStyle = flash.color;
      paint.globalAlpha = .58*(flash.until-now)/280;
      paint.fillRect(i*lane+1,line-13,lane-1,height-line+13);
      paint.globalAlpha = 1;
    }
  }
  paint.save();
  paint.beginPath(); paint.rect(0,0,width,line+7); paint.clip();
  const notes = game?.notes ?? chart?.notes ?? [];
  for (const [i,note] of notes.entries()) {
    const bottom = line-(note.start-time)*scale;
    const length = Math.max(3, (note.end-note.start)*scale);
    // 同轨连打时给两个短块留出间隙，长按的白色尾线仍对应真实松键时间。
    const next = notes[i+1];
    const space = next?.key === note.key ? (next.start-note.start)*scale - 3 : Infinity;
    const height = note.hold ? length : Math.max(2, Math.min(20, length, space));
    const top = bottom-height;
    if (bottom < 0 || top > line+7) continue;
    const x = (note.key-1)*lane+6, blockWidth = Math.max(2,lane-12);
    const grade = game?.grading?.heads[i];
    paint.globalAlpha = grade === 'Miss' ? .45 : 1;
    paint.fillStyle = keyColors[note.key-1];
    paint.fillRect(x, top, blockWidth, height);
    if (note.hold) {
      paint.fillStyle = '#eff5f4';
      paint.fillRect(x, top, blockWidth, 2);
    }
    if (height > 15) {
      paint.fillStyle = '#112d36'; paint.font = 'bold 13px sans-serif'; paint.textAlign = 'center';
      paint.fillText(note.label, x+(lane-12)/2, bottom-4, Math.max(1,lane-16));
    }
    paint.globalAlpha = 1;
  }
  paint.restore();
  paint.fillStyle = '#f4d47a'; paint.fillRect(0,line,width,2);
}

function drawComparison() {
  const last = attempt(), target = chart;
  if (!last || !target) return;
  const {paint, width} = surface(el('comparison'));
  const view = comparisonView(last,width);
  const end = view.end;
  const x = t => Timeline.timeToX(t,view);
  for (const [label, notes, top] of [['基准',target.notes,15], ['我的演奏',last.notes,52]]) {
    paint.font = '13px sans-serif'; paint.fillStyle = '#24434f';
    paint.fillText(label,9,top+15);
    if (last.micGrade && notes === last.notes) {
      for (const frame of last.frames) {
        if (frame.pitch == null || frame.time < 0) continue;
        paint.fillStyle = frame.match ? '#227c68' : '#bf622c';
        paint.fillRect(x(frame.time),top,Math.max(1,x(frame.time+frame.length)-x(frame.time)),20);
      }
      continue;
    }
    for (const note of notes) {
      if (note.start >= end) break;
      paint.fillStyle = last.micGrade ? '#7096a6' : keyColors[note.key-1];
      paint.fillRect(x(note.start),top,Math.max(2,x(Math.min(end,note.end))-x(note.start)),20);
    }
  }
  paint.fillStyle = '#617a84'; paint.fillRect(x(0),7,1,72);
  if (last.micGrade || (game && game.mode !== 'practice')) {
    paint.fillStyle = '#c56933';
    paint.fillRect(x(last.micGrade && game?.mode !== 'reference' ? replayPosition : clock(game)),7,2,72);
  }
}

function renderResult() {
  const last = attempt();
  showReplayTimeline(last?.micGrade ? last : null);
  el('comparison').dataset.seekable = !!last?.micGrade;
  el('results').hidden = !last;
  if (!last) return;
  if (last.micGrade) {
    const {total,hits,results} = last.micGrade;
    const [,rank] = ranks.find(([minimum]) => total >= minimum*100);
    el('resultRank').textContent = rank;
    el('resultRank').dataset.tier = rank.startsWith('S') ? 'top' : '';
    el('resultScore').textContent = total+' / 100';
    el('summary').textContent = `${octaveName(last.micGrade.offset)} · 音准命中 ${hits} / ${results.length} · 音长达标 ${results.filter(r => r.coverage >= .7 && r.coverage <= 1.25).length} / ${results.length}`;
    const tips = [];
    for (const [i,result] of results.entries()) {
      if (tips.length >= 5) break;
      const label = `第 ${i+1} 音（${last.notes[i].label}）`;
      if (!result.correct) {
        const target = pitchText(last.notes[i].written_pitch+last.micGrade.offset);
        tips.push(label + (result.voiced ? `目标 ${target}，主要识别为 ${pitchText(result.detected)}。` : '未检测到吹奏。'));
      }
      else if (result.connected) tips.push(label + '与前一个同音连在一起，试着轻吐一下重新起音。');
      else if (result.coverage < .7) tips.push(label + `有效音长约 ${Math.round(result.coverage*100)}%，可以多保持一会儿。`);
      else if (result.coverage > 1.25) tips.push(label + '收音偏晚。');
      else if (result.onset > .1) tips.push(label + '起音偏' + timingDetail((result.first-last.notes[i].start)*1000/last.speed) + '。');
    }
    el('suggestions').replaceChildren(...tips.map(text => {
      const item = document.createElement('li');
      item.textContent = text;
      return item;
    }));
    drawComparison();
    return;
  }
  const target = chart.notes, suggestions = [];
  const {counts, extra, maxCombo} = last.grading, missed = counts.Miss;
  const total = scoreTotal(last.grading);
  const [, rank] = ranks.find(([minimum]) => total >= minimum*maximumScore);
  el('resultRank').textContent = rank;
  el('resultRank').dataset.tier = rank.startsWith('S') ? 'top' : '';
  el('resultScore').textContent = scoreFormat.format(total);
  el('summary').textContent = `命中 ${target.length-missed} / ${target.length} · 多按 ${extra} · 最高连击 ${maxCombo}`;
  for (const [grade, count] of Object.entries(counts)) el(`count${grade}`).textContent = count;
  const issues = [];
  for (const note of last.notes) {
    if (note.hit < 0) continue;
    const reference = target[note.hit];
    const onset = (note.start-reference.start)*1000/last.speed;
    const offset = (note.end-reference.end)*1000/last.speed;
    if (Math.abs(onset) > headWindows[0]) issues.push([Math.abs(onset), `第 ${note.hit+1} 音起音偏${timingDetail(onset)}。`]);
    if (reference.hold && Math.abs(offset) > tailWindows[0]) {
      issues.push([Math.abs(offset), `第 ${note.hit+1} 音松键偏${timingDetail(offset)}。`]);
    }
  }
  if (missed) suggestions.push(`有 ${missed} 个音未命中，可先听基准，或降速再练。`);
  suggestions.push(...issues.sort((a,b) => b[0]-a[0]).slice(0,4).map(issue => issue[1]));
  if (extra) suggestions.push(`有 ${extra} 次额外按键，留意落块所在轨道和到线时机。`);
  if (!suggestions.length) suggestions.push(target.some(note => note.hold)
    ? '起音和长音松键都在 PERFECT 范围内。' : '起音都在 PERFECT 范围内。');
  el('suggestions').replaceChildren(...suggestions.map(text => {
    const item = document.createElement('li'); item.textContent = text; return item;
  }));
  drawComparison();
}

for (let key = 1; key <= keyLetters.length; key++) {
  const button = document.createElement('button');
  const letter = keyLetters[key-1];
  button.textContent = letter;
  button.style.setProperty('--key-color', keyColors[key-1]);
  button.setAttribute('aria-label', `${letter} 键`);
  button.disabled = true;
  button.setAttribute('aria-pressed', 'false');
  button.onpointerdown = event => {
    if (event.button !== 0) return;
    button.setPointerCapture(event.pointerId);
    press(key, event.timeStamp);
  };
  button.onpointerup = button.onpointercancel = button.onlostpointercapture = event => release(key, event.timeStamp);
  el('keys').append(button);
  keys.push(button);
}

function keyboardKey(event) {
  return event.code.startsWith('Key') && event.code.length === 4 ? keyLetters.indexOf(event.code[3])+1 : 0;
}
document.addEventListener('keydown', event => {
  if (game?.mode !== 'practice' || event.ctrlKey || event.metaKey || event.altKey) return;
  const key = keyboardKey(event);
  if (key) { event.preventDefault(); if (!event.repeat) press(key, event.timeStamp); }
});
document.addEventListener('keyup', event => { const key = keyboardKey(event); if (key) release(key, event.timeStamp); });
window.addEventListener('blur', () => { for (const key of game?.held.keys() ?? []) release(key); });
el('phrase').onchange = () => chooseRange(chart?.first === chart?.last ? '' : el('lastPhrase').value);
el('lastPhrase').onchange = () => chooseRange();
el('backing').onchange = controls;
el('backingVolume').oninput = updateBackingVolume;
el('micOctave').onchange = () => {
  if (recording) scoreTake(recording);
  renderResult();
  draw();
  status(attempt() ? '已按所选八度重新评分。' : '已更新参考音高。');
};
el('inputMode').onchange = () => {
  updateMode();
  chooseRange();
  if (micMode() && !album) studioAction(openRecorder);
  status(micMode() ? '点击「开始录音练习」连接麦克风。' : '跟着落块按键。');
};
el('begin').onclick = () => start(micMode() ? 'record' : 'practice');
el('reference').onclick = () => start('reference');
bindTimelines();
bindRecorder();
el('lastTakeRange').onclick = () => {
  el('phrase').value = recording.first;
  chooseRange(String(recording.last));
};
el('replay').onclick = () => {
  if (!micMode()) return start('replay');
  if (game?.mode === 'replay') return stop();
  playClip(replayPosition >= recording.end-.001 ? 0 : replayPosition, recording.end);
};
el('stop').onclick = () => stop();
window.addEventListener('pagehide', () => {
  if (game?.capture) game.capture.microphone.close();
});
new ResizeObserver(() => { draw(); drawComparison(); }).observe(canvas);
loadScore().then(() => status('选好起始乐句、结束乐句和速度，开始练习。')).catch(error => status(error.message));
