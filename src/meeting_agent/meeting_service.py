"""One transcript-to-decision pipeline for all meeting transports."""
import asyncio
import hashlib
import json
import re
import time
from datetime import UTC, datetime

from .meeting_models import BrainAnswer, UNKNOWN_ANSWER, UNKNOWN_TEXT_ANSWER
from .models import AgentDecision, Citation, TranscriptEntry, UtteranceCreate
from .services import conversation_gate, wake_pattern
from .budget import PaidCallContext, paid_call_context


def social_text(text,name):
    text=re.sub(r'(?<!\w)'+wake_pattern(name)+r'(?!\w)','',' '.join(text.split()),flags=re.I)
    text=' '.join(re.sub(r'[^\w\s]',' ',text).lower().split())
    # Spoken stutters ("how how is it going") repeat a word.
    return re.sub(r'\b(\w+)(?: \1\b)+',r'\1',text)


_THANKS_EXTRA={'okay','ok','can','so','alright','yeah','yes','um','uh','hey','hi','much','very','a','lot','again','for','your','the','help','really','cool','nice','great','all','right'}
_THANKS_END=re.compile(r'(?:\bthanks|\bthank you)(?: (?:so much|very much|a lot))?(?: for (?:that|this|the help|your help|helping|the update|the info|the information|letting me know))?(?: (?:again|okay|ok))?$')
_ASKS=re.compile(r'\b(?:what|when|where|why|who|which|how|can|could|would|will|please|tell|check|find|ask|send|let me know|do you|is there|are there)\b')
_NOISE_TAG=re.compile(r'\[[^\[\]]*\]?')


def acknowledgement(text,name):
    original=text
    text=social_text(text,name)
    words=text.split()
    # "Okay, can... okay, thank you": thanks wrapped in filler words.
    if {'thanks','thank'}&set(words) and len(words)<=8 and set(words)<=_THANKS_EXTRA|{'thanks','thank','you'}:return True
    if re.fullmatch(r'(?:(?:hey|hi|hello|yo|all right|alright|okay|ok) )*(?:thanks(?: a lot| so much| very much)?|thank you(?: so much| very much| a lot)?)(?: (?:for your help|for the help|again|okay|ok))?',text):return True
    # "All right, sure. Thank you": a short reaction that ends in thanks, as
    # long as nothing before the thanks asks for something.
    end=_THANKS_END.search(text)
    if not end or '?' in original:return False
    before=text[:end.start()].split()
    return len(before)<=6 and not _ASKS.search(text[:end.start()])


_FILLER_WORDS=r'(?:(?:uh|um|uhm|er|ah|so|yo|hey|hi|hello|okay|ok|well|oh|mm|alright|all right) )*'
_HOW_ARE_YOU=re.compile(_FILLER_WORDS+r"(?:how s it going|how is it going|how are you(?: doing)?(?: today)?|how are things(?: going)?|how s your day(?: been)?(?: going)?|how is your day(?: going)?|how have you been|what s up|whats up|you good)(?: on| there| today| with you)?")
_GREETING_ONLY=re.compile(r'(?:(?:uh|um|uhm|er|ah|so|yo|hey|hi|hello|okay|ok|well|oh|mm|there|again|good (?:morning|afternoon|evening))\s*)*')
FILLERS=('Let me search up the knowledge base, hold up.','Hmm...','Okay...','Hmm, almost there.')


# Spoken transcripts often drop the question mark, so a sentence that opens
# like a question counts too. One that trails off ("do you know what") is not
# finished yet.
_QUESTION_LEAD=re.compile(r'(?:(?:uh|um|uhm|er|ah|so|yo|hey|hi|hello|okay|ok|well|oh|mm|alright|all right|and|but|also|actually|sorry|quick question) )*')
_QUESTION_START=re.compile(r'(?:what|whats|when|where|who|whom|whose|why|how|which|is|are|was|were|am|do|does|did|can|could|will|would|should|shall|may|might|have|has|had|any|anything|tell me|explain|remind me|i wonder|wondering)\b')
_TRAILING_OFF=re.compile(r'\b(?:what|when|where|who|why|how|which|the|a|an|and|or|but|my|our|your)$')


