// 单轨布局保持谱字高度不变。主练习和历史回放按同一谱面时间重建动效。
function drawRecording(ctx,width,height,notes,time,frames,beat,offset,speed=1) {
  const {line,scale,x,left:first,right:last} = PracticeSession.lane(width,time,beat);
  const y = height*.33, center = height*.76, half = height*.138;
  const pulse = !reducedMotion.matches && !nativeSession;
  ctx.save();
  ctx.textBaseline='middle';
  ctx.font='12px sans-serif';
  ctx.fillStyle='#203e48';
  ctx.fillRect(0,y-43,width,86);
  ctx.fillStyle='#abbfc5';
  ctx.fillText('简谱',12,20);
  ctx.fillText('音准',12,center-half-20);
  ctx.fillStyle='#1e4748';
  ctx.fillRect(0,center-half*.65,width,half*1.3);
  ctx.fillStyle='#52797d';
  ctx.fillRect(0,center,width,1);
  ctx.fillStyle='#b0c9cc';
  ctx.fillText('高',10,center-half);
  ctx.fillText('低',10,center+half);
  let active, state;
  const start = PracticeSession.lowerBound(notes,first,n=>n.end);
  for (let i=start;i<notes.length && notes[i].start<=last;i++) {
    const note=notes[i], a=x(note.start), b=x(note.end), w=Math.max(2,b-a-4);
    const current=note.start<=time && time<note.end;
    if (current) active=note;
    if (current) state = PracticeSession.feedback(frames,note,time,offset,speed);
    const lift = current && pulse && state ? 4*state.flash : 0;
    const top=y-30-lift;
    ctx.fillStyle=current ? (state.hit ? '#88f0ce' : '#ffe2a0') : b<=line ? '#649993' : '#d7e9ee';
    ctx.beginPath();
    ctx.roundRect(a+2,top,w,60+lift,Math.min(9,w/2));
    ctx.fill();
    ctx.fillStyle='#12333d';
    ctx.textAlign='center';
    ctx.font='bold '+(current?30:26)+'px sans-serif';
    const labelX=Math.max(a+Math.min(24,w/2),Math.min(b-Math.min(24,w/2),current?line:(a+b)/2));
    ctx.fillText(note.label,labelX,y-lift/2,Math.max(3,w-4));
    if (note.end-note.start>=beat*.95) {
      ctx.fillStyle='#517581';
      ctx.fillRect(a+3,y+34,w,5);
      if (current && state) {
        ctx.fillStyle='#77f6cf';
        ctx.fillRect(a+3,y+34,w*state.charge,5);
      }
    }
  }
  // 用音分而非绝对 MIDI 高度画偏差。相邻音切换不会让视线跟着跳八度。
  let index=start;
  const dotY=c=>center-Math.min(1,Math.max(-1,c/100))*half;
  for (let i=PracticeSession.lowerBound(frames,first,f=>f.time);i<frames.length;i++) {
    const f=frames[i];
    if (f.time>time || f.time>last) break;
    if (f.pitch==null) continue;
    while (index<notes.length && notes[index].end<=f.time) index++;
    const n=notes[index];
    if (!n || f.time<n.start) continue;
    const cents=(f.pitch-n.written_pitch-offset)*100;
    ctx.fillStyle=Math.abs(cents)<=65?'#6de2be':'#ffae7f';
    ctx.fillRect(x(f.time),dotY(cents)-2,Math.max(2,f.length*scale+1),4);
  }
  const cents=state?.cents;
  const accuracy=cents==null?'—':(cents>0?'+':'')+cents+' 音分';
  const hud={targetPitch:active?pitchText(active.written_pitch+offset):'—',octaveStatus:octaveName(offset),intonation:accuracy};
  for (const [id,value] of Object.entries(hud)) if (el(id).textContent!==value) el(id).textContent=value;
  ctx.fillStyle='#f5ca72';
  ctx.fillRect(line-1,y-47,2,94);
  ctx.beginPath();
  ctx.moveTo(line-6,y-56);ctx.lineTo(line+6,y-56);ctx.lineTo(line,y-48);ctx.fill();
  if (cents!=null) {
    const color=state.hit?'#7ff6cd':'#ffac77', pos=dotY(cents);
    ctx.strokeStyle=color;
    if (pulse && state.flash>0) {
      ctx.globalAlpha=state.flash;
      ctx.lineWidth=2;
      ctx.beginPath();ctx.arc(line,pos,10+24*(1-state.flash),0,Math.PI*2);ctx.stroke();
      ctx.globalAlpha=1;
    }
    ctx.fillStyle=color;
    ctx.shadowColor=color;ctx.shadowBlur=12;
    ctx.beginPath();ctx.arc(line,pos,7,0,Math.PI*2);ctx.fill();
    ctx.shadowBlur=0;
    ctx.fillStyle='#fff';ctx.beginPath();ctx.arc(line,pos,3,0,Math.PI*2);ctx.fill();
    ctx.textAlign='center';ctx.font='bold 14px sans-serif';
    ctx.fillText(state.hit?'命中':cents>0?'偏高':'偏低',line,center-half-20);
  }
  ctx.restore();
}

// 实时和回放共享相同的反馈，不重新计分。普通按键和音高帧交给各自的场景消费。
function showJudgement(run, {kind, grade, key, detail}) {
  if (kind !== 'head' && kind !== 'tail') return;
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
  run.flashes[key-1] = {color: judgementColors[grade], until: performance.now()+280};
}

function drawKeys(paint,width,height,notes,time,run) {
  const lane = width/keyLetters.length, line = height-31;
  const scale = (line-12)/(2.1*(run?.speed || 1));
  const flashes = run?.flashes, now = performance.now();
  for (let i = 0; i < keyLetters.length; i++) {
    paint.fillStyle = run?.held.has(i+1) ? '#2c5659' : i%2 ? '#203a44' : '#1b323b';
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
    const grade = run?.grading?.heads[i];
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
