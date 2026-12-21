import test from 'node:test';
import assert from 'node:assert/strict';
import {MeetCall} from '../src/call.mjs';

function call(){
 const events=[];let now=0;
 const main={name:'main'};
 const c=new MeetCall({emit:e=>events.push(e),call:{session_id:'s',generation:'g',meeting_url:'https://meet.google.com/abc-defg-hij'},clock:()=>now});
 c.page={mainFrame:()=>main};c.admit();
 return {c,events,main,tick:ms=>{now+=ms;},audio:()=>events.filter(e=>e.type==='live_audio')};
}

test('audio from an embedded frame is not forwarded',()=>{
 const {c,events,main,audio}=call();
 c.onAudio('AAAA',0,{frame:{name:'iframe'}});
 c.onAudio('AAAA',0,{frame:main});
 assert.equal(audio().length,1);
 assert.ok(events.some(e=>e.type==='audio_gap'&&e.reason==='meet_subframe_audio'));
});

test('audio is never forwarded faster than real time',()=>{
 const {c,events,main,tick,audio}=call();
 // Ten seconds of call at double rate: 200 frames offered, about 100 allowed.
 for(let i=0;i<200;i++){c.onAudio('AAAA',0,{frame:main});tick(50);}
 assert.ok(audio().length<=112,`forwarded ${audio().length}`);
 assert.ok(audio().length>=95,`forwarded ${audio().length}`);
 assert.ok(events.some(e=>e.type==='audio_gap'&&e.reason==='meet_audio_over_realtime'));
});

test('real-time audio is all forwarded',()=>{
 const {c,main,tick,audio}=call();
 for(let i=0;i<300;i++){c.onAudio('AAAA',0,{frame:main});tick(100);}
 assert.equal(audio().length,300);
});

test('the bot window is launched muted so the host PC stays silent',async()=>{
 const {CHROME_ARGS}=await import('../src/call.mjs');
 assert.ok(CHROME_ARGS.includes('--mute-audio'));
});
