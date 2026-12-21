import {event} from './protocol.mjs';
export class GatewayAdapter{
 constructor({client,transport,emit,guildId,ownerId}){
  Object.assign(this,{client,transport,emit,guildId,ownerId});this.pending=new Map();
  this.questions=new Map();this.seenMessages=new Set();
  this.onInteraction=i=>this.interaction(i).catch(()=>{});
  this.onMessage=m=>this.message(m).catch(()=>{});
  client.on('interactionCreate',this.onInteraction);client.on('messageCreate',this.onMessage);
 }
 async message(m){
  if(!m.author||m.author.bot||m.webhookId)return;
  // The owner's answers: in a question thread, or in a direct message.
  const dm=!m.guildId;
  if(dm&&m.author.id!==this.ownerId||!dm&&m.guildId!==this.guildId)return;
  if(m.author.id===this.ownerId&&(dm||m.channel?.isThread?.())){
   this.emit(event('owner_reply',{id:m.id,guild_id:m.guildId??null,channel_id:m.channelId,reference_id:m.reference?.messageId??null,author_id:m.author.id,content:m.content.slice(0,4000),bot:false,webhook:false,is_edit:!!m.editedTimestamp,has_attachments:!!m.attachments?.size,created_at:new Date(m.createdTimestamp).toISOString()}));
   return;
  }
  const call=this.transport.call,self=this.client.user?.id,age=Date.now()-m.createdTimestamp;
  if(!call||call.guild_id!==m.guildId||call.channel_id!==m.channelId||m.channel?.type!==2||m.editedTimestamp||!Number.isFinite(age)||age< -30000||age>120000)return;
  if(!self||!m.mentions?.users.has(self)||!m.content.includes(`<@${self}>`)&&!m.content.includes(`<@!${self}>`))return;
  const content=m.content.replaceAll(`<@${self}>`,'').replaceAll(`<@!${self}>`,'').trim();
  if(!content||this.seenMessages.has(m.id))return;
  if(!m.channel.permissionsFor(this.client.user)?.has(['ViewChannel','SendMessages','ReadMessageHistory']))return;
  this.seenMessages.add(m.id);if(this.seenMessages.size>2000)this.seenMessages.delete(this.seenMessages.values().next().value);
  const scope={session_id:call.session_id,generation:call.generation,channel_id:m.channelId,guild_id:m.guildId};
  const record={...scope,message:m,author_id:m.author.id};
  for(const [id,question] of this.questions){
   if(!this.currentQuestion(question)){clearTimeout(question.timer);this.questions.delete(id);}
  }
  if(content.length>4000){await this.sendText(record,'Please keep your question under 4,000 characters.');return;}
  if(this.questions.size>=8||[...this.questions.values()].some(q=>q.author_id===m.author.id&&this.currentQuestion(q))){
   await this.sendText(record,'An answer is already pending. Please wait a moment before asking again.');return;
  }
  const timer=setTimeout(()=>{
   if(this.questions.get(m.id)!==record)return;
   this.questions.delete(m.id);
   this.sendText(record,'I could not finish that answer in time. Please mention me again to retry.').catch(()=>{});
  },120000);timer.unref();record.timer=timer;
  this.questions.set(m.id,record);
  this.emit(event('text_question',{...scope,message_id:m.id,author_id:m.author.id,speaker:(m.member?.displayName||m.author.globalName||m.author.username||'Participant').slice(0,100),content,created_at:new Date(m.createdTimestamp).toISOString()}));
  m.channel.sendTyping().catch(()=>{});
 }
 currentQuestion(record){
  const call=this.transport.call;
  return !!call&&call.session_id===record.session_id&&call.generation===record.generation&&call.guild_id===record.guild_id&&call.channel_id===record.channel_id;
 }
 async sendText(record,content){
  // Split without omitting the end of an answer or permitting model-generated pings.
  let remaining=content;
  while(remaining){
   if(!this.currentQuestion(record))throw Error('stale_generation');
   let cut=Math.min(2000,remaining.length);
   if(cut<remaining.length){
    const boundary=Math.max(remaining.lastIndexOf('\n',cut),remaining.lastIndexOf(' ',cut));
    if(boundary>=1000)cut=boundary;
    if(/[\uD800-\uDBFF]/.test(remaining[cut-1]))cut--;
   }
   await record.message.reply({content:remaining.slice(0,cut),allowedMentions:{parse:[],repliedUser:false}});
   remaining=remaining.slice(cut);
  }
 }
 async replyText(c){
  const record=this.questions.get(c.message_id);
  if(!record)throw Error('text_question_expired');
  if(!this.currentQuestion(record)||record.session_id!==c.session_id||record.generation!==c.generation||record.channel_id!==c.channel_id)throw Error('stale_generation');
  this.questions.delete(c.message_id);clearTimeout(record.timer);
  await this.sendText(record,c.content);
 }
 async interaction(i){
  const autocomplete=i.isAutocomplete();
  if(!autocomplete&&!i.isChatInputCommand())return;
  if(i.guildId!==this.guildId||i.user.id!==this.ownerId){
   if(autocomplete)await i.respond([]);else await i.reply({content:'Only the configured owner can control this meeting agent.',flags:64});
   return;
  }
  if(this.pending.size>=64){if(autocomplete)await i.respond([]);else await i.reply({content:'The agent is busy; try again shortly.',flags:64});return;}
  if(!autocomplete)await i.deferReply({flags:64});
  const timer=setTimeout(()=>{
   const record=this.pending.get(i.id);if(!record)return;this.pending.delete(i.id);
   (autocomplete?i.respond([]):i.editReply({content:'The agent did not respond. Check its dashboard status before retrying.'})).catch(()=>{});
  },autocomplete?1000:30000);timer.unref();
  this.pending.set(i.id,{i,timer,autocomplete});
  if(autocomplete)this.emit(event('autocomplete',{interaction_id:i.id,guild_id:i.guildId,actor_id:i.user.id,query:String(i.options.getFocused()).slice(0,100)}));
  else this.emit(event('command',{interaction_id:i.id,command:i.commandName,guild_id:i.guildId,actor_id:i.user.id,channel_id:i.options.getChannel('channel')?.id||null,briefing_id:i.options.getString('briefing')||null}));
 }
 async resolve(c){
  const record=this.pending.get(c.interaction_id);if(!record)return;
  this.pending.delete(c.interaction_id);clearTimeout(record.timer);
  if(record.autocomplete)await record.i.respond((c.choices||[]).slice(0,25));
  else await record.i.editReply({content:c.content||'Done.',allowedMentions:{parse:[]}});
 }
 close(){for(const r of [...this.pending.values(),...this.questions.values()])clearTimeout(r.timer);this.pending.clear();this.questions.clear();this.seenMessages.clear();this.client.off('interactionCreate',this.onInteraction);this.client.off('messageCreate',this.onMessage);}
}
