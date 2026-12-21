import pytest
from test_api import make_client
from test_meeting_service import harness


def test_question_status_route_exists_and_preview_has_no_escalation(tmp_path):
    client,_=make_client(tmp_path)
    sid=client.post('/sessions',json={'title':'Planning','owner_name':'Aloy'}).json()['id']
    client.post(f'/sessions/{sid}/utterances',json={'speaker':'Jamie','text':'Alloy, what is the budget?'})
    result=client.get(f'/sessions/{sid}/questions')
    assert result.status_code==200
    assert result.json()==[]


class FakeNotifier:
    configured=True
    def __init__(self): self.sent=[]
    async def send_question(self,question):
        from meeting_agent.escalations import DiscordQuestionRef
        self.sent.append(question['id'])
        return DiscordQuestionRef(parent_message_id='parent',thread_id='thread')


def urgency_harness(tmp_path):
    from meeting_agent.escalations import EscalationService
    h=harness(tmp_path,knowledge=False)
    h.notifier=FakeNotifier()
    h.escalations=EscalationService(h.repo,h.service,notifier=h.notifier)
    h.service.escalations=h.escalations
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['No, it is not urgent','No rush',"Don't contact them",'Yeah, not urgent',"It isn't urgent",'It is not really urgent',"We don't need an urgent response"])
async def test_negative_confirmation_never_notifies(tmp_path,text):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    await h.service.ingest(h.sid,h.utterance(text))
    await h.escalations.run_once()
    assert h.notifier.sent==[]
    assert h.escalations.questions(h.sid)[0]['state']=='not_urgent'


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Is it urgent?', 'I wonder whether it is urgent', 'Maybe it is urgent'])
async def test_uncertain_urgency_does_not_notify(tmp_path,text):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    await h.service.ingest(h.sid,h.utterance(text))
    await h.escalations.run_once()
    assert h.notifier.sent==[]


