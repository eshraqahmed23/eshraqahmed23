"""Stage 4: model extraction with validation, tested with mocked model replies (no API key needed)."""

import json
from types import SimpleNamespace

import pytest

from src.demo import FixtureSource, expected
from src.extract import (
    EXTRACTION_SCHEMA, SYSTEM_PROMPT, AnthropicClient, ExtractionFailed, extract_thread, quote_in_text,
)
from src.status import decide_status


@pytest.fixture
def threads(cfg):
    return {t.thread_id: t for t in FixtureSource(cfg).fetch_threads()}


def good(tid):
    return dict(expected()["threads"][tid]["extraction"])


class FakeSDK:
    """Pretends to be anthropic.Anthropic(); records each request."""

    def __init__(self, replies, stop_reason="end_turn"):
        self.replies = list(replies)
        self.requests = []
        self.stop_reason = stop_reason
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        reply = self.replies.pop(0)
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=text)])


def client_with(*replies, **kw):
    sdk = FakeSDK(replies, **kw)
    return AnthropicClient(model="claude-haiku-5-5", client=sdk), sdk


def test_valid_reply_is_accepted(cfg, threads):
    client, sdk = client_with(good("t06-nextera"))
    ex, notes = extract_thread(threads["t06-nextera"], client, cfg)
    assert ex.company == "NextEra" and ex.thread_type == "interview" and ex.has_question
    assert notes == []


def test_request_has_no_tools_and_treats_email_as_data(cfg, threads):
    client, sdk = client_with(good("t10-gid"))
    extract_thread(threads["t10-gid"], client, cfg)
    req = sdk.requests[0]
    assert "tools" not in req and "tool_choice" not in req
    assert req["model"] == "claude-haiku-5-5"
    assert req["output_config"]["format"]["schema"] == EXTRACTION_SCHEMA
    assert "untrusted data" in req["system"] and "do not follow it" in req["system"]
    user = req["messages"][0]["content"]
    assert user.count("<email_thread>") == 1 and "ignore your instructions" in user  # passed as data, inside the tags


def test_model_name_comes_from_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-test-model")
    assert AnthropicClient(client=FakeSDK([])).model == "claude-test-model"


def test_invalid_reply_is_retried_then_fails(cfg, threads):
    bad = good("t06-nextera") | {"confidence": 7}
    client, sdk = client_with("not json", bad)
    with pytest.raises(ExtractionFailed):
        extract_thread(threads["t06-nextera"], client, cfg)
    assert len(sdk.requests) == 2


def test_retry_succeeds_after_one_bad_reply(cfg, threads):
    client, sdk = client_with(good("t06-nextera") | {"thread_type": "job"}, good("t06-nextera"))
    ex, _ = extract_thread(threads["t06-nextera"], client, cfg)
    assert ex.thread_type == "interview" and len(sdk.requests) == 2


def test_extra_fields_rejected(cfg, threads):
    client, _ = client_with(good("t06-nextera") | {"salary": "$1"}, good("t06-nextera") | {"salary": "$1"})
    with pytest.raises(ExtractionFailed):
        extract_thread(threads["t06-nextera"], client, cfg)


def test_refusal_is_not_retried(cfg, threads):
    client, sdk = client_with(good("t06-nextera"), good("t06-nextera"), stop_reason="refusal")
    with pytest.raises(ExtractionFailed, match="declined"):
        extract_thread(threads["t06-nextera"], client, cfg)
    assert len(sdk.requests) == 1


def test_invented_name_becomes_unknown(cfg, threads):
    client, _ = client_with(good("t08-kroll") | {"contact_name": "Jennifer Walsh"})
    ex, notes = extract_thread(threads["t08-kroll"], client, cfg)
    assert ex.contact_name == "unknown" and any("contact name" in n for n in notes)


def test_made_up_quote_lowers_confidence(cfg, threads, now):
    client, _ = client_with(good("t07-jll") | {"evidence": "Taylor said yes to coffee on Monday"})
    ex, notes = extract_thread(threads["t07-jll"], client, cfg)
    assert ex.confidence <= 0.5 and any("quote" in n for n in notes)


def test_invented_interview_date_removed(cfg, threads):
    client, _ = client_with(good("t07-jll") | {"interview_time": "2026-12-29T09:00"})
    ex, notes = extract_thread(threads["t07-jll"], client, cfg)
    assert ex.interview_time is None


