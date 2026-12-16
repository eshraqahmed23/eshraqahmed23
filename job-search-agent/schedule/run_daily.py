"""What the Windows weekday schedule starts (with pythonw.exe, so no black window appears).

It works no matter which folder Windows starts it in: it finds the project from its own location.
Everything the run prints goes to logs/scheduled.log, then a notification appears.
"""
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from src.main import main  # noqa: E402

sys.exit(main(["scheduled"]))
