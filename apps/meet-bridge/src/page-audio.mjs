// Runs inside the Meet page before Meet's own scripts. It is passed to
// Playwright as a function, so it must not use anything from this module.
//
// Hearing: every remote WebRTC audio track is mixed into one 16 kHz mono
// stream and handed to Node in 100 ms frames through window.__alloyAudio.
// Speaking: getUserMedia returns a synthetic microphone that plays the PCM
// Node sends through window.__alloyPlay. The real microphone and camera are
// never opened, and the bot shows no camera at all.
export function installAlloyAudio(){
 if(window.__alloy)return;
 const RATE=16000,FRAME=1600;
 const state={ctx:null,mixer:null,dest:null,out:null,buf:new Float32Array(FRAME),fill:0,tracks:new Map(),
  playHead:0,sources:new Set(),current:null,underruns:0,frames:0,own:new Set()};
 window.__alloy=state;

 function flush(){
  const pcm=new Int16Array(FRAME);let sum=0;
  for(let i=0;i<FRAME;i++){const s=Math.max(-1,Math.min(1,state.buf[i]));const v=Math.round(s*32767);pcm[i]=v;sum+=v*v;}
  state.fill=0;state.frames++;
  const bytes=new Uint8Array(pcm.buffer);let bin='';
  for(let i=0;i<bytes.length;i+=0x8000)bin+=String.fromCharCode.apply(null,bytes.subarray(i,i+0x8000));
  if(typeof window.__alloyAudio==='function')window.__alloyAudio(btoa(bin),Math.round(Math.sqrt(sum/FRAME)));
 }

 function context(){
  if(state.ctx)return state.ctx;
  const c=new AudioContext({sampleRate:RATE});state.ctx=c;
  state.mixer=c.createGain();
  // ScriptProcessor, not an AudioWorklet: a worklet needs a module URL that
  // the page's content security policy may refuse.
  const collector=c.createScriptProcessor(2048,1,1);
  state.mixer.connect(collector);
  const sink=c.createGain();sink.gain.value=0;collector.connect(sink);sink.connect(c.destination);
  collector.onaudioprocess=e=>{
   const data=e.inputBuffer.getChannelData(0);
   for(let i=0;i<data.length;i++){state.buf[state.fill++]=data[i];if(state.fill===FRAME)flush();}
  };
  state.collector=collector;
  state.dest=c.createMediaStreamDestination();state.own.add(state.dest.stream.getAudioTracks()[0].id);
  state.out=c.createGain();state.out.connect(state.dest);
  const resume=()=>{if(c.state!=='running')c.resume().catch(()=>{});};
  resume();setInterval(resume,1000);
  return c;
 }

 function attach(track){
  // own: the synthetic microphone; the bot must never hear its own voice.
  if(!track||track.kind!=='audio'||state.tracks.has(track.id)||state.own.has(track.id))return;
  state.tracks.set(track.id,null);
  const c=context();const stream=new MediaStream([track]);
  // Chrome only decodes a remote WebRTC track into Web Audio while a media
  // element is also playing it. The element stays muted.
  const element=new Audio();element.muted=true;element.srcObject=stream;element.play().catch(()=>{});
  const source=c.createMediaStreamSource(stream);source.connect(state.mixer);
  state.tracks.set(track.id,{source,element,track});
  track.addEventListener('ended',()=>{source.disconnect();element.srcObject=null;state.tracks.delete(track.id);});
 }

 // Meet takes RTCPeerConnection from a blank iframe and plays the call
 // through Web Audio, so a replaced window.RTCPeerConnection or a media
 // element scan never sees the voices. Instead every realm's prototypes are
 // patched: this window now, and each same-origin iframe the moment page code
 // first reaches into it. Track ids keep the paths from mixing a voice twice.
 state.seen={realms:0,remote:0,streamSources:0,srcObject:0};
 function attachStream(stream){
  if(!stream||typeof stream.getAudioTracks!=='function')return;
  for(const track of stream.getAudioTracks())attach(track);
  if(typeof stream.addEventListener==='function')stream.addEventListener('addtrack',e=>attach(e.track));
 }
 function attachReceivers(pc){
  try{for(const r of pc.getReceivers())if(r.track&&r.track.kind==='audio')attach(r.track);}catch{}
 }
 function wrap(proto,name,after){
  const original=proto&&proto[name];if(typeof original!=='function'||original.__alloy)return;
  const wrapped=function(...args){const result=original.apply(this,args);try{after(this,args,result);}catch{}return result;};
  wrapped.__alloy=true;proto[name]=wrapped;
 }
 function hookRealm(win){
  try{if(!win||win.__alloyHooked)return;win.__alloyHooked=true;}catch{return;}
  state.seen.realms++;
  const pc=win.RTCPeerConnection&&win.RTCPeerConnection.prototype;
  wrap(pc,'setRemoteDescription',(self,_args,result)=>{
   state.seen.remote++;
   if(!self.__alloyTrack){self.__alloyTrack=true;self.addEventListener('track',e=>attach(e.track));}
   Promise.resolve(result).then(()=>attachReceivers(self),()=>{});
  });
  const ac=win.AudioContext&&win.AudioContext.prototype;
  wrap(ac,'createMediaStreamSource',(_self,args)=>{state.seen.streamSources++;attachStream(args[0]);});
  const media=win.HTMLMediaElement&&Object.getOwnPropertyDescriptor(win.HTMLMediaElement.prototype,'srcObject');
  if(media&&media.set&&!media.set.__alloy){
   const set=function(value){media.set.call(this,value);try{if(value){state.seen.srcObject++;attachStream(value);}}catch{}};
   set.__alloy=true;
   Object.defineProperty(win.HTMLMediaElement.prototype,'srcObject',{configurable:true,enumerable:media.enumerable,get:media.get,set});
  }
  for(const [proto,name] of [[win.HTMLIFrameElement?.prototype,'contentWindow'],[win.HTMLIFrameElement?.prototype,'contentDocument']]){
   const d=proto&&Object.getOwnPropertyDescriptor(proto,name);if(!d||!d.get||d.get.__alloy)continue;
   const get=function(){const v=d.get.call(this);try{hookRealm(name==='contentWindow'?v:v&&v.defaultView);}catch{}return v;};
   get.__alloy=true;Object.defineProperty(proto,name,{configurable:true,enumerable:d.enumerable,get});
  }
 }
 hookRealm(window);
 setInterval(()=>{try{for(const el of document.querySelectorAll('audio,video'))attachStream(el.srcObject);}catch{}},500);

 const devices=navigator.mediaDevices;
 if(devices&&devices.getUserMedia){
  const native=devices.getUserMedia.bind(devices);
  // The bot has no camera: a video-only request fails as if none were
  // plugged in, and a combined request gets the microphone alone.
  devices.getUserMedia=async(constraints={})=>{
   if(!constraints.audio){
    if(constraints.video)throw new DOMException('Requested device not found','NotFoundError');
    return native(constraints);
   }
   context();const mic=state.dest.stream.getAudioTracks()[0].clone();state.own.add(mic.id);
   return new MediaStream([mic]);
  };
 }
 if(devices&&devices.enumerateDevices){
  const list=devices.enumerateDevices.bind(devices);
  devices.enumerateDevices=async()=>(await list()).filter(d=>d.kind!=='videoinput');
 }

 // Reply audio: 16 kHz mono s16le chunks for one reply key at a time. A new
 // reply starts 0.3 s ahead so uneven delivery does not run the stream dry.
 window.__alloyPlay=(key,b64)=>{
  const c=context();const bin=atob(b64);const n=bin.length>>1;if(!n)return 0;
  const samples=new Float32Array(n);
  for(let i=0;i<n;i++){let v=bin.charCodeAt(2*i)|(bin.charCodeAt(2*i+1)<<8);if(v>=32768)v-=65536;samples[i]=v/32768;}
  const buffer=c.createBuffer(1,n,RATE);buffer.copyToChannel(samples,0);
  const source=c.createBufferSource();source.buffer=buffer;source.connect(state.out);
  const now=c.currentTime;
  if(state.current!==key){state.current=key;state.underruns=0;state.playHead=Math.max(state.playHead,now+.3);}
  else if(state.playHead<now+.02){state.underruns++;state.playHead=now+.1;}
  source.start(state.playHead);state.playHead+=n/RATE;
  state.sources.add(source);source.onended=()=>state.sources.delete(source);
  return state.playHead-now;
 };
 window.__alloyEnd=key=>{
  const c=context();
  const result={wait:Math.max(0,state.playHead-c.currentTime),underruns:state.current===key?state.underruns:0};
  if(state.current===key)state.current=null;
  return result;
 };
 window.__alloyStop=()=>{
  for(const source of state.sources){try{source.stop();}catch{}}
  state.sources.clear();state.current=null;state.playHead=0;
 };
 window.__alloyStats=()=>({tracks:state.tracks.size,frames:state.frames,context:state.ctx?.state||'none',seen:state.seen,
  mixed:[...state.tracks.values()].filter(Boolean).map(t=>t.track.readyState+(t.track.muted?'/muted':''))});
 // Start the audio graph now, so frames flow even before anyone speaks.
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',()=>context(),{once:true});else context();
}
