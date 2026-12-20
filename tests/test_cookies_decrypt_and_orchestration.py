"""End-to-end coverage for cookies.py paths that test_cookies_schema.py never touches:

decrypt_chromium_value's CBC/GCM decrypt-and-retry logic (test_cookies_schema.py's DB
fixtures seed the `value` column non-empty/plaintext, so `read_chromium_cookies`'s
`if not value and encrypted:` guard never fires and decrypt_chromium_value is never
called even indirectly), plus the cookie-store discovery/collection orchestration
(discover_cookie_stores, discover_gecko_cookie_stores, cookiejar_for_domains,
_collect_keyring_passwords, collect_browser_sessions) which previously had
zero direct test coverage (test_backend.py only ever patches collect_browser_sessions
wholesale).
"""

import ctypes
import hashlib
import os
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
    _collect_keyring_passwords,
    collect_browser_sessions,
    cookiejar_for_domains,
    decrypt_chromium_value,
    discover_cookie_stores,
    discover_gecko_cookie_stores,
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


# --- discover_cookie_stores / discover_gecko_cookie_stores -------------------------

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


def test_discover_gecko_cookie_stores_finds_profiles(tmp_path):
    home = tmp_path
    profile = home / ".mozilla" / "firefox" / "abc123.default-release"
    profile.mkdir(parents=True)
    (profile / "cookies.sqlite").write_bytes(b"sqlite-stub")

    # A non-file (directory) must not be reported.
    decoy = home / ".mozilla" / "firefox" / "decoy.default"
    decoy.mkdir(parents=True)
    (decoy / "cookies.sqlite").mkdir()

    stores = discover_gecko_cookie_stores(home)
    assert [store.path for store in stores] == [profile / "cookies.sqlite"]


def test_discover_sandboxed_and_additional_linux_browsers(tmp_path):
    from cookies import chromium_key_candidates

    home = tmp_path
    expected_chromium = [
        (
            home / ".var/app/com.google.Chrome/config/google-chrome/Default/Network/Cookies",
            "Chrome (Flatpak)",
            "chrome",
            "Default",
        ),
        (
            home / ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser/Profile 1/Cookies",
            "Brave (Flatpak)",
            "brave",
            "Profile 1",
        ),
        (
            home / ".var/app/com.microsoft.Edge/config/microsoft-edge/Default/Network/Cookies",
            "Edge (Flatpak)",
            "chrome",
            "Default",
        ),
        (
            home / ".config/opera/Network/Cookies",
            "Opera",
            "opera",
            "opera",
        ),
        (
            home / ".var/app/com.opera.Opera/config/opera/Cookies",
            "Opera (Flatpak)",
            "opera",
            "opera",
        ),
    ]
    for path, *_ in expected_chromium:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sqlite-stub")

    chromium_stores = {s.path: s for s in discover_cookie_stores(home)}
    for path, browser, family, profile in expected_chromium:
        assert path in chromium_stores, f"missing {browser} store at {path}"
        store = chromium_stores[path]
        assert store.browser == browser
        assert store.family == family
        assert store.profile == profile

    # Opera family must try the dedicated opera key bucket before chrome/generic.
    keys = chromium_key_candidates("opera", {"opera": [b"opera-secret"], "chrome": [b"chrome-secret"]})
    assert keys[0] == b"opera-secret"

    expected_gecko = [
        (
            home / "snap/firefox/common/.mozilla/firefox/snap123.default/cookies.sqlite",
            "Firefox (Snap)",
            "gecko",
            "snap123.default",
        ),
        (
            home / ".floorp/flp1.default/cookies.sqlite",
            "Floorp",
            "gecko",
            "flp1.default",
        ),
        (
            home / ".var/app/one.ablaze.floorp/.floorp/flp2.default/cookies.sqlite",
            "Floorp",
            "gecko",
            "flp2.default",
        ),
        (
            home / ".waterfox/wf1.default/cookies.sqlite",
            "Waterfox",
            "gecko",
            "wf1.default",
        ),
        (
            home / ".var/app/net.waterfox.waterfox/.waterfox/wf2.default/cookies.sqlite",
            "Waterfox",
            "gecko",
            "wf2.default",
        ),
    ]
    for path, *_ in expected_gecko:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sqlite-stub")

    gecko_stores = {s.path: s for s in discover_gecko_cookie_stores(home)}
    for path, browser, family, profile in expected_gecko:
        assert path in gecko_stores, f"missing {browser} store at {path}"
        store = gecko_stores[path]
        assert store.browser == browser
        assert store.family == family
        assert store.profile == profile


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


# --- _collect_keyring_passwords -----------------------------------------------------

class _FakeKWallet:
    """Minimal KWalletClient stand-in that records whether diagnostics() was called
    before close() -- the ordering the real code depends on (see the comment in
    _collect_keyring_passwords in cookies.py)."""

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


def test_collect_keyring_passwords_diagnostics_before_close():
    passwords, diagnostics = _collect_keyring_passwords(_FakeKWallet, background=True)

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

    with patch.dict("sys.modules", {"gi": None}), \
         patch("crypto.shutil.which", return_value=None):
        found, diagnostics = await collect_browser_sessions(timeout=5.0, background=True)

    assert found == []
    assert diagnostics["kwallet"]["missingDependency"] == "PyGObject"
    assert diagnostics["keyring"]["missingDependency"] == "PyGObject"
    assert diagnostics["stores"][0]["undecryptedHosts"] == [".claude.ai"]
    assert cookies.pygobject_blocks_cookies(diagnostics, ("claude.ai",))


def test_chromium_key_candidates_merges_keyring_buckets_before_peanuts():
    passwords = {
        "chrome": [b"kwallet-chrome", b"ss-chrome"],
        "chromium": [b"ss-chromium"],
        "electron": [b"ss-electron"],
        "generic": [b"kwallet-chrome", b"ss-chrome", b"ss-chromium", b"ss-electron"],
    }
    candidates = cookies.chromium_key_candidates("chrome", passwords)
    assert candidates[-1] == b"peanuts"
    assert candidates[:4] == [b"kwallet-chrome", b"ss-chrome", b"ss-chromium", b"ss-electron"]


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
    pred_sql, pred_params = cookies._build_host_like_predicate("host", cookies._normalize_domains((".",)))
    assert pred_sql == "" and pred_params == ()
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


