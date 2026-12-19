const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

async function setup() {
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      id,style:{},dataset:{},parentElement:{},value:"",checked:false,
      setAttribute(){},add(){},append(){},replaceChildren(opt){if (opt) this.value=opt.value;},
      getBoundingClientRect(){return {left:0,width:1000};},
      hasPointerCapture(){return true;},setPointerCapture(){},pause(){}
    });
    return nodes.get(id);
  }
  const document={getElementById:node,createElement:node,querySelector:node};
  const script=fs.readFileSync(require.resolve("../src/web/static/video-preview.js"),"utf8");
  const timeline={duration:100,samples:4800000,rate:48000,tracks:{backing:"伴奏.wav"},
    phrases:[{start:12,end:18,label:"5 6 7"}]};
  const context={document,request:async()=>timeline,render(){},showError(message){throw Error(message);},Option:class {
    constructor(name,value){this.value=value;}
  }};
  const ui=vm.runInNewContext(script+"\nVideoPreview",context);
  node("fps").value="25";
  ui.update({project_id:"demo",fields:{},files:[],ready:true});
  await new Promise(setImmediate);
  return {ui,node};
}

test("预览按乐句定位，拖动整段，调整终点并限制最长十秒",async()=>{
  const {ui,node}=await setup();
  const track=node("clipTrack");
  node("clipPhrase").value="0";
  node("clipPhrase").onchange();
  assert.equal(ui.options().start,12);
  const drag=(id,dx)=>{
    track.onpointerdown({target:node(id),button:0,clientX:200});
    track.onpointermove({clientX:200+dx});
    track.onlostpointercapture();
  };
  drag("clipWindow",100);
  assert.equal(ui.options().start,22);
  assert.equal(ui.options().seconds,5);
  drag("clipRight",150);
  assert.equal(ui.options().seconds,10);
  drag("clipLeft",20);
  assert.equal(ui.options().start,24);
  assert.equal(ui.options().seconds,8);
});

test("末尾片段按帧截断，拖动起点不会越过终点",async()=>{
  const {ui,node}=await setup();
  node("clipStart").valueAsNumber=99.5;
  node("clipStart").onchange();
  node("clipTen").onclick();
  assert.equal(ui.options().start,99.52);
  assert.ok(Math.abs(ui.options().seconds-.48)<1e-8);
  node("clipLeft").onkeydown({key:"ArrowRight",shiftKey:true,preventDefault(){}});
  assert.ok(Math.abs(ui.options().seconds-.04)<1e-8);
});
