import test from 'node:test';
import assert from 'node:assert/strict';
import {EventEmitter,once} from 'node:events';
import {PassThrough} from 'node:stream';
import {AudioCapture,normalizePCM,decodePacket} from '../src/audio.mjs';
import {readFile} from 'node:fs/promises';
test('real Opus fixture becomes finite mono 16kHz WAV',async()=>{
 const packet=Buffer.from((await readFile(new URL('./fixtures/opus.json',import.meta.url),'utf8')).trim(),'base64');
 const pcm=decodePacket(packet);
 const wav=await normalizePCM(pcm,{ffmpegPath:process.env.FFMPEG_PATH||'ffmpeg'});
 assert.equal(wav.readUInt32LE(24),16000);assert.equal(wav.readUInt16LE(22),1);assert.equal(wav.readUInt16LE(34),16);
 assert.equal(wav.readUInt32LE(40),wav.length-44);
});
test('capture splits at fifteen seconds',async()=>{
 const clips=[],streams=[]; const receiver={subscribe(){const s=new PassThrough({objectMode:true});streams.push(s);return s;}};
 const capture=new AudioCapture({emit:e=>clips.push(e),clock:()=>100000,decode:()=>Buffer.alloc(48000*4),normalize:async p=>Buffer.alloc(44+p.length/6)});
 capture.subscribe(receiver,{id:'human',displayName:'Alloy',user:{bot:false}},{session_id:'s',generation:'g',self_id:'bot'});
 for(let i=0;i<31;i++)streams[0].write(Buffer.from([1]));
 streams[0].end(); await once(streams[0],'end'); await capture.drain();
 assert.deepEqual(clips.map(x=>Buffer.from(x.wav_base64,'base64').length),[480044,480044,32044]);
 assert.equal(new Date(clips[1].spoken_at)-new Date(clips[0].spoken_at),15000);
 assert.equal(new Set(clips.map(x=>x.event_id)).size,3);
 capture.close();
});
test('decoder failure degrades receive and bots have no stream',async()=>{
 const events=[];let streams=0;const stream=new PassThrough({objectMode:true});
 const capture=new AudioCapture({emit:e=>events.push(e),decode:()=>{throw Error('bad');}});
 const receiver={subscribe(){streams++;return stream;}};
 const call={session_id:'s',generation:'g',self_id:'self'};
 capture.subscribe(receiver,{id:'self',user:{bot:false}},call);
 capture.subscribe(receiver,{id:'bot',user:{bot:true}},call);
 assert.equal(streams,0);
 capture.subscribe(receiver,{id:'human',displayName:'Human',user:{bot:false}},call);
 stream.write(Buffer.from([1]));await capture.drain();
 assert.equal(events[0].type,'audio_gap');assert.equal(capture.healthy,false);capture.close();
});
test('a short pause does not split one question into two clips',async()=>{
 const clips=[],streams=[]; const receiver={subscribe(){const s=new PassThrough({objectMode:true});streams.push(s);return s;}};
 const capture=new AudioCapture({emit:e=>clips.push(e),clock:()=>100000,decode:()=>Buffer.alloc(4800*4),normalize:async p=>Buffer.alloc(44+p.length),mergeMs:200});
 const member={id:'human',displayName:'Jamie',user:{bot:false}},call={session_id:'s',generation:'g',self_id:'bot'};
 capture.subscribe(receiver,member,call);
 streams[0].write(Buffer.from([1]));streams[0].end();await once(streams[0],'end');
 capture.subscribe(receiver,member,call);
 streams[1].write(Buffer.from([1]));streams[1].end();await once(streams[1],'end');
 await capture.drain();
 assert.equal(clips.length,1);
 // two 0.1 s parts plus a 0.25 s join silence
 assert.equal(Buffer.from(clips[0].wav_base64,'base64').length,44+(4800*4*2+12000*4));
 capture.close();
});
test('a long pause still produces separate clips',async()=>{
 const clips=[],streams=[]; const receiver={subscribe(){const s=new PassThrough({objectMode:true});streams.push(s);return s;}};
 const capture=new AudioCapture({emit:e=>clips.push(e),decode:()=>Buffer.alloc(4800*4),normalize:async p=>Buffer.alloc(44+p.length),mergeMs:20});
 const member={id:'human',displayName:'Jamie',user:{bot:false}},call={session_id:'s',generation:'g',self_id:'bot'};
 capture.subscribe(receiver,member,call);
 streams[0].write(Buffer.from([1]));streams[0].end();await once(streams[0],'end');
 await new Promise(r=>setTimeout(r,80));
 capture.subscribe(receiver,member,call);
 streams[1].write(Buffer.from([1]));streams[1].end();await once(streams[1],'end');
 await capture.drain();
 assert.equal(clips.length,2);assert.notEqual(clips[0].event_id,clips[1].event_id);
 capture.close();
});
test('held clips count toward the eight-speaker capture cap',async()=>{
 const clips=[],streams=new Map(); const receiver={subscribe(id){const s=new PassThrough({objectMode:true});streams.set(id,s);return s;}};
 const capture=new AudioCapture({emit:e=>clips.push(e),clock:()=>100000,decode:()=>Buffer.alloc(4800*4),normalize:async p=>Buffer.alloc(44+p.length),mergeMs:60000});
 const call={session_id:'s',generation:'g',self_id:'bot'},member=id=>({id,displayName:id,user:{bot:false}});
 for(let i=0;i<8;i++){capture.subscribe(receiver,member('p'+i),call);const s=streams.get('p'+i);s.write(Buffer.from([1]));s.end();await once(s,'end');}
 assert.equal(capture.held.size,8);
 for(let i=8;i<16;i++)capture.subscribe(receiver,member('p'+i),call);
 // Each newcomer flushes the oldest held clip rather than growing past the cap.
 assert.ok(capture.streams.size+capture.held.size<=8);
 assert.equal(clips.filter(e=>e.type==='audio_gap').length,0);
 await capture.drain();
 assert.equal(clips.filter(e=>e.type==='utterance').length,8);
 capture.close();
});
