"""End-to-end coverage for cookies.py paths that test_cookies_schema.py never touches:

decrypt_chromium_value's CBC/GCM decrypt-and-retry logic (test_cookies_schema.py's DB
fixtures seed the `value` column non-empty/plaintext, so `read_chromium_cookies`'s
`if not value and encrypted:` guard never fires and decrypt_chromium_value is never
called even indirectly), plus the cookie-store discovery/collection orchestration
(discover_cookie_stores, discover_firefox_cookie_stores, cookiejar_for_domains,
_open_kwallet_and_collect_passwords, collect_browser_sessions) which previously had
zero direct test coverage (test_backend.py only ever patches collect_browser_sessions
wholesale).
"""

import hashlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import cookies  # noqa: E402
from cookies import (  # noqa: E402
    BrowserCookie,
    _open_kwallet_and_collect_passwords,
    collect_browser_sessions,
    cookiejar_for_domains,
    decrypt_chromium_value,
    discover_cookie_stores,
    discover_firefox_cookie_stores,
)
from crypto import LINUX_IV, SALT, OpenSslEvp  # noqa: E402

_OPENSSL = shutil.which("openssl")


@pytest.fixture
def evp():
    e = OpenSslEvp()
    if not e.available:
        pytest.skip("libcrypto unavailable")
    return e


def _encrypt_v10_cbc(password: bytes, plaintext: bytes) -> bytes:
    """Build a real Chromium-shaped v10 encrypted cookie value: PBKDF2-HMAC-SHA1(password,
    'saltysalt', 1 iter, 16 bytes) -> AES-128-CBC with Chromium's fixed all-space IV."""
    key = hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 16)
    ct = subprocess.run(
        [_OPENSSL, "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", LINUX_IV.hex()],
        input=plaintext, capture_output=True, check=True,
    ).stdout
    return b"v10" + ct


# --- decrypt_chromium_value -------------------------------------------------------

def test_decrypt_chromium_value_empty_bytes_returns_empty_string():
    assert decrypt_chromium_value(MagicMock(), "example.com", b"", "chrome", {}) == ""


def test_decrypt_chromium_value_unversioned_falls_back_to_plaintext_decode():
    # No v10/v11 prefix -> _decode_plaintext_with_digest(encrypted, host_digest) path, not the crypto path at all.
    result = decrypt_chromium_value(MagicMock(), "example.com", b"already-plaintext", "chrome", {})
    assert result == "already-plaintext"


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_decrypt_chromium_value_v10_cbc_real_roundtrip(evp):
    # Real end-to-end CBC decrypt through the actual production entry point (not just
    # OpenSslEvp directly): correct family-bucketed password -> successful decode.
    password = b"correct-horse-battery-staple"
    plaintext = b"session-cookie-secret-value-1234"
    encrypted = _encrypt_v10_cbc(password, plaintext)
    passwords = {"chrome": [password]}

    result = decrypt_chromium_value(evp, "example.com", encrypted, "chrome", passwords)
    assert result == plaintext.decode()


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_decrypt_chromium_value_wrong_password_returns_none(evp):
    # A real v10 CBC ciphertext, but every candidate key is wrong, so the result is None.
    encrypted = _encrypt_v10_cbc(b"the-real-password", b"a-fairly-long-secret-cookie-value-here")
    passwords = {"chrome": [b"totally-wrong-password"], "generic": [b"another-wrong-one"]}

    result = decrypt_chromium_value(evp, "example.com", encrypted, "chrome", passwords)
    assert result is None


def test_decrypt_chromium_value_no_matching_password_returns_none():
    # No candidate passwords supplied at all beyond the hardcoded "peanuts" fallback --
    # still must not raise, just report undecryptable.
    evp = OpenSslEvp()
    if not evp.available:
        pytest.skip("libcrypto unavailable")
    result = decrypt_chromium_value(evp, "example.com", b"v11" + b"\x00" * 40, "chrome", {})
    assert result is None


# --- discover_cookie_stores / discover_firefox_cookie_stores -----------------------

