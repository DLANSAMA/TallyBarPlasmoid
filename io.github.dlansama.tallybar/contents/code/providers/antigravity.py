"""Antigravity provider: local language server, Cloud Code API and token-ledger capture."""
from __future__ import annotations

import dataclasses
import datetime as dt
import functools
import glob
import http.client
import io
import json
import os
import queue
import re
import shutil
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from accounting import (
    antigravity_credit_state,
    antigravity_tier,
    now_iso,
)
from http_helpers import HttpsKeepAliveSession, _RefuseRedirects, _verified_ssl_context, scrub_credentials
from io_helpers import atomic_write_text, clamp_to_deadline, deadline_passed
from tlspin import CertPinError, pem_cert_fingerprints_in_file, verify_cert_fingerprint
from parsers import (
    antigravity_model_entries,
    parse_antigravity_limits,
    parse_antigravity_quota_summary,
)


# Host suffixes that receive an Authorization: Bearer header or the OAuth refresh-token body.
# A 3xx from any matching host is treated as an attack/misconfig, never followed. The match is
# a plain endswith, so the channel-prefixed Cloud Code hosts (daily-cloudcode-pa, ...) are
# covered; over-blocking only turns a redirect into an HTTPError.
_CREDENTIALED_GOOGLE_HOSTS = ("oauth2.googleapis.com", "cloudcode-pa.googleapis.com")


def _is_credentialed_google_host(host: str) -> bool:
    """True for a host that receives Google OAuth/Cloud-Code credentials, so a 3xx from it
    must not be followed (the redirect would copy the credential cross-origin)."""
    return bool(host) and host.endswith(_CREDENTIALED_GOOGLE_HOSTS)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse to follow 3xx on credentialed Google calls.

    CPython's default HTTPRedirectHandler copies ALL request headers — including the
    Authorization: Bearer / refresh-token body — onto a cross-origin redirect target with no
    same-origin check. The credentialed Google endpoints never legitimately redirect, so for a
    request whose host is one of them we return None: urllib then raises the 3xx as an HTTPError
    (which flows into the existing scrubbed error handling) rather than leaking the credential to
    the redirect Location. Non-credentialed hosts (pricing catalog on raw.githubusercontent, the
    local language server) keep normal redirect following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urllib.parse.urlsplit(req.full_url).hostname or "").lower()
        if _is_credentialed_google_host(host):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Installed on first credentialed Google request as the process-wide default opener so plain
# urllib.request.urlopen refuses redirects for those hosts only. build_opener with just the
# redirect handler keeps CPython's default HTTPSHandler / verifying TLS context — verification
# is NOT dropped. Installing globally (rather than calling opener.open directly) preserves the
# urllib.request.urlopen mocking seam the tests rely on, and deferring build_opener keeps module
# import off the fast CLI path.
_no_redirect_opener: urllib.request.OpenerDirector | None = None


def _ensure_no_redirect_opener() -> urllib.request.OpenerDirector:
    global _no_redirect_opener
    if _no_redirect_opener is None:
        opener = urllib.request.build_opener(_NoRedirectHandler())
        urllib.request.install_opener(opener)
        _no_redirect_opener = opener
    return _no_redirect_opener


def __getattr__(name: str) -> Any:
    if name == "_NO_REDIRECT_OPENER":
        return _ensure_no_redirect_opener()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


ANTIGRAVITY_MODEL_LABELS = ("Gemini", "Others")
ANTIGRAVITY_REMOTE_BASE_URL = "https://cloudcode-pa.googleapis.com"
ANTIGRAVITY_CLOUDCODE_LOG_DIR = Path.home() / ".gemini" / "antigravity-cli" / "log"
# agy CSRF tokens recovered from the commands agy runs, keyed by agy pid + process start time (see _find_agy_csrf_token).
ANTIGRAVITY_CLI_SESSIONS_PATH = Path.home() / ".tallybar" / "antigravity" / "cli_sessions.json"
_ANTIGRAVITY_CLOUDCODE_HOST_RE = re.compile(r"https://([A-Za-z0-9.-]*cloudcode-pa\.googleapis\.com)")
ANTIGRAVITY_BINARY_SCAN_CHUNK_BYTES = 10 * 1024 * 1024  # 10 MiB window when scanning the language-server binary for OAuth client pairs
ANTIGRAVITY_BINARY_SCAN_OVERLAP_BYTES = 1024  # carry-over so an OAuth id/secret split across two read chunks is still matched




_SAFE_APP_DATA_DIR_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_DAEMON_FILE_MAX_BYTES = 16_384


def _cmdline_flag_value(args: list[str], flag: str) -> str:
    prefix = f"{flag}="
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(prefix):
            return arg[len(prefix):]
    return ""


def _cmdline_has_flag(args: list[str], flag: str) -> bool:
    prefix = f"{flag}="
    return any(arg == flag or arg.startswith(prefix) for arg in args)


