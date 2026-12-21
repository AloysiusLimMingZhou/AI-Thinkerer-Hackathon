import test from 'node:test';
import assert from 'node:assert/strict';
import {parseCommand} from '../src/protocol.mjs';
const line=o=>JSON.stringify({protocol_version:1,request_id:'r',...o});
test('accepts a Meet join and refuses other links',()=>{
 const ok=parseCommand(line({type:'meet_join',session_id:'s',generation:'g',meeting_url:'https://meet.google.com/abc-defg-hij',bot_name:'Alloy'}));
 assert.equal(ok.meeting_url,'https://meet.google.com/abc-defg-hij');
 for(const url of ['https://evil.example/abc-defg-hij','http://meet.google.com/abc-defg-hij','https://meet.google.com.evil.example/abc-defg-hij'])
  assert.throws(()=>parseCommand(line({type:'meet_join',session_id:'s',generation:'g',meeting_url:url,bot_name:'Alloy'})),/invalid_meeting_url/);
});
test('rejects extra fields, odd PCM and bad config',()=>{
 assert.throws(()=>parseCommand(line({type:'stop',session_id:'s',generation:'g',extra:1})),/extra_field/);
 assert.throws(()=>parseCommand(line({type:'pcm',session_id:'s',generation:'g',key:'k',audio_base64:Buffer.alloc(3).toString('base64')})),/invalid_pcm/);
 assert.throws(()=>parseCommand(JSON.stringify({protocol_version:1,type:'config',chrome_path:'c',profile_dir:'p',max_attendance_seconds:5})),/invalid_config/);
});

test('meet_join may carry a chat message of up to 500 characters',async()=>{
 const {parseCommand}=await import('../src/protocol.mjs');
 const base={protocol_version:1,type:'meet_join',request_id:'r',session_id:'s',generation:'g',meeting_url:'https://meet.google.com/abc-defg-hij',bot_name:'Alloy'};
 assert.equal(parseCommand(JSON.stringify(base)).chat_message,undefined);
 assert.equal(parseCommand(JSON.stringify({...base,chat_message:'Minutes: https://x.test/m'})).chat_message,'Minutes: https://x.test/m');
 assert.throws(()=>parseCommand(JSON.stringify({...base,chat_message:'x'.repeat(501)})));
 assert.throws(()=>parseCommand(JSON.stringify({...base,chat_message:''})));
});
