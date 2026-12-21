import asyncio
from datetime import UTC,datetime
from types import SimpleNamespace
from uuid import uuid4
import pytest
from meeting_agent.knowledge import KnowledgeService
from meeting_agent.meeting_models import BrainAnswer,AnswerEvidence,MeetingUtterance,UNKNOWN_ANSWER
from meeting_agent.meeting_service import MeetingService
from meeting_agent.models import SessionCreate,ContextNoteCreate
from meeting_agent.repository import SQLiteRepository


class FakePlayback:
    def __init__(self): self.queued=[]; self.live=True; self._muted=False
    async def is_live(self,sid): return self.live
    def muted(self,sid): return self._muted
    def available(self,sid): return True
    async def enqueue(self,sid,text,key): self.queued.append(SimpleNamespace(session_id=sid,text=text,key=key)); return key
    async def mute(self,sid,muted): self._muted=muted
    async def stop(self,sid): pass


class EvidenceBrain:
    async def answer(self,session,question,history,context):
        return BrainAnswer(kind='supported',text='Friday.',evidence=[AnswerEvidence(chunk_id=context[0].id,quote='Launch Friday.')])


def harness(tmp_path,knowledge=True):
    repo=SQLiteRepository(tmp_path/'meeting.db')
    sid=repo.create_session(SessionCreate(title='Launch',owner_name='Aloy')).id
    if knowledge: repo.add_context(sid,[ContextNoteCreate(title='Launch',content='Launch Friday.')])
    store=KnowledgeService(repo); playback=FakePlayback(); brain=EvidenceBrain()
    service=MeetingService(repo,brain,store,playback)
    def utterance(text='Alloy, when is launch?',**kwargs):
        values=dict(event_id=str(uuid4()),platform='google_meet',speaker='Jamie',participant_id='jamie',text=text)
        values.update(kwargs)
        return MeetingUtterance(**values)
    return SimpleNamespace(repo=repo,sid=sid,knowledge=store,playback=playback,brain=brain,service=service,utterance=utterance)


@pytest.mark.asyncio
async def test_supported_evidence_and_event_deduplication(tmp_path):
    h=harness(tmp_path); u=h.utterance(event_id='same-provider-id')
    decision=await h.service.ingest(h.sid,u)
    assert decision.action=='answer'
    assert decision.citations[0].quote=='Launch Friday.'
    assert decision.citations[0].locator.startswith('note')
    assert decision==await h.service.ingest(h.sid,u)
    assert len(h.playback.queued)==1
    assert h.repo.get_transcript(h.sid)[0].participant_id=='jamie'
    assert h.repo.get_transcript(h.sid)[0].spoken_at==u.spoken_at


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,quote',[('supported','invented fact'),('social','Launch Friday.')])
async def test_invalid_evidence_and_social_label_cannot_bypass_grounding(tmp_path,kind,quote):
    h=harness(tmp_path)
    async def answer(session,question,history,context):
        return BrainAnswer(kind=kind,text='Unapproved facts',evidence=[AnswerEvidence(chunk_id=context[0].id,quote=quote)])
    h.service.brain.answer=answer
    result=await h.service.ingest(h.sid,h.utterance())
    assert result.action=='defer'
    assert h.playback.queued[0].text==UNKNOWN_ANSWER
    assert result.citations==[]


@pytest.mark.asyncio
async def test_preview_never_plays_audio_and_force_cannot_invent(tmp_path):
    h=harness(tmp_path,knowledge=False)
    result=await h.service.ingest(h.sid,h.utterance(text='Tell me the budget',force_answer=True),preview=True)
    assert result.action=='defer'
    assert h.playback.queued==[]


@pytest.mark.asyncio
async def test_final_revision_of_partial_is_not_lost(tmp_path):
    h=harness(tmp_path)
    partial=h.utterance(text='Alloy, when',event_id='caption-1',is_final=False)
    assert (await h.service.ingest(h.sid,partial)).action=='stay_silent'
    final=h.utterance(event_id='caption-1')
    assert (await h.service.ingest(h.sid,final)).action=='answer'


