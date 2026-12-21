"""Mention-to-answer flow with real application wiring and offline Discord/AI boundaries."""
import asyncio,json
from datetime import UTC,datetime
from types import SimpleNamespace
import pytest
from meeting_agent.api import create_app
from meeting_agent.discord_protocol import parse_event
from meeting_agent.meeting_models import MeetingUtterance
from meeting_agent.models import SessionCreate,ContextNoteCreate
from meeting_agent.budget import BudgetExceeded
from test_discord_attendance import harness,request
from test_meeting_service import EvidenceBrain


async def setup_text(tmp_path,mode='legacy',knowledge=True):
    h=harness(tmp_path,discord_voice_mode=mode)
    h.app=create_app(settings=h.ctl.settings,repository=h.repo,brain=EvidenceBrain(),voice=SimpleNamespace(),discord_worker=h.worker)
    h.ctl=h.app.state.discord_attendance;h.ctl.on_started=None
    briefing=h.app.state.briefings.create(SessionCreate(title='Launch',owner_name='Aloy'))
    if knowledge:h.repo.add_context(briefing.id,[ContextNoteCreate(title='Launch',content='Launch Friday.')])
    h.app.state.briefings.prepare(briefing.id)
    result=await h.ctl.handle_command(request(briefing_id=briefing.id));assert result['ok']
    h.sid=result['session_id'];h.generation=h.ctl.store.attendance(h.sid)['generation']
    h.sent=[];original=h.worker.request
    async def rpc(c,**kw):
        if c.type=='text_reply':h.sent.append(c);return {'ok':True}
        if c.type in {'play','pcm','stop'}:pytest.fail('A text question must not start or interrupt speech')
        return await original(c,**kw)
    h.worker.request=rpc
    def event(**changes):
        values=dict(protocol_version=1,type='text_question',session_id=h.sid,generation=h.generation,message_id='message',guild_id='111',channel_id='444',author_id='member',speaker='Jamie',content='When is launch?',created_at=datetime.now(UTC).isoformat())
        values.update(changes);return parse_event(json.dumps(values))
    h.event=event
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['legacy','gpt_live'])
async def test_tagged_question_uses_meeting_knowledge_while_voice_is_muted(tmp_path,mode):
    h=await setup_text(tmp_path,mode)
    h.ctl.store.execute('UPDATE discord_attendance SET muted=1 WHERE session_id=?',(h.sid,))
    await h.ctl.handle_event(h.event())
    assert len(h.sent)==1;assert h.sent[0].content=='Friday.'
    assert h.sent[0].message_id=='message';assert h.sent[0].channel_id=='444'
    assert h.repo.get_qa_log(h.sid)[0]['citations'][0]['quote']=='Launch Friday.'
    assert h.repo.get_transcript(h.sid)[0].participant_id=='discord-text:member'
    await h.ctl.handle_event(h.event());assert len(h.sent)==1


@pytest.mark.asyncio
async def test_text_unknown_does_not_offer_voice_urgency_or_ping_owner(tmp_path):
    h=await setup_text(tmp_path,knowledge=False)
    await h.ctl.handle_event(h.event())
    assert 'know' in h.sent[0].content;assert 'urgent' not in h.sent[0].content.lower()
    assert not h.app.state.escalations.store.all('SELECT * FROM unanswered_questions')
    await h.ctl.handle_event(h.event(message_id='thanks',content='Thank you'))
    assert h.sent[-1].content=="You're welcome."


@pytest.mark.asyncio
async def test_invalid_scope_and_ended_meetings_do_not_answer(tmp_path):
    h=await setup_text(tmp_path)
    for changes in ({'generation':'old'},{'guild_id':'other'},{'channel_id':'other'},{'created_at':'2020-01-01T00:00:00Z'}):
        await h.ctl.handle_event(h.event(**changes))
    assert not h.sent;assert not h.repo.get_qa_log(h.sid)
    h.ctl.store.transition(h.sid,'ended');await h.ctl.handle_event(h.event());assert not h.sent


@pytest.mark.asyncio
async def test_duplicate_text_question_is_claimed_before_model_call(tmp_path):
    h=await setup_text(tmp_path);started=asyncio.Event();release=asyncio.Event()
    original=h.app.state.meeting.brain.answer
    async def answer(*args):started.set();await release.wait();return await original(*args)
    h.app.state.meeting.brain.answer=answer
    task=asyncio.create_task(h.ctl.handle_event(h.event()));await asyncio.wait_for(started.wait(),2)
    try:
        await asyncio.wait_for(h.ctl.handle_event(h.event()),2)
    finally:release.set();await task
    assert len(h.sent)==1;assert len(h.repo.get_qa_log(h.sid))==1


@pytest.mark.asyncio
async def test_leaving_during_text_generation_suppresses_late_reply(tmp_path):
    h=await setup_text(tmp_path);original=h.app.state.meeting.brain.answer
    async def answer(*args):
        h.ctl.store.transition(h.sid,'ended');return await original(*args)
    h.app.state.meeting.brain.answer=answer
    await h.ctl.handle_event(h.event());assert not h.sent


@pytest.mark.asyncio
async def test_budget_or_model_failure_returns_text_without_disconnecting_voice(tmp_path):
    h=await setup_text(tmp_path)
    async def denied(*args):raise BudgetExceeded(h.ctl.budget.status())
    h.app.state.meeting.brain.answer=denied
    await h.ctl.handle_event(h.event());assert 'budget' in h.sent[-1].content.lower()
    async def broken(*args):raise RuntimeError('private provider details')
    h.app.state.meeting.brain.answer=broken
    await h.ctl.handle_event(h.event(message_id='retry'))
    assert 'private provider' not in h.sent[-1].content
    assert h.ctl.store.attendance(h.sid)['state']=='active'


@pytest.mark.asyncio
async def test_slow_text_answer_does_not_block_spoken_turn(tmp_path):
    h=await setup_text(tmp_path);started=asyncio.Event();release=asyncio.Event()
    original=h.app.state.meeting.brain.answer
    async def answer(session,question,*args):
        if question=='When is launch?':started.set();await release.wait()
        return await original(session,question,*args)
    h.app.state.meeting.brain.answer=answer
    task=asyncio.create_task(h.ctl.handle_event(h.event()));await asyncio.wait_for(started.wait(),2)
    try:
        result=await asyncio.wait_for(h.app.state.meeting.ingest(h.sid,MeetingUtterance(event_id='voice',platform='discord',participant_id='member',speaker='Jamie',text='Alloy, thanks'),preview=True),2)
        assert result.answer=="You're welcome."
    finally:release.set();await task
    assert h.sent[0].content=='Friday.'


@pytest.mark.asyncio
async def test_uncertain_delivery_is_recorded_without_a_second_send(tmp_path):
    from meeting_agent.discord_worker import WorkerUnavailable
    h=await setup_text(tmp_path);original=h.worker.request
    async def uncertain(c,**kw):
        await original(c,**kw)
        raise WorkerUnavailable('worker_timeout_uncertain')
    h.worker.request=uncertain
    await h.ctl.handle_event(h.event());await h.ctl.handle_event(h.event())
    assert len(h.sent)==1
    assert h.ctl.store.one('SELECT state FROM discord_text_replies')['state']=='failed'
    assert h.ctl.store.attendance(h.sid)['state']=='active'
