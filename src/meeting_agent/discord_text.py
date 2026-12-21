"""Knowledge-grounded mentions in the attended voice channel's text chat."""
import asyncio
from datetime import UTC,datetime

from .budget import BudgetExceeded
from .discord_protocol import command
from .meeting_models import MeetingUtterance


class DiscordTextReplies:
    def __init__(self,attendance,meeting):
        self.attendance,self.meeting=attendance,meeting
        self.store=attendance.store
        self.store.execute('''CREATE TABLE IF NOT EXISTS discord_text_replies(
            id TEXT PRIMARY KEY,session_id TEXT NOT NULL,generation TEXT NOT NULL,
            state TEXT NOT NULL,error TEXT)''')

    def current(self,event):
        row=self.store.attendance(event.session_id)
        return bool(row and row['state']=='active' and row['generation']==event.generation
            and row['guild_id']==event.guild_id==self.attendance.settings.discord_guild_id
            and row['channel_id']==event.channel_id)

    def finish(self,event,state,error=None):
        self.store.execute('UPDATE discord_text_replies SET state=?,error=? WHERE id=?',(state,error,event.message_id))
        self.meeting.repository.record_event(event.session_id,'discord.text_reply',{
            'message_id':event.message_id,'channel_id':event.channel_id,'state':state,'error_type':error})

    async def handle(self,event):
        age=(datetime.now(UTC)-event.created_at).total_seconds()
        if not self.current(event) or not -30<=age<=120 or not event.content.strip():return
        # Claim before awaiting the model; redelivery must neither spend nor post twice.
        if not self.store.execute("INSERT OR IGNORE INTO discord_text_replies VALUES(?,?,?,'processing',NULL)",
                (event.message_id,event.session_id,event.generation)):return
        try:
            error=None
            try:
                async with asyncio.timeout(75):
                    decision=await self.meeting.ingest(event.session_id,MeetingUtterance(
                        event_id='text:'+event.message_id,platform='discord',
                        participant_id='discord-text:'+event.author_id,speaker=event.speaker,
                        text=event.content,spoken_at=event.created_at,force_answer=True),text_only=True)
                content=decision.answer or 'I could not answer that question. Please mention me again to retry.'
                if len(content)>12000:
                    content='That answer is too long to send. Please ask a more specific question.'
            except BudgetExceeded:
                content="I can't answer more questions because this month's AI budget has been reached."
                error='BudgetExceeded'
            except Exception as exc:
                content='I could not finish that answer. Please mention me again to retry.'
                error=type(exc).__name__
            if not self.current(event):
                self.finish(event,'cancelled');return
            try:
                await self.attendance.worker.request(command('text_reply',session_id=event.session_id,
                    generation=event.generation,channel_id=event.channel_id,
                    message_id=event.message_id,content=content),timeout=30)
            except Exception as exc:
                # Delivery may be uncertain; a new mention is required for any retry.
                self.finish(event,'failed',type(exc).__name__)
            else:self.finish(event,'sent',error)
        except asyncio.CancelledError:
            self.finish(event,'interrupted');raise
