"""Browser cookie extraction: Chromium, Firefox, and session aggregation.

Reads cookies from browser SQLite stores, decrypts Chromium-encrypted values
using KWallet-stored safe-storage passwords, and assembles cookie jars for
HTTP requests to provider APIs.
"""
from __future__ import annotations

import contextlib
import dataclasses
import glob
import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import urllib.parse
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from typing import Any, Callable

from crypto import GCM_TAG_LEN, LINUX_IV, SALT, KWalletClient, OpenSslEvp, SecretServiceClient


@dataclasses.dataclass(frozen=True)
class BrowserCookie:
    browser: str
    profile: str
    host: str
    name: str
    path: str
    value: str
    secure: bool
    expires_utc: int | None = None       # raw store value (browser-specific epoch/unit)
    # Normalized to unix seconds by the readers (None = session cookie / unknown).
    expires_unix: float | None = None
    last_used_unix: float | None = None


@dataclasses.dataclass(frozen=True)
class CookieStore:
    browser: str
    family: str
    profile: str
    path: Path


def discover_cookie_stores(home: Path) -> list[CookieStore]:
    patterns: list[tuple[str, str, str]] = [
        ("Chrome", "chrome", ".config/google-chrome/*/Cookies"),
        ("Chrome", "chrome", ".config/google-chrome/*/Network/Cookies"),
        ("Chromium", "chromium", ".config/chromium/*/Cookies"),
        ("Chromium", "chromium", ".config/chromium/*/Network/Cookies"),
        ("Brave", "brave", ".config/BraveSoftware/Brave-Browser/*/Cookies"),
        ("Brave", "brave", ".config/BraveSoftware/Brave-Browser/*/Network/Cookies"),
        ("Edge", "chrome", ".config/microsoft-edge/*/Cookies"),
        ("Edge", "chrome", ".config/microsoft-edge/*/Network/Cookies"),
        ("Antigravity", "antigravity", ".config/Antigravity/Cookies"),
        ("Antigravity", "antigravity", ".config/Antigravity/Network/Cookies"),
        ("Antigravity Gemini", "electron", ".gemini/antigravity-browser-profile/*/Cookies"),
        ("Antigravity Gemini", "electron", ".gemini/antigravity-browser-profile/*/Network/Cookies"),
        ("AI Usage Monitor", "antigravity", ".config/ai-usage-monitor/Cookies"),
        # Flatpak Chromium-family stores under ~/.var/app/ (distinct browser names prevent
        # select_session_cookies from merging profiles that share a folder name like Default).
        ("Chrome (Flatpak)", "chrome", ".var/app/com.google.Chrome/config/google-chrome/*/Cookies"),
        ("Chrome (Flatpak)", "chrome", ".var/app/com.google.Chrome/config/google-chrome/*/Network/Cookies"),
        ("Chromium (Flatpak)", "chromium", ".var/app/org.chromium.Chromium/config/chromium/*/Cookies"),
        ("Chromium (Flatpak)", "chromium", ".var/app/org.chromium.Chromium/config/chromium/*/Network/Cookies"),
        ("Chromium (Flatpak)", "chromium", ".var/app/io.github.ungoogled_software.ungoogled_chromium/config/chromium/*/Cookies"),
        ("Chromium (Flatpak)", "chromium", ".var/app/io.github.ungoogled_software.ungoogled_chromium/config/chromium/*/Network/Cookies"),
        ("Brave (Flatpak)", "brave", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser/*/Cookies"),
        ("Brave (Flatpak)", "brave", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser/*/Network/Cookies"),
        ("Edge (Flatpak)", "chrome", ".var/app/com.microsoft.Edge/config/microsoft-edge/*/Cookies"),
        ("Edge (Flatpak)", "chrome", ".var/app/com.microsoft.Edge/config/microsoft-edge/*/Network/Cookies"),
        # Snap Chromium-family stores under real ~/snap/<pkg>/common/ paths (not current/ symlinks,
        # so sqlite_copy's O_NOFOLLOW guarantee stays intact).
        ("Chromium (Snap)", "chromium", "snap/chromium/common/chromium/*/Cookies"),
        ("Chromium (Snap)", "chromium", "snap/chromium/common/chromium/*/Network/Cookies"),
        ("Brave (Snap)", "brave", "snap/brave/common/.config/BraveSoftware/Brave-Browser/*/Cookies"),
        ("Brave (Snap)", "brave", "snap/brave/common/.config/BraveSoftware/Brave-Browser/*/Network/Cookies"),
    ]
    stores: list[CookieStore] = []
    seen: set[Path] = set()
    for browser, family, pattern in patterns:
        for match in glob.glob(str(home / pattern)):
            path = Path(match)
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            profile = path.parent.name if path.parent.name != "Network" else path.parent.parent.name
            stores.append(CookieStore(browser, family, profile, path))
    return stores


def discover_firefox_cookie_stores(home: Path) -> list[Path]:
    patterns = [
        ".mozilla/firefox/*/cookies.sqlite",
        ".config/mozilla/firefox/*/cookies.sqlite",
        ".var/app/org.mozilla.firefox/.mozilla/firefox/*/cookies.sqlite",
        ".var/app/org.mozilla.firefox/config/mozilla/firefox/*/cookies.sqlite",
        "snap/firefox/common/.mozilla/firefox/*/cookies.sqlite",
    ]
    paths: list[Path] = []
    seen: set[Path] = set()
    for pattern in patterns:
        for match in glob.glob(str(home / pattern)):
            path = Path(match)
            if path.is_file() and path not in seen:
                seen.add(path)
                paths.append(path)
    return paths


# Chromium stores times as MICROSECONDS since 1601-01-01 (the Windows FILETIME epoch).
_CHROMIUM_EPOCH_OFFSET = 11_644_473_600


def _chromium_time_unix(value: object) -> float | None:
    """Chromium ``expires_utc``/``last_access_utc`` -> unix seconds; 0/absent -> None."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    return float(value) / 1_000_000.0 - _CHROMIUM_EPOCH_OFFSET


def _unix_time_any_unit(value: object) -> float | None:
    """A unix-epoch timestamp in seconds, milliseconds or microseconds -> seconds.

    Firefox changed ``moz_cookies.expiry`` from seconds to MILLISECONDS (observed live:
    1.78e12) while ``lastAccessed``/``creationTime`` are microseconds, so the unit is taken
    from the magnitude: any real date in s is < 1e11, in ms < 1e14, else us."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    v = float(value)
    if v < 1e11:
        return v
    if v < 1e14:
        return v / 1_000.0
    return v / 1_000_000.0


def _cookie_tmp_base() -> str | None:
    # Prefer XDG_RUNTIME_DIR: a per-user 0700 tmpfs dir cleared at logout, so the
    # full browser cookie DB copy never lingers on shared /tmp. Fall back to the
    # default tempdir when the env var is unset or doesn't point at a real dir.
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base and os.path.isdir(base):
        return base
    return None


def _sweep_stale_cookie_dirs() -> None:
    # A SIGKILL mid-copy strands a tallybar-cookie-* dir until reboot. Best-effort
    # remove owned, real (non-symlink) dirs older than 1h from both candidate bases.
    # Never follows or deletes through a symlink; never raises.
    try:
        bases = {tempfile.gettempdir()}
        rt = _cookie_tmp_base()
        if rt:
            bases.add(rt)
        cutoff = time.time() - 3600
        for base in bases:
            try:
                names = os.listdir(base)
            except OSError:
                continue
            for name in names:
                if not name.startswith("tallybar-cookie-"):
                    continue
                target = os.path.join(base, name)
                try:
                    st = os.lstat(target)
                except OSError:
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    continue
                if st.st_uid != os.getuid():
                    continue
                if st.st_mtime >= cutoff:
                    continue
                shutil.rmtree(target, ignore_errors=True)
    except Exception:
        pass


@contextlib.contextmanager
def sqlite_copy(path: Path):
    _sweep_stale_cookie_dirs()
    with tempfile.TemporaryDirectory(prefix="tallybar-cookie-", dir=_cookie_tmp_base()) as tmp_dir:
        os.chmod(tmp_dir, 0o700)
        tmp = Path(tmp_dir) / path.name
        
        def secure_copy(src: Path, dst: Path) -> None:
            # Open src with O_NOFOLLOW so the symlink refusal and the open are a
            # single atomic syscall — no TOCTOU window where src could be swapped
            # for a symlink between an is_symlink() check and the copy. ELOOP
            # (symlink) raises OSError. dst is created fresh in a 0700 temp dir at 0600.
            try:
                src_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
            except OSError as exc:
                raise ValueError(f"Security error: Refusing to copy symlink {src}") from exc
            with os.fdopen(src_fd, "rb") as fsrc:
                dst_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(dst_fd, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)

        success = False
        try:
            secure_copy(path, tmp)
            
            wal = path.with_name(path.name + "-wal")
            shm = path.with_name(path.name + "-shm")
            if wal.exists():
                try:
                    secure_copy(wal, tmp.with_name(tmp.name + "-wal"))
                except (OSError, ValueError):
                    pass
            if shm.exists():
                try:
                    secure_copy(shm, tmp.with_name(tmp.name + "-shm"))
                except (OSError, ValueError):
                    pass
            success = True
        except (OSError, ValueError):
            pass

        if success:
            yield tmp
        else:
            yield None


def chromium_key_candidates(family: str, passwords: dict[str, list[bytes]]) -> list[bytes]:
    candidates: list[bytes] = []
    # `family` first (most specific), then every known bucket. "electron" precedes the
    # generic catch-all so the Antigravity Gemini browser profile (an Electron app) tries
    # its own key before the merged pool. NOTE: a v11 cookie whose Electron Safe Storage
    # key was rotated in KWallet is unrecoverable by any key here — that's a keyring fact,
    # not a bug (those Gemini domains are also covered by the Chrome cookie store).
    for bucket in (family, "chrome", "chromium", "brave", "antigravity", "electron", "generic"):
        for password in passwords.get(bucket, []):
            if password not in candidates:
                candidates.append(password)
    # "peanuts" is Chromium's hardcoded fallback password on Linux if KWallet is bypassed.
    if b"peanuts" not in candidates:
        candidates.append(b"peanuts")
    return candidates


@dataclasses.dataclass(frozen=True)
class _DerivedChromiumKeys:
    key_128: bytes
    key_256_sha1: bytes
    key_256_sha256: bytes


def _derive_chromium_keys(family: str, passwords: dict[str, list[bytes]]) -> list[_DerivedChromiumKeys]:
    derived: list[_DerivedChromiumKeys] = []
    for password in chromium_key_candidates(family, passwords):
        # Linux Chromium derives cookie keys with exactly one PBKDF2-HMAC iteration.
        # This is a hardcoded Chromium requirement, not a TallyBar design choice.
        derived.append(
            _DerivedChromiumKeys(
                key_128=hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 16),
                key_256_sha1=hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 32),
                key_256_sha256=hashlib.pbkdf2_hmac("sha256", password, SALT, 1, 32),
            )
        )
    return derived


