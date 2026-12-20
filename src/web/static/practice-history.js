"use strict";

// 历史回放独立于当前练习与正式录音。换谱后仍使用当时的谱面，避免误改当前选段。
const PracticeArchive = (() => {
  let comparison = 0;
  let rows = [], selected = null, best = null, busy = false, generation = 0, paused = false;
  const message = text => { el("runMessage").textContent = text; };
  const mode = () => micMode() ? "microphone" : "keyboard";
  const fmt = n => n.toLocaleString("zh-CN");
  const group = () => ({...recRange(), input:mode(), percent:el("speed").valueAsNumber,
    revision:score.revision, rules:1, offset:micMode() ? attempt()?.micGrade?.offset ?? micOffset(chart.notes) : 0});

  async function request(action, fields={}, pcm) {
    const headers = {"X-Review-Key":score.token};
    const json = new TextEncoder().encode(JSON.stringify({action,...fields}));
    if (pcm) headers["X-Metadata-Length"] = String(json.length);
    const response = await fetch("practice-history",{method:"POST",headers,
      body:pcm ? new Blob([json,pcm]) : json});
    if (!response.ok) throw Error((await response.json().catch(()=>null))?.error || "历史请求失败");
    return action==="audio" ? response.arrayBuffer() : response.json();
  }

  function controls(locked) {
    el("compareStrip").disabled = busy || locked;
    for (const name of ["refreshRuns","filterRuns","keepHistory","runList","playRun","deleteRun","playBest"])
      el(name).disabled = busy || locked || !chart ||
        (name==="playBest" ? !best : ["playRun","deleteRun"].includes(name) && !el("runList").value);
    el("pauseRun").disabled = el("archiveSeek").disabled = busy || (locked && game?.mode!=="archive");
  }

  function render(prefer) {
    if (!score || !chart) return;
    const key = group(), list = el("runList"), previous = prefer ?? list.value;
    const matches = rows.filter(r=>r.input===key.input && (!el("filterRuns").checked ||
      (r.first===key.first && r.last===key.last && r.percent===key.percent)));
    list.replaceChildren(...matches.map(r=>{
      const state = (r.complete ? "" : " · 片段") + (r.revision===key.revision ? "" : " · 旧谱");
      const octave = r.input==="microphone" ? " · "+octaveName(r.offset) : "";
      return new Option(new Date(r.created).toLocaleString("zh-CN")+
        ` · 第 ${r.first}–${r.last} 句 · ${r.percent}% · ${fmt(r.points)} 分${octave}${state}`, r.id);
    }));
    if (matches.some(r=>r.id===previous)) list.value=previous;
    if (!matches.length) list.add(new Option("暂无对应练习记录",""));
    compare();
  }

  function compare() {
    if (!chart || !score) return;
    const row = rows.find(r=>r.id===el("runList").value);
    const key = row ?? group();
    best = PracticeSession.bestOf(rows,key);
    const max = key.input==="microphone" ? 100 : maximumScore;
    el("runBest").textContent = best ? `个人最佳  ${fmt(best.points)} / ${fmt(max)}` : "个人最佳 —";
    let text = "仅比较同谱、同范围、同速度、同八度的完整练习";
    if (row && !row.complete) text = "片段不参与排名";
    else if (row && best) {
      const previous = PracticeSession.bestOf(rows.filter(r=>r.created<row.created), row);
      const gap = best.points-row.points;
      text = gap ? `所选距最佳 ${fmt(gap)} 分` : "已达个人最佳";
      if (previous) {
        const delta = row.points-previous.points;
        text += ` · 较此前最佳 ${delta>0?"+":""}${fmt(delta)} 分`;
      }
    }
    el("runDiff").textContent = text;
    const prior = row && PracticeSession.bestOf(rows.filter(r=>r.created<row.created), row);
    const reference = best?.id===row?.id ? prior : best;
    compareNotes(row,reference,reference===prior?"此前最佳":"个人最佳");
    controls(!!game || loading || recorderBusy || !!mixPlayer);
  }

  // 只在选中两次练习时解包逐音数据。序号防止慢请求覆盖后来选中的记录。
  async function compareNotes(row,reference,label) {
    const ticket=++comparison, strip=el("compareStrip"), hint=el("compareHint");
    strip.replaceChildren();
    hint.textContent="";
    if (!row?.complete || !reference) return;
    try {
      const [a,b]=await Promise.all([row,reference].map(r=>request("load",{id:r.id})));
      if (ticket!==comparison || !a.scores || !b.scores) return;
      const changes=a.scores.map((value,i)=>value-b.scores[i]);
      const better=changes.filter(d=>d>0).length, worse=changes.filter(d=>d<0).length;
      hint.textContent=`逐音对比 · 相对${label}，提升 ${better} 音，下降 ${worse} 音。点音符从该处回听。`;
      const fragment=document.createDocumentFragment();
      a.targets.forEach((n,i)=>{
        const diff=changes[i], button=document.createElement("button");
        button.className=diff<0?"lower":diff>0?"higher":"same";
        const delta=diff>0?"+"+diff:diff===0?"＝":String(diff);
        button.textContent=n.label+" "+delta;
        button.title=`第 ${n.phraseNumber} 句 · 第 ${i+1} 音 · 所选 ${a.scores[i]} / ${label} ${b.scores[i]}`;
        button.onclick=()=>play(row.id,n.start);
        fragment.append(button);
      });
      strip.append(fragment);
    } catch(e) { if(ticket===comparison) hint.textContent="逐音对比不可用。"+e.message; }
  }

  async function refresh() {
    const id = ++generation;
    try {
      const found = await request("list");
      if (id !== generation) return;
      rows = found;
      render();
      message("保存于本曲工程目录 · 选择记录查看同组对比，取消筛选可查看本模式全部记录。");
    } catch(e) { if (id===generation) message(e.message); }
  }

  async function save(run,take,complete) {
    if (!el("keepHistory").checked) return;
    const mic = !!take.micGrade;
    const item = {...recRange(),session:take.session,complete,targets:run.chart.notes,
      beat:score.beat,program:run.tone.program,offset:take.micGrade?.offset ?? 0,
      end:mic ? take.end : Math.max(complete ? run.chart.end : .1,duration(take.notes)),
      points:mic ? take.micGrade.total : scoreTotal(take.grading),
      notes:mic ? undefined : take.notes, grading:take.grading,
      scores:mic ? take.micGrade.results.map(r=>r.points) :
        PracticeSession.keyboardScores(run.chart.notes,take.session.events,judgementValues,headWeight,tailWeight)};
    message("正在保存练习历史…");
    try {
      const pcm = mic && !take.temporary ? take.buffer.getChannelData(0).subarray(0,run.capture.written) : null;
      const info = await request("save",{item,temporary:take.temporary,rate:take.buffer?.sampleRate},pcm);
      ++generation;
      rows.unshift(info);
      render(info.id);
      message("已保存到本曲工程目录 · "+(mic?"包含麦克风录音。":"包含按键和判定。"));
    } catch(e) { message("本次历史未保存。"+e.message); }
  }

  function position(time) {
    if (!selected) return;
    const seconds = Math.max(0,Math.min(selected.end,time))/selected.session.speed;
    el("archiveSeek").value = seconds;
    el("archiveTime").textContent = recordingTime(seconds)+" / "+recordingTime(selected.end/selected.session.speed);
  }

  async function play(id,from=0) {
    if (!id || busy || game || loading || recorderBusy || mixPlayer) return;
    busy = true;
    controls(true);
    try {
      const item = await request("load",{id});
      item.id = id;
      if (item.session.input==="microphone") {
        await ensureStudioAudio();
        try { item.buffer = await studioAudio.decodeAudioData(await request("audio",{id})); }
        catch { item.missingAudio=true; }
        item.frames = item.session.events.filter(e=>e.kind==="pitch");
      }
      selected = item;
      el("runList").value = id;
      compare();
      el("archiveSeek").max = item.end/item.session.speed;
      el("archivePlayer").hidden = false;
      message(item.session.revision===score.revision ? "正在使用练习时的谱面和速度。" : "旧谱回放 · 已自动关闭伴奏。");
      if(item.missingAudio) message("声音不可用，仍可查看音高轨迹。");
      await resume(from);
    } catch(e) { message("无法回放。"+e.message); }
    finally {busy=false; windowControls();}
  }

  function resume(time) {
    paused=false;
    el("pauseRun").textContent="暂停";
    position(time);
    return start("archive",time,undefined,selected);
  }
  function stopped(time) {
    paused=true;
    position(time);
    el("pauseRun").textContent="继续";
  }
  function reset() {
    selected=null;
    el("archivePlayer").hidden=true;
  }
  function bind(update) {
    windowControls=update;
    el("refreshRuns").onclick=refresh;
    el("filterRuns").onchange=()=>{reset();render();};
    el("speed").onchange=()=>{reset();render();};
    el("runList").onchange=()=>{reset();compare();};
    el("playRun").onclick=()=>play(el("runList").value);
    el("playBest").onclick=()=>play(best?.id);
    el("pauseRun").onclick=()=>{
      if (!paused) return stop();
      const time=el("archiveSeek").valueAsNumber*selected.session.speed;
      resume(time>=selected.end-.001 ? 0 : time);
    };
    const seek=el("archiveSeek");
    let restart=false;
    seek.oninput=()=>{
      const next=seek.valueAsNumber*selected.session.speed;
      if (game?.mode==="archive") {restart=true;stop();}
      position(next);
    };
    seek.onchange=()=>{
      if (restart) {restart=false; resume(seek.valueAsNumber*selected.session.speed);}
    };
    el("deleteRun").onclick=async()=>{
      const id=el("runList").value;
      if (!id || !confirm("删除所选练习历史和随附音频？正式录音版本不受影响。")) return;
      busy=true;
      controls(true);
      try {
        await request("delete",{id});
        ++generation;
        rows=rows.filter(r=>r.id!==id);
        reset();render();message("已删除所选练习记录。");
      } catch(e) {message(e.message);}
      finally {busy=false; windowControls();}
    };
  }
  let windowControls;
  return {bind,save,refresh,render,controls,position,stopped,reset,play,get busy(){return busy;}};
})();
