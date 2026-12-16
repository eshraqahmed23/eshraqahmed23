"""Stage 2: status rules and business-day math. Every status has a test."""

from datetime import date, datetime

import pytest

from src.db import DB
from src.status import (
    CHECK, CLOSED, FOLLOW_UP, INTERVIEW, WAITING, YOUR_MOVE, apply_statuses, business_days_between, decide_status,
    normalize_status,
)


# --- business days ----------------------------------------------------------

@pytest.mark.parametrize("start,end,expected", [
    ("2026-12-14", "2026-12-15", 1),   # Mon -> Tue
    ("2026-12-11", "2026-12-14", 1),   # Fri -> Mon skips the weekend
    ("2026-12-12", "2026-12-14", 1),   # sent Saturday, counted from Monday
    ("2026-12-01", "2026-12-15", 10),  # two full weeks
    ("2026-12-08", "2026-12-15", 5),
    ("2026-12-15", "2026-12-15", 0),   # same day
    ("2026-12-16", "2026-12-15", 0),   # future
])
def test_business_days_between(start, end, expected):
    assert business_days_between(date.fromisoformat(start), date.fromisoformat(end)) == expected


def test_business_days_skip_holidays():
    xmas = {date(2026, 12, 25)}
    assert business_days_between(date(2026, 12, 24), date(2026, 12, 28), xmas) == 1


# --- each status --------------------------------------------------------------

def test_closed_when_rejected(item_factory, now, cfg):
    item = item_factory(thread_type="rejection", from_me=False)
    assert decide_status(item, now, cfg)[0] == CLOSED


def test_closed_when_i_marked_it(item_factory, now, cfg):
    item = item_factory(thread_type="interview", interview_time="2026-12-20T10:00")
    assert decide_status(item, now, cfg, override=CLOSED) == (CLOSED, "you set this status")


def test_interview_scheduled_for_future_interview(item_factory, now, cfg):
    item = item_factory(thread_type="interview", interview_time="2026-12-17T10:00", from_me=False, question="Confirm?")
    assert decide_status(item, now, cfg)[0] == INTERVIEW  # rule 2 comes before rule 3


def test_past_interview_is_not_scheduled(item_factory, now, cfg):
    item = item_factory(thread_type="interview", interview_time="2026-12-11T10:00", from_me=True, sent="2026-12-11T12:00")
    assert decide_status(item, now, cfg)[0] == WAITING


def test_calendar_time_beats_email_time(item_factory, now, cfg):
    later = datetime(2026, 12, 18, 14, tzinfo=cfg.tz)
    item = item_factory(thread_type="interview", interview_time="2026-12-11T14:00", interview_override=later)
    status, reason = decide_status(item, now, cfg)
    assert status == INTERVIEW and "Dec 18" in reason


def test_your_move_when_they_ask(item_factory, now, cfg):
    item = item_factory(from_me=False, question="Send your availability")
    status, reason = decide_status(item, now, cfg)
    assert status == YOUR_MOVE and "availability" in reason


def test_question_ignored_if_i_already_replied(item_factory, now, cfg):
    item = item_factory(from_me=True, question="Send your availability", sent="2026-12-14T09:00")
    assert decide_status(item, now, cfg)[0] == WAITING


def test_your_move_when_deadline_coming_up(item_factory, now, cfg):
    item = item_factory(from_me=True, deadline="2026-12-18", sent="2026-12-14T09:00")
    status, reason = decide_status(item, now, cfg)
    assert status == YOUR_MOVE and "in 3 days" in reason


def test_passed_deadline_does_not_count(item_factory, now, cfg):
    item = item_factory(from_me=False, deadline="2026-12-01")
    assert decide_status(item, now, cfg)[0] == CHECK


@pytest.mark.parametrize("thread_type,sent,expected", [
    ("application", "2026-12-01T09:00", FOLLOW_UP),  # 10 business days >= 10
    ("application", "2026-12-02T09:00", WAITING),    # 9 < 10
    ("interview", "2026-12-08T09:00", FOLLOW_UP),    # 5 >= 5
    ("interview", "2026-12-09T09:00", WAITING),      # 4 < 5
    ("networking", "2026-12-04T09:00", FOLLOW_UP),   # 7 >= 7
    ("networking", "2026-12-07T09:00", WAITING),     # 6 < 7
])
def test_follow_up_vs_waiting_uses_config_wait(item_factory, now, cfg, thread_type, sent, expected):
    item = item_factory(thread_type=thread_type, from_me=True, sent=sent)
    assert decide_status(item, now, cfg)[0] == expected


