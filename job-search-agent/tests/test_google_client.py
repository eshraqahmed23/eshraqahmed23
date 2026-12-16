"""Stage 5: read-only Gmail and Calendar, tested with a fake Google service."""

import base64
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src import google_client as gc
from src.config import PROJECT_DIR


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def gmail_msg(mid, sender, subject, body, ts, labels=(), html=False, unsubscribe=False):
    headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject},
               {"name": "To", "value": "alex@example.com"}]
    if unsubscribe:
        headers.append({"name": "List-Unsubscribe", "value": "<mailto:u@x.com>"})
    mime = "text/html" if html else "text/plain"
    return {
        "id": mid, "threadId": "T", "labelIds": list(labels), "internalDate": str(int(ts.timestamp() * 1000)),
        "payload": {"mimeType": "multipart/alternative", "headers": headers,
                    "parts": [{"mimeType": mime, "body": {"data": b64(body)}}]},
    }


class Req:
    def __init__(self, result, log, name):
        self.result, self.log, self.name = result, log, name

    def execute(self, num_retries=0):
        self.log.append(self.name)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeGmail:
    def __init__(self, threads, profile="alex@example.com", error=None):
        self.threads_data, self.profile, self.error, self.log = threads, profile, error, []

    def users(self):
        return self

    # users().getProfile / settings().sendAs().list
    def getProfile(self, userId):
        return Req(self.error or {"emailAddress": self.profile}, self.log, "getProfile")

    def settings(self):
        return self

    def sendAs(self):
        return self

    # threads().list / threads().get
    def threads(self):
        return self

    def list(self, userId, **kw):
        if "q" in kw:
            self.last_query = kw["q"]
            return Req({"threads": [{"id": t["id"]} for t in self.threads_data]}, self.log, "threads.list")
        return Req({"sendAs": [{"sendAsEmail": "alex.alias@example.com"}]}, self.log, "sendAs.list")

    def get(self, userId, id, format):
        return Req(next(t for t in self.threads_data if t["id"] == id), self.log, "threads.get")


class FakeCalendar:
    def __init__(self, items):
        self.items, self.log = items, []

    def events(self):
        return self

    def list(self, **kw):
        self.kw = kw
        return Req({"items": self.items}, self.log, "events.list")


def test_only_read_only_scopes():
    assert gc.SCOPES == [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/calendar.readonly",
    ]


def test_source_code_never_writes_to_google():
    """No send, delete, trash, label, modify, draft, insert, update or patch calls anywhere in src/."""
    forbidden = re.compile(r"\.(send|delete|trash|untrash|modify|batchModify|batchDelete|insert|update|patch|"
                           r"import_|quickAdd|move)\(|drafts\(\)|labels\(\)|gmail\.(send|compose|modify)|"
                           r"auth/gmail(?!\.readonly)|auth/calendar(?!\.readonly)")
    for path in (PROJECT_DIR / "src").glob("*.py"):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            assert not forbidden.search(line), f"{path.name}:{n}: {line.strip()}"


def test_fetch_threads_parses_gmail(cfg):
    t0 = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)
    raw = {"id": "T1", "messages": [
        gmail_msg("a", "Priya Shah <priya@cbre.com>", "CBRE interview", "Can you do Thursday?", t0),
        gmail_msg("b", "Alex <alex@example.com>", "Re: CBRE interview",
                  "Yes!\n\nOn Wed, Dec 10, 2026 Priya wrote:\n> Can you do Thursday?", t0.replace(hour=16), ["SENT"]),
        gmail_msg("c", "Alex <alex@example.com>", "Re: CBRE interview", "unsent", t0.replace(hour=17), ["DRAFT"]),
    ]}
    gmail = FakeGmail([raw])
    src = gc.GoogleSource(cfg, min_interval=0, gmail=gmail, calendar=FakeCalendar([]))
    [thread] = src.fetch_threads()
    assert thread.subject == "CBRE interview"
    assert [m.message_id for m in thread.messages] == ["a", "b"]  # draft dropped
    assert thread.latest.from_me and thread.latest.body == "Yes!"  # quoted text stripped
    assert thread.messages[0].sender_email == "priya@cbre.com"
    assert thread.messages[0].date == t0  # date comes from Gmail
    assert "newer_than:60d" in gmail.last_query and '"Merit Hill Capital"' in gmail.last_query
    assert set(gmail.log) <= {"getProfile", "sendAs.list", "threads.list", "threads.get"}


