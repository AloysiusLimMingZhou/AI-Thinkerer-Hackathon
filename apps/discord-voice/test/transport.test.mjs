import test from 'node:test';import assert from 'node:assert/strict';import {EventEmitter} from 'node:events';
import {VoiceTransport} from '../src/transport.mjs';
import * as realVoice from '@discordjs/voice';
function fixture({realPlayer=false}={}){
 const events=[];let now=0, destroyed=0; let player=new EventEmitter(); player.stop=()=>{};player.play=()=>{};
 const connection=new EventEmitter();connection.receiver={speaking:new EventEmitter(),subscribe(){throw Error('unused');}};connection.subscribe=()=>({unsubscribe(){}});connection.destroy=()=>destroyed++;
 const channel={id:'c',type:2,permissionsFor:()=>({has:()=>true}),members:new Map([['h',{user:{bot:false}}]])};
 const client={user:{id:'self'},isReady:()=>true,guilds:{fetch:async()=>({voiceAdapterCreator:{},members:{me:{}},channels:{fetch:async()=>channel}})}};
 const voice={joinVoiceChannel:opts=>{assert.equal(opts.selfDeaf,false);return connection;},entersState:async()=>{},StreamType:{Raw:'raw'},VoiceConnectionStatus:{Ready:'ready',Disconnected:'disconnected',Connecting:'connecting',Signalling:'signalling'},AudioPlayerStatus:{Idle:'idle',Playing:'playing'},EndBehaviorType:{AfterSilence:1},createAudioPlayer:options=>{if(realPlayer)player=realVoice.createAudioPlayer({...options,behaviors:{...options?.behaviors,noSubscriber:realVoice.NoSubscriberBehavior.Play}});return player;},createAudioResource:(stream,options)=>realPlayer?realVoice.createAudioResource(stream,options):({stream,options})};
 const transport=new VoiceTransport({voice,client,emit:e=>events.push(e),clock:()=>now,autoTick:false});
 return {transport,events,channel,get player(){return player;},connection,setNow:n=>now=n,destroyed:()=>destroyed};
}
const call={session_id:'s',generation:'g',guild_id:'guild',channel_id:'c'};

test('real streaming player survives a provider gap and drains only after explicit end',async()=>{
 const f=fixture({realPlayer:true});await f.transport.join({...call,live:true});
 const pcm={...call,key:'stream',audio_base64:Buffer.alloc(3200).toString('base64')};
 try{
  f.transport.pcm(pcm);
  await realVoice.entersState(f.player,realVoice.AudioPlayerStatus.Playing,2000);
  await new Promise(r=>setTimeout(r,1650));
  assert.equal(f.player.state.status,realVoice.AudioPlayerStatus.Playing,'a network pause is not end-of-speech');
  assert.equal(f.events.filter(e=>e.type==='playback'&&e.state==='completed').length,0);
  f.transport.pcm(pcm);await new Promise(r=>setTimeout(r,150));
  f.transport.pcmEnd(pcm);
  await realVoice.entersState(f.player,realVoice.AudioPlayerStatus.Idle,2000);
  assert.equal(f.events.filter(e=>e.type==='playback'&&e.state==='completed').length,1);
 }finally{await f.transport.leave(call);}
});

test('native PCM reaches the player before stream end and keeps mute and generation fences',async()=>{
 const f=fixture();await f.transport.join(call);
 const pcm={...call,key:'live',audio_base64:Buffer.alloc(3200).toString('base64')};
 f.transport.pcm(pcm);
 // A cushion of audio (and a little lead-in silence) before playback
 // keeps network jitter and the first syllable from being cut.
 assert.equal(f.transport.resource,undefined);
 f.transport.pcm(pcm);f.transport.pcm(pcm);f.transport.pcm(pcm);
 assert.equal(f.transport.resource.options.inputType,'raw');
 assert.equal(f.transport.resource.stream.readableLength,9600+76800);
 assert.throws(()=>f.transport.pcm({...pcm,generation:'old'}));
 f.transport.pcmEnd(pcm);assert.equal(f.transport.current.stream.writableEnded,true);
 f.transport.mute({...call,muted:true});assert.throws(()=>f.transport.pcm({...pcm,key:'other'}));
 await f.transport.leave(call);
});
test('a lone first chunk still starts playing after a short wait',async()=>{
 const f=fixture();await f.transport.join(call);
 const pcm={...call,key:'short',audio_base64:Buffer.alloc(3200).toString('base64')};
 f.transport.pcm(pcm);assert.equal(f.transport.resource,undefined);
 await new Promise(r=>setTimeout(r,400));
 assert.equal(f.transport.resource.stream.readableLength,9600+19200);
 await f.transport.leave(call);
});
test('a reply that runs dry is counted as an underrun',async()=>{
 const f=fixture();await f.transport.join(call);
 const pcm={...call,key:'dry',audio_base64:Buffer.alloc(3200).toString('base64')};
 for(let i=0;i<4;i++)f.transport.pcm(pcm);
 const current=f.transport.current;assert.equal(current.started,true);
 current.startedAt-=1000;f.transport.pcm(pcm);
 assert.equal(current.underruns,1);
 f.transport.pcm(pcm);assert.equal(current.underruns,1);
 await f.transport.leave(call);
});
test('idle heartbeats keep the decoder ready before the first join',()=>{
 const f=fixture();
 for(let i=0;i<3;i++){
  const h=f.transport.health();
  assert.equal(h.gateway,true);
  assert.equal(h.decoder,true,'an idle heartbeat must not block the first /join');
  assert.equal(h.connection,false);assert.equal(h.receiver,false);assert.equal(h.player,false);
 }
 assert.equal(f.events.at(-1).decoder,true);
});
test('leaving keeps decoder readiness for the next join',async()=>{
 const f=fixture();await f.transport.join(call);await f.transport.leave(call);
 const h=f.transport.health();
 assert.equal(h.decoder,true,'leaving must not permanently block another /join');
 assert.equal(h.connection,false);assert.equal(h.receiver,false);assert.equal(h.player,false);
});
test('permission checks, queue acknowledgements and cleanup',async()=>{
 const f=fixture();f.channel.type=13;await assert.rejects(f.transport.join(call));f.channel.type=2;
 await f.transport.join(call);assert.equal(f.transport.status().receiver,true);
 await f.transport.play({...call,key:'one',audio_base64:Buffer.from('mp3').toString('base64')});
 f.player.emit('stateChange',{status:'idle'},{status:'playing'});f.player.emit('stateChange',{status:'playing'},{status:'idle'});
 assert.deepEqual(f.events.filter(e=>e.type==='playback').map(e=>e.state),['queued','playing','completed']);
 f.transport.mute({...call,muted:true});
 await assert.rejects(f.transport.play({...call,key:'two',audio_base64:'bXAz'}));
 await f.transport.leave(call);assert.equal(f.destroyed(),1);assert.equal(f.connection.receiver.speaking.listenerCount('start'),0);
});
test('no human grace and maximum attendance leave',async()=>{
 const f=fixture();await f.transport.join(call);f.channel.members.clear();
 f.transport.tick();f.setNow(59000);f.transport.tick();assert.equal(f.destroyed(),0);f.setNow(61000);f.transport.tick();await new Promise(r=>setImmediate(r));assert.equal(f.destroyed(),1);
 const g=fixture();await g.transport.join(call);g.setNow(14400001);g.transport.tick();await new Promise(r=>setImmediate(r));assert.equal(g.destroyed(),1);
});
