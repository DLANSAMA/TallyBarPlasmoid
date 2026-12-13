"""Browser cookie extraction: Chromium, Firefox, and session aggregation.

Reads cookies from browser SQLite stores, decrypts Chromium-encrypted values
using KWallet-stored safe-storage passwords, and assembles cookie jars for
HTTP requests to provider APIs.
"""
from __future__ import annotations

import configparser
import contextlib
import dataclasses
import errno
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

from crypto import (
    GCM_TAG_LEN,
    LINUX_IV,
    SALT,
    KeyringClient,
    KWalletClient,
    OpenSslEvp,
    SecretServiceClient,
    _empty_password_buckets,
)

_DEFAULT_KWALLET_CLIENT = KWalletClient
_DEFAULT_SECRET_SERVICE_CLIENT = SecretServiceClient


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
    display_name: str | None = None


_MAX_METADATA_BYTES = 4 * 1024 * 1024


def _read_text_nofollow(path: Path, max_bytes: int = _MAX_METADATA_BYTES) -> str | None:
    """Read a small UTF-8 text file without following symlinks (O_NOFOLLOW + regular-file check)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return None
    if len(raw) > max_bytes:
        return None
    return raw.decode("utf-8", errors="replace")


def _chromium_profile_display_names(user_data_dir: Path) -> dict[str, str]:
    """Map Chromium profile directory names to human-readable names from Local State."""
    text = _read_text_nofollow(user_data_dir / "Local State")
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    profile_obj = data.get("profile")
    if not isinstance(profile_obj, dict):
        return {}
    info_cache = profile_obj.get("info_cache")
    if not isinstance(info_cache, dict):
        return {}
    names: dict[str, str] = {}
    for dir_name, meta in info_cache.items():
        if not isinstance(dir_name, str) or not isinstance(meta, dict):
            continue
        name = meta.get("name")
        if isinstance(name, str) and name.strip():
            names[dir_name] = name.strip()
    return names


def _gecko_profile_display_names(base_dir: Path) -> dict[str, str]:
    """Map Gecko profile directory names (or full paths) to human-readable names from profiles.ini."""
    text = _read_text_nofollow(base_dir / "profiles.ini")
    if not text:
        return {}
    parser = configparser.RawConfigParser()
    try:
        parser.read_string(text)
    except configparser.Error:
        return {}
    names: dict[str, str] = {}
    for section in parser.sections():
        name = parser.get(section, "Name", fallback="").strip()
        raw_path = parser.get(section, "Path", fallback="").strip()
        if not name or not raw_path:
            continue
        is_relative = parser.get(section, "IsRelative", fallback="1").strip() != "0"
        if is_relative:
            names[raw_path] = name
            names[Path(raw_path).name] = name
        else:
            names[raw_path] = name
            names[Path(raw_path).name] = name
    return names


def discover_cookie_stores(home: Path) -> list[CookieStore]:
    patterns: list[tuple[str, str, str]] = [
        ("Chrome", "chrome", ".config/google-chrome/*/Cookies"),
        ("Chrome", "chrome", ".config/google-chrome/*/Network/Cookies"),
        ("Chromium", "chromium", ".config/chromium/*/Cookies"),
        ("Chromium", "chromium", ".config/chromium/*/Network/Cookies"),
        ("Brave", "brave", ".config/BraveSoftware/Brave-Browser/*/Cookies"),
        ("Brave", "brave", ".config/BraveSoftware/Brave-Browser/*/Network/Cookies"),
        ("Vivaldi", "vivaldi", ".config/vivaldi/*/Cookies"),
        ("Vivaldi", "vivaldi", ".config/vivaldi/*/Network/Cookies"),
        ("Vivaldi", "vivaldi", ".var/app/com.vivaldi.Vivaldi/config/vivaldi/*/Cookies"),
        ("Vivaldi", "vivaldi", ".var/app/com.vivaldi.Vivaldi/config/vivaldi/*/Network/Cookies"),
        ("Edge", "chrome", ".config/microsoft-edge/*/Cookies"),
        ("Edge", "chrome", ".config/microsoft-edge/*/Network/Cookies"),
        ("Opera", "opera", ".config/opera/Cookies"),
        ("Opera", "opera", ".config/opera/Network/Cookies"),
        ("Opera", "opera", ".config/opera/*/Cookies"),
        ("Opera", "opera", ".config/opera/*/Network/Cookies"),
        ("Opera (Flatpak)", "opera", ".var/app/com.opera.Opera/config/opera/Cookies"),
        ("Opera (Flatpak)", "opera", ".var/app/com.opera.Opera/config/opera/Network/Cookies"),
        ("Opera (Flatpak)", "opera", ".var/app/com.opera.Opera/config/opera/*/Cookies"),
        ("Opera (Flatpak)", "opera", ".var/app/com.opera.Opera/config/opera/*/Network/Cookies"),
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
    display_cache: dict[Path, dict[str, str]] = {}
    for browser, family, pattern in patterns:
        for match in glob.glob(str(home / pattern)):
            path = Path(match)
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            profile_dir = path.parent if path.parent.name != "Network" else path.parent.parent
            profile = profile_dir.name
            user_data_dir = profile_dir.parent
            if user_data_dir not in display_cache:
                display_cache[user_data_dir] = _chromium_profile_display_names(user_data_dir)
            display_name = display_cache[user_data_dir].get(profile)
            stores.append(CookieStore(browser, family, profile, path, display_name=display_name))
    return stores


def discover_gecko_cookie_stores(home: Path) -> list[CookieStore]:
    patterns: list[tuple[str, str, str]] = [
        ("Firefox", "gecko", ".mozilla/firefox/*/cookies.sqlite"),
        ("Firefox", "gecko", ".config/mozilla/firefox/*/cookies.sqlite"),
        ("Firefox", "gecko", ".var/app/org.mozilla.firefox/.mozilla/firefox/*/cookies.sqlite"),
        ("Firefox", "gecko", ".var/app/org.mozilla.firefox/config/mozilla/firefox/*/cookies.sqlite"),
        ("Firefox (Snap)", "gecko", "snap/firefox/common/.mozilla/firefox/*/cookies.sqlite"),
        ("Floorp", "gecko", ".floorp/*/cookies.sqlite"),
        ("Floorp", "gecko", ".var/app/one.ablaze.floorp/.floorp/*/cookies.sqlite"),
        ("Waterfox", "gecko", ".waterfox/*/cookies.sqlite"),
        ("Waterfox", "gecko", ".var/app/net.waterfox.waterfox/.waterfox/*/cookies.sqlite"),
        ("Zen", "gecko", ".zen/*/cookies.sqlite"),
        ("Zen", "gecko", ".var/app/app.zen_browser.zen/.zen/*/cookies.sqlite"),
        ("Zen", "gecko", ".var/app/io.github.zen_browser.zen/.zen/*/cookies.sqlite"),
        ("LibreWolf", "gecko", ".librewolf/*/cookies.sqlite"),
        ("LibreWolf", "gecko", ".var/app/io.gitlab.librewolf-community/.librewolf/*/cookies.sqlite"),
    ]
    stores: list[CookieStore] = []
    seen: set[Path] = set()
    display_cache: dict[Path, dict[str, str]] = {}
    for browser, family, pattern in patterns:
        for match in glob.glob(str(home / pattern)):
            path = Path(match)
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            profile_dir = path.parent
            profile = profile_dir.name
            base_dir = profile_dir.parent
            if base_dir not in display_cache:
                display_cache[base_dir] = _gecko_profile_display_names(base_dir)
            names = display_cache[base_dir]
            display_name = names.get(str(profile_dir)) or names.get(profile)
            stores.append(CookieStore(browser, family, profile, path, display_name=display_name))
    return stores


def discover_firefox_cookie_stores(home: Path) -> list[Path]:
    return [store.path for store in discover_gecko_cookie_stores(home)]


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


_SWEEP_LOCK = threading.Lock()
_COLLECT_SESSION_DEPTH = 0


def _in_collect_session() -> bool:
    with _SWEEP_LOCK:
        return _COLLECT_SESSION_DEPTH > 0


@contextlib.contextmanager
def sqlite_copy(path: Path):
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
    for bucket in (family, "chrome", "chromium", "brave", "vivaldi", "opera", "antigravity", "electron", "generic"):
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


def _decrypt_chromium_value_with_keys(
    decryptor: Any,
    host_digest: bytes,
    encrypted: bytes,
    derived_keys: list[_DerivedChromiumKeys],
    preferred: tuple[int, str] | None = None,
) -> tuple[str | None, tuple[int, str] | None]:
    if not encrypted:
        return "", None
    if not (encrypted.startswith(b"v10") or encrypted.startswith(b"v11")):
        return _decode_plaintext_with_digest(encrypted, host_digest), None

    body = encrypted[3:]
    can_cbc = len(body) >= 16 and len(body) % 16 == 0
    can_gcm = len(body) > 12 + GCM_TAG_LEN
    if can_gcm:
        nonce = body[:12]
        ciphertext = body[12:-GCM_TAG_LEN]
        tag = body[-GCM_TAG_LEN:]

    def _try_mode(key_index: int, mode: str) -> str | None:
        keys = derived_keys[key_index]
        try:
            if mode == "cbc":
                if not can_cbc:
                    return None
                plaintext = decryptor.decrypt_aes_128_cbc(keys.key_128, LINUX_IV, body)
            elif mode == "gcm_sha1":
                if not can_gcm:
                    return None
                plaintext = decryptor.decrypt_aes_256_gcm(keys.key_256_sha1, nonce, ciphertext, tag)
            elif mode == "gcm_sha256":
                if not can_gcm:
                    return None
                plaintext = decryptor.decrypt_aes_256_gcm(keys.key_256_sha256, nonce, ciphertext, tag)
            else:
                return None
            return _decode_plaintext_with_digest(plaintext, host_digest)
        except Exception:
            return None

    tried_preferred: tuple[int, str] | None = None
    if preferred is not None:
        pref_idx, pref_mode = preferred
        if 0 <= pref_idx < len(derived_keys):
            tried_preferred = preferred
            decoded = _try_mode(pref_idx, pref_mode)
            if decoded is not None:
                return decoded, preferred

    modes: tuple[str, ...] = (
        (("cbc",) if can_cbc else ())
        + (("gcm_sha1", "gcm_sha256") if can_gcm else ())
    )
    for idx in range(len(derived_keys)):
        for mode in modes:
            if tried_preferred is not None and idx == tried_preferred[0] and mode == tried_preferred[1]:
                continue
            decoded = _try_mode(idx, mode)
            if decoded is not None:
                return decoded, (idx, mode)
    return None, None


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


_SQLITE_COPY_FALLBACK_CODES = frozenset({
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_READONLY,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_CORRUPT,
    sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_NOTADB,
})


def _verify_regular_file_nofollow(path: Path, *, required: bool) -> bool:
    """Verify via O_RDONLY | O_NOFOLLOW + fstat(S_ISREG) that ``path`` is a regular non-symlink file.

    When ``required`` is False (e.g. optional -wal/-shm sidecars), ENOENT is accepted;
    any other OSError (including ELOOP for live or dangling symlinks) is refused.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        if not required and exc.errno == errno.ENOENT:
            return True
        return False
    try:
        st = os.fstat(fd)
        return stat.S_ISREG(st.st_mode)
    except OSError:
        return False
    finally:
        os.close(fd)