def _decode_plaintext_with_digest(plaintext: bytes, host_digest: bytes) -> str | None:
    if plaintext.startswith(host_digest):
        variants: tuple[bytes, ...] = (plaintext[32:], plaintext)
    else:
        variants = (plaintext,)
    for value in variants:
        try:
            decoded = value.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "\x00" not in decoded:
            return decoded
    return None


def decode_plaintext(host: str, plaintext: bytes) -> str | None:
    return _decode_plaintext_with_digest(plaintext, hashlib.sha256(host.encode("utf-8")).digest())


def _decrypt_chromium_value_with_keys(
    decryptor: Any,
    host_digest: bytes,
    encrypted: bytes,
    derived_keys: list[_DerivedChromiumKeys],
) -> str | None:
    if not encrypted:
        return ""
    if not (encrypted.startswith(b"v10") or encrypted.startswith(b"v11")):
        return _decode_plaintext_with_digest(encrypted, host_digest)

    body = encrypted[3:]
    can_gcm = len(body) > 12 + GCM_TAG_LEN
    if can_gcm:
        nonce = body[:12]
        ciphertext = body[12:-GCM_TAG_LEN]
        tag = body[-GCM_TAG_LEN:]

    for keys in derived_keys:
        try:
            plaintext = decryptor.decrypt_aes_128_cbc(keys.key_128, LINUX_IV, body)
            decoded = _decode_plaintext_with_digest(plaintext, host_digest)
            if decoded is not None:
                return decoded
        except Exception:
            pass

        if can_gcm:
            for key_256 in (keys.key_256_sha1, keys.key_256_sha256):
                try:
                    plaintext = decryptor.decrypt_aes_256_gcm(key_256, nonce, ciphertext, tag)
                    decoded = _decode_plaintext_with_digest(plaintext, host_digest)
                    if decoded is not None:
                        return decoded
                except Exception:
                    pass
    return None