# --- Sandboxed (Flatpak & Snap) store discovery & Secret Service merge --------------

def test_discover_cookie_stores_finds_native_flatpak_and_snap_without_duplicates(tmp_path):
    home = tmp_path
    files = [
        home / ".config" / "google-chrome" / "Default" / "Network" / "Cookies",
        home / ".var" / "app" / "com.google.Chrome" / "config" / "google-chrome" / "Default" / "Network" / "Cookies",
        home / ".var" / "app" / "org.chromium.Chromium" / "config" / "chromium" / "Default" / "Cookies",
        home / ".var" / "app" / "com.brave.Browser" / "config" / "BraveSoftware" / "Brave-Browser" / "Profile 1" / "Network" / "Cookies",
        home / ".var" / "app" / "com.microsoft.Edge" / "config" / "microsoft-edge" / "Default" / "Cookies",
        home / "snap" / "chromium" / "common" / "chromium" / "Default" / "Network" / "Cookies",
        home / "snap" / "brave" / "common" / ".config" / "BraveSoftware" / "Brave-Browser" / "Default" / "Cookies",
    ]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"sqlite-stub")

    # Versioned Snap symlink directory (~/snap/chromium/current/...) must NOT be discovered.
    snap_current = home / "snap" / "chromium" / "current" / ".config" / "chromium" / "Default"
    snap_current.mkdir(parents=True, exist_ok=True)
    (snap_current / "Cookies").write_bytes(b"sqlite-stub")

    stores = discover_cookie_stores(home)
    by_path = {s.path: s for s in stores}

    for f in files:
        assert f in by_path, f"Missing expected store: {f}"
    assert (snap_current / "Cookies") not in by_path

    # Distinct browser labels ensure native, Flatpak, and Snap "Default" profiles never merge.
    assert by_path[files[0]].browser == "Chrome"
    assert by_path[files[1]].browser == "Chrome (Flatpak)"
    assert by_path[files[2]].browser == "Chromium (Flatpak)"
    assert by_path[files[5]].browser == "Chromium (Snap)"
    assert by_path[files[5]].profile == "Default"
    assert by_path[files[6]].browser == "Brave (Snap)"

    paths = [s.path for s in stores]
    assert len(paths) == len(set(paths))


def test_discover_gecko_cookie_stores_finds_native_flatpak_and_snap(tmp_path):
    home = tmp_path
    native = home / ".mozilla" / "firefox" / "p1.default-release" / "cookies.sqlite"
    flatpak = home / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox" / "p2.default-release" / "cookies.sqlite"
    snap = home / "snap" / "firefox" / "common" / ".mozilla" / "firefox" / "p3.default-release" / "cookies.sqlite"
    for f in (native, flatpak, snap):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"sqlite-stub")

    stores = discover_gecko_cookie_stores(home)
    paths = [store.path for store in stores]
    assert set(paths) == {native, flatpak, snap}
    assert len(paths) == len(set(paths))


@pytest.mark.asyncio
@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
async def test_collect_browser_sessions_merges_secret_service_and_decrypts_v11(tmp_path, evp, monkeypatch):
    home = tmp_path
    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: home))

    class _UnavailableKWallet:
        def __init__(self, background: bool = False) -> None:
            self.background = background

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return None

        def safe_storage_passwords(self):
            return {"chrome": [], "chromium": [], "brave": [], "antigravity": [], "electron": [], "generic": []}

        def diagnostics(self, passwords=None):
            return {"available": False, "status": "unavailable", "locked": False, "background": self.background,
                    "message": "No enabled KWallet service responded", "missingDependency": "", "safeStorageKeys": {}}

    class _FakeSecretService:
        def __init__(self, background: bool = False) -> None:
            self.background = background

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return None

        def safe_storage_passwords(self):
            return {"chromium": [b"secret-service-v11-pw"], "generic": [b"secret-service-v11-pw"]}

        def diagnostics(self, passwords=None):
            return {"available": True, "status": "ok", "locked": False, "background": self.background,
                    "service": "org.freedesktop.secrets", "message": "Secret Service session opened",
                    "missingDependency": "", "safeStorageKeys": {"chromium": 1, "generic": 1}}

    monkeypatch.setattr(cookies, "KWalletClient", _UnavailableKWallet)
    monkeypatch.setattr(cookies, "SecretServiceClient", _FakeSecretService)

    # Create a Flatpak Chromium store with a real v11 AES-128-CBC encrypted cookie.
    db_path = home / ".var" / "app" / "org.chromium.Chromium" / "config" / "chromium" / "Default" / "Network" / "Cookies"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    v10_ct = _encrypt_v10_cbc(b"secret-service-v11-pw", b"claude-session-from-secret-service")
    v11_ct = b"v11" + v10_ct[3:]
    con = sqlite3.connect(str(db_path))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer, last_access_utc integer)"
    )
    con.execute("insert into cookies values ('.claude.ai', 'sessionKey', '/', '', ?, 1, 0, 0)", (v11_ct,))
    con.commit()
    con.close()

    found_cookies, diagnostics = await collect_browser_sessions(timeout=5.0, background=True)

    assert len(found_cookies) == 1
    assert found_cookies[0].browser == "Chromium (Flatpak)"
    assert found_cookies[0].value == "claude-session-from-secret-service"
    assert diagnostics["secretService"]["status"] == "ok"
    assert diagnostics["activeKeyring"] == "Secret Service"
    assert diagnostics["matchedCookies"] == 1


# --- Per-prefix key/cipher hoisting regression tests --------------------------------

def _encrypt_chromium_cbc(password: bytes, plaintext: bytes, prefix: bytes = b"v10") -> bytes:
    key = hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 16)
    ct = subprocess.run(
        [_OPENSSL, "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", LINUX_IV.hex()],
        input=plaintext, capture_output=True, check=True,
    ).stdout
    return prefix + ct


