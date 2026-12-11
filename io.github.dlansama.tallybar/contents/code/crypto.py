"""OpenSSL EVP crypto primitives, KDE KWallet, and Freedesktop Secret Service D-Bus / CLI clients."""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import shutil
import subprocess
import time
from collections.abc import Iterator
from typing import Any

from http_helpers import scrub_credentials

APP_ID = "io.github.dlansama.tallybar"
# These constants are dictated by Chromium's Linux cookie encryption implementation.
# Modifying them will break the ability to decrypt any Chromium cookies.
SALT = b"saltysalt"
LINUX_IV = b" " * 16
GCM_TAG_LEN = 16


class CryptoError(RuntimeError):
    pass


class _EvpSession:
    """Thread-local reusable EVP_CIPHER_CTX for decrypting multiple cookies in one store."""

    def __init__(self, evp: OpenSslEvp) -> None:
        self._evp = evp
        self._lib = evp.lib
        self._ctx = self._lib.EVP_CIPHER_CTX_new()
        if not self._ctx:
            raise CryptoError("EVP_CIPHER_CTX_new failed")
        self._aes_128_cbc: int | None = None
        self._aes_256_gcm: int | None = None
        self._dirty = False

    def _prepare_ctx(self) -> int:
        if not self._ctx:
            raise CryptoError("EVP session is closed")
        if self._dirty:
            if self._lib.EVP_CIPHER_CTX_reset(self._ctx) != 1:
                raise CryptoError("EVP_CIPHER_CTX_reset failed")
        self._dirty = True
        return self._ctx

    def decrypt_aes_128_cbc(self, key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
        self._evp._validate_aes_128_cbc_args(key, iv)
        ctx = self._prepare_ctx()
        if self._aes_128_cbc is None:
            self._aes_128_cbc = self._lib.EVP_aes_128_cbc()
        return self._evp._decrypt_with_ctx(ctx, self._aes_128_cbc, key, iv, ciphertext)

    def decrypt_aes_256_gcm(self, key: bytes, nonce: bytes, ciphertext: bytes, tag: bytes) -> bytes:
        self._evp._validate_aes_256_gcm_args(key, nonce, tag)
        ctx = self._prepare_ctx()
        if self._aes_256_gcm is None:
            self._aes_256_gcm = self._lib.EVP_aes_256_gcm()
        return self._evp._decrypt_gcm_with_ctx(ctx, self._aes_256_gcm, key, nonce, ciphertext, tag)

    def close(self) -> None:
        if self._ctx:
            self._lib.EVP_CIPHER_CTX_free(self._ctx)
            self._ctx = None


class OpenSslEvp:
    EVP_CTRL_GCM_SET_IVLEN = 0x09
    EVP_CTRL_GCM_SET_TAG = 0x11

    def __init__(self) -> None:
        self.available = False
        try:
            lib_name = ctypes.util.find_library("crypto") or "libcrypto.so.3"
            self.lib = ctypes.CDLL(lib_name)
            self._configure()
            self.available = True
        except (OSError, AttributeError):
            pass

    def _configure(self) -> None:
        lib = self.lib
        lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
        lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
        lib.EVP_CIPHER_CTX_reset.argtypes = [ctypes.c_void_p]
        lib.EVP_CIPHER_CTX_reset.restype = ctypes.c_int
        lib.EVP_aes_128_cbc.restype = ctypes.c_void_p
        lib.EVP_aes_256_gcm.restype = ctypes.c_void_p
        lib.EVP_DecryptInit_ex.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        lib.EVP_DecryptInit_ex.restype = ctypes.c_int
        lib.EVP_DecryptUpdate.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.EVP_DecryptUpdate.restype = ctypes.c_int
        lib.EVP_DecryptFinal_ex.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.EVP_DecryptFinal_ex.restype = ctypes.c_int
        lib.EVP_CIPHER_CTX_ctrl.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        lib.EVP_CIPHER_CTX_ctrl.restype = ctypes.c_int

    @staticmethod
    def _wipe(*buffers) -> None:
        """Best-effort zero of sensitive ctypes buffers (AES key copies, decrypted
        plaintext) so they don't linger in process heap until GC. Defense-in-depth:
        the immutable bytes args and the returned bytes can't be wiped, so this only
        reduces residency of the mutable buffers this code allocates."""
        for buf in buffers:
            if buf is not None:
                try:
                    ctypes.memset(ctypes.addressof(buf), 0, ctypes.sizeof(buf))
                except Exception:
                    pass

    @staticmethod
    def _validate_aes_128_cbc_args(key: bytes, iv: bytes) -> None:
        # Validate sizes BEFORE libcrypto: create_string_buffer allocates exactly
        # len(x)+1 bytes, but AES-128 unconditionally reads 16 key/IV bytes — a short
        # key/IV would make OpenSSL over-read adjacent heap. Reject cleanly instead.
        if len(key) != 16:
            raise CryptoError(f"AES-128-CBC requires a 16-byte key (got {len(key)})")
        if len(iv) != 16:
            raise CryptoError(f"AES-128-CBC requires a 16-byte IV (got {len(iv)})")

    @staticmethod
    def _validate_aes_256_gcm_args(key: bytes, nonce: bytes, tag: bytes) -> None:
        # Validate sizes BEFORE libcrypto (see _validate_aes_128_cbc_args): AES-256 reads 32
        # key bytes regardless of the buffer size, and the GCM tag must be the standard
        # 16 bytes so an over-/under-long tag can't be validated against a wrong length.
        if len(key) != 32:
            raise CryptoError(f"AES-256-GCM requires a 32-byte key (got {len(key)})")
        if not nonce:
            raise CryptoError("AES-256-GCM requires a non-empty nonce")
        if len(tag) != GCM_TAG_LEN:
            raise CryptoError(f"AES-256-GCM requires a {GCM_TAG_LEN}-byte tag (got {len(tag)})")

    @contextlib.contextmanager
    def session(self) -> Iterator[_EvpSession]:
        """Yield a scoped, single-thread EVP session that reuses one EVP_CIPHER_CTX."""
        if not self.available:
            raise CryptoError("libcrypto unavailable")
        sess = _EvpSession(self)
        try:
            yield sess
        finally:
            sess.close()

    def decrypt_aes_128_cbc(self, key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
        if not self.available:
            raise CryptoError("libcrypto unavailable")
        self._validate_aes_128_cbc_args(key, iv)
        return self._decrypt(self.lib.EVP_aes_128_cbc(), key, iv, ciphertext)

    def decrypt_aes_256_gcm(self, key: bytes, nonce: bytes, ciphertext: bytes, tag: bytes) -> bytes:
        if not self.available:
            raise CryptoError("libcrypto unavailable")
        self._validate_aes_256_gcm_args(key, nonce, tag)
        ctx = self.lib.EVP_CIPHER_CTX_new()
        if not ctx:
            raise CryptoError("EVP_CIPHER_CTX_new failed")
        try:
            cipher = self.lib.EVP_aes_256_gcm()
            return self._decrypt_gcm_with_ctx(ctx, cipher, key, nonce, ciphertext, tag)
        finally:
            self.lib.EVP_CIPHER_CTX_free(ctx)

    def _decrypt_gcm_with_ctx(
        self,
        ctx: Any,
        cipher: Any,
        key: bytes,
        nonce: bytes,
        ciphertext: bytes,
        tag: bytes,
    ) -> bytes:
        key_buf = iv_buf = out = in_buf = tag_buf = None
        try:
            if self.lib.EVP_DecryptInit_ex(ctx, cipher, None, None, None) != 1:
                raise CryptoError("EVP_DecryptInit_ex failed")
            if self.lib.EVP_CIPHER_CTX_ctrl(ctx, self.EVP_CTRL_GCM_SET_IVLEN, len(nonce), None) != 1:
                raise CryptoError("EVP_CIPHER_CTX_ctrl ivlen failed")
            key_buf = ctypes.create_string_buffer(key)
            iv_buf = ctypes.create_string_buffer(nonce)
            if self.lib.EVP_DecryptInit_ex(ctx, None, None, key_buf, iv_buf) != 1:
                raise CryptoError("EVP_DecryptInit_ex key failed")

            out = ctypes.create_string_buffer(len(ciphertext) + 16)
            out_len = ctypes.c_int(0)
            in_buf = ctypes.create_string_buffer(ciphertext)
            if self.lib.EVP_DecryptUpdate(ctx, out, ctypes.byref(out_len), in_buf, len(ciphertext)) != 1:
                raise CryptoError("EVP_DecryptUpdate failed")
            total = out_len.value

            tag_buf = ctypes.create_string_buffer(tag)
            if self.lib.EVP_CIPHER_CTX_ctrl(ctx, self.EVP_CTRL_GCM_SET_TAG, len(tag), tag_buf) != 1:
                raise CryptoError("EVP_CIPHER_CTX_ctrl tag failed")

            final_len = ctypes.c_int(0)
            if self.lib.EVP_DecryptFinal_ex(ctx, ctypes.byref(out, total), ctypes.byref(final_len)) != 1:
                raise CryptoError("AES-GCM authentication failed")
            total += final_len.value
            return out.raw[:total]
        finally:
            self._wipe(key_buf, iv_buf, out, in_buf, tag_buf)

    def _decrypt_with_ctx(self, ctx: Any, cipher: Any, key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
        key_buf = iv_buf = out = in_buf = None
        try:
            key_buf = ctypes.create_string_buffer(key)
            iv_buf = ctypes.create_string_buffer(iv)
            if self.lib.EVP_DecryptInit_ex(ctx, cipher, None, key_buf, iv_buf) != 1:
                raise CryptoError("EVP_DecryptInit_ex failed")

            out = ctypes.create_string_buffer(len(ciphertext) + 32)
            out_len = ctypes.c_int(0)
            in_buf = ctypes.create_string_buffer(ciphertext)
            if self.lib.EVP_DecryptUpdate(ctx, out, ctypes.byref(out_len), in_buf, len(ciphertext)) != 1:
                raise CryptoError("EVP_DecryptUpdate failed")
            total = out_len.value

            final_len = ctypes.c_int(0)
            if self.lib.EVP_DecryptFinal_ex(ctx, ctypes.byref(out, total), ctypes.byref(final_len)) != 1:
                raise CryptoError("EVP_DecryptFinal_ex failed")
            total += final_len.value
            return out.raw[:total]
        finally:
            self._wipe(key_buf, iv_buf, out, in_buf)

    def _decrypt(self, cipher: int, key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
        ctx = self.lib.EVP_CIPHER_CTX_new()
        if not ctx:
            raise CryptoError("EVP_CIPHER_CTX_new failed")
        try:
            return self._decrypt_with_ctx(ctx, cipher, key, iv, ciphertext)
        finally:
            self.lib.EVP_CIPHER_CTX_free(ctx)


class KWalletClient:
    def __init__(self, timeout_ms: int = 3000, background: bool = False) -> None:
        self.timeout_ms = timeout_ms
        self.background = background
        self.service = ""
        self.path = ""
        self.wallet = ""
        self.handle = -1
        self.status = "unavailable"
        self.message = "KWallet service unavailable"
        self.locked = False
        self.missing_dependency = ""
        self._bus = None
        self._gio = None
        self._glib = None
        self._connect()

    def close(self) -> None:
        if self.handle >= 0:
            try:
                self._wallet_call("close", "(ibs)", (self.handle, False, APP_ID), "(i)")
            except Exception:
                pass
            self.handle = -1

    def __enter__(self) -> KWalletClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    @property
    def available(self) -> bool:
        return self.handle >= 0

    def diagnostics(self, passwords: dict[str, list[bytes]] | None = None) -> dict[str, Any]:
        return {
            "available": self.available,
            "service": self.service,
            "wallet": self.wallet,
            "status": self.status,
            "locked": self.locked,
            "background": self.background,
            "message": self.message,
            "missingDependency": self.missing_dependency,
            "safeStorageKeys": {key: len(value) for key, value in (passwords or {}).items()},
        }

    def _connect(self) -> None:
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except Exception:
            self.status = "unavailable"
            self.message = "PyGObject Gio bindings unavailable"
            self.missing_dependency = "PyGObject"
            return

        self._gio = Gio
        self._glib = GLib
        self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for service, path in (
            ("org.kde.kwalletd6", "/modules/kwalletd6"),
            ("org.kde.kwalletd5", "/modules/kwalletd5"),
        ):
            try:
                enabled = self._call(service, path, "isEnabled", None, "(b)")[0]
                if not enabled:
                    continue
                wallet = self._call(service, path, "localWallet", None, "(s)")[0]
                self.service = service
                self.path = path
                self.wallet = str(wallet)
                try:
                    is_open = bool(
                        self._call(
                            service,
                            path,
                            "isOpen",
                            GLib.Variant("(s)", (wallet,)),
                            "(b)",
                        )[0]
                    )
                except Exception:
                    is_open = False
                    if self.background:
                        self.status = "wallet-state-unknown"
                        self.locked = True
                        self.message = "KWallet lock state could not be checked during background refresh"
                        return
                if not is_open and self.background:
                    self.status = "wallet-locked"
                    self.locked = True
                    self.message = "KWallet is locked; background refresh skipped credential access"
                    return
                handle = self._call(
                    service,
                    path,
                    "open",
                    GLib.Variant("(sxs)", (wallet, 0, APP_ID)),
                    "(i)",
                )[0]
                if handle >= 0:
                    self.handle = int(handle)
                    self.status = "ok"
                    self.locked = False
                    self.message = "KWallet opened"
                    return
            except Exception:
                continue
        self.status = "unavailable"
        self.message = "No enabled KWallet service responded"

    def _call(self, service: str, path: str, method: str, args: Any, result_type: str) -> tuple[Any, ...]:
        assert self._bus is not None
        assert self._gio is not None
        assert self._glib is not None
        return self._bus.call_sync(
            service,
            path,
            "org.kde.KWallet",
            method,
            args,
            self._glib.VariantType.new(result_type),
            self._gio.DBusCallFlags.NONE,
            self.timeout_ms,
            None,
        ).unpack()

    def _wallet_call(self, method: str, signature: str, values: tuple[Any, ...], result_type: str) -> tuple[Any, ...]:
        assert self._glib is not None
        return self._call(
            self.service,
            self.path,
            method,
            self._glib.Variant(signature, values),
            result_type,
        )

    def folders(self) -> list[str]:
        if not self.available:
            return []
        try:
            folders = self._wallet_call("folderList", "(is)", (self.handle, APP_ID), "(as)")[0]
            return sorted(set(str(folder) for folder in folders))
        except Exception:
            return []

    def entries(self, folder: str) -> list[str]:
        if not self.available:
            return []
        try:
            entries = self._wallet_call("entryList", "(iss)", (self.handle, folder, APP_ID), "(as)")[0]
            return sorted(set(str(entry) for entry in entries))
        except Exception:
            return []

    def read_password(self, folder: str, key: str) -> str | None:
        if not self.available:
            return None
        try:
            value = self._wallet_call(
                "readPassword",
                "(isss)",
                (self.handle, folder, key, APP_ID),
                "(s)",
            )[0]
            return str(value) if value else None
        except Exception:
            return None

    def safe_storage_passwords(self, families: set[str] | None = None) -> dict[str, list[bytes]]:
        found: dict[str, list[bytes]] = {
            "chrome": [],
            "chromium": [],
            "brave": [],
            "vivaldi": [],
            "antigravity": [],
            "electron": [],
            "generic": [],
        }
        folder_map = {
            "Chrome Keys": "chrome",
            "Chromium Keys": "chromium",
            "Brave Keys": "brave",
            "Vivaldi Keys": "vivaldi",
            "Antigravity Keys": "antigravity",
            "ai-usage-monitor Keys": "antigravity",
            # The Antigravity Gemini browser profile (~/.gemini/antigravity-browser-profile)
            # is an Electron app; its cookie key is "Electron Safe Storage", not an
            # app-named folder. Mapping it explicitly (rather than leaning on the generic
            # " Keys" catch-all) keeps it working if that fallback is ever tightened.
            "Electron Keys": "electron",
        }
        for folder in self.folders():
            family = folder_map.get(folder, "generic" if folder.endswith(" Keys") else "")
            if not family:
                continue
            if families is not None and family != "generic" and family not in families:
                continue
            for entry in self.entries(folder):
                if "Safe Storage" not in entry:
                    continue
                password = self.read_password(folder, entry)
                if not password:
                    continue
                encoded = password.encode("utf-8")
                if encoded not in found[family]:
                    found[family].append(encoded)
                if encoded not in found["generic"]:
                    found["generic"].append(encoded)
        return found


_SAFE_STORAGE_BUCKETS = ("chrome", "chromium", "brave", "antigravity", "electron", "generic")

_SECRET_SERVICE_BUS = "org.freedesktop.secrets"
_SECRET_SERVICE_PATH = "/org/freedesktop/secrets"
_DEFAULT_COLLECTION_PATH = "/org/freedesktop/secrets/aliases/default"
_SECRET_DEFAULT_COLLECTION = _DEFAULT_COLLECTION_PATH
_SECRET_SERVICE_IFACE = "org.freedesktop.Secret.Service"
_SECRET_COLLECTION_IFACE = "org.freedesktop.Secret.Collection"
_SECRET_ITEM_IFACE = "org.freedesktop.Secret.Item"
_SECRET_SESSION_IFACE = "org.freedesktop.Secret.Session"
_SECRET_PROMPT_IFACE = "org.freedesktop.Secret.Prompt"
_DBUS_PROPERTIES_IFACE = "org.freedesktop.DBus.Properties"
_CHROME_LIBSECRET_SCHEMA = "chrome_libsecret_os_crypt_password_v2"

_SECRET_SERVICE_APP_QUERIES: tuple[tuple[str, str], ...] = (
    ("chrome", "chrome"),
    ("chromium", "chromium"),
    ("brave", "brave"),
    ("antigravity", "Antigravity"),
    ("antigravity", "antigravity"),
    ("antigravity", "ai-usage-monitor"),
    ("electron", "Electron"),
    ("electron", "electron"),
)

_CLI_APP_QUERIES: tuple[tuple[str, str], ...] = (
    ("chrome", "chrome"),
    ("chromium", "chromium"),
    ("brave", "brave"),
    ("antigravity", "Antigravity"),
    ("antigravity", "ai-usage-monitor"),
    ("electron", "Electron"),
)

_BUSCTL_DAEMON_ABSENT_MARKERS = (
    "failed to connect to bus",
    "not provided by any .service",
    "is not owned",
    "unknown object",
    "unknown interface",
    "no such file",
)


def _empty_safe_storage() -> dict[str, list[bytes]]:
    return {bucket: [] for bucket in _SAFE_STORAGE_BUCKETS}


def _empty_password_buckets() -> dict[str, list[bytes]]:
    return _empty_safe_storage()


def _add_safe_storage_password(
    found: dict[str, list[bytes]],
    bucket: str,
    secret: bytes,
) -> None:
    if not secret:
        return
    target = bucket if bucket in found else "generic"
    if secret not in found[target]:
        found[target].append(secret)
    if secret not in found["generic"]:
        found["generic"].append(secret)


def _merge_safe_storage(
    *sources: dict[str, list[bytes]],
) -> dict[str, list[bytes]]:
    merged = _empty_safe_storage()
    for src in sources:
        for bucket in _SAFE_STORAGE_BUCKETS:
            for secret in src.get(bucket, []):
                _add_safe_storage_password(merged, bucket, secret)
    return merged


def _classify_secret_service_bucket(attributes: dict[str, str] | None, label: str = "") -> str:
    attrs = {str(k).lower(): str(v).lower() for k, v in (attributes or {}).items()}
    app = attrs.get("application", "")
    lbl = label.lower()
    for token, bucket in (
        ("brave", "brave"),
        ("antigravity", "antigravity"),
        ("ai-usage-monitor", "antigravity"),
        ("electron", "electron"),
        ("chromium", "chromium"),
        ("chrome", "chrome"),
    ):
        if token in app or token in lbl:
            return bucket
    return "generic"


def _classify_secret_service_family(attributes: dict[str, str], label: str) -> str:
    app = str(attributes.get("application") or "").strip().lower()
    lbl = str(label or "").strip().lower()
    combined = f"{app} {lbl}".strip()
    if "antigravity" in combined or "ai-usage-monitor" in combined:
        return "antigravity"
    if "electron" in combined:
        return "electron"
    if "brave" in combined:
        return "brave"
    if "chromium" in combined:
        return "chromium"
    if "chrome" in combined or "edge" in combined:
        return "chrome"
    return "generic"


def _normalize_secret_bytes(raw: Any) -> bytes:
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    elif isinstance(raw, (list, tuple)):
        try:
            data = bytes(int(b) & 0xFF for b in raw)
        except Exception:
            return b""
    elif isinstance(raw, str):
        data = raw.encode("utf-8")
    else:
        return b""
    return data.rstrip(b"\x00")


def _secret_value_to_bytes(secret: Any) -> bytes:
    if isinstance(secret, bytes):
        return secret
    if isinstance(secret, bytearray):
        return bytes(secret)
    if isinstance(secret, str):
        return secret.encode("utf-8")
    if isinstance(secret, (list, tuple)):
        try:
            return bytes(int(b) & 0xFF for b in secret)
        except (TypeError, ValueError):
            return b""
    return b""


class SecretServiceClient:
    """Freedesktop Secret Service (org.freedesktop.secrets) D-Bus client via PyGObject Gio."""

    def __init__(self, timeout_ms: int = 3000, background: bool = False) -> None:
        self.timeout_ms = timeout_ms
        self.background = background
        self.service = _SECRET_SERVICE_BUS
        self.session_path = ""
        self.status = "unavailable"
        self.message = "Secret Service unavailable"
        self.locked = False
        self.missing_dependency = ""
        self._bus: Any = None
        self._gio: Any = None
        self._glib: Any = None
        self._connect()

    def close(self) -> None:
        if self.session_path:
            session_path = self.session_path
            self.session_path = ""
            try:
                self._call(session_path, _SECRET_SESSION_IFACE, "Close", None, "()")
            except Exception:
                pass

    def __enter__(self) -> "SecretServiceClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    @property
    def available(self) -> bool:
        return bool(self.session_path) and not self.locked and self.status == "ok"

    def diagnostics(self, passwords: dict[str, list[bytes]] | None = None) -> dict[str, Any]:
        return {
            "available": self.available,
            "service": self.service,
            "status": self.status,
            "locked": self.locked,
            "background": self.background,
            "message": scrub_credentials(self.message),
            "missingDependency": self.missing_dependency,
            "safeStorageKeys": {key: len(value) for key, value in (passwords or {}).items()},
        }

    def _call(
        self,
        path: str,
        interface: str,
        method: str,
        args: Any,
        result_type: str,
    ) -> tuple[Any, ...]:
        assert self._bus is not None
        assert self._gio is not None
        assert self._glib is not None
        result = self._bus.call_sync(
            self.service,
            path,
            interface,
            method,
            args,
            self._glib.VariantType.new(result_type),
            self._gio.DBusCallFlags.NONE,
            self.timeout_ms,
            None,
        )
        return tuple(result.unpack()) if result is not None else ()

    def _get_property(self, path: str, interface: str, prop: str) -> Any:
        assert self._glib is not None
        unpacked = self._call(
            path,
            _DBUS_PROPERTIES_IFACE,
            "Get",
            self._glib.Variant("(ss)", (interface, prop)),
            "(v)",
        )
        return unpacked[0] if unpacked else None

    def _get_all_properties(self, path: str, interface: str) -> dict[str, Any]:
        assert self._glib is not None
        unpacked = self._call(
            path,
            _DBUS_PROPERTIES_IFACE,
            "GetAll",
            self._glib.Variant("(s)", (interface,)),
            "(a{sv})",
        )
        raw = unpacked[0] if unpacked else {}
        return dict(raw) if isinstance(raw, dict) else {}

    def _unlock_objects(self, object_paths: list[str]) -> list[str]:
        if not object_paths or self.background:
            return []
        assert self._glib is not None
        unlocked, prompt_path = self._call(
            _SECRET_SERVICE_PATH,
            _SECRET_SERVICE_IFACE,
            "Unlock",
            self._glib.Variant("(ao)", (object_paths,)),
            "(aoo)",
        )
        if prompt_path and str(prompt_path) != "/":
            try:
                self._call(
                    str(prompt_path),
                    _SECRET_PROMPT_IFACE,
                    "Prompt",
                    self._glib.Variant("(s)", ("",)),
                    "()",
                )
            except Exception as exc:
                self.message = f"Secret Service unlock prompt failed: {scrub_credentials(str(exc))}"
        return [str(p) for p in (unlocked or [])]

    def _check_collections(self) -> tuple[list[str], list[str]] | None:
        """Return (unlocked_collections, locked_collections), or None if lock state could not be read."""
        collection_paths: list[str] = []
        unlocked_cols: list[str] = []
        locked_cols: list[str] = []
        any_checked = False
        try:
            default_locked = bool(
                self._get_property(_DEFAULT_COLLECTION_PATH, _SECRET_COLLECTION_IFACE, "Locked")
            )
            if not default_locked:
                return ([_DEFAULT_COLLECTION_PATH], [])
            locked_cols.append(_DEFAULT_COLLECTION_PATH)
            any_checked = True
        except Exception:
            pass

        try:
            all_collections = self._get_property(_SECRET_SERVICE_PATH, _SECRET_SERVICE_IFACE, "Collections")
            for path in all_collections or []:
                path_str = str(path)
                if path_str and path_str not in locked_cols and path_str not in collection_paths:
                    collection_paths.append(path_str)
        except Exception:
            if not any_checked:
                return None

        if not collection_paths and not any_checked:
            return ([], [])

        for col_path in collection_paths:
            try:
                is_locked = bool(self._get_property(col_path, _SECRET_COLLECTION_IFACE, "Locked"))
                any_checked = True
                if is_locked:
                    locked_cols.append(col_path)
                else:
                    unlocked_cols.append(col_path)
            except Exception:
                continue
        if not any_checked:
            return None
        return (unlocked_cols, locked_cols)

    def _connect(self) -> None:
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except Exception:
            self.status = "unavailable"
            self.message = "PyGObject Gio bindings unavailable"
            self.missing_dependency = "PyGObject"
            return

        self._gio = Gio
        self._glib = GLib
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            _output, session_path = self._call(
                _SECRET_SERVICE_PATH,
                _SECRET_SERVICE_IFACE,
                "OpenSession",
                GLib.Variant("(sv)", ("plain", GLib.Variant("s", ""))),
                "(vo)",
            )
        except Exception as exc:
            self.status = "unavailable"
            self.message = f"Secret Service unavailable: {scrub_credentials(str(exc))}"
            return

        if not session_path or str(session_path) == "/":
            self.status = "unavailable"
            self.message = "Secret Service did not return a session path"
            return

        self.session_path = str(session_path)

        collections = self._check_collections()
        if collections is None:
            if self.background:
                self.status = "wallet-state-unknown"
                self.locked = True
                self.message = "Secret Service keyring lock state could not be checked during background refresh"
                return
            self.status = "ok"
            self.locked = False
            self.message = "Secret Service session opened"
            return

        unlocked_cols, locked_cols = collections
        if locked_cols and not unlocked_cols:
            if self.background:
                self.status = "wallet-locked"
                self.locked = True
                self.message = "Secret Service keyring is locked; background refresh skipped credential access"
                return
            try:
                newly_unlocked = self._unlock_objects(locked_cols)
                if not newly_unlocked:
                    still_locked = all(
                        bool(self._get_property(p, _SECRET_COLLECTION_IFACE, "Locked"))
                        for p in locked_cols
                    )
                    if still_locked:
                        self.status = "wallet-locked"
                        self.locked = True
                        self.message = "Secret Service keyring remains locked"
                        return
            except Exception as exc:
                self.status = "wallet-locked"
                self.locked = True
                self.message = f"Secret Service unlock failed: {scrub_credentials(str(exc))}"
                return

        self.status = "ok"
        self.locked = False
        self.message = "Secret Service session opened"

    def safe_storage_passwords(self) -> dict[str, list[bytes]]:
        found = _empty_password_buckets()
        if not self.available or self._glib is None:
            return found

        try:
            unlocked_items, locked_items = self._call(
                _SECRET_SERVICE_PATH,
                _SECRET_SERVICE_IFACE,
                "SearchItems",
                self._glib.Variant("(a{ss})", ({"xdg:schema": _CHROME_LIBSECRET_SCHEMA},)),
                "(aoao)",
            )
        except Exception as exc:
            self.message = f"Secret Service search failed: {scrub_credentials(str(exc))}"
            return found

        readable_paths: list[str] = []
        locked_paths: list[str] = [str(p) for p in (locked_items or []) if p]
        item_meta: dict[str, tuple[dict[str, str], str]] = {}
        getall_supported = True

        for raw_path in unlocked_items or []:
            item_path = str(raw_path)
            if not item_path:
                continue
            props: dict[str, Any] | None = None
            if getall_supported:
                try:
                    props = self._get_all_properties(item_path, _SECRET_ITEM_IFACE)
                except Exception:
                    props = None

            if props is not None:
                if bool(props.get("Locked", False)):
                    if item_path not in locked_paths:
                        locked_paths.append(item_path)
                    continue
                raw_attrs = props.get("Attributes")
                attributes = (
                    {str(k): str(v) for k, v in raw_attrs.items()}
                    if isinstance(raw_attrs, dict)
                    else {}
                )
                label = str(props.get("Label") or "")
                item_meta[item_path] = (attributes, label)
                readable_paths.append(item_path)
                continue

            try:
                is_locked = bool(self._get_property(item_path, _SECRET_ITEM_IFACE, "Locked"))
                # Get succeeded where GetAll failed: daemon does not support GetAll on Item.
                getall_supported = False
                if is_locked:
                    if item_path not in locked_paths:
                        locked_paths.append(item_path)
                    continue
            except Exception:
                if self.background:
                    if item_path not in locked_paths:
                        locked_paths.append(item_path)
                    continue
            readable_paths.append(item_path)

        if locked_paths:
            if self.background:
                if not readable_paths:
                    self.status = "wallet-locked"
                    self.locked = True
                    self.message = "Secret Service keyring is locked; background refresh skipped credential access"
                    return found
            else:
                try:
                    newly_unlocked = self._unlock_objects(locked_paths)
                    for item_path in newly_unlocked:
                        if item_path and item_path not in readable_paths:
                            readable_paths.append(item_path)
                except Exception as exc:
                    self.message = f"Secret Service item unlock failed: {scrub_credentials(str(exc))}"

        if not readable_paths:
            return found

        secrets_by_path: dict[str, bytes] = {}
        try:
            raw_secrets = self._call(
                _SECRET_SERVICE_PATH,
                _SECRET_SERVICE_IFACE,
                "GetSecrets",
                self._glib.Variant("(aoo)", (readable_paths, self.session_path)),
                "(a{o(oayays)})",
            )[0]
            if not isinstance(raw_secrets, dict):
                raise TypeError("GetSecrets returned non-dict")
            for raw_item_path, secret_tuple in raw_secrets.items():
                if isinstance(secret_tuple, (tuple, list)) and len(secret_tuple) >= 3:
                    secret_bytes = _secret_value_to_bytes(secret_tuple[2])
                    if secret_bytes:
                        secrets_by_path[str(raw_item_path)] = secret_bytes
        except Exception:
            for item_path in readable_paths:
                try:
                    secret_tuple = self._call(
                        item_path,
                        _SECRET_ITEM_IFACE,
                        "GetSecret",
                        self._glib.Variant("(o)", (self.session_path,)),
                        "((oayays))",
                    )[0]
                    secret_bytes = _secret_value_to_bytes(secret_tuple[2]) if len(secret_tuple) >= 3 else b""
                    if secret_bytes:
                        secrets_by_path[item_path] = secret_bytes
                except Exception as exc:
                    self.message = f"Secret Service secret read failed: {scrub_credentials(str(exc))}"
                    continue

        for item_path in readable_paths:
            secret_bytes = secrets_by_path.get(item_path, b"")
            if not secret_bytes:
                continue

            if item_path in item_meta:
                attributes, label = item_meta[item_path]
            else:
                fetched_props: dict[str, Any] | None = None
                if getall_supported:
                    try:
                        fetched_props = self._get_all_properties(item_path, _SECRET_ITEM_IFACE)
                    except Exception:
                        fetched_props = None
                        getall_supported = False
                if fetched_props is not None:
                    raw_attrs = fetched_props.get("Attributes")
                    attributes = (
                        {str(k): str(v) for k, v in raw_attrs.items()}
                        if isinstance(raw_attrs, dict)
                        else {}
                    )
                    label = str(fetched_props.get("Label") or "")
                else:
                    try:
                        raw_attrs = self._get_property(item_path, _SECRET_ITEM_IFACE, "Attributes")
                        attributes = (
                            {str(k): str(v) for k, v in raw_attrs.items()}
                            if isinstance(raw_attrs, dict)
                            else {}
                        )
                    except Exception:
                        attributes = {}

                    try:
                        label = str(self._get_property(item_path, _SECRET_ITEM_IFACE, "Label") or "")
                    except Exception:
                        label = ""

            family = _classify_secret_service_family(attributes, label)
            if secret_bytes not in found[family]:
                found[family].append(secret_bytes)
            if secret_bytes not in found["generic"]:
                found["generic"].append(secret_bytes)

        return found


class _SecretServiceGioClient:
    """Freedesktop Secret Service (org.freedesktop.secrets) client over Gio D-Bus."""

    def __init__(self, timeout_ms: int = 3000, background: bool = False) -> None:
        self.timeout_ms = max(200, int(timeout_ms))
        self.background = background
        self.service = ""
        self.wallet = ""
        self.status = "unavailable"
        self.message = "Secret Service unavailable"
        self.locked = False
        self.missing_dependency = ""
        self._bus: Any = None
        self._gio: Any = None
        self._glib: Any = None
        self._session_path: str = ""
        self._default_locked: bool | None = None
        self._deadline = time.monotonic() + (self.timeout_ms / 1000.0)
        self._connect()

    @property
    def available(self) -> bool:
        return bool(self._session_path) and self.status == "ok"

    def close(self) -> None:
        if self._session_path and self._bus is not None and self._gio is not None and self._glib is not None:
            try:
                self._dbus_call(
                    self._session_path,
                    _SECRET_SESSION_IFACE,
                    "Close",
                    None,
                    "()",
                    timeout_ms=min(500, self.timeout_ms),
                )
            except Exception:
                pass
        self._session_path = ""

    def __enter__(self) -> "_SecretServiceGioClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def _remaining_ms(self) -> int:
        return max(100, int((self._deadline - time.monotonic()) * 1000))

    def _dbus_call(
        self,
        path: str,
        interface: str,
        method: str,
        args: Any,
        result_type: str,
        timeout_ms: int | None = None,
    ) -> tuple[Any, ...]:
        assert self._bus is not None
        assert self._gio is not None
        assert self._glib is not None
        budget = self._remaining_ms() if timeout_ms is None else max(50, int(timeout_ms))
        return self._bus.call_sync(
            _SECRET_SERVICE_BUS,
            path,
            interface,
            method,
            args,
            self._glib.VariantType.new(result_type),
            self._gio.DBusCallFlags.NONE,
            budget,
            None,
        ).unpack()

    def _connect(self) -> None:
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except Exception:
            self.status = "unavailable"
            self.message = "PyGObject Gio bindings unavailable"
            self.missing_dependency = "PyGObject"
            return

        self._gio = Gio
        self._glib = GLib
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            self.status = "unavailable"
            self.message = "Session D-Bus unavailable"
            return

        try:
            _out, session_path = self._dbus_call(
                _SECRET_SERVICE_PATH,
                _SECRET_SERVICE_IFACE,
                "OpenSession",
                GLib.Variant("(sv)", ("plain", GLib.Variant("s", ""))),
                "(vo)",
            )
            self._session_path = str(session_path or "")
        except Exception:
            self.status = "unavailable"
            self.message = "No Secret Service daemon responded"
            return

        if not self._session_path:
            self.status = "unavailable"
            self.message = "Secret Service did not return a session"
            return

        self.service = _SECRET_SERVICE_BUS
        self.wallet = "default"
        self._default_locked = self._check_default_locked()
        if self._default_locked is None and self.background:
            self.status = "wallet-state-unknown"
            self.locked = True
            self.message = "Secret Service lock state could not be checked during background refresh"
            return
        if self._default_locked is True and self.background:
            self.status = "wallet-locked"
            self.locked = True
            self.message = "Secret Service keyring is locked; background refresh skipped credential access"
            return
        self.status = "ok"
        self.locked = bool(self._default_locked)
        self.message = "Secret Service session opened"

    def _check_default_locked(self) -> bool | None:
        assert self._glib is not None
        try:
            val = self._dbus_call(
                _SECRET_DEFAULT_COLLECTION,
                _DBUS_PROPERTIES_IFACE,
                "Get",
                self._glib.Variant("(ss)", (_SECRET_COLLECTION_IFACE, "Locked")),
                "(v)",
            )[0]
            return bool(val)
        except Exception:
            return None

    def _search_items(self, attributes: dict[str, str]) -> tuple[list[str], list[str]]:
        assert self._glib is not None
        unlocked, locked = self._dbus_call(
            _SECRET_SERVICE_PATH,
            _SECRET_SERVICE_IFACE,
            "SearchItems",
            self._glib.Variant("(a{ss})", (attributes,)),
            "(aoao)",
        )
        return [str(p) for p in (unlocked or [])], [str(p) for p in (locked or [])]

    def _item_bucket(self, item_path: str, hint_bucket: str) -> str:
        if hint_bucket and hint_bucket != "generic":
            return hint_bucket
        assert self._glib is not None
        attrs: dict[str, str] = {}
        label = ""
        try:
            raw_attrs = self._dbus_call(
                item_path,
                _DBUS_PROPERTIES_IFACE,
                "Get",
                self._glib.Variant("(ss)", (_SECRET_ITEM_IFACE, "Attributes")),
                "(v)",
            )[0]
            if isinstance(raw_attrs, dict):
                attrs = {str(k): str(v) for k, v in raw_attrs.items()}
        except Exception:
            pass
        try:
            raw_label = self._dbus_call(
                item_path,
                _DBUS_PROPERTIES_IFACE,
                "Get",
                self._glib.Variant("(ss)", (_SECRET_ITEM_IFACE, "Label")),
                "(v)",
            )[0]
            if isinstance(raw_label, str):
                label = raw_label
        except Exception:
            pass
        return _classify_secret_service_bucket(attrs, label)

    def _unlock_foreground(self, paths: list[str]) -> bool:
        """Unlock locked Secret Service objects during a foreground run, bounded by timeout_ms."""
        if self.background or not paths or self._bus is None or self._glib is None:
            return False
        if time.monotonic() >= self._deadline:
            return False
        try:
            unlocked_now, prompt_path = self._dbus_call(
                _SECRET_SERVICE_PATH,
                _SECRET_SERVICE_IFACE,
                "Unlock",
                self._glib.Variant("(ao)", (paths,)),
                "(aoo)",
            )
        except Exception:
            return False

        prompt_str = str(prompt_path or "")
        if not prompt_str or prompt_str == "/":
            return bool(unlocked_now)

        remaining_ms = self._remaining_ms()
        if remaining_ms <= 0:
            return False

        # Subscribe to Completed BEFORE calling Prompt() so a fast unlock cannot race ahead.
        completed = {"done": False, "dismissed": True}
        loop = self._glib.MainLoop()

        def _on_completed(
            _conn: Any,
            _sender: Any,
            _obj_path: Any,
            _iface: Any,
            _signal: Any,
            params: Any,
        ) -> None:
            try:
                unpacked = params.unpack()
                completed["dismissed"] = bool(unpacked[0])
            except Exception:
                completed["dismissed"] = True
            completed["done"] = True
            loop.quit()

        def _on_timeout() -> bool:
            loop.quit()
            return False

        sub_id = self._bus.signal_subscribe(
            _SECRET_SERVICE_BUS,
            _SECRET_PROMPT_IFACE,
            "Completed",
            prompt_str,
            None,
            self._gio.DBusSignalFlags.NONE,
            _on_completed,
        )
        timeout_id = self._glib.timeout_add(remaining_ms, _on_timeout)
        try:
            self._dbus_call(
                prompt_str,
                _SECRET_PROMPT_IFACE,
                "Prompt",
                self._glib.Variant("(s)", ("",)),
                "()",
                timeout_ms=remaining_ms,
            )
            if not completed["done"]:
                loop.run()
        except Exception:
            return False
        finally:
            try:
                self._bus.signal_unsubscribe(sub_id)
            except Exception:
                pass
            try:
                self._glib.source_remove(timeout_id)
            except Exception:
                pass
        return completed["done"] and not completed["dismissed"]

    def safe_storage_passwords(self) -> dict[str, list[bytes]]:
        found = _empty_safe_storage()
        if not self._session_path or self._glib is None:
            return found
        if self.background and self.status in ("wallet-locked", "wallet-state-unknown"):
            return found

        unlocked_buckets: dict[str, str] = {}
        locked_buckets: dict[str, str] = {}

        def _collect_search() -> None:
            queries: list[tuple[str, dict[str, str]]] = [
                ("generic", {"xdg:schema": _CHROME_LIBSECRET_SCHEMA}),
                *[(bucket, {"application": app}) for bucket, app in _SECRET_SERVICE_APP_QUERIES],
            ]
            for hint_bucket, attrs in queries:
                if time.monotonic() >= self._deadline:
                    break
                try:
                    unlocked, locked = self._search_items(attrs)
                except Exception:
                    continue
                for path in unlocked:
                    if path not in unlocked_buckets or unlocked_buckets[path] == "generic":
                        unlocked_buckets[path] = hint_bucket
                for path in locked:
                    if path not in locked_buckets or locked_buckets[path] == "generic":
                        locked_buckets[path] = hint_bucket

        _collect_search()

        if not self.background and (locked_buckets or (self._default_locked is True and not unlocked_buckets)):
            targets = list(locked_buckets.keys()) if locked_buckets else [_SECRET_DEFAULT_COLLECTION]
            if self._unlock_foreground(targets):
                unlocked_buckets.clear()
                locked_buckets.clear()
                _collect_search()
                self._default_locked = False
                self.locked = False
                self.status = "ok"
            elif not unlocked_buckets:
                self.status = "wallet-locked"
                self.locked = True
                self.message = "Secret Service keyring remained locked"
                return found

        if not unlocked_buckets:
            if locked_buckets and self.background:
                self.status = "wallet-locked"
                self.locked = True
                self.message = "Secret Service keyring is locked; background refresh skipped credential access"
            return found

        item_paths = list(unlocked_buckets.keys())
        try:
            secrets_map = self._dbus_call(
                _SECRET_SERVICE_PATH,
                _SECRET_SERVICE_IFACE,
                "GetSecrets",
                self._glib.Variant("(aoo)", (item_paths, self._session_path)),
                "(a{o(oayays)})",
            )[0]
        except Exception:
            return found

        if not isinstance(secrets_map, dict):
            return found

        for item_path, secret_tuple in secrets_map.items():
            if not isinstance(secret_tuple, (tuple, list)) or len(secret_tuple) < 3:
                continue
            secret_bytes = _normalize_secret_bytes(secret_tuple[2])
            if not secret_bytes:
                continue
            bucket = self._item_bucket(str(item_path), unlocked_buckets.get(str(item_path), "generic"))
            _add_safe_storage_password(found, bucket, secret_bytes)

        return found

    def diagnostics(self, passwords: dict[str, list[bytes]] | None = None) -> dict[str, Any]:
        return {
            "available": self.available,
            "service": self.service,
            "wallet": self.wallet,
            "status": self.status,
            "locked": self.locked,
            "background": self.background,
            "message": scrub_credentials(self.message),
            "missingDependency": self.missing_dependency,
            "safeStorageKeys": {key: len(value) for key, value in (passwords or {}).items()},
        }


class _SecretServiceCliClient:
    """busctl-gated secret-tool CLI fallback when PyGObject is unavailable."""

    def __init__(self, timeout_ms: int = 3000, background: bool = False) -> None:
        self.timeout_ms = max(200, int(timeout_ms))
        self.background = background
        self.service = ""
        self.wallet = ""
        self.status = "unavailable"
        self.message = "Secret Service CLI fallback unavailable"
        self.locked = False
        self.missing_dependency = ""
        self._busctl = shutil.which("busctl")
        self._secret_tool = shutil.which("secret-tool")
        self._deadline = time.monotonic() + (self.timeout_ms / 1000.0)
        self._connect()

    @property
    def available(self) -> bool:
        return self.status == "ok" and bool(self._secret_tool)

    def close(self) -> None:
        return None

    def __enter__(self) -> "_SecretServiceCliClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _remaining_seconds(self) -> float:
        return max(0.0, self._deadline - time.monotonic())

    def _check_locked_via_busctl(self) -> str:
        """Returns 'unlocked', 'locked', 'absent', or 'unknown'."""
        if not self._busctl:
            return "unknown"
        remaining = self._remaining_seconds()
        if remaining <= 0.05:
            return "unknown"
        busctl_timeout = max(1, int(min(remaining, 2.0)))
        try:
            proc = subprocess.run(
                [
                    self._busctl,
                    "--user",
                    f"--timeout={busctl_timeout}",
                    "get-property",
                    _SECRET_SERVICE_BUS,
                    _SECRET_DEFAULT_COLLECTION,
                    _SECRET_COLLECTION_IFACE,
                    "Locked",
                ],
                capture_output=True,
                timeout=max(0.2, min(remaining, 3.0)),
            )
        except Exception:
            return "unknown"

        if proc.returncode != 0:
            err_lower = proc.stderr.decode("utf-8", "replace").lower()
            if any(marker in err_lower for marker in _BUSCTL_DAEMON_ABSENT_MARKERS):
                return "absent"
            return "unknown"

        tokens = proc.stdout.decode("utf-8", "replace").strip().split()
        if tokens == ["b", "false"]:
            return "unlocked"
        if tokens == ["b", "true"]:
            return "locked"
        return "unknown"

    def _connect(self) -> None:
        if not self._secret_tool:
            self.status = "unavailable"
            self.message = "PyGObject and secret-tool are unavailable"
            self.missing_dependency = "PyGObject"
            return

        if self.background:
            # Never invoke secret-tool in background unless busctl proves the collection is unlocked.
            state = self._check_locked_via_busctl()
            if state == "absent":
                self.status = "unavailable"
                self.message = "No Secret Service daemon responded"
                self.missing_dependency = "PyGObject"
                return
            if state == "locked":
                self.service = _SECRET_SERVICE_BUS
                self.wallet = "default"
                self.status = "wallet-locked"
                self.locked = True
                self.message = "Desktop keyring is locked; background refresh skipped credential access"
                return
            if state != "unlocked":
                self.service = _SECRET_SERVICE_BUS
                self.wallet = "default"
                self.status = "wallet-state-unknown"
                self.locked = True
                self.message = "Desktop keyring lock state could not be checked during background refresh"
                return
        elif self._busctl:
            state = self._check_locked_via_busctl()
            if state == "absent":
                self.status = "unavailable"
                self.message = "No Secret Service daemon responded"
                self.missing_dependency = "PyGObject"
                return

        self.service = _SECRET_SERVICE_BUS
        self.wallet = "default"
        self.status = "ok"
        self.locked = False
        self.message = "Secret Service CLI ready"

    def safe_storage_passwords(self) -> dict[str, list[bytes]]:
        found = _empty_safe_storage()
        if not self.available or not self._secret_tool:
            return found
        for bucket, app in _CLI_APP_QUERIES:
            remaining = self._remaining_seconds()
            if remaining <= 0.05:
                break
            try:
                proc = subprocess.run(
                    [self._secret_tool, "lookup", "application", app],
                    capture_output=True,
                    timeout=remaining,
                )
            except Exception:
                continue
            if proc.returncode != 0 or not proc.stdout:
                continue
            secret_bytes = proc.stdout.strip(b"\r\n").rstrip(b"\x00")
            _add_safe_storage_password(found, bucket, secret_bytes)
        return found

    def diagnostics(self, passwords: dict[str, list[bytes]] | None = None) -> dict[str, Any]:
        return {
            "available": self.available,
            "service": self.service,
            "wallet": self.wallet,
            "status": self.status,
            "locked": self.locked,
            "background": self.background,
            "message": scrub_credentials(self.message),
            "missingDependency": self.missing_dependency,
            "safeStorageKeys": {key: len(value) for key, value in (passwords or {}).items()},
        }


class KeyringClient:
    """Unified Linux keyring facade over KWallet, Gio Secret Service, and busctl-gated CLI fallback."""

    def __init__(self, timeout_ms: int = 3000, background: bool = False) -> None:
        self.timeout_ms = max(200, int(timeout_ms))
        self.background = background
        self.service = ""
        self.path = ""
        self.wallet = ""
        self.status = "unavailable"
        self.message = "No desktop keyring available"
        self.locked = False
        self.missing_dependency = ""
        self.backend = ""
        self._kwallet: KWalletClient | None = None
        self._secret_service: _SecretServiceGioClient | None = None
        self._cli: _SecretServiceCliClient | None = None
        self._connect()

    @property
    def available(self) -> bool:
        return (
            (self._kwallet is not None and self._kwallet.available)
            or (self._secret_service is not None and self._secret_service.available)
            or (self._cli is not None and self._cli.available)
        )

    def close(self) -> None:
        for client in (self._kwallet, self._secret_service, self._cli):
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def __enter__(self) -> "KeyringClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def _connect(self) -> None:
        kwallet = KWalletClient(timeout_ms=self.timeout_ms, background=self.background)
        self._kwallet = kwallet

        if kwallet.missing_dependency == "PyGObject":
            # PyGObject is absent: fall back to the busctl-gated secret-tool CLI path.
            cli = _SecretServiceCliClient(timeout_ms=self.timeout_ms, background=self.background)
            self._cli = cli
            self.service = cli.service
            self.wallet = cli.wallet
            self.status = cli.status
            self.locked = cli.locked
            self.message = cli.message
            self.missing_dependency = cli.missing_dependency
            self.backend = "secret-service-cli" if cli.status != "unavailable" else ""
            return

        secret_service = _SecretServiceGioClient(timeout_ms=self.timeout_ms, background=self.background)
        self._secret_service = secret_service
        self._sync_status()

    def _sync_status(self) -> None:
        kw = self._kwallet
        ss = self._secret_service

        kw_ok = kw is not None and kw.available
        ss_ok = ss is not None and ss.available

        if kw_ok and ss_ok:
            assert kw is not None
            self.backend = "kwallet+secret-service"
            self.service = kw.service
            self.path = kw.path
            self.wallet = kw.wallet
            self.status = "ok"
            self.locked = False
            self.missing_dependency = ""
            self.message = "KWallet and Secret Service opened"
            return

        if kw_ok:
            assert kw is not None
            self.backend = "kwallet"
            self.service = kw.service
            self.path = kw.path
            self.wallet = kw.wallet
            self.status = "ok"
            self.locked = False
            self.missing_dependency = ""
            self.message = kw.message
            return

        if ss_ok:
            assert ss is not None
            self.backend = "secret-service"
            self.service = ss.service
            self.path = _SECRET_SERVICE_PATH
            self.wallet = ss.wallet
            self.status = "ok"
            self.locked = False
            self.missing_dependency = ""
            self.message = ss.message
            return

        # Neither backend opened cleanly — surface locked / unknown states with priority.
        for candidate_status in ("wallet-locked", "wallet-state-unknown"):
            if kw is not None and kw.status == candidate_status:
                self.backend = "kwallet"
                self.service = kw.service
                self.path = kw.path
                self.wallet = kw.wallet
                self.status = kw.status
                self.locked = True
                self.missing_dependency = ""
                self.message = kw.message
                return
            if ss is not None and ss.status == candidate_status:
                self.backend = "secret-service"
                self.service = ss.service
                self.path = _SECRET_SERVICE_PATH
                self.wallet = ss.wallet
                self.status = ss.status
                self.locked = True
                self.missing_dependency = ""
                self.message = ss.message
                return

        self.backend = ""
        self.service = ""
        self.path = ""
        self.wallet = ""
        self.status = "unavailable"
        self.locked = False
        self.missing_dependency = ""
        self.message = "No enabled KWallet or Secret Service responded"

    def safe_storage_passwords(self, families: set[str] | None = None) -> dict[str, list[bytes]]:
        if self._cli is not None:
            return self._cli.safe_storage_passwords()

        parts: list[dict[str, list[bytes]]] = []
        if self._kwallet is not None and self._kwallet.available:
            parts.append(self._kwallet.safe_storage_passwords(families=families))
        if self._secret_service is not None and self._secret_service.available:
            parts.append(self._secret_service.safe_storage_passwords())
            # Secret Service may discover locked items during SearchItems in background/foreground.
            self._sync_status()
        return _merge_safe_storage(*parts)

    def diagnostics(self, passwords: dict[str, list[bytes]] | None = None) -> dict[str, Any]:
        backends: dict[str, Any] = {}
        if self._kwallet is not None:
            backends["kwallet"] = self._kwallet.diagnostics()
        if self._secret_service is not None:
            backends["secretService"] = self._secret_service.diagnostics()
        elif self._cli is not None:
            backends["secretServiceCli"] = self._cli.diagnostics()
        return {
            "available": self.available,
            "service": self.service,
            "wallet": self.wallet,
            "status": self.status,
            "locked": self.locked,
            "background": self.background,
            "message": scrub_credentials(self.message),
            "missingDependency": self.missing_dependency,
            "backend": self.backend,
            "backends": backends,
            "safeStorageKeys": {key: len(value) for key, value in (passwords or {}).items()},
        }
