const {test} = require("node:test");
const assert = require("node:assert/strict");
const source = require("node:fs").readFileSync(require.resolve("../src/web/static/practice-session.js"),"utf8");
const api = require("node:vm").compileFunction(source + "\nreturn PracticeSession;")();

test("所有整百分比选用保调伴奏，原速复用原轨", () => {
  for (let n=50; n<=100; n++)
    assert.equal(api.backingPath(api.speedOf(n)), n===100 ? "soundtrack" : "soundtrack-"+n);
  for (const n of [NaN,49,70.5,101]) assert.throws(()=>api.speedOf(n));
});

test("回放事件稳定排序、半开区间、历史快照隔离", () => {
  const journal = new api.Journal({range:"1:3",input:"keyboard",speed:.73,revision:"a",origin:12});
  const history = new api.History();
  const live = [];
  const off = journal.subscribe(event=>live.push(event.kind));
  journal.emit(1,{kind:"press",key:1,pitch:60,index:0});
  journal.emit(1,{kind:"head",grade:"Good",key:1,index:0});
  off();
  journal.emit(-.1,{kind:"press",key:2,pitch:62,index:-1});
  const saved = history.add(journal);
  journal.emit(2,{kind:"release",key:1,pitch:60,index:0});
  assert.deepEqual(live,["press","head"]);
  assert.equal(saved.events.length,3);
  assert.equal(api.between(saved.events,-1,1).length,1);
  assert.deepEqual(api.between(saved.events,1,2).map(e=>e.kind),live);
  assert.equal(history.list("1:3","microphone").length,0);
  for (let n=0;n<14;n++) history.add(journal);
  assert.equal(history.list("1:3","keyboard").length,12);
  history.clear();
  assert.equal(history.list("1:3","keyboard").length,0);
});

test("横轨位置与音高帧检索采用同一时间", () => {
  const lane = api.lane(800,12,.5);
  assert.equal(lane.x(12),lane.line);
  assert.ok(Math.abs(lane.x(lane.right)-800)<1e-8);
  assert.equal(api.lowerBound([0,3,10,12],lane.left,t=>t),3);
});

test("键盘长音产生一次起音、一次收音，回放只消费反馈", () => {
  const read = file => require("node:fs").readFileSync(require.resolve("../src/web/static/"+file+".js"),"utf8");
  const page = read("practice");
  const code = read("practice-rules")+"\n"+read("practice-lane")+"\n"+
    page.slice(page.indexOf("function judgeHead"),page.indexOf("function controls"))+
    "\nreturn {judgeHead,judgeTail,showJudgement};";
  const ui = {getAnimations:()=>[],dataset:{},firstElementChild:{},lastElementChild:{},animate:()=>({})};
  const view = require("node:vm").compileFunction(code,["renderLiveScore","el","reducedMotion","judgementColors"])(
    ()=>{},()=>ui,{matches:true},{Perfect:"gold"});
  const run = {journal:new api.Journal({}),notes:[{key:1,hold:true}],flashes:[],
    grading:{points:0,heads:[],counts:{Perfect:0},combo:0,maxCombo:0}};
  run.journal.subscribe(event=>view.showJudgement(run,event));
  view.judgeHead(run,0,"Perfect","起音",0);
  view.judgeTail(run,{played:{hit:0,key:1}},"Perfect","收音",1);
  const events = run.journal.snapshot().events;
  assert.equal(events.length,2);
  assert.equal(ui.lastElementChild.textContent,"收音");
  for (const event of events) view.showJudgement(run,event);
  assert.equal(run.grading.points,100);
  assert.equal(run.flashes[0].color,"gold");
});

test("个人最佳排除未完成、不同谱面、不同范围、速度、输入及八度",()=>{
  const row={revision:"abc",input:"microphone",first:1,last:3,rules:1,percent:85,offset:0,points:80,complete:true};
  const others=[{complete:false},{revision:"x"},{first:2},{last:2},{input:"keyboard"},{rules:2},{percent:90},{offset:12}]
    .map(change=>({...row,points:100,...change}));
  assert.equal(api.bestOf(others,row),undefined);
  assert.equal(api.bestOf([...others,row,{...row,points:72}],row),row);
});
test("长音允许换气，音准光点忽略未来帧和空音高，重播可定位命中",()=>{
  const note={start:1,end:2,written_pitch:60};
  const frames=Array.from({length:10},(_,i)=>({time:1+i/10,length:.1,pitch:i===3?null:72.12}));
  const read=time=>api.feedback(frames,note,time,12,1);
  assert.equal(read(.9).cents,null);
  assert.equal(read(1.01).cents,12);
  assert.ok(read(1.01).flash>.9);
  assert.equal(read(1.31).cents,null);
  assert.ok(Math.abs(read(1.41).charge-.31/.7)<1e-6);
  assert.equal(read(1.95).charge,1);
  assert.equal(api.feedback(frames,note,1.91,0,1).charge,0);
  assert.equal(api.feedback(frames,note,1.91,0,1).hit,false);
});