def test_html_body_and_bulk_header(cfg):
    t0 = datetime(2026, 12, 10, tzinfo=timezone.utc)
    raw = {"id": "T2", "messages": [gmail_msg("a", "News <n@x.com>", "Weekly", "<p>Hello&nbsp;<b>there</b></p>", t0,
                                              html=True, unsubscribe=True)]}
    [thread] = gc.GoogleSource(cfg, min_interval=0, gmail=FakeGmail([raw]), calendar=FakeCalendar([])).fetch_threads()
    assert thread.messages[0].body == "Hello there" and thread.messages[0].bulk


def test_max_emails_per_run(cfg):
    cfg.max_emails_per_run = 3
    t0 = datetime(2026, 12, 10, tzinfo=timezone.utc)
    raws = [{"id": f"T{i}", "messages": [gmail_msg(f"{i}a", "x <x@cbre.com>", "s", "b", t0),
                                          gmail_msg(f"{i}b", "x <x@cbre.com>", "s", "b", t0)]} for i in range(5)]
    threads = gc.GoogleSource(cfg, min_interval=0, gmail=FakeGmail(raws), calendar=FakeCalendar([])).fetch_threads()
    assert sum(len(t.messages) for t in threads) <= 3


def test_calendar_events_matched_to_companies(cfg):
    cal = FakeCalendar([
        {"id": "1", "summary": "Interview - Kroll", "start": {"dateTime": "2026-12-16T15:00:00Z"},
         "end": {"dateTime": "2026-12-16T16:00:00Z"}, "attendees": [{"email": "me@x.com", "self": True},
                                                                     {"displayName": "Pat Lee", "email": "p@kroll.com"}]},
        {"id": "2", "summary": "Gym", "start": {"dateTime": "2026-12-16T12:00:00Z"}},
        {"id": "3", "summary": "JLL career fair", "start": {"date": "2026-12-17"}},
    ])
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    events = gc.GoogleSource(cfg, min_interval=0, gmail=FakeGmail([]), calendar=cal).fetch_events(now)
    assert [(e.company, e.attendees) for e in events] == [("Kroll", ["Pat Lee"])]
    assert cal.kw["calendarId"] == "primary" and cal.kw["singleEvents"] is True
    assert cal.log == ["events.list"]


def test_expired_sign_in_gives_clear_message(cfg):
    from google.auth.exceptions import RefreshError

    gmail = FakeGmail([], error=RefreshError("invalid_grant: Token has been expired or revoked."))
    src = gc.GoogleSource(cfg, min_interval=0, gmail=gmail, calendar=FakeCalendar([]))
    with pytest.raises(gc.SignInRequired, match="sign in again|sign-in has expired"):
        src.fetch_threads()


def test_expired_token_file_triggers_sign_in_message(tmp_path, monkeypatch):
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials

    token = tmp_path / "token.json"
    token.write_text('{"token": "x", "refresh_token": "r", "client_id": "c", "client_secret": "s", '
                     '"token_uri": "https://oauth2.googleapis.com/token", "scopes": %s, '
                     '"expiry": "2020-01-01T00:00:00Z"}' % str(gc.SCOPES).replace("'", '"'))

    def boom(self, request):
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(Credentials, "refresh", boom)
    with pytest.raises(gc.SignInRequired) as e:
        gc.get_credentials(interactive=False, token_file=token, credentials_file=tmp_path / "credentials.json")
    assert "python -m src.main login" in str(e.value) and "7 days" in str(e.value)


def test_not_signed_in_yet(tmp_path):
    with pytest.raises(gc.SignInRequired, match="login"):
        gc.get_credentials(interactive=False, token_file=tmp_path / "token.json",
                           credentials_file=tmp_path / "credentials.json")


def test_token_with_wider_scopes_is_not_reused(tmp_path):
    token = tmp_path / "token.json"
    token.write_text('{"token": "x", "refresh_token": "r", "client_id": "c", "client_secret": "s", '
                     '"token_uri": "https://oauth2.googleapis.com/token", '
                     '"scopes": ["https://mail.google.com/"]}')
    with pytest.raises(gc.SignInRequired):
        gc.get_credentials(interactive=False, token_file=token, credentials_file=tmp_path / "credentials.json")


