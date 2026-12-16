"""Read-only access to Gmail and Google Calendar.

This module only ever calls list() and get(). It never sends, deletes, labels or
changes anything, and it asks Google for read-only permission only.
"""

from __future__ import annotations

import base64
import html
import re
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path

from .config import PROJECT_DIR, Config
from .filter import find_company
from .models import CalendarEvent, Message, Thread

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
]
CREDENTIALS_FILE = PROJECT_DIR / "credentials.json"
TOKEN_FILE = PROJECT_DIR / "token.json"

SIGN_IN_AGAIN = (
    "Your Google sign-in has expired or was revoked.\n"
    "This is normal for apps in Google's 'testing' mode: sign-ins last about 7 days.\n"
    "To fix it, run this command and approve access in the browser window that opens:\n\n"
    "    python -m src.main login\n"
)


class SignInRequired(Exception):
    """Raised when Google needs you to sign in again."""


# --- sign-in ---------------------------------------------------------------

def get_credentials(interactive: bool = False, token_file: Path = TOKEN_FILE, credentials_file: Path = CREDENTIALS_FILE):
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = None
    if token_file.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
        except ValueError:
            creds = None
        if creds is not None and set(creds.scopes or []) - set(SCOPES):
            creds = None  # never reuse a token that carries wider permissions

    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token_file.write_text(creds.to_json())
            return creds
        except RefreshError as e:
            if not interactive:
                raise SignInRequired(SIGN_IN_AGAIN) from e

    if not interactive:
        raise SignInRequired(
            "You're not signed in to Google yet.\nRun this command and approve access in the browser:\n\n"
            "    python -m src.main login\n"
        )
    if not credentials_file.exists():
        raise SignInRequired(
            f"I can't find credentials.json in {credentials_file.parent}.\n"
            "Download your OAuth 'Desktop app' client from Google Cloud and save it there as credentials.json."
        )
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_file), SCOPES)
    creds = browser_sign_in(flow)
    token_file.write_text(creds.to_json())
    return creds


SIGN_IN_TIMEOUT_SECONDS = 300
_DONE_PAGE = (
    "<html><body style='font-family:sans-serif;margin:3em'><h2>{title}</h2><p>{text}</p></body></html>"
)


def browser_sign_in(flow, open_browser: bool = True, timeout: float = SIGN_IN_TIMEOUT_SECONDS, server=None):
    """Sign in through the browser and wait for Google's answer.

    google-auth-oauthlib's own run_local_server() handles exactly one incoming connection. Browsers
    (Edge especially) sometimes open an empty "preconnect" connection first, which made sign-in fail with
    "Timed out waiting for response from authorization server". This waits until the real answer
    from Google arrives, ignoring anything else.
    """
    import time
    import webbrowser
    import wsgiref.simple_server
    import wsgiref.util
    from urllib.parse import parse_qs, urlparse

    result: dict = {}

    def app(environ, start_response):
        query = environ.get("QUERY_STRING", "")
        params = parse_qs(query)
        if "code" in params or "error" in params:
            result["uri"] = wsgiref.util.request_uri(environ)
            result["error"] = params.get("error", [None])[0]
            ok = result["error"] is None
            page = _DONE_PAGE.format(
                title="Signed in. You can close this tab." if ok else "Sign-in was not completed.",
                text="Go back to the terminal window." if ok else "Go back to the terminal window for help.",
            )
        else:
            page = _DONE_PAGE.format(title="Waiting for Google...", text="Finish signing in in the other tab.")
        start_response("200 OK", [("Content-Type", "text/html; charset=utf-8")])
        return [page.encode("utf-8")]

    class QuietHandler(wsgiref.simple_server.WSGIRequestHandler):
        def log_message(self, *args):  # keep the terminal tidy
            pass

    if server is None:
        server = wsgiref.simple_server.make_server("localhost", 0, app, handler_class=QuietHandler)
    else:
        server.set_app(app)
    try:
        flow.redirect_uri = f"http://localhost:{server.server_port}/"
        auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")
        print("Opening your browser to sign in to Google (read-only access to Gmail and Calendar).")
        print("If it doesn't open, copy this link into your browser:\n\n" + auth_url + "\n")
        if open_browser:
            webbrowser.open(auth_url, new=1, autoraise=True)
        server.timeout = 5
        deadline = time.monotonic() + timeout
        while "uri" not in result:
            if time.monotonic() > deadline:
                raise SignInRequired(
                    "Sign-in timed out: Google didn't send an answer within 5 minutes.\n"
                    "Run `python -m src.main login` again and finish the steps in the browser."
                )
            server.handle_request()
    finally:
        server.server_close()

    if result["error"]:
        hint = ""
        if result["error"] == "access_denied":
            hint = ("\nIf Google said 'Access blocked', add your Gmail address under Google Auth Platform -> "
                    "Audience -> Test users, then try again.")
        raise SignInRequired(f"Google sign-in was not completed ({result['error']}).{hint}")
    # oauthlib insists on https in the URL it checks, even for this local address.
    flow.fetch_token(authorization_response=result["uri"].replace("http://", "https://", 1))
    return flow.credentials


