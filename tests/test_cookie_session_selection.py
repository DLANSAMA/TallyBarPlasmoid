"""Cookie jars are built from ONE unexpired browser profile — the most recently used.

Before: every profile was merged into one jar, the LAST store read (Firefox) won each
(domain, path, name) collision, and expiry was ignored. On the dev machine a Firefox
profile last used four months before the live Chrome one shadowed Chrome's cookies, and
some of the Firefox cookies it sent had already expired.
"""
import asyncio
import sqlite3
import time
from unittest.mock import MagicMock

from cookies import (BrowserCookie, _chromium_time_unix, _unix_time_any_unit, cookiejar_for_domains,
                     has_session_cookies, read_chromium_cookies, read_firefox_cookies,
                     select_session_cookies, CookieStore)

NOW = time.time()


def _c(browser, name, value, *, host=".claude.ai", expires=None, used=None, profile="Default"):
    return BrowserCookie(browser, profile, host, name, "/", value, True,
                         expires_unix=expires, last_used_unix=used)


def test_time_normalization_matches_real_store_formats():
    # Real Chromium/Firefox epochs.
    assert abs(_chromium_time_unix(13434609475043128) - 1790135875.04) < 1  # us since 1601
    assert _chromium_time_unix(0) is None                                   # session cookie
    assert abs(_unix_time_any_unit(1779234857318) - 1779234857.318) < 1e-3  # Firefox expiry: ms
    assert abs(_unix_time_any_unit(1779234546662825) - 1779234546.66) < 1e-2  # lastAccessed: us
    assert _unix_time_any_unit(1779234857) == 1779234857.0                    # legacy seconds
    assert _unix_time_any_unit(0) is None and _unix_time_any_unit(None) is None


def test_expired_cookies_are_dropped():
    cookies = [_c("Chrome", "sessionKey", "EXPIRED", expires=NOW - 1),
               _c("Chrome", "lastActiveOrg", "ok", expires=NOW + 3600)]
    assert [c.value for c in select_session_cookies(cookies, ("claude.ai",), now=NOW)] == ["ok"]


def test_most_recently_used_profile_wins_regardless_of_read_order():
    live = _c("Chrome", "sessionKey", "LIVE", expires=NOW + 365 * 86400, used=NOW - 60)
    stale = _c("Firefox", "sessionKey", "STALE", expires=NOW + 365 * 86400, used=NOW - 120 * 86400,
               profile="old.default")
    for order in ([live, stale], [stale, live]):
        jar = cookiejar_for_domains(order, ("claude.ai",))
        assert [c.value for c in jar] == ["LIVE"]


def test_profiles_are_never_mixed():
    """Two Google accounts: never splice SID from one profile with HSID from another."""
    a = [_c("Chrome", "SID", "A-sid", host=".google.com", used=NOW - 10),
         _c("Chrome", "HSID", "A-hsid", host=".google.com", used=NOW - 10)]
    b = [_c("Firefox", "SID", "B-sid", host=".google.com", used=NOW - 9_000_000, profile="p"),
         _c("Firefox", "APISID", "B-apisid", host=".google.com", used=NOW - 9_000_000, profile="p")]
    chosen = select_session_cookies(a + b, ("google.com",), now=NOW)
    assert {c.value for c in chosen} == {"A-sid", "A-hsid"}


def test_stores_without_access_times_fall_back_to_cookie_count_then_order():
    few = [_c("Brave", "sessionKey", "brave")]
    many = [_c("Chromium", "sessionKey", "chromium"), _c("Chromium", "lastActiveOrg", "x")]
    assert {c.browser for c in select_session_cookies(few + many, ("claude.ai",), now=NOW)} == {"Chromium"}
    tie = [_c("Brave", "sessionKey", "first"), _c("Edge", "sessionKey", "second")]
    assert [c.value for c in select_session_cookies(tie, ("claude.ai",), now=NOW)] == ["first"]


def test_all_expired_means_missing_cookies_not_an_unauthenticated_request():
    from providers.claude import run_claude_api
    expired = [_c("Chrome", "sessionKey", "old", expires=time.time() - 60)]
    assert has_session_cookies(expired, ("claude.ai",)) is False
    result = asyncio.run(run_claude_api(expired, 1.0))
    assert result["status"] == "missing-cookies"