def test_dry_run_lists_subjects_without_calling_model(cfg, monkeypatch, capsys, tmp_path):
    from src import main
    from src.demo import FixtureSource

    monkeypatch.setattr(gc, "GoogleSource", lambda c: FixtureSource(c))
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "agent.db")

    def no_model(*a, **k):
        raise AssertionError("dry run must not call the model")

    monkeypatch.setattr("src.extract.AnthropicClient.complete_json", no_model)
    assert main.cmd_dry_run(cfg) == 0
    out = capsys.readouterr().out
    assert "CBRE Financial Analyst - interview invitation" in out
    assert "SKIPPED (2)" in out and "CRE Jobs Weekly" in out
    assert "would give 10 threads (18 emails) to the AI on this computer" in out
    assert "nothing was sent to the AI" in out


# --- browser sign-in ----------------------------------------------------------

import socket
import threading
import urllib.request
import wsgiref.simple_server


class FakeFlow:
    def __init__(self):
        self.redirect_uri = None
        self.fetched = None
        self.credentials = "CREDS"
        self.auth_kwargs = None

    def authorization_url(self, **kw):
        self.auth_kwargs = kw
        return "https://accounts.google.com/o/oauth2/auth?fake", "state"

    def fetch_token(self, authorization_response):
        self.fetched = authorization_response


def _run_sign_in(flow, after_start):
    server = wsgiref.simple_server.make_server("localhost", 0, lambda e, s: [], handler_class=wsgiref.simple_server.WSGIRequestHandler)
    port = server.server_port
    out = {}

    def target():
        try:
            out["creds"] = gc.browser_sign_in(flow, open_browser=False, timeout=20, server=server)
        except Exception as e:  # noqa: BLE001
            out["error"] = e

    t = threading.Thread(target=target)
    t.start()
    after_start(port)
    t.join(25)
    return out


def test_sign_in_survives_browser_preconnect_and_stray_requests(capsys):
    flow = FakeFlow()

    def browser(port):
        socket.create_connection(("localhost", port)).close()  # Edge-style empty preconnect
        urllib.request.urlopen(f"http://localhost:{port}/favicon.ico").read()
        page = urllib.request.urlopen(f"http://localhost:{port}/?state=state&code=abc123&scope=x").read().decode()
        assert "Signed in" in page

    out = _run_sign_in(flow, browser)
    assert out.get("creds") == "CREDS", out
    assert flow.fetched.startswith("https://localhost:") and "code=abc123" in flow.fetched
    assert flow.auth_kwargs == {"access_type": "offline", "prompt": "consent"}
    assert flow.redirect_uri.startswith("http://localhost:")


def test_sign_in_denied_explains_test_users():
    flow = FakeFlow()
    out = _run_sign_in(flow, lambda port: urllib.request.urlopen(
        f"http://localhost:{port}/?error=access_denied&state=state").read())
    assert isinstance(out.get("error"), gc.SignInRequired)
    assert "Test users" in str(out["error"]) and flow.fetched is None


def test_query_skips_promotions_and_social(cfg):
    q = gc.build_query(cfg)
    assert "-category:promotions" in q and "-category:social" in q


def test_requests_are_spaced_out_and_retried(cfg):
    import time

    class Timed:
        def __init__(self):
            self.times, self.retries = [], []

        def execute(self, num_retries=0):
            self.times.append(time.monotonic())
            self.retries.append(num_retries)
            return {}

    src = gc.GoogleSource(cfg, gmail=FakeGmail([]), calendar=FakeCalendar([]), min_interval=0.05)
    req = Timed()
    for _ in range(3):
        src._call(req)
    assert all(b - a >= 0.045 for a, b in zip(req.times, req.times[1:]))
    assert req.retries == [gc.GoogleSource.RETRIES] * 3


def test_rate_limit_that_never_clears_gives_plain_message(cfg):
    from googleapiclient.errors import HttpError

    from src.extract import SetupProblem

    class Resp(dict):
        status = 403
        reason = "Forbidden"

    err = HttpError(Resp(), b'{"error": {"errors": [{"reason": "rateLimitExceeded"}], "message": "Quota exceeded"}}')
    src = gc.GoogleSource(cfg, gmail=FakeGmail([], error=err), calendar=FakeCalendar([]), min_interval=0)
    with pytest.raises(SetupProblem, match="slow down"):
        src.fetch_threads()
