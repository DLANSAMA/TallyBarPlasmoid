"""OpenSSL EVP crypto primitives, KDE KWallet, and Freedesktop Secret Service D-Bus clients."""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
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

    def safe_storage_passwords(self) -> dict[str, list[bytes]]:
        found: dict[str, list[bytes]] = {
            "chrome": [],
            "chromium": [],
            "brave": [],
            "vivaldi": [],
            "opera": [],
            "antigravity": [],
            "electron": [],
            "generic": [],
        }
        folder_map = {
            "Chrome Keys": "chrome",
            "Chromium Keys": "chromium",
            "Brave Keys": "brave",
            "Vivaldi Keys": "vivaldi",
            "Opera Keys": "opera",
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


_SECRET_SERVICE_BUS = "org.freedesktop.secrets"
_SECRET_SERVICE_PATH = "/org/freedesktop/secrets"
_SECRET_SERVICE_IFACE = "org.freedesktop.Secret.Service"
_SECRET_SESSION_IFACE = "org.freedesktop.Secret.Session"
_SECRET_COLLECTION_IFACE = "org.freedesktop.Secret.Collection"
_SECRET_ITEM_IFACE = "org.freedesktop.Secret.Item"
_SECRET_PROMPT_IFACE = "org.freedesktop.Secret.Prompt"
_DBUS_PROPERTIES_IFACE = "org.freedesktop.DBus.Properties"
_DEFAULT_COLLECTION_PATH = "/org/freedesktop/secrets/aliases/default"
_CHROME_LIBSECRET_SCHEMA = "chrome_libsecret_os_crypt_password_v2"


def _empty_password_buckets() -> dict[str, list[bytes]]:
    return {
        "chrome": [],
        "chromium": [],
        "brave": [],
        "antigravity": [],
        "electron": [],
        "generic": [],
    }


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
        try:
            default_locked = bool(
                self._get_property(_DEFAULT_COLLECTION_PATH, _SECRET_COLLECTION_IFACE, "Locked")
            )
            if not default_locked:
                return ([_DEFAULT_COLLECTION_PATH], [])
            collection_paths.append(_DEFAULT_COLLECTION_PATH)
        except Exception:
            pass

        try:
            all_collections = self._get_property(_SECRET_SERVICE_PATH, _SECRET_SERVICE_IFACE, "Collections")
            for path in all_collections or []:
                path_str = str(path)
                if path_str and path_str not in collection_paths:
                    collection_paths.append(path_str)
        except Exception:
            if not collection_paths:
                return None

        if not collection_paths:
            return ([], [])

        unlocked_cols: list[str] = []
        locked_cols: list[str] = []
        any_checked = False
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

        for raw_path in unlocked_items or []:
            item_path = str(raw_path)
            if not item_path:
                continue
            try:
                if bool(self._get_property(item_path, _SECRET_ITEM_IFACE, "Locked")):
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

        for item_path in readable_paths:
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

            try:
                secret_tuple = self._call(
                    item_path,
                    _SECRET_ITEM_IFACE,
                    "GetSecret",
                    self._glib.Variant("(o)", (self.session_path,)),
                    "((oayays))",
                )[0]
                secret_bytes = _secret_value_to_bytes(secret_tuple[2]) if len(secret_tuple) >= 3 else b""
            except Exception as exc:
                self.message = f"Secret Service secret read failed: {scrub_credentials(str(exc))}"
                continue

            if not secret_bytes:
                continue

            family = _classify_secret_service_family(attributes, label)
            if secret_bytes not in found[family]:
                found[family].append(secret_bytes)
            if secret_bytes not in found["generic"]:
                found["generic"].append(secret_bytes)

        return found
