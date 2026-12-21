"""Persisted urgency confirmation; network side effects live in a separate outbox."""
import asyncio
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4
from .escalation_store import EscalationStore
from .models import AgentDecision
from .budget import BudgetExceeded
from .services import wake_pattern


@dataclass
class DiscordQuestionRef:
    parent_message_id: str
    thread_id: str


class DeliveryError(Exception):
    def __init__(self,message,*,retry_after=None,ambiguous=False):
        super().__init__(message)
        self.retry_after,self.ambiguous=retry_after,ambiguous


def question_terms(text):
    stop={'alloy','aloy','what','when','where','which','who','why','how','the','and','our','your','this','that','there','could','would','please','tell','about','does','have','know','urgent','yes','its'}
    return {t for t in re.findall(r'\w+',text.casefold()) if len(t)>2 and t not in stop}


def owner_pattern(owner_name):
    """The owner by name: Aloy, Aloysius, or the configured owner name."""
    # Alloy sounds like Aloy, and the delegate is never asked to tell itself.
    names={'aloysius','aloy','alloy','a loy','alloi','aloi','aloe','the owner',*(re.escape(part) for part in owner_name.casefold().split() if len(part)>2)}
    full=' '.join(owner_name.casefold().split())
    if full:names.add(re.escape(full))
    return '(?:'+'|'.join(sorted(names,key=len,reverse=True))+')'


_NOTE_LEAD=r"(?:(?:maybe|so|and|also|just|okay|ok)[\s,]+)*(?:(?:could|can|would|will)\s+you\s+|you\s+(?:can|could)\s+)?(?:please[\s,]+)?"
_NOTE_FILLER=re.compile(r"^(?:(?:and|so|also|maybe|please|hey|hi|okay|ok|uh|um|alright|all right|then)\b[\s,]*)+|[\s,]*\bplease$",re.I)


def note_request(text,agent_name,owner_name):
    """What to note from "take note of ..." or "let Aloy know that ...", else None.

    The empty string means "take note of that": the caller notes what was just
    said. "Let Aloy know about it" and "ask Aloy if ..." are questions for the
    owner, handled by handle_relay, not notes.
    """
    norm=' '.join(text.replace('\u2019',"'").split())
    wake=r'(?<!\w)'+wake_pattern(agent_name)+r'(?!\w)'
    if not re.search(wake,norm,re.I):return None
    # The bot's own reply heard back through someone's microphone.
    if re.search(r"\bi(?:'ll| will) take note\b",norm,re.I):return None
    owner=owner_pattern(owner_name)
    forms=[(False,_NOTE_LEAD+r"(?:take|make)\s+(?:a\s+)?note(?:\s+of(?:\s+(?:that|this|it)\b)?)?(?:\s+down)?(?:\s+that\b)?"),
        (False,_NOTE_LEAD+r"(?:note|jot)\s+(?:that|this|it)\s+down"),
        (False,r"please\s+note(?:\s+that\b)?"),
        (True,_NOTE_LEAD+r"(?:let\s+"+owner+r"\s+know|tell\s+"+owner+r"|inform\s+"+owner+r"|notify\s+"+owner+r")\b(?:\s+that\b)?")]
    for to_owner,form in forms:
        match=re.search(r'(?<!\w)'+form,norm,re.I)
        if not match:continue
        after=norm[match.end():]
        if to_owner and not match.group(0).lower().endswith('that'):
            if re.match(r"[\s,.?]*(?:about\s+)?(?:it|that|this|the question)?[\s.?!]*$",after,re.I):return None
            if re.match(r"[\s,]*(?:about\s+(?:it|that|this|the question)\b|if\b|whether\b)",after,re.I):return None
        content=re.sub(wake,' ',norm[:match.start()]+' '+after,flags=re.I)
        content=' '.join(content.split()).strip(' ,.;:!?')
        content=_NOTE_FILLER.sub('',content).strip(' ,.;:!?')
        return content
    return None


