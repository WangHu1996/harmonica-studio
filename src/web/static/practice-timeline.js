'use strict';

// 练习选段使用全曲时间。回听使用首音为零的谱面秒数，显示给用户时换成实际录音秒数。
let songRanges = [];
let rangeDrag = null;
let displayedTake = null;
let replayPosition = 0;
let replayPhrase = -1;
let replayNote = -1;
let resumeAfterSeek = false;
const comparisonLeft = 82, comparisonRight = 8;

function buildPhraseTrack(track, ranges, end, select) {
  track.querySelectorAll('.phrase').forEach(button => button.remove());
  track.style.minWidth = ranges.length*32+'px';
  ranges.forEach((range,i) => {
    const button = document.createElement('button');
    button.className = 'phrase';
    button.style.left = 100*range.start/end+'%';
    button.style.width = 100*(range.end-range.start)/end+'%';
    button.textContent = range.number;
    button.title = '第 '+range.number+' 句';
    button.setAttribute('aria-label',button.title);
    button.onclick = () => select(i);
    track.append(button);
  });
}

function buildRangeTrack() {
  const zero = score.phrases[0]?.start ?? 0;
  songRanges = score.phrases.map((phrase,i) => ({
    number:i+1, start:phrase.start-zero, end:phrase.start-zero+duration(phrase.notes)
  }));
  buildPhraseTrack(el('rangeTrack'),songRanges,songRanges.at(-1)?.end,i => selectRange(i,i));
}

function selectRange(first,last) {
  if (loading || game || !score?.phrases[last]) return;
  el('phrase').selectedIndex = first;
  chooseRange(String(score.phrases[last].id));
}

function showRange(first,last) {
  if (!songRanges.length) return;
  const end = songRanges.at(-1).end;
  el('rangeTrack').querySelectorAll('.phrase').forEach((button,i) => {
    button.setAttribute('aria-pressed',i >= first && i <= last);
  });
  for (const [id,index,min,max,time] of [
    ['rangeStart',first,0,last,songRanges[first].start],
    ['rangeEnd',last,first,songRanges.length-1,songRanges[last].end]
  ]) {
    const handle = el(id);
    handle.style.left = 100*time/end+'%';
    handle.setAttribute('aria-valuemin',min+1);
    handle.setAttribute('aria-valuemax',max+1);
    handle.setAttribute('aria-valuenow',index+1);
    handle.setAttribute('aria-valuetext','第 '+(index+1)+' 句');
  }
}

function bindRangeHandle(handle, left) {
  function move(index) {
    const first = el('phrase').selectedIndex;
    const last = first+el('lastPhrase').selectedIndex;
    const next = left ? Math.max(0,Math.min(index,last)) : Math.max(first,Math.min(index,songRanges.length-1));
    if (next !== (left ? first : last)) selectRange(left ? next : first,left ? last : next);
  }
  handle.onkeydown = event => {
    const index = Number(handle.getAttribute('aria-valuenow'))-1;
    const choices = {ArrowLeft:index-1, ArrowRight:index+1, Home:0, End:songRanges.length-1};
    if (event.key in choices) {
      event.preventDefault();
      move(choices[event.key]);
    }
  };
  handle.onpointerdown = event => {
    if (event.button !== 0 || rangeDrag) return;
    handle.setPointerCapture(event.pointerId);
    const bounds = handle.getBoundingClientRect();
    rangeDrag = {pointer:event.pointerId, offset:event.clientX-(left ? bounds.right : bounds.left)};
    event.preventDefault();
  };
  handle.onpointermove = event => {
    if (rangeDrag?.pointer !== event.pointerId || loading || game) return;
    const track = el('rangeTrack'), scroll = track.parentElement;
    const viewport = scroll.getBoundingClientRect();
    if (event.clientX < viewport.left+12) scroll.scrollLeft -= 18;
    if (event.clientX > viewport.right-12) scroll.scrollLeft += 18;
    const bounds = track.getBoundingClientRect();
    const time = (event.clientX-rangeDrag.offset-bounds.left)/bounds.width*songRanges.at(-1).end;
    const edge = left ? 'start' : 'end';
    let nearest = 0;
    songRanges.forEach((range,i) => {
      if (Math.abs(range[edge]-time) < Math.abs(songRanges[nearest][edge]-time)) nearest = i;
    });
    move(nearest);
  };
  handle.onlostpointercapture = handle.onpointerup = handle.onpointercancel = () => { rangeDrag = null; };
}

function recordingTime(seconds) {
  const tenths = Math.round(seconds*10);
  return Math.floor(tenths/600)+':'+String(Math.floor(tenths/10)%60).padStart(2,'0')+'.'+tenths%10;
}

