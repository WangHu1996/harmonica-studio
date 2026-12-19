const {test} = require("node:test");
const assert = require("node:assert/strict");
const timeline = require("./load-timeline.cjs");

test("缩放、左边栏和负起点下，绘图与点击时间互逆", () => {
  const view = {start:-.5, end:4, width:900, gutter:44};
  for (const time of [-1, -.5, 0, 2, 4, 5]) {
    assert.equal(timeline.xToTime(timeline.timeToX(time,view),view), time);
  }
  assert.equal(timeline.xToTime(44,view), -.5);
});

test("波形保留尖峰及负半波，仅在视窗或音轨改变时失效", () => {
  const samples = new Float32Array(600);
  samples[7] = -1;
  samples[99] = .75;
  const track = {sampleRate:100,getChannelData:()=>samples};
  const view = {start:0,end:4,width:4,gutter:0};
  const result = timeline.peaks(track,view,1);
  assert.deepEqual([...result.low],[0,-1,0,0]);
  assert.deepEqual([...result.high],[0,.75,0,0]);
  assert.equal(timeline.peaks(track,{...view},1), result);
  assert.notEqual(timeline.peaks({...track},view,1), result);
  assert.equal(timeline.peaks(track,view,0).low[0],-1);
  assert.equal(timeline.peaks(track,{...view,width:8}).low.length,8);
});

test("声卡时钟在状态请求间连续前进，停止回报时不无限外推", () => {
  const clock = new timeline.PlaybackClock(-1,1000);
  assert.equal(clock.read(1050),-.95);
  clock.sync(-.99,1050);
  assert.equal(clock.read(1051),-.95);
  clock.sync(.3,2000);
  assert.equal(clock.read(4000),.6);
});

test("高 DPI 画布以 CSS 像素定位", () => {
  let matrix;
  const paint = {setTransform(...args){ matrix=args; }, clearRect(){}};
  const element = {getContext:()=>paint, getBoundingClientRect:()=>({width:420,height:125})};
  assert.equal(timeline.surface(element).width,420);
  assert.equal(element.width,840);
  assert.equal(element.height,250);
  assert.deepEqual(matrix,[2,0,0,2,0,0]);
});

function playback(send) {
  const script = require("node:fs").readFileSync(require.resolve("../src/web/static/playback.js"), "utf8");
  const selector = {};
  let tick;
  const api = require("node:vm").compileFunction(script + "\nreturn NativeAudio;",
    ["window","document","Timeline","console"])(
    {addEventListener(){}, setTimeout(fn){ tick=fn; return 1; }},
    {getElementById:()=>selector}, timeline, {warn(){}});
  api.setup(true,"test",send);
  return {api,poll:()=>tick()};
}

test("原生播放合并定位和音量，收到声卡结束信号才结束短音", async () => {
  const sent = [];
  const {api,poll} = playback(async body=>{
    sent.push(body);
    return {session:"a",running:sent.length<3};
  });
  const player = await api.play({},.02);
  player.seek(.01);
  player.seek(.02);
  player.gains({midi:.3});
  await poll();
  assert.deepEqual(sent[1],{action:"poll",session:"a",seek:.02,gain:{midi:.3}});
  assert.equal(player.read(),.02);
  assert.equal(player.finished,false);
  await poll();
  assert.equal(player.finished,true);
  assert.equal(player.read(),.02);
});

test("取消等待中的播放只释放旧会话，声卡启动失败切回浏览器", async () => {
  let resolve;
  const calls = [];
  const {api} = playback(body=>{
    calls.push(body);
    if (calls.length===1) return new Promise(r=>resolve=r);
    if (body.action==="play") throw Error("设备不可用");
    return Promise.resolve({});
  });
  const old = api.play({},1);
  await Promise.resolve();
  const next = api.play({},2);
  resolve({session:"old",running:true});
  assert.equal(await old,null);
  assert.deepEqual(calls[1],{action:"stop",session:"old"});
  assert.equal(await next,null);
  assert.equal(api.enabled(),false);
});

test("手动停止等在途轮询返回，按序消费尾块", async () => {
  let resolve;
  const calls = [], chunks = [];
  const {api,poll} = playback(async body=>{
    calls.push(body.action);
    if (body.action==="poll") return new Promise(r=>resolve=r);
    if (body.action==="finish") return {running:false,capture:{start:512,end:1024}};
    return {session:"mic",running:true};
  });
  const player = await api.play({},2);
  player.capture = c=>chunks.push(c.start);
  poll();
  const done = player.finish();
  assert.deepEqual(calls,["play","poll"]);
  resolve({running:true,capture:{start:0,end:512}});
  await done;
  assert.deepEqual(chunks,[0,512]);
  assert.equal(player.finished,true);
});

test("同键按下与松开严格有序，另一个键不被阻塞", async () => {
  let release;
  const events = [];
  const {api} = playback(async body=>{
    if (body.action==="key") {
      events.push([body.key,body.pitch]);
      if (body.seq===1) await new Promise(r=>release=r);
    }
    return {session:"keys",running:true};
  });
  const player = await api.play({},2);
  player.key(1,69).release();
  player.key(2,70);
  await new Promise(setImmediate);
  assert.deepEqual(events,[[1,69],[2,70]]);
  release();
  await new Promise(setImmediate);
  assert.deepEqual(events[2],[1,0]);
});