def test_readers_populate_normalized_times(tmp_path):
    chrome_db = tmp_path / "Cookies"
    con = sqlite3.connect(str(chrome_db))
    con.execute("create table cookies (host_key text, name text, path text, value text, encrypted_value blob, "
                "is_secure integer, expires_utc integer, last_access_utc integer)")
    con.execute("insert into cookies values ('.claude.ai','sessionKey','/','v', x'', 1, "
                "13469166523089900, 13434609475043128)")
    con.commit()
    con.close()
    [c], _ = read_chromium_cookies(CookieStore("Chrome", "chrome", "Default", chrome_db), MagicMock(), {}, ())
    assert abs(c.last_used_unix - 1790135875.04) < 1 and c.expires_unix > c.last_used_unix

    ff_db = tmp_path / "cookies.sqlite"
    con = sqlite3.connect(str(ff_db))
    con.execute("create table moz_cookies (host text, name text, path text, value text, isSecure integer, "
                "expiry integer, lastAccessed integer)")
    con.execute("insert into moz_cookies values ('.claude.ai','sessionKey','/','v',1,1813793236218,1779234546662825)")
    con.commit()
    con.close()
    [f], _ = read_firefox_cookies(ff_db, ())
    assert abs(f.expires_unix - 1813793236.218) < 1e-3       # ms expiry normalized
    assert abs(f.last_used_unix - 1779234546.66) < 1e-2

    # Older Firefox schema without lastAccessed still reads (alias fallback).
    old_db = tmp_path / "old.sqlite"
    con = sqlite3.connect(str(old_db))
    con.execute("create table moz_cookies (host text, name text, path text, value text, isSecure integer, expiry integer)")
    con.execute("insert into moz_cookies values ('.claude.ai','sessionKey','/','v',1,1813793236)")
    con.commit()
    con.close()
    [o], _ = read_firefox_cookies(old_db, ())
    assert o.last_used_unix is None and o.expires_unix == 1813793236.0


def test_discover_expanded_chromium_and_gecko_browsers_with_display_names(tmp_path):
    import json
    from cookies import discover_cookie_stores, discover_gecko_cookie_stores

    home = tmp_path

    # Flatpak Chromium with Local State display name
    fp_chromium_dir = home / ".var/app/org.chromium.Chromium/config/chromium"
    (fp_chromium_dir / "Profile 1/Network").mkdir(parents=True)
    (fp_chromium_dir / "Profile 1/Network/Cookies").write_bytes(b"stub")
    (fp_chromium_dir / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Profile 1": {"name": "Work"}}}}),
        encoding="utf-8",
    )

    # Snap Chromium
    snap_chromium = home / "snap/chromium/common/chromium/Default"
    snap_chromium.mkdir(parents=True)
    (snap_chromium / "Cookies").write_bytes(b"stub")

    # Vivaldi native & Flatpak
    viv_native = home / ".config/vivaldi/Default/Network"
    viv_native.mkdir(parents=True)
    (viv_native / "Cookies").write_bytes(b"stub")
    viv_fp = home / ".var/app/com.vivaldi.Vivaldi/config/vivaldi/Profile 2"
    viv_fp.mkdir(parents=True)
    (viv_fp / "Cookies").write_bytes(b"stub")

    chromium = discover_cookie_stores(home)
    found_c = {(s.browser, s.family, s.profile, s.display_name) for s in chromium}
    assert ("Chromium (Flatpak)", "chromium", "Profile 1", "Work") in found_c
    assert ("Chromium (Snap)", "chromium", "Default", None) in found_c
    assert ("Vivaldi", "vivaldi", "Default", None) in found_c
    assert ("Vivaldi", "vivaldi", "Profile 2", None) in found_c

    # Zen native & Flatpak with profiles.ini display name
    zen_base = home / ".zen"
    (zen_base / "xyz.Default (release)").mkdir(parents=True)
    (zen_base / "xyz.Default (release)/cookies.sqlite").write_bytes(b"stub")
    (zen_base / "profiles.ini").write_text(
        "[Profile0]\nName=Default\nIsRelative=1\nPath=xyz.Default (release)\n",
        encoding="utf-8",
    )
    zen_fp = home / ".var/app/app.zen_browser.zen/.zen/abc.work"
    zen_fp.mkdir(parents=True)
    (zen_fp / "cookies.sqlite").write_bytes(b"stub")

    # LibreWolf native & Flatpak
    lw_native = home / ".librewolf/lw1.default"
    lw_native.mkdir(parents=True)
    (lw_native / "cookies.sqlite").write_bytes(b"stub")
    lw_fp = home / ".var/app/io.gitlab.librewolf-community/.librewolf/lw2.default"
    lw_fp.mkdir(parents=True)
    (lw_fp / "cookies.sqlite").write_bytes(b"stub")

    gecko = discover_gecko_cookie_stores(home)
    found_g = {(s.browser, s.family, s.profile, s.display_name) for s in gecko}
    assert ("Zen", "gecko", "xyz.Default (release)", "Default") in found_g
    assert ("Zen", "gecko", "abc.work", None) in found_g
    assert ("LibreWolf", "gecko", "lw1.default", None) in found_g
    assert ("LibreWolf", "gecko", "lw2.default", None) in found_g

    # Reading a Zen CookieStore emits browser="Zen", not hardcoded "Firefox".
    zen_store = next(s for s in gecko if s.browser == "Zen" and s.profile == "xyz.Default (release)")
    zen_store.path.unlink()
    con = sqlite3.connect(str(zen_store.path))
    con.execute("create table moz_cookies (host text, name text, path text, value text, isSecure integer, expiry integer, lastAccessed integer)")
    con.execute("insert into moz_cookies values ('.claude.ai','sessionKey','/','zen-tok',1,1999999999000,1779234546662825)")
    con.commit()
    con.close()
    zen_cookies, zen_stats = read_firefox_cookies(zen_store, ("claude.ai",))
    assert len(zen_cookies) == 1
    assert zen_cookies[0].browser == "Zen"
    assert zen_cookies[0].profile == "xyz.Default (release)"
    assert zen_stats["browser"] == "Zen"
    assert zen_stats["displayName"] == "Default"
    assert zen_stats["lastUsedUnix"] > 0