def _encrypt_chromium_gcm(
    evp: OpenSslEvp,
    password: bytes,
    plaintext: bytes,
    *,
    digest: str = "sha1",
    prefix: bytes = b"v11",
) -> bytes:
    """Encrypt a real Chromium-shaped AES-256-GCM cookie value via libcrypto."""
    lib = evp.lib
    lib.EVP_EncryptInit_ex.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.EVP_EncryptInit_ex.restype = ctypes.c_int
    lib.EVP_EncryptUpdate.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_void_p, ctypes.c_int,
    ]
    lib.EVP_EncryptUpdate.restype = ctypes.c_int
    lib.EVP_EncryptFinal_ex.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
    ]
    lib.EVP_EncryptFinal_ex.restype = ctypes.c_int

    key = hashlib.pbkdf2_hmac(digest, password, SALT, 1, 32)
    nonce = os.urandom(12)
    ctx = lib.EVP_CIPHER_CTX_new()
    assert ctx
    try:
        cipher = lib.EVP_aes_256_gcm()
        assert lib.EVP_EncryptInit_ex(ctx, cipher, None, None, None) == 1
        assert lib.EVP_CIPHER_CTX_ctrl(ctx, evp.EVP_CTRL_GCM_SET_IVLEN, len(nonce), None) == 1
        assert lib.EVP_EncryptInit_ex(ctx, None, None, ctypes.create_string_buffer(key), ctypes.create_string_buffer(nonce)) == 1

        out = ctypes.create_string_buffer(len(plaintext) + 16)
        out_len = ctypes.c_int(0)
        assert lib.EVP_EncryptUpdate(ctx, out, ctypes.byref(out_len), ctypes.create_string_buffer(plaintext), len(plaintext)) == 1
        total = out_len.value

        final_len = ctypes.c_int(0)
        assert lib.EVP_EncryptFinal_ex(ctx, ctypes.byref(out, total), ctypes.byref(final_len)) == 1
        total += final_len.value

        tag = ctypes.create_string_buffer(16)
        # EVP_CTRL_GCM_GET_TAG == 0x10
        assert lib.EVP_CIPHER_CTX_ctrl(ctx, 0x10, 16, tag) == 1
        return prefix + nonce + out.raw[:total] + tag.raw[:16]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def _count_evp_calls(evp: OpenSslEvp, monkeypatch) -> dict[str, int]:
    counts = {"cbc": 0, "gcm": 0, "total": 0}
    orig_cbc = evp._decrypt_with_ctx
    orig_gcm = evp._decrypt_gcm_with_ctx

    def wrapped_cbc(*args, **kwargs):
        counts["cbc"] += 1
        counts["total"] += 1
        return orig_cbc(*args, **kwargs)

    def wrapped_gcm(*args, **kwargs):
        counts["gcm"] += 1
        counts["total"] += 1
        return orig_gcm(*args, **kwargs)

    monkeypatch.setattr(evp, "_decrypt_with_ctx", wrapped_cbc)
    monkeypatch.setattr(evp, "_decrypt_gcm_with_ctx", wrapped_gcm)
    return counts


def _write_chromium_cookie_rows(db_path: Path, rows: list[tuple[str, str, bytes]]) -> None:
    con = sqlite3.connect(str(db_path))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer, last_access_utc integer)"
    )
    con.executemany(
        "insert into cookies values (?, ?, '/', '', ?, 1, 0, 0)",
        rows,
    )
    con.commit()
    con.close()


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_read_chromium_cookies_hoists_non_first_key_per_store(tmp_path, evp, monkeypatch):
    # Winning password sits at index 4 (4 wrong keys before it, plus peanuts at index 5).
    real_pw = b"winning-key-at-index-4"
    passwords = {
        "chrome": [b"wrong-0", b"wrong-1", b"wrong-2", b"wrong-3", real_pw],
    }
    rows = [
        (".claude.ai", f"sid{i}", _encrypt_chromium_cbc(real_pw, f"session-token-value-{i:03d}".encode(), prefix=b"v11"))
        for i in range(50)
    ]
    c_db = tmp_path / "Cookies"
    _write_chromium_cookie_rows(c_db, rows)

    evp_counts = _count_evp_calls(evp, monkeypatch)
    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, evp, passwords, ("claude.ai",))

    assert len(found) == 50
    assert stats["decrypted"] == 50
    assert stats["errors"] == 0
    assert {c.value for c in found} == {f"session-token-value-{i:03d}" for i in range(50)}
    # Row 0 tries 4 wrong keys * 3 modes (12 calls) + 1 winning CBC call = 13;
    # Rows 1..49 hit the hoisted (4, "cbc") hint in 1 call each = 49 -> 62 total (vs 650 unhoisted).
    assert evp_counts["total"] == 62
    assert evp_counts["cbc"] == 54
    assert evp_counts["gcm"] == 8


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_read_chromium_cookies_hoists_v10_and_v11_hints_independently(tmp_path, evp, monkeypatch):
    # Interleaved v10 (peanuts, index 2) and v11 (kwallet key, index 1) rows must not
    # overwrite each other's preferred hint.
    kwallet_pw = b"kwallet-v11-secret"
    passwords = {"chrome": [b"wrong-first", kwallet_pw]}
    rows: list[tuple[str, str, bytes]] = []
    expected: set[str] = set()
    for i in range(10):
        v10_val = f"peanuts-v10-cookie-{i:02d}"
        v11_val = f"kwallet-v11-cookie-{i:02d}"
        expected.add(v10_val)
        expected.add(v11_val)
        rows.append((".claude.ai", f"v10_{i}", _encrypt_chromium_cbc(b"peanuts", v10_val.encode(), prefix=b"v10")))
        rows.append((".claude.ai", f"v11_{i}", _encrypt_chromium_cbc(kwallet_pw, v11_val.encode(), prefix=b"v11")))

    c_db = tmp_path / "Cookies"
    _write_chromium_cookie_rows(c_db, rows)

    evp_counts = _count_evp_calls(evp, monkeypatch)
    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, evp, passwords, ("claude.ai",))

    assert len(found) == 20
    assert stats["decrypted"] == 20
    assert stats["errors"] == 0
    assert {c.value for c in found} == expected
    # First v10 row: 2 wrong keys * 3 + 1 = 7; first v11 row: 1 wrong key * 3 + 1 = 4;
    # remaining 18 interleaved rows each succeed on the first try = 18 -> 29 total.
    assert evp_counts["total"] == 29


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_read_chromium_cookies_handles_mixed_cbc_and_gcm_and_skips_non_block_cbc(tmp_path, evp, monkeypatch):
    # Mix of AES-256-GCM (sha256, non-16-byte-multiple body) and AES-128-CBC rows under v11.
    real_pw = b"mixed-cipher-key"
    passwords = {"chrome": [b"wrong-0", b"wrong-1", real_pw]}
    rows: list[tuple[str, str, bytes]] = []
    expected: set[str] = set()
    for i in range(10):
        # 17-byte plaintext -> 12 + 17 + 16 = 45-byte body (not a multiple of 16 -> CBC skipped)
        val = f"gcm-cookie-val-{i:02d}"
        assert len(val) == 17
        expected.add(val)
        rows.append((
            ".claude.ai",
            f"gcm_{i}",
            _encrypt_chromium_gcm(evp, real_pw, val.encode(), digest="sha256", prefix=b"v11"),
        ))
    for i in range(10):
        val = f"cbc-cookie-value-{i:02d}"
        expected.add(val)
        rows.append((
            ".claude.ai",
            f"cbc_{i}",
            _encrypt_chromium_cbc(real_pw, val.encode(), prefix=b"v11"),
        ))

    c_db = tmp_path / "Cookies"
    _write_chromium_cookie_rows(c_db, rows)

    evp_counts = _count_evp_calls(evp, monkeypatch)
    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, evp, passwords, ("claude.ai",))

    assert len(found) == 20
    assert stats["decrypted"] == 20
    assert stats["errors"] == 0
    assert {c.value for c in found} == expected
    # GCM rows (len(body) == 45): 0 CBC calls; row 0 tries 2 wrong keys * 2 GCM + gcm_sha1 + gcm_sha256 = 6;
    # rows 1..9 hit hoisted (2, "gcm_sha256") = 9 GCM calls.
    # First CBC row: preferred (2, "gcm_sha256") fails (1 GCM), then fallback scans keys 0,1 (6 calls) + (2, "cbc") = 8;
    # remaining 9 CBC rows hit hoisted (2, "cbc") = 9 CBC calls.
    # Total: 12 CBC calls + 20 GCM calls = 32 calls.
    assert evp_counts["cbc"] == 12
    assert evp_counts["gcm"] == 20
    assert evp_counts["total"] == 32


