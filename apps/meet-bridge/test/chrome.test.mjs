// Drives real Chrome against a local fake Meet page. Skipped without Chrome.
import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import {readFileSync,existsSync,mkdtempSync,rmSync} from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {MeetCall} from '../src/call.mjs';
const chrome=['C:/Program Files/Google/Chrome/Application/chrome.exe','/Applications/Google Chrome.app/Contents/MacOS/Google Chrome','/usr/bin/google-chrome'].find(existsSync);
const page=readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)),'fake-meet.html'));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function until(check,ms=15000){const end=Date.now()+ms;while(Date.now()<end){const v=await check();if(v)return v;await sleep(100);}throw Error('timed out');}
function sine(ms,hz=440){const n=16*ms,b=Buffer.alloc(n*2);for(let i=0;i<n;i++)b.writeInt16LE(Math.round(Math.sin(2*Math.PI*hz*i/16000)*12000),i*2);return b;}
async function start(mode='',extra={}){
 const server=http.createServer((_,res)=>{res.writeHead(200,{'content-type':'text/html'});res.end(page);});
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const profile=mkdtempSync(path.join(os.tmpdir(),'alloy-meet-'));
 const events=[];
 const call=new MeetCall({chrome_path:chrome,profile_dir:profile,emit:e=>events.push(e),poll:200,aloneSeconds:60,
  call:{session_id:'s',generation:'g',meeting_url:`http://127.0.0.1:${server.address().port}/abc-defg-hij${mode}`,bot_name:'Alloy (notetaker)',...extra}});
 const done=async()=>{await call.shutdown(false);server.close();await sleep(1000);try{rmSync(profile,{recursive:true,force:true,maxRetries:5,retryDelay:300});}catch{}};
 return {call,events,done};
}
test('joins, hears the call, speaks into it, and notices the end',{skip:!chrome,timeout:90000},async()=>{
 const {call,events,done}=await start();
 try{
  await call.join();
  assert.equal(await call.page.evaluate(()=>window.joinedAs),'Alloy (notetaker)');
  await until(()=>events.find(e=>e.type==='health'&&e.connection));
  const heard=await until(()=>events.find(e=>e.type==='live_audio'&&e.participants.length));
  assert.equal(Buffer.from(heard.pcm_base64,'base64').length,3200);
  const pcm=sine(600);
  for(let at=0;at<pcm.length;at+=3200)await call.playback.pcm({key:'reply',audio_base64:pcm.subarray(at,at+3200).toString('base64')});
  await call.playback.pcmEnd({key:'reply'});
  await until(()=>events.find(e=>e.type==='playback'&&e.key==='reply'&&e.state==='completed'));
  assert.ok(await call.page.evaluate(()=>window.peak)>.1,'the reply reached the call microphone');
  await call.page.evaluate(()=>endForEveryone());
  const gone=await until(()=>events.find(e=>e.type==='disconnected'));
  assert.equal(gone.reason,'meeting_ended');
  assert.equal(call.closed,true);
 }finally{await done();}
});
test('reports a denied request',{skip:!chrome,timeout:60000},async()=>{
 const {call,events,done}=await start('?mode=deny');
 try{
  await call.join();
  const gone=await until(()=>events.find(e=>e.type==='disconnected'));
  assert.equal(gone.reason,'meet_denied');
 }finally{await done();}
});

test('hears a call whose connections the page hook cannot see',{skip:!chrome,timeout:90000},async()=>{
 const {call,events,done}=await start('?mode=pristine');
 try{
  await call.join();
  await until(()=>events.find(e=>e.type==='health'&&e.connection));
  const heard=await until(()=>events.find(e=>e.type==='live_audio'&&e.participants.length),20000);
  assert.ok(heard);
 }finally{await done();}
});

test('offers Meet no camera',{skip:!chrome,timeout:90000},async()=>{
 const {call,done}=await start();
 try{
  await call.join();
  const seen=await call.page.evaluate(async()=>{
   const kinds=(await navigator.mediaDevices.enumerateDevices()).map(d=>d.kind);
   let video='granted';try{await navigator.mediaDevices.getUserMedia({video:true});}catch(e){video=e.name;}
   const both=await navigator.mediaDevices.getUserMedia({audio:true,video:true});
   return {kinds,video,both:both.getTracks().map(t=>t.kind)};
  });
  assert.ok(!seen.kinds.includes('videoinput'));
  assert.equal(seen.video,'NotFoundError');
  assert.deepEqual(seen.both,['audio']);
 }finally{await done();}
});

test('hears a call played through Web Audio from hidden connections',{skip:!chrome,timeout:90000},async()=>{
 const {call,events,done}=await start('?mode=webaudio');
 try{
  await call.join();
  await until(()=>events.find(e=>e.type==='health'&&e.connection));
  assert.ok(await until(()=>events.find(e=>e.type==='live_audio'&&e.participants.length),20000));
 }finally{await done();}
});

test('posts the minutes link in the meeting chat once admitted',{skip:!chrome,timeout:90000},async()=>{
 const text='Alloy is taking notes. Minutes: https://example.test/meetings/s';
 const {call,events,done}=await start('',{chat_message:text});
 try{
  await call.join();
  const sent=await until(()=>events.find(e=>e.type==='meet_chat'),20000);
  assert.equal(sent.ok,true);
  assert.deepEqual(await call.page.evaluate(()=>window.chat),[text]);
 }finally{await done();}
});