def decrypt_chromium_value(
    crypto: OpenSslEvp,
    host: str,
    encrypted: bytes,
    family: str,
    passwords: dict[str, list[bytes]],
) -> str | None:
    if not encrypted:
        return ""
    host_digest = hashlib.sha256(host.encode("utf-8")).digest()
    if not (encrypted.startswith(b"v10") or encrypted.startswith(b"v11")):
        return _decode_plaintext_with_digest(encrypted, host_digest)

    body = encrypted[3:]
    for password in chromium_key_candidates(family, passwords):
        # Linux Chromium derives cookie keys with exactly one PBKDF2-HMAC-SHA1 iteration.
        # This is a hardcoded Chromium requirement, not a TallyBar design choice.
        key_128 = hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 16)
        try:
            plaintext = crypto.decrypt_aes_128_cbc(key_128, LINUX_IV, body)
            decoded = _decode_plaintext_with_digest(plaintext, host_digest)
            if decoded is not None:
                return decoded
        except Exception:
            pass

        if len(body) > 12 + GCM_TAG_LEN:
            nonce = body[:12]
            ciphertext = body[12:-GCM_TAG_LEN]
            tag = body[-GCM_TAG_LEN:]
            for digest in ("sha1", "sha256"):
                key_256 = hashlib.pbkdf2_hmac(digest, password, SALT, 1, 32)
                try:
                    plaintext = crypto.decrypt_aes_256_gcm(key_256, nonce, ciphertext, tag)
                    decoded = _decode_plaintext_with_digest(plaintext, host_digest)
                    if decoded is not None:
                        return decoded
                except Exception:
                    pass
    return None