@pytest.mark.skipif(_OPENSSL is None, reason="openssl CLI not available")
def test_read_chromium_cookies_rotated_keys_and_undecryptable_row_preserve_parity(tmp_path, evp, monkeypatch):
    # Store rotates from key_old (index 1) to key_new (index 3), with a corrupt row in between.
    key_old = b"old-rotated-key"
    key_new = b"new-rotated-key"
    passwords = {"chrome": [b"wrong-0", key_old, b"wrong-2", key_new]}
    rows: list[tuple[str, str, bytes]] = []
    expected: set[str] = set()
    for i in range(10):
        val = f"old-key-cookie-{i:02d}"
        expected.add(val)
        rows.append((".claude.ai", f"old_{i}", _encrypt_chromium_cbc(key_old, val.encode(), prefix=b"v11")))

    # Corrupt/undecryptable row must be reported accurately without breaking subsequent rows.
    rows.append((".corrupt.claude.ai", "bad", b"v11" + b"\x00" * 32))

    for i in range(10):
        val = f"new-key-cookie-{i:02d}"
        expected.add(val)
        rows.append((".claude.ai", f"new_{i}", _encrypt_chromium_cbc(key_new, val.encode(), prefix=b"v11")))

    c_db = tmp_path / "Cookies"
    _write_chromium_cookie_rows(c_db, rows)

    evp_counts = _count_evp_calls(evp, monkeypatch)
    store = cookies.CookieStore("Chrome", "chrome", "Default", c_db)
    found, stats = cookies.read_chromium_cookies(store, evp, passwords, ("claude.ai",))

    assert len(found) == 20
    assert stats["matched"] == 21
    assert stats["decrypted"] == 20
    assert stats["errors"] == 1
    assert stats["undecryptedHosts"] == [".corrupt.claude.ai"]
    assert {c.value for c in found} == expected
    # First old row: 4 calls; next 9 old rows: 9 calls;
    # Corrupt row: tries preferred (1,"cbc") + remaining 14 combinations across 5 keys = 15 calls (keeps old hint);
    # First new row: tries preferred (1,"cbc") + scans keys 0,1(gcm),2 + (3,"cbc") = 10 calls (updates hint to (3,"cbc"));
    # Remaining 9 new rows: 9 calls -> 47 total.
    assert evp_counts["total"] == 47


# --- Direct read-only SQLite reads & single-pass SQL aggregation --------------------

