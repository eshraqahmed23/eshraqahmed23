"""The command-line commands work without a Google account or API key."""

import pytest

from src import main
from src.db import DB
from src.demo import FixtureSource, canned_client


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    p = tmp_path / "agent.db"
    monkeypatch.setattr(main, "DB_PATH", p)
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path / "output")
    return p


def test_run_demo_command(capsys, db_path):
    assert main.main(["run", "--demo"]) == 0
    out = capsys.readouterr().out
    assert "Job search brief" in out and "Demo run on fake emails" in out


def test_set_and_list(capsys, db_path, cfg, now, tmp_path):
    db = DB(db_path)
    main.run_pipeline(FixtureSource(cfg), canned_client(), db, cfg, now, tmp_path, model_drafts=False)
    assert main.main(["set", "CBRE", "--status", "closed", "--role", "Capital Markets Analyst"]) == 0
    assert main.main(["list"]) == 0
    out = capsys.readouterr().out
    capmarkets = next(line for line in out.splitlines() if line.startswith("CBRE") and "Capital Markets" in line)
    assert "Closed *" in capmarkets
    assert "you set this status" in capmarkets


def test_set_rejects_unknown_status(capsys, db_path):
    assert main.main(["set", "CBRE", "--status", "hired"]) == 2
    assert "Unknown status" in capsys.readouterr().out


def test_set_auto_removes_correction(capsys, db_path):
    main.main(["set", "JLL", "--status", "closed"])
    assert DB(db_path).get_override("JLL", "") == "closed"
    main.main(["set", "JLL", "--status", "auto"])
    assert DB(db_path).get_override("JLL", "") is None


def test_anthropic_without_key_explains(capsys, db_path, monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    assert main.main(["run"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_local_ai_does_not_ask_and_says_emails_stay_here(monkeypatch, capsys, db_path):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main._confirm_first_run(DB(db_path))(10, 18) is True
    assert "don't leave your computer" in capsys.readouterr().err


def test_first_real_run_asks_and_shows_email_count(monkeypatch, capsys, db_path):
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    db = DB(db_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert main._confirm_first_run(db)(10, 18) is False
    out = capsys.readouterr().out
    assert "18 emails" in out and "Anthropic" in out
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert main._confirm_first_run(db)(10, 18) is True
    assert main._confirm_first_run(db)(1, 2) is True  # asked only once


def test_first_run_never_auto_approves_when_scheduled(monkeypatch, capsys, db_path):
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main._confirm_first_run(DB(db_path))(3, 5) is False


def test_sign_in_error_is_shown_plainly(monkeypatch, capsys, db_path):
    from src import google_client as gc

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(main, "load_env", lambda: None)

    def expired(cfg):
        raise gc.SignInRequired(gc.SIGN_IN_AGAIN)

    monkeypatch.setattr(gc, "GoogleSource", expired)
    assert main.main(["run"]) == 3
    assert "python -m src.main login" in capsys.readouterr().err
