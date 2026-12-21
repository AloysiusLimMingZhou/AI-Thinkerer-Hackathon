import {appendFileSync,mkdirSync,writeFileSync} from 'node:fs';
import {dirname,join} from 'node:path';
import {chromium} from 'playwright-core';
import {event} from './protocol.mjs';
import {installAlloyAudio} from './page-audio.mjs';
import {Playback} from './playback.mjs';

// A 100 ms frame this loud (s16 RMS) counts as someone speaking. Meet applies
// noise suppression before sending, so silence arrives close to zero.
const SPEAKING_RMS=250;
const JOIN_BUTTON=/^(ask to join|join now|join anyway)$/i;
const FAILED=/(you can.t join this video call|check your meeting code|invalid video call name|this video call has ended|meeting code has expired)/i;
const DENIED=/(denied your request|no one responded to your request|you can.t join this call)/i;
const ENDED=/(you left the meeting|you.ve been removed|you have been removed|the call has ended|meeting has ended|call ended for everyone|return to home screen)/i;
const ALONE=/(you.re the only one here|you are the only one here|no one else is here)/i;
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const visible=locator=>locator.isVisible().catch(()=>false);

// Real Chrome with a profile of its own, signed in once by hand (npm run setup).
// Playwright launches it muted, so the bot window never plays the meeting
// through this computer's speakers.
// --mute-audio silences the window's speakers only. Web Audio capture and the
// synthetic microphone keep working, so the PC running the bot stays quiet
// (Playwright adds it only for headless windows).
export const CHROME_ARGS=['--mute-audio','--autoplay-policy=no-user-gesture-required','--disable-blink-features=AutomationControlled','--no-first-run','--no-default-browser-check'];
export function launchChrome({chrome_path,profile_dir}){
 return chromium.launchPersistentContext(profile_dir,{executablePath:chrome_path,headless:false,viewport:null,
  args:CHROME_ARGS,
  ignoreDefaultArgs:['--enable-automation']});
}

// Up to one second of audio may arrive in a burst after a stall.
const AUDIO_BURST_FRAMES=10;

