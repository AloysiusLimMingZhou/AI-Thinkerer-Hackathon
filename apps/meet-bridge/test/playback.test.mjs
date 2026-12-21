import test from 'node:test';
import assert from 'node:assert/strict';
import {Playback} from '../src/playback.mjs';
function setup(result={wait:.25,underruns:2}){
 const events=[],calls=[],timers=[];
 const p=new Playback({evaluate:async(fn,arg)=>{calls.push(arg);return String(fn).includes('__alloyEnd')?result:0;},emit:e=>events.push(e),
  call:{session_id:'s',generation:'g'},setTimer:(fn,ms)=>{timers.push({fn,ms});return timers.length;},clearTimer:()=>{}});
 return {p,events,calls,timers};
}
const audio=Buffer.alloc(320).toString('base64');
test('first chunk is queued and playing; completion waits for the page',async()=>{
 const {p,events,timers}=setup();
 await p.pcm({key:'a',audio_base64:audio});await p.pcm({key:'a',audio_base64:audio});
 assert.deepEqual(events.map(e=>e.state),['queued','playing']);
 await p.pcmEnd({key:'a'});
 assert.equal(timers[0].ms,350);timers[0].fn();
 assert.deepEqual(events.at(-1),{protocol_version:1,type:'playback',session_id:'s',generation:'g',key:'a',state:'completed',underruns:2});
});
test('stop cancels unfinished replies and mute refuses audio',async()=>{
 const {p,events}=setup();
 await p.pcm({key:'a',audio_base64:audio});await p.stop();
 assert.equal(events.at(-1).state,'cancelled');
 await p.mute(true);
 await assert.rejects(p.pcm({key:'b',audio_base64:audio}),/speech_muted/);
});
