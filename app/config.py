"""Application settings, loaded from environment / .env (prefix CONFRADAR_)."""
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONFRADAR_", env_file=".env", extra="ignore")

    db_path: str = "data/tracker.db"
    # accepts CONFRADAR_ANTHROPIC_API_KEY or plain ANTHROPIC_API_KEY
    anthropic_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CONFRADAR_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    )
    extract_model: str = "claude-sonnet-5-5"  # model for official-page extraction
    verify_model: str | None = None  # model for the official-page check (default: extract_model)
    # What may go live without a click once the official page confirms it:
    auto_apply_new: bool = True       # brand-new facts (empty -> value)
    auto_apply_changes: bool = False  # changes to an existing value
    admin_password: str | None = None
    session_hours: int = 8            # admin login lifetime
    # Networks allowed to reach /admin and /changes (comma or space separated
    # CIDRs). Unset = no network limit (local development).
    admin_networks: str | None = None
    domain: str | None = None
    contact_email: str | None = None

    @property
    def db_url(self) -> str:
        p = Path(self.db_path)
        if not p.is_absolute():
            p = REPO_ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{p}"


settings = Settings()
