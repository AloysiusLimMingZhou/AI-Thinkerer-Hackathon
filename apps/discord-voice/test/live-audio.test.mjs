import test from 'node:test';
import assert from 'node:assert/strict';
import {LiveCapture,expandPCM} from '../src/live-audio.mjs';

test('live mixer preserves wall-clock duration for overlapping speakers',()=>{
 const frames=[];const capture=new LiveCapture({emit:e=>frames.push(e),autoTick:false,call:{session_id:'s',generation:'g'}});
 const packet=Buffer.alloc(19200);for(let i=0;i<packet.length;i+=2)packet.writeInt16LE(300,i);
 capture.push('one','Jamie',packet);capture.push('two','Sam',packet);
 capture.tick();
 const pcm=Buffer.from(frames[0].pcm_base64,'base64');
 assert.equal(pcm.length,3200);assert.equal(pcm.readInt16LE(0),600);
 assert.deepEqual(frames[0].participants.map(p=>p.id),['one','two']);
 capture.tick();assert.equal(frames[1].offset_ms,100);assert.deepEqual(frames[1].participants,[]);
 capture.close();
});

test('live PCM playback expands mono16k to stereo48k without buffering a whole reply',()=>{
 const pcm=Buffer.alloc(3200);pcm.writeInt16LE(900,0);
 const expanded=expandPCM(pcm);
 assert.equal(expanded.length,19200);assert.equal(expanded.readInt16LE(0),900);assert.equal(expanded.readInt16LE(2),900);
 assert.throws(()=>expandPCM(Buffer.alloc(3)));
});

test('live capture drops an undecodable packet and fails only on a sustained run',async()=>{
 const {EventEmitter}=await import('node:events');
 const events=[];const capture=new LiveCapture({emit:e=>events.push(e),autoTick:false,call:{session_id:'s',generation:'g'}});
 const stream=new EventEmitter();stream.destroyed=false;stream.destroy=()=>{stream.destroyed=true;};
 const call={session_id:'s',generation:'g',self_id:'bot'};
 capture.subscribe({subscribe:()=>stream},{id:'human',displayName:'Jamie',user:{bot:false}},call);
 const garbage=Buffer.from([0xff,0xff,0xff,0xff,0xff,0xff,0xff,0xff]);
 stream.emit('data',garbage);
 assert.equal(events.filter(e=>e.type==='audio_gap').length,0);
 assert.equal(stream.destroyed,false);assert.equal(capture.healthy,true);
 stream.emit('data',Buffer.from([0xf8,0xff,0xfe]));
 for(let i=0;i<149;i++)stream.emit('data',garbage);
 assert.equal(stream.destroyed,false);
 stream.emit('data',garbage);
 assert.equal(events.filter(e=>e.type==='audio_gap'&&e.reason==='decoder_failed').length,1);
 assert.equal(stream.destroyed,true);
 capture.close();
});

test('live capture keeps pace with the real clock when the timer fires late',()=>{
 // Windows fires a 100 ms interval about every 109 ms; one frame per tick
 // would let speech queue up and eventually be dropped.
 let now=0;const frames=[];
 const capture=new LiveCapture({emit:e=>frames.push(e),autoTick:false,clock:()=>now,call:{session_id:'s',generation:'g'}});
 const packet=Buffer.alloc(19200*10);
 capture.push('one','Jamie',packet);
 for(let i=0;i<10;i++){now+=109;capture.pump();}
 assert.equal(frames.length,10);
 assert.equal(capture.inputs.has('one'),false);
 now+=9;capture.pump();assert.equal(frames.length,10);
 now+=1;capture.pump();assert.equal(frames.length,11);
 capture.close();
});