def _verify_sqlite_store_nofollow(path: Path) -> bool:
    """Verify the SQLite database and any present -wal/-shm sidecars are regular non-symlink files."""
    if not _verify_regular_file_nofollow(path, required=True):
        return False
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    return (
        _verify_regular_file_nofollow(wal, required=False)
        and _verify_regular_file_nofollow(shm, required=False)
    )


def _should_fallback_to_sqlite_copy(exc: sqlite3.DatabaseError) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return True
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return (code & 0xFF) in _SQLITE_COPY_FALLBACK_CODES
    msg = str(exc).lower()
    if msg.startswith("no such table") or msg.startswith("no such column"):
        return False
    return True


def _is_missing_rowid_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "no such column" in msg and "rowid" in msg


def _query_sqlite_with_wal_retry(
    tmp: Path,
    query_fn: Callable[[sqlite3.Connection], tuple[list[BrowserCookie], dict[str, Any]]],
) -> tuple[list[BrowserCookie], dict[str, Any]]:
    """Open `tmp` read-only and run `query_fn` against it. A torn/corrupted copy of
    an actively-written -wal or -shm sidecar can raise sqlite3.DatabaseError not just
    at connect() time but also once a pragma/execute/fetchall actually walks the
    corrupted page — so this wraps the WHOLE query, not just the connect(). On
    DatabaseError from anywhere in query_fn, strip the sidecars and retry once
    against just the main file (the same fallback previously reachable only from a
    connect()-time failure). query_fn returns its cookies with the row counters
    of that attempt, so a discarded attempt leaves nothing behind."""

    def _attempt() -> tuple[list[BrowserCookie], dict[str, Any]]:
        con = sqlite3.connect(f"file:{urllib.parse.quote(str(tmp))}?mode=ro", uri=True, timeout=1.0)
        try:
            con.execute("PRAGMA busy_timeout = 1000")
            con.execute("PRAGMA query_only = ON")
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


