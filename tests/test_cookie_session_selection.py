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


def test_preferred_profile_pins_selection_and_never_falls_back():
    from providers.claude import run_claude_api
    from providers.codex import run_openai_cookie_api
    from providers.gemini import run_gemini_web

    cookies = [
        _c("Chrome", "sessionKey", "work-claude", host=".claude.ai", used=NOW - 600, profile="Profile 1"),
        _c("Chrome", "sessionKey", "personal-claude", host=".claude.ai", used=NOW - 10, profile="Default"),
        _c("Firefox", "SID", "ff-google", host=".google.com", used=NOW - 5, profile="abc.default"),
    ]
    # Pinning Chrome:Profile 1 selects it even though Chrome:Default is newer.
    chosen = select_session_cookies(cookies, ("claude.ai",), now=NOW, preferred_profile="Chrome:Profile 1")
    assert [(c.browser, c.profile, c.value) for c in chosen] == [("Chrome", "Profile 1", "work-claude")]
    jar = cookiejar_for_domains(cookies, ("claude.ai",), preferred_profile="Chrome:Profile 1")
    assert [c.value for c in jar] == ["work-claude"]

    # Pinning a profile without cookies returns missing-cookies instead of falling back.
    assert has_session_cookies(cookies, ("claude.ai",), preferred_profile="Firefox:abc.default") is False
    assert asyncio.run(run_claude_api(cookies, 1.0, preferred_profile="Firefox:abc.default"))["status"] == "missing-cookies"
    assert asyncio.run(run_openai_cookie_api(cookies, 1.0, preferred_profile="Firefox:abc.default"))["status"] == "missing-cookies"
    assert run_gemini_web(cookies, 1.0, preferred_profile="Chrome:Profile 1")["status"] == "missing-cookies"

    # Malformed preferred_profile never silently falls back to Auto.
    assert select_session_cookies(cookies, ("claude.ai",), now=NOW, preferred_profile="Chrome") == []


def test_primary_domains_prevent_broad_google_browsing_from_hijacking_gemini_or_google_one():
    from providers.gemini import GEMINI_DOMAINS, GEMINI_PRIMARY_DOMAINS, GOOGLE_ONE_DOMAINS, GOOGLE_ONE_PRIMARY_DOMAINS

    # Profile A used gemini.google.com 10m ago; Profile B visited Gmail/YouTube (.google.com) 5s ago.
    profile_a = [
        _c("Chrome", "NID", "A-gemini", host=".gemini.google.com", used=NOW - 600, profile="Profile 1"),
        _c("Chrome", "SID", "A-sid", host=".google.com", used=NOW - 600, profile="Profile 1"),
    ]
    profile_b = [
        _c("Chrome", "SID", "B-sid", host=".google.com", used=NOW - 5, profile="Default"),
        _c("Chrome", "HSID", "B-hsid", host=".google.com", used=NOW - 5, profile="Default"),
    ]
    chosen = select_session_cookies(
        profile_a + profile_b,
        GEMINI_DOMAINS,
        now=NOW,
        primary_domains=GEMINI_PRIMARY_DOMAINS,
    )
    # Profile A wins AND returns all its matching cookies (both gemini.google.com and google.com).
    assert {(c.profile, c.value) for c in chosen} == {("Profile 1", "A-gemini"), ("Profile 1", "A-sid")}

    # Even if Profile B also had an older gemini.google.com cookie, Profile A's newer primary cookie wins.
    profile_b_older_gemini = profile_b + [
        _c("Chrome", "NID", "B-old-gemini", host=".gemini.google.com", used=NOW - 3600, profile="Default"),
    ]
    chosen2 = select_session_cookies(
        profile_a + profile_b_older_gemini,
        GEMINI_DOMAINS,
        now=NOW,
        primary_domains=GEMINI_PRIMARY_DOMAINS,
    )
    assert {c.profile for c in chosen2} == {"Profile 1"}

    # Google One ranks by one.google.com before broad google.com.
    g1_a = [
        _c("Chrome", "OTZ", "A-one", host=".one.google.com", used=NOW - 300, profile="Profile 1"),
        _c("Chrome", "SID", "A-sid", host=".google.com", used=NOW - 300, profile="Profile 1"),
    ]
    chosen_g1 = select_session_cookies(
        g1_a + profile_b,
        GOOGLE_ONE_DOMAINS,
        now=NOW,
        primary_domains=GOOGLE_ONE_PRIMARY_DOMAINS,
    )
    assert {(c.profile, c.value) for c in chosen_g1} == {("Profile 1", "A-one"), ("Profile 1", "A-sid")}

    # When NO profile has a primary-domain cookie, ranking falls back to the full domain set.
    only_google = [
        _c("Chrome", "SID", "A-sid", host=".google.com", used=NOW - 600, profile="Profile 1"),
        _c("Chrome", "SID", "B-sid", host=".google.com", used=NOW - 5, profile="Default"),
    ]
    fallback = select_session_cookies(
        only_google,
        GEMINI_DOMAINS,
        now=NOW,
        primary_domains=GEMINI_PRIMARY_DOMAINS,
    )
    assert [(c.profile, c.value) for c in fallback] == [("Default", "B-sid")]