def _valid_tcp_port(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535:
        return value
    return None


def _safe_antigravity_app_dir(name: str) -> bool:
    return (
        bool(name)
        and name not in (".", "..")
        and bool(_SAFE_APP_DATA_DIR_RE.fullmatch(name))
        and "antigravity" in name.lower()
    )


def _daemon_dirs_for_lookup(root: Path, app_data_dir: str | None) -> list[Path]:
    # When --app_data_dir was passed on cmdline, stay strictly inside that directory (never
    # widen an invalid or traversal value). Only when the flag is absent altogether scan
    # direct safe antigravity* children of ~/.gemini.
    if app_data_dir is not None:
        app_dir = app_data_dir.strip()
        return [root / app_dir / "daemon"] if _safe_antigravity_app_dir(app_dir) else []
    dirs: list[Path] = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                if not _safe_antigravity_app_dir(entry.name):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                dirs.append(Path(entry.path) / "daemon")
    except OSError:
        return []
    return dirs


def _find_ls_daemon_auth(
    pid: int,
    app_data_dir: str | None,
    fallback_scheme: str,
    gemini_dir: Path | None = None,
) -> tuple[str, str, list[tuple[str, int]]] | None:
    """Read CSRF token, preferred scheme, and explicit ``(scheme, port)`` targets for ``pid``
    from ``~/.gemini/<app_data_dir>/daemon/*.json``.

    Antigravity 2.35+ keeps ``csrfToken`` off ``language_server``'s cmdline and writes a 0600
    discovery JSON file per server under its ``daemon/`` directory instead.
    → tests/test_antigravity_hardening.py::test_parse_language_server_reads_daemon_discovery_file
    """
    root = gemini_dir if gemini_dir is not None else (Path.home() / ".gemini")
    candidates: list[tuple[int, str]] = []
    for daemon_dir in _daemon_dirs_for_lookup(root, app_data_dir):
        try:
            with os.scandir(daemon_dir) as it:
                for entry in it:
                    if not entry.name.endswith(".json"):
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                    except OSError:
                        continue
                    candidates.append((mtime_ns, entry.path))
        except OSError:
            continue

    my_uid = os.getuid()
    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, path in candidates:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            with os.fdopen(fd, "rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != my_uid:
                    continue
                raw = fh.read(_DAEMON_FILE_MAX_BYTES)
        except OSError:
            continue
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        file_pid = data.get("pid")
        if not isinstance(file_pid, int) or isinstance(file_pid, bool) or file_pid != pid:
            continue
        csrf = data.get("csrfToken")
        if not isinstance(csrf, str) or not csrf.strip():
            continue
        https_port = _valid_tcp_port(data.get("httpsPort"))
        http_port = _valid_tcp_port(data.get("httpPort"))
        endpoints: list[tuple[str, int]] = []
        if https_port is not None:
            endpoints.append(("https", https_port))
        if http_port is not None:
            endpoints.append(("http", http_port))
        scheme = endpoints[0][0] if endpoints else fallback_scheme
        return csrf.strip(), scheme, endpoints
    return None


def _parse_language_server_cmdline(
    cmd_str: str,
    args: list[str],
    pid: int | None = None,
) -> tuple[str, str] | None:
    """If a process cmdline is an Antigravity language server, return its (csrf_token, scheme)."""
    if "language_server" not in cmd_str or "antigravity" not in cmd_str.lower():
        return None
    has_app_dir = _cmdline_has_flag(args, "--app_data_dir")
    scheme = "https" if "--https_server_port" in cmd_str else "http"
    token = _cmdline_flag_value(args, "--csrf_token").strip()
    if token:
        if not has_app_dir:
            return None
        return token, scheme
    if pid is None:
        return None
    app_data_dir = _cmdline_flag_value(args, "--app_data_dir") if has_app_dir else None
    found = _find_ls_daemon_auth(pid, app_data_dir, scheme)
    if found is None:
        return None
    csrf, resolved_scheme, endpoints = found
    if endpoints:
        _daemon_endpoints[pid] = endpoints
    return csrf, resolved_scheme


def _parse_agy_cmdline(args: list[str], pid: int | None = None) -> tuple[str, str] | None:
    """If a process cmdline is the Antigravity CLI (``agy``), return ``(csrf_token, "http")``.

    The CLI runs an *in-process* server on loopback that speaks the same Connect-RPC API
    as the Desktop/IDE language servers (plain http on one of its listening ports). agy
    1.2.x guards it with a CSRF token — without the header every call fails 401 "missing
    CSRF token" — but, unlike a language server, puts it nowhere on its cmdline:
    ``_find_agy_csrf_token(pid)`` recovers it. With no pid, or when it can't be found,
    the token is empty and the POST helpers omit the header (what older, token-less agy
    builds accepted). Without this, CLI sessions are invisible to the RPC harvest —
    agy's cmdline is just ``agy``, which fails the language-server gate above.
    """
    if not args or os.path.basename(args[0] or "") != "agy":
        return None
    return (_find_agy_csrf_token(pid) if pid is not None else ""), "http"


def _find_agy_csrf_token(agy_pid: int, proc_root: str = "/proc") -> str:
    """agy's loopback CSRF token, or "" when it can't be recovered.

    agy keeps the token off its cmdline and out of its own environment, and hands it as
    ``ANTIGRAVITY_CSRF_TOKEN`` only to the commands its agent runs (shells, scripts — not
    its statusLine command, not its MCP servers; checked against agy 1.2.14). So the token
    is readable only while agy is running a command. The first refresh that catches one
    records the token under agy's pid and process start time in
    ``ANTIGRAVITY_CLI_SESSIONS_PATH`` (0600), and later refreshes reuse it for as long as
    that agy process lives. Each agy serves its own token, so another process's record is
    never used.
    """
    start = _proc_start_time(agy_pid, proc_root)
    if start is None:
        return ""
    sessions = _load_agy_sessions()
    entry = sessions.get(str(agy_pid))
    if isinstance(entry, dict) and entry.get("start") == start:
        token = entry.get("csrf_token")
        if isinstance(token, str) and token:
            return token
    found = _agy_descendant_env(agy_pid, proc_root)
    if not found:
        return ""
    token, address = found
    live = {pid: rec for pid, rec in sessions.items()
            if pid.isdigit() and isinstance(rec, dict)
            and rec.get("start") is not None and rec.get("start") == _proc_start_time(int(pid), proc_root)}
    live[str(agy_pid)] = {"csrf_token": token, "address": address, "start": start,
                          "updated_at": now_iso()}
    try:
        atomic_write_text(ANTIGRAVITY_CLI_SESSIONS_PATH, json.dumps({"sessions": live}))
    except OSError:
        pass  # best-effort: the token is still used for this refresh
    return token


def _load_agy_sessions() -> dict[str, Any]:
    try:
        data = json.loads(ANTIGRAVITY_CLI_SESSIONS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    sessions = data.get("sessions") if isinstance(data, dict) else None
    return sessions if isinstance(sessions, dict) else {}


def _proc_stat_fields(pid: int | str, proc_root: str = "/proc") -> list[str] | None:
    """``/proc/<pid>/stat`` fields from ``state`` (field 3) on; the comm before them may hold
    spaces and parentheses, so split after its LAST ``)``."""
    try:
        with open(f"{proc_root}/{pid}/stat", "rb") as fh:
            return fh.read().rsplit(b")", 1)[1].decode("ascii", "replace").split()
    except (OSError, IndexError):
        return None


def _proc_start_time(pid: int, proc_root: str = "/proc") -> str | None:
    """The process start time (stat field 22), which tells a live pid from a reused one."""
    fields = _proc_stat_fields(pid, proc_root)
    return fields[19] if fields and len(fields) > 19 else None


def _proc_start_epoch(pid: int, proc_root: str = "/proc") -> float | None:
    """Unix time the process started: its stat start time (clock ticks after boot) plus the
    boot time in ``/proc/stat``. ``None`` when either can't be read."""
    ticks = _proc_start_time(pid, proc_root)
    try:
        with open(f"{proc_root}/stat", "rb") as fh:
            btime = next(int(line.split()[1]) for line in fh if line.startswith(b"btime "))
        return btime + int(ticks or "") / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, StopIteration, IndexError):
        return None


def _agy_descendant_env(agy_pid: int, proc_root: str = "/proc") -> tuple[str, str] | None:
    """``(ANTIGRAVITY_CSRF_TOKEN, ANTIGRAVITY_LS_ADDRESS)`` from the environment of any
    current-user process descended from ``agy_pid`` (tool commands often run a level or two
    below it, under a shell), or None."""
    try:
        names = [n for n in os.listdir(proc_root) if n.isdigit()]
    except OSError:
        return None
    my_uid = os.getuid()
    parent: dict[str, str] = {}
    for name in names:
        try:
            if os.stat(f"{proc_root}/{name}").st_uid != my_uid:
                continue
        except OSError:
            continue
        fields = _proc_stat_fields(name, proc_root)
        if fields and len(fields) > 1:
            parent[name] = fields[1]
    target = str(agy_pid)
    for name in parent:
        node, hops = parent.get(name), 0
        while node is not None and node != target and hops < 16:
            node, hops = parent.get(node), hops + 1
        if node != target:
            continue
        try:
            with open(f"{proc_root}/{name}/environ", "rb") as fh:
                env = dict(v.split(b"=", 1) for v in fh.read().split(b"\0") if b"=" in v)
        except OSError:
            continue
        token = env.get(b"ANTIGRAVITY_CSRF_TOKEN", b"").decode("utf-8", "replace")
        if token:
            return token, env.get(b"ANTIGRAVITY_LS_ADDRESS", b"").decode("utf-8", "replace")
    return None


# One-shot-process scan memo. The backend runs as `python3 backend.py --once` and exits,
# so the set of running Antigravity language servers cannot change within a single run —
# scanning /proc twice per refresh (once for GetUserStatus / account status via
# find_antigravity_process, once for the RPC token harvest in collect_antigravity_rpc_usage)
# is pure duplicated work. Cache the first scan for the life of THIS process only. SAFE ONLY
# because the backend is one-shot: do NOT reuse this memo in a long-lived/daemon context,
# where processes come and go and a cached list would go stale.
_process_scan_cache: list[tuple[int, str, str]] | None = None
# Explicit (scheme, port) pairs reported by daemon discovery JSON files for this one-shot run,
# tried before falling back to antigravity_ports(pid). Cleared with _process_scan_cache.
_daemon_endpoints: dict[int, list[tuple[str, int]]] = {}


def find_antigravity_processes() -> list[tuple[int, str, str]]:
    """Every running Antigravity language server as ``(pid, csrf_token, scheme)``, scanned at
    most once per backend process (memoized in ``_process_scan_cache`` — see its note)."""
    global _process_scan_cache
    if _process_scan_cache is None:
        _process_scan_cache = _scan_antigravity_processes()
    return _process_scan_cache


def _reset_process_scan_cache() -> None:
    """Drop the one-shot scan memo so the next call re-scans. Test hook only — the real
    one-shot backend never needs it (the process exits after a single refresh)."""
    global _process_scan_cache, _ls_cert_pins_cache
    _process_scan_cache = None
    _daemon_endpoints.clear()
    with _ls_cert_pins_lock:
        _ls_cert_pins_cache = None


def _owned_by_current_user(pid: int) -> bool:
    """True iff ``pid`` belongs to the user running the backend.

    /proc/<pid>/cmdline is world-readable on a default Linux, so on a shared machine the scan
    would otherwise also match ANOTHER user's Antigravity language server — lifting its CSRF
    token from the cmdline, querying its loopback API, and folding that user's usage into
    this user's ledger. Unknown/vanished processes count as not ours (fail closed)."""
    try:
        return os.stat(f"/proc/{pid}").st_uid == os.getuid()
    except OSError:
        return False


def _scan_antigravity_processes() -> list[tuple[int, str, str]]:
    """Every running Antigravity language server as ``(pid, csrf_token, scheme)``.

    There can be more than one — the standalone Desktop app and the IDE each spawn their own
    language server with its own loaded conversations and its own CSRF token, and every running
    Antigravity CLI (``agy``) serves the same API in-process. Querying all of them
    is what lets token capture cover every surface, not just whichever process is found first.
    Real language servers sort before agy processes so account-level calls that take the first
    process keep preferring the Desktop/IDE server when one is up. Only the current user's processes are considered (``_owned_by_current_user``).
    """
    found: dict[int, tuple[int, str, str]] = {}
    agy_pids: set[int] = set()
    try:
        import psutil
        my_uid = os.getuid()
        for proc in psutil.process_iter(['pid', 'cmdline', 'uids']):
            try:
                cmdline = proc.info.get('cmdline') or []
                if not cmdline:
                    continue
                uids = proc.info.get('uids')
                if uids is not None:
                    if uids.real != my_uid:
                        continue
                elif not _owned_by_current_user(proc.info['pid']):
                    continue
                parsed = _parse_language_server_cmdline(" ".join(cmdline), cmdline, proc.info['pid'])
                if parsed is None:
                    parsed = _parse_agy_cmdline(cmdline, proc.info['pid'])
                    if parsed:
                        agy_pids.add(proc.info['pid'])
                if parsed:
                    found[proc.info['pid']] = (proc.info['pid'], parsed[0], parsed[1])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except ImportError:
        pass

    # /proc iteration (the stdlib-only runtime path; also catches anything psutil missed).
    try:
        proc_entries = os.listdir("/proc")
    except FileNotFoundError:
        proc_entries = []
    for pid_str in proc_entries:
        if not pid_str.isdigit() or int(pid_str) in found:
            continue
        if not _owned_by_current_user(int(pid_str)):
            continue
        try:
            with open(f"/proc/{pid_str}/cmdline", encoding="utf-8", errors="replace") as f:
                cmdline = f.read()
        except OSError:
            continue
        args = cmdline.split("\0")
        parsed = _parse_language_server_cmdline(cmdline, args, int(pid_str))
        if parsed is None:
            parsed = _parse_agy_cmdline(args, int(pid_str))
            if parsed:
                agy_pids.add(int(pid_str))
        if parsed:
            found[int(pid_str)] = (int(pid_str), parsed[0], parsed[1])
    return sorted(found.values(), key=lambda t: (t[0] in agy_pids, t[1] == ""))


def find_antigravity_process() -> tuple[int, str, str] | None:
    """The first running Antigravity language server (for account-level calls like GetUserStatus,
    where any of the user's language servers reports the same shared-account status)."""
    procs = find_antigravity_processes()
    return procs[0] if procs else None


def antigravity_ports(pid: int) -> tuple[list[int], str]:
    ports: list[int] = []
    try:
        import psutil
        try:
            proc = psutil.Process(pid)
            # psutil deprecated Process.connections() in favour of net_connections();
            # prefer the new name and fall back, and catch AttributeError so a future
            # psutil that removes connections() degrades to /proc or lsof instead of erroring.
            get_conns = getattr(proc, "net_connections", None) or proc.connections
            for conn in get_conns(kind='tcp'):
                if conn.status == psutil.CONN_LISTEN:
                    ports.append(conn.laddr.port)
            if ports:
                return sorted(list(set(ports))), ""
        except (psutil.Error, AttributeError):
            pass
    except ImportError:
        pass

    ports = antigravity_ports_from_proc(pid)
    if ports:
        return sorted(list(set(ports))), ""

    lsof_error = ""
    lsof = shutil.which("lsof")
    if lsof:
        try:
            output = subprocess.check_output(
                [lsof, "-nP", "-iTCP", "-sTCP:LISTEN", "-a", "-p", str(pid)],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            )
            for match in re.finditer(r":(\d+)\s+\(LISTEN\)", output):
                port = int(match.group(1))
                if port not in ports:
                    ports.append(port)
        except subprocess.TimeoutExpired:
            lsof_error = "timeout"
        except Exception:
            lsof_error = "failed"

    return sorted(list(set(ports))), lsof_error


def antigravity_ports_from_proc(pid: int) -> list[int]:
    fd_dir = Path(f"/proc/{pid}/fd")
    if not fd_dir.is_dir():
        return []
    socket_inodes: set[str] = set()
    try:
        for entry in fd_dir.iterdir():
            try:
                target = os.readlink(entry)
            except OSError:
                continue
            if target.startswith("socket:["):
                socket_inodes.add(target[len("socket:[") : -1])
    except OSError:
        return []
    if not socket_inodes:
        return []
    ports: list[int] = []
    for proc_file in (f"/proc/{pid}/net/tcp", f"/proc/{pid}/net/tcp6"):
        try:
            with open(proc_file, encoding="ascii") as handle:
                next(handle, None)
                for line in handle:
                    parts = line.split()
                    if len(parts) < 10:
                        continue
                    if parts[3] != "0A":  # TCP_LISTEN
                        continue
                    if parts[9] not in socket_inodes:
                        continue
                    port_hex = parts[1].rsplit(":", 1)[-1]
                    try:
                        port = int(port_hex, 16)
                    except ValueError:
                        continue
                    if port not in ports:
                        ports.append(port)
        except OSError:
            continue
    return ports


def _is_loopback_https(url: str) -> bool:
    """True only for an https URL whose host is exactly 127.0.0.1 or localhost.

    A prefix check would also pass https://127.0.0.1.evil.com and skip TLS checks for it.
    """
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and parts.hostname in ("127.0.0.1", "localhost")


@functools.lru_cache(maxsize=1)
def _loopback_ssl_context() -> ssl.SSLContext:
    """Chain-unverified context for the loopback server's self-signed cert; only ever used with the pin check."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


_ls_cert_pins_cache: frozenset[str] | None = None
_ls_cert_pins_lock = threading.Lock()


def _proc_exe_path(pid: int) -> str | os.PathLike[str]:
    return f"/proc/{pid}/exe"


def _ls_cert_pins() -> frozenset[str]:
    """SHA-256 of every certificate embedded in the running language-server executables.

    The server's self-signed cert ships inside its binary (no file, no CLI flag), so the
    binary is the only trustworthy source. Memoised: the backend is a one-shot CLI.
    → tests/test_antigravity_tls_pin.py::test_no_pins_means_nothing_is_sent
    """
    global _ls_cert_pins_cache
    with _ls_cert_pins_lock:
        if _ls_cert_pins_cache is None:
            pins: set[str] = set()
            for pid, _token, _scheme in find_antigravity_processes():
                pins |= pem_cert_fingerprints_in_file(_proc_exe_path(pid))
            _ls_cert_pins_cache = frozenset(pins)
        return _ls_cert_pins_cache


def _connect_pinned_loopback_https(
    host: str, port: int | None, timeout: float
) -> http.client.HTTPSConnection:
    """Connect to the loopback language server and verify its cert pin before any request bytes are written.

    Chain validation is off (self-signed); the pin replaces it so the CSRF token never reaches
    an unpinned peer.
    → tests/test_antigravity_tls_pin.py::test_mismatched_cert_receives_no_request
    """
    conn = http.client.HTTPSConnection(
        host, port or 443, timeout=timeout, context=_loopback_ssl_context()
    )
    try:
        conn.connect()
        sock = conn.sock
        der = sock.getpeercert(binary_form=True) if isinstance(sock, ssl.SSLSocket) else None
        verify_cert_fingerprint(der, _ls_cert_pins())
        # Prevent http.client from silently auto-reconnecting without running the pin check.
        conn.auto_open = 0
    except Exception:
        conn.close()
        raise
    return conn


def _loopback_https_post(
    url: str, headers: dict[str, str], body: bytes, timeout: float, max_bytes: int
) -> tuple[int, Any]:
    """POST to the loopback language server, sending nothing until its cert matches a pin.

    A 3xx raises like an error: http.client never follows one, and the caller must not either.
    → tests/test_antigravity_tls_pin.py::test_mismatched_cert_receives_no_request
    """
    parts = urllib.parse.urlsplit(url)
    conn = _connect_pinned_loopback_https(parts.hostname or "", parts.port, timeout)
    try:
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        conn.request("POST", target, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(max_bytes)
        status = int(resp.status)
        if status >= 300:
            raise urllib.error.HTTPError(url, status, resp.reason, resp.headers, io.BytesIO(raw))
        return status, json.loads(raw.decode("utf-8", errors="replace"))
    finally:
        conn.close()


@functools.lru_cache(maxsize=1)
def _http_local_opener() -> urllib.request.OpenerDirector:
    """HTTP-only opener with strict 3xx refusal; omits HTTPSHandler so plain HTTP never loads OS CA certs."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        _RefuseRedirects(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _open_local_request(request: urllib.request.Request, timeout: float) -> Any:
    """Open a non-loopback-HTTPS local RPC request with verified TLS and strict 3xx refusal.

    ``urlopen(context=...)`` builds its own opener with CPython's redirect handler, which
    would follow a 3xx and forward ``X-Codeium-Csrf-Token`` to the new origin. Plain HTTP uses
    a cached HTTP-only opener because ``build_opener`` without an ``HTTPSHandler`` constructs a
    default one and reloads the OS CA bundle on every call.
    → tests/test_antigravity_hardening.py::test_local_rpc_helpers_refuse_all_http_redirect_codes
    """
    if urllib.parse.urlsplit(request.full_url).scheme == "https":
        opener = urllib.request.build_opener(
            _RefuseRedirects(),
            urllib.request.HTTPSHandler(context=_verified_ssl_context()),
        )
    else:
        opener = _http_local_opener()
    return opener.open(request, timeout=timeout)


# Connect-RPC surface on the local language server used for token telemetry.
_LS_RPC_BASE = "/exa.language_server_pb.LanguageServerService"
_LS_RPC_METADATA = {
    "metadata": {
        "ideName": "antigravity",
        "extensionName": "antigravity",
        "ideVersion": "unknown",
        "locale": "en",
    }
}


def _post_local_connect_json(
    url: str,
    token: str,
    body: dict[str, Any],
    timeout: float,
    *,
    max_bytes: int,
) -> tuple[int, Any]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Connect-Protocol-Version": "1",
    }
    if token:
        headers["X-Codeium-Csrf-Token"] = token
    payload = json.dumps(body).encode("utf-8")
    if _is_loopback_https(url):
        return _loopback_https_post(url, headers, payload, timeout, max_bytes)
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers=headers,
    )
    with _open_local_request(request, timeout) as response:
        text = response.read(max_bytes).decode("utf-8", errors="replace")
        return int(response.status), json.loads(text)


