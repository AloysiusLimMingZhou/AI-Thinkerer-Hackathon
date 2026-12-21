import asyncio
import base64
import json
import time
from datetime import UTC, datetime
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from meeting_agent.budget import BudgetService
from meeting_agent.config import Settings
from meeting_agent.cost_rates import CostQuote, estimate_micro_usd
from meeting_agent.discord_protocol import command, parse_event
from meeting_agent.live_voice import LiveVoice
from test_discord_attendance import harness, request


class Socket:
    def __init__(self):
        self.events=asyncio.Queue(); self.sent=[]
    async def send(self,raw):
        event=json.loads(raw);self.sent.append(event)
        if event['type']=='session.start':
            await self.events.put({'type':'session.started','session':{'id':'live-test'}})
        if event['type']=='session.close':
            await self.events.put({'type':'session.closed','usage':{'seconds':2.5}})
    async def recv(self):return json.dumps(await self.events.get())


async def setup(tmp_path):
    h=harness(tmp_path,discord_voice_mode='gpt_live',elevenlabs_api_key=None)
    h.socket=Socket();h.connections=[];h.commands=[]
    @asynccontextmanager
    async def connect(uri,**kwargs):
        h.connections.append((uri,kwargs));yield h.socket
    original=h.worker.request
    async def rpc(c,**kwargs):
        h.commands.append(c)
        return await original(c,**kwargs)
    h.worker.request=rpc
    h.live=LiveVoice(h.ctl.settings,h.repo,h.worker,h.ctl,h.ctl.budget,connect=connect)
    h.ctl.audio=h.live;h.ctl.playback=h.live
    h.ctl.on_started=h.live.start
    result=await h.ctl.handle_command(request())
    assert result['ok'],result
    h.sid=result['session_id'];h.generation=h.ctl.store.attendance(h.sid)['generation']
    return h


def test_live_pricing_counts_connected_seconds():
    assert estimate_micro_usd(CostQuote('gpt-live-1',audio_seconds=60))==50_000
    assert estimate_micro_usd(CostQuote('gpt-live-1',audio_seconds=2.5))==2084


def test_live_ipc_validates_pcm_bounds_and_generation():
    frame=parse_event(json.dumps(dict(protocol_version=1,type='live_audio',session_id='s',generation='g',
        pcm_base64=base64.b64encode(b'\0'*3200).decode(),participants=[],offset_ms=0)))
    assert frame.generation=='g'
    assert command('pcm',session_id='s',generation='g',key='k',audio_base64='AAA=').type=='pcm'
    with pytest.raises(ValueError):
        command('pcm',session_id='s',generation='g',key='k',audio_base64='AA==')


