import os
from datetime import date, datetime, time

import pytest

from src.config import load_config
from src.models import Extraction, Item


@pytest.fixture(autouse=True)
def _no_real_keys(monkeypatch, request):
    """Tests never touch a real Google account or the real API (except the opt-in live test)."""
    if "live" not in request.keywords:
        for name in ("ANTHROPIC_API_KEY", "AI_PROVIDER", "OLLAMA_MODEL", "OLLAMA_URL", "OLLAMA_NUM_CTX", "OLLAMA_THINK"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def now(cfg):
    # Tuesday 15 Dec 2026, 7am New York time: the "today" of the fake data.
    return datetime.combine(date(2026, 12, 15), time(7, 0), tzinfo=cfg.tz)


def make_item(cfg, *, thread_type="application", from_me=True, sent="2026-12-10T09:00", question="none",
              deadline="none", interview_time="none", confidence=0.9, company="CBRE", role="Analyst",
              interview_override=None) -> Item:
    ex = Extraction(
        company=company, role=role, contact_name="unknown", thread_type=thread_type, question_for_me=question,
        deadline=deadline, interview_time=interview_time, summary="s", evidence="e", confidence=confidence,
    )
    return Item(
        thread_id=f"{company}-{role}-{thread_type}",
        subject="subj",
        extraction=ex,
        last_message_date=datetime.fromisoformat(sent).replace(tzinfo=cfg.tz),
        last_message_from_me=from_me,
        last_sender="me" if from_me else "them",
        interview_time=interview_override,
    )


@pytest.fixture
def item_factory(cfg):
    return lambda **kw: make_item(cfg, **kw)


def pytest_configure(config):
    config.addinivalue_line("markers", "live: calls the real Anthropic API (needs ANTHROPIC_API_KEY)")
    os.environ.setdefault("PYTHONHASHSEED", "0")