def post_local_json(url: str, token: str, timeout: float) -> tuple[int, Any]:
    session = getattr(_LOCAL_RPC_SESSION, "session", None)
    if session is not None:
        return session.post(url, token, _LS_RPC_METADATA, timeout, max_bytes=2_000_000)
    return _post_local_connect_json(url, token, _LS_RPC_METADATA, timeout, max_bytes=2_000_000)


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _parse_rpc_local_dt(iso: str) -> dt.datetime | None:
    """Parse an RPC ISO-8601 timestamp into a local-timezone ``datetime``, else ``None``."""
    s = (iso or "").strip()
    if not s:
        return None
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)  # trim ns -> us so fromisoformat accepts it
    try:
        return dt.datetime.fromisoformat(s).astimezone()
    except ValueError:
        return None


def _rpc_local_date(iso: str) -> str:
    """Convert an RPC ISO-8601 UTC timestamp to a *local* ``YYYY-MM-DD``.

    The language server emits ``createdAt`` as a UTC instant with 9-digit (nanosecond)
    fractional seconds and a trailing ``Z`` (e.g. ``2026-05-30T00:30:48.137443809Z``).
    ``datetime.fromisoformat`` only accepts <=6 fractional digits, so trim first; then
    convert to the local day — naive ``[:10]`` slicing would bucket a generation made at
    17:30 local on the 29th onto the 30th (UTC), the exact off-by-one that misdates
    near-midnight usage. Returns ``""`` if unparseable so the caller falls back to today.
    """
    local_dt = _parse_rpc_local_dt(iso)
    return local_dt.date().isoformat() if local_dt is not None else ""


def _rpc_local_hour(iso: str) -> int | None:
    """Local hour-of-day (0..23) for an RPC ``createdAt`` UTC instant, else ``None``.

    Mirrors :func:`_rpc_local_date`'s parsing (ns->us trim, UTC->local) but yields the
    hour, so the cost popout's Day view can bucket *today's* generations by when they
    occurred. ``None`` for an unparseable/empty stamp (the entry then carries no hour).
    """
    local_dt = _parse_rpc_local_dt(iso)
    return local_dt.hour if local_dt is not None else None


_LOCAL_RPC_MAX_BYTES = 16_000_000
_RPC_METADATA_WORKERS = 8
_LOCAL_RPC_SESSION = threading.local()
_STALE_KEEPALIVE_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    http.client.CannotSendRequest,
    http.client.ResponseNotReady,
    BrokenPipeError,
    ConnectionResetError,
    ConnectionAbortedError,
    ssl.SSLEOFError,
)


class _LocalRpcSession:
    """Persistent HTTP/1.1 loopback client for a single ``(scheme, host, port)`` target.

    Reuses one ``http.client`` connection across Connect-RPC calls on a worker thread so
    per-cascade metadata harvests avoid TCP/TLS handshake churn. Never follows 3xx responses,
    pins loopback HTTPS peer certs before sending any bytes (verified TLS for non-loopback
    HTTPS), omits ``X-Codeium-Csrf-Token`` when empty, caps reads at ``_LOCAL_RPC_MAX_BYTES``,
    and retries once on a stale keep-alive disconnect.
    """

    def __init__(self) -> None:
        self._conn: http.client.HTTPConnection | None = None
        self._target: tuple[str, str, int | None] | None = None

    def close(self) -> None:
        conn = self._conn
        self._conn = None
        self._target = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _connect(self, scheme: str, host: str, port: int | None, url: str, timeout: float) -> http.client.HTTPConnection:
        if scheme == "https":
            if _is_loopback_https(url):
                return _connect_pinned_loopback_https(host, port, timeout)
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=_verified_ssl_context())
        if scheme == "http":
            return http.client.HTTPConnection(host, port, timeout=timeout)
        raise ValueError(f"Unsupported local RPC scheme: {scheme!r}")

    def post(
        self,
        url: str,
        token: str,
        body: dict[str, Any],
        timeout: float,
        max_bytes: int = _LOCAL_RPC_MAX_BYTES,
    ) -> tuple[int, Any]:
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme
        host = parts.hostname or ""
        port = parts.port
        if not host:
            raise ValueError(f"Missing host in local RPC URL: {url!r}")
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        target = (scheme, host, port)
        payload = json.dumps(body).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connect-Protocol-Version": "1",
            "Connection": "keep-alive",
        }
        if token:
            headers["X-Codeium-Csrf-Token"] = token

        for attempt in range(2):
            if self._conn is not None and (self._target != target or self._conn.sock is None):
                self.close()
            reused = self._conn is not None
            conn = self._conn
            if conn is None:
                conn = self._connect(scheme, host, port, url, timeout)
                self._conn = conn
                self._target = target
            else:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
            try:
                conn.request("POST", path, body=payload, headers=headers)
                resp = conn.getresponse()
            except _STALE_KEEPALIVE_ERRORS:
                self.close()
                if reused and attempt == 0:
                    continue
                raise
            except Exception:
                self.close()
                raise

            status = int(resp.status)
            if 300 <= status < 400:
                reason = resp.reason
                resp_headers = resp.headers
                self.close()
                raise urllib.error.HTTPError(url, status, reason, resp_headers, None)

            try:
                raw = resp.read(max_bytes)
                must_close = resp.will_close or not resp.isclosed()
            except Exception:
                self.close()
                raise
            if must_close:
                self.close()

            text = raw.decode("utf-8", errors="replace")
            if status == 200:
                return status, json.loads(text)
            try:
                return status, json.loads(text) if text else None
            except ValueError:
                return status, None

        raise OSError("Local RPC request failed after keep-alive retry")