def is_question(text,name):
    """Whether an utterance asks something; only questions search the knowledge base."""
    if text.rstrip().endswith('?'):return True
    words=social_text(text,name)
    words=words[_QUESTION_LEAD.match(words).end():]
    return bool(_QUESTION_START.match(words)) and not _TRAILING_OFF.search(words)


def present(name):
    return f"Hey, {name}'s here."


def conversational_reply(text,name):
    """Instant replies that need no knowledge and no model call."""
    if acknowledgement(text,name):return "You're welcome."
    text=social_text(text,name)
    if text in {'got it','understood','sounds good','all right','alright','okay','ok','that helps','makes sense'}:
        return 'Got it.'
    # The name with only a greeting or filler words around it.
    if _GREETING_ONLY.fullmatch(text):return present(name)
    if _HOW_ARE_YOU.fullmatch(text):return 'Doing well, thanks! How about you?'
    if re.fullmatch(_FILLER_WORDS+r'(?:can you hear me|are you there|are you listening|you there)',text):return present(name)
    if re.fullmatch(r'(?:(?:okay|ok|alright|all right|thanks|thank you) )*(?:bye(?: bye)?|goodbye|see you(?: later)?)',text):return 'See you.'
    return None


def social_request(text,name):
    text=social_text(text,name)
    if conversational_reply(text,name): return True
    return bool(re.fullmatch(r'(?:hi|hey|hello|thanks|thank you|hi how are you|how are you|who are you|what is your name|got it|okay|ok|(?:nice|good) to meet you(?: too)?)',text))


def _comparable(text):
    """Evidence text with case, spacing, line wraps, curly quotes and dashes evened out."""
    text=text.casefold().translate(str.maketrans({'\u2018':"'",'\u2019':"'",'\u201c':'"','\u201d':'"','\u2013':'-','\u2014':'-'}))
    return ' '.join(text.split()).strip(' .,;:!?"\'')


def _quoted(quote,chunk):
    quote=_comparable(quote)
    return bool(quote) and quote in _comparable(chunk.text)


def grounding_outcome(result,chunks,allow_social=False):
    if not isinstance(result,BrainAnswer): return 'invalid_model_result'
    if result.kind=='unknown': return 'model_unknown'
    if not result.text.strip(): return 'empty_answer'
    if result.kind=='social': return 'social' if allow_social else 'social_not_allowed'
    if not result.evidence: return 'missing_evidence'
    by_id={chunk.id:chunk for chunk in chunks}
    for evidence in result.evidence:
        chunk=by_id.get(evidence.chunk_id)
        if not chunk: return 'unknown_chunk'
        if not _quoted(evidence.quote,chunk): return 'invalid_quote'
    return 'supported'


def grounded_result(result,chunks,allow_social=False):
    if not isinstance(result,BrainAnswer):
        return UNKNOWN_ANSWER,[],'defer'
    if result.kind=='social' and allow_social and result.text.strip():
        return result.text.strip(),[],'answer'
    by_id={chunk.id:chunk for chunk in chunks}
    citations=[]
    if result.kind=='supported' and result.text.strip() and result.evidence:
        for evidence in result.evidence:
            chunk=by_id.get(evidence.chunk_id)
            if not chunk or not _quoted(evidence.quote,chunk):
                return UNKNOWN_ANSWER,[],'defer'
            citations.append(Citation(id=chunk.id,source=chunk.source,title=chunk.title,
                filename=chunk.filename,locator=chunk.locator,quote=evidence.quote))
        return result.text.strip(),citations,'answer'
    return UNKNOWN_ANSWER,[],'defer'


