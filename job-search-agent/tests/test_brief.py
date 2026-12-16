"""Stage 3: the daily brief built from the fake data."""

from src.brief import MAX_DO_TODAY, NOTHING_TO_DO, build_brief
from src.db import DB
from src.demo import FixtureSource, canned_client, expected
from src.main import run_pipeline


def _demo(cfg, now, tmp_path, db=None):
    db = db or DB(":memory:")
    text, path, items = run_pipeline(FixtureSource(cfg), canned_client(), db, cfg, now, tmp_path, demo=True,
                                     model_drafts=False)
    return text, path, items, db


def test_every_fake_thread_gets_the_expected_status(cfg, now, tmp_path):
    _, _, items, _ = _demo(cfg, now, tmp_path)
    got = {i.thread_id: i.status for i in items}
    want = {tid: e["status"] for tid, e in expected()["threads"].items() if e["kept"]}
    assert got == want


def test_brief_sections_in_order_and_file_written(cfg, now, tmp_path):
    text, path, _, _ = _demo(cfg, now, tmp_path)
    assert path.name == "2026-12-15-brief.md" and path.read_text() == text
    heads = ["## 1. Do today", "## 2. Coming up", "## 3. Waiting on them", "## 4. Please check", "## 5. Suggested drafts"]
    positions = [text.index(h) for h in heads]
    assert positions == sorted(positions)


def test_do_today_order_most_urgent_first(cfg, now, tmp_path):
    text, *_ = _demo(cfg, now, tmp_path)
    section = text.split("## 1. Do today")[1].split("## 2.")[0]
    order = ["Kroll", "NextEra", "CBRE (Capital Markets Analyst)", "Hunter Advisors"]
    assert [section.index(c) for c in order] == sorted(section.index(c) for c in order)
    assert "their email Thu Dec 10" in section and "your email Tue Dec 1" in section  # reason + email date


def test_coming_up_uses_new_time_for_rescheduled_interview(cfg, now, tmp_path):
    text, *_ = _demo(cfg, now, tmp_path)
    section = text.split("## 2. Coming up")[1].split("## 3.")[0]
    assert "Fri Dec 18, 2:00 PM** · Merit Hill Capital" in section
    assert "Dec 11" not in section
    assert "Thu Dec 17, 10:00 AM** · CBRE (Financial Analyst)" in section
    assert "Dentist" not in section
    assert section.index("CBRE") < section.index("Merit Hill")


def test_waiting_and_check_sections(cfg, now, tmp_path):
    text, *_ = _demo(cfg, now, tmp_path)
    waiting = text.split("## 3. Waiting on them")[1].split("## 4.")[0]
    assert "JLL: 4 business days" in waiting and "GID (Acquisitions Analyst): 3 business days" in waiting
    check = text.split("## 4. Please check")[1].split("## 5.")[0]
    assert "Grandbridge" in check and "CBRE" not in check


def test_newsletter_and_personal_mail_never_reach_model(cfg, now, tmp_path):
    client = canned_client()
    run_pipeline(FixtureSource(cfg), client, DB(":memory:"), cfg, now, tmp_path, model_drafts=False)
    sent = "\n".join(c["user"] for c in client.calls)
    assert "CRE Jobs Weekly" not in sent and "Dinner Friday" not in sent
    assert len(client.calls) == 10


def test_second_run_skips_processed_messages(cfg, now, tmp_path):
    db = DB(":memory:")
    client = canned_client()
    run_pipeline(FixtureSource(cfg), client, db, cfg, now, tmp_path, model_drafts=False)
    first = len(client.calls)
    text, _, items = run_pipeline(FixtureSource(cfg), client, db, cfg, now, tmp_path, model_drafts=False)
    assert len(client.calls) == first  # nothing new, so the model isn't called again
    assert len(items) == 10


def test_my_correction_survives_later_runs(cfg, now, tmp_path):
    db = DB(":memory:")
    db.set_override("Grandbridge", "closed")
    _, _, items, _ = _demo(cfg, now, tmp_path, db)
    assert next(i for i in items if i.company == "Grandbridge").status == "closed"
    _, _, items, _ = _demo(cfg, now, tmp_path, db)
    assert next(i for i in items if i.company == "Grandbridge").status == "closed"


def test_nothing_to_do_is_one_line(cfg, now):
    assert build_brief([], [], now, cfg) == NOTHING_TO_DO + "\n"


def test_do_today_capped_at_five(cfg, now, item_factory):
    items = [item_factory(company=f"Co{i}", from_me=False, question="Q?") for i in range(7)]
    for i in items:
        i.status, i.reason = "your_move", "they asked"
    text = build_brief(items, [], now, cfg)
    section = text.split("## 1. Do today")[1].split("## 2.")[0]
    assert section.count("**Reply:") == MAX_DO_TODAY and "+2 more" in section


def test_brief_fits_one_screen(cfg, now, tmp_path):
    text, *_ = _demo(cfg, now, tmp_path)
    assert len(text.splitlines()) <= 40


def test_one_line_summary_for_notification(item_factory, now, cfg):
    from src.brief import one_line_summary
    from src.status import apply_statuses

    follow = item_factory(company="CBRE", sent="2026-11-20T09:00")
    reply = item_factory(company="JLL", from_me=False, question="Send availability", sent="2026-12-14T09:00")
    wait = item_factory(company="GID", sent="2026-12-14T09:00")
    interview = item_factory(company="Kroll", thread_type="interview", interview_time="2026-12-16T10:00")
    items = apply_statuses([follow, reply, wait, interview], now, cfg)
    line = one_line_summary(items, now, cfg)
    assert line.startswith("2 to do today: reply to JLL, follow up with CBRE.")
    assert "Interview: Kroll Wed Dec 16, 10:00 AM." in line and "1 waiting on replies." in line
    assert one_line_summary([wait], now, cfg).startswith("Nothing to do today.")