def _query_sqlite_with_wal_retry(
    tmp: Path,
    query_fn: Callable[[sqlite3.Connection], tuple[list[BrowserCookie], dict[str, int]]],
) -> tuple[list[BrowserCookie], dict[str, int]]:
    """Open `tmp` read-only and run `query_fn` against it. A torn/corrupted copy of
    an actively-written -wal or -shm sidecar can raise sqlite3.DatabaseError not just
    at connect() time but also once a pragma/execute/fetchall actually walks the
    corrupted page — so this wraps the WHOLE query, not just the connect(). On
    DatabaseError from anywhere in query_fn, strip the sidecars and retry once
    against just the main file (the same fallback previously reachable only from a
    connect()-time failure). query_fn returns its cookies with the row counters
    of that attempt, so a discarded attempt leaves nothing behind."""

    def _attempt() -> tuple[list[BrowserCookie], dict[str, int]]:
        con = sqlite3.connect(f"file:{urllib.parse.quote(str(tmp))}?mode=ro", uri=True, timeout=1.0)
        try:
            con.row_factory = sqlite3.Row
            return query_fn(con)
        finally:
            try:
                con.close()
            except Exception:
                pass

    try:
        return _attempt()
    except sqlite3.DatabaseError:
        wal = tmp.with_name(tmp.name + "-wal")
        shm = tmp.with_name(tmp.name + "-shm")
        if wal.exists():
            try:
                wal.unlink()
            except Exception:
                pass
        if shm.exists():
            try:
                shm.unlink()
            except Exception:
                pass
        return _attempt()