def test_discover_cookie_stores_finds_and_dedupes(tmp_path):
    home = tmp_path
    chrome_default = home / ".config" / "google-chrome" / "Default"
    chrome_default.mkdir(parents=True)
    (chrome_default / "Cookies").write_bytes(b"sqlite-stub")

    chrome_network = home / ".config" / "google-chrome" / "Default" / "Network"
    chrome_network.mkdir(parents=True)
    (chrome_network / "Cookies").write_bytes(b"sqlite-stub")

    chromium_profile = home / ".config" / "chromium" / "Profile 1"
    chromium_profile.mkdir(parents=True)
    (chromium_profile / "Cookies").write_bytes(b"sqlite-stub")

    # A directory literally named "Cookies" must be skipped by the is_file() guard,
    # not mistaken for a store.
    brave_default = home / ".config" / "BraveSoftware" / "Brave-Browser" / "Default"
    brave_default.mkdir(parents=True)
    (brave_default / "Cookies").mkdir()

    stores = discover_cookie_stores(home)
    by_path = {str(s.path): s for s in stores}

    assert str(chrome_default / "Cookies") in by_path
    assert by_path[str(chrome_default / "Cookies")].browser == "Chrome"
    assert by_path[str(chrome_default / "Cookies")].profile == "Default"

    # Network/Cookies must resolve its profile from the grandparent, not "Network".
    net_key = str(chrome_network / "Cookies")
    assert net_key in by_path
    assert by_path[net_key].profile == "Default"

    chromium_key = str(chromium_profile / "Cookies")
    assert chromium_key in by_path
    assert by_path[chromium_key].browser == "Chromium"
    assert by_path[chromium_key].profile == "Profile 1"

    # The directory-named-Cookies path must be absent (skipped, not crashed on).
    assert str(brave_default / "Cookies") not in by_path

    # No duplicate Path entries.
    paths = [s.path for s in stores]
    assert len(paths) == len(set(paths))


def test_discover_firefox_cookie_stores_finds_profiles(tmp_path):
    home = tmp_path
    profile = home / ".mozilla" / "firefox" / "abc123.default-release"
    profile.mkdir(parents=True)
    (profile / "cookies.sqlite").write_bytes(b"sqlite-stub")

    # A non-file (directory) must not be reported.
    decoy = home / ".mozilla" / "firefox" / "decoy.default"
    decoy.mkdir(parents=True)
    (decoy / "cookies.sqlite").mkdir()

    paths = discover_firefox_cookie_stores(home)
    assert paths == [profile / "cookies.sqlite"]


# --- cookiejar_for_domains -----------------------------------------------------------

def test_cookiejar_for_domains_filters_and_normalizes_domain():
    import urllib.request

    cookies_list = [
        BrowserCookie(browser="Chrome", profile="Default", host="Claude.AI", name="sid",
                      path="/", value="abc123", secure=True, expires_utc=0),
        BrowserCookie(browser="Chrome", profile="Default", host=".CLAUDE.AI", name="wild",
                      path="/", value="def456", secure=True, expires_utc=0),
        BrowserCookie(browser="Chrome", profile="Default", host=".claude.ai", name="__Host-session",
                      path="/", value="host-secret", secure=True, expires_utc=0),
        BrowserCookie(browser="Chrome", profile="Default", host="unrelated.com", name="sid",
                      path="/", value="xyz", secure=False, expires_utc=0),
    ]
    jar = cookiejar_for_domains(cookies_list, ("claude.ai",))
    by_name = {entry.name: entry for entry in jar}
    assert set(by_name) == {"sid", "wild", "__Host-session"}

    host_only = by_name["sid"]
    assert host_only.value == "abc123"
    assert host_only.domain == "claude.ai"
    assert host_only.domain_specified is False
    assert host_only.domain_initial_dot is False
    assert host_only.secure is True

    domain_cookie = by_name["wild"]
    assert domain_cookie.value == "def456"
    assert domain_cookie.domain == ".claude.ai"
    assert domain_cookie.domain_specified is True
    assert domain_cookie.domain_initial_dot is True

    host_prefix = by_name["__Host-session"]
    assert host_prefix.value == "host-secret"
    assert host_prefix.domain == "claude.ai"
    assert host_prefix.domain_specified is False
    assert host_prefix.domain_initial_dot is False

    exact_req = urllib.request.Request("https://claude.ai/api/organizations")
    jar.add_cookie_header(exact_req)
    exact_header = exact_req.get_header("Cookie") or ""
    assert "sid=abc123" in exact_header
    assert "wild=def456" in exact_header
    assert "__Host-session=host-secret" in exact_header

    sub_req = urllib.request.Request("https://sub.claude.ai/")
    jar.add_cookie_header(sub_req)
    sub_header = sub_req.get_header("Cookie") or ""
    assert "wild=def456" in sub_header
    assert "sid=abc123" not in sub_header
    assert "__Host-session=host-secret" not in sub_header