@pytest.mark.asyncio
async def test_one_slow_meeting_does_not_block_another(tmp_path):
    h=harness(tmp_path)
    other=h.repo.create_session(SessionCreate(title='Other',owner_name='Aloy')).id
    h.repo.add_context(other,[ContextNoteCreate(title='Launch',content='Launch Friday.')])
    started,release=asyncio.Event(),asyncio.Event()
    original=h.brain.answer
    async def answer(session,*args):
        if session.id==h.sid: started.set(); await release.wait()
        return await original(session,*args)
    h.brain.answer=answer
    task=asyncio.create_task(h.service.ingest(h.sid,h.utterance()))
    await started.wait()
    try:
        result=await asyncio.wait_for(h.service.ingest(other,h.utterance()),2)
        assert result.action=='answer'
    finally:
        release.set(); await task


def test_repository_transcript_contract_without_app_initialization(tmp_path):
    from meeting_agent.models import UtteranceCreate
    repo=SQLiteRepository(tmp_path/'standalone.db')
    sid=repo.create_session(SessionCreate(title='Standalone',owner_name='Aloy')).id
    repo.add_transcript(sid,UtteranceCreate(speaker='Jamie',text='Hello'))
    assert repo.get_transcript(sid)[0].participant_id is None


@pytest.mark.asyncio
async def test_same_display_name_does_not_merge_speakers(tmp_path):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance(text='Alloy',speaker='Jamie',participant_id='one'))
    other_participant_decision=await h.service.ingest(h.sid,h.utterance(text='When is launch?',speaker='Jamie',participant_id='two'))
    assert other_participant_decision.action=='stay_silent'
    await h.service.ingest(h.sid,h.utterance(text='Alloy',speaker='Jamie',participant_id='one'))
    renamed_same_participant_decision=await h.service.ingest(h.sid,h.utterance(text='When is launch?',speaker='Renamed',participant_id='one'))
    assert renamed_same_participant_decision.action=='answer'

@pytest.mark.asyncio
async def test_human_named_alloy_is_not_self_but_explicit_self_is(tmp_path):
    h=harness(tmp_path)
    assert (await h.service.ingest(h.sid,h.utterance(speaker='Alloy',participant_id='human'))).action=='answer'
    assert (await h.service.ingest(h.sid,h.utterance(speaker='Renamed bot',participant_id='bot',is_self=True))).action=='stay_silent'


@pytest.mark.asyncio
async def test_evidence_quote_tolerates_case_spacing_and_quote_marks(tmp_path):
    h=harness(tmp_path)
    async def answer(session,question,history,context):
        return BrainAnswer(kind='supported',text='Friday.',evidence=[AnswerEvidence(chunk_id=context[0].id,quote='launch  friday')])
    h.service.brain.answer=answer
    result=await h.service.ingest(h.sid,h.utterance())
    assert result.action=='answer' and h.playback.queued[0].text=='Friday.'


@pytest.mark.parametrize('text,expected',[
    ("Alloy, how's it going?",True),("Good morning Alloy",True),("Alloy, can you hear me?",True),
    ("Thanks Alloy",True),("Nice to meet you, Alloy",True),("What's up, Alloy?",True),("Alloy, how are you doing today?",True),
    ("Alloy, what is the budget?",False),("Alloy, how is the launch going?",False),
])
def test_common_small_talk_is_social(text,expected):
    from meeting_agent.meeting_service import social_request
    assert social_request(text,'Alloy') is expected


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['All right, thank you so much, Alloy.','Thanks, Alloy!','Okay, thank you, Alloy.','Thanks so much, Alloy.','Thank you for your help, Alloy.','Sounds good, Alloy.','Understood, Alloy.'])
async def test_acknowledgements_do_not_need_knowledge_or_model(tmp_path,text):
    h=harness(tmp_path,knowledge=False)
    async def unexpected(*args):
        pytest.fail('Acknowledgements must not make an answer-model request')
    h.service.brain.answer=unexpected
    result=await h.service.ingest(h.sid,h.utterance(text))
    assert result.action=='answer'
    assert 'urgent' not in result.answer.lower()
    assert h.repo.get_qa_log(h.sid)[-1]['citations']==[]


@pytest.mark.asyncio
async def test_factual_statement_is_not_accepted_as_social_acknowledgement(tmp_path):
    h=harness(tmp_path,knowledge=False)
    result=await h.service.ingest(h.sid,h.utterance('Alloy, thanks for confirming the launch is Monday.'))
    # A statement: neither "You're welcome" nor a knowledge search.
    assert result.action=='stay_silent' and result.reason=='not a question'


