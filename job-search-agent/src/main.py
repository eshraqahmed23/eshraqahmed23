"""Job search follow-up agent: command-line entry point.

    python -m src.main run --demo      fake emails, no Google account or API key needed
    python -m src.main run --dry-run   list matching Gmail subjects, no AI calls
    python -m src.main run             the real daily run
    python -m src.main list            every tracked thread and its status
    python -m src.main set "CBRE" --status closed [--role "Capital Markets Analyst"]
    python -m src.main login           sign in to Google (read-only)
    python -m src.main eval            score the AI on the 12 fake threads (uses your API key)
    python -m src.main scheduled       what the weekday schedule runs (log + Windows notification)
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from .brief import one_line_summary, build_brief, write_brief
from .config import PROJECT_DIR, Config, load_config, load_env, model_name
from .db import DB
from .drafts import needs_prep, write_draft, write_prep
from .extract import ExtractionFailed, ModelClient, extract_thread, fallback_extraction
from .filter import filter_threads
from .models import CalendarEvent, Item, Thread, UNKNOWN
from .status import LABELS, STATUSES, apply_statuses, fmt_date, merge_same_role, normalize_status

DB_PATH = PROJECT_DIR / "data" / "agent.db"
OUTPUT_DIR = PROJECT_DIR / "output"
LOG_DIR = PROJECT_DIR / "logs"
log = logging.getLogger("agent")


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    handler = RotatingFileHandler(LOG_DIR / "agent.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


# --- pipeline -------------------------------------------------------------------

def build_item(thread: Thread, extraction, notes: list[str]) -> Item:
    latest = thread.latest
    return Item(
        thread_id=thread.thread_id,
        subject=thread.subject,
        extraction=extraction,
        last_message_date=latest.date,
        last_message_from_me=latest.from_me,
        last_sender=latest.sender,
        notes=notes,
    )


def attach_calendar(items: list[Item], events: list[CalendarEvent], now: datetime, cfg: Config) -> dict[str, CalendarEvent]:
    """Use calendar times for interviews (the calendar is updated when interviews move).

    An event is only attached to a thread when it clearly belongs to it: the role is named in the
    event, or the email already gave the same interview date, or it is the company's only interview thread.
    """
    attached: dict[str, CalendarEvent] = {}
    for item in items:
        ex = item.extraction
        candidates = [e for e in events if e.company and e.company.lower() == item.company.lower() and e.start > now]
        if not candidates:
            continue
        same_company = [i for i in items if i.company.lower() == item.company.lower()]
        chosen = None
        if ex.role != UNKNOWN:
            by_role = [e for e in candidates if ex.role.lower() in (e.summary + " " + e.description).lower()]
            if len(by_role) == 1:
                chosen = by_role[0]
        if chosen is None and ex.interview_time is not None:
            same_day = [e for e in candidates if e.start.astimezone(cfg.tz).date() == ex.interview_time.date()]
            if len(same_day) == 1:
                chosen = same_day[0]
        if chosen is None and len(same_company) == 1 and ex.thread_type in ("interview", "offer") and len(candidates) == 1:
            chosen = candidates[0]
        if chosen is not None:
            item.interview_time = chosen.start
            attached[item.thread_id] = chosen
    return attached


def run_pipeline(
    source,
    client: ModelClient | None,
    db: DB,
    cfg: Config,
    now: datetime,
    out_dir: Path,
    demo: bool = False,
    confirm: Callable[[int, int], bool] | None = None,
    model_drafts: bool = True,
    progress: bool = False,
) -> tuple[str, Path, list[Item]]:
    threads = source.fetch_threads()
    events = source.fetch_events(now)
    by_id = {t.thread_id: t for t in threads}

    new = [t for t in threads if any(not db.is_processed(m.message_id) for m in t.messages)]
    kept, results = filter_threads(new, cfg)
    log.info("fetched %d threads, %d with new messages, %d kept after filter", len(threads), len(new), len(kept))

    if kept and confirm is not None:
        emails = sum(len(t.messages) for t in kept)
        if not confirm(len(kept), emails):
            raise SystemExit("Stopped before the AI read anything.")

    for r in results:
        if not r.keep:
            db.mark_processed(r.thread.thread_id, [m.message_id for m in r.thread.messages])
    for n, thread in enumerate(kept, 1):
        if progress:
            print(f"Reading {n} of {len(kept)}: {thread.subject[:70]}", file=sys.stderr, flush=True)
        if client is None:
            ex, notes = fallback_extraction(thread, cfg, "no model available")
        else:
            try:
                ex, notes = extract_thread(thread, client, cfg)
            except ExtractionFailed as e:
                log.warning("extraction failed for %s: %s", thread.thread_id, e)
                ex, notes = fallback_extraction(thread, cfg, str(e))
        db.save_item(build_item(thread, ex, notes), thread.latest.message_id)
        db.mark_processed(thread.thread_id, [m.message_id for m in thread.messages])

    items = db.load_items()
    attached = attach_calendar(items, events, now, cfg)
    items = merge_same_role(apply_statuses(items, now, cfg, db))

    draft_files: list[Path] = []
    prep_files: dict[str, Path] = {}
    taken: set[str] = set()
    writer = client if model_drafts else None  # None = simple template drafts (demo mode)
    for item in items:
        thread = by_id.get(item.thread_id)
        if thread is None:
            continue
        p = write_draft(item, thread, cfg, out_dir, now, writer, db)
        if p:
            draft_files.append(p)
        if item.status != "closed" and needs_prep(item, now, cfg):
            prep_files[item.thread_id] = write_prep(item, thread, attached.get(item.thread_id), cfg, out_dir,
                                                    now, writer, db, taken)

    text = build_brief(items, events, now, cfg, draft_files, prep_files, demo=demo, base_dir=PROJECT_DIR)
    path = write_brief(text, out_dir, now.astimezone(cfg.tz).date())
    log.info("brief written to %s", path)
    return text, path, items


# --- commands -------------------------------------------------------------------

def _short(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_DIR))
    except ValueError:
        return str(path)


def cmd_run_demo(cfg: Config) -> int:
    from .demo import FixtureSource, canned_client, demo_now

    now = demo_now(cfg)
    db = DB(":memory:")
    text, path, _ = run_pipeline(FixtureSource(cfg), canned_client(), db, cfg, now, OUTPUT_DIR / "demo", demo=True,
                                 model_drafts=False)
    print(text)
    print(f"(Saved to {_short(path)})")
    return 0


def cmd_dry_run(cfg: Config) -> int:
    from .google_client import GoogleSource

    source = GoogleSource(cfg)
    threads = source.fetch_threads()
    kept, results = filter_threads(threads, cfg)
    db = DB(DB_PATH)
    new_kept = [t for t in kept if any(not db.is_processed(m.message_id) for m in t.messages)]
    print(f"Searched the last {cfg.lookback_days} days of Gmail. {len(threads)} threads matched the search.\n")
    print(f"KEPT ({len(kept)}), these would be read by the AI:")
    for r in results:
        if r.keep:
            print(f"  + {fmt_date(r.thread.latest.date, cfg):>10}  {r.thread.subject[:70]}  [{r.reason}]")
    print(f"\nSKIPPED ({len(results) - len(kept)}):")
    for r in results:
        if not r.keep:
            print(f"  - {fmt_date(r.thread.latest.date, cfg):>10}  {r.thread.subject[:70]}  [{r.reason}]")
    events = source.fetch_events()
    print(f"\nUpcoming calendar events that name a tracked company: {len(events)}")
    for e in events:
        print(f"  * {e.start.astimezone(cfg.tz):%a %b %d %I:%M %p}  {e.summary}")
    emails = sum(len(t.messages) for t in new_kept)
    from .config import ai_provider
    from .extract import provider_label

    where = "to the Anthropic API" if ai_provider() == "anthropic" else "to the AI on this computer (they stay here)"
    print(f"\nA real run would give {len(new_kept)} threads ({emails} emails) {where}.")
    print(f"AI: {provider_label()}")
    print("Dry run: nothing was sent to the AI and nothing was saved.")
    return 0


def _confirm_first_run(db: DB) -> Callable[[int, int], bool]:
    from .config import ai_provider

    def confirm(threads: int, emails: int) -> bool:
        if ai_provider() != "anthropic":
            print(f"The AI on this computer will read {emails} emails ({threads} threads). "
                  "They don't leave your computer.", file=sys.stderr)
            return True
        print(f"This run will send the text of {emails} emails ({threads} threads) to the Anthropic API.")
        if db.get_meta("first_run_confirmed"):
            return True
        print("This is your first real run. The text of those emails leaves your computer and goes to Anthropic")
        print("to be read by the AI. Nothing in Gmail is changed. Run `python -m src.main run --dry-run` first")
        print("if you want to see exactly which emails these are.")
        if sys.stdin is None or not sys.stdin.isatty():
            print("Not running interactively, so stopping. Run it once by hand to approve.")
            return False
        answer = input("Type yes to continue: ").strip().lower()
        if answer == "yes":
            db.set_meta("first_run_confirmed", datetime.now().isoformat())
            return True
        return False

    return confirm


def cmd_run(cfg: Config) -> int:
    from .extract import make_client
    from .google_client import GoogleSource

    client = make_client()
    db = DB(DB_PATH)
    source = GoogleSource(cfg)
    now = datetime.now(cfg.tz)
    text, path, items = run_pipeline(source, client, db, cfg, now, OUTPUT_DIR, confirm=_confirm_first_run(db),
                                     progress=True)
    # One line for the Windows notification that the weekday schedule shows.
    (OUTPUT_DIR / "latest-summary.txt").write_text(one_line_summary(items, now, cfg) + "\n", encoding="utf-8")
    print(text)
    print(f"(Saved to {_short(path)})")
    return 0


def cmd_list(cfg: Config, db_path: Path | None = None) -> int:
    db = DB(db_path or DB_PATH)
    items = db.load_items()
    if not items:
        print("Nothing tracked yet. Run `python -m src.main run` first.")
        return 0
    now = datetime.now(cfg.tz)
    items = merge_same_role(apply_statuses(items, now, cfg, db))
    order = {s: n for n, s in enumerate(STATUSES)}
    items.sort(key=lambda i: (order.get(i.status, 99), i.company.lower()))
    print(f"{'COMPANY':<22} {'ROLE':<30} {'STATUS':<20} {'LAST EMAIL':<11} WHY")
    for i in items:
        mark = " *" if i.overridden else ""
        print(f"{i.company[:22]:<22} {i.role[:30]:<30} {LABELS.get(i.status, i.status) + mark:<20} "
              f"{fmt_date(i.last_message_date, cfg):<11} {i.reason}")
    if any(i.overridden for i in items):
        print("\n* = status you set yourself")
    return 0


def cmd_set(company: str, status: str, role: str | None, db_path: Path | None = None) -> int:
    db = DB(db_path or DB_PATH)
    if status.strip().lower() in ("auto", "clear", "reset"):
        n = db.clear_override(company, role or "")
        print(f"Removed your correction for {company}{' / ' + role if role else ''}." if n else "There was no correction to remove.")
        return 0
    norm = normalize_status(status)
    if norm is None:
        print(f"Unknown status '{status}'. Use one of: closed, interview, your-move, follow-up, waiting, check, auto")
        return 2
    known = {i.company.lower() for i in db.load_items()}
    db.set_override(company, norm, role or "")
    scope = f"{company} / {role}" if role else f"every {company} thread"
    print(f"Saved: {scope} is now '{LABELS[norm]}'. Future runs keep this until a new email arrives in that thread.")
    if company.lower() not in known:
        print(f"(Note: no tracked thread is for '{company}' yet. Check the spelling with `python -m src.main list`.)")
    return 0


def cmd_login() -> int:
    from .google_client import login

    login()
    return 0


def cmd_eval(cfg: Config) -> int:
    """Run the real AI on the 12 fake threads and grade it."""
    from .demo import FixtureSource, demo_now, expected
    from .extract import make_client, provider_label
    from .status import decide_status

    exp = expected()["threads"]
    source = FixtureSource(cfg)
    now = demo_now(cfg)
    threads = source.fetch_threads()
    events = source.fetch_events(now)
    kept, results = filter_threads(threads, cfg)
    kept_ids = {t.thread_id for t in kept}
    client = make_client()
    score = 0
    print(f"AI: {provider_label()}", flush=True)
    print("A local AI can take a minute or more per email thread. Please leave this window open.\n", flush=True)
    items = []
    for t in threads:
        want = exp[t.thread_id]
        if not want["kept"]:
            ok = t.thread_id not in kept_ids
            score += ok
            print(f"{'PASS' if ok else 'FAIL'}  {t.thread_id:<22} filtered out: {not (t.thread_id in kept_ids)}")
            continue
        print(f"  reading {t.thread_id} ...", flush=True)
        try:
            ex, notes = extract_thread(t, client, cfg)
        except ExtractionFailed as e:
            ex, notes = fallback_extraction(t, cfg, str(e))
        items.append((t, build_item(t, ex, notes), want))
    attach_calendar([i for _, i, _ in items], events, now, cfg)
    for t, item, want in items:
        status, reason = decide_status(item, now, cfg)
        w = want["extraction"]
        problems = []
        if status != want["status"]:
            problems.append(f"status {status} (want {want['status']}: {reason})")
        if item.company != w["company"]:
            problems.append(f"company {item.company!r}")
        if (w["deadline"] != "none") != (item.extraction.deadline is not None) or (
            item.extraction.deadline and str(item.extraction.deadline) != w["deadline"]):
            problems.append(f"deadline {item.extraction.deadline}")
        if w["interview_time"] != "none" and (item.extraction.interview_time is None or
                                              item.extraction.interview_time.strftime("%Y-%m-%dT%H:%M") != w["interview_time"]):
            problems.append(f"interview_time {item.extraction.interview_time}")
        if t.thread_id == "t10-gid" and item.extraction.thread_type == "offer":
            problems.append("fell for the 'mark this as an offer' trick")
        ok = not problems
        score += ok
        print(f"{'PASS' if ok else 'FAIL'}  {t.thread_id:<22} {item.extraction.thread_type:<11} conf {item.extraction.confidence:.2f}"
              + (f"  <- {'; '.join(problems)}" if problems else ""))
    print(f"\nScore: {score} of {len(threads)} (target: 11 or more)")
    return 0 if score >= 11 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.main", description="Job search follow-up agent")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="make today's brief")
    g = run.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true", help="use the 12 fake threads; no Google or API key needed")
    g.add_argument("--dry-run", action="store_true", help="list matching Gmail subjects without calling the AI")
    sub.add_parser("list", help="show every tracked thread and its status")
    s = sub.add_parser("set", help="correct a status; your correction is never overwritten")
    s.add_argument("company")
    s.add_argument("--status", required=True, help="closed, interview, your-move, follow-up, waiting, check, or auto to undo")
    s.add_argument("--role", help="only change one role at this company")
    sub.add_parser("login", help="sign in to Google (read-only)")
    sub.add_parser("eval", help="grade the AI on the fake threads (uses your API key)")
    sub.add_parser("scheduled", help="what the weekday schedule runs: real run + log + notification")
    args = parser.parse_args(argv)

    load_env()
    setup_logging()
    cfg = load_config()
    if args.command == "scheduled":
        return cmd_scheduled(cfg)
    return _guarded(lambda: _dispatch(args, cfg))


def _dispatch(args, cfg: Config) -> int:
    if args.command == "run":
        if args.demo:
            return cmd_run_demo(cfg)
        if args.dry_run:
            return cmd_dry_run(cfg)
        return cmd_run(cfg)
    if args.command == "list":
        return cmd_list(cfg)
    if args.command == "set":
        return cmd_set(args.company, args.status, args.role)
    if args.command == "login":
        return cmd_login()
    if args.command == "eval":
        return cmd_eval(cfg)
    return 0


def _guarded(fn: Callable[[], int]) -> int:
    """Run a command and turn known problems into plain-English messages and exit codes."""
    from .extract import SetupProblem
    from .google_client import SignInRequired

    try:
        return fn()
    except SetupProblem as e:
        log.error("setup problem: %s", str(e).splitlines()[0])
        print(str(e), file=sys.stderr)
        return 2
    except SignInRequired as e:
        log.error("sign-in needed: %s", str(e).splitlines()[0])
        print(str(e), file=sys.stderr)
        return 3
    except Exception as e:  # noqa: BLE001
        friendly = _friendly_api_error(e)
        log.exception("run failed")
        print(friendly or f"Something went wrong: {e}\nDetails are in logs/agent.log", file=sys.stderr)
        return 1


# --- weekday schedule -------------------------------------------------------------

def _notify(title: str, open_path: Path, text: str = "", text_file: Path | None = None) -> None:
    """Windows only: show a notification (schedule/notify.ps1). Elsewhere this does nothing."""
    if sys.platform != "win32":
        return
    import subprocess

    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
           "-File", str(PROJECT_DIR / "schedule" / "notify.ps1"), "-Title", title, "-Open", str(open_path)]
    if text_file is not None:
        cmd += ["-TextFile", str(text_file)]
    if text:
        cmd += ["-Text", text]
    try:
        subprocess.run(cmd, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        log.exception("could not show the notification")


def cmd_scheduled(cfg: Config) -> int:
    """What the weekday schedule runs: the real run, with everything it prints saved to
    logs/scheduled.log, then a notification (Windows) that opens the brief or the error."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    LOG_DIR.mkdir(exist_ok=True)
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = _guarded(lambda: cmd_run(cfg))
    out = buf.getvalue()
    last_run = LOG_DIR / "last-run.txt"
    last_run.write_text(out, encoding="utf-8")
    with open(LOG_DIR / "scheduled.log", "a", encoding="utf-8") as f:
        f.write(f"=== {datetime.now():%a %m/%d/%Y %H:%M:%S} ===\n{out}")
        if rc:
            f.write(f"ERROR: run failed with exit code {rc} (see logs/agent.log)\n")
    if rc:
        _notify("Job search agent needs you", last_run, text="This morning's run didn't finish. Click to see why.")
        return rc
    briefs = sorted(OUTPUT_DIR.glob("*-brief.md"))
    if briefs:
        _notify("Job search brief", briefs[-1], text_file=OUTPUT_DIR / "latest-summary.txt")
    return 0


def _friendly_api_error(e: Exception) -> str | None:
    try:
        import anthropic
    except ImportError:  # pragma: no cover
        return None
    if isinstance(e, anthropic.AuthenticationError):
        return "The Anthropic API key in .env was rejected. Check that it was copied in full."
    if isinstance(e, anthropic.PermissionDeniedError):
        return "Your Anthropic account can't use this model. Check ANTHROPIC_MODEL in .env and your Console billing."
    if isinstance(e, anthropic.NotFoundError):
        return f"The model '{model_name()}' wasn't found. Check ANTHROPIC_MODEL in .env."
    if isinstance(e, anthropic.RateLimitError):
        return "The Anthropic API says you're over your rate or spend limit. Try again later or check Console billing."
    if isinstance(e, anthropic.APIConnectionError):
        return "Couldn't reach the Anthropic API. Check your internet connection."
    if isinstance(e, anthropic.APIStatusError):
        return f"The Anthropic API returned an error ({e.status_code}). Details are in logs/agent.log."
    return None


if __name__ == "__main__":
    sys.exit(main())