@pytest.mark.asyncio
async def test_live_reuses_connection_streams_before_completion_and_settles_usage(tmp_path):
    h=await setup(tmp_path)
    try:
        assert h.connections[0][0]=='wss://api.openai.com/v1/live/sessions'
        start=h.socket.sent[0]
        assert start['session']['model']=='gpt-live-1'
        assert start['session']['audio']['format']=={'type':'audio/pcm','rate':16000}
        assert 'thank you' in start['session']['instructions'].lower()
        # Unrequested provider speech must never reach the meeting.
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        assert not any(c.type=='pcm' for c in h.commands)
        await h.live.enqueue(h.sid,"You're welcome.",'reply-1')
        await h.live.handle({'type':'session.output_transcript.delta','delta':"You're"})
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        assert any(c.type=='pcm' for c in h.commands)
        assert len(h.connections)==1
        await h.live.cancel(h.sid)
        ledger=h.ctl.store.one("SELECT * FROM ai_cost_ledger WHERE model='gpt-live-1'")
        assert ledger['state']=='settled'
        assert ledger['settled_micro_usd']==2084
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_rejects_stale_audio_and_mute_drops_output(tmp_path):
    h=await setup(tmp_path)
    try:
        e=SimpleNamespace(session_id=h.sid,generation='old',pcm_base64='AAA=',participants=[],offset_ms=0)
        assert not await h.live.submit(e)
        await h.live.enqueue(h.sid,'Hello.','reply')
        await h.live.mute(h.sid,True)
        count=len([c for c in h.commands if c.type=='pcm'])
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        assert len([c for c in h.commands if c.type=='pcm'])==count
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_missing_terminal_usage_keeps_reservation_uncertain(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.handle({'type':'session.closed','usage':{}})
        assert h.ctl.budget.status().uncertain_count==1
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_captions_keep_identity_and_mark_overlapping_speech_unknown(tmp_path):
    h=await setup(tmp_path)
    try:
        h.live.frames.append((time.monotonic(),[('one','Jamie')]))
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'one','start_ms':0,'end_ms':99,'delta':'Alloy, thank you.'})
        await h.live._flush_input(reply=False)
        assert h.repo.get_transcript(h.sid)[0].participant_id=='one'
        h.live.frames.append((time.monotonic(),[('one','Jamie'),('two','Sam')]))
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'two','start_ms':110,'end_ms':190,'delta':'Yes, urgent.'})
        await h.live._flush_input(reply=False)
        assert h.repo.get_transcript(h.sid)[-1].speaker=='Unknown participant'
        assert h.repo.get_transcript(h.sid)[-1].participant_id is None
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_native_api_wiring_uses_live_for_audio_and_playback_without_elevenlabs(tmp_path):
    from meeting_agent.api import create_app
    from test_discord_attendance import Worker
    settings=Settings(database_path=tmp_path/'native.db',discord_voice_mode='gpt_live')
    app=create_app(settings=settings,discord_worker=Worker())
    assert isinstance(app.state.discord_audio,LiveVoice)
    assert app.state.playback.adapters['discord'] is app.state.discord_audio
    assert 'ELEVENLABS_API_KEY' not in app.state.discord_attendance.missing()
    await app.state.discord_audio.close()


