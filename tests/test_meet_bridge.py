import asyncio
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from meeting_agent.config import Settings
from meeting_agent.discord_protocol import Disconnected,WorkerHealth,LiveAudio
from meeting_agent.meet_bridge import MeetAttendance,meet_link,MEET_KEY
from meeting_agent.models import SessionCreate
from meeting_agent.repository import SQLiteRepository
from meeting_agent.playback import PlaybackRouter
from meeting_agent.discord_worker import WorkerUnavailable
from test_meeting_service import harness


class FakeWorker:
    def __init__(self,fail=None):
        self.generations={};self.sent=[];self.process=None;self.fail=fail;self.closed=0
    async def start(self):self.process=SimpleNamespace(returncode=None)
    async def run(self,handler):await asyncio.Event().wait()
    async def request(self,command,timeout=15):
        self.sent.append(command)
        if self.fail and command.type=='meet_join':raise WorkerUnavailable(self.fail)
        return {'ok':True}
    async def close(self):self.closed+=1;self.process=None


class FakeLive:
    def __init__(self):self.cancelled=[];self.audio=[]
    async def cancel(self,sid):self.cancelled.append(sid)
    async def submit(self,event):self.audio.append(event)
    async def acknowledge(self,event):pass


class FakeBudget:
    def ensure_available(self,quotes):pass


def setup(tmp_path,url='https://meet.google.com/abc-defg-hij?authuser=0',fail=None):
    repo=SQLiteRepository(tmp_path/'meet.db')
    sid=repo.create_session(SessionCreate(title='Weekly sync',owner_name='Aloy',meeting_url=url)).id
    worker=FakeWorker(fail)
    meet=MeetAttendance(Settings(openai_api_key='k'),repo,worker,FakeBudget())
    meet.missing=lambda:[]
    meet.live=FakeLive();started=[];left=[]
    async def on_started(s):started.append(s)
    async def on_left(s):left.append(s)
    meet.on_started=on_started;meet.on_left=on_left
    return SimpleNamespace(repo=repo,sid=sid,worker=worker,meet=meet,started=started,left=left)


async def launched(h):
    await h.meet.launching
    row=h.meet.row(h.sid)
    return row


def test_meet_link_is_canonical():
    assert meet_link('https://meet.google.com/abc-defg-hij?authuser=1')=='https://meet.google.com/abc-defg-hij'
    assert meet_link(' https://meet.google.com/abc-defg-hij ')=='https://meet.google.com/abc-defg-hij'
    for bad in ['https://meet.google.com.evil.example/abc-defg-hij','http://meet.google.com/abc-defg-hij','https://zoom.us/j/1',None]:
        assert meet_link(bad) is None


@pytest.mark.asyncio
async def test_join_admit_and_end(tmp_path):
    h=setup(tmp_path)
    result=await h.meet.join(h.sid,guest=True)
    assert result=={'ok':True,'code':'joining'}
    row=await launched(h)
    assert row['state']=='joining' and row['guild_id']==MEET_KEY
    join=h.worker.sent[0]
    assert join.type=='meet_join' and join.meeting_url=='https://meet.google.com/abc-defg-hij'
    assert join.bot_name=="Alloy (Aloy's notetaker)"
    g=row['generation']
    await h.meet.handle_event(WorkerHealth(gateway=True,connection=True,decoder=True,receiver=True,player=True,session_id=h.sid,generation=g))
    assert h.meet.row(h.sid)['state']=='active' and h.started==[h.sid]
    assert h.meet.guest(h.sid)
    await h.meet.handle_event(Disconnected(session_id=h.sid,generation=g,reason='meeting_ended'))
    row=h.meet.row(h.sid)
    assert row['state']=='ended' and row['error']=='meeting_ended'
    assert h.left==[h.sid] and h.meet.live.cancelled==[h.sid] and h.worker.closed==1


@pytest.mark.asyncio
async def test_denied_join_fails_without_minutes(tmp_path):
    h=setup(tmp_path)
    await h.meet.join(h.sid,guest=False)
    row=await launched(h)
    await h.meet.handle_event(Disconnected(session_id=h.sid,generation=row['generation'],reason='meet_denied'))
    row=h.meet.row(h.sid)
    assert row['state']=='failed' and row['error']=='meet_denied'
    assert h.left==[] and not h.meet.guest(h.sid)


@pytest.mark.asyncio
async def test_worker_join_error_is_reported(tmp_path):
    h=setup(tmp_path,fail='meet_not_signed_in')
    await h.meet.join(h.sid)
    row=await launched(h)
    assert row['state']=='failed' and row['error']=='meet_not_signed_in'