class EscalationService:
    def __init__(self,repository,meeting,notifier=None):
        self.repository,self.meeting,self.notifier=repository,meeting,notifier
        self.store=EscalationStore(repository)
        self.clock=time.time
        self.settings=None

    def _event(self,question):
        self.repository.record_event(question['session_id'],'question.updated',question)

    def questions(self,sid):
        self.store.execute("UPDATE unanswered_questions SET state='urgency_expired' WHERE session_id=? AND state='awaiting_urgency' AND urgency_deadline<?",(sid,self.clock()))
        return self.store.all('SELECT * FROM unanswered_questions WHERE session_id=? ORDER BY asked_at,id',(sid,))

    def open_question(self,sid,utterance,prompt_key,utterance_id):
        terms=question_terms(utterance.text)
        for question in self.questions(sid):
            same=self._same_speaker(question,utterance)
            original=question_terms(question['question'])
            if same and question['state']=='awaiting_urgency' and terms and len(terms & original)/max(len(terms|original),1)>=0.5:
                return question
        qid=str(uuid4()); now=self.clock()
        self.store.execute('INSERT INTO unanswered_questions(id,session_id,utterance_id,participant_id,speaker,question,state,asked_at,urgency_deadline,prompt_key) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (qid,sid,utterance_id,utterance.participant_id,utterance.speaker,utterance.text,'awaiting_urgency',now,now+60,prompt_key))
        question=self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(qid,))
        self._event(question)
        return question

    def _same_speaker(self,question,u):
        if u.speaker=='Unknown participant' and not u.participant_id: return False
        if question['participant_id'] and u.participant_id:
            return question['participant_id']==u.participant_id
        return question['speaker'].casefold()==u.speaker.casefold()

    def cancel_prompt(self,sid,key):
        self.store.execute("UPDATE unanswered_questions SET state='urgency_expired',error='Prompt playback failed' WHERE session_id=? AND prompt_key=? AND state='awaiting_urgency'",(sid,key))

    def handle_confirmation(self,sid,u):
        """A yes/no to "Is this urgent?"; the delegate's name is not needed.

        An unidentified speaker can only answer the one pending prompt, never
        an older or ambiguous question.
        """
        if not u.is_final:
            return None
        unidentified=u.speaker=='Unknown participant' and not u.participant_id
        text=' '.join(u.text.casefold().replace('\u2019',"'").split())
        # A subsequent "could you notify ...?" does not make the preceding
        # declarative urgency statement uncertain. Explicit wording ("urgent",
        # "no rush") is a reply on its own. A bare yes/no only counts when it
        # is short, so ordinary talk that happens to start with "yeah" or "no"
        # is not mistaken for an answer to "Is this urgent?".
        statement=re.split(r'(?<=[.!])\s+',text,maxsplit=1)[0]
        brief=len(re.findall(r"[\w']+",statement))<=4
        explicit_negative=bool(re.search(r"\b(?:no rush|don't contact|do not contact|not a priority)\b|\b(?:not|isn't|isnt|don't|dont|do not|doesn't)\b(?:\W+\w+){0,6}\W+urgent\b",text))
        negative=explicit_negative or (brief and bool(re.match(r"(?:no|nah|nope)\b",statement)))
        uncertain=bool(re.search(r"\?|\b(?:maybe|whether|wonder|if|perhaps|unsure)\b|^(?:is|are|was|would|could|should)\b",statement))
        explicit_positive=bool(re.search(r'\burgent\b',statement))
        positive=not uncertain and (explicit_positive or (brief and bool(re.match(r'(?:yes|yep|yeah)\b',statement))))
        if not negative and not positive: return None
        explicit=explicit_negative or explicit_positive
        session=self.repository.get_session(sid)
        addressed=bool(re.search(r'(?<!\w)'+re.escape(session.agent_name.casefold())+r'(?!\w)',text))
        candidates=[]
        terms=question_terms(u.text)
        questions=self.questions(sid)
        for question in questions:
            if question['state'] not in {'awaiting_urgency','urgency_expired','escalation_queued','awaiting_owner','delivery_failed'}: continue
            if unidentified and question['state']!='awaiting_urgency': continue
            # Older questions only react to explicit urgency wording, never a generic yes/no.
            if question['state']!='awaiting_urgency' and not explicit: continue
            same=unidentified or self._same_speaker(question,u)
            overlap=len(terms & question_terms(question['question']))
            if same or (addressed and overlap): candidates.append((overlap,question))
        if not candidates: return None
        maximum=max(score for score,_ in candidates)
        if maximum: candidates=[pair for pair in candidates if pair[0]==maximum]
        # Pending questions take precedence over older resolved/expired requests.
        pending=[pair for pair in candidates if pair[1]['state']=='awaiting_urgency']
        if pending: candidates=pending
        if len(candidates)>1:
            return AgentDecision(action='answer',reason='ambiguous urgency',answer='Which question is urgent?')
        question=candidates[0][1]
        state=question['state']
        if state=='urgency_expired':
            return AgentDecision(action='answer',reason='urgency expired',answer="I've kept that as an open question in the meeting notes.")
        if state in {'escalation_queued','awaiting_owner'}:
            return AgentDecision(action='answer',reason='already escalated',answer=f"I've already queued that question for {session.owner_name}.")
        if state=='delivery_failed':
            return AgentDecision(action='answer',reason='delivery failed',answer=f"I couldn't reach {session.owner_name} in Discord. I've kept the question in the meeting notes.")
        if negative:
            self.store.execute("UPDATE unanswered_questions SET state='not_urgent' WHERE id=?",(question['id'],))
            self._event(self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(question['id'],)))
            return AgentDecision(action='answer',reason='not urgent',answer="Okay, I've kept the question in the meeting notes.")
        return AgentDecision(action='answer',reason='urgent confirmation',answer=self._escalate(question,session))

    def _escalate(self,question,session):
        with self.repository._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("INSERT OR IGNORE INTO escalation_outbox(id,question_id,state) VALUES(?,?,'queued')",(question['id'],question['id']))
            db.execute("UPDATE unanswered_questions SET state='escalation_queued' WHERE id=? AND state IN ('awaiting_urgency','urgency_expired','not_urgent')",(question['id'],))
        if self.notifier is None or not getattr(self.notifier,'configured',True):
            self.store.execute("UPDATE unanswered_questions SET state='delivery_failed',error='Discord is not configured' WHERE id=?",(question['id'],))
            self.store.execute("UPDATE escalation_outbox SET state='blocked',error='Discord is not configured' WHERE id=?",(question['id'],))
            answer=f"I couldn't reach {session.owner_name} in Discord. I've kept the question in the meeting notes."
        else:
            answer=f"I'll ask {session.owner_name} in Discord."
        self._event(self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(question['id'],)))
        return answer

    def notes(self,sid):
        return self.store.all('SELECT * FROM meeting_notes WHERE session_id=? ORDER BY created_at,id',(sid,))

    def handle_note(self,sid,u):
        """ "Alloy, take note that ..." / "let Aloy know that ...": keep it for the owner.

        Notes reach the owner through the minutes ("Notes for <owner>"), never
        Discord: a note needs no answer.
        """
        if not u.is_final:return None
        session=self.repository.get_session(sid)
        content=note_request(u.text,session.agent_name,session.owner_name)
        if content is None:return None
        if not content:
            # "Take note of that": what was said just before.
            earlier=[t for t in self.repository.get_transcript(sid) if t.spoken_at<u.spoken_at and t.text.strip()]
            if not earlier:
                return AgentDecision(action='answer',reason='note needs content',answer='What should I take note of?')
            content=earlier[-1].text.strip()
        now=self.clock()
        for note in self.notes(sid):
            # The same note heard again (a repeat or an echo) is kept once.
            if now-note['created_at']<=60 and note['text'].casefold()==content.casefold():
                return AgentDecision(action='stay_silent',reason='note already taken')
        note={'id':str(uuid4()),'session_id':sid,'speaker':u.speaker[:100],'participant_id':u.participant_id,
            'text':content[:2000],'state':'kept','created_at':now,'error':None}
        self.store.execute('INSERT INTO meeting_notes(id,session_id,speaker,participant_id,text,state,created_at,error) VALUES(?,?,?,?,?,?,?,?)',
            tuple(note.values()))
        self.repository.record_event(sid,'note.taken',note)
        return AgentDecision(action='answer',reason='note taken',
            answer=f"Okay, I'll take note of that and let {session.owner_name} know about it.")

    def handle_relay(self,sid,u,prompt_key,utterance_id):
        """ "Could you ask Aloy if ..." / "let Aloy know about it": send it to the owner.

        A request with its own subject becomes a new question. "About it" or
        "about that" means the speaker's latest unanswered question.
        """
        if not u.is_final: return None
        session=self.repository.get_session(sid)
        text=' '.join(u.text.casefold().replace('\u2019',"'").split())
        owner=owner_pattern(session.owner_name)
        match=re.search(r"(?:\b(?:could|can|would|will) you\b|\bplease\b|^|[.!?,]\s)[\s,]*(?:(?:uh|um|so|and|also|just|alloy|aloy|please)[\s,]+)*"
            r"(?:ask|tell|let|message|ping|notify|inform|check with)[\s,.]+"+owner+r"\b(?P<rest>.*)$",text)
        if not match: return None
        rest=match.group('rest')
        # "... know about it", "about that": the speaker's latest open question.
        refers_back=re.match(r"[\s,]*(?:know\b)?[\s,]*(?:about\s+)?(?:it|that|this|the question)\b",rest)
        if not refers_back and question_terms(rest)-{'let','know','ask','tell','check','see','whether','him','her','them','for','me','maybe','like','discord','please','quickly'}:
            question=self.open_question(sid,u,prompt_key,utterance_id)
        else:
            unidentified=u.speaker=='Unknown participant' and not u.participant_id
            recent=[q for q in self.questions(sid)
                if q['state'] in {'awaiting_urgency','urgency_expired','not_urgent','escalation_queued','awaiting_owner'}
                and self.clock()-q['asked_at']<=600 and (unidentified or self._same_speaker(q,u))]
            if not recent:
                return AgentDecision(action='answer',reason='relay needs a question',answer=f"What should I ask {session.owner_name}?")
            question=recent[-1]
        if question['state'] in {'escalation_queued','awaiting_owner'}:
            return AgentDecision(action='answer',reason='already escalated',answer=f"I've already asked {session.owner_name} about that.")
        return AgentDecision(action='answer',reason='relay to owner',answer=self._escalate(question,session))

    async def run_once(self):
        with self.repository._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT * FROM escalation_outbox WHERE state='queued' AND next_at<=? ORDER BY rowid LIMIT 1",(self.clock(),)).fetchone()
            if not row: return False
            job=dict(row)
            db.execute("UPDATE escalation_outbox SET state='processing',attempts=attempts+1 WHERE id=?",(job['id'],))
        question=self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(job['question_id'],))
        try:
            if self.notifier is None: raise DeliveryError('Discord is not configured')
            ref=await self.notifier.send_question(question)
        except Exception as error:
            retry=isinstance(error,DeliveryError) and error.retry_after is not None and not error.ambiguous and job['attempts']<4
            message=str(error) if isinstance(error,DeliveryError) else type(error).__name__
            self.store.execute('UPDATE escalation_outbox SET state=?,next_at=?,error=? WHERE id=?',
                ('queued' if retry else 'needs_attention',self.clock()+(getattr(error,'retry_after',None) or 0),message,job['id']))
            if not retry:
                self.store.execute("UPDATE unanswered_questions SET state=CASE WHEN state='answered' THEN state ELSE 'delivery_failed' END,error=? WHERE id=?",(message,question['id']))
        else:
            with self.repository._connect() as db:
                db.execute("UPDATE unanswered_questions SET state=CASE WHEN state='answered' THEN state ELSE 'awaiting_owner' END,parent_message_id=?,thread_id=?,error=NULL WHERE id=?",(ref.parent_message_id,ref.thread_id,question['id']))
                db.execute("UPDATE escalation_outbox SET state='sent',parent_message_id=?,thread_id=?,error=NULL WHERE id=?",(ref.parent_message_id,ref.thread_id,job['id']))
        self._event(self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(question['id'],)))
        return True

    async def _ack(self,question,text,key):
        if not hasattr(self.notifier,'acknowledge'): return
        try: await self.notifier.acknowledge(question,text,key)
        except Exception:
            self.repository.record_event(question['session_id'],'discord.ack_failed',{'question_id':question['id'],'reply_id':key})

    async def receive_owner_reply(self,reply):
        settings=self.settings
        if not settings or reply.author_id!=settings.discord_owner_user_id:
            return 'ignored'
        dm=reply.guild_id is None
        if (not settings.discord_escalation_dm) if dm else reply.guild_id!=settings.discord_guild_id:
            return 'ignored'
        if reply.is_bot or reply.is_webhook or reply.is_edit or reply.has_attachments or not reply.text.strip():
            return 'ignored'
        if dm:
            # All questions share the DM: Discord's Reply says which one; a
            # plain message answers the only question still waiting.
            question=reply.parent_message_id and self.store.one('SELECT * FROM unanswered_questions WHERE thread_id=? AND parent_message_id=?',(reply.channel_id,reply.parent_message_id))
            if not question:
                waiting=self.store.all("SELECT * FROM unanswered_questions WHERE thread_id=? AND state='awaiting_owner' ORDER BY asked_at",(reply.channel_id,))
                if len(waiting)>1:
                    await self._ack(waiting[-1],'Several questions are waiting. Please use Reply on the question you are answering.',reply.message_id+':which')
                    return 'ambiguous'
                question=waiting[0] if waiting else None
        else:
            question=self.store.one('SELECT * FROM unanswered_questions WHERE thread_id=?',(reply.channel_id,))
            if not question and reply.channel_id==settings.discord_escalation_channel_id and reply.parent_message_id:
                question=self.store.one('SELECT * FROM unanswered_questions WHERE parent_message_id=?',(reply.parent_message_id,))
        if not question: return 'ignored'
        sid=question['session_id']
        async with self.meeting.locks.setdefault(sid,asyncio.Lock()):
            previous=self.store.one('SELECT * FROM owner_replies WHERE id=?',(reply.message_id,))
            if previous: return 'queued' if previous['state'] in {'pending','processing','queued'} else previous['state']
            if len(reply.text)>2000:
                self.store.execute("INSERT INTO owner_replies VALUES(?,?,?,?,?,NULL)",(reply.message_id,question['id'],reply.text,reply.created_at.isoformat(),'too_long'))
                await self._ack(question,'Please shorten your answer to 2,000 characters or fewer; it has not been spoken.',reply.message_id+':long')
                return 'too_long'
            now=datetime.now(UTC).isoformat()
            from .knowledge import MAX_MEETING_CHARS
            with self.repository._connect() as db:
                current=db.execute('SELECT COALESCE(SUM(length(content)),0) FROM knowledge_sources WHERE session_id=?',(sid,)).fetchone()[0]
                full=current+len(reply.text)>MAX_MEETING_CHARS
                db.execute('INSERT INTO owner_replies VALUES(?,?,?,?,?,?)',(reply.message_id,question['id'],reply.text,reply.created_at.isoformat(),'needs_attention' if full else 'pending','Knowledge limit reached; answer saved but not spoken' if full else None))
                if not full:
                    self.meeting.knowledge._store(db,sid,'discord:'+reply.message_id,'discord_owner','Owner reply '+reply.message_id,None,[(f'Discord message {reply.message_id}',reply.text)],now)
                    db.execute('INSERT INTO qa_log VALUES(?,?,?,?,?,?)',('discord:'+reply.message_id,sid,question['question'],reply.text,'[]',now))
                    db.execute("UPDATE unanswered_questions SET state='answered',error=NULL WHERE id=?",(question['id'],))
            self._event(self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(question['id'],)))
            self.repository.record_event(sid,'owner.reply',{'id':reply.message_id,'question_id':question['id'],'text':reply.text,'state':'needs_attention' if full else 'pending'})
            if full: return 'needs_attention'
            return await self._relay(reply.message_id,question)

    async def _relay(self,message_id,question):
        sid=question['session_id']
        reply=self.store.one('SELECT * FROM owner_replies WHERE id=?',(message_id,))
        if reply['state']!='pending': return reply['state']
        if not await self.meeting.playback.is_live(sid):
            self.store.execute("UPDATE owner_replies SET state='saved_after_end' WHERE id=?",(message_id,))
            await self._ack(question,'Saved in the meeting notes; not spoken because the meeting has ended.',message_id+':ended')
            if getattr(self.meeting,'minutes',None): self.meeting.minutes.schedule(sid)
            return 'saved_after_end'
        if getattr(self.meeting.playback,'muted',lambda _:False)(sid):
            session=self.repository.get_session(sid)
            if session.platform=='discord':
                self.store.execute("UPDATE owner_replies SET state='saved_muted',error='Speech was muted; answer saved without automatic replay' WHERE id=?",(message_id,))
                return 'saved_muted'
            return 'queued'
        if not self.meeting.playback.available(sid):return 'queued'
        self.store.execute("UPDATE owner_replies SET state='processing' WHERE id=? AND state='pending'",(message_id,))
        session=self.repository.get_session(sid)
        try:
            await self.meeting.queue_speech(sid,f'{session.owner_name} says: {reply["text"]}','discord:'+message_id)
        except Exception:
            live=await self.meeting.playback.is_live(sid)
            state='needs_attention' if live else 'saved_after_end'
            self.store.execute('UPDATE owner_replies SET state=?,error=? WHERE id=?',(state,'Playback did not complete; do not replay without checking',message_id))
            if not live:
                if getattr(self.meeting,'minutes',None): self.meeting.minutes.schedule(sid)
                await self._ack(question,'Saved in the meeting notes; not spoken because the meeting has ended.',message_id+':ended')
            return state
        self.store.execute("UPDATE owner_replies SET state='queued' WHERE id=? AND state='processing'",(message_id,))
        self.repository.record_event(sid,'owner.relay_queued',{'id':message_id,'question_id':question['id']})
        return 'queued'

    async def drain_replies(self):
        replies=self.store.all("SELECT r.id,r.question_id,q.session_id FROM owner_replies r JOIN unanswered_questions q ON q.id=r.question_id WHERE r.state='pending' ORDER BY r.created_at")
        attempted={}
        for reply in replies:
            sid=reply['session_id']
            lock=self.meeting.locks.setdefault(sid,asyncio.Lock())
            if lock.locked() or attempted.get(sid,0)>=4: continue
            attempted[sid]=attempted.get(sid,0)+1
            question=self.store.one('SELECT * FROM unanswered_questions WHERE id=?',(reply['question_id'],))
            async with lock:
                await self._relay(reply['id'],question)

    def owner_playback_failed(self,sid,message_id):
        message='Owner reply playback failed or was interrupted; check before replaying'
        self.store.execute("UPDATE owner_replies SET state='needs_attention',error=? WHERE id=? AND question_id IN (SELECT id FROM unanswered_questions WHERE session_id=?)",(message,message_id,sid))
        self.store.execute('UPDATE unanswered_questions SET error=? WHERE session_id=? AND id IN (SELECT question_id FROM owner_replies WHERE id=?)',(message,sid,message_id))
        self.repository.record_event(sid,'owner.relay_failed',{'id':message_id})

    def recover(self):
        self.store.execute("UPDATE escalation_outbox SET state='needs_attention',error='Interrupted send; reconcile before retrying' WHERE state='processing'")
        self.store.execute("UPDATE unanswered_questions SET state='delivery_failed',error='Interrupted send; reconcile before retrying' WHERE state='escalation_queued' AND id IN (SELECT question_id FROM escalation_outbox WHERE state='needs_attention')")
        for reply in self.store.all("SELECT r.id,q.session_id FROM owner_replies r JOIN unanswered_questions q ON q.id=r.question_id WHERE r.state='processing'"):
            self.owner_playback_failed(reply['session_id'],reply['id'])
        self.store.execute("UPDATE speech_intents SET state='needs_attention' WHERE state='processing'")
        playback=self.meeting.playback
        recall=getattr(playback,'recall',None) or getattr(getattr(playback,'adapters',{}).get('google_meet'),'recall',None)
        if recall:
            def uncertain(key):
                audio=recall.store.one('SELECT state,expires FROM recall_audio WHERE id=?',(key,))
                return not audio or audio['state'] in {'failed','expired','cancelled','playing'} or (audio['state']!='played' and audio['expires']<self.clock())
            for reply in self.store.all("SELECT r.id,q.session_id FROM owner_replies r JOIN unanswered_questions q ON q.id=r.question_id WHERE r.state='queued'"):
                key='discord:'+reply['id']
                if uncertain(key):
                    self.owner_playback_failed(reply['session_id'],reply['id'])
                    self.store.execute("UPDATE speech_intents SET state='needs_attention' WHERE id=?",(key,))
            for question in self.store.all("SELECT session_id,prompt_key FROM unanswered_questions WHERE state='awaiting_urgency'"):
                if uncertain(question['prompt_key']): self.cancel_prompt(question['session_id'],question['prompt_key'])

    async def worker(self):
        self.recover()
        while True:
            try:
                await self.drain_replies()
                if not await self.run_once(): await asyncio.sleep(0.25)
            except asyncio.CancelledError: raise
            except Exception: await asyncio.sleep(1)