def test_cookiejar_for_domains_blocks_google_host_only_cookies_on_gemini(tmp_path):
    import urllib.request

    db_path = tmp_path / "cookies.sqlite"
    con = sqlite3.connect(str(db_path))
    con.execute(
        "create table moz_cookies (host text, name text, path text, value text, "
        "isSecure integer, expiry integer, lastAccessed integer)"
    )
    con.executemany(
        "insert into moz_cookies values (?, ?, '/', ?, 1, 0, 0)",
        [
            ("claude.ai", "INERT_CLAUDE_HOST_ONLY", "claude-host-val"),
            (".claude.ai", "CLAUDE_DOMAIN", "claude-domain-val"),
            ("google.com", "INERT_GOOGLE_HOST_ONLY", "google-host-val"),
            (".google.com", "SID", "google-domain-val"),
        ],
    )
    con.commit()
    con.close()

    parsed, _ = cookies.read_firefox_cookies(db_path, ("claude.ai", "google.com"))

    claude_jar = cookiejar_for_domains(parsed, ("claude.ai",))
    claude_exact_req = urllib.request.Request("https://claude.ai/api/organizations")
    claude_jar.add_cookie_header(claude_exact_req)
    assert "INERT_CLAUDE_HOST_ONLY=claude-host-val" in (claude_exact_req.get_header("Cookie") or "")
    assert "CLAUDE_DOMAIN=claude-domain-val" in (claude_exact_req.get_header("Cookie") or "")

    sub_req = urllib.request.Request("https://sub.claude.ai/redirect-target")
    claude_jar.add_cookie_header(sub_req)
    assert "INERT_CLAUDE_HOST_ONLY" not in (sub_req.get_header("Cookie") or "")
    assert "CLAUDE_DOMAIN=claude-domain-val" in (sub_req.get_header("Cookie") or "")

    gemini_jar = cookiejar_for_domains(parsed, ("gemini.google.com", "google.com", "accounts.google.com"))
    gemini_req = urllib.request.Request("https://gemini.google.com/usage")
    gemini_jar.add_cookie_header(gemini_req)
    gemini_header = gemini_req.get_header("Cookie") or ""
    assert "INERT_GOOGLE_HOST_ONLY" not in gemini_header
    assert "SID=google-domain-val" in gemini_header

    google_exact_req = urllib.request.Request("https://google.com/")
    gemini_jar.add_cookie_header(google_exact_req)
    assert "INERT_GOOGLE_HOST_ONLY=google-host-val" in (google_exact_req.get_header("Cookie") or "")


# --- _open_kwallet_and_collect_passwords --------------------------------------------

class _FakeKWallet:
    """Minimal KWalletClient stand-in that records whether diagnostics() was called
    before close() -- the ordering the real code depends on (see the comment above
    _open_kwallet_and_collect_passwords in cookies.py)."""

    def __init__(self, background: bool = False) -> None:
        self.background = background
        self.closed = False

    def __enter__(self) -> "_FakeKWallet":
        return self

    def __exit__(self, *exc_info) -> None:
        self.closed = True

    def safe_storage_passwords(self) -> dict[str, list[bytes]]:
        return {"chrome": [b"fake-password"]}

    def diagnostics(self, passwords=None) -> dict:
        return {"available": not self.closed, "background": self.background,
                "keys": {k: len(v) for k, v in (passwords or {}).items()}}


def test_open_kwallet_and_collect_passwords_diagnostics_before_close(monkeypatch):
    monkeypatch.setattr(cookies, "KWalletClient", _FakeKWallet)

    passwords, diagnostics = _open_kwallet_and_collect_passwords(background=True)

    assert passwords == {"chrome": [b"fake-password"]}
    # This is the load-bearing assertion: diagnostics() must see the wallet as still
    # "available" (not yet closed) because it was built inside the `with` block.
    assert diagnostics["available"] is True
    assert diagnostics["background"] is True
    assert diagnostics["keys"] == {"chrome": 1}


# --- collect_browser_sessions (full async pipeline) ---------------------------------

def _make_plaintext_chromium_db(path: Path, host: str, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer)"
    )
    con.execute(
        "insert into cookies values (?, 'sid', '/', ?, x'', 1, 0)",
        (host, value),
    )
    con.commit()
    con.close()