@pytest.mark.asyncio
async def test_interleaved_speaker_preserves_own_followup_topic(tmp_path):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance())
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the catering menu?',speaker='Sam',participant_id='sam'))
    queries=[]
    search=h.knowledge.search
    def capture(sid,query):
        queries.append(query)
        return search(sid,query)
    h.knowledge.search=capture
    result=await h.service.ingest(h.sid,h.utterance('Could you tell me more about it?'))
    assert result.action=='answer'
    assert 'launch' in queries[-1]
    assert 'catering' not in queries[-1]


@pytest.mark.asyncio
async def test_unknown_answer_records_retrieval_and_grounding_outcome(tmp_path):
    h=harness(tmp_path)
    async def answer(*args):
        return BrainAnswer(kind='unknown',text='',evidence=[])
    h.service.brain.answer=answer
    await h.service.ingest(h.sid,h.utterance())
    diagnostic=[e['payload'] for e in h.repo.get_events(h.sid) if e['type']=='agent.retrieval']
    assert len(diagnostic)==1
    assert diagnostic[0]['chunk_ids']
    assert diagnostic[0]['model_kind']=='unknown'
    assert diagnostic[0]['grounding']=='model_unknown'


@pytest.mark.asyncio
async def test_quote_across_a_wrapped_line_is_still_supported(tmp_path):
    h=harness(tmp_path,knowledge=False)
    h.repo.add_context(h.sid,[ContextNoteCreate(title='Demo',content='The council demo is tentative. It is not\n  confirmed until the council replies.')])
    async def answer(session,question,history,context):
        return BrainAnswer(kind='supported',text='Not yet confirmed.',evidence=[AnswerEvidence(chunk_id=context[0].id,quote='It is not confirmed until the council replies.')])
    h.service.brain.answer=answer
    decision=await h.service.ingest(h.sid,h.utterance('Alloy, is the council demo confirmed?'))
    assert decision.action=='answer'


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Bye-bye Alloy','Okay, thank you, bye bye, Alloy','Goodbye Alloy'])
async def test_goodbye_gets_a_short_reply(tmp_path,text):
    h=harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert (decision.action,decision.answer)==('answer','See you.')


@pytest.mark.asyncio
async def test_name_after_a_pause_answers_the_whole_question(tmp_path):
    h=harness(tmp_path)
    asked=[]
    async def answer(session,question,history,context):
        asked.append(question)
        return BrainAnswer(kind='supported',text='Friday.',evidence=[AnswerEvidence(chunk_id=context[0].id,quote='Launch Friday.')])
    h.service.brain.answer=answer
    assert (await h.service.ingest(h.sid,h.utterance('Do you know when is the launch'))).action=='stay_silent'
    decision=await h.service.ingest(h.sid,h.utterance(', Alloy'))
    assert decision.action=='answer'
    assert asked==['Do you know when is the launch, Alloy']


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Alloy',', Alloy','Yo, Aloy','Hey Aloysius','Alloy, are you there?'])
async def test_name_without_a_question_says_alloy_is_here(tmp_path,text):
    h=harness(tmp_path)
    async def unexpected(*args):pytest.fail('No model call for the name alone')
    h.service.brain.answer=unexpected
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert (decision.action,decision.answer)==('answer',"Hey, Alloy's here.")


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Uh, Alloy, how- how is it going',"Alloy, how's your day been going",'Hey Alloy, how are you doing today?'])
async def test_small_talk_is_answered_instantly(tmp_path,text):
    h=harness(tmp_path)
    async def unexpected(*args):pytest.fail('Small talk must not wait for the model')
    h.service.brain.answer=unexpected
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.answer=='Doing well, thanks! How about you?'


@pytest.mark.asyncio
async def test_filler_plays_while_the_answer_is_prepared(tmp_path):
    h=harness(tmp_path)
    h.playback.filler=True
    release=asyncio.Event()
    async def answer(session,question,history,context):
        await release.wait()
        return BrainAnswer(kind='supported',text='Friday.',evidence=[AnswerEvidence(chunk_id=context[0].id,quote='Launch Friday.')])
    h.service.brain.answer=answer
    task=asyncio.create_task(h.service.ingest(h.sid,h.utterance('Alloy, when is launch?')))
    for _ in range(50):
        if h.playback.queued:break
        await asyncio.sleep(.01)
    assert h.playback.queued[0].text=='Let me search up the knowledge base, hold up.'
    release.set()
    decision=await task
    assert h.playback.queued[-1].text=='Friday.'
    assert [turn['answer'] for turn in h.repo.get_qa_log(h.sid)]==['Friday.']
    assert decision.answer=='Friday.'


