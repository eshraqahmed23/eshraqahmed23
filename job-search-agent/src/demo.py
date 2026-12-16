"""Fake Gmail and Calendar built from tests/fixtures, for `run --demo` and the tests."""

from __future__ import annotations

import json
from datetime import datetime, time
from email.utils import parseaddr
from pathlib import Path

from .config import PROJECT_DIR, Config
from .extract import CannedClient
from .google_client import match_events
from .models import CalendarEvent, Message, Thread

FIXTURES = PROJECT_DIR / "tests" / "fixtures"


def demo_now(cfg: Config) -> datetime:
    expected = json.loads((FIXTURES / "expected.json").read_text())
    today = datetime.fromisoformat(expected["today"]).date()
    return datetime.combine(today, time(7, 0), tzinfo=cfg.tz)


class FixtureSource:
    def __init__(self, cfg: Config, folder: Path = FIXTURES):
        self.cfg = cfg
        self.folder = folder
        self.data = json.loads((folder / "threads.json").read_text())

    def my_addresses(self) -> set[str]:
        return {a.lower() for a in self.data["my_addresses"]}

    def fetch_threads(self) -> list[Thread]:
        me = self.my_addresses()
        threads = []
        for t in self.data["threads"]:
            msgs = []
            for m in t["messages"]:
                email = parseaddr(m["sender"])[1].lower()
                msgs.append(
                    Message(
                        message_id=m["message_id"],
                        sender=m["sender"],
                        sender_email=email,
                        date=datetime.fromisoformat(m["date"]),
                        body=m["body"],
                        to=m.get("to", ""),
                        from_me=email in me,
                        bulk=m.get("bulk", False),
                    )
                )
            threads.append(Thread(thread_id=t["thread_id"], subject=t["subject"], messages=msgs))
        return threads

    def fetch_events(self, now: datetime | None = None) -> list[CalendarEvent]:
        raw = json.loads((self.folder / "calendar.json").read_text())
        events = [
            CalendarEvent(
                event_id=e["event_id"],
                summary=e["summary"],
                start=datetime.fromisoformat(e["start"]),
                end=datetime.fromisoformat(e["end"]) if e.get("end") else None,
                description=e.get("description", ""),
                location=e.get("location", ""),
                meeting_link=e.get("meeting_link", ""),
                attendees=e.get("attendees", []),
            )
            for e in raw["events"]
        ]
        return match_events(events, self.cfg)


def expected() -> dict:
    return json.loads((FIXTURES / "expected.json").read_text())


def canned_client(folder: Path = FIXTURES) -> CannedClient:
    """A stand-in for the model that returns the expected answers from expected.json."""
    threads = {t["thread_id"]: t for t in json.loads((folder / "threads.json").read_text())["threads"]}
    answers = {}
    for tid, exp in expected()["threads"].items():
        if exp.get("extraction"):
            answers[threads[tid]["subject"]] = exp["extraction"]
    return CannedClient(answers)