def read_chromium_cookies(
    store: CookieStore,
    crypto: OpenSslEvp,
    passwords: dict[str, list[bytes]],
    domain_filter: tuple[str, ...],
) -> tuple[list[BrowserCookie], dict[str, Any]]:
    stats: dict[str, Any] = {
        "browser": store.browser,
        "profile": store.profile,
        "path": str(store.path),
        "rows": 0,
        "decrypted": 0,
        "matched": 0,
        "errors": 0,
        "undecryptedHosts": [],
    }
    cookies: list[BrowserCookie] = []
    undecrypted_hosts: set[str] = set()
    normalized_domains = _normalize_domains(domain_filter) if domain_filter else ()
    where_sql, where_params = _build_host_like_where("host_key", normalized_domains)
    use_session = isinstance(crypto, OpenSslEvp) and crypto.available is True
    with sqlite_copy(store.path) as tmp:
        if not tmp:
            stats["errors"] = 1
            return cookies, stats

        def _query(con: sqlite3.Connection) -> tuple[list[BrowserCookie], dict[str, int]]:
            counts = {"rows": 0, "matched": 0, "decrypted": 0, "errors": 0}
            found: list[BrowserCookie] = []
            undecrypted_hosts.clear()
            columns = {row["name"] for row in con.execute("pragma table_info(cookies)")}
            value_col = "value" if "value" in columns else "'' as value"
            secure_col = "is_secure" if "is_secure" in columns else "0 as is_secure"
            expiry_col = "expires_utc" if "expires_utc" in columns else "0 as expires_utc"
            access_col = "last_access_utc" if "last_access_utc" in columns else "0 as last_access_utc"
            if where_sql:
                count_row = con.execute("SELECT COUNT(*) FROM cookies").fetchone()
                counts["rows"] = int(count_row[0]) if count_row is not None else 0
                rows = con.execute(
                    f"""
                    select host_key, name, path, {value_col}, encrypted_value, {secure_col}, {expiry_col},
                           {access_col}
                    from cookies
                    {where_sql}
                    """,
                    where_params,
                )
            else:
                rows = con.execute(
                    f"""
                    select host_key, name, path, {value_col}, encrypted_value, {secure_col}, {expiry_col},
                           {access_col}
                    from cookies
                    """
                )
            derived_keys: list[_DerivedChromiumKeys] | None = None
            evp_session: Any = None
            host_digests: dict[str, bytes] = {}
            with contextlib.ExitStack() as stack:
                for row in rows:
                    if not where_sql:
                        counts["rows"] += 1
                    host = str(row["host_key"] or "")
                    if normalized_domains and not _host_matches_normalized(host, normalized_domains):
                        continue
                    counts["matched"] += 1
                    value = str(row["value"] or "")
                    encrypted = bytes(row["encrypted_value"] or b"")
                    if not value and encrypted:
                        if not (encrypted.startswith(b"v10") or encrypted.startswith(b"v11")):
                            host_digest = host_digests.get(host)
                            if host_digest is None:
                                host_digest = hashlib.sha256(host.encode("utf-8")).digest()
                                host_digests[host] = host_digest
                            decrypted = _decode_plaintext_with_digest(encrypted, host_digest)
                        elif use_session:
                            host_digest = host_digests.get(host)
                            if host_digest is None:
                                host_digest = hashlib.sha256(host.encode("utf-8")).digest()
                                host_digests[host] = host_digest
                            if derived_keys is None:
                                derived_keys = _derive_chromium_keys(store.family, passwords)
                            if evp_session is None:
                                evp_session = stack.enter_context(crypto.session())
                            decrypted = _decrypt_chromium_value_with_keys(
                                evp_session, host_digest, encrypted, derived_keys
                            )
                        else:
                            decrypted = decrypt_chromium_value(crypto, host, encrypted, store.family, passwords)
                        if decrypted is None:
                            counts["errors"] += 1
                            undecrypted_hosts.add(host)
                            continue
                        value = decrypted
                        counts["decrypted"] += 1
                    if not value:
                        continue
                    found.append(
                        BrowserCookie(
                            browser=store.browser,
                            profile=store.profile,
                            host=host,
                            name=str(row["name"] or ""),
                            path=str(row["path"] or "/"),
                            value=value,
                            secure=bool(row["is_secure"]),
                            expires_utc=int(row["expires_utc"] or 0),
                            expires_unix=_chromium_time_unix(row["expires_utc"]),
                            last_used_unix=_chromium_time_unix(row["last_access_utc"]),
                        )
                    )
            return found, counts

        try:
            cookies, counts = _query_sqlite_with_wal_retry(tmp, _query)
            stats.update(counts)
            stats["undecryptedHosts"] = sorted(undecrypted_hosts)
        except Exception:
            stats["errors"] += 1
    return cookies, stats


