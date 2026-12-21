import test from 'node:test';import assert from 'node:assert/strict';
import {attendanceView,loadAttendance,budgetView,minutesState} from '../lib/attendance.ts';
const session={id:'s',platform:'discord',purpose:'meeting',status:'active',agent_name:'Alloy'};
const active={state:'active',health:{receiver:true,connection:true,player:true},introduction:'completed',muted:false};
test('Discord attendance is live without Recall',()=>{
 assert.equal(attendanceView(session,null,active).live,true);
 assert.equal(attendanceView(session,null,active).canSpeak,true);
 const briefing={...session,purpose:'briefing',briefing_ready:false};
 assert.equal(attendanceView(briefing,null,null).live,false);assert.equal(attendanceView(briefing,null,null).canSpeak,false);
 assert.equal(attendanceView(session,null,{...active,introduction:'pending'}).canSpeak,false);
 assert.equal(attendanceView(session,null,{...active,state:'budget_stopped'}).live,false);
});
test('Discord detail never requests a Recall bot',async()=>{
 const calls=[];const client={bot:async()=>{calls.push('bot');return null;},discordAttendance:async()=>{calls.push('discord');return {attendance:active};}};
 assert.equal((await loadAttendance(session,client)).discord,active);assert.deepEqual(calls,['discord']);
 calls.length=0;await loadAttendance({...session,purpose:'briefing'},client);assert.deepEqual(calls,[]);
 await loadAttendance({...session,platform:'google_meet'},client);assert.deepEqual(calls,['bot']);
});
test('budget displays held money and local reset; blocked notes never claim a summary',()=>{
 const v=budgetView({month:'2026-10',timezone:'Asia/Kuala_Lumpur',reset_at:'2026-10-31T16:00:00Z',settled_micro_usd:5000000,held_micro_usd:2000000,available_micro_usd:1000000,soft_warning:true});
 assert.equal(v.settled,'$5.00');assert.equal(v.held,'$2.00');assert.equal(v.available,'$1.00');assert.equal(v.warning,true);assert.match(v.reset,/Nov|11/);
 assert.equal(minutesState({state:'pending_budget'},true).ready,false);
 assert.equal(minutesState({state:'pending_budget'},true).label,'Generate notes');
});
test('free Meet bridge status drives the meeting view',async()=>{
 const {attendanceView:view,loadAttendance:load}=await import('../lib/attendance.ts');
 const session={id:'m',platform:'google_meet',purpose:'meeting',agent_name:'Alloy',status:'created'};
 const meet=state=>({configured:true,missing:[],meeting_url:'https://meet.google.com/abc-defg-hij',guest:true,busy_with:null,
  attendance:{state,error:state==='failed'?'meet_denied':null,started_at:'',ended_at:null,introduction:'pending',health:{},muted:false}});
 assert.equal(view(session,null,null,meet('joining')).label,'Asking to join');
 assert.equal(view(session,null,null,meet('joining')).live,true);
 assert.match(view(session,null,null,meet('active')).detail,/Guest mode/);
 assert.equal(view(session,null,null,meet('failed')).detail,'The host declined the request to join.');
 assert.equal(view(session,null,null,meet('ended')).live,false);
 const loaded=await load(session,{bot:async()=>null,discordAttendance:async()=>{throw Error('no');},meetBridge:async()=>meet('active')});
 assert.equal(loaded.meet.attendance.state,'active');
});