@pytest.mark.asyncio
async def test_approved_new_turn_can_interrupt_pending_native_speech(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'A long reply.','old')
        assert not h.live.available(h.sid)
        await h.live.prepare_reply(h.sid)
        assert h.live.available(h.sid)
        assert any(c.type=='stop' for c in h.commands)
        await h.live.enqueue(h.sid,"You're welcome.",'new')
        assert h.live.key=='new'
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_native_transcript_to_grounded_commentary_and_fast_thanks(tmp_path):
    from meeting_agent.meeting_service import MeetingService
    from meeting_agent.models import ContextNoteCreate
    from test_meeting_service import EvidenceBrain
    h=await setup(tmp_path)
    try:
        h.repo.add_context(h.sid,[ContextNoteCreate(title='Launch',content='Launch Friday.')])
        h.live.meeting=MeetingService(h.repo,EvidenceBrain(),h.briefings.knowledge,h.live)
        h.ctl.store.execute("UPDATE discord_attendance SET introduction='completed' WHERE session_id=?",(h.sid,))
        h.live.frames.append((time.monotonic(),[('human','Jamie')]))
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'question','start_ms':0,'end_ms':99,'delta':'Alloy, when is launch?'})
        await h.live._flush_input()
        await asyncio.gather(*h.live.turn_tasks)
        assert h.repo.get_qa_log(h.sid)[-1]['citations'][0]['quote']=='Launch Friday.'
        assert h.socket.sent[-1]['type']=='session.commentary.append'
        assert h.socket.sent[-1]['content']=='Friday.'
        # A new addressed social turn replaces old audio without another brain call.
        async def unexpected(*args):pytest.fail('Thanks must bypass the reasoning model')
        h.live.meeting.brain.answer=unexpected
        h.live.frames.append((time.monotonic(),[('human','Jamie')]))
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'thanks','start_ms':110,'end_ms':190,'delta':'Thanks so much, Alloy.'})
        await h.live._flush_input()
        await asyncio.gather(*h.live.turn_tasks)
        assert h.socket.sent[-1]['content']=="You're welcome."
        assert h.repo.get_qa_log(h.sid)[-1]['citations']==[]
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_native_playback_completion_requires_a_known_playing_stream(tmp_path):
    from meeting_agent.discord_protocol import PlaybackAck
    h=await setup(tmp_path)
    try:
        key='intro:'+h.sid
        await h.live.enqueue(h.sid,'Hello.',key)
        event=lambda state:PlaybackAck(session_id=h.sid,generation=h.generation,key=key,state=state)
        await h.live.acknowledge(event('completed'))
        assert h.ctl.store.attendance(h.sid)['introduction']!='completed'
        await h.live.acknowledge(event('playing'))
        await h.live.acknowledge(event('completed'))
        await h.live.acknowledge(event('completed'))
        assert h.ctl.store.attendance(h.sid)['introduction']=='completed'
        assert len([e for e in h.repo.get_events(h.sid) if e['type']=='voice.played'])==1
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_sentence_pause_does_not_close_an_incomplete_reply(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'The visit is tentative. The morning slot is preferred.','two-sentences')
        await h.live.handle({'type':'session.output_transcript.delta','delta':'The visit is tentative.'})
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        await asyncio.sleep(2.2)
        assert h.live.key=='two-sentences'
        assert not any(c.type=='pcm_end' for c in h.commands)
        await h.live.handle({'type':'session.output_transcript.delta','delta':' The morning slot is preferred.'})
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        await asyncio.sleep(2.1)
        assert any(c.type=='pcm_end' and c.key=='two-sentences' for c in h.commands)
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_local_playback_error_does_not_close_the_live_connection(tmp_path):
    from meeting_agent.discord_worker import WorkerUnavailable
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'A complete answer.','reply')
        original=h.worker.request
        async def rpc(c,**kwargs):
            if c.type=='pcm':raise WorkerUnavailable('queue_full')
            return await original(c,**kwargs)
        h.worker.request=rpc
        await h.socket.events.put({'type':'session.output_transcript.delta','delta':'A complete'})
        await h.socket.events.put({'type':'session.output_audio.delta','delta':'AAA='})
        await asyncio.sleep(.05)
        assert h.ctl.store.attendance(h.sid)['state']=='active'
        assert h.live.socket is not None
        failures=[e for e in h.repo.get_events(h.sid) if e['type']=='voice.failed']
        assert failures[-1]['payload']['reason']=='playback_stream_error'
        assert failures[-1]['payload']['code']=='queue_full'
        h.worker.request=original
        await h.live.enqueue(h.sid,'Another answer.','next-reply')
        await h.live.handle({'type':'session.output_transcript.delta','delta':'Another'})
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        assert h.commands[-1].type=='pcm' and h.commands[-1].key=='next-reply'
        assert len(h.connections)==1
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_continuous_provider_audio_does_not_keep_a_finished_reply_open(tmp_path):
    # Live streams output audio continuously; completion must follow the spoken
    # text, or the introduction never ends and unsolicited speech is played.
    h=await setup(tmp_path)
    try:
        key='intro:'+h.sid
        await h.live.enqueue(h.sid,'Hello there.',key)
        await h.live.handle({'type':'session.output_transcript.delta','delta':'Hello there.'})
        for _ in range(12):
            await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
            await asyncio.sleep(.25)
        assert any(c.type=='pcm_end' and c.key==key for c in h.commands)
        assert h.live.key is None
        sent=len([c for c in h.commands if c.type=='pcm'])
        await h.live.handle({'type':'session.output_transcript.delta','delta':' One moment, I am checking.'})
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        assert len([c for c in h.commands if c.type=='pcm'])==sent
        assert not [e for e in h.repo.get_events(h.sid) if e['type']=='voice.failed']
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_continuous_audio_cannot_postpone_the_incomplete_reply_deadline(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'The visit is tentative. The morning slot is preferred.','reply')
        await h.live.handle({'type':'session.output_transcript.delta','delta':'The visit is tentative.'})
        h.live.output_deadline=0
        await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        await asyncio.sleep(.05)
        failures=[e for e in h.repo.get_events(h.sid) if e['type']=='voice.failed']
        assert failures and failures[-1]['payload']['reason']=='incomplete_spoken_reply'
        assert h.live.key is None
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_client_delegation_acknowledgement_is_suppressed(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.handle({'type':'session.delegation.created','delegation':{'id':'del-1','type':'delegation','target':'client'}})
        quiet=h.socket.sent[-1]
        assert quiet['type']=='session.thinking.append'
        assert quiet['delegation_id']=='del-1' and quiet['content']==''
        await h.live.enqueue(h.sid,'A complete answer.','reply')
        await h.live.handle({'type':'error','client_event_id':quiet['event_id'],'error':{'code':'unknown_delegation'}})
        assert h.live.key=='reply'
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_paraphrased_introduction_completes_instead_of_leaving(tmp_path):
    # Recorded 16 November: Live paraphrased the introduction, so the exact-text
    # check never passed and the delegate left the call at the deadline.
    h=await setup(tmp_path)
    try:
        key='intro:'+h.sid
        await h.live.enqueue(h.sid,"I'm Aloy, Aloy's AI delegate. I transcribe this meeting and may answer aloud.",key)
        for part in ("Hi, I'm Aloy, Aloy's AI delegate."," I'm here to transcribe and"," I may respond when addressed."):
            await h.live.handle({'type':'session.output_transcript.delta','delta':part})
            await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
        assert h.live.key==key
        for _ in range(14):
            await h.live.handle({'type':'session.output_audio.delta','delta':'AAA='})
            await asyncio.sleep(.25)
        assert any(c.type=='pcm_end' and c.key==key for c in h.commands)
        assert h.ctl.store.attendance(h.sid)['state']=='active'
        assert not [e for e in h.repo.get_events(h.sid) if e['type']=='voice.failed']
        assert [e for e in h.repo.get_events(h.sid) if e['type']=='voice.live_paraphrased']
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_mostly_spoken_reply_is_closed_at_the_deadline_not_failed(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'The visit is tentative. The morning slot is preferred.','reply')
        await h.live.handle({'type':'session.output_transcript.delta','delta':'The visit is tentative, mornings'})
        h.live.output_deadline=0
        await asyncio.sleep(1.2)
        assert any(c.type=='pcm_end' and c.key=='reply' for c in h.commands)
        assert not [e for e in h.repo.get_events(h.sid) if e['type']=='voice.failed']
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_identity_and_time_ignore_drifting_transcript_clock(tmp_path):
    # Live transcript times drift seconds away from real time within minutes;
    # identity and spoken_at come from when audio and transcript arrived.
    h=await setup(tmp_path)
    try:
        now=time.monotonic()
        for step in range(10):h.live.frames.append((now-2+step*.1,[('one','Jamie')]))
        for step in range(5):h.live.frames.append((now-1+step*.1,[]))
        before=datetime.now(UTC)
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'late','start_ms':400_000,'end_ms':400_200,'delta':'Alloy, when is launch?'})
        await h.live._flush_input(reply=False)
        entry=h.repo.get_transcript(h.sid)[-1]
        assert entry.participant_id=='one'
        assert abs((entry.spoken_at-before).total_seconds())<2
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_unattributed_fragment_does_not_split_a_sentence(tmp_path):
    h=await setup(tmp_path)
    try:
        h.live.frames.append((time.monotonic(),[('one','Jamie')]))
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'a','start_ms':0,'end_ms':99,'delta':'Alloy, when is the deadline for the'})
        h.live.frames.append((time.monotonic(),[('one','Jamie'),('two','Sam')]))
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'b','start_ms':9000,'end_ms':9100,'delta':' update?'})
        await h.live._flush_input(reply=False)
        transcript=h.repo.get_transcript(h.sid)
        assert [t.text for t in transcript]==['Alloy, when is the deadline for the update?']
        assert transcript[0].participant_id=='one'
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_waits_longer_before_ending_an_unfinished_sentence(tmp_path):
    h=await setup(tmp_path)
    try:
        h.live.input_text='Alloy, when is the launch';h.live.last_delta=h.live.last_active=100.0
        assert not h.live._input_settled(100.5)
        assert h.live._input_settled(100.8)
        h.live.input_text='Alloy, when is the deadline for the'
        assert not h.live._input_settled(100.8)
        assert h.live._input_settled(101.5)
        h.live.input_text='Alloy, when is the launch?'
        assert h.live._input_settled(100.45)
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_warms_the_answer_connection_while_connected(tmp_path,monkeypatch):
    import meeting_agent.live_voice as live_voice
    monkeypatch.setattr(live_voice,'KEEP_WARM_S',.05)
    h=await setup(tmp_path)
    calls=[]
    async def warm():calls.append(time.monotonic());return True
    h.live.meeting=SimpleNamespace(brain=SimpleNamespace(warm=warm),playback_failed=lambda *a:None)
    try:
        for _ in range(40):
            if len(calls)>=2:break
            await asyncio.sleep(.05)
        assert len(calls)>=2
    finally:
        h.live.meeting=None
        await h.live.close()
    count=len(calls);await asyncio.sleep(.15)
    assert len(calls)==count


