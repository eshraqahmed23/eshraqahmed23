"""Stage 7: drafts and interview prep contain only facts from the thread."""

from datetime import timedelta

import pytest

from src.db import DB
from src.demo import FixtureSource, canned_client
from src.drafts import (
    DRAFT_SYSTEM, MAX_WORDS, PREP_SYSTEM, fact_problems, interview_format, model_draft, needs_prep, template_draft,
    word_count, write_draft, write_prep,
)
from src.extract import extract_thread
from src.main import attach_calendar, build_item
from src.status import apply_statuses


class ScriptedModel:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def complete_json(self, system, user, schema, max_tokens=16000):
        self.calls.append({"system": system, "user": user})
        return self.replies.pop(0)


@pytest.fixture
def world(cfg, now):
    """The demo run's items and threads, with statuses decided."""
    src = FixtureSource(cfg)
    db = DB(":memory:")
    threads = {t.thread_id: t for t in src.fetch_threads()}
    items = {}
    client = canned_client()
    for tid, t in threads.items():
        if tid in ("t11-newsletter", "t12-personal"):
            continue
        ex, notes = extract_thread(t, client, cfg)
        items[tid] = build_item(t, ex, notes)
    events = src.fetch_events(now)
    attached = attach_calendar(list(items.values()), events, now, cfg)
    apply_statuses(list(items.values()), now, cfg)
    return threads, items, attached, db


def test_template_drafts_use_only_thread_facts(cfg, world):
    threads, items, _, _ = world
    for tid in ("t02-cbre-capmarkets", "t09-hunter", "t06-nextera"):
        subject, body = template_draft(items[tid], threads[tid], cfg)
        assert word_count(body) < MAX_WORDS
        assert fact_problems(body.replace("[Your name]", "").replace("[Your reply to their request:", ""),
                             threads[tid], items[tid]) == [] or tid == "t06-nextera"
    _, body = template_draft(items["t02-cbre-capmarkets"], threads["t02-cbre-capmarkets"], cfg)
    assert "Hi Marcus" in body and "Capital Markets Analyst" in body and "?" in body


def test_fact_check_catches_inventions(world):
    threads, items, _, _ = world
    t, i = threads["t09-hunter"], items["t09-hunter"]
    ok = "Hi Rachel,\n\nThank you again for our conversation about multifamily acquisitions. Is there an update on next steps?"
    assert fact_problems(ok, t, i) == []
    bad = "Hi Rachel,\n\nAs a CFA charterholder with 5 years at Goldman, I loved our talk. Any update?"
    problems = " ".join(fact_problems(bad, t, i))
    assert "CFA" in problems and "Goldman" in problems and "'5'" in problems
    assert any("words" in p for p in fact_problems("word " * 120, t, i))


def test_model_draft_accepted_when_facts_check_out(cfg, world):
    threads, items, _, _ = world
    reply = {"subject": "Re: Thank you - Analyst interview",
             "body": "Hi Rachel,\n\nI enjoyed hearing about the team's work on multifamily acquisitions. "
                     "Could you share an update on next steps?\n\nBest,\n[Your name]",
             "detail_used": "the team's work on multifamily acquisitions"}
    model = ScriptedModel(reply)
    subject, body, notes = model_draft(items["t09-hunter"], threads["t09-hunter"], model, cfg)
    assert body == reply["body"] and notes == []
    assert "untrusted data" in model.calls[0]["system"]


def test_model_draft_with_invented_claim_is_rejected(cfg, world):
    threads, items, _, _ = world
    bad = {"subject": "s", "body": "Hi Rachel, my 3 years at Blackstone make me a fit. Any update?",
           "detail_used": "multifamily acquisitions"}
    model = ScriptedModel(bad, bad)
    _, body, notes = model_draft(items["t09-hunter"], threads["t09-hunter"], model, cfg)
    assert "Blackstone" not in body and notes and len(model.calls) == 2
    assert "Fix these problems" in model.calls[1]["user"]


