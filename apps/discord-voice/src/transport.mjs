import {Readable,PassThrough} from 'node:stream';
import {LiveCapture,expandPCM} from './live-audio.mjs';
import {AudioCapture,decoderAvailable} from './audio.mjs';
import {event,media,MAX_MP3} from './protocol.mjs';
// Live reply audio: 48 kHz stereo s16le is 192 bytes per ms.
// Live's audio arrives unevenly; 0.4 s of cushion keeps the stream from running
// dry mid-word, where the player would insert silence (heard as stutter).
const LEAD_IN_BYTES=9600,PREBUFFER_BYTES=76800,PREBUFFER_MS=300,BYTES_PER_MS=192;
export class VoiceTransport{
 constructor({voice,client,ffmpegPath='ffmpeg',emit,clock=Date.now,autoTick=true,maxAttendanceSeconds=14400}){
  Object.assign(this,{voice,client,ffmpegPath,emit,clock,autoTick,maxAttendanceSeconds});this.call=null;this.queue=[];this.current=null;this.seen=new Set();this.muted=false;this.reconnecting=false;
  // Decoder capability exists before a call; receive readiness is call-scoped.
  this.decoderReady=decoderAvailable();
 }
 scope(c){if(!this.call||c.session_id!==this.call.session_id||c.generation!==this.call.generation)throw Error('stale_generation');}
 ack(key,state,extra={}){if(this.call)this.emit(event('playback',{session_id:this.call.session_id,generation:this.call.generation,key,state,...extra}));}
 status(){return {gateway:this.client.isReady(),connection:!!this.connection,decoder:this.decoderReady,receiver:!!this.capture?.healthy,player:!!this.player,...(this.call?{session_id:this.call.session_id,generation:this.call.generation}:{}),channel_id:this.call?.channel_id,muted:this.muted};}
 health(){const {channel_id,muted,...h}=this.status();this.emit(event('health',h));return h;}
 async join(c){
  if(this.call){this.scope(c);return this.health();}
  const guild=await this.client.guilds.fetch(c.guild_id),channel=await guild.channels.fetch(c.channel_id);
  if(!channel||channel.type!==2)throw Error('voice_channel_required');
  const permissions=channel.permissionsFor(guild.members.me||await guild.members.fetchMe());
  if(!permissions?.has(['ViewChannel','Connect','Speak']))throw Error('voice_permissions_required');
  this.call={...c,self_id:this.client.user.id};this.channel=channel;this.started=this.clock();this.emptySince=null;this.muted=false;this.seen.clear();
  try{
   this.connection=this.voice.joinVoiceChannel({channelId:c.channel_id,guildId:c.guild_id,adapterCreator:guild.voiceAdapterCreator,selfDeaf:false,selfMute:false});
   this.connection.on('error',()=>this.fail('connection_error'));
   await this.voice.entersState(this.connection,this.voice.VoiceConnectionStatus.Ready,15000);
   if(!this.call)throw Error('join_interrupted');
   const captureEmit=e=>{this.emit(e);if(e.type==='audio_gap'&&['decoder_failed','receive_failed'].includes(e.reason))this.fail('decoder_failed');};
   this.capture=c.live?new LiveCapture({emit:captureEmit,call:this.call,endBehavior:this.voice.EndBehaviorType.AfterSilence}):new AudioCapture({emit:captureEmit,clock:this.clock,ffmpegPath:this.ffmpegPath,endBehavior:this.voice.EndBehaviorType.AfterSilence});
   this.onSpeaking=id=>{const member=this.channel.members.get(id);if(member)this.capture?.subscribe(this.connection.receiver,member,this.call);};
   this.connection.receiver.speaking.on('start',this.onSpeaking);
   // Native speech arrives in bursts. The default five missed frames (~100 ms)
   // stops a healthy live stream between chunks. PCM end/stop owns its lifetime.
   this.player=this.voice.createAudioPlayer(c.live?{behaviors:{maxMissedFrames:Infinity}}:undefined);this.subscription=this.connection.subscribe(this.player);
   this.player.on('stateChange',(old,next)=>{
    if(next.status===this.voice.AudioPlayerStatus.Playing&&this.current)this.ack(this.current.key,'playing');
    if(next.status===this.voice.AudioPlayerStatus.Idle&&this.current){
     const current=this.current;
     this.ack(current.key,current.stream&&!current.ended?'failed':'completed',current.underruns===undefined?{}:{underruns:current.underruns});
     current.stream?.destroy();this.current=null;this.next();
    }
   });
   this.player.on('error',()=>{if(this.current){this.ack(this.current.key,'failed');this.current=null;}this.next();});
   this.connection.on('stateChange',(_,next)=>{if(next.status===this.voice.VoiceConnectionStatus.Disconnected)this.reconnect();});
   if(this.autoTick)this.timer=setInterval(()=>this.tick(),5000);
   return this.health();
  }catch{await this.leave(c);throw Error('voice_start_failed');}
 }
 async reconnect(){
  if(this.reconnecting||!this.call)return;this.reconnecting=true;
  try{
   const connection=this.connection;let ok=false;
   for(let i=0;i<2&&!ok&&this.call;i++){
    try{await this.voice.entersState(connection,this.voice.VoiceConnectionStatus.Ready,5000);ok=true;}catch{if(i===0)connection.rejoin();}
   }
   if(!ok&&this.call)await this.fail('connection_lost');
  }finally{this.reconnecting=false;}
 }
 tick(){
  if(!this.call)return;
  const humans=[...this.channel.members.values()].some(m=>!m.user.bot);
  if(humans)this.emptySince=null;else if(this.emptySince===null)this.emptySince=this.clock();
  if(this.clock()-this.started>=this.maxAttendanceSeconds*1000)this.fail('maximum_duration');
  else if(this.emptySince!==null&&this.clock()-this.emptySince>=60000)this.fail('empty_channel');
  else this.health();
 }
 async fail(reason){const c=this.call;if(!c)return;await this.leave(c);this.emit(event('disconnected',{session_id:c.session_id,generation:c.generation,reason}));}
 async play(c){
  this.scope(c);if(this.muted)throw Error('speech_muted');
  if(this.seen.has(c.key))return;
  if(this.queue.length+(this.current?1:0)>=2)throw Error('queue_full');
  const bytes=media(c.audio_base64,MAX_MP3);this.seen.add(c.key);if(this.seen.size>2000){this.seen.delete(this.seen.values().next().value);}
  this.queue.push({key:c.key,bytes});this.ack(c.key,'queued');this.next();
 }
 pcm(c){
  this.scope(c);if(this.muted)throw Error('speech_muted');
  const pcm=expandPCM(media(c.audio_base64,32000));
  if(!this.current){
   if(this.queue.length||this.seen.has(c.key))throw Error('queue_full');
   const stream=new PassThrough({highWaterMark:192000});this.current={key:c.key,stream,buffered:0,started:false};this.seen.add(c.key);
   if(this.seen.size>2000)this.seen.delete(this.seen.values().next().value);
   // A little silence first, so Discord's speaking state is up before the first syllable.
   stream.write(Buffer.alloc(LEAD_IN_BYTES));
   this.ack(c.key,'queued');
   const current=this.current;current.timer=setTimeout(()=>this.startStream(current),PREBUFFER_MS);
  }
  if(this.current.key!==c.key||!this.current.stream)throw Error('queue_full');
  if(this.current.stream.writableLength>192000*10)throw Error('queue_full');
  this.underrun(this.current);
  this.current.stream.write(pcm);this.current.buffered+=pcm.length;
  if(this.current.buffered>=PREBUFFER_BYTES)this.startStream(this.current);
 }
 // Start playing once a short cushion is buffered, so network jitter in the
 // provider's audio is absorbed instead of heard as gaps.
 startStream(current){
  if(current!==this.current||current.started||!current.stream||current.stream.destroyed)return;
  current.started=true;clearTimeout(current.timer);current.startedAt=performance.now();current.underruns=0;
  this.resource=this.voice.createAudioResource(current.stream,{inputType:this.voice.StreamType.Raw});this.player.play(this.resource);
 }
 // Count the times the reply ran dry before more audio arrived.
 underrun(current){
  if(!current.started)return;
  const now=performance.now(),queued=(current.buffered+LEAD_IN_BYTES)/BYTES_PER_MS;
  if(queued<now-current.startedAt-20){current.underruns++;current.startedAt=now-queued;}
 }
 pcmEnd(c){this.scope(c);if(this.current?.key===c.key){this.current.ended=true;this.startStream(this.current);this.current.stream?.end();}}
 next(){
  if(!this.call||this.muted||this.current||!this.queue.length)return;
  this.current=this.queue.shift();
  try{this.resource=this.voice.createAudioResource(Readable.from(this.current.bytes));this.player.play(this.resource);}
  catch{this.ack(this.current.key,'failed');this.current=null;this.next();}
 }
 stop(c){
  this.scope(c);const current=this.current;this.current=null;const pending=this.queue.splice(0);
  clearTimeout(current?.timer);current?.stream?.destroy();this.player?.stop(true);this.resource?.playStream?.destroy();this.resource=null;
  if(current)this.ack(current.key,'cancelled');for(const item of pending)this.ack(item.key,'cancelled');
 }
 mute(c){this.scope(c);this.muted=c.muted;if(c.muted)this.stop(c);}
 async leave(c){
  if(!this.call)return;this.scope(c);
  clearInterval(this.timer);this.capture?.close();
  if(this.onSpeaking)this.connection?.receiver.speaking.off('start',this.onSpeaking);
  this.stop(c);this.subscription?.unsubscribe();this.player?.removeAllListeners();this.connection?.removeAllListeners();this.connection?.destroy();
  this.connection=null;this.player=null;this.capture=null;this.call=null;this.seen.clear();
 }
}