@pytest.mark.asyncio
async def test_brain_warm_up_is_free_and_never_raises():
    from meeting_agent.config import Settings
    from meeting_agent.services import OpenAIBrain
    looked_up=[]
    class Models:
        async def retrieve(self,model):looked_up.append(model)
    brain=OpenAIBrain(Settings(openai_api_key='test-key'),None,client=SimpleNamespace(models=Models()))
    assert await brain.warm()
    assert looked_up==['gpt-6-luna']
    class Broken:
        async def retrieve(self,model):raise RuntimeError('offline')
    assert not await OpenAIBrain(Settings(openai_api_key='test-key'),None,client=SimpleNamespace(models=Broken())).warm()


def pcm_keys(h):return [c.audio_base64 for c in h.commands if c.type=='pcm']


@pytest.mark.asyncio
async def test_live_plays_nothing_until_the_reply_is_actually_spoken(tmp_path):
    # Live streams audio even while silent; playing it is heard as buzzing.
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'Friday.','reply')
        chunks=[base64.b64encode(bytes([n])*3200).decode() for n in range(1,15)]
        for chunk in chunks[:12]:await h.live.handle({'type':'session.output_audio.delta','delta':chunk})
        assert pcm_keys(h)==[]
        await h.live.handle({'type':'session.output_transcript.delta','delta':'Friday'})
        # Only the last second before speech is kept as lead-in, in order.
        assert pcm_keys(h)==chunks[2:12]
        await h.live.handle({'type':'session.output_audio.delta','delta':chunks[12]})
        assert pcm_keys(h)[-1]==chunks[12]
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_resends_a_reply_that_is_never_spoken(tmp_path,monkeypatch):
    import meeting_agent.live_voice as live_voice
    monkeypatch.setattr(live_voice,'STUCK_S',.05)
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'I do not know.','reply')
        await asyncio.sleep(.2)
        sent=[e for e in h.socket.sent if e['type']=='session.commentary.append' and e['content']=='I do not know.']
        assert len(sent)==2
        assert any(e['type']=='voice.live_stuck' for e in h.repo.get_events(h.sid))
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_short_paraphrase_finishes_after_a_quiet_pause(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'Daniel owns the booking backend and the database.','reply')
        await h.live.handle({'type':'session.output_transcript.delta','delta':'Daniel owns the backend.'})
        assert h.live.draining is None
        h.live.last_output-=3.1
        await h.live._progress('reply')
        assert h.live.draining=='reply'
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_answer_waits_for_the_filler_sentence_to_finish(tmp_path):
    # Cutting "Let me search up the knowledge base, hold up." mid-sentence was
    # heard as a cut-off, and its leftover words leaked into the answer.
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'Let me search up the knowledge base, hold up.','q:filler:0')
        await h.live.handle({'type':'session.output_transcript.delta','delta':'Let me search up the'})
        answer=asyncio.create_task(h.live.enqueue(h.sid,'Friday.','q'))
        await asyncio.sleep(.1)
        assert not answer.done()
        assert not any(e['type']=='session.instructions.append' for e in h.socket.sent)
        await h.live.handle({'type':'session.output_transcript.delta','delta':' knowledge base, hold up.'})
        await asyncio.sleep(.1)
        assert not answer.done()
        for state in ('playing','completed'):
            await h.live.acknowledge(SimpleNamespace(session_id=h.sid,generation=h.live.generation,key='q:filler:0',state=state))
        await asyncio.wait_for(answer,2)
        assert h.live.key=='q'
        assert not any(e['type']=='session.instructions.append' for e in h.socket.sent)
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_answer_does_not_wait_forever_for_a_filler(tmp_path,monkeypatch):
    import meeting_agent.live_voice as live_voice
    monkeypatch.setattr(live_voice,'FILLER_GRACE_S',.1)
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,'Hmm...','q:filler:1')
        await asyncio.wait_for(h.live.enqueue(h.sid,'Friday.','q'),2)
        assert h.live.key=='q'
    finally:await h.live.close()