class MeetingService:
    def __init__(self,repository,brain,knowledge,playback):
        self.repository,self.brain,self.knowledge,self.playback=repository,brain,knowledge,playback
        self.locks={}
        self.escalations=None
        with repository._connect() as db:
            columns={r[1] for r in db.execute('PRAGMA table_info(transcript)')}
            if 'participant_id' not in columns: db.execute('ALTER TABLE transcript ADD COLUMN participant_id TEXT')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS meeting_inputs(id TEXT PRIMARY KEY,session_id TEXT,state TEXT,decision TEXT);
                CREATE TABLE IF NOT EXISTS speech_intents(id TEXT PRIMARY KEY,session_id TEXT,text TEXT,state TEXT);
            ''')

    async def ingest(self,sid,utterance,*,preview=False,text_only=False):
        # Typed questions have a separate queue, so a slow answer cannot hold up voice turns.
        async with self.locks.setdefault((sid,'text') if text_only else sid,asyncio.Lock()):
            with paid_call_context(PaidCallContext(sid, f'ingest:{utterance.platform}:{utterance.event_id}', 'ingest')):
                return await self._ingest(sid,utterance,preview,text_only)

    async def _ingest(self,sid,u,preview,text_only=False):
        speak=not preview and not text_only
        key=hashlib.sha256(f'{sid}:{u.platform}:{u.event_id}'.encode()).hexdigest()
        session=self.repository.get_session(sid)
        if not session: raise ValueError('Unknown session')
        with self.repository._connect() as db:
            prior=db.execute('SELECT decision FROM meeting_inputs WHERE id=?',(key,)).fetchone()
            if prior and prior['decision'] and u.is_final:
                previous=AgentDecision.model_validate_json(prior['decision'])
                if previous.reason=='waiting for final caption':
                    db.execute('DELETE FROM meeting_inputs WHERE id=?',(key,))
                    prior=None
            if prior:
                return AgentDecision.model_validate_json(prior['decision']) if prior['decision'] else AgentDecision(action='stay_silent',reason='Interrupted input needs attention')
            db.execute('INSERT INTO meeting_inputs VALUES(?,?,?,NULL)',(key,sid,'processing'))
        # Speech-to-text writes sounds as tags: "[cough", "[sneeze] [sniff]".
        spoken=' '.join(_NOISE_TAG.sub(' ',u.text).split())
        if not spoken:
            decision=AgentDecision(action='stay_silent',reason='no speech')
            self._decision(sid,key,decision)
            return decision
        if spoken!=u.text:u=u.model_copy(update={'text':spoken})
        is_self=u.is_self or (not u.participant_id and u.speaker.casefold() in {session.agent_name.casefold(),f'{session.agent_name} (AI delegate)'.casefold()})
        if is_self:
            decision=AgentDecision(action='stay_silent',reason='agent own voice')
            self._decision(sid,key,decision)
            return decision
        entry=self.repository.add_transcript(sid,UtteranceCreate(speaker=u.speaker[:100],text=u.text,is_final=u.is_final,spoken_at=u.spoken_at))
        with self.repository._connect() as db:
            db.execute('UPDATE transcript SET participant_id=? WHERE id=?',(u.participant_id,entry.id))
        self.repository.record_event(sid,'transcript.utterance',{**entry.model_dump(mode='json'),'participant_id':u.participant_id})
        # Follow-up windows and topics belong to a participant, even if other
        # speakers interleave, finish STT out of order, or share display names.
        history=[t for t in self.repository.get_transcript(sid)
            if t.spoken_at<=u.spoken_at and
            (t.participant_id==u.participant_id if u.participant_id else not t.participant_id and t.speaker==u.speaker)]
        qa=self.repository.get_speaker_qa(sid,u.participant_id,u.speaker)
        if self.escalations and speak and u.is_final and not getattr(self.playback,'muted',lambda _:False)(sid) and await self.playback.is_live(sid) and max((datetime.now(UTC)-u.received_at).total_seconds(),(datetime.now(UTC)-u.spoken_at).total_seconds())<=30:
            # "Ask Aloy ..." goes to the owner; a yes/no answers "Is this urgent?".
            # Neither needs the delegate's name.
            confirmation=(self.escalations.handle_note(sid,u) or self.escalations.handle_relay(sid,u,key,entry.id)
                or self.escalations.handle_confirmation(sid,u))
            if confirmation and confirmation.action=='stay_silent':
                self._decision(sid,key,confirmation,entry.id)
                return confirmation
            if confirmation:
                self.repository.add_qa(sid,u.text,confirmation.answer or '',[])
                self._decision(sid,key,confirmation,entry.id)
                await self.queue_speech(sid,confirmation.answer or '',key)
                return confirmation
        approved,reason=conversation_gate(u.text,speaker=u.speaker,participant_id=u.participant_id,session=session,transcript=history,qa_log=qa,force_answer=u.force_answer)
        if not u.is_final and not u.force_answer:
            approved,reason=False,'waiting for final caption'
        if speak:
            if max((datetime.now(UTC)-u.received_at).total_seconds(),(datetime.now(UTC)-u.spoken_at).total_seconds())>30:
                approved,reason=False,'stale transcript'
            elif not await self.playback.is_live(sid):
                approved,reason=False,'meeting ended'
            elif getattr(self.playback,'muted',lambda _:False)(sid):
                approved,reason=False,'speech muted'
            elif approved:
                prepare=getattr(self.playback,'prepare_reply',None)
                if prepare:await prepare(sid)
                if not self.playback.available(sid):
                    approved,reason=False,'reply queue full'
        if not approved:
            decision=AgentDecision(action='stay_silent',reason=reason)
            self._decision(sid,key,decision,entry.id)
            return decision
        if reason=='late wake name' and len(history)>=2:
            u=u.model_copy(update={'text':history[-2].text.rstrip(' ,.?')+', '+u.text.strip(' ,')})
        conversational=conversational_reply(u.text,session.agent_name)
        if conversational:
            answer=conversational
            self.repository.add_qa(sid,u.text,answer,[])
            decision=AgentDecision(action='answer',reason='acknowledgement',answer=answer)
            self._decision(sid,key,decision,entry.id)
            if speak: await self.queue_speech(sid,answer,key)
            return decision
        if not u.force_answer and not is_question(u.text,session.agent_name):
            # Statements, reactions and half sentences are not questions: say
            # nothing rather than "I don't know".
            decision=AgentDecision(action='stay_silent',reason='not a question')
            self._decision(sid,key,decision,entry.id)
            return decision
        query=u.text
        if qa and reason=='same-speaker conversation follow-up':
            query=' '.join(str(turn['question']) for turn in qa[-3:])+' '+query
        retrieval_started=time.perf_counter()
        chunks=self.knowledge.search(sid,query)
        retrieval_ms=round((time.perf_counter()-retrieval_started)*1000)
        social=social_request(u.text,session.agent_name)
        started=time.perf_counter()
        result=None
        if chunks or social:
            dialogue=list(history[-12:])
            dialogue.extend(TranscriptEntry(id='assistant-qa-'+str(i),speaker=session.agent_name,
                text=str(turn['answer']),is_final=True,spoken_at=datetime.fromisoformat(str(turn['created_at'])))
                for i,turn in enumerate(qa[-6:]))
            dialogue.sort(key=lambda turn:turn.spoken_at)
            # Say something at once, so people know they were heard.
            filler=asyncio.create_task(self._fill(sid,key)) if speak and chunks and not social and self._supports_filler(sid) else None
            try:
                result=await self.brain.answer(session,u.text,dialogue[-18:],chunks)
            finally:
                if filler:
                    filler.cancel()
                    await asyncio.gather(filler,return_exceptions=True)
            answer,citations,action=grounded_result(result,chunks,social)
        else:
            answer,citations,action=UNKNOWN_ANSWER,[],'defer'
        self.repository.record_event(sid,'agent.retrieval',{'utterance_id':entry.id,
            'chunk_ids':[chunk.id for chunk in chunks],'retrieval_ms':retrieval_ms,
            'model_kind':result.kind if isinstance(result,BrainAnswer) else None,
            'grounding':grounding_outcome(result,chunks,social) if result is not None else 'no_matching_knowledge'})
        if text_only and action=='defer':answer=UNKNOWN_TEXT_ANSWER
        self.repository.add_qa(sid,u.text,answer,citations)
        decision=AgentDecision(action=action,reason='knowledge unavailable' if action=='defer' else reason,answer=answer,citations=citations)
        if action=='defer' and speak and self.escalations:
            self.escalations.open_question(sid,u,key,entry.id)
        self._decision(sid,key,decision,entry.id,round((time.perf_counter()-started)*1000))
        if speak:
            if (datetime.now(UTC)-u.received_at).total_seconds()<=60:
                await self.queue_speech(sid,answer,key,round((time.perf_counter()-started)*1000))
        return decision

    def _supports_filler(self,sid):
        supports=getattr(self.playback,'supports_filler',None)
        return bool(supports(sid)) if callable(supports) else bool(getattr(self.playback,'filler',False))

    async def _fill(self,sid,key):
        """Speak short filler lines until the answer replaces them.

        Fillers bypass speech_intents: they are never logged as answers, and
        stopping one has no side effects on questions or escalations.
        """
        for index,line in enumerate(FILLERS):
            try:
                await self.playback.enqueue(sid,line,f'{key}:filler:{index}')
            except Exception:
                return
            self.repository.record_event(sid,'voice.filler',{'id':key,'index':index})
            while not self.playback.available(sid):
                await asyncio.sleep(.1)
            await asyncio.sleep(.6)

    def _decision(self,sid,key,decision,utterance_id=None,answer_ms=None):
        with self.repository._connect() as db:
            db.execute("UPDATE meeting_inputs SET state='done',decision=? WHERE id=?",(decision.model_dump_json(),key))
        payload=decision.model_dump(mode='json')
        payload.update(utterance_id=utterance_id,answer_ms=answer_ms)
        self.repository.record_event(sid,'agent.decision',payload)

    async def queue_speech(self,sid,text,key,answer_ms=0):
        with self.repository._connect() as db:
            inserted=db.execute("INSERT OR IGNORE INTO speech_intents VALUES(?,?,?,'processing')",(key,sid,text)).rowcount
        if not inserted: return
        started=time.perf_counter()
        try:
            await self.playback.enqueue(sid,text,key)
        except Exception:
            with self.repository._connect() as db: db.execute("UPDATE speech_intents SET state='needs_attention' WHERE id=?",(key,))
            self.repository.record_event(sid,'voice.failed',{'id':key})
            await self.playback_failed(sid,key)
            raise
        with self.repository._connect() as db: db.execute("UPDATE speech_intents SET state='queued' WHERE id=? AND state='processing'",(key,))
        voice_ms=round((time.perf_counter()-started)*1000)
        self.repository.record_event(sid,'voice.queued',{'id':key,'answer_ms':answer_ms,'voice_ms':voice_ms,'response_ready_ms':answer_ms+voice_ms})

    async def playback_failed(self,sid,key):
        with self.repository._connect() as db:
            db.execute("UPDATE speech_intents SET state='failed' WHERE id=? AND session_id=?",(key,sid))
        if self.escalations:
            self.escalations.cancel_prompt(sid,key)
            if key.startswith('discord:'):
                message_id=key.removeprefix('discord:')
                self.escalations.owner_playback_failed(sid,message_id)