def read_firefox_cookies(path: Path, domain_filter: tuple[str, ...]) -> tuple[list[BrowserCookie], dict[str, Any]]:
    stats: dict[str, Any] = {
        "browser": "Firefox",
        "profile": path.parent.name,
        "path": str(path),
        "rows": 0,
        "decrypted": 0,
        "matched": 0,
        "errors": 0,
    }
    cookies: list[BrowserCookie] = []
    normalized_domains = _normalize_domains(domain_filter) if domain_filter else ()
    where_sql, where_params = _build_host_like_where("host", normalized_domains)
    with sqlite_copy(path) as tmp:
        if not tmp:
            stats["errors"] = 1
            return cookies, stats

        def _query(con: sqlite3.Connection) -> tuple[list[BrowserCookie], dict[str, int]]:
            counts = {"rows": 0, "matched": 0, "errors": 0}
            found: list[BrowserCookie] = []
            columns = {r["name"] for r in con.execute("pragma table_info(moz_cookies)")}
            access_col = "lastAccessed" if "lastAccessed" in columns else "0 as lastAccessed"
            if where_sql:
                count_row = con.execute("SELECT COUNT(*) FROM moz_cookies").fetchone()
                counts["rows"] = int(count_row[0]) if count_row is not None else 0
                rows = con.execute(
                    f"select host, name, path, value, isSecure, expiry, {access_col} from moz_cookies {where_sql}",
                    where_params,
                )
            else:
                rows = con.execute(
                    f"select host, name, path, value, isSecure, expiry, {access_col} from moz_cookies"
                )
            for row in rows:
                if not where_sql:
                    counts["rows"] += 1
                host = str(row["host"] or "")
                if normalized_domains and not _host_matches_normalized(host, normalized_domains):
                    continue
                counts["matched"] += 1
                value = str(row["value"] or "")
                if value:
                    found.append(
                        BrowserCookie(
                            browser="Firefox",
                            profile=path.parent.name,
                            host=host,
                            name=str(row["name"] or ""),
                            path=str(row["path"] or "/"),
                            value=value,
                            secure=bool(row["isSecure"]),
                            expires_utc=int(row["expiry"] or 0),
                            expires_unix=_unix_time_any_unit(row["expiry"]),
                            last_used_unix=_unix_time_any_unit(row["lastAccessed"]),
                        )
                    )
            return found, counts

        try:
            cookies, counts = _query_sqlite_with_wal_retry(tmp, _query)
            stats.update(counts)
        except Exception:
            stats["errors"] += 1
    return cookies, stats