def test_local_state_and_profiles_ini_refuse_symlinks(tmp_path):
    import json
    from cookies import _chromium_profile_display_names, _gecko_profile_display_names

    target_json = tmp_path / "real_local_state.json"
    target_json.write_text(json.dumps({"profile": {"info_cache": {"Default": {"name": "Secret"}}}}), encoding="utf-8")
    chrome_dir = tmp_path / "chrome"
    chrome_dir.mkdir()
    (chrome_dir / "Local State").symlink_to(target_json)
    assert _chromium_profile_display_names(chrome_dir) == {}

    target_ini = tmp_path / "real_profiles.ini"
    target_ini.write_text("[Profile0]\nName=Secret\nIsRelative=1\nPath=abc.default\n", encoding="utf-8")
    gecko_dir = tmp_path / "gecko"
    gecko_dir.mkdir()
    (gecko_dir / "profiles.ini").symlink_to(target_ini)
    assert _gecko_profile_display_names(gecko_dir) == {}


def test_kwallet_maps_vivaldi_keys_explicitly():
    from crypto import KWalletClient

    client = object.__new__(KWalletClient)
    client.handle = -1
    client.folders = lambda: ["Vivaldi Keys", "Chrome Keys"]
    client.entries = lambda folder: ["Vivaldi Safe Storage"] if folder == "Vivaldi Keys" else ["Chrome Safe Storage"]
    client.read_password = lambda folder, entry: f"pw-{folder}"

    passwords = client.safe_storage_passwords()
    assert passwords["vivaldi"] == [b"pw-Vivaldi Keys"]
    assert passwords["chrome"] == [b"pw-Chrome Keys"]
    assert b"pw-Vivaldi Keys" in passwords["generic"]