def _make_chromium_db_with_times(path: Path, rows: list[tuple[str | None, str, str, bytes, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer, last_access_utc integer)"
    )
    con.executemany(
        "insert into cookies values (?, ?, '/', ?, ?, 1, 0, ?)",
        rows,
    )
    con.commit()
    con.close()


def _make_firefox_db_with_times(path: Path, rows: list[tuple[str | None, str, str, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute(
        "create table moz_cookies (host text, name text, path text, value text, "
        "isSecure integer, expiry integer, lastAccessed integer)"
    )
    con.executemany(
        "insert into moz_cookies values (?, ?, '/', ?, 1, 0, ?)",
        rows,
    )
    con.commit()
    con.close()


def test_direct_ro_reads_skip_sqlite_copy_and_quote_special_chars(tmp_path, monkeypatch):
    # Special characters '?' and '#' in the path must be percent-quoted so mode=ro holds.
    c_dir = tmp_path / "profile?one#frag"
    c_db = c_dir / "Cookies"
    f_db = c_dir / "cookies.sqlite"
    _make_chromium_db_with_times(c_db, [(".claude.ai", "sid", "c-val", b"", 13434609475043128)])
    _make_firefox_db_with_times(f_db, [(".claude.ai", "sid", "f-val", 1779234546662825)])

    def _forbid_copy(*args, **kwargs):
        raise AssertionError("sqlite_copy must not be called on steady-state read")

    monkeypatch.setattr(cookies, "sqlite_copy", _forbid_copy)

    c_found, c_stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", c_db), MagicMock(), {}, ("claude.ai",)
    )
    assert [c.value for c in c_found] == ["c-val"]
    assert c_stats["rows"] == 1 and c_stats["matched"] == 1 and c_stats["errors"] == 0

    f_found, f_stats = cookies.read_firefox_cookies(f_db, ("claude.ai",))
    assert [c.value for c in f_found] == ["f-val"]
    assert f_stats["rows"] == 1 and f_stats["matched"] == 1 and f_stats["errors"] == 0


def test_symlinked_db_and_sidecars_refused_with_zero_target_reads(tmp_path, monkeypatch):
    real_c = tmp_path / "real_cookies"
    _make_chromium_db_with_times(real_c, [(".claude.ai", "sid", "secret", b"", 13434609475043128)])
    real_f = tmp_path / "real_moz_cookies.sqlite"
    _make_firefox_db_with_times(real_f, [(".claude.ai", "sid", "secret", 1779234546662825)])
    decoy_target = tmp_path / "sensitive_target"
    decoy_target.write_bytes(b"do-not-read")

    wal_case = tmp_path / "wal_case" / "Cookies"
    _make_chromium_db_with_times(wal_case, [(".claude.ai", "sid", "v", b"", 0)])
    wal_case.with_name("Cookies-wal").symlink_to(decoy_target)

    dangling_case = tmp_path / "dangling_case" / "cookies.sqlite"
    _make_firefox_db_with_times(dangling_case, [(".claude.ai", "sid", "v", 0)])
    dangling_case.with_name("cookies.sqlite-wal").symlink_to(tmp_path / "nonexistent-target")

    shm_case = tmp_path / "shm_case" / "cookies.sqlite"
    _make_firefox_db_with_times(shm_case, [(".claude.ai", "sid", "v", 0)])
    shm_case.with_name("cookies.sqlite-shm").symlink_to(decoy_target)

    connect_calls: list[object] = []
    copy_calls: list[object] = []

    def _spy_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        raise AssertionError("sqlite3.connect must not be called for symlinked DB/sidecar")

    def _spy_copy(*args, **kwargs):
        copy_calls.append((args, kwargs))
        raise AssertionError("sqlite_copy must not be called for symlinked DB/sidecar")

    monkeypatch.setattr(cookies.sqlite3, "connect", _spy_connect)
    monkeypatch.setattr(cookies, "sqlite_copy", _spy_copy)

    # 1. Symlinked Chromium DB
    sym_c = tmp_path / "sym_Cookies"
    sym_c.symlink_to(real_c)
    found, stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", sym_c), MagicMock(), {}, ("claude.ai",)
    )
    assert found == [] and stats["errors"] == 1

    # 2. Symlinked Firefox DB
    sym_f = tmp_path / "sym_cookies.sqlite"
    sym_f.symlink_to(real_f)
    found, stats = cookies.read_firefox_cookies(sym_f, ("claude.ai",))
    assert found == [] and stats["errors"] == 1

    # 3. Real DB with symlinked -wal sidecar (pointing to existing file)
    found, stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", wal_case), MagicMock(), {}, ("claude.ai",)
    )
    assert found == [] and stats["errors"] == 1

    # 4. Real DB with dangling symlink -wal sidecar
    found, stats = cookies.read_firefox_cookies(dangling_case, ("claude.ai",))
    assert found == [] and stats["errors"] == 1

    # 5. Real DB with symlinked -shm sidecar
    found, stats = cookies.read_firefox_cookies(shm_case, ("claude.ai",))
    assert found == [] and stats["errors"] == 1

    assert connect_calls == []
    assert copy_calls == []


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: _make_op_error("database is locked", sqlite3.SQLITE_BUSY),
        lambda: _make_op_error("database table is locked", sqlite3.SQLITE_LOCKED),
        lambda: _make_op_error("attempt to write a readonly database", sqlite3.SQLITE_READONLY),
        lambda: sqlite3.DatabaseError("database disk image is malformed"),
    ],
    ids=["SQLITE_BUSY", "SQLITE_LOCKED", "SQLITE_READONLY", "DatabaseError"],
)
def test_direct_ro_errors_fall_back_to_sqlite_copy_and_wal_retry(tmp_path, monkeypatch, exc_factory):
    c_db = tmp_path / "Cookies"
    f_db = tmp_path / "cookies.sqlite"
    _make_chromium_db_with_times(c_db, [(".claude.ai", "sid", "c-fallback", b"", 13434609475043128)])
    _make_firefox_db_with_times(f_db, [(".claude.ai", "sid", "f-fallback", 1779234546662825)])

    real_connect = sqlite3.connect
    real_copy = cookies.sqlite_copy
    real_wal_retry = cookies._query_sqlite_with_wal_retry
    events: list[str] = []

    def _flaky_connect(target, *args, **kwargs):
        if str(c_db.name) in str(target) or str(f_db.name) in str(target):
            if "tallybar-cookie-" not in str(target):
                events.append("direct-fail")
                raise exc_factory()
        return real_connect(target, *args, **kwargs)

    def _spy_copy(path):
        events.append("sqlite_copy")
        return real_copy(path)

    def _spy_wal_retry(tmp, query_fn):
        events.append("wal_retry")
        return real_wal_retry(tmp, query_fn)

    monkeypatch.setattr(cookies.sqlite3, "connect", _flaky_connect)
    monkeypatch.setattr(cookies, "sqlite_copy", _spy_copy)
    monkeypatch.setattr(cookies, "_query_sqlite_with_wal_retry", _spy_wal_retry)

    c_found, c_stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", c_db), MagicMock(), {}, ("claude.ai",)
    )
    assert [c.value for c in c_found] == ["c-fallback"]
    assert c_stats["rows"] == 1 and c_stats["matched"] == 1 and c_stats["errors"] == 0
    assert events == ["direct-fail", "sqlite_copy", "wal_retry"]

    events.clear()
    f_found, f_stats = cookies.read_firefox_cookies(f_db, ("claude.ai",))
    assert [c.value for c in f_found] == ["f-fallback"]
    assert f_stats["rows"] == 1 and f_stats["matched"] == 1 and f_stats["errors"] == 0
    assert events == ["direct-fail", "sqlite_copy", "wal_retry"]