@pytest.mark.asyncio
async def test_collect_browser_sessions_end_to_end(tmp_path, monkeypatch):
    home = tmp_path
    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(cookies, "KWalletClient", _FakeKWallet)

    db_path = home / ".config" / "google-chrome" / "Default" / "Cookies"
    _make_plaintext_chromium_db(db_path, "claude.ai", "plaintext-session-value")

    found_cookies, diagnostics = await collect_browser_sessions(timeout=5.0, background=True)

    assert len(found_cookies) == 1
    cookie = found_cookies[0]
    assert cookie.host == "claude.ai"
    assert cookie.value == "plaintext-session-value"
    assert cookie.browser == "Chrome"

    assert diagnostics["matchedCookies"] == 1
    assert diagnostics["kwallet"]["available"] is True
    assert len(diagnostics["stores"]) == 1
    assert diagnostics["stores"][0]["matched"] == 1


@pytest.mark.asyncio
async def test_collect_without_pygobject_reports_the_undecryptable_hosts(tmp_path, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: tmp_path))
    db_path = tmp_path / ".config" / "google-chrome" / "Default" / "Cookies"
    db_path.parent.mkdir(parents=True)
    con = sqlite3.connect(str(db_path))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer)"
    )
    con.execute("insert into cookies values ('.claude.ai', 'sid', '/', '', ?, 1, 0)",
                (b"v10" + b"\x01" * 32,))
    con.commit()
    con.close()

    with patch.dict("sys.modules", {"gi": None}):
        found, diagnostics = await collect_browser_sessions(timeout=5.0, background=True)

    assert found == []
    assert diagnostics["kwallet"]["missingDependency"] == "PyGObject"
    assert diagnostics["stores"][0]["undecryptedHosts"] == [".claude.ai"]
    assert cookies.pygobject_blocks_cookies(diagnostics, ("claude.ai",))


# --- SQLite LIKE domain filtering & per-store crypto reuse --------------------------

def test_normalize_domains_collapses_covered_subdomains_and_dedupes():
    domains = (
        "claude.ai",
        ".CLAUDE.AI",
        "openai.com",
        "auth.openai.com",
        "antigravity.google.com",
        "gemini.google.com",
        "google.com",
        "accounts.google.com",
        "notgoogle.com",
    )
    assert cookies._normalize_domains(domains) == (
        "claude.ai",
        "openai.com",
        "google.com",
        "notgoogle.com",
    )


def test_sqlite_like_filter_rejects_suffix_false_positives_and_preserves_counts(tmp_path):
    # Chromium store with matching hosts, suffix false positive ("notclaude.ai"),
    # and unrelated noise rows.
    c_db = tmp_path / "Cookies"
    con = sqlite3.connect(str(c_db))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer, last_access_utc integer)"
    )
    con.executemany(
        "insert into cookies values (?, ?, '/', ?, x'', 1, 0, 0)",
        [
            (".claude.ai", "s1", "ok1"),
            ("api.claude.ai", "s2", "ok2"),
            ("notclaude.ai", "fp", "bad"),
            ("unrelated.example.org", "u1", "noise"),
            ("another.example.net", "u2", "noise"),
        ],
    )
    con.commit()
    con.close()

    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, MagicMock(), {}, ("claude.ai",))
    assert {c.host for c in found} == {".claude.ai", "api.claude.ai"}
    assert stats["rows"] == 5
    assert stats["matched"] == 2
    assert stats["errors"] == 0

    # Firefox store with the exact same host distribution.
    f_db = tmp_path / "cookies.sqlite"
    con = sqlite3.connect(str(f_db))
    con.execute(
        "create table moz_cookies (host text, name text, path text, value text, "
        "isSecure integer, expiry integer, lastAccessed integer)"
    )
    con.executemany(
        "insert into moz_cookies values (?, ?, '/', ?, 1, 0, 0)",
        [
            (".claude.ai", "s1", "ok1"),
            ("api.claude.ai", "s2", "ok2"),
            ("notclaude.ai", "fp", "bad"),
            ("unrelated.example.org", "u1", "noise"),
            ("another.example.net", "u2", "noise"),
        ],
    )
    con.commit()
    con.close()

    ff_found, ff_stats = cookies.read_firefox_cookies(f_db, ("claude.ai",))
    assert {c.host for c in ff_found} == {".claude.ai", "api.claude.ai"}
    assert ff_stats["rows"] == 5
    assert ff_stats["matched"] == 2
    assert ff_stats["errors"] == 0