@pytest.mark.asyncio
async def test_live_drops_audio_that_arrives_during_the_startup_handshake(tmp_path):
    # Meet streams 10 frames a second, silence included. Frames that land
    # between the socket opening and session.started must not fill the queue
    # and fail the call before the audio sender is running.
    h=harness(tmp_path,discord_voice_mode='gpt_live',elevenlabs_api_key=None)
    gate=asyncio.Event()
    class Slow(Socket):
        async def send(self,raw):
            if json.loads(raw)['type']=='session.start':
                self.sent.append(json.loads(raw))
                async def later():
                    await gate.wait();await self.events.put({'type':'session.started','session':{'id':'live-test'}})
                asyncio.create_task(later());return
            await super().send(raw)
    socket=Slow()
    @asynccontextmanager
    async def connect(uri,**kwargs):yield socket
    h.live=LiveVoice(h.ctl.settings,h.repo,h.worker,h.ctl,h.ctl.budget,connect=connect)
    h.ctl.audio=h.live;h.ctl.playback=h.live;h.ctl.on_started=h.live.start
    joining=asyncio.create_task(h.ctl.handle_command(request()))
    try:
        for _ in range(200):
            if h.live.socket:break
            await asyncio.sleep(.01)
        assert h.live.socket
        sid=h.live.sid;generation=h.live.generation
        frame=SimpleNamespace(session_id=sid,generation=generation,pcm_base64='AAA=',participants=[],offset_ms=0)
        accepted=[await h.live.submit(frame) for _ in range(30)]
        assert not any(accepted)
        gate.set();result=await joining
        assert result['ok'],result
        events=[e['type'] for e in h.repo.get_events(sid)]
        assert 'voice.live_failed' not in events
        assert 'voice.live_started' in events
        assert await h.live.submit(frame)
    finally:
        gate.set()
        if not joining.done():joining.cancel()
        await h.live.close()


