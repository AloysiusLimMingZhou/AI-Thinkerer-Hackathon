export const MAX_FRAME=12*1024*1024;
const MEET_URL=/^https:\/\/meet\.google\.com\/[a-z]{3}-[a-z]{4}-[a-z]{3}(?:\?[\w=&%.-]*)?$/;
export function media(value,limit){
 if(typeof value!=='string'||!value.length||value.length>4*Math.ceil(limit/3)||!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value))throw Error('invalid_media');
 const bytes=Buffer.from(value,'base64');if(!bytes.length||bytes.length>limit)throw Error('invalid_media');return bytes;
}
const layouts={
 config:['chrome_path','profile_dir','max_attendance_seconds'],
 status:[],meet_join:['session_id','generation','meeting_url','bot_name'],leave:['session_id','generation'],stop:['session_id','generation'],
 mute:['session_id','generation','muted'],pcm:['session_id','generation','key','audio_base64'],pcm_end:['session_id','generation','key']
};
export function parseCommand(line,{allowUrl=url=>MEET_URL.test(url)}={}){
 if(Buffer.byteLength(line)>MAX_FRAME)throw Error('frame_too_large');
 const item=JSON.parse(line);
 if(!item||Array.isArray(item)||item.protocol_version!==1||!Object.hasOwn(layouts,item.type))throw Error('invalid_command');
 const allowed=['protocol_version','type',...(item.type==='config'?[]:['request_id']),...layouts[item.type]];
 // Optional: the message posted in the meeting chat once the bot is admitted.
 const optional=item.type==='meet_join'?['chat_message']:[];
 if(Object.keys(item).some(k=>!allowed.includes(k)&&!optional.includes(k)))throw Error('extra_field');
 if('chat_message' in item&&(typeof item.chat_message!=='string'||!item.chat_message.trim()||item.chat_message.length>500))throw Error('invalid_chat_message');
 if(item.type==='config'){
  if(typeof item.chrome_path!=='string'||!item.chrome_path||item.chrome_path.length>1000||typeof item.profile_dir!=='string'||!item.profile_dir||item.profile_dir.length>1000
   ||!Number.isInteger(item.max_attendance_seconds)||item.max_attendance_seconds<60||item.max_attendance_seconds>14400)throw Error('invalid_config');
  return item;
 }
 for(const key of allowed){
  if(['protocol_version','type','audio_base64'].includes(key))continue;
  if(key==='muted'){if(typeof item.muted!=='boolean')throw Error('invalid_muted');continue;}
  if(typeof item[key]!=='string'||!item[key].length||item[key].length>(key==='meeting_url'?500:200))throw Error('missing_id');
 }
 if(item.type==='meet_join'&&!allowUrl(item.meeting_url))throw Error('invalid_meeting_url');
 if(item.type==='pcm'&&media(item.audio_base64,32000).length%2)throw Error('invalid_pcm');
 return item;
}
export function event(type,data={}){return {protocol_version:1,type,...data};}