@pytest.mark.asyncio
async def test_stale_generation_ignored_and_one_call_at_a_time(tmp_path):
    h=setup(tmp_path)
    other=h.repo.create_session(SessionCreate(title='Other',owner_name='Aloy',meeting_url='https://meet.google.com/xyz-abcd-efg')).id
    await h.meet.join(h.sid);await launched(h)
    await h.meet.handle_event(WorkerHealth(connection=True,session_id=h.sid,generation='old'))
    assert h.meet.row(h.sid)['state']=='joining'
    with pytest.raises(HTTPException) as error:await h.meet.join(other)
    assert error.value.status_code==409


@pytest.mark.asyncio
async def test_owner_leave_writes_minutes(tmp_path):
    h=setup(tmp_path)
    await h.meet.join(h.sid);row=await launched(h)
    await h.meet.handle_event(WorkerHealth(connection=True,session_id=h.sid,generation=row['generation']))
    result=await h.meet.leave(h.sid)
    assert result=={'ok':True,'state':'ended'}
    assert any(c.type=='leave' for c in h.worker.sent) and h.left==[h.sid]


@pytest.mark.asyncio
async def test_not_a_meet_link(tmp_path):
    h=setup(tmp_path,url='https://zoom.us/j/123')
    with pytest.raises(HTTPException) as error:await h.meet.join(h.sid)
    assert error.value.status_code==422


@pytest.mark.asyncio
async def test_router_prefers_local_attendance(tmp_path):
    h=setup(tmp_path)
    recall,local=object(),object()
    router=PlaybackRouter(h.repo,{'google_meet':recall})
    router.resolvers.append(lambda sid,session:local if h.meet.row(sid) and h.meet.row(sid)['state']=='active' else None)
    assert router.adapter(h.sid) is recall
    await h.meet.join(h.sid);row=await launched(h)
    await h.meet.handle_event(WorkerHealth(connection=True,session_id=h.sid,generation=row['generation']))
    assert router.adapter(h.sid) is local


@pytest.mark.asyncio
async def test_guest_mode_still_answers_a_greeting(tmp_path):
    # Guest mode skips the spoken introduction only; "Hi Aloy" gets a reply.
    h=harness(tmp_path)
    for text in ('Hi Aloy','Hey Alloy'):
        decision=await h.service.ingest(h.sid,h.utterance(text))
        assert decision.action=='answer' and decision.answer,decision
    answered=await h.service.ingest(h.sid,h.utterance('Alloy, when is launch?'))
    assert answered.action=='answer'


@pytest.mark.asyncio
async def test_real_bridge_process_starts_and_answers(tmp_path):
    import shutil
    from meeting_agent.meet_bridge import find_chrome,ROOT,MeetWorker
    from meeting_agent.discord_protocol import command
    if not (shutil.which('node') and find_chrome() and (ROOT/'apps/meet-bridge/node_modules/playwright-core').exists()):
        pytest.skip('Node, Chrome or the bridge dependencies are not installed')
    worker=MeetWorker(Settings(meet_profile_dir=tmp_path/'profile'))
    events=[]
    async def handler(event):events.append(event)
    await worker.start()
    runner=asyncio.create_task(worker.run(handler))
    try:
        for _ in range(50):
            if worker.health().gateway:break
            await asyncio.sleep(.1)
        assert worker.health().gateway
        assert await worker.request(command('status'))=={'ok':True}
        with pytest.raises(WorkerUnavailable,match='stale_generation'):
            await worker.request(command('stop',session_id='s',generation='g'))
    finally:
        await worker.close();runner.cancel()


@pytest.mark.asyncio
async def test_join_posts_the_minutes_link_in_the_meet_chat(tmp_path):
    from meeting_agent.discord_protocol import parse_event
    import json
    h=setup(tmp_path)
    h.meet.settings=Settings(openai_api_key='k',web_base_url='https://minutes.example')
    await h.meet.join(h.sid,guest=True)
    row=await launched(h)
    join=h.worker.sent[0]
    assert f'https://minutes.example/meetings/{h.sid}' in join.chat_message
    assert 'Alloy' in join.chat_message and len(join.chat_message)<=500
    for ok,reason in [(True,None),(False,'meet_chat_unavailable')]:
        event=parse_event(json.dumps({'protocol_version':1,'type':'meet_chat','session_id':h.sid,'generation':row['generation'],
            'ok':ok,**({'reason':reason} if reason else {})}))
        await h.meet.handle_event(event)
    posted=[e['payload'] for e in h.repo.get_events(h.sid) if e['type']=='meet.chat_link']
    assert posted==[{'ok':True,'reason':None},{'ok':False,'reason':'meet_chat_unavailable'}]
