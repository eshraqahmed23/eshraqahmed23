"""Status rules. Plain Python: the model never decides a status or does date math."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .config import Config
from .models import UNKNOWN, Item

CLOSED = "closed"
INTERVIEW = "interview_scheduled"
YOUR_MOVE = "your_move"
FOLLOW_UP = "follow_up"
WAITING = "waiting"
CHECK = "check"

STATUSES = (CLOSED, INTERVIEW, YOUR_MOVE, FOLLOW_UP, WAITING, CHECK)
LABELS = {
    CLOSED: "Closed",
    INTERVIEW: "Interview scheduled",
    YOUR_MOVE: "Your move",
    FOLLOW_UP: "Follow up",
    WAITING: "Waiting on them",
    CHECK: "Please check",
}
# Friendly spellings accepted by `set ... --status`
ALIASES = {
    "closed": CLOSED,
    "interview": INTERVIEW,
    "interview_scheduled": INTERVIEW,
    "interview-scheduled": INTERVIEW,
    "your_move": YOUR_MOVE,
    "your-move": YOUR_MOVE,
    "yourmove": YOUR_MOVE,
    "follow_up": FOLLOW_UP,
    "follow-up": FOLLOW_UP,
    "followup": FOLLOW_UP,
    "waiting": WAITING,
    "waiting_on_them": WAITING,
    "waiting-on-them": WAITING,
    "check": CHECK,
    "please_check": CHECK,
    "please-check": CHECK,
}

CONFIDENCE_THRESHOLD = 0.7


def normalize_status(text: str) -> str | None:
    return ALIASES.get(text.strip().lower().replace(" ", "_"))


# --- business-day math ----------------------------------------------------

def is_business_day(d: date, holidays: set[date] | None = None) -> bool:
    return d.weekday() < 5 and d not in (holidays or set())


def business_days_between(start: date, end: date, holidays: set[date] | None = None) -> int:
    """Business days after `start`, up to and including `end`.

    Sent on Monday, today is Tuesday -> 1. Sent Friday, today Monday -> 1.
    Returns 0 if `end` is not after `start`.
    """
    if end <= start:
        return 0
    count = 0
    d = start + timedelta(days=1)
    while d <= end:
        if is_business_day(d, holidays):
            count += 1
        d += timedelta(days=1)
    return count


def wait_category(thread_type: str) -> str:
    if thread_type in ("interview", "offer"):
        return "interview"
    if thread_type == "networking":
        return "networking"
    return "application"


# --- the rules ------------------------------------------------------------

def decide_status(item: Item, now: datetime, cfg: Config, override: str | None = None) -> tuple[str, str]:
    """Return (status, reason). Rules are applied in the order given in the brief."""
    ex = item.extraction
    tz = cfg.tz
    today = now.astimezone(tz).date()
    holidays = {date.fromisoformat(h) for h in cfg.holidays}

    if override in (WAITING, FOLLOW_UP):
        # You said the ball is in their court: keep counting so the follow-up nudge still comes.
        sent = item.last_message_date.astimezone(tz).date()
        waited = business_days_between(sent, today, holidays)
        item.business_days_waiting = waited
        limit = cfg.follow_up_after_business_days.get(wait_category(ex.thread_type), 10)
        if override == FOLLOW_UP:
            return FOLLOW_UP, f"you set this status; no news in {waited} business days"
        if waited >= limit:
            return FOLLOW_UP, f"you set this to waiting; no news in {waited} business days (you wait {limit})"
        return WAITING, f"you set this to waiting; {waited} of {limit} business days"
    if override:
        return override, "you set this status"

    if ex.confidence < CONFIDENCE_THRESHOLD:
        return CHECK, f"the model was unsure (confidence {ex.confidence:.2f})"

    # 1. Closed
    if ex.thread_type == "rejection":
        return CLOSED, "they declined"

    # 2. Interview scheduled
    interview = item.interview_time or ex.interview_time
    if interview is not None:
        if interview.tzinfo is None:
            interview = interview.replace(tzinfo=tz)
        if interview > now:
            return INTERVIEW, f"interview {fmt_dt(interview, cfg)}"

    # 3. Your move
    if not item.last_message_from_me and ex.has_question:
        due = ""
        if ex.deadline is not None and ex.deadline >= today:
            due = f" (due {ex.deadline:%a %b} {ex.deadline.day})"
        return YOUR_MOVE, f"they asked: {ex.question_for_me.rstrip('.')}{due}"
    if ex.deadline is not None and today <= ex.deadline <= today + timedelta(days=cfg.calendar_days_ahead):
        days = (ex.deadline - today).days
        when = "today" if days == 0 else ("tomorrow" if days == 1 else f"in {days} days")
        return YOUR_MOVE, f"deadline {ex.deadline:%a %b} {ex.deadline.day} ({when})"

    # 4 and 5. I sent the latest message
    if item.last_message_from_me:
        sent = item.last_message_date.astimezone(tz).date()
        waited = business_days_between(sent, today, holidays)
        item.business_days_waiting = waited
        limit = cfg.follow_up_after_business_days.get(wait_category(ex.thread_type), 10)
        if waited >= limit:
            return FOLLOW_UP, f"no reply in {waited} business days (you wait {limit})"
        return WAITING, f"{waited} of {limit} business days"

    # 6. Nothing above fits
    return CHECK, "their last message didn't ask anything and no next step is clear"


def apply_statuses(items: list[Item], now: datetime, cfg: Config, db=None) -> list[Item]:
    for item in items:
        override = None
        info = db.get_override_info(item.company, item.role) if db is not None else None
        if info is not None:
            status, set_at = info
            if item.last_message_date > set_at:
                # A new email arrived after your correction, so work the status out again.
                note = "a new email came after you set this status, so it was worked out again"
                if note not in item.notes:
                    item.notes.append(note)
            else:
                override = status
        item.overridden = override is not None
        item.status, item.reason = decide_status(item, now, cfg, override)
    return items


_ROLE_FILLER = {"position", "role", "job", "opening", "the", "a", "an"}


def role_key(role: str) -> str:
    """'Debt Analyst Position' and 'Debt analyst' are the same job."""
    words = re.findall(r"[a-z0-9]+", role.lower())
    return " ".join(w for w in words if w not in _ROLE_FILLER)


def merge_same_role(items: list[Item]) -> list[Item]:
    """Show one line per job when several email chains are about the same role at the same company.

    The line kept is, in order: one with a booked interview, one where they asked you something,
    otherwise the chain with the newest email (so waiting days count from your latest message).
    Run this after apply_statuses.
    """
    groups: dict[tuple[str, str], list[Item]] = {}
    out: list[Item] = []
    for item in items:
        key = role_key(item.role) if item.role != UNKNOWN else ""
        if not key:
            out.append(item)
            continue
        groups.setdefault((item.company.lower(), key), []).append(item)
    for group in groups.values():
        if len(group) == 1:
            out.append(group[0])
            continue
        rank = {INTERVIEW: 0, YOUR_MOVE: 1}
        keep = sorted(group, key=lambda i: (rank.get(i.status, 2), -i.last_message_date.timestamp()))[0]
        others = len(group) - 1
        keep.notes.append(f"also covers {others} other email chain{'s' if others > 1 else ''} about this role")
        keep.merged_thread_ids = [i.thread_id for i in group if i is not keep]
        out.append(keep)
    order = {id(i): n for n, i in enumerate(items)}
    return sorted(out, key=lambda i: order[id(i)])


def fmt_dt(dt: datetime, cfg: Config) -> str:
    local = dt.astimezone(cfg.tz) if dt.tzinfo else dt
    hour = local.strftime("%I:%M %p").lstrip("0")
    return f"{local:%a %b} {local.day}, {hour}"


def fmt_date(dt: datetime | date, cfg: Config) -> str:
    if isinstance(dt, datetime):
        dt = dt.astimezone(cfg.tz).date() if dt.tzinfo else dt.date()
    return f"{dt:%a %b} {dt.day}"