def test_collect_browser_sessions_publishes_available_profiles_and_skips_unpinned_stores(tmp_path, monkeypatch):
    import cookies as cookies_mod

    store_work = CookieStore("Chrome", "chrome", "Work", tmp_path / "work-cookies")
    store_personal = CookieStore("Chrome", "chrome", "Personal", tmp_path / "personal-cookies")
    ff_dir = tmp_path / "abc.default"
    ff_dir.mkdir()
    ff_path = ff_dir / "cookies.sqlite"

    read_chromium_calls: list[tuple[str, str]] = []
    read_firefox_calls: list[str] = []
    kwallet_calls = 0

    def fake_kwallet(background):
        nonlocal kwallet_calls
        kwallet_calls += 1
        return {}, {"available": True, "status": "ok"}

    def fake_read_chromium(store, crypto_evp, passwords, domain_filter):
        read_chromium_calls.append((store.browser, store.profile))
        return [_c(store.browser, "sessionKey", store.profile, profile=store.profile, used=NOW - 10)], {
            "browser": store.browser,
            "profile": store.profile,
            "rows": 1,
            "decrypted": 1,
            "matched": 1,
            "errors": 0,
        }

    def fake_read_firefox(path, domain_filter):
        read_firefox_calls.append(path.parent.name)
        return [_c("Firefox", "sessionKey", "ff", profile=path.parent.name, used=NOW - 10)], {
            "browser": "Firefox",
            "profile": path.parent.name,
            "rows": 1,
            "decrypted": 1,
            "matched": 1,
            "errors": 0,
        }

    monkeypatch.setattr(cookies_mod, "discover_cookie_stores", lambda home: [store_work, store_personal])
    monkeypatch.setattr(cookies_mod, "discover_firefox_cookie_stores", lambda home: [ff_path])
    monkeypatch.setattr(cookies_mod, "_open_kwallet_and_collect_passwords", fake_kwallet)
    monkeypatch.setattr(cookies_mod, "read_chromium_cookies", fake_read_chromium)
    monkeypatch.setattr(cookies_mod, "read_firefox_cookies", fake_read_firefox)

    # Pinning Chrome:Work skips Chrome:Personal and Firefox, while listing all 3 in availableProfiles.
    found, diag = asyncio.run(cookies_mod.collect_browser_sessions(5.0, background=True, preferred_profile="Chrome:Work"))
    assert read_chromium_calls == [("Chrome", "Work")]
    assert read_firefox_calls == []
    assert kwallet_calls == 1
    assert [(c.browser, c.profile) for c in found] == [("Chrome", "Work")]
    assert diag["selectedProfile"] == "Chrome:Work"
    assert [p["id"] for p in diag["availableProfiles"]] == [
        "Chrome:Work",
        "Chrome:Personal",
        "Firefox:abc.default",
    ]

    # Pinning Firefox skips all Chromium stores AND KWallet.
    read_chromium_calls.clear()
    read_firefox_calls.clear()
    kwallet_calls = 0
    found_ff, diag_ff = asyncio.run(
        cookies_mod.collect_browser_sessions(5.0, background=True, preferred_profile="Firefox:abc.default")
    )
    assert read_chromium_calls == []
    assert read_firefox_calls == ["abc.default"]
    assert kwallet_calls == 0
    assert [(c.browser, c.profile) for c in found_ff] == [("Firefox", "abc.default")]
    assert diag_ff["selectedProfile"] == "Firefox:abc.default"
    assert len(diag_ff["availableProfiles"]) == 3

