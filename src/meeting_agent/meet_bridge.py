"""Free Google Meet attendance from this computer.

A supervised Node child drives a real Chrome profile signed in to the bot's
Google account. It asks to join, and once the host admits it, streams the
call's audio to the same GPT-Live voice used for Discord and plays approved
replies through a synthetic microphone. Python keeps ownership, policy and state.
"""
import asyncio
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel

from .budget import BudgetExceeded
from .cost_rates import CostQuote
from .discord_protocol import MAX_FRAME, command
from .discord_store import DiscordStore
from .discord_worker import DiscordWorker, WorkerUnavailable

# Attendance rows share the Discord table so LiveVoice works unchanged. This
# key keeps them apart and its unique index allows one Meet call at a time,
# which is all one Chrome profile can do.
MEET_KEY='google-meet-local'
ROOT=Path(__file__).resolve().parents[2]
MEET_CODE=re.compile(r'^https://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})(?:[/?#].*)?$')
ENDED_REASONS={'meeting_ended','empty_meeting','maximum_duration','removed'}
JOIN_ERRORS={'meet_join_failed','meet_not_signed_in','meet_browser_failed','invalid_meeting_url'}
HEALTH_KEYS=('gateway','connection','decoder','receiver','player')


class MeetJoinRequest(BaseModel):
    guest: bool=True
    consent: Literal[True]


def meet_link(url):
    """The canonical https://meet.google.com/abc-defg-hij link, or None."""
    match=MEET_CODE.match((url or '').strip())
    return 'https://meet.google.com/'+match.group(1) if match else None


