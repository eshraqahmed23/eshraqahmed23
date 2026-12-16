"""Stage 4 'done when': the real AI is right on at least 11 of 12 fake threads.

Skipped unless you ask for it, because it needs a real AI (Ollama running, or an API key) and takes minutes:
    LIVE_EVAL=1 python -m pytest tests/test_live_eval.py -s
or simply:
    python -m src.main eval
"""

import os

import pytest

pytestmark = pytest.mark.live


@pytest.mark.skipif(not os.environ.get("LIVE_EVAL"), reason="set LIVE_EVAL=1 to run the real AI")
def test_real_ai_scores_at_least_11_of_12(cfg):
    from src.config import load_env
    from src.main import cmd_eval

    load_env()
    assert cmd_eval(cfg) == 0
