'use strict';

const el = id => document.getElementById(id);
const canvas = el('fallingNotes');
const keys = [];
const sessionHistory = new PracticeSession.History();
const tones = new Map(), attempts = new Map();
// 练习评分规则（时间窗、得分、等级、键位）见 frontend/practice-rules.ts → practice-rules.js。
const {keyLetters, keyColors, timingGrades, headWindows, tailWindows, headWeight,
  tailWeight, extraPenalty, maximumScore, judgementValues, judgementColors} = PracticeRules;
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
  el('laneGuide').hidden = el('octaveControl').hidden = !mic;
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
  if (run.native) {
    // 按事件发生时刻判定。主线程忙碌延迟派发键盘事件时，绘图时钟仍独立前进。
    const delay = Math.max(0,performance.now()-eventTime)/1000;
    return (run.from ?? 0)+Math.max(0,run.native.read()-delay)*run.speed;
  }
  // 对准实际播放到的采样位置，供落块和按键共用。
  const stamp = audio.getOutputTimestamp?.();
  const now = stamp?.performanceTime > 0 && audio.state === 'running'
    ? stamp.contextTime + (eventTime-stamp.performanceTime)/1000 : audio.currentTime;
  return (now-run.start)*run.speed;
}
function duration(notes) { return PracticeRules.duration(notes); }

function timingGrade(delta, windows) {
  return PracticeRules.timingGrade(delta, windows);
}