@pytest.mark.asyncio
async def test_muted_bot_does_not_accept_urgency_confirmation(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    h.playback.muted=lambda _:True
    await h.service.ingest(h.sid,h.utterance('Yes, urgent'))
    await h.escalations.run_once()
    assert h.notifier.sent==[]


@pytest.mark.asyncio
async def test_confirmed_urgent_question_has_one_persisted_outbox(tmp_path):
    from meeting_agent.escalations import EscalationService
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    assert h.escalations.questions(h.sid)[0]['state']=='awaiting_urgency'
    await h.service.ingest(h.sid,h.utterance('Yes, it is urgent'))
    await h.escalations.run_once()
    await h.service.ingest(h.sid,h.utterance('Yes, urgent'))
    await h.escalations.run_once()
    assert len(h.notifier.sent)==1
    reopened=EscalationService(h.repo,h.service,notifier=h.notifier)
    assert reopened.questions(h.sid)[0]['state']=='awaiting_owner'


@pytest.mark.asyncio
async def test_urgency_statement_followed_by_notification_question_confirms_original(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    decision=await h.service.ingest(h.sid,h.utterance("It's quite urgent. Could you let Aloy know about it?"))
    assert decision.reason in {'urgent confirmation','relay to owner'}
    questions=h.escalations.questions(h.sid)
    assert len(questions)==1
    assert questions[0]['state']=='escalation_queued'


@pytest.mark.asyncio
async def test_other_speaker_generic_yes_and_expiry_do_not_ping(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    await h.service.ingest(h.sid,h.utterance('Yes',speaker='Sam',participant_id='sam'))
    assert h.escalations.questions(h.sid)[0]['state']=='awaiting_urgency'
    now=h.escalations.clock()
    h.escalations.clock=lambda: now+61
    await h.service.ingest(h.sid,h.utterance('Yes, urgent'))
    await h.escalations.run_once()
    assert h.notifier.sent==[]
    assert h.escalations.questions(h.sid)[0]['state']=='urgency_expired'


@pytest.mark.asyncio
async def test_ambiguous_questions_ask_for_clarification(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the catering menu?'))
    decision=await h.service.ingest(h.sid,h.utterance('Yes, urgent'))
    assert 'which question' in decision.answer.lower()
    await h.escalations.run_once()
    assert h.notifier.sent==[]


@pytest.mark.asyncio
async def test_failed_prompt_cancels_urgency_and_missing_discord_is_truthful(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    await h.service.playback_failed(h.sid,h.playback.queued[0].key)
    await h.service.ingest(h.sid,h.utterance('Yes, urgent'))
    assert not h.escalations.store.all("SELECT * FROM escalation_outbox")
    h.escalations.notifier=None
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the launch date?'))
    result=await h.service.ingest(h.sid,h.utterance('Yes, urgent'))
    assert "couldn't reach Aloy" in result.answer


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Yeah I think Friday works for everyone',"No, let's move on to the next item",'Yes exactly, the design team should own that'])
async def test_ordinary_talk_is_not_an_urgency_reply(tmp_path,text):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    spoken=len(h.playback.queued)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    await h.escalations.run_once()
    assert h.notifier.sent==[]
    assert h.escalations.questions(h.sid)[0]['state']=='awaiting_urgency'
    assert decision.reason not in {'urgent confirmation','not urgent'}
    assert len(h.playback.queued)==spoken


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Yes please','Yeah','Nope','No thanks'])
async def test_short_yes_or_no_still_answers_a_pending_prompt(tmp_path,text):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.reason in {'urgent confirmation','not urgent'}


@pytest.mark.asyncio
@pytest.mark.parametrize('state',['urgency_expired','awaiting_owner','delivery_failed'])
async def test_old_questions_ignore_later_generic_yes_and_no(tmp_path,state):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, what is the budget?'))
    h.escalations.store.execute('UPDATE unanswered_questions SET state=?',(state,))
    spoken=len(h.playback.queued)
    for text in ['Yeah, sounds good','No','Yes']:
        decision=await h.service.ingest(h.sid,h.utterance(text))
        assert decision.action=='stay_silent'
    assert len(h.playback.queued)==spoken


@pytest.mark.asyncio
async def test_it_is_urgent_without_yes_confirms(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, do you know if the marketing money has been approved'))
    decision=await h.service.ingest(h.sid,h.utterance('Uh, it is urgent. Could you let Alloy know about it'))
    assert decision.reason in {'urgent confirmation','relay to owner'}
    assert h.escalations.questions(h.sid)[0]['state']=='escalation_queued'


UNKNOWN=dict(speaker='Unknown participant',participant_id=None)


@pytest.mark.asyncio
async def test_yes_or_no_after_the_urgency_prompt_needs_no_name(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Do you know if there is a budget for catering, Alloy',**UNKNOWN))
    decision=await h.service.ingest(h.sid,h.utterance('Yes, it is urgent. Could you let Aloysius know about it',**UNKNOWN))
    assert decision.answer=="I'll ask Aloy in Discord."
    await h.escalations.run_once()
    assert len(h.notifier.sent)==1


@pytest.mark.asyncio
async def test_not_urgent_after_the_prompt_needs_no_name(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, is there a budget for catering?',**UNKNOWN))
    decision=await h.service.ingest(h.sid,h.utterance("No, it's not urgent",**UNKNOWN))
    assert decision.reason=='not urgent'
    assert h.escalations.questions(h.sid)[0]['state']=='not_urgent'


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Uh, could you ask Aloy if there is a budget for the catering','Alloy, could you ask Aloysius if there is a budget for the catering','Please check with Aloy whether catering has a budget'])
async def test_asking_the_bot_to_ask_the_owner_sends_the_question(tmp_path,text):
    h=urgency_harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.reason=='relay to owner'
    assert decision.answer=="I'll ask Aloy in Discord."
    await h.escalations.run_once()
    assert len(h.notifier.sent)==1
    assert 'catering' in h.escalations.questions(h.sid)[0]['question']


@pytest.mark.asyncio
async def test_let_the_owner_know_about_it_sends_the_last_open_question(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, is there a budget for catering?'))
    await h.service.ingest(h.sid,h.utterance("No, it's not urgent"))
    decision=await h.service.ingest(h.sid,h.utterance('Actually, could you let Aloy know about it'))
    assert decision.reason=='relay to owner'
    await h.escalations.run_once()
    assert len(h.notifier.sent)==1


@pytest.mark.asyncio
@pytest.mark.parametrize('text',["I'll ask Aloy later",'Aloy is away this week',"No, don't tell Aloy"])
async def test_talking_about_the_owner_is_not_a_relay_request(tmp_path,text):
    h=urgency_harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.reason!='relay to owner'
    await h.escalations.run_once()
    assert not h.notifier.sent


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Yes, could you let Alloy know about it? Maybe like, ask him in discord','Could you tell Alloy about that'])
async def test_let_alloy_know_means_the_owner(tmp_path,text):
    # Alloy and Aloy sound the same; "let Alloy know" is about the owner.
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy, is there a budget for catering?'))
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert decision.reason=='relay to owner'
    questions=h.escalations.questions(h.sid)
    assert len(questions)==1 and 'catering' in questions[0]['question']
    await h.escalations.run_once()
    assert len(h.notifier.sent)==1


@pytest.mark.asyncio
async def test_relay_survives_a_transcript_full_stop_before_the_name(tmp_path):
    h=urgency_harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance('Okay, uh Would you ask. Aloysius whether if we can get free pizza for testers'))
    assert decision.reason=='relay to owner'
    assert 'pizza' in h.escalations.questions(h.sid)[0]['question']


TAKEN="Okay, I'll take note of that and let Aloy know about it."


@pytest.mark.asyncio
@pytest.mark.parametrize('text,note',[
    ('The client wants the report by Friday, please take note of that Alloy','The client wants the report by Friday'),
    ('Alloy please take note of the new budget of five thousand','the new budget of five thousand'),
    ('Alloy please take note that the venue moved to level three','the venue moved to level three'),
    ('Alloy, maybe you can let Aloy know that the deadline moved to Monday','the deadline moved to Monday'),
    ('Alloy, could you tell Aloysius that the vendor signed','the vendor signed'),
    ('Alloy, make a note that Sam owns the launch','Sam owns the launch'),
])
async def test_take_note_saves_it_for_the_minutes_only(tmp_path,text,note):
    h=urgency_harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance(text))
    assert (decision.reason,decision.answer)==('note taken',TAKEN),decision
    assert [n['text'] for n in h.escalations.notes(h.sid)]==[note]
    await h.escalations.run_once()
    assert h.notifier.sent==[]  # never posted to Discord
    from meeting_agent.minutes import MinutesService
    appendix=MinutesService(h.repo,None,h.escalations)._appendix(h.sid)
    assert '## Notes for Aloy' in appendix and note in appendix


@pytest.mark.asyncio
async def test_take_note_of_that_uses_what_was_just_said(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('The catering order is confirmed for twenty people',speaker='Sam',participant_id='sam'))
    decision=await h.service.ingest(h.sid,h.utterance('Alloy, take note of that'))
    assert decision.answer==TAKEN
    assert [n['text'] for n in h.escalations.notes(h.sid)]==['The catering order is confirmed for twenty people']


@pytest.mark.asyncio
async def test_a_note_heard_twice_is_kept_once(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance('Alloy please take note that the venue moved'))
    again=await h.service.ingest(h.sid,h.utterance('Alloy please take note that the venue moved'))
    assert again.action=='stay_silent'
    assert len(h.escalations.notes(h.sid))==1


@pytest.mark.asyncio
async def test_asking_the_owner_is_still_a_question_not_a_note(tmp_path):
    h=urgency_harness(tmp_path)
    decision=await h.service.ingest(h.sid,h.utterance('Alloy, could you ask Aloy if there is a budget for catering'))
    assert decision.reason=='relay to owner'
    assert h.escalations.notes(h.sid)==[]


@pytest.mark.asyncio
async def test_note_needs_no_discord_setup(tmp_path):
    h=urgency_harness(tmp_path)
    h.notifier.configured=False
    decision=await h.service.ingest(h.sid,h.utterance('Alloy please take note that the venue moved'))
    assert decision.answer==TAKEN
    assert len(h.escalations.notes(h.sid))==1


@pytest.mark.asyncio
async def test_the_bots_own_note_reply_heard_back_is_not_a_note(tmp_path):
    h=urgency_harness(tmp_path)
    await h.service.ingest(h.sid,h.utterance("Okay, I'll take note of that and let Aloysius know about it."))
    assert h.escalations.notes(h.sid)==[]