def _query_sqlite_ro(
    path: Path,
    query_fn: Callable[[sqlite3.Connection], tuple[list[BrowserCookie], dict[str, Any]]],
) -> tuple[list[BrowserCookie], dict[str, Any]] | None:
    """Query a live SQLite cookie database in read-only mode after O_NOFOLLOW verification.

    Returns ``None`` if symlink/regular-file verification fails or if fallback copying fails.
    Falls back to ``sqlite_copy`` + ``_query_sqlite_with_wal_retry`` only on lock, readonly,
    or database corruption errors.
    """
    if not _verify_sqlite_store_nofollow(path):
        return None
    uri = f"file:{urllib.parse.quote(str(path.absolute()))}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            con.execute("PRAGMA busy_timeout = 1000")
            con.execute("PRAGMA query_only = ON")
            con.execute("PRAGMA temp_store = MEMORY")
            con.row_factory = sqlite3.Row
            return query_fn(con)
        finally:
            try:
                con.close()
            except Exception:
                pass
    except sqlite3.DatabaseError as exc:
        if not _should_fallback_to_sqlite_copy(exc):
            raise
    if not _in_collect_session():
        _sweep_stale_cookie_dirs()
    with sqlite_copy(path) as tmp:
        if not tmp:
            return None
        return _query_sqlite_with_wal_retry(tmp, query_fn)