@pytest.mark.asyncio
async def test_no_filler_for_small_talk_or_without_knowledge(tmp_path):
    h=harness(tmp_path,knowledge=False)
    h.playback.filler=True
    await h.service.ingest(h.sid,h.utterance('Thanks, Alloy'))
    await h.service.ingest(h.sid,h.utterance('Alloy, when is launch?'))
    assert not any('knowledge base' in item.text for item in h.playback.queued)


@pytest.mark.asyncio
async def test_filler_reaches_live_through_the_playback_router(tmp_path):
    from meeting_agent.playback import PlaybackRouter
    h=harness(tmp_path)
    h.playback.filler=True
    with h.repo._connect() as db:db.execute("UPDATE sessions SET purpose='meeting',platform='discord' WHERE id=?",(h.sid,))
    router=PlaybackRouter(h.repo,{'discord':h.playback})
    h.service.playback=router
    release=asyncio.Event()
    async def answer(session,question,history,context):
        await release.wait()
        return BrainAnswer(kind='supported',text='Friday.',evidence=[AnswerEvidence(chunk_id=context[0].id,quote='Launch Friday.')])
    h.service.brain.answer=answer
    task=asyncio.create_task(h.service.ingest(h.sid,h.utterance('Alloy, when is launch?')))
    for _ in range(50):
        if h.playback.queued:break
        await asyncio.sleep(.01)
    release.set();await task
    assert h.playback.queued[0].text.startswith('Let me search')


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['[cough','[sneeze] [sniff]','[breath','[laughter]'])
async def test_noise_only_transcripts_are_ignored(tmp_path,text):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, when is launch?'))
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert (decision.action,decision.reason)==('stay_silent','no speech')
    assert len(h.playback.queued)==1


@pytest.mark.asyncio
async def test_noise_tags_are_removed_from_real_speech(tmp_path):
    h=harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance('[sneeze] [sniff] Okay, Alloy, when is launch?'))
    assert decision.action=='answer'
    assert h.repo.get_transcript(h.sid)[-1].text=='Okay, Alloy, when is launch?'


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Okay, can Okay, thank you','Okay okay thank you so much'])
async def test_messy_thanks_are_still_thanks(tmp_path,text):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, when is launch?'))
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.answer=="You're welcome."


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Alright, uh, are you there','Okay so, can you hear me'])
async def test_presence_check_with_filler_words(tmp_path,text):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Hey Alloy, how is it going'))
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.answer=="Hey, Alloy's here."


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['All right, sure. Thank you, Alloy','Great, that works, thank you Alloy',
    'Okay, perfect, thanks for that Alloy','Thank you so much for the update, Alloy','Alright cool, thanks again'])
async def test_thanks_after_other_words_is_still_thanks(tmp_path,text):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, when is launch?'))
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.answer=="You're welcome.",decision


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Alloy, can you check the budget, thank you','Alloy, thanks, what is the budget?',
    'Alloy, what is the budget? Thanks'])
async def test_a_request_with_thanks_is_still_a_request(tmp_path,text):
    h=harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.answer!="You're welcome.",decision


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Hey Aloy, how is it going on','Hi Aloysius, how are things going','Alloy, how are you doing today?'])
async def test_how_is_it_going_is_small_talk(tmp_path,text):
    h=harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.answer=='Doing well, thanks! How about you?',decision


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Alloy, the launch moved to Friday','Hmm, as well','All right, do you know what',
    'Alloy, I think we should talk about'])
async def test_only_questions_reach_the_knowledge_base(tmp_path,text):
    h=harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, when is launch?'))
    searched=[]
    search=h.knowledge.search
    h.knowledge.search=lambda sid,query:searched.append(query) or search(sid,query)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.action=='stay_silent',decision
    assert searched==[]


@pytest.mark.asyncio
@pytest.mark.parametrize('text',["Alloy, do you know what's the agenda on today",'Alloy what is the budget',
    'Aloy, when is launch?','Alloy, can you tell me who owns the launch','Alloy, tell me about the launch'])
async def test_questions_without_a_question_mark_still_count(tmp_path,text):
    h=harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.action!='stay_silent',decision


@pytest.mark.asyncio
async def test_anoy_is_heard_as_the_wake_word(tmp_path):
    h=harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance('Hey Anoy, how is it going on'))
    assert decision.answer=='Doing well, thanks! How about you?',decision
