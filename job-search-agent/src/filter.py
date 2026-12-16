"""Drop newsletters, job alerts and unrelated mail before anything reaches the model.

Plain keyword rules, no AI. A thread is kept when:
  * a configured company name appears in the sender, subject or body, or
  * a keyword appears in the subject,
and it is not from an excluded sender, a job-board alert, or a newsletter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Config
from .models import Thread

# Senders that only ever send job alerts or marketing.
ALERT_SENDER_PATTERNS = [
    r"jobalerts?", r"job-alerts?", r"jobs-noreply", r"newsletter", r"digest", r"marketing",
    r"@(.+\.)?linkedin\.com$", r"@(.+\.)?indeed\.com$", r"@(.+\.)?glassdoor\.com$",
    r"@(.+\.)?ziprecruiter\.com$", r"@(.+\.)?monster\.com$", r"@(.+\.)?joinhandshake\.com$",
    r"@(.+\.)?simplyhired\.com$", r"@(.+\.)?dice\.com$",
]
ALERT_SUBJECT_PATTERNS = [
    r"job alert", r"jobs? for you", r"new jobs", r"jobs weekly", r"weekly digest", r"newsletter",
    r"recommended jobs", r"jobs you may be interested", r"is hiring", r"\d+\+? new .*jobs",
    r"top .* jobs", r"webinar",
]


@dataclass
class FilterResult:
    thread: Thread
    keep: bool
    reason: str


def _word_in(needle: str, haystack: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(needle.lower()) + r"(?![A-Za-z0-9])", haystack.lower()) is not None


def find_company(text: str, companies: list[str]) -> str | None:
    for c in sorted(companies, key=len, reverse=True):
        if _word_in(c, text):
            return c
    return None


def classify(thread: Thread, cfg: Config) -> FilterResult:
    senders = [m.sender_email.lower() for m in thread.messages if not m.from_me]
    i_wrote = any(m.from_me for m in thread.messages)

    for s in senders:
        if any(ex and ex in s for ex in cfg.exclude_senders):
            return FilterResult(thread, False, f"excluded sender {s}")

    if not i_wrote:
        if senders and all(any(re.search(p, s) for p in ALERT_SENDER_PATTERNS) for s in senders):
            return FilterResult(thread, False, "job alert or newsletter sender")
        if any(re.search(p, thread.subject.lower()) for p in ALERT_SUBJECT_PATTERNS):
            return FilterResult(thread, False, "looks like a job alert or newsletter")
        if all(m.bulk for m in thread.messages):
            # Bulk mail (has an unsubscribe header) is only kept if it names a company in the subject,
            # e.g. an automated "Your application to CBRE" confirmation.
            if not find_company(thread.subject, cfg.companies):
                return FilterResult(thread, False, "bulk mail that doesn't name a tracked company")

    header_text = thread.subject + "\n" + "\n".join(m.sender for m in thread.messages)
    body_text = "\n".join(m.body for m in thread.messages)
    company = find_company(header_text + "\n" + body_text, cfg.companies)
    if company:
        return FilterResult(thread, True, f"mentions {company}")
    for kw in cfg.keywords:
        if _word_in(kw, thread.subject):
            return FilterResult(thread, True, f"subject mentions '{kw}'")
    return FilterResult(thread, False, "no tracked company or keyword")


def filter_threads(threads: list[Thread], cfg: Config) -> tuple[list[Thread], list[FilterResult]]:
    results = [classify(t, cfg) for t in threads]
    return [r.thread for r in results if r.keep], results
