#!/usr/bin/env python3
"""Compatibility wrapper for repo-clone users of Claude Code's statusLine capture.

The implementation now ships inside the plasmoid at
``io.github.dlansama.tallybar/contents/code/claude_statusline.py`` so release
installs include it without cloning this repository. This wrapper delegates all
arguments (including ``--chain``) and stdin directly to that module.
"""

from __future__ import annotations

import sys
from pathlib import Path

_CODE_DIR = Path(__file__).resolve().parents[2] / "io.github.dlansama.tallybar" / "contents" / "code"
if str(_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(_CODE_DIR))


def main(argv: list[str] | None = None) -> int:
    import claude_statusline
    return claude_statusline.main(argv)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        print("TallyBar")
        raise SystemExit(0)