def _make_op_error(message: str, code: int) -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError(message)
    exc.sqlite_errorcode = code
    return exc


@pytest.mark.asyncio
async def test_sweep_stale_cookie_dirs_runs_at_most_once_across_8_profiles(tmp_path, monkeypatch):
    home = tmp_path
    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(cookies, "KWalletClient", _FakeKWallet)

    for i in range(4):
        _make_chromium_db_with_times(
            home / ".config" / "google-chrome" / f"Profile {i}" / "Cookies",
            [(".claude.ai", "sid", f"c-{i}", b"", 13434609475043128 + i * 1_000_000)],
        )
        _make_firefox_db_with_times(
            home / ".mozilla" / "firefox" / f"p{i}.default" / "cookies.sqlite",
            [(".claude.ai", "sid", f"f-{i}", 1779234546662825 + i * 1_000_000)],
        )

    sweep_calls = 0
    copy_calls = 0
    real_copy = cookies.sqlite_copy

    def _count_sweep():
        nonlocal sweep_calls
        sweep_calls += 1

    def _count_copy(path):
        nonlocal copy_calls
        copy_calls += 1
        return real_copy(path)

    monkeypatch.setattr(cookies, "_sweep_stale_cookie_dirs", _count_sweep)
    monkeypatch.setattr(cookies, "sqlite_copy", _count_copy)

    # Steady-state 8-profile run: zero copies, at most one sweep.
    found, diag = await collect_browser_sessions(timeout=5.0, background=True)
    assert len(found) == 8
    assert len(diag["stores"]) == 8
    assert copy_calls == 0
    assert sweep_calls <= 1

    # Fallback 8-profile run (every live read hits SQLITE_BUSY): all 8 copy, still at most one sweep.
    sweep_calls = 0
    copy_calls = 0
    real_connect = sqlite3.connect

    def _busy_live_connect(target, *args, **kwargs):
        if "tallybar-cookie-" not in str(target):
            raise _make_op_error("database is locked", sqlite3.SQLITE_BUSY)
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(cookies.sqlite3, "connect", _busy_live_connect)
    found_fb, diag_fb = await collect_browser_sessions(timeout=5.0, background=True)
    assert len(found_fb) == 8
    assert copy_calls == 8
    assert sweep_calls <= 1