def _build_chromium_aggregate_query(columns: set[str]) -> str:
    access_expr = "last_access_utc" if "last_access_utc" in columns else "0"
    return f"SELECT COUNT(*) AS _tallybar_cnt, MAX({access_expr}) AS _tallybar_max_access FROM cookies"


def _build_chromium_query(columns: set[str], like_pred: str, *, use_rowid_subquery: bool = True) -> str:
    value_col = "value" if "value" in columns else "'' as value"
    secure_col = "is_secure" if "is_secure" in columns else "0 as is_secure"
    expiry_col = "expires_utc" if "expires_utc" in columns else "0 as expires_utc"
    access_expr = "last_access_utc" if "last_access_utc" in columns else "0"
    base = (
        f"SELECT host_key, name, path, {value_col}, encrypted_value, {secure_col}, {expiry_col}, "
        f"{access_expr} AS last_access_utc "
        f"FROM cookies"
    )
    if not like_pred:
        return base
    if use_rowid_subquery:
        return f"{base} WHERE rowid IN (SELECT rowid FROM cookies WHERE {like_pred})"
    return f"{base} WHERE {like_pred}"


def _build_firefox_aggregate_query(columns: set[str]) -> str:
    access_expr = "lastAccessed" if "lastAccessed" in columns else "0"
    return f"SELECT COUNT(*) AS _tallybar_cnt, MAX({access_expr}) AS _tallybar_max_access FROM moz_cookies"


def _build_firefox_query(columns: set[str], like_pred: str, *, use_rowid_subquery: bool = True) -> str:
    access_expr = "lastAccessed" if "lastAccessed" in columns else "0"
    base = (
        f"SELECT host, name, path, value, isSecure, expiry, {access_expr} AS lastAccessed "
        f"FROM moz_cookies"
    )
    if not like_pred:
        return base
    if use_rowid_subquery:
        return f"{base} WHERE rowid IN (SELECT rowid FROM moz_cookies WHERE {like_pred})"
    return f"{base} WHERE {like_pred}"


def read_chromium_cookies(
    store: CookieStore,
    crypto: OpenSslEvp,
    passwords: dict[str, list[bytes]],
    domain_filter: tuple[str, ...],
) -> tuple[list[BrowserCookie], dict[str, Any]]:
    stats: dict[str, Any] = {
        "browser": store.browser,
        "family": store.family,
        "profile": store.profile,
        "displayName": store.display_name or store.profile,
        "path": str(store.path),
        "rows": 0,
        "decrypted": 0,
        "matched": 0,
        "errors": 0,
        "lastUsedUnix": 0.0,
        "undecryptedHosts": [],
    }
    cookies: list[BrowserCookie] = []
    undecrypted_hosts: set[str] = set()
    normalized_domains = _normalize_domains(domain_filter) if domain_filter else ()
    like_pred, like_params = _build_host_like_predicate("host_key", normalized_domains)
    use_session = isinstance(crypto, OpenSslEvp) and crypto.available is True

    def _query(con: sqlite3.Connection) -> tuple[list[BrowserCookie], dict[str, Any]]:
        counts: dict[str, Any] = {"rows": 0, "matched": 0, "decrypted": 0, "errors": 0, "lastUsedUnix": 0.0}
        found: list[BrowserCookie] = []
        undecrypted_hosts.clear()
        columns = {row["name"] for row in con.execute("pragma table_info(cookies)")}
        filtered = bool(like_pred)
        tx_active = False
        try:
            if filtered:
                con.execute("BEGIN")
                tx_active = True
                agg_row = con.execute(_build_chromium_aggregate_query(columns)).fetchone()
                if agg_row is not None:
                    counts["rows"] = int(agg_row["_tallybar_cnt"] or 0)
                    max_access = _chromium_time_unix(agg_row["_tallybar_max_access"])
                    if max_access is not None and max_access > counts["lastUsedUnix"]:
                        counts["lastUsedUnix"] = max_access
                if counts["rows"] == 0:
                    con.execute("COMMIT")
                    tx_active = False
                    return found, counts
                try:
                    rows = con.execute(
                        _build_chromium_query(columns, like_pred, use_rowid_subquery=True),
                        like_params,
                    )
                except sqlite3.OperationalError as exc:
                    if not _is_missing_rowid_error(exc):
                        raise
                    rows = con.execute(
                        _build_chromium_query(columns, like_pred, use_rowid_subquery=False),
                        like_params,
                    )
            else:
                rows = con.execute(_build_chromium_query(columns, ""))
            derived_keys: list[_DerivedChromiumKeys] | None = None
            evp_session: Any = None
            host_digests: dict[str, bytes] = {}
            preferred_by_prefix: dict[bytes, tuple[int, str]] = {}
            with contextlib.ExitStack() as stack:
                for row in rows:
                    last_used = _chromium_time_unix(row["last_access_utc"])
                    if not filtered:
                        counts["rows"] += 1
                        if last_used is not None and last_used > counts["lastUsedUnix"]:
                            counts["lastUsedUnix"] = last_used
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
                            prefix = encrypted[:3]
                            decrypted, winning_hint = _decrypt_chromium_value_with_keys(
                                evp_session,
                                host_digest,
                                encrypted,
                                derived_keys,
                                preferred=preferred_by_prefix.get(prefix),
                            )
                            if winning_hint is not None:
                                preferred_by_prefix[prefix] = winning_hint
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
                            last_used_unix=last_used,
                        )
                    )
            if tx_active:
                con.execute("COMMIT")
                tx_active = False
        finally:
            if tx_active:
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
        return found, counts

    try:
        result = _query_sqlite_ro(store.path, _query)
        if result is None:
            stats["errors"] = 1
            return cookies, stats
        cookies, counts = result
        stats.update(counts)
        stats["undecryptedHosts"] = sorted(undecrypted_hosts)
    except Exception:
        stats["errors"] += 1
    return cookies, stats