function showReplayTimeline(take) {
  el('recordingTimeline').hidden = el('replayAll').hidden = !take;
  if (!take) {
    resumeAfterSeek = false;
    if (!recording) {
      displayedTake = null;
      el('replayNotes').replaceChildren();
      el('replayPhrases').replaceChildren();
    }
    return;
  }
  if (take !== displayedTake) {
    displayedTake = take;
    replayPosition = 0;
    replayPhrase = -1;
    take.ranges = [];
    for (const note of take.notes) {
      if (take.ranges.at(-1)?.number !== note.phraseNumber) {
        take.ranges.push({number:note.phraseNumber,start:note.start,notes:[]});
      }
      const range = take.ranges.at(-1);
      range.notes.push(note);
      range.end = Math.min(note.end,take.end);
    }
    buildPhraseTrack(el('replayPhrases'),take.ranges,take.end,i => {
      const range = take.ranges[i];
      playClip(range.start,range.end);
    });
    el('replaySeek').max = take.end/take.speed;
  }
  positionReplay(replayPosition);
}

function positionReplay(time) {
  const take = displayedTake;
  if (!take) return;
  replayPosition = Math.max(0,Math.min(time,take.end));
  const seconds = replayPosition/take.speed;
  el('replaySeek').value = seconds;
  el('replayClock').textContent = recordingTime(seconds)+' / '+recordingTime(take.end/take.speed);
  let index = 0;
  while (index+1 < take.ranges.length && take.ranges[index+1].start <= replayPosition) index++;
  const range = take.ranges[index];
  if (index !== replayPhrase) {
    replayPhrase = index;
    replayNote = -1;
    el('replayPhraseLabel').textContent = '第 '+range.number+' 句';
    [...el('replayPhrases').children].forEach((button,i) => button.setAttribute('aria-current',i===index));
    const track = el('replayPhrases');
    const current = track.children[index];
    track.parentElement.scrollLeft = current.offsetLeft + (current.offsetWidth-track.parentElement.clientWidth)/2;
    el('replayNotes').replaceChildren(...range.notes.map((note,i) => {
      const button = document.createElement('button');
      button.textContent = note.label;
      button.title = '第 '+(i+1)+' 音 · '+recordingTime(note.start/take.speed);
      button.onclick = () => playClip(note.start,Math.min(note.end,take.end));
      return button;
    }));
    el('replayNoteLabel').textContent = '';
  }
  const active = range.notes.findIndex(n => n.start <= replayPosition && replayPosition < n.end);
  if (active === replayNote) return;
  replayNote = active;
  el('replayNoteLabel').textContent = active < 0 ? '' : '第 '+(active+1)+' 音';
  const strip = el('replayNotes');
  [...strip.children].forEach((button,i) => button.setAttribute('aria-current',i===active));
  const button = strip.children[active];
  if (button && (button.offsetLeft < strip.scrollLeft || button.offsetLeft+button.offsetWidth > strip.scrollLeft+strip.clientWidth)) {
    strip.scrollLeft = button.offsetLeft-(strip.clientWidth-button.offsetWidth)/2;
  }
}

function playClip(from,to) {
  if (loading || !micMode() || !attempt() || (game && game.mode !== 'replay')) return;
  if (game) stop();
  resumeAfterSeek = false;
  positionReplay(from);
  start('replay',from,to);
}

function seekRecording(time,commit) {
  if (!micMode() || !attempt() || loading || (game && game.mode !== 'replay')) return;
  if (game) {
    resumeAfterSeek = true;
    stop();
  }
  positionReplay(time);
  draw();
  drawComparison();
  if (commit) {
    if (resumeAfterSeek && replayPosition < recording.end) playClip(replayPosition,recording.end);
    resumeAfterSeek = false;
  }
}

function bindTimelines() {
  el('wholeSong').onclick = () => selectRange(0,songRanges.length-1);
  bindRangeHandle(el('rangeStart'),true);
  bindRangeHandle(el('rangeEnd'),false);
  el('replayAll').onclick = () => playClip(0,recording.end);
  const seek = el('replaySeek');
  seek.oninput = () => seekRecording(seek.valueAsNumber*recording.speed,false);
  seek.onchange = () => seekRecording(seek.valueAsNumber*recording.speed,true);
  const comparison = el('comparison');
  let down = null;
  function comparisonTime(event) {
    const rect = comparison.getBoundingClientRect();
    const ratio = (event.clientX-rect.left-comparisonLeft)/Math.max(1,rect.width-comparisonLeft-comparisonRight);
    return ratio*recording.end;
  }
  comparison.onpointerdown = event => {
    if (event.button !== 0 || !micMode() || !attempt() || seek.disabled || comparisonTime(event) < 0) return;
    down = {x:event.clientX, y:event.clientY-comparison.getBoundingClientRect().top, dragged:false};
    comparison.setPointerCapture(event.pointerId);
  };
  comparison.onpointermove = event => {
    if (!down || !comparison.hasPointerCapture(event.pointerId)) return;
    if (Math.abs(event.clientX-down.x) > 3) down.dragged = true;
    if (down.dragged) seekRecording(comparisonTime(event),false);
  };
  comparison.onpointerup = event => {
    if (!down || !comparison.hasPointerCapture(event.pointerId)) return;
    const time = comparisonTime(event);
    const note = !down.dragged && down.y >= 15 && down.y <= 35 &&
      recording.notes.find(n => n.start <= time && time < n.end);
    down = null;
    if (note) playClip(note.start, Math.min(note.end,recording.end));
    else seekRecording(time,true);
  };
  comparison.onpointercancel = () => { down = null; resumeAfterSeek = false; };
}