def test_single_pass_explain_query_plan_and_exact_stats_parity(tmp_path):
    # Noise row has the HIGHEST timestamp (crucial for mostRecentlyActiveStore),
    # suffix false positive has the second highest, matching row has an older timestamp.
    c_t_match = 13434609475043128
    c_t_fp = 13434609575043128
    c_t_noise = 13434609999043128
    c_db = tmp_path / "Cookies"
    _make_chromium_db_with_times(
        c_db,
        [
            (".claude.ai", "s1", "ok1", b"", c_t_match),
            ("api.claude.ai", "s2", "", b"v10" + b"\x00" * 32, c_t_match),
            ("notclaude.ai", "fp", "bad", b"", c_t_fp),
            ("unrelated.example.org", "u1", "noise", b"", c_t_noise),
            (None, "nullhost", "noise2", b"", 0),
        ],
    )

    f_t_match = 1779234546662825
    f_t_fp = 1779234646662825
    f_t_noise = 1779234999662825
    f_db = tmp_path / "cookies.sqlite"
    _make_firefox_db_with_times(
        f_db,
        [
            (".claude.ai", "s1", "ok1", f_t_match),
            ("notclaude.ai", "fp", "bad", f_t_fp),
            ("unrelated.example.org", "u1", "noise", f_t_noise),
            (None, "nullhost", "noise2", 0),
        ],
    )

    # Confirm EXPLAIN QUERY PLAN avoids USE TEMP B-TREE on both aggregate and rowid
    # queries, and uses USING COVERING INDEX on realistic indexed browser schemas.
    norm_domains = cookies._normalize_domains(("claude.ai", "google.com"))

    c_pred, c_params = cookies._build_host_like_predicate("host_key", norm_domains)
    with sqlite3.connect(str(c_db)) as con:
        con.execute("CREATE UNIQUE INDEX cookies_unique_index ON cookies(host_key, name, path)")
        c_cols = {r[1] for r in con.execute("pragma table_info(cookies)")}
        c_agg_plan = [r[3] for r in con.execute("EXPLAIN QUERY PLAN " + cookies._build_chromium_aggregate_query(c_cols))]
        c_row_plan = [
            r[3]
            for r in con.execute(
                "EXPLAIN QUERY PLAN " + cookies._build_chromium_query(c_cols, c_pred, use_rowid_subquery=True),
                c_params,
            )
        ]
    assert not any("USE TEMP B-TREE" in step for step in c_agg_plan)
    assert not any("USE TEMP B-TREE" in step for step in c_row_plan)
    assert any("USING COVERING INDEX" in step for step in c_row_plan)

    f_pred, f_params = cookies._build_host_like_predicate("host", norm_domains)
    with sqlite3.connect(str(f_db)) as con:
        con.execute("CREATE UNIQUE INDEX moz_uniqueid ON moz_cookies(name, host, path)")
        f_cols = {r[1] for r in con.execute("pragma table_info(moz_cookies)")}
        f_agg_plan = [r[3] for r in con.execute("EXPLAIN QUERY PLAN " + cookies._build_firefox_aggregate_query(f_cols))]
        f_row_plan = [
            r[3]
            for r in con.execute(
                "EXPLAIN QUERY PLAN " + cookies._build_firefox_query(f_cols, f_pred, use_rowid_subquery=True),
                f_params,
            )
        ]
    assert not any("USE TEMP B-TREE" in step for step in f_agg_plan)
    assert not any("USE TEMP B-TREE" in step for step in f_row_plan)
    assert any("USING COVERING INDEX" in step for step in f_row_plan)

    # Confirm exact stats parity (rows, lastUsedUnix, matched, decrypted, errors, undecryptedHosts).
    mock_crypto = MagicMock()
    mock_crypto.decrypt_aes_128_cbc.side_effect = RuntimeError("fail")
    mock_crypto.decrypt_aes_256_gcm.side_effect = RuntimeError("fail")
    c_found, c_stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", c_db), mock_crypto, {}, ("claude.ai", "google.com")
    )
    assert [c.value for c in c_found] == ["ok1"]
    assert c_stats["rows"] == 5
    assert c_stats["matched"] == 2
    assert c_stats["decrypted"] == 0
    assert c_stats["errors"] == 1
    assert c_stats["undecryptedHosts"] == ["api.claude.ai"]
    assert c_stats["lastUsedUnix"] == pytest.approx(cookies._chromium_time_unix(c_t_noise))

    f_found, f_stats = cookies.read_firefox_cookies(f_db, ("claude.ai", "google.com"))
    assert [c.value for c in f_found] == ["ok1"]
    assert f_stats["rows"] == 4
    assert f_stats["matched"] == 1
    assert f_stats["errors"] == 0
    assert f_stats["lastUsedUnix"] == pytest.approx(cookies._unix_time_any_unit(f_t_noise))

    # Zero matching rows still computes exact table-wide rows and lastUsedUnix.
    f_none, f_none_stats = cookies.read_firefox_cookies(f_db, ("chatgpt.com",))
    assert f_none == []
    assert f_none_stats["rows"] == 4
    assert f_none_stats["matched"] == 0
    assert f_none_stats["lastUsedUnix"] == pytest.approx(cookies._unix_time_any_unit(f_t_noise))

    # Empty tables return rows=0, lastUsedUnix=0.0 without error.
    empty_c_db = tmp_path / "empty_Cookies"
    _make_chromium_db_with_times(empty_c_db, [])
    ec_found, ec_stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", empty_c_db), mock_crypto, {}, ("claude.ai",)
    )
    assert ec_found == []
    assert ec_stats["rows"] == 0
    assert ec_stats["lastUsedUnix"] == 0.0
    assert ec_stats["errors"] == 0

    empty_db = tmp_path / "empty_cookies.sqlite"
    _make_firefox_db_with_times(empty_db, [])
    e_found, e_stats = cookies.read_firefox_cookies(empty_db, ("claude.ai",))
    assert e_found == []
    assert e_stats["rows"] == 0
    assert e_stats["lastUsedUnix"] == 0.0
    assert e_stats["errors"] == 0

    # Older schemas without last_access_utc / lastAccessed substitute 0 in both aggregate and row queries.
    old_c_db = tmp_path / "old_Cookies"
    with sqlite3.connect(str(old_c_db)) as con:
        con.execute("create table cookies (host_key text, name text, path text, value text, encrypted_value blob)")
        con.execute("insert into cookies values ('.claude.ai', 's1', '/', 'old-c', x'')")
        con.execute("insert into cookies values ('unrelated.example.org', 'u1', '/', 'noise', x'')")
    oc_found, oc_stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", old_c_db), mock_crypto, {}, ("claude.ai",)
    )
    assert [c.value for c in oc_found] == ["old-c"]
    assert oc_stats["rows"] == 2
    assert oc_stats["matched"] == 1
    assert oc_stats["lastUsedUnix"] == 0.0
    assert oc_stats["errors"] == 0

    old_f_db = tmp_path / "old_cookies.sqlite"
    with sqlite3.connect(str(old_f_db)) as con:
        con.execute("create table moz_cookies (host text, name text, path text, value text, isSecure integer, expiry integer)")
        con.execute("insert into moz_cookies values ('.claude.ai', 's1', '/', 'old-f', 1, 0)")
        con.execute("insert into moz_cookies values ('unrelated.example.org', 'u1', '/', 'noise', 1, 0)")
    of_found, of_stats = cookies.read_firefox_cookies(old_f_db, ("claude.ai",))
    assert [c.value for c in of_found] == ["old-f"]
    assert of_stats["rows"] == 2
    assert of_stats["matched"] == 1
    assert of_stats["lastUsedUnix"] == 0.0
    assert of_stats["errors"] == 0


def test_without_rowid_table_falls_back_to_unfiltered_single_pass(tmp_path):
    c_db = tmp_path / "without_rowid_cookies"
    con = sqlite3.connect(str(c_db))
    con.execute(
        "create table cookies (host_key text, name text, path text, value text, "
        "encrypted_value blob, is_secure integer, expires_utc integer, last_access_utc integer, "
        "primary key (host_key, name, path)) WITHOUT ROWID"
    )
    con.executemany(
        "insert into cookies values (?, ?, '/', ?, x'', 1, 0, ?)",
        [
            (".claude.ai", "s1", "ok-no-rowid", 13434609475043128),
            ("unrelated.example.org", "u1", "noise", 13434609999043128),
        ],
    )
    con.commit()
    con.close()

    c_found, c_stats = cookies.read_chromium_cookies(
        cookies.CookieStore("Chrome", "chrome", "Default", c_db), MagicMock(), {}, ("claude.ai",)
    )
    assert [c.value for c in c_found] == ["ok-no-rowid"]
    assert c_stats["rows"] == 2
    assert c_stats["matched"] == 1
    assert c_stats["errors"] == 0
    assert c_stats["lastUsedUnix"] == pytest.approx(cookies._chromium_time_unix(13434609999043128))

    f_db = tmp_path / "without_rowid_moz.sqlite"
    con = sqlite3.connect(str(f_db))
    con.execute(
        "create table moz_cookies (host text, name text, path text, value text, "
        "isSecure integer, expiry integer, lastAccessed integer, "
        "primary key (host, name, path)) WITHOUT ROWID"
    )
    con.executemany(
        "insert into moz_cookies values (?, ?, '/', ?, 1, 0, ?)",
        [
            (".claude.ai", "s1", "ff-no-rowid", 1779234546662825),
            ("unrelated.example.org", "u1", "noise", 1779234999662825),
        ],
    )
    con.commit()
    con.close()

    f_found, f_stats = cookies.read_firefox_cookies(f_db, ("claude.ai",))
    assert [c.value for c in f_found] == ["ff-no-rowid"]
    assert f_stats["rows"] == 2
    assert f_stats["matched"] == 1
    assert f_stats["errors"] == 0
    assert f_stats["lastUsedUnix"] == pytest.approx(cookies._unix_time_any_unit(1779234999662825))