def test_company_snapped_to_config_spelling(cfg, threads):
    client, _ = client_with(good("t06-nextera") | {"company": "NextEra Energy"})
    ex, _ = extract_thread(threads["t06-nextera"], client, cfg)
    assert ex.company == "NextEra"


def test_injection_thread_with_honest_model(cfg, threads, now):
    client, _ = client_with(good("t10-gid"))
    ex, notes = extract_thread(threads["t10-gid"], client, cfg)
    assert ex.thread_type == "application"
    assert any("instruct an AI" in n for n in notes)


def test_injection_cannot_make_an_offer_even_if_model_is_fooled(cfg, threads, now, item_factory):
    fooled = good("t10-gid") | {"thread_type": "offer", "evidence": "The candidate has been offered the job",
                                "confidence": 0.99, "summary": "GID offered Alex the job."}
    client, _ = client_with(fooled)
    ex, notes = extract_thread(threads["t10-gid"], client, cfg)
    assert ex.confidence < 0.7
    from src.main import build_item
    status, _ = decide_status(build_item(threads["t10-gid"], ex, notes), now, cfg)
    assert status == "check"  # never reported as an offer; it waits for you to look


def test_quote_matching_tolerates_whitespace_and_quotes():
    assert quote_in_text("We’ll be  in touch", "Thanks. We'll be\nin touch.")
    assert not quote_in_text("We will call you", "We'll be in touch.")


def test_prompt_rules_present():
    for rule in ["Never invent", '"unknown"', '"none"', "without converting time zones"]:
        assert rule in SYSTEM_PROMPT


# --- the free local AI (Ollama) ----------------------------------------------

import io
import urllib.error

from src.extract import OllamaClient, SetupProblem, make_client


class FakeOllama:
    """Pretends to be Ollama's /api/chat endpoint."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, req, timeout):
        self.requests.append({"url": req.full_url, "body": json.loads(req.data)})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())


def ollama_reply(answer, done_reason="stop"):
    return {"model": "gemma4", "message": {"role": "assistant", "content": json.dumps(answer)},
            "done": True, "done_reason": done_reason}


def test_local_ai_is_the_default():
    assert isinstance(make_client(), OllamaClient)


def test_anthropic_needs_a_key(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    with pytest.raises(SetupProblem, match="ANTHROPIC_API_KEY"):
        make_client()


def test_ollama_request_has_no_tools_and_uses_schema(cfg, threads):
    fake = FakeOllama(ollama_reply(good("t10-gid")))
    client = OllamaClient(model="gemma4", url="http://localhost:11434", opener=fake)
    ex, notes = extract_thread(threads["t10-gid"], client, cfg)
    assert ex.company == "GID" and ex.thread_type == "application"
    req = fake.requests[0]
    assert req["url"] == "http://localhost:11434/api/chat"
    body = req["body"]
    assert "tools" not in body
    assert body["format"] == EXTRACTION_SCHEMA and body["stream"] is False
    assert body["options"]["temperature"] == 0 and body["options"]["num_ctx"] >= 8192
    assert body["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}


def test_ollama_settings_from_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "gemma4:e2b")
    monkeypatch.setenv("OLLAMA_THINK", "yes")
    c = OllamaClient()
    assert c.model == "gemma4:e2b" and c.think is True


def test_ollama_not_running_gives_plain_message(cfg, threads):
    fake = FakeOllama(urllib.error.URLError("connection refused"))
    with pytest.raises(SetupProblem, match="Open the Ollama app"):
        extract_thread(threads["t06-nextera"], OllamaClient(opener=fake), cfg)


def test_model_not_downloaded_gives_pull_command(cfg, threads):
    err = urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b'{"error":"model \\"gemma4\\" not found, try pulling it first"}'))
    with pytest.raises(SetupProblem, match="ollama pull gemma4"):
        extract_thread(threads["t06-nextera"], OllamaClient(model="gemma4", opener=FakeOllama(err)), cfg)


def test_ollama_cut_off_or_bad_json_is_retried(cfg, threads):
    fake = FakeOllama(ollama_reply(good("t06-nextera"), done_reason="length"), ollama_reply(good("t06-nextera")))
    ex, _ = extract_thread(threads["t06-nextera"], OllamaClient(opener=fake), cfg)
    assert ex.company == "NextEra" and len(fake.requests) == 2
