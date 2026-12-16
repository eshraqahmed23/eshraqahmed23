"""Builds the one-screen daily brief, most urgent first."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from .config import Config
from .models import CalendarEvent, Item
from .status import CHECK, CLOSED, FOLLOW_UP, INTERVIEW, WAITING, YOUR_MOVE, fmt_date, fmt_dt

MAX_DO_TODAY = 5
NOTHING_TO_DO = "Nothing to do today: no open items need you."


def _local_date(dt: datetime | date, cfg: Config) -> date:
    if isinstance(dt, datetime):
        return (dt.astimezone(cfg.tz) if dt.tzinfo else dt).date()
    return dt


def _interview(item: Item, cfg: Config) -> datetime | None:
    when = item.interview_time or item.extraction.interview_time
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=cfg.tz)
    return when


def do_today_order(items: list[Item], today: date) -> list[Item]:
    """Your-move items first (deadlines due soonest, then questions oldest first), then follow-ups (longest wait first)."""
    def key(i: Item):
        if i.status == YOUR_MOVE:
            dl = i.extraction.deadline
            urgency = (dl - today).days if dl and not i.extraction.has_question else 1
            if dl and i.extraction.has_question:
                urgency = min(1, (dl - today).days)
            return (0, urgency, i.last_message_date)
        return (1, -(i.business_days_waiting or 0), i.last_message_date)

    return sorted([i for i in items if i.status in (YOUR_MOVE, FOLLOW_UP)], key=key)


def one_line_summary(items: list[Item], now: datetime, cfg: Config) -> str:
    """A short line for the desktop notification, e.g. "2 to do today: follow up with CBRE, reply to JLL. 3 waiting." """
    today = now.astimezone(cfg.tz).date()
    todo = do_today_order([i for i in items if i.status != CLOSED], today)
    parts = []
    if todo:
        verbs = [("reply to " if i.status == YOUR_MOVE else "follow up with ") + i.company for i in todo[:3]]
        more = f" and {len(todo) - 3} more" if len(todo) > 3 else ""
        parts.append(f"{len(todo)} to do today: {', '.join(verbs)}{more}.")
    else:
        parts.append("Nothing to do today.")
    soon = []
    for i in items:
        when = _interview(i, cfg)
        if i.status == INTERVIEW and when and _local_date(when, cfg) <= today + timedelta(days=2):
            soon.append((when, i))
    for when, i in sorted(soon, key=lambda x: x[0]):
        parts.append(f"Interview: {i.company} {fmt_dt(when, cfg)}.")
    waiting = sum(1 for i in items if i.status == WAITING)
    if waiting:
        parts.append(f"{waiting} waiting on replies.")
    checks = sum(1 for i in items if i.status == CHECK)
    if checks:
        parts.append(f"{checks} to check.")
    return " ".join(parts)


def build_brief(
    items: list[Item],
    events: list[CalendarEvent],
    now: datetime,
    cfg: Config,
    draft_files: list[Path] | None = None,
    prep_files: dict[str, Path] | None = None,
    demo: bool = False,
    base_dir: Path | None = None,
) -> str:
    today = now.astimezone(cfg.tz).date()
    draft_files = draft_files or []
    prep_files = prep_files or {}

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(base_dir)) if base_dir else str(p)
        except ValueError:
            return str(p)

    do_today = do_today_order(items, today)
    waiting = sorted([i for i in items if i.status == WAITING], key=lambda i: -(i.business_days_waiting or 0))
    check = [i for i in items if i.status == CHECK]
    closed = [i for i in items if i.status == CLOSED]

    # Coming up: interviews and deadlines in the next N days, from emails and the calendar.
    horizon = today + timedelta(days=cfg.calendar_days_ahead)
    upcoming: list[tuple[datetime, str]] = []
    covered: set[tuple[str, date]] = set()
    for i in items:
        if i.status == CLOSED:
            continue
        when = _interview(i, cfg)
        if when and now < when and _local_date(when, cfg) <= horizon:
            prep = prep_files.get(i.thread_id)
            extra = f" · prep notes: `{rel(prep)}`" if prep else ""
            upcoming.append((when, f"**{fmt_dt(when, cfg)}** · {i.label} interview{extra}"))
            covered.add((i.company.lower(), _local_date(when, cfg)))
        dl = i.extraction.deadline
        if dl and today <= dl <= horizon:
            what = i.extraction.question_for_me if i.extraction.has_question else "deadline"
            upcoming.append((datetime.combine(dl, datetime.max.time(), tzinfo=cfg.tz),
                             f"**{fmt_date(dl, cfg)}** · {i.label}: {what}"))
    for ev in events:
        if ev.company and (ev.company.lower(), _local_date(ev.start, cfg)) not in covered and now < ev.start:
            upcoming.append((ev.start, f"**{fmt_dt(ev.start, cfg)}** · {ev.summary} (from your calendar)"))
    upcoming.sort(key=lambda x: x[0])

    if not (do_today or upcoming or waiting or check):
        return NOTHING_TO_DO + "\n"

    title = f"# Job search brief: {today:%A %B} {today.day}, {today.year}"
    lines = [title]
    if demo:
        lines.append("_Demo run on fake emails. Nothing was read from your Gmail._")
    lines.append("")

    lines.append("## 1. Do today")
    if not do_today:
        lines.append("Nothing needs a reply or follow-up today.")
    for n, i in enumerate(do_today[:MAX_DO_TODAY], 1):
        who = "your email" if i.last_message_from_me else "their email"
        if i.status == FOLLOW_UP:
            action = "Follow up"
        elif i.extraction.deadline is not None:
            action = "Do"
        else:
            action = "Reply"
        lines.append(f"{n}. **{action}: {i.label}** · {i.reason} · {who} {fmt_date(i.last_message_date, cfg)}")
    if len(do_today) > MAX_DO_TODAY:
        lines.append(f"   _+{len(do_today) - MAX_DO_TODAY} more: run `python -m src.main list`_")
    lines.append("")

    lines.append(f"## 2. Coming up (next {cfg.calendar_days_ahead} days)")
    lines += [f"- {text}" for _, text in upcoming] or ["- Nothing scheduled."]
    lines.append("")

    lines.append("## 3. Waiting on them")
    for i in waiting:
        days = i.business_days_waiting or 0
        note = " (an email in this thread had text aimed at AI tools; it was ignored)" if any(
            "instruct an AI" in n for n in i.notes) else ""
        lines.append(f"- {i.label}: {days} business day{'s' if days != 1 else ''}{note}")
    if not waiting:
        lines.append("- No one.")
    lines.append("")

    lines.append("## 4. Please check")
    for i in check:
        notes = "; ".join(n for n in i.notes if "instruct an AI" not in n)
        detail = f" ({notes})" if notes else ""
        lines.append(f"- {i.label}: {i.reason}{detail}. Last email {fmt_date(i.last_message_date, cfg)}. "
                     f"_\"{i.extraction.summary}\"_")
    if not check:
        lines.append("- Nothing uncertain.")
    lines.append("")

    lines.append("## 5. Suggested drafts")
    files = list(draft_files) + [p for p in prep_files.values()]
    lines += [f"- `{rel(p)}`" for p in files] or ["- None today."]

    if closed:
        lines.append("")
        lines.append("_Closed: " + ", ".join(i.label for i in closed) + "_")
    return "\n".join(lines) + "\n"


def write_brief(text: str, out_dir: Path, today: date) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{today:%Y-%m-%d}-brief.md"
    path.write_text(text, encoding="utf-8")
    return path


def status_counts(items: list[Item]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        out[i.status] = out.get(i.status, 0) + 1
    return out


__all__ = ["build_brief", "write_brief", "do_today_order", "NOTHING_TO_DO", "INTERVIEW"]
