"""Stage 4 'done when': the real model is right on at least 11 of 12 fake threads.

Skipped unless ANTHROPIC_API_KEY is set. Run it with:
    python -m pytest tests/test_live_eval.py -m live -s
or simply:
    python -m src.main eval
"""

import os

import pytest

pytestmark = pytest.mark.live


@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY in .env")
def test_real_model_scores_at_least_11_of_12(cfg):
    from src.main import cmd_eval

    assert cmd_eval(cfg) == 0