def read_firefox_cookies(
    store_or_path: CookieStore | Path,
    domain_filter: tuple[str, ...],
) -> tuple[list[BrowserCookie], dict[str, Any]]:
    if isinstance(store_or_path, CookieStore):
        browser = store_or_path.browser
        family = store_or_path.family
        profile = store_or_path.profile
        display_name = store_or_path.display_name or profile
        path = store_or_path.path
    else:
        browser = "Firefox"
        family = "gecko"
        profile = store_or_path.parent.name
        display_name = profile
        path = store_or_path

    stats: dict[str, Any] = {
        "browser": browser,
        "family": family,
        "profile": profile,
        "displayName": display_name,
        "path": str(path),
        "rows": 0,
        "decrypted": 0,
        "matched": 0,
        "errors": 0,
        "lastUsedUnix": 0.0,
    }
    cookies: list[BrowserCookie] = []
    normalized_domains = _normalize_domains(domain_filter) if domain_filter else ()
    like_pred, like_params = _build_host_like_predicate("host", normalized_domains)

    def _query(con: sqlite3.Connection) -> tuple[list[BrowserCookie], dict[str, Any]]:
        counts: dict[str, Any] = {"rows": 0, "matched": 0, "errors": 0, "lastUsedUnix": 0.0}
        found: list[BrowserCookie] = []
        columns = {r["name"] for r in con.execute("pragma table_info(moz_cookies)")}
        filtered = bool(like_pred)
        tx_active = False
        try:
            if filtered:
                con.execute("BEGIN")
                tx_active = True
                agg_row = con.execute(_build_firefox_aggregate_query(columns)).fetchone()
                if agg_row is not None:
                    counts["rows"] = int(agg_row["_tallybar_cnt"] or 0)
                    max_access = _unix_time_any_unit(agg_row["_tallybar_max_access"])
                    if max_access is not None and max_access > counts["lastUsedUnix"]:
                        counts["lastUsedUnix"] = max_access
                if counts["rows"] == 0:
                    con.execute("COMMIT")
                    tx_active = False
                    return found, counts
                try:
                    rows = con.execute(
                        _build_firefox_query(columns, like_pred, use_rowid_subquery=True),
                        like_params,
                    )
                except sqlite3.OperationalError as exc:
                    if not _is_missing_rowid_error(exc):
                        raise
                    rows = con.execute(
                        _build_firefox_query(columns, like_pred, use_rowid_subquery=False),
                        like_params,
                    )
            else:
                rows = con.execute(_build_firefox_query(columns, ""))
            for row in rows:
                last_used = _unix_time_any_unit(row["lastAccessed"])
                if not filtered:
                    counts["rows"] += 1
                    if last_used is not None and last_used > counts["lastUsedUnix"]:
                        counts["lastUsedUnix"] = last_used
                host = str(row["host"] or "")
                if normalized_domains and not _host_matches_normalized(host, normalized_domains):
                    continue
                counts["matched"] += 1
                value = str(row["value"] or "")
                if value:
                    found.append(
                        BrowserCookie(
                            browser=browser,
                            profile=profile,
                            host=host,
                            name=str(row["name"] or ""),
                            path=str(row["path"] or "/"),
                            value=value,
                            secure=bool(row["isSecure"]),
                            expires_utc=int(row["expiry"] or 0),
                            expires_unix=_unix_time_any_unit(row["expiry"]),
                            last_used_unix=last_used,
                        )
                    )
            if tx_active:
                con.execute("COMMIT")
                tx_active = False
        finally:
            if tx_active:
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
        return found, counts

    try:
        result = _query_sqlite_ro(path, _query)
        if result is None:
            stats["errors"] = 1
            return cookies, stats
        cookies, counts = result
        stats.update(counts)
    except Exception:
        stats["errors"] += 1
    return cookies, stats