def test_waiting_counts_business_days(item_factory, now, cfg):
    item = item_factory(thread_type="networking", from_me=True, sent="2026-12-09T19:15")
    status, _ = decide_status(item, now, cfg)
    assert status == WAITING and item.business_days_waiting == 4


def test_please_check_when_nothing_fits(item_factory, now, cfg):
    item = item_factory(from_me=False)  # they wrote last, asked nothing, no dates
    assert decide_status(item, now, cfg)[0] == CHECK


def test_please_check_when_model_unsure(item_factory, now, cfg):
    item = item_factory(thread_type="rejection", confidence=0.69)
    assert decide_status(item, now, cfg)[0] == CHECK


def test_override_is_used_and_role_specific_wins(item_factory, now, cfg, tmp_path):
    db = DB(tmp_path / "t.db")
    a = item_factory(company="CBRE", role="Financial Analyst", from_me=False, question="Q?")
    b = item_factory(company="CBRE", role="Capital Markets Analyst", from_me=False, question="Q?")
    db.set_override("cbre", CLOSED)
    db.set_override("CBRE", WAITING, role="financial analyst")
    apply_statuses([a, b], now, cfg, db)
    assert a.status == WAITING and b.status == CLOSED


def test_status_aliases():
    assert normalize_status("Follow-Up") == FOLLOW_UP
    assert normalize_status("your move") == YOUR_MOVE
    assert normalize_status("closed") == CLOSED
    assert normalize_status("nonsense") is None


def test_waiting_correction_keeps_counting_and_nudges(item_factory, now, cfg, tmp_path):
    db = DB(tmp_path / "t.db")
    fresh = item_factory(company="Saul", role="Investment Analyst", from_me=False, sent="2026-12-14T09:00")
    old = item_factory(company="Acme", role="Analyst", from_me=False, sent="2026-11-20T09:00")
    db.set_override("Saul", WAITING)
    db.set_override("Acme", WAITING)
    apply_statuses([fresh, old], now, cfg, db)
    assert fresh.status == WAITING and fresh.business_days_waiting == 1 and fresh.overridden
    assert old.status == FOLLOW_UP and "you set this to waiting" in old.reason


def test_new_email_after_correction_cancels_it(item_factory, now, cfg, tmp_path):
    db = DB(tmp_path / "t.db")
    db.set_override("CBRE", CLOSED)
    db.conn.execute("UPDATE overrides SET created_at = '2026-12-12T12:00:00+00:00'")
    db.conn.commit()
    newer = item_factory(company="CBRE", from_me=False, question="Send availability", sent="2026-12-14T09:00")
    older = item_factory(company="CBRE", role="Other", from_me=False, question="Q?", sent="2026-12-10T09:00")
    apply_statuses([newer, older], now, cfg, db)
    assert newer.status == YOUR_MOVE and not newer.overridden
    assert any("new email came after" in n for n in newer.notes)
    assert older.status == CLOSED and older.overridden


def test_same_job_in_two_chains_shows_once(item_factory, now, cfg):
    from src.status import merge_same_role

    a = item_factory(company="CBRE", role="Debt Analyst Position", thread_type="interview", sent="2026-12-10T09:00")
    b = item_factory(company="CBRE", role="Debt analyst", sent="2026-12-14T09:00")
    other = item_factory(company="CBRE", role="Financial Analyst", sent="2026-12-01T09:00")
    a.thread_id, b.thread_id = "a", "b"
    items = merge_same_role(apply_statuses([a, b, other], now, cfg))
    assert len(items) == 2
    kept = items[0] if items[0].role != "Financial Analyst" else items[1]
    assert kept is b and kept.business_days_waiting == 1 and kept.merged_thread_ids == ["a"]


def test_booked_interview_wins_when_merging(item_factory, now, cfg):
    from src.status import merge_same_role

    a = item_factory(company="CBRE", role="Debt Analyst", thread_type="interview",
                     interview_time="2026-12-18T10:00", from_me=False, sent="2026-12-09T09:00")
    b = item_factory(company="CBRE", role="debt analyst role", sent="2026-12-14T09:00")
    a.thread_id, b.thread_id = "a", "b"
    items = merge_same_role(apply_statuses([a, b], now, cfg))
    assert items == [a] and a.status == INTERVIEW