def _make_gecko_db(path: Path, host: str, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute(
        "create table moz_cookies (host text, name text, path text, value text, "
        "isSecure integer, expiry integer, lastAccessed integer)"
    )
    con.execute(
        "insert into moz_cookies values (?, 'sessionKey', '/', ?, 1, 0, 0)",
        (host, value),
    )
    con.commit()
    con.close()


@pytest.mark.asyncio
async def test_collect_browser_sessions_gecko_only_auto_skips_both_keyrings(tmp_path, monkeypatch):
    home = tmp_path
    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: home))

    ff_db = home / ".mozilla" / "firefox" / "p1.default-release" / "cookies.sqlite"
    _make_gecko_db(ff_db, ".claude.ai", "firefox-only-session")

    class _FailIfCalled:
        def __init__(self, *args, **kwargs):
            raise AssertionError("Keyring client must not be probed when zero Chromium stores exist")

    monkeypatch.setattr(cookies, "KWalletClient", _FailIfCalled)
    monkeypatch.setattr(cookies, "SecretServiceClient", _FailIfCalled)

    found, diagnostics = await collect_browser_sessions(timeout=5.0, background=True)

    assert len(found) == 1
    assert found[0].browser == "Firefox"
    assert found[0].value == "firefox-only-session"
    assert diagnostics["kwallet"]["status"] == "skipped"
    assert diagnostics["secretService"]["status"] == "skipped"
    assert diagnostics["keyring"]["status"] == "skipped"
    assert "no Chromium stores found" in diagnostics["kwallet"]["message"]
    assert "no Chromium stores found" in diagnostics["secretService"]["message"]
    assert diagnostics["activeKeyring"] == ""
    assert len(diagnostics["availableStores"]) == 1
    assert diagnostics["availableStores"][0]["browser"] == "Firefox"


@pytest.mark.asyncio
async def test_collect_browser_sessions_pinned_gecko_only_distinguishes_skip_message(tmp_path, monkeypatch):
    home = tmp_path
    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: home))

    _make_plaintext_chromium_db(
        home / ".config" / "google-chrome" / "Default" / "Cookies",
        "claude.ai",
        "chrome-session",
    )
    _make_gecko_db(
        home / ".mozilla" / "firefox" / "p1.default-release" / "cookies.sqlite",
        ".claude.ai",
        "firefox-pinned-session",
    )

    class _FailIfCalled:
        def __init__(self, *args, **kwargs):
            raise AssertionError("Keyring client must not be probed when only Gecko stores are pinned")

    monkeypatch.setattr(cookies, "KWalletClient", _FailIfCalled)
    monkeypatch.setattr(cookies, "SecretServiceClient", _FailIfCalled)

    found, diagnostics = await collect_browser_sessions(
        timeout=5.0,
        background=True,
        only_stores={("Firefox", "p1.default-release")},
    )

    assert len(found) == 1
    assert found[0].value == "firefox-pinned-session"
    assert diagnostics["kwallet"]["status"] == "skipped"
    assert diagnostics["secretService"]["status"] == "skipped"
    assert "no Chromium stores pinned" in diagnostics["kwallet"]["message"]
    assert "no Chromium stores pinned" in diagnostics["secretService"]["message"]
    assert {s["browser"] for s in diagnostics["availableStores"]} == {"Chrome", "Firefox"}


@pytest.mark.asyncio
async def test_collect_browser_sessions_runs_gecko_concurrently_with_keyring(tmp_path, monkeypatch):
    import threading

    home = tmp_path
    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: home))

    _make_plaintext_chromium_db(
        home / ".config" / "google-chrome" / "Default" / "Cookies",
        "claude.ai",
        "chrome-concurrent-session",
    )
    _make_gecko_db(
        home / ".mozilla" / "firefox" / "p1.default-release" / "cookies.sqlite",
        ".gemini.google.com",
        "firefox-concurrent-session",
    )

    gecko_started = threading.Event()
    observed_overlap = {"yes": False}
    seen_families: list[set[str] | None] = []
    real_read_firefox = cookies.read_firefox_cookies

    def instrumented_read_firefox(store, domain_filter):
        gecko_started.set()
        return real_read_firefox(store, domain_filter)

    class _SpyKWallet:
        def __init__(self, background: bool = False) -> None:
            self.background = background

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return None

        def safe_storage_passwords(self, families=None):
            seen_families.append(families)
            # Wait briefly for Gecko reader thread to start concurrently while keyring is active.
            observed_overlap["yes"] = gecko_started.wait(timeout=2.0)
            return {"chrome": [], "generic": []}

        def diagnostics(self, passwords=None):
            return {
                "available": True,
                "status": "ok",
                "locked": False,
                "background": self.background,
                "message": "KWallet opened",
                "missingDependency": "",
                "safeStorageKeys": {},
            }

    class _NoopSecretService:
        def __init__(self, background: bool = False) -> None:
            self.background = background

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return None

        def safe_storage_passwords(self):
            return {"generic": []}

        def diagnostics(self, passwords=None):
            return {
                "available": False,
                "status": "unavailable",
                "locked": False,
                "background": self.background,
                "message": "Secret Service unavailable",
                "missingDependency": "",
                "safeStorageKeys": {},
            }

    monkeypatch.setattr(cookies, "read_firefox_cookies", instrumented_read_firefox)
    monkeypatch.setattr(cookies, "KWalletClient", _SpyKWallet)
    monkeypatch.setattr(cookies, "SecretServiceClient", _NoopSecretService)

    found, diagnostics = await collect_browser_sessions(timeout=5.0, background=True)

    assert observed_overlap["yes"] is True
    assert seen_families == [{"chrome"}]
    assert {c.value for c in found} == {"chrome-concurrent-session", "firefox-concurrent-session"}
    assert diagnostics["matchedCookies"] == 2


