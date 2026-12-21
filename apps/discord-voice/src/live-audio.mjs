import OpusScript from 'opusscript';
import {event} from './protocol.mjs';

// Discord sends stereo 48 kHz PCM. Average groups of three stereo samples into
// mono 16 kHz, then mix speakers on one wall-clock timeline, never concatenate them.
export class LiveCapture{
 constructor({emit,call,autoTick=true,endBehavior=1,clock=()=>performance.now()}){
  Object.assign(this,{emit,call,endBehavior,clock});this.inputs=new Map();this.streams=new Map();this.offset=0;this.healthy=true;this.closed=false;
  this.start=clock();
  // Timers fire late (about 109 ms for 100 ms on Windows), so each wake-up
  // sends every frame the real clock says is due, never just one.
  if(autoTick)this.timer=setInterval(()=>this.pump(),20);
 }
 pump(){
  const due=Math.floor((this.clock()-this.start)/100);
  for(let n=0;!this.closed&&this.offset/100<due&&n<50;n++)this.tick();
 }
 push(id,speaker,pcm){
  if(this.closed||pcm.length%12)return;
  let input=this.inputs.get(id);
  if(!input){if(this.inputs.size>=8)return;input={speaker,parts:[],size:0};this.inputs.set(id,input);}
  if(input.size+pcm.length/6>32000){this.healthy=false;return;}
  const mono=Buffer.alloc(pcm.length/6);
  for(let at=0,out=0;at<pcm.length;at+=12,out+=2){let sum=0;for(let j=0;j<12;j+=2)sum+=pcm.readInt16LE(at+j);mono.writeInt16LE(Math.round(sum/6),out);}
  input.parts.push(mono);input.size+=mono.length;
 }
 tick(){
  if(this.closed)return;
  const sums=new Int32Array(1600),participants=[];
  for(const [id,input] of this.inputs){
   const pending=Buffer.concat(input.parts);const take=Math.min(3200,pending.length);
   if(take)participants.push({id,speaker:input.speaker});
   for(let at=0;at<take;at+=2)sums[at/2]+=pending.readInt16LE(at);
   const rest=pending.subarray(take);input.parts=rest.length?[rest]:[];input.size=rest.length;
   if(!rest.length&&!this.streams.has(id))this.inputs.delete(id);
  }
  const pcm=Buffer.alloc(3200);for(let i=0;i<1600;i++)pcm.writeInt16LE(Math.max(-32768,Math.min(32767,sums[i])),i*2);
  this.emit(event('live_audio',{session_id:this.call.session_id,generation:this.call.generation,offset_ms:this.offset,participants,pcm_base64:pcm.toString('base64')}));this.offset+=100;
 }
 subscribe(receiver,member,call){
  const id=member?.id;if(this.closed||!id||member.user?.bot||id===call.self_id||this.streams.has(id))return;
  if(this.streams.size>=8)return;
  const stream=receiver.subscribe(id,{end:{behavior:this.endBehavior,duration:500}});
  const decoder=new OpusScript(48000,2,OpusScript.Application.AUDIO);this.streams.set(id,stream);
  const fail=reason=>{this.healthy=false;this.emit(event('audio_gap',{session_id:call.session_id,generation:call.generation,participant_id:id,spoken_at:new Date().toISOString(),reason}));stream.destroy();};
  // A packet that cannot be decoded (seen right after joining, before the call's
  // encryption settles) is dropped. Only about three seconds of consecutive
  // failures means the decoder itself is broken.
  let bad=0;
  stream.on('data',packet=>{
   let pcm;
   try{pcm=Buffer.from(decoder.decode(packet));bad=0;}catch{if(++bad>=150)fail('decoder_failed');return;}
   this.push(id,(member.displayName||member.user?.username||'Unknown participant').slice(0,100),pcm);
  });
  let ended=false;const end=()=>{if(ended)return;ended=true;decoder.delete();this.streams.delete(id);};
  stream.once('end',end);stream.once('close',end);stream.once('error',()=>{fail('receive_failed');end();});
 }
 close(){this.closed=true;clearInterval(this.timer);for(const stream of this.streams.values())stream.destroy();this.streams.clear();this.inputs.clear();}
}

export function expandPCM(pcm){
 if(!Buffer.isBuffer(pcm)||!pcm.length||pcm.length%2||pcm.length>32000)throw Error('invalid_pcm');
 const out=Buffer.alloc(pcm.length*6);
 for(let at=0,dest=0;at<pcm.length;at+=2){
  const first=pcm.readInt16LE(at),next=at+2<pcm.length?pcm.readInt16LE(at+2):first;
  for(let j=0;j<3;j++){const value=Math.round(first+(next-first)*j/3);out.writeInt16LE(value,dest);out.writeInt16LE(value,dest+2);dest+=4;}
 }
 return out;
}
