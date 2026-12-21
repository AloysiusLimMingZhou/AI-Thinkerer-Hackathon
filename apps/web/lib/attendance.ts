import type {Session,Bot,DiscordAttendance,DiscordAttendanceStatus,BudgetStatus,Finalization,MeetBridgeAttendance,MeetBridgeStatus} from './api-types';
import {botState,inCall,isFinal,type Tone} from './meeting.ts';
const MEET_REASONS:Record<string,string>={
 meeting_ended:'The meeting ended.',empty_meeting:'It left because everyone else had gone.',maximum_duration:'It left at the maximum attendance time.',
 removed:'Someone removed it from the call.',meet_denied:'The host declined the request to join.',meet_admission_timeout:'No one let it in within 15 minutes.',
 meet_not_signed_in:'The bot’s Chrome profile is not signed in. Run “npm run setup” in apps/meet-bridge and sign in.',
 meet_browser_failed:'Chrome could not start. Close any open bot Chrome window, then try again.',
 meet_join_failed:'It could not reach the join button. Check the link, then try again.',
 bridge_stopped:'Chrome or the bridge stopped. Send it again.',budget:'Stopped at the monthly AI budget.',
};
export function meetBridgeView(meet:MeetBridgeAttendance,guest:boolean,agent:string) {
 const live=['joining','active','leaving'].includes(meet.state);
 const labels:Record<string,string>={joining:'Asking to join',active:'In the Meet call',leaving:'Leaving the call',ended:'Left the call',interrupted:'Attendance interrupted',failed:'Could not join',budget_stopped:'Stopped at the monthly budget'};
 const detail=meet.state==='joining'?`Chrome is opening the meeting and asking to join. The host needs to click Admit.`
  :meet.state==='active'?(guest?`Guest mode: taking notes quietly. ${agent} answers only when someone says its name.`:`Listening and transcribing. ${agent} answers when someone says its name.`)
  :(meet.error&&(MEET_REASONS[meet.error]||meet.error))||'';
 return {label:labels[meet.state]||meet.state,detail,tone:(meet.state==='active'?'live':['failed','interrupted','budget_stopped'].includes(meet.state)?'problem':'waiting') as Tone,
  live,canSpeak:false,canLeave:live};
}
export function attendanceView(session:Session,bot:Bot|null,discord:DiscordAttendance|null,meet:MeetBridgeStatus|null=null) {
 if(session.purpose==='briefing')return {label:session.briefing_ready?'Prepared briefing':'Draft briefing',detail:'Select this briefing with /join in Discord. It does not attend a call by itself.',tone:'waiting' as Tone,live:false,canSpeak:false,canLeave:false};
 if(session.platform!=='discord'&&meet?.attendance&&!bot)return meetBridgeView(meet.attendance,meet.guest,session.agent_name);
 if(session.platform!=='discord') {
  const state=botState(bot,session.agent_name);
  return {...state,live:bot?!isFinal(bot):session.status==='active',canSpeak:inCall(bot),canLeave:!!bot&&!isFinal(bot)};
 }
 if(!discord)return {label:'No attendance',detail:'No Discord call is connected to this record.',tone:'waiting' as Tone,live:false,canSpeak:false,canLeave:false};
 const live=discord.state==='active',ready=live&&discord.health.receiver&&discord.introduction==='completed';
 const labels:Record<string,string>={joining:'Joining Discord',active:ready?'In the voice channel':'Receive or introduction needs attention',leaving:'Leaving Discord',ended:'Left the voice channel',interrupted:'Attendance interrupted',failed:'Could not attend',budget_stopped:'Stopped at the monthly budget'};
 return {label:labels[discord.state]||discord.state,detail:discord.error||(ready?(discord.muted?'Speech muted; continuing to take notes.':'Listening and transcribing. Answers are spoken when addressed.'):'Check receiver health and introduction playback below.'),tone:(live?(ready?'live':'problem'):['failed','interrupted','budget_stopped'].includes(discord.state)?'problem':'waiting') as Tone,live,canSpeak:ready&&!discord.muted,canLeave:['joining','active','leaving'].includes(discord.state)};
}
export async function loadAttendance(session:Session,client:{bot:(id:string)=>Promise<Bot|null>;discordAttendance:(id:string)=>Promise<DiscordAttendanceStatus>;meetBridge?:(id:string)=>Promise<MeetBridgeStatus>}) {
 if(session.purpose==='briefing')return {bot:null,discord:null,meet:null};
 if(session.platform==='discord')return {bot:null,discord:(await client.discordAttendance(session.id)).attendance,meet:null};
 const [bot,meet]=await Promise.all([client.bot(session.id),client.meetBridge?client.meetBridge(session.id).catch(()=>null):Promise.resolve(null)]);
 return {bot,discord:null,meet};
}
export function budgetView(status:BudgetStatus) {
 const usd=(n:number)=>new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(n/1e6);
 return {settled:usd(status.settled_micro_usd),held:usd(status.held_micro_usd),available:usd(status.available_micro_usd),soft:usd(status.soft_limit_micro_usd),hard:usd(status.hard_limit_micro_usd),warning:status.soft_warning,reset:new Intl.DateTimeFormat('en-GB',{dateStyle:'medium',timeStyle:'short',timeZone:status.timezone}).format(new Date(status.reset_at))};
}
export function minutesState(finalization:Finalization,hasNotes:boolean) {
 return {ready:hasNotes&&finalization.state==='ready',pendingBudget:finalization.state==='pending_budget',label:finalization.state==='pending_budget'?'Generate notes':hasNotes?'Rewrite from the latest transcript':'Write minutes now'};
}