function scoreTotal(grading) {
  return PracticeRules.scoreTotal(grading);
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

function timingDetail(delta) {
  return PracticeRules.timingDetail(delta);
}

function judgeHead(run, index, grade, detail, time) {
  const grading = run.grading;
  PracticeRules.applyHead(grading, run.notes, index, grade);
  run.journal.emit(time, {kind:'head', index, grade, detail, key:run.notes[index].key});
  renderLiveScore(grading);
}

function missOverdueHeads(run, time) {
  for (const index of PracticeRules.overdueHeads(run.grading, run.notes, time, run.speed))
    judgeHead(run, index, 'Miss', '漏按', time);
}

function judgeTail(run, held, grade, detail, time) {
  held.tailJudged = true;
  run.journal.emit(time, {kind:"tail", index:held.played.hit, grade, detail, key:held.played.key});
  PracticeRules.applyTail(run.grading, grade);
  renderLiveScore(run.grading);
}

function controls() {
  const locked = loading || !!game || recorderBusy || !!mixPlayer, ready = !!chart;
  PracticeArchive.controls(locked || !ready);
  refreshRecordingControls(locked || PracticeArchive.busy);
  el('micOctave').disabled = locked || !ready;
  for (const id of ['begin', 'reference', 'speed', 'phrase', 'lastPhrase', 'midiProgram','inputMode']) el(id).disabled = locked || PracticeArchive.busy || !ready;
  el('backing').disabled = locked || !ready || !score.has_backing;
  el('backingVolume').disabled = !ready || !score.has_backing || !el('backing').checked;
  const replaying = micMode() && game?.mode === 'replay';
  const canReplay = (!locked || replaying) && !!attempt()?.notes.length;
  el('replay').disabled = !canReplay;
  el('wholeSong').disabled = locked || PracticeArchive.busy || !ready;
  el('lastTakeRange').hidden = !micMode() || !recording || !!attempt();
  el('lastTakeRange').disabled = locked;
  for (const button of el('rangeTrack').children) button.disabled = locked || PracticeArchive.busy || !ready;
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
  PracticeArchive.reset();
  PracticeArchive.render();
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
    sessionHistory.clear();
    el('phrase').replaceChildren();
    chooseRange();
    throw Error(fresh.error);
  }
  if (score?.revision !== fresh.revision) {
    attempts.clear();
    sessionHistory.clear();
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
    PracticeArchive.refresh();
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
  const path = PracticeSession.backingPath(speed);
  for (const key of backingBuffers.keys()) {
    if (key.startsWith('soundtrack-') && key !== path) backingBuffers.delete(key);
  }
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
  const stretch = run.speed;
  const end = Math.min(buffer.duration*stretch, run.chart.start + run.end);
  if (end <= offset) return;
  const track = audio.createBufferSource();
  track.buffer = buffer;
  // 伴奏已经离线保调变速，声卡始终按原采样率播放。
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

// 历史只读回放。使用独立快照，不覆盖最近一次可转正式版本的临时录音。
async function startArchive(item, from) {
  const {session, targets, end} = item, speed = session.speed;
  const mic = session.input === 'microphone';
  const tone = score.midi_tones.find(t=>t.program===item.program) ?? score.midi_tones[0];
  const [sample,backing] = await Promise.all([
    mic || tone.synth ? null : bank(tone.program),
    el('backing').checked && session.revision===score.revision ? loadBacking(speed) : null
  ]);
  const begin = from===0 && !mic ? Math.min(0,item.notes[0]?.start ?? 0) : from;
  const run = game = {mode:'archive', archive:item, speed, notes:targets, from:begin, end,
    chart:{start:session.origin}, start:audio.currentTime+.08-begin/speed,
    deadline:end+.05*speed, nodes:[], held:new Map(), flashes:[], offset:item.offset};
  clearJudgements();
  if (backing) startBacking(run,backing);
  if (mic && item.buffer) {
    const source = audio.createBufferSource();
    source.buffer=item.buffer;
    source.connect(output);
    source.start(run.start+begin/speed,begin/speed);
    run.nodes.push(source);
  } else if (!mic) {
    run.replayEvents=session.events;
    run.replayCursor=begin;
    for (const n of item.notes) {
      if (n.end<=begin) continue;
      const t = Math.max(n.start,begin);
      const voice=startMidiVoice(audio,output,tone,sample,n.pitch,run.start+t/speed,(n.end-t)/speed,(t-n.start)/speed);
      if (voice) run.nodes.push(...voice.sources);
    }
  }
  run.frame=requestAnimationFrame(step);
}

async function start(mode, from, until, archive) {
  if (PracticeArchive.busy && !archive) return;
  if (game || loading || !chart || recorderBusy || mixPlayer) return;
  stopRecovery();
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
    if (archive) {
      await audio.resume();
      await startArchive(archive,from);
      return;
    }
    PracticeArchive.reset();
    await Promise.all([audio.resume(), loadScore()]);
    const last = attempt();
    if (mode === 'replay' && !last?.notes.length) {
      status('请先完成一次练习。');
      return;
    }
    const tone = score.midi_tones.find(tone => tone.program === Number(el('midiProgram').value));
    const speed = mode === 'replay' ? last.speed : PracticeSession.speedOf(el('speed').valueAsNumber);
    const notes = mode === 'replay' ? last.notes : chart.notes;
    const practicing = mode === 'practice' || mode === 'record';
    const lead = practicing ? 3*score.beat : Math.max(0, -notes[0].start);
    const end = mode === 'replay' && micMode() ? until ?? last.end : Math.max(chart.end, duration(notes));
    const offset = micMode() ? (mode==="replay" ? last.micGrade.offset : micOffset(notes)) : 0;
    // 练习倒数、键盘和采集共用声卡时钟。浏览器后端保留原练习逻辑。
    let native = null;
    const temporary = mode==='replay' && micMode() && !last.saved && last.temporary;
    const saved = mode==='replay' && micMode() && last.saved && speed===1;
    const device = mode==='record' && hardware.length ? hardwareConfig() : null;
    const delay = device ? el('recDelay').valueAsNumber/1000 : 0;
    if (practicing && (mode==='practice' || device)) {
      const finish = end+(.45+Math.max(0,delay))*speed;
      native = await NativeAudio.play({
        scene:device?'microphone':'keyboard',start:-lead,end:finish,speed,offset:chart.start,
        layer:el('backing').checked?'backing':'off',gains:{backing:Number(el('backingVolume').value)/100},
        program:tone.program,beat:score.beat,device,delay,fx:device?liveFx():null
      },(finish+lead)/speed);
      if (native) from = -lead;
    } else if (saved || temporary || mode==='reference' || (mode==='replay' && !micMode())) {
      const begin = from ?? -lead;
      native = await NativeAudio.play({
        scene:temporary?'practice_take':saved?'take':'reference',temporary,start:begin,end,speed,offset:chart.start,
        layer:el('backing').checked?'backing':'off',gains:{backing:Number(el('backingVolume').value)/100},
        program:tone.program,revision:score.revision,...recRange(),take:last?.saved,
        notes:saved || temporary ? [] : notes.map(n=>({start:n.start,end:n.end,pitch:micMode()?n.written_pitch+offset:n.pitch}))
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
    if (!native && micMode() && mode==='replay' && !last.buffer) {
      await ensureStudioAudio();
      last.buffer = temporary ? await recordRequest('practice_audio',{temporary})
                              : await recordRequest('play',{take:last.saved});
    }
    game = {mode, chart, notes, native, speed, offset, from, start:audio.currentTime+.08+(lead-(from ?? 0))/speed, sample, tone, end,
            deadline:end+(practicing ? .45 : .06)*speed,
            nodes:[], flashes:[], held:new Map(), recorded:[], frame:null};
    clearJudgements();
    if (mode === 'replay' && !micMode() && last.session) {
      game.replayEvents = last.session.events;
      game.replayCursor = -Infinity;
    }
    if (native && !practicing) {
      game.frame = requestAnimationFrame(step);
      return;
    }
    if (backing) startBacking(game, backing);
    if (practicing) {
      game.journal = new PracticeSession.Journal({revision:score.revision, range:chart.key,
        input:mode === 'record' ? 'microphone' : 'keyboard', speed, origin:chart.start});
      if (native && device) {
        beginNativePractice(game,device.rate);
      } else if (microphone) {
        beginRecording(game, audio, microphone);
      } else {
        const run = game;
        run.journal.subscribe(event => showJudgement(run,event));
        game.grading = {heads: Array(notes.length).fill(null), nextMiss: 0,
          counts: {Perfect: 0, Good: 0, Normal: 0, Miss: 0}, points: 0, extra: 0, combo: 0, maxCombo: 0};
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
          game.start + note.start/speed, (note.end-note.start)/speed, 0);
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
  const time = clock(run, eventTime);
  // 判定规则（时间窗、命中/多按、同键最近音）在 frontend/practice-rules.ts；这里只做副作用。
  if (!PracticeRules.pressAllowed(time, run.speed, run.deadline)) return;
  missOverdueHeads(run, time);
  const decision = PracticeRules.pressDecision(run.chart.notes, run.grading, key, time, run.speed);
  run.journal.emit(time, {kind:'press',key,index:decision.hit,pitch:run.notes[decision.target].pitch});
  if (decision.hit >= 0) {
    judgeHead(run, decision.hit, decision.grade, decision.detail, time);
  } else {
    run.grading.extra++;
    run.grading.combo = 0;
    run.journal.emit(time, {kind:'head',key,index:-1,grade:'Miss',detail:'多按'});
    renderLiveScore(run.grading);
  }
  const target = run.notes[decision.target];
  const {pitch, label} = target;
  const voice = run.native ? run.native.key(key,pitch) : startMidiVoice(audio, output, run.tone, run.sample, pitch, audio.currentTime, Infinity);
  const played = {key, pitch, label, start:time, end:time, hit:decision.hit, hold:decision.hit >= 0 && target.hold};
  run.recorded.push(played);
  run.held.set(key, {played, voice});
  keys[key-1].setAttribute('aria-pressed', 'true');
}

function release(key, eventTime, scoreRelease = true) {
  const run = game, held = run?.held.get(key);
  if (!held) return;
  held.played.end = Math.max(held.played.start, clock(run, eventTime));
  run.journal.emit(held.played.end, {kind:'release',key,index:held.played.hit,pitch:held.played.pitch});
  held.voice?.release();
  run.held.delete(key);
  keys[key-1].setAttribute('aria-pressed', 'false');
  if (scoreRelease && !held.tailJudged && held.played.hold) {
    const tail = PracticeRules.tailDecision(held.played, run.notes, run.speed);
    judgeTail(run, held, tail.grade, tail.detail, held.played.end);
  }
}

async function stop(completed = false) {
  if (!game || game.stopping) return;
  const run = game;
  if (run.native && run.capture && !run.native.finished) {
    run.stopping = true;
    cancelAnimationFrame(run.frame);
    el('stop').disabled = true;
    try { await run.native.finish(); }
    catch (error) { recMessage('未能取回最后一段录音。'+error.message); }
  }
  if (run.mode === 'replay' && micMode()) {
    positionReplay(completed ? run.end : Math.max(run.from ?? 0,clock(run)));
  }
  if (run.archive) PracticeArchive.stopped(completed ? 0 : clock(run));
  for (const key of run.held.keys()) release(key, undefined, false);
  run.native?.stop();
  cancelAnimationFrame(run.frame);
  run.nodes.forEach(node => node.stop());
  game = null;
  let recordingStatus, toSave;
  if (run.capture) {
    const {microphone, frames, buffer, written} = run.capture;
    microphone.close();
    el('micLevel').value = 0;
    el('micPitch').textContent = '—';
    const temporary = run.capture.temporary;
    const end = run.native && !temporary ? 0 : written / (run.capture.rate ?? buffer.sampleRate) * run.speed;
    if (end > 0) {
      const notes = run.notes.filter(n => n.start < end);
      recording = {key:run.chart.key, first:run.chart.first, last:run.chart.last, buffer, temporary, frames, speed:run.speed, end, notes};
      recording.session = sessionHistory.add(run.journal);
      scoreTake(recording);
      toSave = recording;
      recordingStatus = frames.some(frame => frame.pitch != null)
        ? '录音已结束，可回放本次吹奏。' : '未检测到稳定音高，请检查麦克风输入电平。';
    } else if (completed || run.native) {
      recordingStatus = '未收到麦克风数据，请检查系统录音设备。';
    }
  }
  if (!completed && run.mode === 'practice' && run.recorded.length) {
    toSave = {notes:run.recorded,speed:run.speed,grading:run.grading,session:sessionHistory.add(run.journal)};
  }
  if (completed && run.mode === 'practice') {
    attempts.set(run.chart.key, {notes:run.recorded, speed:run.speed, grading:run.grading, session:sessionHistory.add(run.journal)});
    toSave = attempts.get(run.chart.key);
  }
  if (toSave && el('keepHistory').checked) {
    loading=true;
    controls();
    try { await PracticeArchive.save(run,toSave,completed); }
    finally {loading=false;}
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
  if (game.archive) PracticeArchive.position(time);
  if (game.replayEvents && time > game.replayCursor) {
    for (const event of PracticeSession.between(game.replayEvents,game.replayCursor,time))
      showJudgement(game,event);
    game.replayCursor = time;
  }
  if (game.mode === 'practice') {
    missOverdueHeads(game, time);
    for (const held of game.held.values()) {
      if (held.tailJudged || !held.played.hold) continue;
      const delta = (time-game.notes[held.played.hit].end)*1000/game.speed;
      if (delta > tailWindows.at(-1)) judgeTail(game, held, 'Miss', '松键过晚', time);
    }
  }
  if (game.native ? game.native.finished : time >= game.deadline) { stop(true); return; }
  if (game.mode === 'replay' && micMode()) positionReplay(Math.max(game.from ?? 0,Math.min(time,game.end)));
  if (game.mode === 'practice' || game.mode === 'record') {
    const prompt = game.mode === 'record' ? '录音中 · 跟随金线吹奏' : '跟着落块按键';
    const text = time < 0 ? `倒数 ${Math.min(3, Math.ceil(-time/score.beat))}` : prompt;
    if (el('status').textContent !== text) status(text);
  } else {
    const text = game.archive ? '正在回放历史练习' : game.mode === 'reference' ? '正在播放基准' : '正在回放我的演奏';
    if (el('status').textContent !== text) status(text);
  }
  draw();
  if (!game.archive && game.mode !== 'practice' && game.mode !== 'record') drawComparison();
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
    const frames = game?.archive?.frames ?? game?.capture?.frames ?? (game?.mode === 'reference' ? [] : attempt()?.frames ?? []);
    const offset = game?.capture?.offset ?? game?.offset ?? attempt()?.micGrade.offset ?? micOffset(chart?.notes ?? []);
    const position = game ? clock(game) : attempt() ? replayPosition : 0;
    drawRecording(paint,width,height,game?.archive?.targets ?? chart?.notes ?? [],position,frames,game?.archive?.beat ?? score?.beat ?? .5,offset,game?.speed ?? attempt()?.speed ?? 1);
    return;
  }
  drawKeys(paint,width,height,game?.notes ?? chart?.notes ?? [],game ? clock(game) : -1.25,game);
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
    const rank = PracticeRules.rankFor(total / 100);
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
  const rank = PracticeRules.rankFor(total / maximumScore);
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
  return PracticeRules.keyboardKey(event.code);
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
  PracticeArchive.render();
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
PracticeArchive.bind(controls);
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
