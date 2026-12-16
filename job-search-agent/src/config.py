"""Loads config.yaml and .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "claude-haiku-5-5"


@dataclass
class Config:
    timezone: str = "America/New_York"
    lookback_days: int = 60
    calendar_days_ahead: int = 14
    max_emails_per_run: int = 200
    companies: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    exclude_senders: list[str] = field(default_factory=list)
    follow_up_after_business_days: dict[str, int] = field(
        default_factory=lambda: {"interview": 5, "networking": 7, "application": 10}
    )
    holidays: list[str] = field(default_factory=list)  # optional "YYYY-MM-DD" days to skip
    gmail_skip_categories: list[str] = field(default_factory=lambda: ["promotions", "social"])

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_config(path: Path | None = None) -> Config:
    path = path or PROJECT_DIR / "config.yaml"
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = Config(**{k: v for k, v in raw.items() if k in Config.__dataclass_fields__})
    cfg.companies = [str(c) for c in (cfg.companies or [])]
    cfg.keywords = [str(k) for k in (cfg.keywords or [])]
    cfg.exclude_senders = [str(s).lower() for s in (cfg.exclude_senders or [])]
    cfg.holidays = [str(h) for h in (cfg.holidays or [])]
    cfg.gmail_skip_categories = [str(c).lower() for c in (cfg.gmail_skip_categories or [])]
    return cfg


def load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover
        return
    load_dotenv(PROJECT_DIR / ".env")


def model_name() -> str:
    return os.environ.get("ANTHROPIC_MODEL", "").strip() or DEFAULT_MODEL


def ai_provider() -> str:
    """'ollama' (free, runs on your computer; the default) or 'anthropic' (paid API)."""
    value = os.environ.get("AI_PROVIDER", "").strip().lower()
    return "anthropic" if value == "anthropic" else "ollama"


DEFAULT_OLLAMA_MODEL = "gemma4"


def ollama_settings() -> dict:
    def flag(name: str, default: bool) -> bool:
        v = os.environ.get(name, "").strip().lower()
        return default if not v else v in ("1", "true", "yes", "on")

    return {
        "model": os.environ.get("OLLAMA_MODEL", "").strip() or DEFAULT_OLLAMA_MODEL,
        "url": os.environ.get("OLLAMA_URL", "").strip() or "http://localhost:11434",
        "num_ctx": int(os.environ.get("OLLAMA_NUM_CTX", "").strip() or 16384),
        "think": flag("OLLAMA_THINK", False),
    }