read_gecko_cookies = read_firefox_cookies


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


def _build_host_like_predicate(column: str, normalized_domains: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """Build a parameterized SQLite LIKE superset predicate (without WHERE), or empty strings."""
    if not normalized_domains or any(not domain for domain in normalized_domains):
        return "", ()
    clauses = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for _ in normalized_domains)
    params = tuple(f"%{_escape_like(domain)}" for domain in normalized_domains)
    return clauses, params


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


def format_profile_id(browser: str, profile: str) -> str:
    """Canonical ``<browser>:<profile>`` identifier persisted in ``config.browserProfile``."""
    return f"{browser}:{profile}"


def parse_profile_id(profile_id: str | None) -> tuple[str, str] | None:
    """Parse a canonical ``<browser>:<profile>`` identifier, or return None if empty/invalid."""
    if not isinstance(profile_id, str):
        return None
    cleaned = profile_id.strip()
    if not cleaned or len(cleaned) > 256 or "\n" in cleaned or "\r" in cleaned or "\x00" in cleaned:
        return None
    browser, sep, profile = cleaned.partition(":")
    if not sep or not browser or not profile:
        return None
    return browser, profile


def select_session_cookies(
    cookies: list[BrowserCookie],
    domains: tuple[str, ...],
    now: float | None = None,
    pinned_store: tuple[str, str] | None = None,
    preferred_profile: str | None = None,
    primary_domains: tuple[str, ...] | None = None,
) -> list[BrowserCookie]:
    """The cookies to authenticate ``domains`` with: unexpired, and all from ONE browser
    profile.

    A login session lives in one profile, so profiles are never merged. When
    ``pinned_store`` or ``preferred_profile`` (``<browser>:<profile>``) is set, only cookies
    from that profile are eligible (never silently falling back to another profile).
    Otherwise, when ``primary_domains`` is given, candidate profiles are ranked by latest
    ``last_used_unix`` on ``primary_domains`` first before falling back to the full domain
    set, cookie count, and discovery order — while still returning all matching cookies from
    the winning profile."""
    current = time.time() if now is None else now
    normalized_domains = _normalize_domains(domains)
    effective_pin: tuple[str, str] | None = pinned_store
    if effective_pin is None:
        raw_pin = preferred_profile.strip() if isinstance(preferred_profile, str) else ""
        if raw_pin:
            effective_pin = parse_profile_id(raw_pin)
            if effective_pin is None:
                return []
    stores: dict[tuple[str, str], list[BrowserCookie]] = {}
    for item in cookies:
        if effective_pin is not None and (item.browser, item.profile) != effective_pin:
            continue
        if not _host_matches_normalized(item.host, normalized_domains):
            continue
        if item.expires_unix is not None and item.expires_unix <= current:
            continue
        stores.setdefault((item.browser, item.profile), []).append(item)
    if not stores:
        return []
    if effective_pin is not None:
        return stores.get(effective_pin, [])
    order = list(stores)
    normalized_primary = _normalize_domains(primary_domains) if primary_domains else ()

    def rank(key: tuple[str, str]) -> tuple[int, float, int, float, int, int]:
        items = stores[key]
        if normalized_primary:
            primary_items = [c for c in items if _host_matches_normalized(c.host, normalized_primary)]
            has_primary = 1 if primary_items else 0
            primary_last = max((c.last_used_unix or 0.0) for c in primary_items) if primary_items else 0.0
            primary_count = len(primary_items)
        else:
            has_primary = 0
            primary_last = 0.0
            primary_count = 0
        last = max((c.last_used_unix or 0.0) for c in items)
        return (has_primary, primary_last, primary_count, last, len(items), -order.index(key))

    return stores[max(order, key=rank)]


def has_undecrypted_cookies(
    browser: dict[str, Any] | None,
    domains: tuple[str, ...],
    pinned_store: tuple[str, str] | None = None,
) -> bool:
    """True when any (or the pinned) Chromium store holds cookies for ``domains`` that failed decryption."""
    browser = browser or {}
    normalized_domains = _normalize_domains(domains)
    return any(
        _host_matches_normalized(str(host), normalized_domains)
        for store in browser.get("stores") or []
        if pinned_store is None or (store.get("browser"), store.get("profile")) == pinned_store
        for host in store.get("undecryptedHosts") or []
    )


