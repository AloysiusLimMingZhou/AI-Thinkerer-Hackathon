"""Versioned, bounded, path-free IPC. Interaction tokens never cross this boundary."""
from __future__ import annotations
import base64,json
from typing import Annotated,Literal,Union
from uuid import uuid4
from pydantic import BaseModel,ConfigDict,Field,TypeAdapter,AwareDatetime,field_validator
MAX_FRAME=12*1024*1024
MAX_WAV=512*1024
MAX_MP3=8*1024*1024
Id=Annotated[str,Field(min_length=1,max_length=200)]
class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')
    protocol_version: Literal[1]=1
class WorkerHealth(Strict):
    type: Literal['health']='health'
    gateway: bool=False
    connection: bool=False
    decoder: bool=False
    receiver: bool=False
    player: bool=False
    session_id: Id|None=None
    generation: Id|None=None
class Scoped(Strict):
    session_id: Id
    generation: Id
class DiscordCommandRequest(Strict):
    type: Literal['command']='command'
    interaction_id: Id
    command: Literal['join','leave','mute','unmute','stop-speaking','status']
    guild_id: Id
    actor_id: Id
    channel_id: Id|None=None
    briefing_id: Id|None=None
class AudioUtterance(Scoped):
    type: Literal['utterance']='utterance'
    event_id: Id
    participant_id: Id
    speaker: Annotated[str,Field(min_length=1,max_length=100)]
    spoken_at: AwareDatetime
    received_at: AwareDatetime
    wav_base64: str
    is_bot: bool=False
    is_self: bool=False
    @field_validator('wav_base64')
    @classmethod
    def audio(cls,value): decode_media(value,MAX_WAV); return value
class PlaybackAck(Scoped):
    type: Literal['playback']='playback'
    key: Id
    state: Literal['queued','playing','completed','failed','cancelled']
    # Times a live reply ran dry and the player filled the gap with silence.
    underruns: Annotated[int,Field(ge=0,le=100000)]|None=None
