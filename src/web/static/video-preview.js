// 时间轴以成片秒数为单位。调整选区只改变预览，不改工程乐句或字幕事件。
const VideoPreview = (() => {
  const $ = id => document.getElementById(id);
  const player = $('clipPlayer'), track = $('clipTrack');
  let model, version, clip, still, drag, start=0, end=0, preferred=5;
  const pct = time => (100*time/model.duration)+'%';
  const format = time => {
    const n = Math.round(time*100);
    return Math.floor(n/6000)+':'+String(Math.floor(n/100)%60).padStart(2,'0')+'.'+String(n%100).padStart(2,'0');
  };
  const clamp = (x,a,b) => Math.max(a,Math.min(x,b));

  function select(a,b) {
    if (!model) return;
    const fps = Number($('fps').value);
    const total = Math.ceil(model.samples*fps/model.rate);
    const first = clamp(Math.round(a*fps),0,total-1);
    const stop = clamp(Math.round(b*fps),first+1,Math.min(first+10*fps,total));
    start = first/fps;
    end = stop/fps;
    $('clipStart').value = start.toFixed(3);
    $('clipWindow').style.left = $('clipLeft').style.left = pct(start);
    $('clipWindow').style.width = pct(Math.min(end,model.duration)-start);
    $('clipRight').style.left = pct(Math.min(end,model.duration));
    for (const [id,t] of [['clipLeft',start],['clipRight',end]]) {
      $(id).setAttribute('aria-valuemin','0');
      $(id).setAttribute('aria-valuenow',t);
      $(id).setAttribute('aria-valuemax',total/fps);
      $(id).setAttribute('aria-valuetext',format(t));
    }
    const phrase = model.phrases.findIndex(p=>start>=p.start-.5/fps && start<p.end);
    $('clipPhrase').value = String(phrase);
    $('spanClock').textContent = format(start)+' – '+format(end)+'  ·  '+(end-start).toFixed(2)+' 秒  /  全长 '+format(model.duration);
  }
  function locate(a) { select(a,a+preferred); }
  function resize(which,t) {
    if (which==='clipLeft') select(clamp(t,Math.max(0,end-10),end-1/Number($('fps').value)),end);
    else select(start,t);
    preferred = end-start;
  }
  function at(e) {
    const r = track.getBoundingClientRect();
    return clamp((e.clientX-r.left)/r.width,0,1)*model.duration;
  }
  track.onpointerdown = e => {
    if (!model || $('exportOptions').disabled || e.button!==0) return;
    const id = e.target.id;
    player.pause();
    if (e.target.dataset.phrase!==undefined) {
      locate(model.phrases[Number(e.target.dataset.phrase)].start);
    } else if (!['clipLeft','clipRight','clipWindow'].includes(id)) locate(at(e));
    drag = {id,anchor:at(e),start,end};
    track.setPointerCapture(e.pointerId);
  };
  track.onpointermove = e => {
    if (!drag || !track.hasPointerCapture(e.pointerId)) return;
    const d = at(e)-drag.anchor;
    if (drag.id==='clipLeft') resize(drag.id,drag.start+d);
    else if (drag.id==='clipRight') resize(drag.id,drag.end+d);
    else {
      const length = drag.end-drag.start;
      const a = clamp(drag.start+d,0,Math.max(0,model.duration-length));
      select(a,a+length);
    }
    if (clip && !player.hidden && start>=clip.start && start<clip.end)
      player.currentTime = start-clip.start;
  };
  track.onlostpointercapture = () => { drag=null; };
  for (const id of ['clipLeft','clipRight']) $(id).onkeydown = e => {
    if (!['ArrowLeft','ArrowRight'].includes(e.key)) return;
    e.preventDefault();
    const step = e.shiftKey?1:1/Number($('fps').value);
    resize(id,(id==='clipLeft'?start:end)+(e.key==='ArrowLeft'?-step:step));
  };
  $('clipPhrase').onchange = () => {
    const phrase = model.phrases[Number($('clipPhrase').value)];
    if (phrase) locate(phrase.start);
  };
  $('clipStart').onchange = () => locate($('clipStart').valueAsNumber || 0);
  $('fps').onchange = () => select(start,end);
  for (const [id,n] of [['clipFive',5],['clipTen',10]]) $(id).onclick = ()=>{preferred=n;locate(start);};
  function show(video) {
    player.pause();
    player.hidden = !video;
    $('preview').hidden = video || !still;
    $('clipCursor').hidden = !video;
    if (video) sync();
  }
  function sync() {
    if (!clip || !model || player.hidden) return;
    $('clipCursor').style.left = pct(Math.min(model.duration,clip.start+player.currentTime));
  }
  player.ontimeupdate = sync;
  player.onerror = () => { if (player.hasAttribute('src')) showError('无法播放样片，请检查浏览器的 H.264 与 AAC 支持。'); };
  $('showStill').onclick = () => show(false);
  $('showClip').onclick = () => { show(true); player.play().catch(e=>showError(e.message)); };
  $('repeatClip').onchange = () => { player.loop=$('repeatClip').checked; };
  $('cancelPreview').onclick = async () => {
    try { await request('cancel-preview',{project_id:state.project_id}); }
    catch (error) { showError(error.message); }
  };
  $('useMix').onchange = () => render();
  $('clipSource').onchange = () => {
    if ($('clipSource').value==='mix' || $('clipSource').value==='record')
      $('useMix').checked=$('clipSource').value==='mix';
    render();
  };

  async function load(key,project) {
    try {
      const data = await request('timeline?project='+encodeURIComponent(project));
      if (key!==version) return;
      model=data;
      const phrases = $('clipPhrase'), marks = $('phraseMarks');
      phrases.replaceChildren(new Option('跳到乐句…','-1'));
      marks.replaceChildren();
      data.phrases.forEach((p,i)=>{
        const name = '第 '+(i+1)+' 句 · '+format(p.start)+' · '+p.label;
        phrases.add(new Option(name,String(i)));
        const mark = document.createElement('span');
        mark.dataset.phrase=i;
        mark.title=name;
        mark.textContent=i+1;
        mark.style.left=pct(p.start);
        mark.style.width=pct(p.end-p.start);
        marks.append(mark);
      });
      const labels = {backing:'伴奏',record:'录音',mix:'整曲混音'};
      const options = Object.entries(data.tracks).map(([k,v])=>new Option(labels[k]+' · '+v,k));
      $('clipSource').replaceChildren(...(options.length?options:[new Option('缺少音源','')]));
      $('mixChoice').hidden=!data.tracks.mix;
      $('useMix').checked=!!data.tracks.mix && !data.tracks.record;
      $('previewPanel').hidden=false;
      locate(Math.max(0,(data.phrases[0]?.start ?? 0)-1));
      render();
    } catch(error) { if (version===key) showError(error.message); }
  }
  function update(current) {
    const {project_id,ready,job,fields,files}=current;
    const key=JSON.stringify([project_id,current.timeline_version,fields.record,current.record_exists,fields.backing,
      files.some(f=>f.id==='recordings/整曲混音.wav')]);
    if (version!==key) {
      version=key;
      model=null;
      $('previewPanel').hidden=true;
      $('useMix').checked=false;
      $('mixChoice').hidden=true;
      if (ready) load(key,project_id);
    }
    const working = job?.running && ['preview','clip'].includes(job.kind);
    $('previewWork').hidden=!working;
    if (working) $('previewStatus').textContent=job.message+' '+job.progress+'%';
    if (still!==current.preview) {
      still=current.preview;
      if (still) show(false);
    }
    if (clip?.url!==current.clip?.url) {
      clip=current.clip;
      if (clip) {
        player.src=clip.url;
        $('clipInfo').textContent=format(clip.start)+' – '+format(clip.end)+' · '+clip.source+' · '+clip.size+' / '+clip.fps+' fps';
        show(true);
      } else {
        player.removeAttribute('src');
        player.load();
        $('clipInfo').textContent='';
        show(false);
      }
    }
    $('screen').hidden=$('viewTools').hidden=!still && !clip;
    $('showStill').hidden=!still;
    $('showClip').hidden=$('repeatClip').parentElement.hidden=!clip;
    document.querySelector('[data-job="clip"]').disabled ||= !model || !$('clipSource').value;
  }
  function options() {
    player.pause();
    return {start,seconds:Math.min(10,end-start),source:$('clipSource').value,use_mix:$('useMix').checked};
  }
  return {update,options};
})();