def _post_local_rpc(url: str, token: str, body: dict[str, Any], timeout: float) -> tuple[int, Any]:
    """POST a Connect-RPC request to the local language server and parse the JSON reply.

    Same loopback + CSRF contract as ``post_local_json`` but with a caller-supplied body
    (the trajectory endpoints need a ``cascadeId``, not just the metadata envelope).
    Uses the thread-local persistent loopback session when bound by
    ``collect_antigravity_rpc_usage``; standalone callers stay on ``_open_local_request``.
    """
    session = getattr(_LOCAL_RPC_SESSION, "session", None)
    if session is not None:
        return session.post(url, token, body, timeout)
    return _post_local_connect_json(url, token, body, timeout, max_bytes=_LOCAL_RPC_MAX_BYTES)


def _parse_generator_metadata(
    data: dict[str, Any],
    display_names: dict[str, str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for gen_index, gen in enumerate(data.get("generatorMetadata") or []):
        if not isinstance(gen, dict):
            continue
        try:
            chat = gen.get("chatModel") or {}
            usage = chat.get("usage") or {}
            if not usage:
                continue
            step_indices = gen.get("stepIndices") or []
            # Ledger key `<cascadeId>#<stepKey>` must be stable across polls: stepIndices[0],
            # else `g<gen_index>` (the "g" can't collide with an integer).
            # → tests/test_rpc_watermarks.py::test_generation_keys_are_stable_when_a_usageless_generation_appears
            step_key = str(int(step_indices[0])) if step_indices else f"g{gen_index}"
            # createdAt lives at chatModel.chatStartMetadata.createdAt (not on `gen`).
            # It's a UTC instant; localise.
            # Antigravity 2.23+ sends none; the ledger then dates the generation from
            # its first step's row in the conversation DB (the key's step index).
            created_raw = str((chat.get("chatStartMetadata") or {}).get("createdAt") or "")
            created = _rpc_local_date(created_raw)
            placeholder = usage.get("model") or ""
            records.append({
                "stepKey": step_key,
                "u": _as_int(usage.get("inputTokens")),       # uncached input
                "c": _as_int(usage.get("cacheReadTokens")),   # cached input (read)
                "o": _as_int(usage.get("outputTokens")),      # total output (thinking + response)
                "model_placeholder": placeholder,
                "model_display": display_names.get(placeholder, ""),  # exact picker name (may be "")
                "api_provider": usage.get("apiProvider") or "",
                "date": created,
                "hour": _rpc_local_hour(created_raw),         # local hour-of-day for the Day view
            })
        except Exception:
            # A malformed item (non-dict chatModel, non-numeric stepIndices[0], etc.)
            # must not abort the whole harvest — skip just this generation and keep going.
            continue
    return records


@dataclasses.dataclass
class RpcHarvest:
    """What ``collect_antigravity_rpc_usage`` found.

    ``usage``: ``{cascadeId: [{stepKey, u, c, o, model_placeholder, api_provider, date}, ...]}``,
    merged across every running language server (Desktop + IDE each own a disjoint set).
    ``marks``: ``{cascadeId: lastModifiedTime}`` for every cascade successfully queried this run.
    ``learned_names``: every ``MODEL_PLACEHOLDER_M<N>`` -> displayName pair the
    ``GetAvailableModels`` call(s) returned, i.e. the exact picker names for every model
    CURRENTLY on offer, not just ones with usage this run.
    ``listed``: every cascade id a language server listed, queried or not — the cascades
    that are alive right now.
    ``listing_complete``: False when the deadline cut the loop, or a running server could not
    be listed and its start time is unknown, so a cascade missing from ``listed`` may still
    be alive.
    ``unlisted_since``: the earliest start time (unix seconds) of the running servers that
    could not be listed (no port, every probe failed), else None. Such a server may serve a
    cascade whose conversation DB was written since then, and no other.
    """
    usage: dict[str, list[dict[str, Any]]] = dataclasses.field(default_factory=dict)
    marks: dict[str, str] = dataclasses.field(default_factory=dict)
    learned_names: dict[str, str] = dataclasses.field(default_factory=dict)
    listed: set[str] = dataclasses.field(default_factory=set)
    listing_complete: bool = True
    unlisted_since: float | None = None


def collect_antigravity_rpc_usage(
    timeout: float,
    known: dict[str, str] | None = None,
    deadline: float | None = None,
) -> RpcHarvest:
    """Harvest per-generation token usage from the local Antigravity language server.

    This is the authoritative, format-stable source for Antigravity token telemetry: it reads
    the live language-server memory over Connect-RPC rather than reverse-engineering the
    trajectory-DB protobufs, whose layout shifts between Antigravity releases (2.0 moved usage out
    of ``steps.metadata`` into ``gen_metadata`` and changed its marker, silently breaking the disk
    scan). ``GetAllCascadeTrajectories`` lists the conversations currently loaded in LS memory; then
    ``GetCascadeTrajectoryGeneratorMetadata`` returns each generation's ``usage`` with clean fields
    (``inputTokens`` / ``cacheReadTokens`` / ``outputTokens``) plus ``apiProvider`` and a
    ``MODEL_PLACEHOLDER_M<N>`` model id, so every generation is attributed to its real model.

    Returns an ``RpcHarvest``. Its ``marks`` are persisted by the caller as watermarks so
    unchanged cascades are skipped on the next refresh (see ``rpcWatermarks`` in the ledger).

    Incremental: ``known`` (cascadeId → persisted ``lastModifiedTime``) skips unchanged cascades by
    exact equality; a mark is set only on a successful metadata response; ``deadline`` (wall clock)
    returns the partial harvest. → tests/test_rpc_watermarks.py

    Best-effort: any failure (LS not running, no port, RPC error) is skipped, so an empty result
    simply means the caller falls back to the on-disk scan.  Only conversations currently loaded in
    LS memory are returned (not the full on-disk history) — the persistent ledger keeps them after
    they unload.

    The caller persists ``learned_names`` so a model's real name, once seen from a live language
    server, is remembered even after Antigravity closes and heals any disk-scan entry whose enum
    isn't in the static ``_MODEL_ENUM_NAMES`` table yet.
    """
    known = known or {}
    out: dict[str, list[dict[str, Any]]] = {}
    marks: dict[str, str] = {}
    learned: dict[str, str] = {}
    listed: set[str] = set()
    listing_complete = True
    unlisted_since: float | None = None

    def unlistable(pid: int) -> None:
        # A server that answers no listing (an agy whose CSRF token was never captured
        # answers 401 for as long as it lives) can only be serving a conversation written
        # since it started; without its start time nothing can be ruled out.
        nonlocal listing_complete, unlisted_since
        started = _proc_start_epoch(pid)
        if started is None:
            listing_complete = False
        else:
            unlisted_since = started if unlisted_since is None else min(unlisted_since, started)

    coord_session = _LocalRpcSession()
    prev_session = getattr(_LOCAL_RPC_SESSION, "session", None)
    _LOCAL_RPC_SESSION.session = coord_session
    try:
        for pid, token, scheme in find_antigravity_processes():
            if deadline_passed(deadline, inclusive=True):
                listing_complete = False
                break
            daemon_targets = list(_daemon_endpoints.get(pid) or ())
            schemes = (scheme, "http" if scheme == "https" else "https")
            tried: set[tuple[str, int]] = set()
            pin_failed_ports: set[int] = set()
            suppress_http = False

            def _probe_targets(targets: Iterable[tuple[str, int]]) -> tuple[str | None, Any]:
                nonlocal suppress_http
                for s, port in targets:
                    if deadline_passed(deadline, inclusive=True):
                        break
                    if (s, port) in tried or port in pin_failed_ports or (s == "http" and suppress_http):
                        continue
                    tried.add((s, port))
                    per_call = clamp_to_deadline(min(timeout, 3.0), deadline)
                    try:
                        status, data = _post_local_rpc(
                            f"{s}://127.0.0.1:{port}{_LS_RPC_BASE}/GetAllCascadeTrajectories",
                            token, _LS_RPC_METADATA, per_call,
                        )
                    except CertPinError:
                        pin_failed_ports.add(port)
                        suppress_http = True
                        continue
                    except Exception:
                        continue
                    if status == 200 and isinstance(data, dict):
                        return f"{s}://127.0.0.1:{port}", data.get("trajectorySummaries") or {}
                return None, {}

            base, summaries = _probe_targets(daemon_targets)
            if not base and not deadline_passed(deadline, inclusive=True):
                ports, _ = antigravity_ports(pid)
                if not ports and not daemon_targets:
                    unlistable(pid)
                    continue
                base, summaries = _probe_targets((s, port) for port in ports for s in schemes)
            if not base or not isinstance(summaries, dict):
                if deadline_passed(deadline, inclusive=True):
                    listing_complete = False
                else:
                    unlistable(pid)
                continue
            listed.update(summaries)
            # Exact picker display names, live from THIS language server: one cheap call per
            # LS per refresh mapping model id ("MODEL_PLACEHOLDER_M132" / "MODEL_OPENAI_…")
            # -> displayName ("Gemini 3.5 Flash (High)"). Records carry it as model_display
            # so the ledger stores the picker's own wording even for ids the static enum map
            # has never seen. Best-effort: on failure records fall back to the enum map.
            display_names: dict[str, str] = {}
            try:
                per_call = clamp_to_deadline(min(timeout, 3.0), deadline)
                status, data = _post_local_rpc(
                    f"{base}{_LS_RPC_BASE}/GetAvailableModels", token, _LS_RPC_METADATA, per_call,
                )
                if status == 200 and isinstance(data, dict):
                    for m in ((data.get("response") or {}).get("models") or {}).values():
                        mid = str((m or {}).get("model") or "")
                        dn = str((m or {}).get("displayName") or "")
                        if mid and dn:
                            display_names[mid] = dn
            except Exception:
                display_names = {}
            learned.update(display_names)

            pending: list[tuple[str, str]] = []
            for cascade_id, summary in summaries.items():
                if cascade_id in out:
                    continue
                lmt = str((summary.get("lastModifiedTime") if isinstance(summary, dict) else None) or "")
                if lmt and known.get(cascade_id) == lmt:
                    marks[cascade_id] = lmt
                    continue
                pending.append((cascade_id, lmt))

            if not pending or deadline_passed(deadline, inclusive=True):
                continue

            metadata_url = f"{base}{_LS_RPC_BASE}/GetCascadeTrajectoryGeneratorMetadata"

            if len(pending) == 1:
                cascade_id, lmt = pending[0]
                per_call = clamp_to_deadline(min(timeout, 3.0), deadline)
                try:
                    status, data = _post_local_rpc(
                        metadata_url,
                        token,
                        {**_LS_RPC_METADATA, "cascadeId": cascade_id},
                        per_call,
                    )
                except Exception:
                    continue  # no mark — will be retried next refresh
                if status != 200 or not isinstance(data, dict):
                    continue  # no mark — will be retried next refresh
                records = _parse_generator_metadata(data, display_names)
                if records:
                    out[cascade_id] = records
                # Watermark only on success (including zero-usage conversations: marks them so they
                # stop being re-queried each refresh until they actually change).
                marks[cascade_id] = lmt
                continue

            work_q: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
            for item in pending:
                work_q.put(item)
            result_q: queue.SimpleQueue[tuple[str, str, list[dict[str, Any]]]] = queue.SimpleQueue()
            stop_event = threading.Event()

            def _metadata_worker(
                _url: str = metadata_url,
                _token: str = token,
                _display_names: dict[str, str] = display_names,
                _work_q: queue.SimpleQueue[tuple[str, str]] = work_q,
                _result_q: queue.SimpleQueue[tuple[str, str, list[dict[str, Any]]]] = result_q,
                _stop: threading.Event = stop_event,
            ) -> None:
                worker_session = _LocalRpcSession()
                prev_worker_session = getattr(_LOCAL_RPC_SESSION, "session", None)
                _LOCAL_RPC_SESSION.session = worker_session
                try:
                    while not _stop.is_set():
                        if deadline_passed(deadline, inclusive=True):
                            break
                        try:
                            cid, cid_lmt = _work_q.get_nowait()
                        except queue.Empty:
                            break
                        if deadline_passed(deadline, inclusive=True):
                            break
                        per_call = clamp_to_deadline(min(timeout, 3.0), deadline)
                        try:
                            st, payload = _post_local_rpc(
                                _url,
                                _token,
                                {**_LS_RPC_METADATA, "cascadeId": cid},
                                per_call,
                            )
                        except Exception:
                            continue  # no mark — will be retried next refresh
                        if st != 200 or not isinstance(payload, dict):
                            continue  # no mark — will be retried next refresh
                        _result_q.put((cid, cid_lmt, _parse_generator_metadata(payload, _display_names)))
                finally:
                    _LOCAL_RPC_SESSION.session = prev_worker_session
                    worker_session.close()

            worker_count = min(_RPC_METADATA_WORKERS, len(pending))
            threads = [
                threading.Thread(target=_metadata_worker, name=f"ag-rpc-meta-{i}", daemon=True)
                for i in range(worker_count)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                if deadline is None:
                    thread.join()
                else:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        stop_event.set()
                        break
                    thread.join(timeout=remaining)
            if deadline_passed(deadline, inclusive=True):
                stop_event.set()

            while True:
                try:
                    cascade_id, lmt, records = result_q.get_nowait()
                except queue.Empty:
                    break
                if records:
                    out[cascade_id] = records
                # Watermark only on success (including zero-usage conversations: marks them so they
                # stop being re-queried each refresh until they actually change).
                marks[cascade_id] = lmt
    finally:
        _LOCAL_RPC_SESSION.session = prev_session
        coord_session.close()
    return RpcHarvest(out, marks, learned, listed, listing_complete, unlisted_since)


def normalized_antigravity_lanes(limits: list[dict[str, Any]], include_missing: bool = False) -> list[dict[str, Any]]:
    by_label: dict[str, dict[str, Any]] = {}
    for limit in limits:
        label = str(limit.get("label") or "").strip().lower()
        for expected in ANTIGRAVITY_MODEL_LABELS:
            if label == expected.lower() and expected not in by_label:
                row = dict(limit)
                row["label"] = expected
                by_label[expected] = row
    rows: list[dict[str, Any]] = []
    for label in ANTIGRAVITY_MODEL_LABELS:
        if label in by_label:
            rows.append(by_label[label])
        elif include_missing:
            rows.append({"label": label, "percent": 0.0, "reset": "", "unit": "%"})
    return rows


def _fill_groups_from_local(remote_lanes: list[dict[str, Any]],
                            local_result: dict[str, Any]) -> list[dict[str, Any]]:
    # The cloud summary for agy's sign-in can leave a group out (Gemini, on the daily
    # channel) while the desktop app's language server, on the same channel, lists it with
    # both windows. A group the cloud gave both windows for stays the cloud's.
    # → tests/test_providers.py::test_choose_antigravity_fills_a_missing_group_from_the_desktop_app
    if local_result.get("limitsSource") != "quota-summary":
        return remote_lanes
    local_lanes = [lane for lane in local_result.get("limits") or [] if lane.get("window")]
    complete = {lane.get("label") for lane in remote_lanes if lane.get("window") == "weekly"}
    order: list[Any] = []
    for lane in remote_lanes + local_lanes:
        if lane.get("label") not in order:
            order.append(lane.get("label"))
    merged: list[dict[str, Any]] = []
    for label in order:
        local_group = [lane for lane in local_lanes if lane.get("label") == label]
        use_local = label not in complete and local_group
        merged.extend(local_group if use_local else
                      [lane for lane in remote_lanes if lane.get("label") == label])
    return merged


def choose_antigravity_result(
    local_result: dict[str, Any],
    remote_result: dict[str, Any] | None,
) -> dict[str, Any]:
    # The cloud retrieveUserQuotaSummary (5h + weekly per group) is the ONLY source that matches
    # agy's /usage, so prefer it even when the local LS is up — local GetUserStatus only exposes a
    # single-window per-model view. Keep the LS-only enrichments (tier, creditBalance) by merging.
    if (isinstance(remote_result, dict) and remote_result.get("status") == "ok"
            and remote_result.get("limitsSource") == "quota-summary"):
        merged = dict(remote_result)
        if isinstance(local_result, dict) and local_result.get("status") == "ok":
            merged["limits"] = _fill_groups_from_local(remote_result.get("limits") or [], local_result)
            # GetUserStatus is the ONLY authoritative tier source (CLAUDE.md: "only Antigravity's
            # GetUserStatus has it") — remote loadCodeAssist returns the product name ("Antigravity"),
            # not the real "Google AI Ultra/Pro" tier — so the local tier wins whenever present.
            if local_result.get("tier"):
                merged["tier"] = local_result["tier"]
            if "creditBalance" not in merged and "creditBalance" in local_result:
                merged["creditBalance"] = local_result["creditBalance"]
        return merged
    if local_result.get("status") == "ok":
        return local_result
    if remote_result is None:
        return local_result
    if remote_result.get("status") == "ok":
        return remote_result

    # No language server and no usable saved sign-in: the local result says whether Antigravity is
    # installed at all; if it is, opening it (or agy) signs in or renews the saved token.
    no_credentials = bool(remote_result.get("noCredentials"))
    remote_result = {k: v for k, v in remote_result.items() if k != "noCredentials"}
    if (local_result.get("status") in ("not-running", "missing-cli")
            and remote_result.get("status") in _ANTIGRAVITY_CREDENTIAL_FAILURES):
        result = dict(local_result)
        result["label"] = "Antigravity"
        result["source"] = "antigravity-only"
        result["limits"] = []
        return result

    preferred = remote_result
    if remote_result.get("status") == "missing-oauth" and local_result.get("status") != "not-running":
        preferred = local_result

    # Pick one prioritized plain-language message instead of joining failures with semicolons.
    candidates: tuple[dict[str, Any], ...]
    if no_credentials:
        candidates = (local_result,)
    else:
        secondary = local_result if preferred is remote_result else remote_result
        candidates = (preferred, secondary)
    chosen_item = next(
        (item for item in candidates if str(item.get("message") or "").strip()),
        None,
    )
    chosen_message = str(chosen_item.get("message") or "").strip() if chosen_item is not None else ""

    result = dict(preferred)
    result["label"] = "Antigravity"
    result["source"] = "antigravity-only"
    result["limits"] = []
    if chosen_message:
        result["message"] = chosen_message
        chosen_key = str(chosen_item.get("messageKey") or "").strip() if chosen_item is not None else ""
        if chosen_key:
            result["messageKey"] = chosen_key
        else:
            result.pop("messageKey", None)
    return result



def antigravity_oauth_credentials_path() -> Path:
    return Path.home() / ".tallybar" / "antigravity" / "oauth_creds.json"


def antigravity_cli_oauth_credentials_path() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"


def normalize_antigravity_credentials(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    token = data.get("token")
    if isinstance(token, dict):
        credentials = dict(token)
        if data.get("auth_method"):
            credentials.setdefault("auth_method", data.get("auth_method"))
        return credentials
    return dict(data)


def load_antigravity_oauth_credentials() -> list[tuple[dict[str, Any], Path, dict[str, Any], str]]:
    credentials: list[tuple[dict[str, Any], Path, dict[str, Any], str]] = []
    for source, path in (
        ("antigravity-cli-oauth", antigravity_cli_oauth_credentials_path()),
        ("tallybar-oauth", antigravity_oauth_credentials_path()),
    ):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        normalized = normalize_antigravity_credentials(data)
        if normalized is not None:
            credentials.append((normalized, path, data if isinstance(data, dict) else {}, source))
    return credentials


def antigravity_token_expiry_seconds(credentials: dict[str, Any]) -> float | None:
    value = credentials.get("expiry_date") or credentials.get("expiryDate") or credentials.get("expiry")
    if value is None:
        return None
    try:
        seconds = float(value)
    except Exception:
        text = str(value).strip()
        if not text:
            return None
        match = re.match(r"^(.*\.\d{6})\d+(Z|[+-]\d\d:\d\d)$", text)
        if match:
            text = match.group(1) + match.group(2)
        try:
            parsed = dt.datetime.fromisoformat(text)
        except Exception:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.timestamp()
    if seconds > 10_000_000_000:
        seconds /= 1000.0
    return seconds


def save_antigravity_credentials(path: Path, raw_data: dict[str, Any], credentials: dict[str, Any]) -> None:
    if isinstance(raw_data.get("token"), dict):
        token = dict(raw_data["token"])
        token["access_token"] = credentials.get("access_token") or credentials.get("accessToken") or token.get("access_token", "")
        token["token_type"] = credentials.get("token_type") or credentials.get("tokenType") or token.get("token_type", "Bearer")
        if credentials.get("refresh_token") or credentials.get("refreshToken"):
            token["refresh_token"] = credentials.get("refresh_token") or credentials.get("refreshToken")
        if credentials.get("expiry"):
            token["expiry"] = credentials["expiry"]
        raw_data["token"] = token
        data = raw_data
    else:
        data = credentials
    payload = json.dumps(data, indent=2, sort_keys=True)
    # Resolve through any symlink before the atomic os.replace: ~/.tallybar/antigravity/
    # oauth_creds.json is a symlink -> ~/.gemini/oauth_creds.json on live machines, and
    # os.replace onto the link path would swap in a regular file, breaking the link and
    # forking the credential (Gemini CLI would keep reading the stale token). realpath is
    # non-strict, so a nonexistent path is returned unchanged (normal first-write case).
    atomic_write_text(Path(os.path.realpath(path)), payload)


def antigravity_oauth_pairs_from_data(data: bytes) -> list[tuple[str, str]]:
    ids: list[str] = []
    secrets: list[str] = []
    for match in re.finditer(rb"[0-9]+-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", data):
        value = match.group(0).decode("ascii")
        if value not in ids:
            ids.append(value)
    for match in re.finditer(rb"GOCSPX-[A-Za-z0-9_-]{28}", data):
        value = match.group(0).decode("ascii")
        if value not in secrets:
            secrets.append(value)
    if not ids or not secrets:
        return []

    preferred: list[tuple[str, str]] = []
    if len(secrets) == 1 and len(ids) > 1:
        preferred.append((ids[-1], secrets[0]))
    elif len(secrets) == len(ids) and len(secrets) > 1:
        preferred.append((ids[0], secrets[-1]))
    else:
        preferred.append((ids[0], secrets[0]))

    for client_id in ids:
        for client_secret in secrets:
            pair = (client_id, client_secret)
            if pair not in preferred:
                preferred.append(pair)
    return preferred


def _iter_antigravity_oauth_clients(credentials: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield candidate ``(client_id, client_secret)`` pairs lazily: env -> credentials -> newest
    deduplicated local Antigravity binary. Stops binary scanning after the first binary that
    yields pairs (newer builds are a superset) so a working credential never reads 200 MB+ off disk.
    → tests/test_antigravity_hardening.py::test_oauth_clients_scans_modern_binary_and_dedupes_symlinks
    """
    seen: set[tuple[str, str]] = set()

    def _fresh(client_id: Any, client_secret: Any) -> tuple[str, str] | None:
        cid = str(client_id or "").strip()
        csec = str(client_secret or "").strip()
        if not cid or not csec or (cid, csec) in seen:
            return None
        seen.add((cid, csec))
        return (cid, csec)

    for pair in (
        _fresh(os.environ.get("ANTIGRAVITY_OAUTH_CLIENT_ID"), os.environ.get("ANTIGRAVITY_OAUTH_CLIENT_SECRET")),
        _fresh(
            credentials.get("client_id") or credentials.get("clientID"),
            credentials.get("client_secret") or credentials.get("clientSecret"),
        ),
    ):
        if pair is not None:
            yield pair

    home = Path.home()
    raw_candidates = [
        home / ".local/share/antigravity-ide/resources/bin/language_server",
        home / ".local/share/antigravity-ide/resources/app/extensions/antigravity/bin/language_server_linux_x64",
        home / ".local/share/antigravity-ide/resources/app/out/main.js",
    ]
    for pattern in (
        str(home / ".local/opt/Antigravity*/resources/bin/language_server"),
        str(home / ".local/opt/Antigravity*/resources/app/extensions/antigravity/bin/language_server_linux_x64"),
        str(home / ".local/opt/Antigravity*/resources/app/out/main.js"),
        "/opt/Antigravity*/resources/bin/language_server",
        "/opt/Antigravity*/resources/app/extensions/antigravity/bin/language_server_linux_x64",
        "/opt/Antigravity*/resources/app/out/main.js",
    ):
        raw_candidates.extend(Path(path) for path in glob.glob(pattern))

    deduped: list[tuple[int, str]] = []
    seen_real: set[str] = set()
    for path in raw_candidates:
        try:
            real = os.path.realpath(path)
            if real in seen_real:
                continue
            st = os.stat(real)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        seen_real.add(real)
        deduped.append((st.st_mtime_ns, real))
    deduped.sort(key=lambda item: item[0], reverse=True)

    for _, real in deduped:
        yielded_from_binary = False
        try:
            with open(real, "rb") as f:
                chunk_size = ANTIGRAVITY_BINARY_SCAN_CHUNK_BYTES
                overlap = ANTIGRAVITY_BINARY_SCAN_OVERLAP_BYTES
                data = f.read(chunk_size)
                while data:
                    for cid, csec in antigravity_oauth_pairs_from_data(data):
                        pair = _fresh(cid, csec)
                        if pair is not None:
                            yielded_from_binary = True
                            yield pair
                    next_chunk = f.read(chunk_size - overlap)
                    if not next_chunk:
                        break
                    data = data[-overlap:] + next_chunk
        except Exception:
            continue
        if yielded_from_binary:
            return


def refresh_antigravity_credentials(
    credentials: dict[str, Any],
    path: Path,
    raw_data: dict[str, Any],
    timeout: float,
) -> str | None:
    refresh_token = str(credentials.get("refresh_token") or credentials.get("refreshToken") or "").strip()
    if not refresh_token:
        return None

    for client_id, client_secret in _iter_antigravity_oauth_clients(credentials):
        body = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        _ensure_no_redirect_opener()
        try:
            with urllib.request.urlopen(request, timeout=min(timeout, 4.0)) as response:
                data = json.loads(response.read(100_000).decode("utf-8", errors="replace"))
        except Exception:
            continue
        access_token = str(data.get("access_token") or "").strip()
        if not access_token:
            continue
        credentials["access_token"] = access_token
        credentials["token_type"] = data.get("token_type") or credentials.get("token_type") or "Bearer"
        if data.get("id_token"):
            credentials["id_token"] = data["id_token"]
        expires_in = data.get("expires_in")
        if isinstance(expires_in, (int, float)):
            expiry = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=float(expires_in))
            if isinstance(raw_data.get("token"), dict):
                credentials["expiry"] = expiry.isoformat()
            else:
                credentials["expiry_date"] = int(expiry.timestamp() * 1000)
        credentials.setdefault("client_id", client_id)
        credentials.setdefault("client_secret", client_secret)
        # Persist the refreshed token, but a save failure must not lose the freshly
        # obtained access_token (still valid in-memory for this run; it re-refreshes
        # next run). Surface the failure to stderr (scrubbed) instead of swallowing it
        # silently, so a persistent persistence problem is at least visible in the logs.
        try:
            save_antigravity_credentials(path, raw_data, credentials)
        except Exception as exc:
            print(f"antigravity: failed to persist refreshed credentials: {scrub_credentials(str(exc))[:160]}",
                  file=sys.stderr)
        return access_token
    return None


def antigravity_cloudcode_host() -> str:
    """Return the Cloud Code host agy actually uses (prod vs daily/dev channel).

    The host is baked into the agy build and lives in no config file, so we detect it from agy's
    own request logs — prod and daily return DIFFERENT quota numbers, so hitting the wrong one
    shows the wrong %used (e.g. daily reports the Gemini group as 9%/19% used while prod reports
    0%). Reads the TAIL of the newest log (most recent host wins) and falls back to prod when no
    log is present. Cheap: one bounded tail read, no full-file scan."""
    default = "cloudcode-pa.googleapis.com"
    try:
        logs = sorted(ANTIGRAVITY_CLOUDCODE_LOG_DIR.glob("*.log"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return default
    for log in logs[:3]:
        try:
            with open(log, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 262_144))  # last 256 KiB is plenty; logs record every request
                text = fh.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        hosts = _ANTIGRAVITY_CLOUDCODE_HOST_RE.findall(text)
        if hosts:
            return hosts[-1]
    return default


_ANTIGRAVITY_MAX_RESPONSE_BYTES = 2_000_000


def _decode_antigravity_json(status: int, text: str) -> tuple[int, Any]:
    if 200 <= status < 300:
        return status, json.loads(text)
    try:
        data = json.loads(text)
    except Exception:
        data = {"error": {"message": f"HTTP {status}"}}
    return status, data


def _antigravity_proxy_request_text(
    url: str,
    method: str,
    headers: dict[str, str] | None,
    body: bytes | None,
    timeout: float,
) -> tuple[int, str]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    _ensure_no_redirect_opener()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(_ANTIGRAVITY_MAX_RESPONSE_BYTES)
            return int(response.status), raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        raw = err.read(_ANTIGRAVITY_MAX_RESPONSE_BYTES)
        return int(err.code), raw.decode("utf-8", errors="replace")


def _antigravity_https_session() -> HttpsKeepAliveSession:
    return HttpsKeepAliveSession(
        ssl_context=_verified_ssl_context(),
        max_body_bytes=_ANTIGRAVITY_MAX_RESPONSE_BYTES,
        max_error_bytes=_ANTIGRAVITY_MAX_RESPONSE_BYTES,
        proxy_fallback=_antigravity_proxy_request_text,
    )


def antigravity_bearer_json(
    path: str,
    access_token: str,
    body: dict[str, Any],
    timeout: float,
    base_url: str | None = None,
    *,
    session: HttpsKeepAliveSession | None = None,
) -> tuple[int, Any]:
    url = (base_url or ANTIGRAVITY_REMOTE_BASE_URL) + path
    payload = json.dumps(body).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": "antigravity",
        "X-Goog-Api-Client": "google-cloud-sdk vscode_cloudshelleditor/0.1",
    }
    if session is not None:
        status, text = session.request_text(url, method="POST", headers=headers, body=payload, timeout=timeout)
        return _decode_antigravity_json(status, text)
    with _antigravity_https_session() as scoped_session:
        status, text = scoped_session.request_text(url, method="POST", headers=headers, body=payload, timeout=timeout)
        return _decode_antigravity_json(status, text)


def antigravity_project_id(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    project = data.get("cloudaicompanionProject")
    if isinstance(project, str) and project.strip():
        return project.strip()
    if isinstance(project, dict):
        value = project.get("id") or project.get("projectId")
        if value:
            return str(value).strip()
    return None


_ANTIGRAVITY_CREDENTIAL_FAILURES = frozenset({"missing-oauth", "oauth-unavailable", "oauth-expired", "unauthorized"})

ANTIGRAVITY_NOT_INSTALLED = "Antigravity isn't installed — install the app or the agy CLI from antigravity.google."
ANTIGRAVITY_NOT_RUNNING = "Antigravity isn't running — open the app or run agy to read live usage."
ANTIGRAVITY_NO_SAVED_SIGN_IN = "No saved Antigravity sign-in found"
ANTIGRAVITY_PARTIAL_UNAVAILABLE_MESSAGE = (
    "Full Antigravity session limits are temporarily unavailable — try again soon."
)


def antigravity_installed() -> bool:
    """True when the Antigravity app or the agy CLI is on this machine. agy keeps its sign-in in
    the system keyring, so a missing token file says nothing about being signed out; only the
    tool's own files tell "not installed" apart from "not running".
    → tests/test_providers.py::test_antigravity_installed_detects_app_or_cli"""
    if shutil.which("agy") or shutil.which("antigravity"):
        return True
    home = Path.home()
    patterns = (
        str(home / ".gemini" / "antigravity*"),
        str(home / ".config" / "Antigravity"),
        str(home / ".local" / "bin" / "agy"),
        str(home / ".local" / "share" / "antigravity-ide"),
        str(home / ".local" / "opt" / "Antigravity*"),
        "/opt/Antigravity*",
    )
    return any(glob.glob(pattern) for pattern in patterns)


def run_antigravity_remote(timeout: float) -> dict[str, Any]:
    result: dict[str, Any] = {
        "label": "Antigravity",
        "status": "missing-oauth",
        "source": "antigravity-oauth",
        "message": ANTIGRAVITY_NO_SAVED_SIGN_IN,
        "messageKey": "antigravity-no-saved-sign-in",
        "noCredentials": True,
        "limits": [],
    }
    credential_sources = load_antigravity_oauth_credentials()
    if not credential_sources:
        return result

    failures: list[tuple[str, str, str]] = []
    credential_only = True  # every failure is a missing/expired/rejected sign-in, not an outage
    partial_result: dict[str, Any] | None = None  # degraded-but-authenticated; returned only if no source is full-ok
    for credentials, path, raw_data, source_name in credential_sources:
        # Guard each source: antigravity_bearer_json only catches HTTPError, so a
        # network timeout/URLError would otherwise abort the whole loop and skip
        # the remaining credential sources. Record it and try the next source.
        try:
            attempt = run_antigravity_remote_with_credentials(credentials, path, raw_data, source_name, timeout)
        except Exception as exc:
            credential_only = False
            print(
                f"antigravity: {source_name} failed: {scrub_credentials(str(exc))[:160]}",
                file=sys.stderr,
            )
            failures.append(("api-error", "Couldn't reach Antigravity — try again soon.", "unreachable"))
            continue
        if attempt.get("status") == "ok":
            return attempt
        if attempt.get("status") == "partial" and partial_result is None:
            # Remember it, but keep trying the other credential sources for a full reading first.
            partial_result = attempt
        attempt_status = str(attempt.get("status") or "")
        if attempt_status not in _ANTIGRAVITY_CREDENTIAL_FAILURES:
            credential_only = False
        message = str(attempt.get("message") or "").strip()
        message_key = str(attempt.get("messageKey") or "").strip()
        if message:
            failures.append((attempt_status, message, message_key))

    if partial_result is not None:
        return partial_result
    result.pop("noCredentials", None)
    final_status = "oauth-unavailable" if credential_only else "api-error"
    priority: tuple[str, ...]
    if credential_only:
        priority = ("unauthorized", "oauth-expired", "oauth-unavailable", "missing-oauth")
        fallback_message = "Antigravity sign-in isn't available — sign in again to restore usage."
        fallback_key = "antigravity-sign-in-unavailable"
    else:
        priority = ("api-error", "api-empty", "unauthorized", "oauth-expired", "oauth-unavailable", "missing-oauth")
        fallback_message = "Couldn't load Antigravity usage — try again soon."
        fallback_key = "unreachable"
    chosen_message = ""
    chosen_key = ""
    for wanted in priority:
        match = next(((msg, mkey) for st, msg, mkey in failures if st == wanted), None)
        if match is not None:
            chosen_message, chosen_key = match
            break
    if not chosen_message and failures:
        chosen_message, chosen_key = failures[0][1], failures[0][2]
    result.update(
        status=final_status,
        message=chosen_message or fallback_message,
        messageKey=chosen_key or fallback_key,
    )
    return result


def _fill_missing_gemini_lanes(
    summary_lanes: list[dict[str, Any]],
    base_url: str,
    access_token: str,
    timeout: float,
    code_assist: Any,
    session: HttpsKeepAliveSession | None = None,
) -> list[dict[str, Any]]:
    if not summary_lanes or any(lane.get("label") == "Gemini" for lane in summary_lanes):
        return summary_lanes
    # Only agy's own host counts its usage: prod's summary still lists a Gemini group, but it
    # never moves for an account agy runs on the daily channel.
    # → tests/test_providers.py::test_antigravity_daily_summary_without_gemini_never_reads_prod
    project_id = antigravity_project_id(code_assist)
    status, models = antigravity_bearer_json(
        "/v1internal:fetchAvailableModels", access_token,
        {"project": project_id} if project_id else {}, timeout, base_url=base_url, session=session)
    parsed = parse_antigravity_limits(models) if status == 200 else []
    gemini = next((lane for lane in parsed if lane.get("label") == "Gemini"), None)
    if gemini is None:
        return summary_lanes
    if _gemini_quota_is_five_hour(models):
        gemini = {**gemini, "sublabel": "5-hour", "sublabelKey": "5-hour", "window": "5h"}
    return [gemini] + summary_lanes


# fetchAvailableModels' per-model quota carries no window name, only a reset time; one due
# within five hours can only be the 5-hour window. Daily sends no weekly Gemini figure at all.
# → tests/test_providers.py::test_antigravity_daily_gemini_fill_is_labelled_by_its_reset
_FIVE_HOUR_WINDOW_SECONDS = 5 * 3600 + 120


def _gemini_quota_is_five_hour(models: Any) -> bool:
    gemini = [e for e in antigravity_model_entries(models) if "gemini" in f"{e[0]} {e[1]}".lower()]
    if not gemini:
        return False
    reset = min(gemini, key=lambda e: e[2])[3]
    try:
        ts = dt.datetime.fromisoformat(reset)
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    left = (ts - dt.datetime.now(dt.UTC)).total_seconds()
    return 0 < left <= _FIVE_HOUR_WINDOW_SECONDS


def _start_summary_worker(
    base_url: str,
    access_token: str,
    timeout: float,
) -> tuple[threading.Thread, dict[str, Any]]:
    """Run ``/v1internal:retrieveUserQuotaSummary`` on a daemon thread with its own session."""
    box: dict[str, Any] = {"result": None, "error": None}

    def _run() -> None:
        with _antigravity_https_session() as worker_session:
            try:
                box["result"] = antigravity_bearer_json(
                    "/v1internal:retrieveUserQuotaSummary",
                    access_token,
                    {},
                    timeout,
                    base_url=base_url,
                    session=worker_session,
                )
            except BaseException as exc:
                box["error"] = exc

    worker = threading.Thread(
        target=_run,
        name="tallybar-antigravity-summary",
        daemon=True,
    )
    worker.start()
    return worker, box


def run_antigravity_remote_with_credentials(
    credentials: dict[str, Any],
    path: Path,
    raw_data: dict[str, Any],
    source_name: str,
    timeout: float,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "label": "Antigravity",
        "status": "missing-oauth",
        "source": source_name,
        "message": "No saved Antigravity sign-in found — open Antigravity or sign in again.",
        "messageKey": "antigravity-no-saved-sign-in",
        "limits": [],
    }
    access_token = str(credentials.get("access_token") or credentials.get("accessToken") or "").strip()
    if not access_token:
        result.update(
            status="missing-oauth",
            message="Antigravity sign-in is incomplete — open Antigravity or sign in again.",
            messageKey="antigravity-sign-in-incomplete",
        )
        return result

    expiry = antigravity_token_expiry_seconds(credentials)
    if expiry is not None and expiry <= time.time() + 60:
        refreshed = refresh_antigravity_credentials(credentials, path, raw_data, timeout)
        if not refreshed:
            result.update(
                status="oauth-expired",
                message="Antigravity sign-in expired — open Antigravity or sign in again.",
                messageKey="antigravity-sign-in-expired",
            )
            return result
        access_token = refreshed

    metadata = {
        "metadata": {
            "ideType": "ANTIGRAVITY",
            "platform": "PLATFORM_UNSPECIFIED",
            "pluginType": "GEMINI",
        }
    }
    base_url = f"https://{antigravity_cloudcode_host()}"
    deadline = time.time() + max(0.1, timeout)

    with _antigravity_https_session() as session:
        # Run retrieveUserQuotaSummary concurrently with loadCodeAssist: it takes an empty
        # body and has no dependency on loadCodeAssist, cutting the happy path from 2 RTTs to 1.
        summary_worker, summary_box = _start_summary_worker(base_url, access_token, timeout)
        status, code_assist = antigravity_bearer_json(
            "/v1internal:loadCodeAssist", access_token, metadata, timeout, base_url=base_url, session=session)
        if status == 401:
            # Keep 401 token refresh single-flight on the caller thread, then retry both RPCs.
            refreshed = refresh_antigravity_credentials(credentials, path, raw_data, timeout)
            if refreshed:
                access_token = refreshed
                summary_worker, summary_box = _start_summary_worker(base_url, access_token, timeout)
                status, code_assist = antigravity_bearer_json(
                    "/v1internal:loadCodeAssist", access_token, metadata, timeout, base_url=base_url, session=session)
        # Evaluate loadCodeAssist's 401 and non-200/403 status gates BEFORE inspecting or raising
        # any error from the concurrent summary thread so error precedence stays identical.
        if status == 401:
            result.update(
                status="unauthorized",
                message="Antigravity sign-in was rejected — sign in again to restore usage.",
                messageKey="antigravity-unauthorized",
            )
            return result
        if status not in (200, 403):
            result.update(
                status="api-error",
                message="Couldn't reach Antigravity — try again soon.",
                messageKey="unreachable",
            )
            return result

        tier = ""
        if isinstance(code_assist, dict):
            plan_info = code_assist.get("planInfo") or {}
            tier_info = code_assist.get("currentTier") or {}
            if isinstance(plan_info, dict):
                tier = str(plan_info.get("planType") or "").strip()
            if not tier and isinstance(tier_info, dict):
                tier = str(tier_info.get("name") or "").strip()

        # PRIMARY: retrieveUserQuotaSummary (empty body) — the exact per-group, 5h + weekly view agy's
        # /usage shows. Four lanes (Gemini + Claude·GPT, each 5-hour and weekly). Tagged with
        # ``limitsSource: "quota-summary"`` so choose_antigravity_result prefers it over the local LS's
        # single-window GetUserStatus lanes (the cloud summary is the only source of the windowed view).
        summary_worker.join(timeout=clamp_to_deadline(timeout, deadline))
        if summary_worker.is_alive():
            raise TimeoutError("Antigravity retrieveUserQuotaSummary timed out")
        if summary_box["error"] is not None:
            raise summary_box["error"]
        summary_status, summary = summary_box["result"]
        summary_lanes = parse_antigravity_quota_summary(summary) if summary_status == 200 else []
        summary_lanes = _fill_missing_gemini_lanes(
            summary_lanes, base_url, access_token, timeout, code_assist, session=session)
        if summary_lanes:
            result.update(
                status="ok",
                source=source_name,
                message="Read Antigravity quota summary (5h + weekly per group)",
                limits=summary_lanes,
                limitsSource="quota-summary",
            )
            result.pop("messageKey", None)
            if tier:
                result["tier"] = tier
            return result

        # FALLBACK (summary unavailable): the legacy fetchAvailableModels / retrieveUserQuota path.
        project_id = antigravity_project_id(code_assist)
        model_body = {"project": project_id} if project_id else {}
        status, models = antigravity_bearer_json(
            "/v1internal:fetchAvailableModels", access_token, model_body, timeout, base_url=base_url, session=session)
        limits = parse_antigravity_limits(models) if status == 200 else []
        # fetchAvailableModels is the ONLY legacy source that returns the full model set (Gemini +
        # Claude/GPT) on the real session reset window. When it fails (this account commonly gets 403
        # PERMISSION_DENIED), retrieveUserQuota answers 200 but with a PARTIAL, Gemini-only view on a
        # different (daily) window. That's enough to prove we're authenticated, but NOT a faithful
        # session-lane reading — presenting it would fabricate "0% used" for the Claude/GPT lane it
        # omits and show the wrong reset window. So we flag it ``partial``: the caller surfaces
        # last-known lanes instead of a confident wrong number.
        partial = False
        if not limits:
            quota_status, quota = antigravity_bearer_json(
                "/v1internal:retrieveUserQuota", access_token, model_body, timeout, base_url=base_url, session=session)
            if quota_status == 200:
                limits = parse_antigravity_limits(quota)
                if limits:
                    partial = True
        if not limits:
            result.update(
                status="api-empty",
                message="No Antigravity usage data available right now — try again soon.",
                messageKey="no-usage-limits",
            )
            return result

        if partial:
            # Degraded-but-authenticated read: DON'T emit lanes here (no fabricated 0% for the models
            # the partial daily-quota response omits). build_snapshot detects this ``partial`` status
            # and grafts the last-known lanes from the cached snapshot (tagged ``stale``) so the widget
            # freezes the previous reading instead of a confident wrong number. (The snapshot cache
            # alone does NOT freeze them — the other live providers cause it to be overwritten — which
            # is exactly why the carry-forward lives in build_snapshot.)
            result.update(
                status="partial",
                source=source_name,
                message=ANTIGRAVITY_PARTIAL_UNAVAILABLE_MESSAGE,
                messageKey="antigravity-partial-unavailable",
                limits=[],
            )
        else:
            result.update(
                status="ok",
                source=source_name,
                message="Read Antigravity Cloud Code model usage",
                limits=normalized_antigravity_lanes(limits, include_missing=True),
            )
            result.pop("messageKey", None)
        if tier:
            result["tier"] = tier
        return result





def _local_quota_summary(origin: str, token: str, timeout: float) -> list[dict[str, Any]]:
    """The desktop language server's own RetrieveUserQuotaSummary, as quota-summary lanes."""
    try:
        status, data = post_local_json(
            f"{origin}{_LS_RPC_BASE}/RetrieveUserQuotaSummary", token, min(timeout, 3.0))
    except Exception:
        return []
    if status != 200 or not isinstance(data, dict):
        return []
    return parse_antigravity_quota_summary(data.get("response", data))


def _probe_local_status(origin: str, port: int, token: str, timeout: float) -> dict[str, Any] | None:
    path = "/exa.language_server_pb.LanguageServerService/GetUserStatus"
    try:
        status, data = post_local_json(f"{origin}{path}", token, min(timeout, 3.0))
    except CertPinError:
        raise
    except Exception:
        return None
    if status != 200:
        return None
    limits = parse_antigravity_limits(data)
    lanes = normalized_antigravity_lanes(limits, include_missing=True)

    summary_lanes = _local_quota_summary(origin, token, timeout)
    if summary_lanes:
        limits = lanes = summary_lanes
    credit_balance, credit_limit = antigravity_credit_state(data)
    if credit_limit is not None:
        lanes.append(credit_limit)
    provider: dict[str, Any] = {
        "label": "Antigravity",
        "status": "ok" if limits else "api-empty",
        "source": f"local-antigravity:{port}",
        "message": "Read Antigravity local language-server status",
        "limits": lanes,
    }
    if not limits:
        provider["messageKey"] = "no-usage-limits"
    if summary_lanes:
        provider["limitsSource"] = "quota-summary"
    tier = antigravity_tier(data)
    if tier:
        provider["tier"] = tier
    if credit_balance is not None:
        provider["creditBalance"] = credit_balance
    return provider


def run_antigravity_local(timeout: float) -> dict[str, Any]:
    result: dict[str, Any] = {
        "label": "Antigravity",
        "status": "not-running",
        "source": "local-antigravity",
        "message": ANTIGRAVITY_NOT_RUNNING,
        "messageKey": "antigravity-not-running",
        "limits": [],
    }
    proc = find_antigravity_process()
    if not proc:
        if not antigravity_installed():
            result.update(
                status="missing-cli",
                message=ANTIGRAVITY_NOT_INSTALLED,
                messageKey="antigravity-not-installed",
            )
        return result
    pid, token, scheme = proc
    daemon_targets = list(_daemon_endpoints.get(pid) or ())
    tried: set[tuple[str, int]] = set()
    pin_failed_ports: set[int] = set()
    suppress_http = False
    session = _LocalRpcSession()
    prev_session = getattr(_LOCAL_RPC_SESSION, "session", None)
    _LOCAL_RPC_SESSION.session = session
    try:
        for s, port in daemon_targets:
            if port in pin_failed_ports or (s == "http" and suppress_http):
                continue
            tried.add((s, port))
            try:
                provider = _probe_local_status(f"{s}://127.0.0.1:{port}", port, token, timeout)
            except CertPinError:
                pin_failed_ports.add(port)
                suppress_http = True
                continue
            if provider is not None:
                return provider
        ports, _lsof_error = antigravity_ports(pid)
        if not ports and not daemon_targets:
            result.update(
                status="no-port",
                message="Antigravity is running, but TallyBar couldn't connect to it yet. Wait a moment and retry.",
                messageKey="antigravity-connecting",
            )
            return result
        schemes = (scheme, "http" if scheme == "https" else "https")
        for port in ports:
            for s in schemes:
                if (s, port) in tried or port in pin_failed_ports or (s == "http" and suppress_http):
                    continue
                try:
                    provider = _probe_local_status(f"{s}://127.0.0.1:{port}", port, token, timeout)
                except CertPinError:
                    pin_failed_ports.add(port)
                    suppress_http = True
                    break
                if provider is not None:
                    return provider
        result.update(
            status="api-error",
            message="Antigravity didn't respond with usage data. Try again in a moment.",
            messageKey="antigravity-no-response",
        )
        return result
    finally:
        _LOCAL_RPC_SESSION.session = prev_session
        session.close()


def apply_google_one_credits(antigravity: dict[str, Any], google_one: dict[str, Any] | None) -> None:
    """Surface the real Google One AI credit balance in the Antigravity section.

    The Antigravity language server reports Code Assist "Pro" prompt/flow credits
    (e.g. 500/100 against a 50k/150k monthly pool). For a Google AI Ultra/Pro
    subscriber those are the wrong metric — they render as a misleading ~100%-used
    "Credits" bar — so the real AI credit pool from one.google.com/ai/activity
    replaces them: the plan-status credit bar is dropped, and the credit balance is
    set to the Google One figure (or cleared if it could not be fetched).
    """
    if not isinstance(antigravity, dict):
        return
    lanes = antigravity.get("limits")
    if isinstance(lanes, list):
        antigravity["limits"] = [
            lane
            for lane in lanes
            if not (isinstance(lane, dict) and lane.get("reset") == "Monthly credit pool")
        ]
    balance = google_one.get("creditBalance") if isinstance(google_one, dict) else None
    if isinstance(balance, dict):
        antigravity["creditBalance"] = balance
        return
    existing = antigravity.get("creditBalance")
    if isinstance(existing, dict) and existing.get("source") == "antigravity-plan-status":
        antigravity.pop("creditBalance", None)



