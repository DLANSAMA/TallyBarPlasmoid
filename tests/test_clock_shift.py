"""TALLYBAR_TEST_SHIFT_DAYS moves the whole test session's clock forward."""
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent


def test_session_clock_follows_the_shift_setting(tmp_path):
    """The kernel stamps a new file with the real clock; time.time() carries the shift."""
    probe = tmp_path / "probe"
    probe.write_text("x")
    shifted_days = (time.time() - probe.stat().st_mtime) / 86400
    expected = float(os.environ.get("TALLYBAR_TEST_SHIFT_DAYS") or 0)
    assert abs(shifted_days - expected) < 0.01


def test_clock_shift_setting_moves_the_session_clock():
    env = {**os.environ, "TALLYBAR_TEST_SHIFT_DAYS": "40"}
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/test_clock_shift.py::test_session_clock_follows_the_shift_setting"],
        cwd=_REPO, env=env, capture_output=True, text=True, timeout=25)
    assert out.returncode == 0, out.stdout + out.stderr