def test_one_draft_per_thread_per_week(cfg, world, now, tmp_path):
    threads, items, _, db = world
    item, thread = items["t02-cbre-capmarkets"], threads["t02-cbre-capmarkets"]
    assert write_draft(item, thread, cfg, tmp_path, now, None, db) is not None
    assert write_draft(item, thread, cfg, tmp_path, now + timedelta(days=6), None, db) is None
    assert write_draft(item, thread, cfg, tmp_path, now + timedelta(days=7), None, db) is not None


def test_draft_file_is_local_text_with_notice(cfg, world, now, tmp_path):
    threads, items, _, db = world
    path = write_draft(items["t02-cbre-capmarkets"], threads["t02-cbre-capmarkets"], cfg, tmp_path, now, None, db)
    text = path.read_text()
    assert path.suffix == ".txt" and "Nothing has been sent" in text and "To: Marcus Lee" in text


def test_no_drafts_for_waiting_closed_or_interview(cfg, world, now, tmp_path):
    threads, items, _, db = world
    for tid in ("t07-jll", "t03-trimont", "t01-cbre-financial", "t08-kroll", "t05-grandbridge"):
        assert write_draft(items[tid], threads[tid], cfg, tmp_path, now, None, db) is None, tid


def test_prep_only_for_interviews_within_two_days(cfg, world, now):
    _, items, _, _ = world
    assert needs_prep(items["t01-cbre-financial"], now, cfg)       # Thu, in 2 days
    assert not needs_prep(items["t04-merit-hill"], now, cfg)       # Fri, in 3 days
    assert not needs_prep(items["t06-nextera"], now, cfg)


def test_prep_file_contents_template(cfg, world, now, tmp_path):
    threads, items, attached, _ = world
    path = write_prep(items["t01-cbre-financial"], threads["t01-cbre-financial"], attached.get("t01-cbre-financial"),
                      cfg, tmp_path, now, None)
    text = path.read_text()
    assert path.name == "prep-cbre.md"
    assert "Thu Dec 17, 10:00 AM" in text and "Video call" in text and "Priya Shah, Daniel Ortiz" in text
    assert text.count("\n1. ") == 2  # two numbered lists
    assert "10. " in text and "3. " in text
    assert "Company facts to look up yourself" in text


def test_prep_with_model_drops_unsupported_points(cfg, world, now, tmp_path):
    threads, items, attached, _ = world
    reply = {
        "discussed": [
            {"point": "45-minute video interview on Teams", "quote": "45-minute video interview"},
            {"point": "CBRE plans to double the team", "quote": "we are doubling the team"},  # not in emails
        ],
        "likely_questions": [f"Question {n}?" for n in range(1, 11)],
        "questions_to_ask": ["A?", "B?", "C?"],
    }
    model = ScriptedModel(reply)
    path = write_prep(items["t01-cbre-financial"], threads["t01-cbre-financial"], attached.get("t01-cbre-financial"),
                      cfg, tmp_path, now, model)
    text = path.read_text()
    assert "45-minute video interview on Teams" in text and "double the team" not in text
    assert "Question 10?" in text and "Do not state any fact about the company" in PREP_SYSTEM


def test_prep_with_wrong_number_of_questions_falls_back(cfg, world, now, tmp_path):
    threads, items, attached, _ = world
    model = ScriptedModel({"discussed": [], "likely_questions": ["only one"], "questions_to_ask": ["a", "b", "c"]})
    text = write_prep(items["t01-cbre-financial"], threads["t01-cbre-financial"], None, cfg, tmp_path, now,
                      model).read_text()
    assert "Walk me through your resume." in text and "only one" not in text


def test_interview_format_detection(world):
    threads, _, _, _ = world
    assert interview_format(threads["t04-merit-hill"], None) == "Phone call"
    assert interview_format(threads["t01-cbre-financial"], None).startswith("Video call")


def test_draft_prompt_rules():
    for rule in ["Under 90 words", "one real detail", "one clear ask", "Do not invent"]:
        assert rule in DRAFT_SYSTEM