class LiveParticipant(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id: Id
    speaker: Annotated[str,Field(min_length=1,max_length=100)]
class LiveAudio(Scoped):
    type: Literal['live_audio']='live_audio'
    pcm_base64: str
    offset_ms: int=Field(ge=0)
    participants: list[LiveParticipant]=Field(default_factory=list,max_length=8)
    @field_validator('pcm_base64')
    @classmethod
    def pcm(cls,v):
        data=decode_media(v,3200)
        if len(data)!=3200:raise ValueError('Expected 100 ms mono 16 kHz PCM')
        return v
class AudioGap(Scoped):
    type: Literal['audio_gap']='audio_gap'
    participant_id: Id|None=None
    spoken_at: AwareDatetime
    reason: Annotated[str,Field(max_length=100)]
class Disconnected(Scoped):
    type: Literal['disconnected']='disconnected'
    reason: Annotated[str,Field(max_length=100)]
class MeetChat(Scoped):
    type: Literal['meet_chat']='meet_chat'
    ok: bool
    reason: Annotated[str,Field(max_length=100)]|None=None
class Ready(Strict):
    type: Literal['ready']='ready'
    gateway: bool
    decoder: bool
    self_id: Id|None=None
class Response(Strict):
    type: Literal['response']='response'
    request_id: Id
    ok: bool
    data: dict=Field(default_factory=dict)
    error: Annotated[str,Field(max_length=100)]|None=None
class Autocomplete(Strict):
    type: Literal['autocomplete']='autocomplete'
    interaction_id: Id
    guild_id: Id
    actor_id: Id
    query: Annotated[str,Field(max_length=100)]
class OwnerReply(Strict):
    type: Literal['owner_reply']='owner_reply'
    id: Id
    guild_id: Id|None=None  # None: a direct message
    channel_id: Id
    author_id: Id
    reference_id: Id|None=None  # the message this one replies to
    content: Annotated[str,Field(max_length=4000)]
    bot: bool=False
    webhook: bool=False
    is_edit: bool=False
    has_attachments: bool=False
    created_at: AwareDatetime|None=None
class TextQuestion(Scoped):
    type: Literal['text_question']='text_question'
    message_id: Id
    guild_id: Id
    channel_id: Id
    author_id: Id
    speaker: Annotated[str,Field(min_length=1,max_length=100)]
    content: Annotated[str,Field(min_length=1,max_length=4000)]
    created_at: AwareDatetime
WorkerEvent=Annotated[Union[MeetChat,WorkerHealth,DiscordCommandRequest,AudioUtterance,LiveAudio,PlaybackAck,AudioGap,Disconnected,Ready,Response,Autocomplete,OwnerReply,TextQuestion],Field(discriminator='type')]
EVENT=TypeAdapter(WorkerEvent)
def decode_media(value,limit):
    if not isinstance(value,str) or len(value)>4*((limit+2)//3): raise ValueError('Media exceeds limit')
    try: result=base64.b64decode(value,validate=True)
    except Exception: raise ValueError('Invalid media encoding') from None
    if not result or len(result)>limit: raise ValueError('Invalid media size')
    return result
def parse_event(line):
    if len(line.encode('utf-8') if isinstance(line,str) else line)>MAX_FRAME: raise ValueError('IPC frame too large')
    return EVENT.validate_json(line)
class RPC(Strict):
    request_id: Id=Field(default_factory=lambda:str(uuid4()))
class StatusCommand(RPC):
    type: Literal['status']='status'
class CallCommand(RPC):
    type: Literal['leave','stop']
    session_id: Id
    generation: Id
class JoinCommand(RPC):
    type: Literal['join']='join'
    session_id: Id
    generation: Id
    guild_id: Id
    channel_id: Id
    live: bool=False
class MeetJoinCommand(RPC):
    type: Literal['meet_join']='meet_join'
    session_id: Id
    generation: Id
    meeting_url: Annotated[str,Field(pattern=r'^https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}$')]
    bot_name: Annotated[str,Field(min_length=1,max_length=100)]
    # Posted in the meeting chat once admitted, like the /join reply on Discord.
    chat_message: Annotated[str,Field(min_length=1,max_length=500)]|None=None
class MuteCommand(RPC):
    type: Literal['mute']='mute'
    session_id: Id
    generation: Id
    muted: bool
class PlayCommand(RPC):
    type: Literal['play']='play'
    session_id: Id
    generation: Id
    key: Id
    audio_base64: str
    @field_validator('audio_base64')
    @classmethod
    def audio(cls,v): decode_media(v,MAX_MP3); return v
class PCMCommand(RPC):
    type: Literal['pcm']='pcm'
    session_id: Id
    generation: Id
    key: Id
    audio_base64: str
    @field_validator('audio_base64')
    @classmethod
    def pcm(cls,v):
        data=decode_media(v,32000)
        if len(data)%2:raise ValueError('PCM samples must be aligned')
        return v
class PCMEndCommand(RPC):
    type: Literal['pcm_end']='pcm_end'
    session_id: Id
    generation: Id
    key: Id
class InteractionResult(RPC):
    type: Literal['interaction_result']='interaction_result'
    interaction_id: Id
    content: Annotated[str,Field(max_length=2000)]|None=None
    choices: list[dict[str,str]]|None=Field(default=None,max_length=25)
class TextReplyCommand(RPC):
    type: Literal['text_reply']='text_reply'
    session_id: Id
    generation: Id
    channel_id: Id
    message_id: Id
    content: Annotated[str,Field(min_length=1,max_length=12000)]
WorkerCommand=Annotated[Union[StatusCommand,CallCommand,JoinCommand,MeetJoinCommand,MuteCommand,PlayCommand,PCMCommand,PCMEndCommand,InteractionResult,TextReplyCommand],Field(discriminator='type')]
COMMAND=TypeAdapter(WorkerCommand)
def command(kind,**kwargs): return COMMAND.validate_python(dict(type=kind,**kwargs))
