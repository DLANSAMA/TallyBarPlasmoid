#!/usr/bin/env python3
"""Capture a provider's RAW usage response, scrubbed, so a parser can be written against it.

The problem this solves: TallyBar can't support a provider until someone has seen
what that provider actually returns, and the maintainer will never hold a
subscription to every AI coding tool. This makes a capture cheap enough that
anyone with an account — free tier included — can produce one in a few seconds
and attach it to an issue.

    python3 tools/capture_provider.py copilot
    python3 tools/capture_provider.py cursor --out /tmp/cursor.json

It reads the credential the tool already stored locally, makes ONE request, scrubs
the response through the applet's own ``scrub_credentials``, and writes it to a
local 0600 file. It never uploads anything, never writes outside the path you
give it, and never touches the provider's own files.

WHY THIS EXISTS SEPARATELY FROM backend.py: it captures a single raw, scrubbed
provider payload on demand for diagnosing schema drift or prototyping new probes
(including providers already wired into backend.py such as copilot and cursor).

Both endpoints below are UNOFFICIAL — reverse-engineered from the vendors' own
editor clients and documented by third-party projects. They are what the vendor's
UI calls, not a supported API, and they can change without notice. That is
precisely why a capture is worth more than a guess.

Scrubbing is best-effort. READ THE FILE BEFORE YOU SHARE IT.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                       / "io.github.dlansama.tallybar" / "contents" / "code"))
from http_helpers import (  # noqa: E402
    MAX_JSON_BODY_BYTES,
    MAX_JSON_ERROR_BYTES,
    _RefuseRedirects,
    _require_https,
    scrub_credentials,
)
from io_helpers import atomic_write_text  # noqa: E402
from providers.copilot import discover_copilot_tokens  # noqa: E402

TIMEOUT = 20.0


def _copilot_token() -> tuple[str | None, str]:
    """Copilot's editor plugins store an oauth_token per host. Returns (token, where)."""
    candidates = [
        Path.home() / ".config" / "github-copilot" / "apps.json",
        Path.home() / ".config" / "github-copilot" / "hosts.json",
        Path.home() / ".copilot" / "config.json",
    ]
    for path in candidates:
        tokens = discover_copilot_tokens((path,))
        if tokens:
            return tokens[0], str(path)
    return None, " / ".join(str(c) for c in candidates)


def _read_bytes_nofollow(path: Path) -> bytes:
    """Read a regular file without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    try:
        with os.fdopen(fd, "rb") as handle:
            return handle.read()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _cursor_token() -> tuple[str | None, str]:
    """Cursor keeps a JWT in its VS Code-style globalStorage SQLite DB."""
    db = Path.home() / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    if not db.is_file() or db.is_symlink():
        return None, str(db)
    # Copy before reading: the DB is live and we must not fight Cursor for the lock
    # (including any -wal/-shm sidecars so uncommitted WAL writes stay visible).
    with tempfile.TemporaryDirectory(prefix="tallybar-capture-") as tmp:
        os.chmod(tmp, 0o700)
        copy = Path(tmp) / "state.vscdb"
        try:
            copy.write_bytes(_read_bytes_nofollow(db))
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{db}{suffix}")
                if sidecar.is_file() and not sidecar.is_symlink():
                    (Path(tmp) / f"state.vscdb{suffix}").write_bytes(_read_bytes_nofollow(sidecar))
        except OSError as exc:
            return None, f"{db} (copy error: {exc})"
        try:
            con = sqlite3.connect(f"file:{urllib.parse.quote(str(copy))}?mode=ro", uri=True)
            try:
                con.execute("PRAGMA busy_timeout = 3000")
                row = con.execute(
                    "SELECT value FROM ItemTable WHERE key = ?", ("cursorAuth/accessToken",)
                ).fetchone()
            finally:
                con.close()
        except sqlite3.Error as exc:
            return None, f"{db} (sqlite error: {exc})"
    if not row or not row[0]:
        return None, f"{db} (no cursorAuth/accessToken row — signed out?)"
    token = row[0]
    return (token.decode("utf-8", "replace") if isinstance(token, bytes) else str(token)), str(db)


def _request(url: str, headers: dict[str, str], body: bytes | None = None) -> dict[str, Any]:
    try:
        _require_https(url)
        req = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST" if body is not None else "GET")
        opener = urllib.request.build_opener(_RefuseRedirects())
        with opener.open(req, timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_JSON_BODY_BYTES).decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_JSON_ERROR_BYTES).decode("utf-8", "replace") if exc.fp else ""
        status = exc.code
    except Exception as exc:
        return {"error": scrub_credentials(f"{exc.__class__.__name__}: {exc}")}
    try:
        parsed: Any = json.loads(raw)
    except Exception:
        parsed = raw[:4000]
    return {"httpStatus": status, "body": parsed}


def probe_copilot(token: str) -> dict[str, Any]:
    url = "https://api.github.com/copilot_internal/user"
    headers = {
        "authorization": f"token {token}",
        "accept": "application/json",
        "editor-version": "vscode/1.95.0",
        "editor-plugin-version": "copilot-chat/0.26.7",
        "user-agent": "GitHubCopilotChat/0.26.7",
        "x-github-api-version": "2025-04-01",
    }
    out = _request(url, headers)
    out["request"] = {"method": "GET", "url": url,
                      "headers": {k: ("<redacted>" if k == "authorization" else v)
                                  for k, v in headers.items()}}
    return out


def probe_cursor(token: str) -> dict[str, Any]:
    url = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
    headers = {"authorization": f"Bearer {token}", "content-type": "application/json"}
    out = _request(url, headers, body=b"{}")
    out["request"] = {"method": "POST", "url": url, "body": "{}",
                      "headers": {k: ("<redacted>" if k == "authorization" else v)
                                  for k, v in headers.items()}}
    return out


PROBES = {
    "copilot": (_copilot_token, probe_copilot,
                "Sign in to GitHub Copilot in VS Code / your editor (Copilot Free is enough)."),
    "cursor": (_cursor_token, probe_cursor,
               "Install Cursor and sign in (the free Hobby plan is enough; no card needed)."),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("provider", choices=sorted(PROBES))
    ap.add_argument("--out", help="where to write the capture (default: ./capture-<provider>.json)")
    ap.add_argument("--print", action="store_true", dest="to_stdout",
                    help="also print the capture to stdout")
    args = ap.parse_args(argv)

    find_token, probe, how_to_get_it = PROBES[args.provider]
    token, where = find_token()
    if not token:
        print(f"No {args.provider} credential found.\n  looked in: {where}\n  {how_to_get_it}",
              file=sys.stderr)
        return 2

    result = probe(token)
    result["provider"] = args.provider
    result["credentialSource"] = where

    # Scrub the whole document, not just known fields: these responses carry ids,
    # emails and tokens we have not catalogued.
    text = scrub_credentials(json.dumps(result, indent=2, sort_keys=True))

    out = Path(args.out) if args.out else Path(f"capture-{args.provider}.json")
    if out.is_symlink():
        print(f"Refusing to write to symlink: {out}", file=sys.stderr)
        return 1
    atomic_write_text(out, text + "\n", lock_parent=False)

    print(f"Wrote {out} (0600).")
    print("Scrubbing is best-effort — READ IT before sharing.")
    if args.to_stdout:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
