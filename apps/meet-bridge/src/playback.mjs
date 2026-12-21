import {event} from './protocol.mjs';
// Reply audio goes to the page in order. Acks match the Discord worker's:
// queued and playing on the first chunk, completed once the page has played
// the last scheduled sample, cancelled on stop.
export class Playback{
 constructor({evaluate,emit,call,setTimer=setTimeout,clearTimer=clearTimeout}){
  Object.assign(this,{evaluate,emit,call,setTimer,clearTimer});
  this.keys=new Map();this.muted=false;this.chain=Promise.resolve();
 }
 ack(key,state,extra={}){this.emit(event('playback',{session_id:this.call.session_id,generation:this.call.generation,key,state,...extra}));}
 // Page calls run one at a time so chunks are scheduled in arrival order.
 run(fn,arg){const next=this.chain.then(()=>this.evaluate(fn,arg));this.chain=next.catch(()=>{});return next;}
 async pcm(c){
  if(this.muted)throw Error('speech_muted');
  if(!this.keys.has(c.key)){
   if(this.keys.size>=4)throw Error('queue_full');
   this.keys.set(c.key,{timer:null});this.ack(c.key,'queued');this.ack(c.key,'playing');
  }
  await this.run(([key,audio])=>window.__alloyPlay(key,audio),[c.key,c.audio_base64]);
 }
 async pcmEnd(c){
  const item=this.keys.get(c.key);if(!item||item.timer)return;
  const {wait,underruns}=await this.run(key=>window.__alloyEnd(key),c.key);
  item.timer=this.setTimer(()=>{if(this.keys.get(c.key)!==item)return;this.keys.delete(c.key);this.ack(c.key,'completed',{underruns});},Math.round(wait*1000)+100);
 }
 async stop(){
  const keys=[...this.keys];this.keys.clear();
  for(const [,item] of keys)if(item.timer)this.clearTimer(item.timer);
  try{await this.run(()=>window.__alloyStop());}finally{for(const [key] of keys)this.ack(key,'cancelled');}
 }
 async mute(muted){this.muted=muted;if(muted)await this.stop();}
 close(){for(const item of this.keys.values())if(item.timer)this.clearTimer(item.timer);this.keys.clear();}
}