def find_chrome(configured=None):
    candidates=[configured] if configured else [
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        os.path.join(os.environ.get('LOCALAPPDATA',''),r'Google\Chrome\Application\chrome.exe'),
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome','/usr/bin/google-chrome']
    return next((c for c in candidates if c and Path(c).is_file()),None)


class MeetWorker(DiscordWorker):
    """The Discord worker's supervision, pointed at the Meet bridge script."""

    async def start(self):
        if self.process and self.process.returncode is None:return
        self._closing=False;self._close_future=None
        allowed={'PATH','PATHEXT','SYSTEMROOT','WINDIR','TEMP','TMP','COMSPEC','USERPROFILE','APPDATA','LOCALAPPDATA','PROGRAMFILES','PROGRAMFILES(X86)','HOME'}
        env={k:v for k,v in os.environ.items() if k.upper() in allowed}
        script=ROOT/'apps/meet-bridge/src/worker.mjs'
        self.process=await self.factory(self.settings.discord_node_executable,str(script),stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env=env,limit=MAX_FRAME+1)
        self.last_health=time.monotonic()
        self._tasks=[asyncio.create_task(self._stderr()),asyncio.create_task(self._watchdog())]
        profile=self.settings.meet_profile_dir
        await self._send(dict(protocol_version=1,type='config',chrome_path=find_chrome(self.settings.meet_chrome_executable) or '',
            profile_dir=str(profile if profile.is_absolute() else ROOT/profile),
            max_attendance_seconds=self.settings.discord_max_attendance_seconds))


class MeetAttendance:
    def __init__(self,settings,repository,worker,budget):
        self.settings,self.repository,self.worker,self.budget=settings,repository,worker,budget
        self.store=DiscordStore(repository);self.lock=asyncio.Lock()
        self.live=None;self.on_started=None;self.on_left=None;self.runner=None
        self.store.execute('CREATE TABLE IF NOT EXISTS meet_bridge(session_id TEXT PRIMARY KEY,guest INTEGER NOT NULL DEFAULT 1)')

    def profile(self):
        profile=self.settings.meet_profile_dir
        return profile if profile.is_absolute() else ROOT/profile

    def missing(self):
        result=[]
        if not self.settings.meet_bridge_enabled:result.append('MEET_BRIDGE_ENABLED')
        if not self.settings.openai_api_key:result.append('OPENAI_API_KEY')
        if not shutil.which(self.settings.discord_node_executable):result.append('DISCORD_NODE_EXECUTABLE')
        if not find_chrome(self.settings.meet_chrome_executable):result.append('MEET_CHROME_EXECUTABLE')
        if not (ROOT/'apps/meet-bridge/node_modules/playwright-core/package.json').exists():result.append('MEET_BRIDGE_DEPENDENCIES')
        if not self.profile().is_dir():result.append('MEET_PROFILE_SETUP')
        return result

    def row(self,sid):
        row=self.store.attendance(sid)
        return row if row and row['guild_id']==MEET_KEY else None

    def owns(self,sid):return self.row(sid) is not None

    def guest(self,sid):
        row=self.store.one('SELECT guest FROM meet_bridge WHERE session_id=?',(sid,))
        return bool(row and row['guest'])

    def _session(self,sid):
        session=self.repository.get_session(sid)
        if not session:raise HTTPException(404,'Session not found')
        if session.platform!='google_meet' or session.purpose!='meeting':raise HTTPException(409,'Not a Google Meet meeting')
        return session

    def status(self,sid):
        session=self._session(sid);row=self.row(sid)
        attendance=None
        if row:
            attendance={k:row[k] for k in ('state','error','started_at','ended_at','introduction')}
            attendance['health']=json.loads(row['health_json']);attendance['muted']=bool(row['muted'])
        missing=self.missing()
        return {'configured':not missing,'missing':missing,'meeting_url':meet_link(session.meeting_url),
            'guest':self.guest(sid),'attendance':attendance,'busy_with':(self.store.active(MEET_KEY) or {}).get('session_id')}

    async def join(self,sid,*,guest=True):
        session=self._session(sid);url=meet_link(session.meeting_url)
        if not url:raise HTTPException(422,'This meeting needs a https://meet.google.com/abc-defg-hij link')
        async with self.lock:
            active=self.store.active(MEET_KEY)
            if active:
                if active['session_id']==sid:return {'ok':True,'code':'existing_attendance','state':active['state']}
                raise HTTPException(409,'The bot is already in another Meet call; remove it there first')
            missing=self.missing()
            if missing:raise HTTPException(409,'Not ready: '+', '.join(missing))
            self.budget.ensure_available([CostQuote(self.settings.openai_live_model,audio_seconds=60),
                CostQuote(self.settings.openai_answer_model,input_tokens=32000,output_tokens=1000)])
            generation=str(uuid4())
            with self.repository._connect() as db:
                db.execute('DELETE FROM discord_attendance WHERE session_id=?',(sid,))
                db.execute("INSERT INTO discord_attendance(session_id,guild_id,channel_id,generation,state,started_at) VALUES(?,?,?,?,'joining',?)",
                    (sid,MEET_KEY,url,generation,datetime.now(UTC).isoformat()))
                db.execute('INSERT INTO meet_bridge VALUES(?,?) ON CONFLICT(session_id) DO UPDATE SET guest=excluded.guest',(sid,int(guest)))
            self.repository.record_event(sid,'meet.bridge',{'state':'joining','guest':guest})
            self.worker.generations[sid]=generation
            bot_name=f'{session.agent_name} ({session.owner_name}\'s notetaker)'[:100]
            # Opening Chrome and the lobby takes a while; the dashboard polls status.
            link=f'{self.settings.web_base_url}/meetings/{sid}'
            chat=f"Hi, I'm {session.agent_name}, taking notes for {session.owner_name}. Live notes and minutes: {link}"[:500]
            self.launching=asyncio.create_task(self._launch(sid,generation,url,bot_name,chat))
            return {'ok':True,'code':'joining'}

    async def _launch(self,sid,generation,url,bot_name,chat=None):
        try:
            await self._ensure_worker()
            await self.worker.request(command('meet_join',session_id=sid,generation=generation,meeting_url=url,bot_name=bot_name,chat_message=chat),timeout=120)
            row=self.row(sid)
            if row and row['state']=='joining':
                self.repository.record_event(sid,'meet.bridge',{'state':'waiting_for_admission'})
        except WorkerUnavailable as error:
            code=str(error) if str(error) in JOIN_ERRORS else 'meet_join_failed'
            await self._ended(sid,'failed',code)
        except Exception as error:
            self.repository.record_event(sid,'meet.bridge_error',{'stage':'launch','error_type':type(error).__name__})
            await self._ended(sid,'failed','meet_join_failed')

    async def _ensure_worker(self):
        if self.worker.process and self.worker.process.returncode is None:return
        await self.worker.start()
        self.runner=asyncio.create_task(self._run())

    async def _run(self):
        try:await self.worker.run(self.handle_event)
        finally:
            for row in self.store.all("SELECT session_id FROM discord_attendance WHERE guild_id=? AND state IN ('joining','active','leaving')",(MEET_KEY,)):
                await self._ended(row['session_id'],'interrupted','bridge_stopped',stop_worker=False)

    async def _ended(self,sid,state,error=None,*,stop_worker=True):
        row=self.row(sid)
        if not row or row['state'] in {'ended','failed','interrupted','budget_stopped'}:return
        if self.live:
            try:await self.live.cancel(sid)
            except Exception:self.repository.record_event(sid,'meet.bridge_error',{'stage':'live_cancel'})
        self.store.transition(sid,state,error=error,health={k:False for k in HEALTH_KEYS})
        self.repository.record_event(sid,'meet.bridge',{'state':state,'reason':error})
        self.worker.generations.pop(sid,None)
        if stop_worker:await self.worker.close()
        if row['state']=='active' and self.on_left:await self.on_left(sid)

    async def _activate(self,sid):
        row=self.row(sid)
        if not row or row['state']!='joining':return
        self.store.transition(sid,'active',health={k:True for k in HEALTH_KEYS})
        if self.on_started:
            try:await self.on_started(sid)
            except BudgetExceeded:await self.leave(sid,reason='budget')
            except Exception:
                self.repository.record_event(sid,'meet.bridge_error',{'stage':'start'})
                await self.leave(sid,reason='startup_failed')

    async def handle_event(self,event):
        sid=getattr(event,'session_id',None)
        if not sid:return
        row=self.row(sid)
        if not row or row['generation']!=event.generation or row['state'] not in {'joining','active','leaving'}:return
        if event.type=='health':
            health={k:getattr(event,k) for k in HEALTH_KEYS}
            self.store.execute('UPDATE discord_attendance SET health_json=? WHERE session_id=?',(json.dumps(health),sid))
            if row['state']=='joining' and event.connection:await self._activate(sid)
        elif event.type=='live_audio' and self.live:await self.live.submit(event)
        elif event.type=='playback' and self.live:await self.live.acknowledge(event)
        elif event.type=='audio_gap':self.repository.record_event(sid,'discord.audio_gap',event.model_dump(mode='json'))
        elif event.type=='meet_chat':self.repository.record_event(sid,'meet.chat_link',{'ok':event.ok,'reason':event.reason})
        elif event.type=='disconnected':
            if row['state']=='joining':await self._ended(sid,'failed',event.reason)
            else:await self._ended(sid,'ended' if event.reason in ENDED_REASONS else 'interrupted',event.reason)

    async def leave(self,sid,*,reason='owner'):
        row=self.row(sid)
        if not row:raise HTTPException(404,'The bot has not been sent to this meeting')
        if row['state'] not in {'joining','active','leaving'}:return {'ok':True,'state':row['state']}
        was_active=row['state']=='active'
        self.store.transition(sid,'leaving')
        if self.live:
            try:await self.live.cancel(sid)
            except Exception:self.repository.record_event(sid,'meet.bridge_error',{'stage':'live_cancel'})
        try:await self.worker.request(command('leave',session_id=sid,generation=row['generation']),timeout=10)
        except WorkerUnavailable:pass
        state='budget_stopped' if reason=='budget' else 'failed' if reason=='startup_failed' else 'ended'
        self.store.transition(sid,state,error=None if reason=='owner' else reason,health={k:False for k in HEALTH_KEYS})
        self.repository.record_event(sid,'meet.bridge',{'state':state,'reason':reason})
        self.worker.generations.pop(sid,None)
        await self.worker.close()
        if was_active and self.on_left:await self.on_left(sid)
        return {'ok':True,'state':state}

    async def recover(self):
        for row in self.store.all("SELECT session_id FROM discord_attendance WHERE guild_id=? AND state IN ('joining','active','leaving')",(MEET_KEY,)):
            self.store.transition(row['session_id'],'interrupted',error='Backend restarted; send the bot again',health={k:False for k in HEALTH_KEYS})

    async def close(self):
        active=self.store.active(MEET_KEY)
        if active:
            try:await self.leave(active['session_id'],reason='shutdown')
            except Exception:pass
        await self.worker.close()