def test_pinned_store_strict_filtering_and_zero_silent_fallback():
    from providers.claude import run_claude_api
    from providers.codex import run_openai_cookie_api
    from providers.gemini import run_gemini_web, run_google_one_credits

    work = _c("Chrome", "sessionKey", "WORK", host=".claude.ai", expires=NOW + 3600, used=NOW - 120, profile="Profile 1")
    personal = _c("Chrome", "sessionKey", "PERSONAL", host=".claude.ai", expires=NOW + 3600, used=NOW - 5, profile="Default")
    expired_work = _c("Chrome", "sessionKey", "OLD", host=".claude.ai", expires=NOW - 10, used=NOW - 1, profile="Profile 1")

    # Even though Personal was used more recently, pinning Profile 1 picks ONLY Profile 1.
    chosen = select_session_cookies([work, personal], ("claude.ai",), now=NOW, pinned_store=("Chrome", "Profile 1"))
    assert [c.value for c in chosen] == ["WORK"]

    # When pinned profile has no unexpired cookies (signed out / expired), ZERO fallback to Personal.
    assert select_session_cookies([expired_work, personal], ("claude.ai",), now=NOW, pinned_store=("Chrome", "Profile 1")) == []
    assert has_session_cookies([expired_work, personal], ("claude.ai",), pinned_store=("Chrome", "Profile 1")) is False
    assert list(cookiejar_for_domains([expired_work, personal], ("claude.ai",), pinned_store=("Chrome", "Profile 1"))) == []

    # Provider callers return missing-cookies when pinned profile is signed out.
    assert asyncio.run(run_claude_api([personal], 1.0, pinned_store=("Chrome", "Profile 1")))["status"] == "missing-cookies"
    gem_personal = _c("Chrome", "SID", "G-PERS", host=".google.com", expires=NOW + 3600, used=NOW - 5, profile="Default")
    assert run_gemini_web([gem_personal], 1.0, pinned_store=("Zen", "abc.default"))["status"] == "missing-cookies"
    assert run_google_one_credits([gem_personal], 1.0, pinned_store=("Zen", "abc.default"))["status"] == "missing-cookies"
    codex_personal = _c("Chrome", "sid", "C-PERS", host=".chatgpt.com", expires=NOW + 3600, used=NOW - 5, profile="Default")
    assert asyncio.run(run_openai_cookie_api([codex_personal], 1.0, pinned_store=("Vivaldi", "Default")))["status"] == "missing-cookies"


def test_collect_browser_sessions_skips_unpinned_stores_but_lists_available(tmp_path, monkeypatch):
    import cookies

    monkeypatch.setattr(cookies.Path, "home", classmethod(lambda cls: tmp_path))

    def _make_chrome(profile: str, host: str, val: str):
        p = tmp_path / ".config/google-chrome" / profile / "Cookies"
        p.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(p))
        con.execute("create table cookies (host_key text, name text, path text, value text, encrypted_value blob, is_secure integer, expires_utc integer)")
        con.execute("insert into cookies values (?, 'sid', '/', ?, x'', 1, 0)", (host, val))
        con.commit()
        con.close()

    _make_chrome("Profile 1", ".claude.ai", "work-val")
    _make_chrome("Default", ".claude.ai", "personal-val")

    zen_db = tmp_path / ".zen/zen1.default/cookies.sqlite"
    zen_db.parent.mkdir(parents=True)
    con = sqlite3.connect(str(zen_db))
    con.execute("create table moz_cookies (host text, name text, path text, value text, isSecure integer, expiry integer)")
    con.execute("insert into moz_cookies values ('.gemini.google.com', 'SID', '/', 'zen-val', 1, 1999999999000)")
    con.commit()
    con.close()

    class _NoopKWallet:
        def __init__(self, background=False):
            self.background = background
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def safe_storage_passwords(self):
            return {}
        def diagnostics(self, passwords=None):
            return {"available": True, "status": "ok"}

    monkeypatch.setattr(cookies, "KWalletClient", _NoopKWallet)

    found, diag = asyncio.run(
        cookies.collect_browser_sessions(timeout=5.0, background=True, only_stores={("Zen", "zen1.default")})
    )
    # Only the pinned Zen store was scanned; both Chrome profiles were skipped.
    assert [c.value for c in found] == ["zen-val"]
    assert [(s["browser"], s["profile"]) for s in diag["stores"]] == [("Zen", "zen1.default")]
    assert diag["kwallet"]["status"] == "skipped"
    # Yet ALL discovered stores are listed in availableStores so Settings can switch to them.
    avail = {(s["browser"], s["profile"]) for s in diag["availableStores"]}
    assert avail == {("Chrome", "Profile 1"), ("Chrome", "Default"), ("Zen", "zen1.default")}

