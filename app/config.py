"""Configuration management combining .env and config.yaml.

Uses Pydantic v2 and pydantic-settings for robust validation and type safety.
"""

from pathlib import Path
import os
from typing import Any, Dict, List, Optional
import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class TeamConfig(BaseModel):
    id: int = 86
    name: str = "Real Madrid CF"
    short_name: str = "Real Madrid"
    tla: str = "RMA"


class CompetitionItem(BaseModel):
    code: str
    name: str


class CompetitionsConfig(BaseModel):
    primary: List[CompetitionItem] = Field(
        default_factory=lambda: [
            CompetitionItem(code="PD", name="Primera Division (La Liga)"),
            CompetitionItem(code="CL", name="UEFA Champions League"),
        ]
    )
    secondary: List[CompetitionItem] = Field(
        default_factory=lambda: [
            CompetitionItem(code="PL", name="Premier League"),
            CompetitionItem(code="BL1", name="Bundesliga"),
            CompetitionItem(code="SA", name="Serie A"),
        ]
    )


class LimitsConfig(BaseModel):
    max_posts_per_day: int = 4
    min_gap_minutes: int = 90
    max_gemini_calls_per_day: int = 50
    football_data_max_req_per_min: int = 6
    comment_poll_seconds: int = 30
    comment_poll_minutes: int = 1
    comment_max_history_days: int = 7
    similarity_threshold: float = 0.8
    similarity_lookback_posts: int = 60


class ScheduleConfig(BaseModel):
    owner_timezone: str = "Europe/Madrid"
    quiet_hours_start: int = 23
    quiet_hours_end: int = 7


class FeaturesConfig(BaseModel):
    enable_grounding: bool = False
    fd_plan: str = "free"
    auto_reply_mode: bool = False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application Mode
    dry_run: bool = Field(default=True, alias="DRY_RUN")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    app_env: str = Field(default="development", alias="APP_ENV")

    # Telegram Control Room
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    owner_chat_id: int = Field(default=0, alias="OWNER_CHAT_ID")
    default_locale: str = Field(default="so", alias="DEFAULT_LOCALE")

    # Google Gemini API
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_comments_api_key: Optional[str] = Field(default=None, alias="GEMINI_COMMENTS_API_KEY")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL")
    enable_grounding: bool = Field(default=False, alias="ENABLE_GROUNDING")
    gemini_max_calls_per_day: int = Field(default=50, alias="GEMINI_MAX_CALLS_PER_DAY")
    auto_reply_mode: bool = Field(default=False, alias="AUTO_REPLY_MODE")

    # football-data.org v4
    football_data_api_key: str = Field(default="", alias="FOOTBALL_DATA_API_KEY")
    fd_plan: str = Field(default="free", alias="FD_PLAN")

    # Facebook Graph API
    fb_page_id: str = Field(default="", alias="FB_PAGE_ID")
    fb_page_access_token: str = Field(default="", alias="FB_PAGE_ACCESS_TOKEN")
    fb_app_id: str = Field(default="", alias="FB_APP_ID")
    fb_app_secret: str = Field(default="", alias="FB_APP_SECRET")
    fb_graph_version: str = Field(default="v21.0", alias="FB_GRAPH_VERSION")

    # Storage paths
    database_url: str = Field(
        default="sqlite+aiosqlite:///data/madridista.db", alias="DATABASE_URL"
    )
    data_dir: Path = Field(default=Path("data"), alias="DATA_DIR")
    media_dir: Path = Field(default=Path("data/media"), alias="MEDIA_DIR")

    # Dashboard / Telegram Mini App
    dashboard_host: str = Field(default="0.0.0.0", alias="DASHBOARD_HOST")
    dashboard_port: int = Field(default=8080, alias="DASHBOARD_PORT")
    dashboard_public_url: str = Field(default="http://localhost:8080", alias="DASHBOARD_PUBLIC_URL")

    # YAML configurations
    team: TeamConfig = Field(default_factory=TeamConfig)
    competitions: CompetitionsConfig = Field(default_factory=CompetitionsConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    features: FeaturesConfig = Field(default_factory=FeaturesConfig)

    @classmethod
    def load(cls, config_yaml_path: Optional[Path] = None, **overrides: Any) -> "Settings":
        """Load settings from environment and config.yaml."""
        yaml_data: Dict[str, Any] = {}
        target_yaml = config_yaml_path or Path("config.yaml")
        if target_yaml.exists():
            with open(target_yaml, "r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
                if isinstance(loaded, dict):
                    yaml_data = loaded

        # Overlay YAML structure
        merged_kwargs = {**yaml_data, **overrides}
        settings = cls(**merged_kwargs)

        # Render / PaaS auto-configuration:
        # 1. Bind to platform-injected PORT if DASHBOARD_PORT wasn't explicitly set
        env_port = os.environ.get("PORT")
        if env_port and "DASHBOARD_PORT" not in os.environ and "dashboard_port" not in overrides:
            try:
                settings.dashboard_port = int(env_port)
            except ValueError:
                pass

        # 2. Auto-use Render's HTTPS URL for Telegram Mini App unless explicitly overridden
        render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
        if render_url and (
            not settings.dashboard_public_url
            or settings.dashboard_public_url.startswith("http://localhost")
        ):
            settings.dashboard_public_url = render_url

        # Ensure directories exist
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.media_dir.mkdir(parents=True, exist_ok=True)

        return settings


# Global settings singleton
settings = Settings.load()