from meeting_agent.live_voice import strip_echo


@pytest.mark.parametrize('heard,said,during,left',[
    ("I'll ask Aloysius in Discord. All right, sure. Thank you, Alloy",'[sigh] I\u2019ll ask Aloysius in Discord.',False,'All right, sure. Thank you, Alloy'),
    ('here',"I've got a few open questions here. I don't know based on the knowledge I have.",True,''),
    ("I don't know based on the knowledge I have.","I don't know based on the knowledge I have. Is this urgent?",False,''),
    ('urgent','Is this urgent?',False,'urgent'),
    ('Yes, it is urgent','Is this urgent?',False,'Yes, it is urgent'),
    ('Alloy, what is the budget?',"I don't know based on the knowledge I have.",False,'Alloy, what is the budget?'),
    ('Alloy, what is the budget?','',True,'Alloy, what is the budget?'),
])
def test_strip_echo_removes_the_bots_own_words(heard,said,during,left):
    assert strip_echo(heard,said,during_speech=during)==left


@pytest.mark.asyncio
async def test_live_drops_its_own_reply_heard_back_from_the_call(tmp_path):
    h=await setup(tmp_path)
    try:
        await h.live.enqueue(h.sid,"I'll ask Aloysius in Discord.",'reply-1')
        await h.live.handle({'type':'session.output_transcript.delta','delta':"I'll ask Aloysius in Discord."})
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'echo','start_ms':0,'end_ms':99,
            'delta':"I'll ask Aloysius in Discord. All right, sure. Thank you, Alloy"})
        await h.live._flush_input(reply=False)
        assert h.repo.get_transcript(h.sid)[-1].text=='All right, sure. Thank you, Alloy'
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'echo2','start_ms':100,'end_ms':199,
            'delta':"I'll ask Aloysius in Discord."})
        count=len(h.repo.get_transcript(h.sid))
        await h.live._flush_input(reply=False)
        assert len(h.repo.get_transcript(h.sid))==count
        assert any(e['type']=='voice.echo_ignored' for e in h.repo.get_events(h.sid))
    finally:await h.live.close()


