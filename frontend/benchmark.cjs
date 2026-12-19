const {performance} = require("node:perf_hooks");
const {peaks} = require("./load-timeline.cjs");
const samples = Float32Array.from({length:180*16000}, (_,i)=>Math.sin(i*.1728));
const track = {sampleRate:16000, getChannelData:()=>samples};
const view = {start:0,end:180,width:1920,gutter:0};
function bench(fn, batch) {
  fn();
  const times = [];
  for (let trial=0;trial<31;trial++) {
    const start = performance.now();
    for (let i=0;i<batch;i++) fn();
    times.push((performance.now()-start)/batch);
  }
  times.sort((a,b)=>a-b);
  return {median_ms:times[15], p95_ms:times[29], batch};
}
console.log(JSON.stringify({node:process.version, seconds:180, pixels:1920,
  rebuild:bench(()=>peaks({...track},view),1),
  cached:bench(()=>peaks(track,view),10000)},null,2));