def pygobject_blocks_cookies(
    browser: dict[str, Any] | None,
    domains: tuple[str, ...],
    pinned_store: tuple[str, str] | None = None,
) -> bool:
    """True when a Chromium store holds cookies for ``domains`` that stayed encrypted because
    no keyring transport (PyGObject or Secret Service CLI) is available."""
    browser = browser or {}
    if isinstance(browser.get("keyring"), dict):
        if not browser["keyring"].get("missingDependency"):
            return False
    else:
        kw_missing = (browser.get("kwallet") or {}).get("missingDependency") == "PyGObject"
        ss_missing = (browser.get("secretService") or {}).get("missingDependency") == "PyGObject"
        if not (kw_missing or ss_missing):
            return False
    return has_undecrypted_cookies(browser, domains, pinned_store=pinned_store)


def has_session_cookies(
    cookies: list[BrowserCookie],
    domains: tuple[str, ...],
    pinned_store: tuple[str, str] | None = None,
    preferred_profile: str | None = None,
    primary_domains: tuple[str, ...] | None = None,
) -> bool:
    """True when the pinned (or some eligible) profile holds unexpired cookies for ``domains``."""
    return bool(
        select_session_cookies(
            cookies,
            domains,
            pinned_store=pinned_store,
            preferred_profile=preferred_profile,
            primary_domains=primary_domains,
        )
    )