export class MeetCall{
 constructor({chrome_path,profile_dir,max_attendance_seconds=14400,emit,call,launch=launchChrome,onClosed=()=>{},clock=Date.now,
  poll=2000,joinSeconds=60,admissionSeconds=900,aloneSeconds=60,tileAloneSeconds=300}){
  Object.assign(this,{chrome_path,profile_dir,maxSeconds:max_attendance_seconds,emit,call,launch,onClosed,clock,poll,joinSeconds,admissionSeconds,aloneSeconds,tileAloneSeconds});
  this.admitted=false;this.closed=false;this.offset=0;this.lastAudio=0;this.context=null;this.page=null;this.playback=null;
 }
 scope(c){if(c.session_id!==this.call.session_id||c.generation!==this.call.generation)throw Error('stale_generation');}
 status(){
  return {gateway:!!this.context&&!this.closed,connection:this.admitted,decoder:!!this.context&&!this.closed,
   receiver:this.admitted&&this.clock()-this.lastAudio<5000,player:this.admitted,session_id:this.call.session_id,generation:this.call.generation};
 }
 async join(){
  try{this.context=await this.launch(this);}catch{throw Error('meet_browser_failed');}
  try{
   this.context.on('close',()=>{if(!this.closed)this.finish('browser_closed');});
   await this.context.exposeBinding('__alloyAudio',(source,audio,rms)=>this.onAudio(audio,rms,source));
   await this.context.addInitScript(installAlloyAudio);
   await this.context.grantPermissions(['microphone'],{origin:new URL(this.call.meeting_url).origin}).catch(()=>{});
   this.page=this.context.pages()[0]||await this.context.newPage();
   this.playback=new Playback({evaluate:(fn,arg)=>this.page.evaluate(fn,arg),emit:this.emit,call:this.call});
   await this.page.goto(this.call.meeting_url,{waitUntil:'domcontentloaded',timeout:30000});
   await this.prejoin();
  }catch(error){
   await this.debugDump('join_failed');
   await this.shutdown(false);
   throw Error(error.message==='meet_not_signed_in'?error.message:'meet_join_failed');
  }
  this.watch=this.monitor();
  return this.status();
 }
 // How much audio each frame of the page produced and how loud it was,
 // appended to data/meet-debug/audio-stats.log: every 10 s for the first
 // minute, when capture problems show, then every 5 minutes.
 audioStats(source,rms){
  if(!this.profile_dir)return;
  const key=source?.frame?(source.frame===this.page?.mainFrame()?'main ':'sub  ')+String(source.frame.url?.()||'').slice(0,90):'unknown';
  this.stats??={at:this.clock(),frames:{}};
  const f=this.stats.frames[key]??={frames:0,loud:0,max:0};
  f.frames++;if(rms>=SPEAKING_RMS)f.loud++;f.max=Math.max(f.max,rms||0);
  const every=this.clock()-(this.admittedAt||0)<60000?10000:300000;
  if(this.clock()-this.stats.at<every)return;
  try{
   const dir=join(dirname(this.profile_dir),'meet-debug');mkdirSync(dir,{recursive:true});
   const lines=Object.entries(this.stats.frames).map(([k,v])=>`  ${k} frames=${v.frames} loud=${v.loud} maxRms=${v.max}`);
   appendFileSync(join(dir,'audio-stats.log'),new Date(this.clock()).toISOString()+' credit='+(this.credit??0).toFixed(1)+'\n'+lines.join('\n')+'\n');
  }catch{}
  this.stats={at:this.clock(),frames:{}};
  this.pageSnapshot().then(line=>{try{appendFileSync(join(dirname(this.profile_dir),'meet-debug','audio-stats.log'),line+'\n');}catch{}});
 }
 // What the main page has: tracks attached to the capture mix, and the
 // media elements Meet plays the call through.
 async pageSnapshot(){
  if(!this.page)return '  page: none';
  const snap=await this.page.evaluate(()=>{
   const st=window.__alloy;
   const els=[...document.querySelectorAll('audio,video')].map(e=>{
    const tr=e.srcObject&&e.srcObject.getAudioTracks?e.srcObject.getAudioTracks():[];
    return e.tagName.toLowerCase()+'['+tr.map(t=>t.readyState+(t.muted?'/muted':'')+(st?.tracks.has(t.id)?'/mixed':'')).join(',')+']'+(e.paused?'paused':'');
   });
   return {stats:window.__alloyStats?.(),elements:els};
  }).catch(e=>({error:String(e).slice(0,120)}));
  return '  page: '+JSON.stringify(snap).slice(0,1500);
 }
 // A screenshot and the visible buttons, next to the bot profile, so a
 // failed join can be diagnosed from what the lobby actually showed.
 async debugDump(label){
  if(!this.page||!this.profile_dir)return;
  try{
   const dir=join(dirname(this.profile_dir),'meet-debug');mkdirSync(dir,{recursive:true});
   const stamp=new Date(this.clock()).toISOString().replace(/[:.]/g,'-');
   await this.page.screenshot({path:join(dir,stamp+'-'+label+'.png')}).catch(()=>{});
   const buttons=await this.page.evaluate(()=>[...document.querySelectorAll('button,[role=button]')]
    .filter(b=>b.offsetParent!==null).map(b=>(b.getAttribute('aria-label')||b.innerText||'').trim().slice(0,80)).filter(Boolean)).catch(()=>[]);
   writeFileSync(join(dir,stamp+'-'+label+'.txt'),'URL: '+this.page.url()+'\n\nButtons:\n'+buttons.join('\n')+'\n\nText:\n'+(await this.text()).slice(0,3000));
  }catch{}
 }
 // Post call.chat_message in the meeting chat, as Discord replies to /join
 // with the dashboard link. Hosts can turn chat off, so failure is reported,
 // not fatal.
 async postChat(){
  const text=this.call.chat_message;if(!text)return;
  const scope={session_id:this.call.session_id,generation:this.call.generation};
  const page=this.page,until=Date.now()+30000;
  const box=page.locator('textarea[aria-label*="send a message" i], [contenteditable="true"][aria-label*="send a message" i], textarea[placeholder*="send a message" i]').first();
  const open=page.locator('[aria-label*="chat with everyone" i], [aria-label*="open chat" i], [aria-label="Chat" i]').first();
  try{
   while(Date.now()<until&&!this.closed){
    if(!(await visible(box))){await this.clickIf(open);await sleep(1000);continue;}
    await box.fill(text);await box.press('Enter');await sleep(500);
    if(((await box.inputValue().catch(()=>''))||'').trim()===text.trim())
     await this.clickIf(page.locator('button[aria-label*="send" i]').first());
    return this.emit(event('meet_chat',{...scope,ok:true}));
   }
  }catch{}
  if(this.closed)return;
  await this.debugDump('chat_failed');
  this.emit(event('meet_chat',{...scope,ok:false,reason:'meet_chat_unavailable'}));
 }
 async text(){return this.page.evaluate(()=>(document.body?.innerText||'').slice(0,50000)).catch(()=>'');}
 async clickIf(locator){if(await visible(locator))await locator.click({timeout:2000}).catch(()=>{});}
 async inCall(){return visible(this.page.locator('[aria-label*="leave call" i]').first());}
 // The lobby: name for a signed-out window, camera off, synthetic mic on, then join.
 async prejoin(){
  const page=this.page,until=this.clock()+this.joinSeconds*1000;
  while(this.clock()<until&&!this.closed){
   if(/^https:\/\/accounts\.google\.com\//.test(page.url()))throw Error('meet_not_signed_in');
   if(FAILED.test(await this.text()))throw Error('meet_join_failed');
   await this.clickIf(page.getByRole('button',{name:/^(got it|dismiss)$/i}).first());
   const name=page.locator('input[aria-label="Your name" i], input[placeholder="Your name" i]').first();
   if(await visible(name)&&!(await name.inputValue().catch(()=>'x')))await name.fill(this.call.bot_name).catch(()=>{});
   await this.clickIf(page.locator('[aria-label*="turn off camera" i]').first());
   await this.clickIf(page.locator('[aria-label*="turn on microphone" i]').first());
   const join=page.getByRole('button',{name:JOIN_BUTTON}).first();
   if(await visible(join)&&await join.isEnabled().catch(()=>false)){await join.click({timeout:5000});return;}
   await sleep(1000);
  }
  throw Error('meet_join_failed');
 }
 // Wait to be let in, then watch for the end of the call or an empty room.
 async monitor(){
  try{
   const admitUntil=this.clock()+this.admissionSeconds*1000;
   while(!this.closed&&!this.admitted){
    if(await this.inCall()){this.admit();this.chatTask=this.postChat();break;}
    const text=await this.text();
    if(DENIED.test(text))return await this.finish('meet_denied');
    if(FAILED.test(text))return await this.finish('meet_join_failed');
    if(this.clock()>admitUntil)return await this.finish('meet_admission_timeout');
    await sleep(1000);
   }
   let missing=0,aloneSince=null,tilesSince=null;
   while(!this.closed){
    await sleep(this.poll);
    if(this.closed)return;
    const now=this.clock();
    if(now-this.admittedAt>=this.maxSeconds*1000)return await this.finish('maximum_duration',true);
    await this.clickIf(this.page.getByRole('button',{name:/^(got it|dismiss)$/i}).first());
    if(!await this.inCall()){
     const text=await this.text();
     if(ENDED.test(text)||++missing>=3)return await this.finish(/removed/i.test(text)?'removed':'meeting_ended');
     continue;
    }
    missing=0;
    const {said,tiles}=await this.alone();
    // Meet's own "only one here" is trusted after a minute. A single video
    // tile is weaker evidence (a presentation can hide tiles), so it needs longer.
    aloneSince=said?aloneSince??now:null;tilesSince=tiles===1?tilesSince??now:null;
    if((aloneSince!=null&&now-aloneSince>=this.aloneSeconds*1000)||(tilesSince!=null&&now-tilesSince>=this.tileAloneSeconds*1000))
     return await this.finish('empty_meeting',true);
   }
  }catch{if(!this.closed)await this.finish('browser_closed');}
 }
 async alone(){
  return this.page.evaluate(pattern=>{
   const ids=new Set([...document.querySelectorAll('[data-participant-id]')].map(e=>e.getAttribute('data-participant-id')));
   return {said:new RegExp(pattern,'i').test(document.body?.innerText||''),tiles:ids.size};
  },ALONE.source).catch(()=>({said:false,tiles:0}));
 }
 admit(){
  this.admitted=true;this.admittedAt=this.clock();this.lastAudio=this.clock();
  this.credit=AUDIO_BURST_FRAMES;this.creditAt=this.clock();this.reported=new Set();
  this.emit(event('health',this.status()));
 }
 // An audio_gap event is how the backend's log learns about dropped audio.
 gap(reason){
  if(this.reported.has(reason))return;this.reported.add(reason);
  this.emit(event('audio_gap',{session_id:this.call.session_id,generation:this.call.generation,spoken_at:new Date(this.clock()).toISOString(),reason}));
 }
 onAudio(audio,rms,source){
  if(!this.admitted||this.closed||typeof audio!=='string')return;
  this.audioStats(source,rms);
  // The init script runs in Meet's embedded frames too; only the top page's
  // mix is the call. A second copy would double the audio sent upstream.
  if(source?.frame&&this.page&&source.frame!==this.page.mainFrame())return this.gap('meet_subframe_audio');
  // Each frame is 100 ms. Never send faster than real time: the Live service
  // rejects input that runs ahead of the clock.
  const now=this.clock();
  this.credit=Math.min(AUDIO_BURST_FRAMES,this.credit+(now-this.creditAt)/100);this.creditAt=now;
  if(this.credit<1)return this.gap('meet_audio_over_realtime');
  this.credit-=1;
  this.lastAudio=this.clock();
  const participants=rms>=SPEAKING_RMS?[{id:'meet-audio',speaker:'Meet participant'}]:[];
  this.emit(event('live_audio',{session_id:this.call.session_id,generation:this.call.generation,offset_ms:this.offset,participants,pcm_base64:audio}));
  this.offset+=100;
 }
 async finish(reason,leave=false){
  if(this.closed)return;
  this.emit(event('disconnected',{session_id:this.call.session_id,generation:this.call.generation,reason}));
  await this.shutdown(leave);
 }
 async shutdown(leave=true){
  if(this.closed)return;this.closed=true;this.playback?.close();
  if(leave&&this.page){await this.clickIf(this.page.locator('[aria-label*="leave call" i]').first());await sleep(800);}
  await this.context?.close().catch(()=>{});
  this.onClosed();
 }
}
