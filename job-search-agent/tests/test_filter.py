"""The keyword filter drops newsletters and unrelated mail before the model sees anything."""

from datetime import datetime, timezone

from src.demo import FixtureSource, expected
from src.filter import classify, filter_threads, find_company
from src.models import Message, Thread


def _thread(subject, sender, body, bulk=False, from_me=False):
    email = sender.split("<")[-1].strip(">")
    return Thread("x", subject, [Message("m", sender, email, datetime(2026, 12, 1, tzinfo=timezone.utc), body,
                                         from_me=from_me, bulk=bulk)])


def test_fixture_threads_kept_and_dropped_as_expected(cfg):
    kept, results = filter_threads(FixtureSource(cfg).fetch_threads(), cfg)
    exp = expected()["threads"]
    for r in results:
        assert r.keep == exp[r.thread.thread_id]["kept"], (r.thread.thread_id, r.reason)
    assert len(kept) == 10


def test_linkedin_job_alert_dropped(cfg):
    t = _thread("CBRE is hiring: Financial Analyst", "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
                "New jobs at CBRE", bulk=True)
    assert not classify(t, cfg).keep


def test_bulk_without_company_in_subject_dropped(cfg):
    t = _thread("Your weekly update", "Some Site <hello@site.com>", "Analyst roles at JLL", bulk=True)
    assert not classify(t, cfg).keep


def test_automated_confirmation_naming_company_kept(cfg):
    t = _thread("Your application to Kroll", "Kroll <noreply@kroll.com>", "We received it.", bulk=True)
    assert classify(t, cfg).keep


def test_excluded_sender_dropped(cfg):
    cfg.exclude_senders = ["spammy.com"]
    t = _thread("Interview", "Bob <bob@spammy.com>", "CBRE interview")
    assert not classify(t, cfg).keep


def test_keyword_only_in_body_is_not_enough(cfg):
    t = _thread("Weekend plans", "Friend <f@example.org>", "How did your interview go?")
    assert not classify(t, cfg).keep


def test_keyword_in_subject_from_unlisted_company_kept(cfg):
    t = _thread("Interview next steps", "Ann <ann@acme.com>", "Let's talk.")
    assert classify(t, cfg).keep


def test_company_matching_is_whole_word(cfg):
    assert find_company("We use rigid frames", cfg.companies) is None
    assert find_company("Hello from GID!", cfg.companies) == "GID"
    assert find_company("Merit Hill Capital team", cfg.companies) == "Merit Hill Capital"
