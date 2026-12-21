from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    openai_api_key: str | None = None
    elevenlabs_api_key: str | None = None
    openai_model: str = "gpt-6-luna"
    openai_transcription_model: str = "gpt-transcribe"
    openai_answer_model: str = "gpt-6-luna"
    elevenlabs_voice_id: str = "IKne3meq5aSn9XLyUdCD"
    elevenlabs_model_id: str = "eleven_v4_turbo"
    database_path: Path = Path("data/meeting_agent.db")
    cors_origins: tuple[str, ...] = ("http://localhost:3000",)
    app_base_url: str = "http://localhost:8000"
    web_base_url: str = 'http://localhost:3000'
    oauth_encryption_key: str | None = None
    google_client_id: str | None = None
    google_client_secret: str | None = None
    backend_api_token: str | None = None
    recall_api_key: str | None = None
    recall_region: str = "ap-northeast-1"
    recall_webhook_verification_secret: str | None = None
    public_api_base_url: str | None = None
    recall_media_base_url: str | None = None
    recall_calendar_callback_uri: str | None = None
    discord_voice_enabled: bool = False
    discord_voice_mode: str = 'legacy'
    openai_live_model: str = 'gpt-live-1'
    openai_live_voice: str = 'marin'
    openai_live_max_seconds: int = 3600
    discord_node_executable: str = 'node'
    discord_ffmpeg_executable: str = 'ffmpeg'
    discord_max_attendance_seconds: int = 14400
    discord_bot_token: str | None = None
    meet_bridge_enabled: bool = True
    meet_chrome_executable: str | None = None
    meet_profile_dir: Path = Path('data/meet-profile')
    discord_guild_id: str | None = None
    discord_escalation_channel_id: str | None = None
    discord_owner_user_id: str | None = None
    # Send owner questions as a direct message instead of the escalation channel.
    discord_escalation_dm: bool = False
    ai_monthly_soft_limit_usd: str = "5"
    ai_monthly_hard_limit_usd: str = "8"
    ai_budget_timezone: str = "Asia/Kuala_Lumpur"

    def __post_init__(self):
        if self.discord_voice_mode not in {'legacy','gpt_live'}:
            raise ValueError('Discord voice mode must be legacy or gpt_live')
        if self.openai_live_model!='gpt-live-1' or not 60<=self.openai_live_max_seconds<=14400:
            raise ValueError('Unsupported Live model or duration')
        if not 60 <= self.discord_max_attendance_seconds <= 14400:
            raise ValueError('Discord maximum attendance must be 60..14400 seconds')
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        from .cost_rates import dollars_to_micro
        try:
            soft = dollars_to_micro(self.ai_monthly_soft_limit_usd)
            hard = dollars_to_micro(self.ai_monthly_hard_limit_usd)
            ZoneInfo(self.ai_budget_timezone)
            if hard <= 0 or soft > hard:
                raise ValueError("Require 0 <= soft limit <= positive hard limit")
        except (ArithmeticError, ZoneInfoNotFoundError, TypeError) as exc:
            raise ValueError("Invalid monthly budget settings") from exc

    def discord_needs(self,key):
        """Whether a Discord setting is required: the channel is not, for DMs."""
        return not (key=='discord_escalation_channel_id' and self.discord_escalation_dm)

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        origins = tuple(
            origin.strip()
            for origin in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
            if origin.strip()
        )
        return cls(
            ai_monthly_soft_limit_usd=os.getenv('AI_MONTHLY_SOFT_LIMIT_USD','5'),
            ai_monthly_hard_limit_usd=os.getenv('AI_MONTHLY_HARD_LIMIT_USD','8'),
            ai_budget_timezone=os.getenv('AI_BUDGET_TIMEZONE','Asia/Kuala_Lumpur'),
            discord_voice_enabled=os.getenv('DISCORD_VOICE_ENABLED','false').lower()=='true',
            discord_voice_mode=os.getenv('DISCORD_VOICE_MODE','legacy'),
            openai_live_model=os.getenv('OPENAI_LIVE_MODEL','gpt-live-1'),
            openai_live_voice=os.getenv('OPENAI_LIVE_VOICE','marin'),
            openai_live_max_seconds=int(os.getenv('OPENAI_LIVE_MAX_SECONDS','3600')),
            discord_node_executable=os.getenv('DISCORD_NODE_EXECUTABLE','node'),
            discord_ffmpeg_executable=os.getenv('DISCORD_FFMPEG_EXECUTABLE','ffmpeg'),
            discord_max_attendance_seconds=int(os.getenv('DISCORD_MAX_ATTENDANCE_SECONDS','14400')),
            discord_bot_token=os.getenv('DISCORD_BOT_TOKEN') or None,
            meet_bridge_enabled=os.getenv('MEET_BRIDGE_ENABLED','true').lower()=='true',
            meet_chrome_executable=os.getenv('MEET_CHROME_EXECUTABLE') or None,
            meet_profile_dir=Path(os.getenv('MEET_PROFILE_DIR','data/meet-profile')),
            discord_guild_id=os.getenv('DISCORD_GUILD_ID') or None,
            discord_escalation_channel_id=os.getenv('DISCORD_ESCALATION_CHANNEL_ID') or None,
            discord_owner_user_id=os.getenv('DISCORD_OWNER_USER_ID') or None,
            discord_escalation_dm=os.getenv('DISCORD_ESCALATION_DM','false').lower()=='true',
            recall_media_base_url=(os.getenv("RECALL_MEDIA_BASE_URL") or "").rstrip("/")
            or None,
            backend_api_token=os.getenv("BACKEND_API_TOKEN") or None,
            recall_api_key=os.getenv("RECALL_API_KEY") or None,
            recall_region=os.getenv("RECALL_REGION", "ap-northeast-1"),
            recall_webhook_verification_secret=os.getenv(
                "RECALL_WEBHOOK_VERIFICATION_SECRET"
            )
            or None,
            public_api_base_url=(os.getenv("PUBLIC_API_BASE_URL") or "").rstrip("/")
            or None,
            recall_calendar_callback_uri=os.getenv("RECALL_CALENDAR_CALLBACK_URI")
            or None,
            openai_api_key=os.getenv("OPENAI_API_KEY") or None,
            elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY") or None,
            openai_model=os.getenv("OPENAI_MODEL", "gpt-6-luna"),
            openai_transcription_model=os.getenv("OPENAI_TRANSCRIPTION_MODEL", "gpt-transcribe"),
            openai_answer_model=os.getenv("OPENAI_ANSWER_MODEL", "gpt-6-luna"),
            elevenlabs_voice_id=os.getenv(
                "ELEVENLABS_VOICE_ID", "IKne3meq5aSn9XLyUdCD"
            ),
            elevenlabs_model_id=os.getenv("ELEVENLABS_MODEL_ID", "eleven_v4_turbo"),
            database_path=Path(os.getenv("MEETING_AGENT_DB", "data/meeting_agent.db")),
            cors_origins=origins,
            app_base_url=os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/"),
            web_base_url=os.getenv('WEB_BASE_URL','http://localhost:3000').rstrip('/'),
            oauth_encryption_key=os.getenv("OAUTH_ENCRYPTION_KEY") or None,
            google_client_id=os.getenv("GOOGLE_CLIENT_ID") or None,
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET") or None,
        )