def _is_rate_limit(e: Exception) -> bool:
    status = getattr(getattr(e, "resp", None), "status", None)
    return status == 429 or (status == 403 and "rateLimitExceeded" in str(e))


def _is_auth_error(e: Exception) -> bool:
    from google.auth.exceptions import RefreshError

    if isinstance(e, RefreshError):
        return True
    status = getattr(getattr(e, "resp", None), "status", None)
    return status in (401,)


# --- turning Gmail's format into our Message objects -----------------------

def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", raw)
    raw = re.sub(r"<[^>]+>", " ", raw)
    text = html.unescape(raw)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def extract_body(payload: dict) -> str:
    plain, rich = [], []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            rich.append(_html_to_text(_decode(data)))
        for p in part.get("parts", []) or []:
            walk(p)

    walk(payload)
    body = "\n".join(plain) if plain else "\n".join(rich)
    return strip_quoted(body)


_QUOTE_START = re.compile(
    r"^(On .{5,200} wrote:|-{2,} ?Original Message ?-{2,}|From: .+\n(Sent|Date): .+)", re.MULTILINE
)


def strip_quoted(body: str) -> str:
    """Remove the copy of earlier emails that replies carry, so each message is only read once."""
    m = _QUOTE_START.search(body)
    if m and m.start() > 0:
        body = body[: m.start()]
    lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines).strip()


def parse_message(msg: dict, my_addresses: set[str]) -> Message:
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    sender = headers.get("from", "")
    sender_email = parseaddr(sender)[1].lower()
    sent = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, tz=timezone.utc)
    bulk = "list-unsubscribe" in headers or headers.get("precedence", "").lower() in ("bulk", "list", "junk")
    return Message(
        message_id=msg["id"],
        sender=sender,
        sender_email=sender_email,
        date=sent,
        body=extract_body(msg.get("payload", {})),
        to=headers.get("to", ""),
        from_me=sender_email in my_addresses or "SENT" in msg.get("labelIds", []),
        bulk=bulk,
    )


def parse_thread(raw: dict, my_addresses: set[str]) -> Thread:
    msgs = [
        parse_message(m, my_addresses)
        for m in raw.get("messages", [])
        if "DRAFT" not in m.get("labelIds", [])  # unsent drafts are not part of the conversation
    ]
    subject = ""
    for m in raw.get("messages", []):
        for h in m.get("payload", {}).get("headers", []):
            if h["name"].lower() == "subject":
                subject = h["value"]
                break
        if subject:
            break
    return Thread(thread_id=raw["id"], subject=subject, messages=sorted(msgs, key=lambda m: m.date))


def build_query(cfg: Config) -> str:
    terms = [f'"{c}"' for c in cfg.companies] + [f'"{k}"' for k in cfg.keywords]
    skip = "".join(f" -category:{c}" for c in cfg.gmail_skip_categories)
    return f"newer_than:{cfg.lookback_days}d -in:chats -in:drafts{skip} ({' OR '.join(terms)})"


# --- the read-only client -----------------------------------------------------

