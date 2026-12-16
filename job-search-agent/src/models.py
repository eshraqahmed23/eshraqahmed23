"""Shared data shapes used across the agent.

Emails and calendar events come from Google (or from the fake fixtures).
The model's answer is checked against the Extraction schema with pydantic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

UNKNOWN = "unknown"
NONE = "none"

ThreadType = Literal["application", "interview", "networking", "offer", "rejection", "other"]
THREAD_TYPES: tuple[str, ...] = ("application", "interview", "networking", "offer", "rejection", "other")


@dataclass
class Message:
    """One email. Sender, ID and date always come from Gmail, never from the model."""

    message_id: str
    sender: str  # full From header, e.g. "Priya Shah <priya@cbre.com>"
    sender_email: str
    date: datetime  # timezone-aware
    body: str
    to: str = ""
    from_me: bool = False
    bulk: bool = False  # has List-Unsubscribe or Precedence: bulk/list


@dataclass
class Thread:
    thread_id: str
    subject: str
    messages: list[Message] = field(default_factory=list)

    @property
    def latest(self) -> Message:
        return max(self.messages, key=lambda m: m.date)

    def text(self) -> str:
        """All visible text of the thread, used to check the model's quotes."""
        parts = [self.subject]
        for m in self.messages:
            parts.append(m.sender)
            if m.to:
                parts.append(m.to)
            parts.append(m.body)
        return "\n".join(parts)


@dataclass
class CalendarEvent:
    event_id: str
    summary: str
    start: datetime
    end: datetime | None = None
    description: str = ""
    location: str = ""
    meeting_link: str = ""
    attendees: list[str] = field(default_factory=list)  # display names or emails
    company: str | None = None  # filled in by matching against config companies


class Extraction(BaseModel):
    """What the model is allowed to return for one thread. Anything else is rejected."""

    model_config = ConfigDict(extra="forbid")

    company: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=1, max_length=160)
    contact_name: str = Field(min_length=1, max_length=120)
    thread_type: ThreadType
    question_for_me: str = Field(min_length=1, max_length=400)
    deadline: date | None
    interview_time: datetime | None
    summary: str = Field(min_length=1, max_length=400)
    evidence: str = Field(min_length=1, max_length=400)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("role", "contact_name", "company", mode="before")
    @classmethod
    def _blank_is_unknown(cls, v):
        if v is None or (isinstance(v, str) and v.strip().lower() in {"", "n/a", "null", "none", "unknown"}):
            return UNKNOWN
        return v.strip() if isinstance(v, str) else v

    @field_validator("question_for_me", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        if v is None or (isinstance(v, str) and v.strip().lower() in {"", "n/a", "null", "none", "unknown"}):
            return NONE
        return v.strip() if isinstance(v, str) else v

    @field_validator("deadline", "interview_time", mode="before")
    @classmethod
    def _none_strings(cls, v):
        if v is None or (isinstance(v, str) and v.strip().lower() in {"", "none", "null", "unknown", "n/a"}):
            return None
        if isinstance(v, str):
            return v.strip().replace(" ", "T", 1) if len(v.strip()) > 10 else v.strip()
        return v

    @field_validator("summary", "evidence", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @property
    def has_question(self) -> bool:
        return self.question_for_me != NONE


@dataclass
class Item:
    """One tracked thread (one role at one company) with everything the brief needs."""

    thread_id: str
    subject: str
    extraction: Extraction
    last_message_date: datetime
    last_message_from_me: bool
    last_sender: str
    interview_time: datetime | None = None  # after merging with the calendar
    notes: list[str] = field(default_factory=list)
    status: str = ""
    reason: str = ""
    business_days_waiting: int | None = None
    overridden: bool = False  # True when a correction you made decided the status
    merged_thread_ids: list[str] = field(default_factory=list)  # other chains about the same job

    @property
    def company(self) -> str:
        return self.extraction.company

    @property
    def role(self) -> str:
        return self.extraction.role

    @property
    def label(self) -> str:
        return self.company if self.role == UNKNOWN else f"{self.company} ({self.role})"