def cookiejar_for_domains(
    cookies: list[BrowserCookie],
    domains: tuple[str, ...],
    pinned_store: tuple[str, str] | None = None,
    preferred_profile: str | None = None,
    primary_domains: tuple[str, ...] | None = None,
) -> CookieJar:
    jar = CookieJar(policy=DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
    for item in select_session_cookies(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
        primary_domains=primary_domains,
    ):
        host = item.host.lower()
        if item.name.startswith("__Host-"):
            domain = host.lstrip(".")
            is_domain_cookie = False
        else:
            domain = host
            is_domain_cookie = domain.startswith(".")
        jar.set_cookie(
            Cookie(
                version=0,
                name=item.name,
                value=item.value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=is_domain_cookie,
                domain_initial_dot=is_domain_cookie,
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


def _collect_keyring_passwords(
    client_cls: Callable[..., Any],
    background: bool,
    families: set[str] | None = None,
) -> tuple[dict[str, list[bytes]], dict[str, Any]]:
    # diagnostics() is built before the `with` closes the keyring: its `available` field
    # reads the live handle/session, so after close() it would report false on a successful run.
    with client_cls(background=background) as client:
        if families is not None:
            try:
                passwords = client.safe_storage_passwords(families=families)
            except TypeError:
                passwords = client.safe_storage_passwords()
        else:
            passwords = client.safe_storage_passwords()
        return passwords, client.diagnostics(passwords)


def _merge_password_buckets(*sources: dict[str, list[bytes]]) -> dict[str, list[bytes]]:
    merged = _empty_password_buckets()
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


def _discover_all_stores(home: Path) -> tuple[list[CookieStore], list[CookieStore], list[dict[str, str]]]:
    _sweep_stale_cookie_dirs()
    chromium = discover_cookie_stores(home)
    gecko = discover_gecko_cookie_stores(home)
    available: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    for store in (*chromium, *gecko):
        key = (store.browser, store.profile)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        available.append({
            "browser": store.browser,
            "profile": store.profile,
            "displayName": store.display_name or store.profile,
            "family": store.family,
        })
    return chromium, gecko, available


async def collect_browser_sessions(
    timeout: float,
    background: bool = False,
    only_stores: set[tuple[str, str]] | None = None,
    preferred_profile: str | None = None,
) -> tuple[list[BrowserCookie], dict[str, Any]]:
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
    all_chromium, all_gecko, available_stores = await to_daemon_thread(_discover_all_stores, home)
    available_profiles: list[dict[str, str]] = [
        {
            "id": format_profile_id(item["browser"], item["profile"]),
            "browser": item["browser"],
            "profile": item["profile"],
        }
        for item in available_stores
    ]

    raw_pin = preferred_profile.strip() if isinstance(preferred_profile, str) else ""
    pinned = parse_profile_id(raw_pin) if raw_pin else None
    effective_only_stores = only_stores
    if effective_only_stores is None and raw_pin:
        effective_only_stores = {pinned} if pinned is not None else set()

    if effective_only_stores is not None:
        chromium_stores = [s for s in all_chromium if (s.browser, s.profile) in effective_only_stores]
        gecko_stores = [s for s in all_gecko if (s.browser, s.profile) in effective_only_stores]
    else:
        chromium_stores = all_chromium
        gecko_stores = all_gecko

    global _COLLECT_SESSION_DEPTH
    gecko_tasks: list[asyncio.Future[Any]] = []
    cookies: list[BrowserCookie] = []
    stats: list[dict[str, Any]] = []
    with _SWEEP_LOCK:
        _COLLECT_SESSION_DEPTH += 1
    try:
        # Launch Gecko cookie readers concurrently with keyring probing: Firefox/Zen/LibreWolf
        # SQLite stores are plaintext and never need KWallet or Secret Service passwords.
        gecko_tasks = [
            to_daemon_thread(read_firefox_cookies, store, domain_filter)
            for store in gecko_stores
        ]

        # KeyringClient / KWalletClient / SecretServiceClient make synchronous Gio D-Bus
        # round-trips or bounded CLI subprocesses: run them on daemon threads, or a wedged
        # keyring daemon parks the event loop and asyncio.wait_for can't fire. Each client is
        # closed inside its thread; diagnostics() reads cached state.
        if chromium_stores:
            chromium_families = {s.family for s in chromium_stores}
            if KWalletClient is not _DEFAULT_KWALLET_CLIENT or SecretServiceClient is not _DEFAULT_SECRET_SERVICE_CLIENT:
                kwallet_cls = KWalletClient if KWalletClient is not _DEFAULT_KWALLET_CLIENT else KeyringClient
                (kwallet_passwords, kwallet_diagnostics), (secret_service_passwords, secret_service_diagnostics) = (
                    await asyncio.wait_for(
                        asyncio.gather(
                            to_daemon_thread(_collect_keyring_passwords, kwallet_cls, background, chromium_families),
                            to_daemon_thread(_collect_keyring_passwords, SecretServiceClient, background),
                        ),
                        timeout,
                    )
                )
                passwords = _merge_password_buckets(kwallet_passwords, secret_service_passwords)
                keyring_diagnostics = (
                    secret_service_diagnostics
                    if not kwallet_diagnostics.get("available") and secret_service_diagnostics.get("available")
                    else kwallet_diagnostics
                )
            else:
                passwords, keyring_diagnostics = await asyncio.wait_for(
                    to_daemon_thread(_collect_keyring_passwords, KeyringClient, background, chromium_families),
                    timeout,
                )
                backends = keyring_diagnostics.get("backends") if isinstance(keyring_diagnostics, dict) else None
                if isinstance(backends, dict):
                    kwallet_diagnostics = backends.get("kwallet") or keyring_diagnostics
                    secret_service_diagnostics = (
                        backends.get("secretService")
                        or backends.get("secretServiceCli")
                        or {
                            "available": False,
                            "status": "unavailable",
                            "locked": False,
                            "background": background,
                            "message": "Secret Service unavailable",
                            "missingDependency": keyring_diagnostics.get("missingDependency") or "",
                            "safeStorageKeys": {},
                        }
                    )
                else:
                    kwallet_diagnostics = keyring_diagnostics
                    secret_service_diagnostics = {
                        "available": False,
                        "status": "unavailable",
                        "locked": False,
                        "background": background,
                        "message": "Secret Service unavailable",
                        "missingDependency": "",
                        "safeStorageKeys": {},
                    }
        else:
            passwords = {}
            skip_reason = "no Chromium stores pinned" if effective_only_stores is not None else "no Chromium stores found"
            keyring_diagnostics = {
                "available": False,
                "status": "skipped",
                "locked": False,
                "background": background,
                "message": f"Skipped keyring ({skip_reason})",
                "missingDependency": None,
                "safeStorageKeys": {},
            }
            kwallet_diagnostics = keyring_diagnostics
            secret_service_diagnostics = {
                "available": False,
                "status": "skipped",
                "locked": False,
                "background": background,
                "message": f"Skipped Secret Service ({skip_reason})",
                "missingDependency": None,
                "safeStorageKeys": {},
            }

        chromium_tasks: list[asyncio.Future[Any]] = []
        if chromium_stores:
            crypto_evp = OpenSslEvp()
            chromium_tasks = [
                to_daemon_thread(read_chromium_cookies, store, crypto_evp, passwords, domain_filter)
                for store in chromium_stores
            ]

        if chromium_tasks or gecko_tasks:
            # On timeout this raises, which the orchestrator turns into an empty cookie
            # jar + "timeout" browser diagnostic.
            results = await asyncio.wait_for(
                asyncio.gather(*chromium_tasks, *gecko_tasks), timeout
            )
            for store_cookies, store_stats in results:
                cookies.extend(store_cookies)
                stats.append(store_stats)
    except BaseException:
        for fut in gecko_tasks:
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                fut.exception()
        raise
    finally:
        with _SWEEP_LOCK:
            _COLLECT_SESSION_DEPTH -= 1

    return cookies, {
        "kwallet": kwallet_diagnostics,
        "secretService": secret_service_diagnostics,
        "keyring": keyring_diagnostics,
        "activeKeyring": _active_keyring_label(kwallet_diagnostics, secret_service_diagnostics),
        "stores": stats,
        "availableStores": available_stores,
        "matchedCookies": len(cookies),
        "availableProfiles": available_profiles,
        "selectedProfile": format_profile_id(*pinned) if pinned is not None else "",
    }
