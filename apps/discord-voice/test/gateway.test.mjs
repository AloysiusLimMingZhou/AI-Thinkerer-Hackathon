import test from 'node:test';import assert from 'node:assert/strict';import {EventEmitter} from 'node:events';
import {GatewayAdapter} from '../src/gateway.mjs';import {guildCommands} from '../src/register.mjs';import {parseCommand} from '../src/protocol.mjs';
test('private command and bounded autocomplete never login or register',async()=>{
 const client=new EventEmitter();let deferred=0;const events=[];
 const gateway=new GatewayAdapter({client,transport:{},emit:e=>events.push(e),guildId:'g',ownerId:'o'});
 const i={id:'i',guildId:'g',user:{id:'o'},commandName:'join',isAutocomplete:()=>false,isChatInputCommand:()=>true,deferReply:async()=>deferred++,options:{getChannel:()=>({id:'v'}),getString:()=>null},editReply:async()=>{}};
 await gateway.interaction(i);assert.equal(deferred,1);assert.equal(events[0].type,'command');assert.equal(events[0].channel_id,'v');
 await gateway.resolve({interaction_id:'i',content:'Joined'});
 assert.equal(guildCommands()[0].options[0].channel_types[0],2);
 gateway.close();
});

function textHarness(){
 const client=new EventEmitter();client.user={id:'bot'};
 const transport={call:{session_id:'s',generation:'g',guild_id:'guild',channel_id:'voice'}};
 const events=[],replies=[];
 const gateway=new GatewayAdapter({client,transport,emit:e=>events.push(e),guildId:'guild',ownerId:'owner'});
 const message=(changes={})=>({id:'m',guildId:'guild',channelId:'voice',channel:{type:2,permissionsFor:()=>({has:()=>true}),sendTyping:async()=>{}},author:{id:'member',username:'Jamie',bot:false},member:{displayName:'Jamie'},webhookId:null,editedTimestamp:null,createdTimestamp:Date.now(),content:'<@bot> When is launch?',mentions:{users:new Map([['bot',client.user]])},reply:async options=>{replies.push(options);return {id:'reply'};},...changes});
 return {client,transport,events,replies,gateway,message};
}
test('voice chat mentions from ordinary members become scoped text questions exactly once',async()=>{
 const h=textHarness();try{
  const m=h.message({content:'<@!bot> When is launch?'});h.client.emit('messageCreate',m);
  await new Promise(resolve=>setImmediate(resolve));h.client.emit('messageCreate',m);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.events.length,1);assert.equal(h.events[0].type,'text_question');
  assert.equal(h.events[0].content,'When is launch?');assert.equal(h.events[0].author_id,'member');
  assert.equal(h.events[0].session_id,'s');assert.equal(h.events[0].generation,'g');
 }finally{h.gateway.close();}
});
test('unmentioned messages, bots, webhooks, edits, other channels and stale messages are ignored',async()=>{
 const h=textHarness();try{
  for(const changes of [{content:'When is launch?'},{content:'<@&bot> When is launch?'},{content:'<@bot>'},{guildId:'elsewhere'},{channelId:'elsewhere'},{author:{id:'otherbot',bot:true}},{webhookId:'hook'},{editedTimestamp:Date.now()},{createdTimestamp:Date.now()-180000},{channel:{type:0}}])h.client.emit('messageCreate',h.message(changes));
  await new Promise(resolve=>setImmediate(resolve));assert.deepEqual(h.events,[]);
  h.transport.call=null;h.client.emit('messageCreate',h.message());
  await new Promise(resolve=>setImmediate(resolve));assert.deepEqual(h.events,[]);
 }finally{h.gateway.close();}
});
test('text delivery splits the full answer, disables pings and cannot cross an attendance generation',async()=>{
 const h=textHarness();try{
  h.client.emit('messageCreate',h.message());await new Promise(resolve=>setImmediate(resolve));
  const content='Friday. '+('Details '.repeat(600));
  const command=parseCommand(JSON.stringify({protocol_version:1,type:'text_reply',request_id:'r',session_id:'s',generation:'g',channel_id:'voice',message_id:'m',content}));
  await h.gateway.replyText(command);
  assert.equal(h.replies.map(r=>r.content).join(''),content);
  assert.ok(h.replies.length>1);assert.ok(h.replies.every(r=>r.content.length<=2000));
  assert.deepEqual(h.replies[0].allowedMentions,{parse:[],repliedUser:false});
  h.client.emit('messageCreate',h.message({id:'next'}));await new Promise(resolve=>setImmediate(resolve));
  h.transport.call.generation='new';
  await assert.rejects(h.gateway.replyText({...command,message_id:'next'}),/stale_generation/);
  assert.equal(h.replies.map(r=>r.content).join(''),content);
 }finally{h.gateway.close();}
});
test('each author has only one pending text answer and another participant can still ask',async()=>{
 const h=textHarness();try{
  h.client.emit('messageCreate',h.message());h.client.emit('messageCreate',h.message({id:'spam'}));
  h.client.emit('messageCreate',h.message({id:'other',author:{id:'second',username:'Sam',bot:false}}));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.events.length,2);assert.deepEqual(h.events.map(e=>e.author_id),['member','second']);
  assert.equal(h.replies.length,1);assert.match(h.replies[0].content,/pending|already|wait/i);
 }finally{h.gateway.close();}
});
test('a new attendance can accept mentions even when the previous call filled the text queue',async()=>{
 const h=textHarness();try{
  for(let n=0;n<8;n++)h.client.emit('messageCreate',h.message({id:'old'+n,author:{id:'member'+n,bot:false}}));
  await new Promise(resolve=>setImmediate(resolve));assert.equal(h.events.length,8);
  h.transport.call={...h.transport.call,generation:'new'};
  h.client.emit('messageCreate',h.message({id:'new'}));await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.events.length,9);assert.equal(h.events[8].generation,'new');
 }finally{h.gateway.close();}
});
test('failed text delivery cannot be retried into duplicate or unrelated messages',async()=>{
 const h=textHarness();try{
  h.client.emit('messageCreate',h.message({reply:async()=>{throw Error('missing_permissions');}}));
  await new Promise(resolve=>setImmediate(resolve));
  const c={session_id:'s',generation:'g',channel_id:'voice',message_id:'m',content:'Friday.'};
  await assert.rejects(h.gateway.replyText({...c,channel_id:'other'}),/stale_generation/);
  await assert.rejects(h.gateway.replyText(c),/missing_permissions/);
  await assert.rejects(h.gateway.replyText(c),/text_question_expired/);
  assert.equal(h.transport.call.generation,'g');assert.deepEqual(h.replies,[]);
 }finally{h.gateway.close();}
});
test('direct messages from the owner become owner replies; other DMs are ignored',async()=>{
 const h=textHarness();try{
  const dm=(changes={})=>h.message({id:'d',guildId:null,channelId:'dm',channel:{type:1,isThread:()=>false},author:{id:'owner',bot:false},content:'It is 500.',reference:{messageId:'q1'},...changes});
  h.client.emit('messageCreate',dm());h.client.emit('messageCreate',dm({id:'x',author:{id:'member',bot:false}}));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.events.length,1);
  assert.deepEqual([h.events[0].type,h.events[0].guild_id,h.events[0].channel_id,h.events[0].reference_id,h.events[0].content],['owner_reply',null,'dm','q1','It is 500.']);
 }finally{h.gateway.close();}
});
