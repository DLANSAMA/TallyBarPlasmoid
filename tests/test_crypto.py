from pathlib import Path
import sys
from unittest.mock import patch, MagicMock
import ctypes

import pytest

# Adjust sys.path to find backend modules
sys.path.insert(0, str(Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"))

from crypto import OpenSslEvp, KWalletClient, CryptoError

def test_openssl_evp_aes_128_cbc_mock():
    with patch("ctypes.CDLL") as mock_cdll_class:
        mock_lib = MagicMock()
        mock_cdll_class.return_value = mock_lib
        
        mock_lib.EVP_CIPHER_CTX_new.return_value = 9999
        mock_lib.EVP_DecryptInit_ex.return_value = 1
        
        def mock_decrypt_update(ctx, out, out_len, in_buf, in_len):
            ctypes.memmove(out, in_buf, in_len)
            out_len._obj.value = in_len
            return 1
        mock_lib.EVP_DecryptUpdate.side_effect = mock_decrypt_update
        
        def mock_decrypt_final(ctx, out, out_len):
            out_len._obj.value = 0
            return 1
        mock_lib.EVP_DecryptFinal_ex.side_effect = mock_decrypt_final
        
        mock_lib.EVP_aes_128_cbc.return_value = 1111

        evp = OpenSslEvp()
        
        key = b"0" * 16
        iv = b"0" * 16
        ciphertext = b"hello world"
        
        decrypted = evp.decrypt_aes_128_cbc(key, iv, ciphertext)
        assert decrypted.startswith(b"hello world")
        mock_lib.EVP_aes_128_cbc.assert_called_once()

def test_openssl_evp_aes_256_gcm_mock():
    with patch("ctypes.CDLL") as mock_cdll_class:
        mock_lib = MagicMock()
        mock_cdll_class.return_value = mock_lib
        
        mock_lib.EVP_CIPHER_CTX_new.return_value = 9999
        mock_lib.EVP_DecryptInit_ex.return_value = 1
        mock_lib.EVP_CIPHER_CTX_ctrl.return_value = 1
        
        def mock_decrypt_update(ctx, out, out_len, in_buf, in_len):
            ctypes.memmove(out, in_buf, in_len)
            out_len._obj.value = in_len
            return 1
        mock_lib.EVP_DecryptUpdate.side_effect = mock_decrypt_update
        
        def mock_decrypt_final(ctx, out, out_len):
            out_len._obj.value = 0
            return 1
        mock_lib.EVP_DecryptFinal_ex.side_effect = mock_decrypt_final
        
        mock_lib.EVP_aes_256_gcm.return_value = 2222

        evp = OpenSslEvp()
        
        key = b"0" * 32
        nonce = b"0" * 12
        ciphertext = b"hello world"
        tag = b"0" * 16
        
        decrypted = evp.decrypt_aes_256_gcm(key, nonce, ciphertext, tag)
        assert decrypted.startswith(b"hello world")
        mock_lib.EVP_aes_256_gcm.assert_called_once()

def test_kwallet_client_not_available():
    with patch.dict("sys.modules", {"gi": None}):
        client = KWalletClient()
        assert client.available is False
        assert client.status == "unavailable"
        assert client.diagnostics()["missingDependency"] == "PyGObject"

def test_kwallet_client_mock_dbus():
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()
    
    mock_gio.bus_get_sync.return_value = mock_bus
    
    call_sync_returns = [
        (True,),                         # isEnabled
        ("kdewallet",),                  # localWallet
        (True,),                         # isOpen
        (42,),                           # open (returns handle)
        (["Chrome Keys", "Brave Keys"],), # folders
        ([],),                           # entries for Brave Keys
        (["Chrome Safe Storage"],),      # entries for Chrome Keys
        ("mysecretpassword",)            # readPassword for Chrome Safe Storage
    ]
    
    mock_bus.call_sync.return_value = MagicMock(unpack=lambda: call_sync_returns.pop(0) if call_sync_returns else (None,))
    
    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        client = KWalletClient()
        assert client.available is True
        assert client.handle == 42
        assert client.wallet == "kdewallet"
        assert client.status == "ok"
        assert client.locked is False
        
        folders = client.folders()
        assert folders == ["Brave Keys", "Chrome Keys"]
        
        call_sync_returns.clear()
        call_sync_returns.extend([
            (["Chrome Keys", "Brave Keys"],), # folders()
            ([],),                           # entries("Brave Keys")
            (["Chrome Safe Storage"],),      # entries("Chrome Keys")
            ("mysecretpassword",)            # readPassword()
        ])
        
        passwords = client.safe_storage_passwords()
        assert b"mysecretpassword" in passwords["chrome"]
        assert b"mysecretpassword" in passwords["generic"]


# Background refresh must never trigger a GUI wallet-unlock prompt: a
# locked wallet (isOpen -> False) reports wallet-locked and skips open() entirely.
def test_kwallet_background_locked_skips_open():
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()

    mock_gio.bus_get_sync.return_value = mock_bus

    call_sync_returns = [
        (True,),          # isEnabled
        ("kdewallet",),   # localWallet
        (False,),         # isOpen -> wallet is locked
        # No further calls expected: open() must NOT be invoked in background.
    ]

    mock_bus.call_sync.return_value = MagicMock(
        unpack=lambda: call_sync_returns.pop(0) if call_sync_returns else (None,)
    )

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        client = KWalletClient(background=True)
        assert client.status == "wallet-locked"
        assert client.locked is True
        assert client.available is False  # handle never set, so open() never succeeded
        # Exactly three D-Bus calls: isEnabled, localWallet, isOpen — no open().
        assert mock_bus.call_sync.call_count == 3
        called_methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
        assert "open" not in called_methods
        assert called_methods == ["isEnabled", "localWallet", "isOpen"]


# A FOREGROUND run (background=False, the "Unlock KWallet" path) must NOT
# short-circuit on a locked wallet — it proceeds to open(), which is exactly what pops
# the native KWallet unlock dialog. (The widget always passes --background; this path is
# reached only via main.qml's deliberate foreground refresh.)
def test_kwallet_foreground_locked_attempts_open():
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()

    mock_gio.bus_get_sync.return_value = mock_bus

    call_sync_returns = [
        (True,),          # isEnabled
        ("kdewallet",),   # localWallet
        (False,),         # isOpen -> locked, but foreground does NOT skip
        (7,),             # open -> handle 7 (user unlocked the dialog)
    ]

    mock_bus.call_sync.return_value = MagicMock(
        unpack=lambda: call_sync_returns.pop(0) if call_sync_returns else (None,)
    )

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        client = KWalletClient(background=False)
        assert client.status == "ok"
        assert client.available is True       # open() succeeded -> handle set
        called_methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
        assert called_methods == ["isEnabled", "localWallet", "isOpen", "open"]


# If isOpen RAISES during a background refresh, we cannot know the lock
# state, so report wallet-state-unknown and likewise skip open() (no GUI prompt).
def test_kwallet_background_isopen_raises_state_unknown():
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()

    mock_gio.bus_get_sync.return_value = mock_bus

    # isEnabled, localWallet succeed; isOpen (3rd call) raises.
    call_results = [(True,), ("kdewallet",)]

    def call_sync(*args, **kwargs):
        method = args[3]
        if method == "isOpen":
            raise RuntimeError("D-Bus isOpen blew up")
        return MagicMock(unpack=lambda: call_results.pop(0) if call_results else (None,))

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        client = KWalletClient(background=True)
        assert client.status == "wallet-state-unknown"
        assert client.locked is True
        assert client.available is False
        # open() must not be attempted after isOpen failed in background.
        called_methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
        assert "open" not in called_methods
        assert called_methods == ["isEnabled", "localWallet", "isOpen"]


# Length validation happens BEFORE libcrypto so a short key/IV/nonce/tag
# can't make OpenSSL over-read adjacent heap — each bad length raises CryptoError.
def test_crypto_length_validation_rejects_bad_sizes():
    evp = OpenSslEvp()
    if not evp.available:
        pytest.skip("libcrypto unavailable")

    # AES-128-CBC: 15-byte key is rejected (needs exactly 16).
    with pytest.raises(CryptoError):
        evp.decrypt_aes_128_cbc(b"k" * 15, b"i" * 16, b"x" * 16)

    # AES-128-CBC: valid 16-byte key but 15-byte IV is rejected (needs exactly 16).
    with pytest.raises(CryptoError):
        evp.decrypt_aes_128_cbc(b"k" * 16, b"i" * 15, b"x" * 16)

    # AES-256-GCM: 31-byte key is rejected (needs exactly 32).
    with pytest.raises(CryptoError):
        evp.decrypt_aes_256_gcm(b"k" * 31, b"n" * 12, b"x" * 32, b"t" * 16)

    # AES-256-GCM: valid key+nonce+ct but 15-byte tag is rejected (needs exactly 16).
    with pytest.raises(CryptoError):
        evp.decrypt_aes_256_gcm(b"k" * 32, b"n" * 12, b"x" * 32, b"t" * 15)


def test_kwallet_electron_folder_maps_to_electron_bucket():
    # The Antigravity Gemini browser profile is an Electron app; its cookie key lives in
    # the "Electron Keys" folder. safe_storage_passwords must route it to a dedicated
    # 'electron' bucket (not silently into the generic catch-all), and still mirror to generic.
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus
    call_sync_returns = [
        (True,), ("kdewallet",), (True,), (42,),        # isEnabled/localWallet/isOpen/open
        (["Electron Keys"],),                            # folders()
        (["Electron Safe Storage"],),                    # entries("Electron Keys")
        ("electron-key",),                               # readPassword()
    ]
    mock_bus.call_sync.return_value = MagicMock(
        unpack=lambda: call_sync_returns.pop(0) if call_sync_returns else (None,))
    with patch.dict("sys.modules", {"gi": MagicMock(),
                                    "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        client = KWalletClient()
        passwords = client.safe_storage_passwords()
    assert b"electron-key" in passwords["electron"]
    assert b"electron-key" in passwords["generic"]


def test_kwallet_opera_folder_maps_to_opera_bucket():
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus
    call_sync_returns = [
        (True,), ("kdewallet",), (True,), (42,),        # isEnabled/localWallet/isOpen/open
        (["Opera Keys"],),                               # folders()
        (["Opera Safe Storage"],),                       # entries("Opera Keys")
        ("opera-key",),                                  # readPassword()
    ]
    mock_bus.call_sync.return_value = MagicMock(
        unpack=lambda: call_sync_returns.pop(0) if call_sync_returns else (None,))
    with patch.dict("sys.modules", {"gi": MagicMock(),
                                    "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        client = KWalletClient()
        passwords = client.safe_storage_passwords()
    assert b"opera-key" in passwords["opera"]
    assert b"opera-key" in passwords["generic"]


# --- KeyringClient: Gio Secret Service + KWallet aggregation + CLI fallback ---

def _make_fake_gio_and_glib(call_handler, signal_subscribe_handler=None):
    mock_gio = MagicMock()
    mock_glib = MagicMock()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    def _variant(sig, val):
        return (sig, val)

    mock_glib.Variant.side_effect = _variant
    mock_glib.VariantType.new.side_effect = lambda t: t
    mock_bus.call_sync.side_effect = call_handler
    if signal_subscribe_handler is not None:
        mock_bus.signal_subscribe.side_effect = signal_subscribe_handler
    else:
        mock_bus.signal_subscribe.return_value = 1
    mock_glib.timeout_add.return_value = 2
    return mock_gio, mock_glib, mock_bus


def test_keyring_client_retrieves_all_safe_storage_buckets_from_secret_service():
    from crypto import KeyringClient

    session_path = "/org/freedesktop/secrets/session/s1"
    item_secrets = {
        "/org/freedesktop/secrets/collection/login/1": (session_path, b"", b"chrome-ss-key", "text/plain"),
        "/org/freedesktop/secrets/collection/login/2": (session_path, b"", b"chromium-ss-key", "text/plain"),
        "/org/freedesktop/secrets/collection/login/3": (session_path, b"", b"brave-ss-key", "text/plain"),
        "/org/freedesktop/secrets/collection/login/4": (session_path, b"", b"antigravity-ss-key", "text/plain"),
        "/org/freedesktop/secrets/collection/login/5": (session_path, b"", b"electron-ss-key", "text/plain"),
    }
    app_items = {
        "chrome": ["/org/freedesktop/secrets/collection/login/1"],
        "chromium": ["/org/freedesktop/secrets/collection/login/2"],
        "brave": ["/org/freedesktop/secrets/collection/login/3"],
        "Antigravity": ["/org/freedesktop/secrets/collection/login/4"],
        "Electron": ["/org/freedesktop/secrets/collection/login/5"],
    }

    def call_sync(bus_name, path, iface, method, args, *_rest):
        if bus_name.startswith("org.kde.kwallet"):
            raise RuntimeError("KWallet disabled")
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", session_path))
        if method == "Get" and args == ("(ss)", ("org.freedesktop.Secret.Collection", "Locked")):
            return MagicMock(unpack=lambda: (False,))
        if method == "SearchItems":
            attrs = args[1][0]
            app = attrs.get("application", "")
            return MagicMock(unpack=lambda: (app_items.get(app, []), []))
        if method == "GetSecrets":
            req_paths = args[1][0]
            return MagicMock(unpack=lambda: ({p: item_secrets[p] for p in req_paths if p in item_secrets},))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise RuntimeError(f"Unexpected call {bus_name}.{iface}.{method}")

    mock_gio, mock_glib, _mock_bus = _make_fake_gio_and_glib(call_sync)
    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KeyringClient(background=True) as client:
            assert client.available is True
            assert client.status == "ok"
            assert client.backend == "secret-service"
            passwords = client.safe_storage_passwords()
            diag = client.diagnostics(passwords)

    assert passwords["chrome"] == [b"chrome-ss-key"]
    assert passwords["chromium"] == [b"chromium-ss-key"]
    assert passwords["brave"] == [b"brave-ss-key"]
    assert passwords["antigravity"] == [b"antigravity-ss-key"]
    assert passwords["electron"] == [b"electron-ss-key"]
    for key in (b"chrome-ss-key", b"chromium-ss-key", b"brave-ss-key", b"antigravity-ss-key", b"electron-ss-key"):
        assert key in passwords["generic"]
    assert diag["available"] is True
    assert diag["backend"] == "secret-service"
    # Secrets never leak into diagnostics
    assert "chrome-ss-key" not in str(diag)


def test_keyring_client_merges_kwallet_and_secret_service_keys():
    from crypto import KeyringClient

    session_path = "/org/freedesktop/secrets/session/s1"

    def call_sync(bus_name, path, iface, method, args, *_rest):
        if bus_name == "org.kde.kwalletd6":
            if method == "isEnabled":
                return MagicMock(unpack=lambda: (True,))
            if method == "localWallet":
                return MagicMock(unpack=lambda: ("kdewallet",))
            if method == "isOpen":
                return MagicMock(unpack=lambda: (True,))
            if method == "open":
                return MagicMock(unpack=lambda: (11,))
            if method == "folderList":
                return MagicMock(unpack=lambda: (["Chrome Keys"],))
            if method == "entryList":
                return MagicMock(unpack=lambda: (["Chrome Safe Storage"],))
            if method == "readPassword":
                return MagicMock(unpack=lambda: ("kwallet-chrome-pw",))
            if method == "close":
                return MagicMock(unpack=lambda: (0,))
        if bus_name == "org.freedesktop.secrets":
            if method == "OpenSession":
                return MagicMock(unpack=lambda: ("", session_path))
            if method == "Get" and args == ("(ss)", ("org.freedesktop.Secret.Collection", "Locked")):
                return MagicMock(unpack=lambda: (False,))
            if method == "SearchItems":
                attrs = args[1][0]
                if attrs.get("application") == "Electron":
                    return MagicMock(unpack=lambda: (["/org/freedesktop/secrets/collection/login/9"], []))
                return MagicMock(unpack=lambda: ([], []))
            if method == "GetSecrets":
                return MagicMock(unpack=lambda: ({
                    "/org/freedesktop/secrets/collection/login/9": (session_path, b"", b"ss-electron-pw", "text/plain"),
                },))
            if method == "Close":
                return MagicMock(unpack=lambda: ())
        raise RuntimeError(f"Unexpected {bus_name}.{method}")

    mock_gio, mock_glib, _ = _make_fake_gio_and_glib(call_sync)
    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KeyringClient(background=True) as client:
            assert client.backend == "kwallet+secret-service"
            passwords = client.safe_storage_passwords()

    assert b"kwallet-chrome-pw" in passwords["chrome"]
    assert b"ss-electron-pw" in passwords["electron"]
    assert b"kwallet-chrome-pw" in passwords["generic"]
    assert b"ss-electron-pw" in passwords["generic"]


def test_secret_service_background_locked_never_calls_unlock_or_prompt():
    from crypto import KeyringClient

    session_path = "/org/freedesktop/secrets/session/s1"
    called_methods: list[str] = []

    def call_sync(bus_name, path, iface, method, args, *_rest):
        if bus_name.startswith("org.kde.kwallet"):
            raise RuntimeError("KWallet disabled")
        called_methods.append(method)
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", session_path))
        if method == "Get" and args == ("(ss)", ("org.freedesktop.Secret.Collection", "Locked")):
            return MagicMock(unpack=lambda: (True,))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Must not call {method} when locked in background")

    mock_gio, mock_glib, _ = _make_fake_gio_and_glib(call_sync)
    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KeyringClient(background=True) as client:
            assert client.status == "wallet-locked"
            assert client.locked is True
            assert client.available is False
            assert client.backend == "secret-service"
            assert client.safe_storage_passwords()["generic"] == []

    assert "Unlock" not in called_methods
    assert "Prompt" not in called_methods


def test_secret_service_background_unknown_lock_state_fails_closed():
    from crypto import KeyringClient

    session_path = "/org/freedesktop/secrets/session/s1"

    def call_sync(bus_name, path, iface, method, args, *_rest):
        if bus_name.startswith("org.kde.kwallet"):
            raise RuntimeError("KWallet disabled")
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", session_path))
        if method == "Get":
            raise RuntimeError("Properties.Get failed")
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Must not call {method} when lock state unknown in background")

    mock_gio, mock_glib, _ = _make_fake_gio_and_glib(call_sync)
    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KeyringClient(background=True) as client:
            assert client.status == "wallet-state-unknown"
            assert client.locked is True
            assert client.available is False
            assert client.backend == "secret-service"


def test_secret_service_foreground_unlock_prompts_and_reads_secret():
    from crypto import KeyringClient

    session_path = "/org/freedesktop/secrets/session/s1"
    prompt_path = "/org/freedesktop/secrets/prompt/p1"
    state = {"unlocked": False, "callback": None}

    def signal_subscribe(_sender, _iface, _signal, _obj_path, _arg0, _flags, cb):
        state["callback"] = cb
        return 99

    def call_sync(bus_name, path, iface, method, args, *_rest):
        if bus_name.startswith("org.kde.kwallet"):
            raise RuntimeError("KWallet disabled")
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", session_path))
        if method == "Get" and args == ("(ss)", ("org.freedesktop.Secret.Collection", "Locked")):
            return MagicMock(unpack=lambda: (not state["unlocked"],))
        if method == "SearchItems":
            attrs = args[1][0]
            if attrs.get("application") == "chrome":
                if state["unlocked"]:
                    return MagicMock(unpack=lambda: (["/org/freedesktop/secrets/collection/login/1"], []))
                return MagicMock(unpack=lambda: ([], ["/org/freedesktop/secrets/collection/login/1"]))
            return MagicMock(unpack=lambda: ([], []))
        if method == "Unlock":
            return MagicMock(unpack=lambda: ([], prompt_path))
        if method == "Prompt":
            state["unlocked"] = True
            cb = state["callback"]
            assert cb is not None
            cb(None, None, prompt_path, iface, "Completed", MagicMock(unpack=lambda: (False, [])))
            return MagicMock(unpack=lambda: ())
        if method == "GetSecrets":
            return MagicMock(unpack=lambda: ({
                "/org/freedesktop/secrets/collection/login/1": (session_path, b"", b"unlocked-chrome-pw", "text/plain"),
            },))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise RuntimeError(f"Unexpected {method}")

    mock_gio, mock_glib, _ = _make_fake_gio_and_glib(call_sync, signal_subscribe_handler=signal_subscribe)
    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KeyringClient(background=False) as client:
            passwords = client.safe_storage_passwords()
            assert client.status == "ok"
            assert client.locked is False

    assert passwords["chrome"] == [b"unlocked-chrome-pw"]


@pytest.mark.parametrize(
    "busctl_rc,busctl_out,busctl_err,expected_status",
    [
        (0, b"b true\n", b"", "wallet-locked"),
        (0, b"unexpected\n", b"", "wallet-state-unknown"),
        (1, b"", b"timed out", "wallet-state-unknown"),
    ],
)
def test_cli_fallback_background_locked_or_unreadable_skips_secret_tool(
    busctl_rc, busctl_out, busctl_err, expected_status
):
    from crypto import KeyringClient

    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        if "busctl" in cmd[0]:
            return MagicMock(returncode=busctl_rc, stdout=busctl_out, stderr=busctl_err)
        raise AssertionError("secret-tool must NOT be called when locked/unknown in background")

    with patch.dict("sys.modules", {"gi": None}), \
         patch("crypto.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), \
         patch("crypto.subprocess.run", side_effect=fake_run):
        with KeyringClient(background=True) as client:
            assert client.status == expected_status
            assert client.locked is True
            assert client.available is False
            assert client.backend == "secret-service-cli"
            assert client.safe_storage_passwords()["generic"] == []

    assert len(calls) == 1
    assert "busctl" in calls[0][0]


def test_cli_fallback_background_missing_busctl_fails_closed_without_secret_tool():
    from crypto import KeyringClient

    with patch.dict("sys.modules", {"gi": None}), \
         patch("crypto.shutil.which", side_effect=lambda name: "/usr/bin/secret-tool" if name == "secret-tool" else None), \
         patch("crypto.subprocess.run", side_effect=AssertionError("secret-tool must not run without busctl")):
        with KeyringClient(background=True) as client:
            assert client.status == "wallet-state-unknown"
            assert client.locked is True
            assert client.available is False


def test_cli_fallback_background_unlocked_reads_secret_tool():
    from crypto import KeyringClient

    def fake_run(cmd, **_kwargs):
        if "busctl" in cmd[0]:
            return MagicMock(returncode=0, stdout=b"b false\n", stderr=b"")
        if "secret-tool" in cmd[0]:
            app = cmd[-1]
            if app == "chrome":
                return MagicMock(returncode=0, stdout=b"cli-chrome-secret\n", stderr=b"")
            if app == "Electron":
                return MagicMock(returncode=0, stdout=b"cli-electron-secret", stderr=b"")
            return MagicMock(returncode=1, stdout=b"", stderr=b"")
        raise AssertionError(f"Unexpected cmd {cmd}")

    with patch.dict("sys.modules", {"gi": None}), \
         patch("crypto.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), \
         patch("crypto.subprocess.run", side_effect=fake_run):
        with KeyringClient(background=True) as client:
            assert client.status == "ok"
            assert client.available is True
            assert client.backend == "secret-service-cli"
            passwords = client.safe_storage_passwords()
            diag = client.diagnostics(passwords)

    assert passwords["chrome"] == [b"cli-chrome-secret"]
    assert passwords["electron"] == [b"cli-electron-secret"]
    assert "cli-chrome-secret" not in str(diag)
    assert "cli-electron-secret" not in str(diag)


def test_cli_fallback_no_tools_reports_missing_dependency():
    from crypto import KeyringClient

    with patch.dict("sys.modules", {"gi": None}), \
         patch("crypto.shutil.which", return_value=None):
        with KeyringClient(background=True) as client:
            assert client.status == "unavailable"
            assert client.available is False
            assert client.missing_dependency == "PyGObject"
            assert client.diagnostics()["missingDependency"] == "PyGObject"


def _make_mock_glib():
    mock_glib = MagicMock()
    mock_glib.Variant.side_effect = lambda sig, val: (sig, val)
    mock_glib.VariantType.new.side_effect = lambda sig: sig
    return mock_glib


def test_secret_service_client_not_available_without_pygobject():
    from crypto import SecretServiceClient

    with patch.dict("sys.modules", {"gi": None}):
        client = SecretServiceClient()
        assert client.available is False
        assert client.status == "unavailable"
        assert client.diagnostics()["missingDependency"] == "PyGObject"


def test_secret_service_reads_unlocked_chrome_libsecret_items_and_buckets_by_family():
    from crypto import SecretServiceClient

    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    item_chrome = "/org/freedesktop/secrets/collection/login/1"
    item_brave = "/org/freedesktop/secrets/collection/login/2"
    item_electron = "/org/freedesktop/secrets/collection/login/3"
    item_antigravity = "/org/freedesktop/secrets/collection/login/4"
    item_chromium = "/org/freedesktop/secrets/collection/login/5"
    item_other = "/org/freedesktop/secrets/collection/login/6"
    session_path = "/org/freedesktop/secrets/session/s1"

    attrs_map = {
        item_chrome: ({"application": "chrome"}, "Chrome Safe Storage", b"chrome-pw"),
        item_brave: ({"application": "brave"}, "Brave Safe Storage", b"brave-pw"),
        item_electron: ({"application": "electron"}, "Electron Safe Storage", list(b"electron-pw")),
        item_antigravity: ({"application": "antigravity"}, "Antigravity Safe Storage", b"anti-pw"),
        item_chromium: ({"application": "chromium"}, "Chromium Safe Storage", b"chromium-pw"),
        item_other: ({}, "Custom Safe Storage", b"generic-pw"),
    }

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        assert service == "org.freedesktop.secrets"
        if method == "OpenSession":
            assert args == ("(sv)", ("plain", ("s", "")))
            return MagicMock(unpack=lambda: ("", session_path))
        if method == "Get" and iface == "org.freedesktop.DBus.Properties":
            prop_iface, prop_name = args[1]
            if prop_iface == "org.freedesktop.Secret.Collection" and prop_name == "Locked":
                return MagicMock(unpack=lambda: (False,))
            if prop_iface == "org.freedesktop.Secret.Item" and prop_name == "Locked":
                return MagicMock(unpack=lambda: (False,))
            if prop_iface == "org.freedesktop.Secret.Item" and prop_name == "Attributes":
                return MagicMock(unpack=lambda p=path: (attrs_map[p][0],))
            if prop_iface == "org.freedesktop.Secret.Item" and prop_name == "Label":
                return MagicMock(unpack=lambda p=path: (attrs_map[p][1],))
        if method == "SearchItems":
            assert args == ("(a{ss})", ({"xdg:schema": "chrome_libsecret_os_crypt_password_v2"},))
            return MagicMock(unpack=lambda: (list(attrs_map.keys()), []))
        if method == "GetSecret":
            return MagicMock(unpack=lambda p=path: ((session_path, b"", attrs_map[p][2], "text/plain"),))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Unexpected D-Bus call: {path} {iface}.{method} {args}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with SecretServiceClient(background=True) as client:
            assert client.available is True
            assert client.status == "ok"
            passwords = client.safe_storage_passwords()
            diag = client.diagnostics(passwords)

    assert passwords["chrome"] == [b"chrome-pw"]
    assert passwords["brave"] == [b"brave-pw"]
    assert passwords["electron"] == [b"electron-pw"]
    assert passwords["antigravity"] == [b"anti-pw"]
    assert passwords["chromium"] == [b"chromium-pw"]
    assert set(passwords["generic"]) == {
        b"chrome-pw", b"brave-pw", b"electron-pw", b"anti-pw", b"chromium-pw", b"generic-pw"
    }
    assert diag["available"] is True
    assert diag["safeStorageKeys"]["chrome"] == 1
    # Passwords must never appear in diagnostics.
    assert "chrome-pw" not in str(diag)
    assert "electron-pw" not in str(diag)
    # Session Close was called on exit and Unlock was never called.
    methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
    assert "Close" in methods
    assert "Unlock" not in methods


def test_secret_service_background_locked_collection_skips_unlock():
    from crypto import SecretServiceClient

    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", "/org/freedesktop/secrets/session/s1"))
        if method == "Get":
            prop_iface, prop_name = args[1]
            if prop_iface == "org.freedesktop.Secret.Collection" and prop_name == "Locked":
                return MagicMock(unpack=lambda: (True,))
            if prop_iface == "org.freedesktop.Secret.Service" and prop_name == "Collections":
                return MagicMock(unpack=lambda: (["/org/freedesktop/secrets/collection/login"],))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Unexpected D-Bus call: {path} {iface}.{method}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with SecretServiceClient(background=True) as client:
            assert client.status == "wallet-locked"
            assert client.locked is True
            assert client.available is False
            passwords = client.safe_storage_passwords()

    assert all(v == [] for v in passwords.values())
    methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
    assert "Unlock" not in methods
    assert "Prompt" not in methods


def test_secret_service_background_locked_items_skips_unlock():
    from crypto import SecretServiceClient

    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", "/org/freedesktop/secrets/session/s1"))
        if method == "Get":
            prop_iface, prop_name = args[1]
            if prop_iface == "org.freedesktop.Secret.Collection" and prop_name == "Locked":
                return MagicMock(unpack=lambda: (False,))
        if method == "SearchItems":
            return MagicMock(unpack=lambda: ([], ["/org/freedesktop/secrets/collection/login/9"]))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Unexpected D-Bus call: {path} {iface}.{method}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with SecretServiceClient(background=True) as client:
            passwords = client.safe_storage_passwords()
            diag = client.diagnostics(passwords)

    assert diag["status"] == "wallet-locked"
    assert diag["locked"] is True
    assert all(v == [] for v in passwords.values())
    methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
    assert "Unlock" not in methods


def test_secret_service_foreground_unlocks_locked_collection_and_scrubs_errors():
    from crypto import SecretServiceClient

    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", "/org/freedesktop/secrets/session/s1"))
        if method == "Get":
            prop_iface, prop_name = args[1]
            if prop_iface == "org.freedesktop.Secret.Collection" and prop_name == "Locked":
                return MagicMock(unpack=lambda: (True,))
            if prop_iface == "org.freedesktop.Secret.Service" and prop_name == "Collections":
                return MagicMock(unpack=lambda: (["/org/freedesktop/secrets/collection/login"],))
        if method == "Unlock":
            raise RuntimeError("D-Bus error Bearer supersecret-token-12345")
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Unexpected D-Bus call: {path} {iface}.{method}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with SecretServiceClient(background=False) as client:
            diag = client.diagnostics()

    assert diag["status"] == "wallet-locked"
    assert "supersecret-token-12345" not in diag["message"]
    assert "Bearer [REDACTED]" in diag["message"]
    methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
    assert "Unlock" in methods


def test_secret_service_batches_getall_and_getsecrets_within_budget():
    from crypto import SecretServiceClient

    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    session_path = "/org/freedesktop/secrets/session/s1"
    items = {
        "/org/freedesktop/secrets/collection/login/1": ({"application": "chrome"}, "Chrome Safe Storage", b"chrome-pw"),
        "/org/freedesktop/secrets/collection/login/2": ({"application": "brave"}, "Brave Safe Storage", b"brave-pw"),
        "/org/freedesktop/secrets/collection/login/3": ({"application": "electron"}, "Electron Safe Storage", list(b"electron-pw")),
        "/org/freedesktop/secrets/collection/login/4": ({"application": "antigravity"}, "Antigravity Safe Storage", b"anti-pw"),
        "/org/freedesktop/secrets/collection/login/5": ({"application": "chromium"}, "Chromium Safe Storage", b"chromium-pw"),
        "/org/freedesktop/secrets/collection/login/6": ({}, "Custom Safe Storage", b"generic-pw"),
    }

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        assert service == "org.freedesktop.secrets"
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", session_path))
        if method == "Get" and iface == "org.freedesktop.DBus.Properties":
            prop_iface, prop_name = args[1]
            if prop_iface == "org.freedesktop.Secret.Collection" and prop_name == "Locked":
                return MagicMock(unpack=lambda: (False,))
            raise AssertionError(f"Unexpected per-property Get call: {path} {prop_iface}.{prop_name}")
        if method == "SearchItems":
            return MagicMock(unpack=lambda: (list(items.keys()), []))
        if method == "GetAll" and iface == "org.freedesktop.DBus.Properties":
            assert args == ("(s)", ("org.freedesktop.Secret.Item",))
            attrs, label, _secret = items[path]
            return MagicMock(unpack=lambda a=attrs, l=label: ({"Locked": False, "Attributes": a, "Label": l},))
        if method == "GetSecrets" and iface == "org.freedesktop.Secret.Service":
            req_paths, req_session = args[1]
            assert req_session == session_path
            assert list(req_paths) == list(items.keys())
            return MagicMock(
                unpack=lambda: ({p: (session_path, b"", items[p][2], "text/plain") for p in req_paths},)
            )
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Unexpected D-Bus call: {path} {iface}.{method} {args}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with SecretServiceClient(background=True) as client:
            passwords = client.safe_storage_passwords()

    assert passwords["chrome"] == [b"chrome-pw"]
    assert passwords["brave"] == [b"brave-pw"]
    assert passwords["electron"] == [b"electron-pw"]
    assert passwords["antigravity"] == [b"anti-pw"]
    assert passwords["chromium"] == [b"chromium-pw"]
    assert set(passwords["generic"]) == {
        b"chrome-pw", b"brave-pw", b"electron-pw", b"anti-pw", b"chromium-pw", b"generic-pw"
    }

    methods = [c.args[3] for c in mock_bus.call_sync.call_args_list]
    assert methods[-1] == "Close"
    before_close = methods[:-1]
    assert len(before_close) <= 10
    assert before_close.count("OpenSession") == 1
    assert before_close.count("Get") == 1
    assert before_close.count("SearchItems") == 1
    assert before_close.count("GetAll") == 6
    assert before_close.count("GetSecrets") == 1
    assert "GetSecret" not in before_close
    assert "Unlock" not in before_close


def test_secret_service_check_collections_queries_default_locked_once():
    from crypto import SecretServiceClient

    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    default_path = "/org/freedesktop/secrets/aliases/default"
    login_path = "/org/freedesktop/secrets/collection/login"
    locked_queries: list[str] = []

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        if method == "OpenSession":
            return MagicMock(unpack=lambda: ("", "/org/freedesktop/secrets/session/s1"))
        if method == "Get" and iface == "org.freedesktop.DBus.Properties":
            prop_iface, prop_name = args[1]
            if prop_iface == "org.freedesktop.Secret.Collection" and prop_name == "Locked":
                locked_queries.append(path)
                return MagicMock(unpack=lambda: (True,))
            if prop_iface == "org.freedesktop.Secret.Service" and prop_name == "Collections":
                return MagicMock(unpack=lambda: ([default_path, login_path],))
        if method == "Close":
            return MagicMock(unpack=lambda: ())
        raise AssertionError(f"Unexpected D-Bus call: {path} {iface}.{method}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with SecretServiceClient(background=True) as client:
            assert client.status == "wallet-locked"
            assert client.locked is True
            assert client.available is False

    assert locked_queries.count(default_path) == 1
    assert locked_queries == [default_path, login_path]


def test_kwallet_safe_storage_passwords_filters_by_families():
    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_bus = MagicMock()
    mock_gio.bus_get_sync.return_value = mock_bus

    folder_entries = {
        "Chrome Keys": [("Chrome Safe Storage", "chrome-pw")],
        "Brave Keys": [("Brave Safe Storage", "brave-pw")],
        "Vivaldi Keys": [("Vivaldi Safe Storage", "vivaldi-pw")],
        "Electron Keys": [("Electron Safe Storage", "electron-pw")],
    }
    entry_list_folders: list[str] = []
    read_password_folders: list[str] = []

    def call_sync(service, path, iface, method, args, res_type, flags, timeout, cancellable):
        if method == "isEnabled":
            return MagicMock(unpack=lambda: (True,))
        if method == "localWallet":
            return MagicMock(unpack=lambda: ("kdewallet",))
        if method == "isOpen":
            return MagicMock(unpack=lambda: (True,))
        if method == "open":
            return MagicMock(unpack=lambda: (42,))
        if method == "folderList":
            return MagicMock(unpack=lambda: (list(folder_entries.keys()),))
        if method == "entryList":
            folder = args[1][1]
            entry_list_folders.append(folder)
            return MagicMock(unpack=lambda f=folder: ([e[0] for e in folder_entries[f]],))
        if method == "readPassword":
            folder, entry = args[1][1], args[1][2]
            read_password_folders.append(folder)
            return MagicMock(unpack=lambda p=dict(folder_entries[folder])[entry]: (p,))
        if method == "close":
            return MagicMock(unpack=lambda: (0,))
        raise AssertionError(f"Unexpected D-Bus call: {method}")

    mock_bus.call_sync.side_effect = call_sync

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KWalletClient(background=True) as client:
            filtered = client.safe_storage_passwords(families={"chrome"})
            assert filtered["chrome"] == [b"chrome-pw"]
            assert filtered["brave"] == []
            assert filtered["vivaldi"] == []
            assert filtered["electron"] == []
            assert entry_list_folders == ["Chrome Keys"]
            assert read_password_folders == ["Chrome Keys"]

            entry_list_folders.clear()
            read_password_folders.clear()
            unfiltered = client.safe_storage_passwords()
            assert unfiltered["chrome"] == [b"chrome-pw"]
            assert unfiltered["brave"] == [b"brave-pw"]
            assert unfiltered["vivaldi"] == [b"vivaldi-pw"]
            assert unfiltered["electron"] == [b"electron-pw"]
            assert set(entry_list_folders) == set(folder_entries.keys())
            assert set(read_password_folders) == set(folder_entries.keys())


def test_kwallet_client_handles_session_bus_error_and_scrubs_credentials():
    mock_gio = MagicMock()
    mock_glib = _make_mock_glib()
    mock_gio.bus_get_sync.side_effect = RuntimeError("D-Bus connect failed Bearer kwallet-secret-99999")

    with patch.dict("sys.modules", {"gi": MagicMock(), "gi.repository": MagicMock(Gio=mock_gio, GLib=mock_glib)}):
        with KWalletClient(background=True) as client:
            diag = client.diagnostics()

    assert client.available is False
    assert client.status == "unavailable"
    assert "kwallet-secret-99999" not in client.message
    assert "Bearer [REDACTED]" in client.message
    assert "kwallet-secret-99999" not in diag["message"]
    assert "Bearer [REDACTED]" in diag["message"]
    assert diag["wallet"] == ""


def test_kwallet_diagnostics_scrubs_credentials_and_preserves_wallet_field():
    with patch.dict("sys.modules", {"gi": None}):
        client = KWalletClient()
        client.wallet = "kdewallet"
        client.message = "Unexpected error Bearer kwallet-diag-token-abc"
        diag = client.diagnostics()

    assert diag["wallet"] == "kdewallet"
    assert "kwallet-diag-token-abc" not in diag["message"]
    assert "Bearer [REDACTED]" in diag["message"]


def test_password_buckets_include_vivaldi_across_helpers_and_clients():
    from cookies import _merge_password_buckets
    from crypto import SecretServiceClient, _empty_password_buckets

    empty = _empty_password_buckets()
    assert "vivaldi" in empty
    assert empty["vivaldi"] == []

    merged = _merge_password_buckets()
    assert "vivaldi" in merged
    assert merged["vivaldi"] == []

    with patch.dict("sys.modules", {"gi": None}):
        kw_passwords = KWalletClient().safe_storage_passwords()
        ss_passwords = SecretServiceClient().safe_storage_passwords()
    assert "vivaldi" in kw_passwords
    assert "vivaldi" in ss_passwords