@pytest.mark.parametrize('heard,said,left',[
    ("I'm hanging in there, but I don't know. Is this urgent","I'm hanging in there, but I don\u2019t know. Is this urgent?",''),
    ("I don't know. Is this urgent No, it's not urgent","Hmm... I don\u2019t know. Is this urgent? [breath]","No, it's not urgent"),
])
def test_strip_echo_trims_single_echoed_words_next_to_an_echo(heard,said,left):
    assert strip_echo(heard,said,during_speech=False)==left


@pytest.mark.asyncio
async def test_live_remembers_words_spoken_before_a_reply_is_marked(tmp_path):
    h=await setup(tmp_path)
    try:
        # Live can start talking a moment before the application marks a reply.
        await h.live.handle({'type':'session.output_transcript.delta','delta':"I'm hanging"})
        await h.live.enqueue(h.sid,"I don't know.",'reply-1')
        await h.live.handle({'type':'session.output_transcript.delta','delta':" in there, but I don't know."})
        await h.live.handle({'type':'session.input_transcript.delta','event_id':'e','start_ms':0,'end_ms':99,
            'delta':"I'm hanging in there, but I don't know."})
        count=len(h.repo.get_transcript(h.sid))
        await h.live._flush_input(reply=False)
        assert len(h.repo.get_transcript(h.sid))==count
    finally:await h.live.close()


@pytest.mark.parametrize('heard,said,during,left',[
    # A participant answering in the bot's own words is not echo.
    ("Hmm, I'm doing well as well","and I'm doing well, thanks. How about you?",True,"Hmm, I'm doing well as well"),
    ('Is this urgent',"I don't know based on the knowledge I have. Is this urgent?",True,''),
])
def test_strip_echo_keeps_a_reply_that_reuses_a_few_of_the_bots_words(heard,said,during,left):
    assert strip_echo(heard,said,during_speech=during)==left


def test_live_instructions_keep_the_urgency_question_and_drop_old_replies():
    from meeting_agent.live_voice import live_instructions
    text=live_instructions('Alloy','Aloysius')
    assert 'Is this urgent?' in text
    assert 'never repeat' in text.lower()