def test_sqlite_like_filter_escapes_wildcards_and_handles_empty_domain(tmp_path):
    f_db = tmp_path / "cookies.sqlite"
    con = sqlite3.connect(str(f_db))
    con.execute(
        "create table moz_cookies (host text, name text, path text, value text, "
        "isSecure integer, expiry integer, lastAccessed integer)"
    )
    con.executemany(
        "insert into moz_cookies values (?, ?, '/', ?, 1, 0, 0)",
        [
            ("a_b.example", "exact", "v1"),
            ("axb.example", "wildcard_fp", "v2"),
            ("100%.example", "pct", "v3"),
        ],
    )
    con.commit()
    con.close()

    found, stats = cookies.read_firefox_cookies(f_db, ("a_b.example", "100%.example"))
    assert {c.host for c in found} == {"a_b.example", "100%.example"}
    assert stats["rows"] == 3
    assert stats["matched"] == 2

    # An empty normalized domain (e.g. ".") must fall back to the unfiltered scan safely.
    where_sql, where_params = cookies._build_host_like_where("host", cookies._normalize_domains((".",)))
    assert where_sql == "" and where_params == ()
    empty_found, empty_stats = cookies.read_firefox_cookies(f_db, (".",))
    assert empty_found == []
    assert empty_stats["rows"] == 3
    assert empty_stats["matched"] == 0


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_read_chromium_cookies_derives_pbkdf2_once_per_candidate_per_store(tmp_path, evp, monkeypatch):
    # Regression test: PBKDF2 must be computed once per candidate password per store
    # (3 key sizes/digests per candidate), not once per encrypted cookie.
    password = b"real-store-password"
    wrong_pw = b"wrong-first-password"
    passwords = {"chrome": [wrong_pw, password]}
    # chromium_key_candidates will produce: [wrong_pw, password, b"peanuts"] -> 3 candidates
    expected_candidates = len(cookies.chromium_key_candidates("chrome", passwords))
    assert expected_candidates == 3

    c_db = tmp_path / "Cookies"
    con = sqlite3.connect(str(c_db))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer, last_access_utc integer)"
    )
    rows = []
    for i in range(15):
        ct = _encrypt_v10_cbc(password, f"cookie-secret-value-{i:02d}".encode())
        rows.append((".claude.ai", f"sid{i}", "/", "", ct, 1, 0, 0))
    # Also add a suffix false positive that must not be decrypted at all.
    rows.append(("notclaude.ai", "fp", "/", "", _encrypt_v10_cbc(password, b"should-skip"), 1, 0, 0))
    con.executemany("insert into cookies values (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()

    real_pbkdf2 = hashlib.pbkdf2_hmac
    pbkdf2_calls = 0

    def counting_pbkdf2(*args, **kwargs):
        nonlocal pbkdf2_calls
        pbkdf2_calls += 1
        return real_pbkdf2(*args, **kwargs)

    monkeypatch.setattr(cookies.hashlib, "pbkdf2_hmac", counting_pbkdf2)

    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, evp, passwords, ("claude.ai",))

    assert len(found) == 15
    assert stats["rows"] == 16
    assert stats["matched"] == 15
    assert stats["decrypted"] == 15
    assert stats["errors"] == 0
    assert {c.value for c in found} == {f"cookie-secret-value-{i:02d}" for i in range(15)}
    # Exactly 3 PBKDF2 derivations (key_128, key_256_sha1, key_256_sha256) per candidate password,
    # independent of the 15 encrypted cookies in the store.
    assert pbkdf2_calls == expected_candidates * 3


def test_read_chromium_cookies_falls_back_to_decrypt_chromium_value_for_mock_crypto(tmp_path):
    c_db = tmp_path / "Cookies"
    con = sqlite3.connect(str(c_db))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer)"
    )
    con.execute("insert into cookies values ('.claude.ai', 'sid', '/', '', ?, 1, 0)", (b"v10" + b"\x02" * 16,))
    con.commit()
    con.close()

    mock_crypto = MagicMock()
    mock_crypto.decrypt_aes_128_cbc.return_value = b"mock-decrypted-value"
    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, mock_crypto, {"chrome": [b"pw"]}, ("claude.ai",))

    assert len(found) == 1
    assert found[0].value == "mock-decrypted-value"
    assert stats["decrypted"] == 1
    assert mock_crypto.decrypt_aes_128_cbc.called

