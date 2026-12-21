import {parseCommand,event,MAX_FRAME} from './protocol.mjs';
import {MeetCall} from './call.mjs';
// One supervised child: commands on stdin, events on stdout, one call at a time.
let config=null,call=null,closing=false,heartbeat,pending=0;
function emit(item){
 if(closing)return;
 const raw=JSON.stringify(item)+'\n';
 if(Buffer.byteLength(raw)>MAX_FRAME||process.stdout.writableLength>24*1024*1024){shutdown();return;}
 process.stdout.write(raw);
}
function health(){emit(event('health',call?call.status():{gateway:true,connection:false,decoder:true,receiver:false,player:false}));}
async function shutdown(){
 if(closing)return;
 const current=call;call=null;clearInterval(heartbeat);
 try{await current?.shutdown(true);}catch{}
 closing=true;process.stdin.destroy();setTimeout(()=>process.exit(0),200);
}
async function dispatch(c){
 if(c.type==='config'){
  if(config)throw Error('already_configured');config=c;
  emit(event('ready',{gateway:true,decoder:true}));heartbeat=setInterval(health,5000);return;
 }
 if(!config)throw Error('not_configured');
 let data={};
 if(c.type==='status')data=call?call.status():{};
 else if(c.type==='meet_join'){
  if(call){call.scope(c);data=call.status();}
  else{
   const current=new MeetCall({...config,emit,call:c,onClosed:()=>{if(call===current)call=null;}});call=current;
   try{data=await current.join();}catch(error){if(call===current)call=null;throw error;}
  }
 }
 else if(!call){if(c.type!=='leave')throw Error('stale_generation');}
 else{
  call.scope(c);
  if(c.type==='leave')await call.shutdown(true);
  else if(c.type==='stop')await call.playback.stop();
  else if(c.type==='mute')await call.playback.mute(c.muted);
  else if(c.type==='pcm')await call.playback.pcm(c);
  else if(c.type==='pcm_end')await call.playback.pcmEnd(c);
 }
 emit(event('response',{request_id:c.request_id,ok:true,data}));
}
const CODES=['stale_generation','speech_muted','queue_full','meet_join_failed','meet_not_signed_in','meet_browser_failed','invalid_meeting_url'];
let buffer=Buffer.alloc(0);
process.stdin.on('data',chunk=>{
 buffer=Buffer.concat([buffer,chunk]);
 let index;
 while((index=buffer.indexOf(10))>=0){
  const line=buffer.subarray(0,index);buffer=buffer.subarray(index+1);
  let c;
  try{c=parseCommand(line.toString('utf8'));}
  catch(error){
   // A join for a link that is not a Meet link is refused, not fatal.
   let id=null;try{id=JSON.parse(line.toString('utf8')).request_id;}catch{}
   if(error.message==='invalid_meeting_url'&&typeof id==='string'){emit(event('response',{request_id:id,ok:false,error:error.message,data:{}}));continue;}
   shutdown();return;
  }
  if(++pending>16){shutdown();return;}
  dispatch(c).catch(error=>{
   const code=CODES.includes(error.message)?error.message:'meet_command_failed';
   if(c.request_id)emit(event('response',{request_id:c.request_id,ok:false,error:code,data:{}}));
   else shutdown();
  }).finally(()=>pending--);
 }
 if(buffer.length>MAX_FRAME)shutdown();
});
process.stdin.on('end',shutdown);process.stdin.on('error',shutdown);
process.stdout.on('error',shutdown);process.on('SIGTERM',shutdown);process.on('SIGINT',shutdown);
process.on('uncaughtException',shutdown);process.on('unhandledRejection',shutdown);