class GoogleSource:
    # Gmail limits how fast one user can make requests, so space them out and retry if told to slow down.
    MIN_SECONDS_BETWEEN_CALLS = 0.2
    RETRIES = 6

    def __init__(self, cfg: Config, gmail=None, calendar=None, creds=None, min_interval: float | None = None):
        self.cfg = cfg
        self.min_interval = self.MIN_SECONDS_BETWEEN_CALLS if min_interval is None else min_interval
        self._last_call = 0.0
        if gmail is None or calendar is None:
            from googleapiclient.discovery import build

            creds = creds or get_credentials(interactive=False)
            gmail = gmail or build("gmail", "v1", credentials=creds, cache_discovery=False)
            calendar = calendar or build("calendar", "v3", credentials=creds, cache_discovery=False)
        self.gmail = gmail
        self.calendar = calendar
        self._me: set[str] | None = None

    def _call(self, request):
        import time

        wait = self._last_call + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            # num_retries makes Google's library wait and retry on "rate limit exceeded" and server errors.
            return request.execute(num_retries=self.RETRIES)
        except Exception as e:  # noqa: BLE001
            if _is_auth_error(e):
                raise SignInRequired(SIGN_IN_AGAIN) from e
            if _is_rate_limit(e):
                from .extract import SetupProblem

                raise SetupProblem(
                    "Gmail asked the tool to slow down and kept saying no after several retries.\n"
                    "Wait a few minutes and run the command again. Nothing was changed in your Gmail."
                ) from e
            raise
        finally:
            self._last_call = time.monotonic()

    def my_addresses(self) -> set[str]:
        if self._me is None:
            profile = self._call(self.gmail.users().getProfile(userId="me"))
            self._me = {profile["emailAddress"].lower()}
            try:
                sendas = self._call(self.gmail.users().settings().sendAs().list(userId="me"))
                self._me |= {s["sendAsEmail"].lower() for s in sendas.get("sendAs", [])}
            except SignInRequired:
                raise
            except Exception:  # noqa: BLE001 - aliases are optional
                pass
        return self._me

    def list_thread_ids(self) -> list[str]:
        ids: list[str] = []
        page_token = None
        while True:
            resp = self._call(
                self.gmail.users().threads().list(
                    userId="me", q=build_query(self.cfg), maxResults=100, pageToken=page_token
                )
            )
            ids.extend(t["id"] for t in resp.get("threads", []))
            page_token = resp.get("nextPageToken")
            if not page_token or len(ids) >= self.cfg.max_emails_per_run:
                break
        return ids

    def fetch_threads(self) -> list[Thread]:
        """Newest threads first, stopping once max_emails_per_run messages have been read."""
        me = self.my_addresses()
        threads: list[Thread] = []
        total = 0
        for tid in self.list_thread_ids():
            raw = self._call(self.gmail.users().threads().get(userId="me", id=tid, format="full"))
            thread = parse_thread(raw, me)
            if not thread.messages:
                continue
            if total + len(thread.messages) > self.cfg.max_emails_per_run and threads:
                break
            total += len(thread.messages)
            threads.append(thread)
        return threads

    def fetch_events(self, now: datetime | None = None) -> list[CalendarEvent]:
        now = now or datetime.now(timezone.utc)
        resp = self._call(
            self.calendar.events().list(
                calendarId="primary",
                timeMin=now.isoformat(),
                timeMax=(now + timedelta(days=self.cfg.calendar_days_ahead)).isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=250,
            )
        )
        events = []
        for e in resp.get("items", []):
            start = e.get("start", {})
            if "dateTime" not in start:
                continue  # all-day events are not interviews
            ev = CalendarEvent(
                event_id=e["id"],
                summary=e.get("summary", ""),
                start=datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00")),
                end=datetime.fromisoformat(e["end"]["dateTime"].replace("Z", "+00:00")) if "dateTime" in e.get("end", {}) else None,
                description=e.get("description", "") or "",
                location=e.get("location", "") or "",
                meeting_link=e.get("hangoutLink", "") or "",
                attendees=[a.get("displayName") or a.get("email", "") for a in e.get("attendees", []) if not a.get("self")],
            )
            events.append(ev)
        return match_events(events, self.cfg)


def match_events(events: list[CalendarEvent], cfg: Config) -> list[CalendarEvent]:
    """Keep only events that name a tracked company, and tag each with that company."""
    matched = []
    for ev in events:
        company = find_company(ev.summary + "\n" + ev.description + "\n" + ev.location, cfg.companies)
        if company:
            ev.company = company
            matched.append(ev)
    return matched


def login() -> None:
    creds = get_credentials(interactive=True)
    print("Signed in to Google with read-only access to Gmail and Calendar.", file=sys.stderr)
    return creds