def _normalize_domains(domains: tuple[str, ...]) -> tuple[str, ...]:
    """Normalize target domains once and collapse subdomains covered by a parent domain."""
    normed = list(dict.fromkeys(domain.lstrip(".").lower() for domain in domains))
    if not normed or "" in normed:
        return tuple(normed)
    return tuple(
        domain for domain in normed
        if not any(domain != parent and domain.endswith("." + parent) for parent in normed)
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_host_like_where(column: str, normalized_domains: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """Build a parameterized SQLite LIKE superset filter, or empty strings to fall back."""
    if not normalized_domains or any(not domain for domain in normalized_domains):
        return "", ()
    clauses = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for _ in normalized_domains)
    params = tuple(f"%{_escape_like(domain)}" for domain in normalized_domains)
    return f"WHERE {clauses}", params


def _host_matches_normalized(host: str, normalized_domains: tuple[str, ...]) -> bool:
    normalized = host.lstrip(".").lower()
    for domain in normalized_domains:
        if normalized == domain or normalized.endswith("." + domain):
            return True
    return False


def host_matches_any(host: str, domains: tuple[str, ...]) -> bool:
    normalized = host.lstrip(".").lower()
    for domain in domains:
        domain = domain.lstrip(".").lower()
        if normalized == domain or normalized.endswith("." + domain):
            return True
    return False


def select_session_cookies(cookies: list[BrowserCookie], domains: tuple[str, ...],
                           now: float | None = None) -> list[BrowserCookie]:
    """The cookies to authenticate ``domains`` with: unexpired, and all from ONE browser
    profile — the one used most recently for these domains.

    A login session lives in one profile, so profiles are never merged. Profile choice =
    the latest ``last_used_unix`` among its matching cookies; ties (or stores without
    access times) fall back to the most cookies, then discovery order."""
    current = time.time() if now is None else now
    normalized_domains = _normalize_domains(domains)
    stores: dict[tuple[str, str], list[BrowserCookie]] = {}
    for item in cookies:
        if not _host_matches_normalized(item.host, normalized_domains):
            continue
        if item.expires_unix is not None and item.expires_unix <= current:
            continue
        stores.setdefault((item.browser, item.profile), []).append(item)
    if not stores:
        return []
    order = list(stores)

    def rank(key: tuple[str, str]) -> tuple[float, int, int]:
        items = stores[key]
        last = max((c.last_used_unix or 0.0) for c in items)
        return (last, len(items), -order.index(key))

    return stores[max(order, key=rank)]


def has_undecrypted_cookies(browser: dict[str, Any] | None, domains: tuple[str, ...]) -> bool:
    """True when any Chromium store holds cookies for ``domains`` that failed decryption."""
    browser = browser or {}
    normalized_domains = _normalize_domains(domains)
    return any(
        _host_matches_normalized(str(host), normalized_domains)
        for store in browser.get("stores") or []
        for host in store.get("undecryptedHosts") or []
    )


def pygobject_blocks_cookies(browser: dict[str, Any] | None, domains: tuple[str, ...]) -> bool:
    """True when a Chromium store holds cookies for ``domains`` that stayed encrypted because
    PyGObject is missing, so the user is signed in but the key can't be fetched from the keyring."""
    browser = browser or {}
    kw_missing = (browser.get("kwallet") or {}).get("missingDependency") == "PyGObject"
    ss_missing = (browser.get("secretService") or {}).get("missingDependency") == "PyGObject"
    if not (kw_missing or ss_missing):
        return False
    return has_undecrypted_cookies(browser, domains)


def has_session_cookies(cookies: list[BrowserCookie], domains: tuple[str, ...]) -> bool:
    """True when some profile holds unexpired cookies for ``domains``."""
    return bool(select_session_cookies(cookies, domains))


def cookiejar_for_domains(cookies: list[BrowserCookie], domains: tuple[str, ...]) -> CookieJar:
    jar = CookieJar()
    for item in select_session_cookies(cookies, domains):
        domain = item.host if item.host.startswith(".") else "." + item.host
        jar.set_cookie(
            Cookie(
                version=0,
                name=item.name,
                value=item.value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=True,
                domain_initial_dot=domain.startswith("."),
                path=item.path or "/",
                path_specified=True,
                secure=item.secure,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
        )
    return jar


def _open_kwallet_and_collect_passwords(background: bool) -> tuple[dict[str, list[bytes]], dict[str, Any]]:
    # diagnostics() is built before the `with` closes the wallet: its `available` field
    # reads the live handle, so after close() it would report false on a successful run.
    with KWalletClient(background=background) as kwallet:
        passwords = kwallet.safe_storage_passwords()
        return passwords, kwallet.diagnostics(passwords)


def _open_secret_service_and_collect_passwords(background: bool) -> tuple[dict[str, list[bytes]], dict[str, Any]]:
    # diagnostics() is built before the `with` closes the session, mirroring KWallet above.
    with SecretServiceClient(background=background) as secret_service:
        passwords = secret_service.safe_storage_passwords()
        return passwords, secret_service.diagnostics(passwords)


def _merge_password_buckets(*sources: dict[str, list[bytes]]) -> dict[str, list[bytes]]:
    merged: dict[str, list[bytes]] = {
        "chrome": [],
        "chromium": [],
        "brave": [],
        "antigravity": [],
        "electron": [],
        "generic": [],
    }
    for source in sources:
        for bucket, values in (source or {}).items():
            target = merged.setdefault(bucket, [])
            for pw in values:
                if pw not in target:
                    target.append(pw)
    return merged


def _active_keyring_label(kwallet_diag: dict[str, Any], secret_service_diag: dict[str, Any]) -> str:
    kw_status = str((kwallet_diag or {}).get("status") or "")
    ss_status = str((secret_service_diag or {}).get("status") or "")
    if kw_status == "ok" and ss_status == "ok":
        return "KWallet / Secret Service"
    if kw_status == "ok":
        return "KWallet"
    if ss_status == "ok":
        return "Secret Service"
    kw_locked = kw_status in ("wallet-locked", "wallet-state-unknown")
    ss_locked = ss_status in ("wallet-locked", "wallet-state-unknown")
    if kw_locked and ss_locked:
        return "KWallet / Secret Service"
    if kw_locked:
        return "KWallet"
    if ss_locked:
        return "Secret Service"
    return ""


async def collect_browser_sessions(timeout: float, background: bool = False) -> tuple[list[BrowserCookie], dict[str, Any]]:
    import asyncio
    from io_helpers import to_daemon_thread
    home = Path.home()
    domain_filter = (
        "claude.ai",
        "chatgpt.com",
        "openai.com",
        "auth.openai.com",
        "antigravity.google.com",
        "gemini.google.com",
        "google.com",
        "accounts.google.com",
        "generativelanguage.googleapis.com",
    )
    # KWalletClient and SecretServiceClient make synchronous Gio D-Bus round-trips: run both
    # on daemon threads, or a wedged keyring daemon parks the event loop and asyncio.wait_for
    # can't fire. Each client is closed inside its thread; diagnostics() reads cached state.
    (kwallet_passwords, kwallet_diagnostics), (secret_service_passwords, secret_service_diagnostics) = (
        await asyncio.wait_for(
            asyncio.gather(
                to_daemon_thread(_open_kwallet_and_collect_passwords, background),
                to_daemon_thread(_open_secret_service_and_collect_passwords, background),
            ),
            timeout,
        )
    )
    passwords = _merge_password_buckets(kwallet_passwords, secret_service_passwords)
    crypto_evp = OpenSslEvp()
    cookies: list[BrowserCookie] = []
    stats: list[dict[str, Any]] = []

    chromium_tasks = [
        to_daemon_thread(read_chromium_cookies, store, crypto_evp, passwords, domain_filter)
        for store in discover_cookie_stores(home)
    ]
    firefox_tasks = [
        to_daemon_thread(read_firefox_cookies, ff_path, domain_filter)
        for ff_path in discover_firefox_cookie_stores(home)
    ]

    if chromium_tasks or firefox_tasks:
        # On timeout this raises, which the orchestrator turns into an empty cookie
        # jar + "timeout" browser diagnostic.
        results = await asyncio.wait_for(
            asyncio.gather(*chromium_tasks, *firefox_tasks), timeout
        )
        for store_cookies, store_stats in results:
            cookies.extend(store_cookies)
            stats.append(store_stats)

    return cookies, {
        "kwallet": kwallet_diagnostics,
        "secretService": secret_service_diagnostics,
        "activeKeyring": _active_keyring_label(kwallet_diagnostics, secret_service_diagnostics),
        "stores": stats,
        "matchedCookies": len(cookies),
    }
