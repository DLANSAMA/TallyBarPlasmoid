"""SHA-256 certificate pinning for self-signed loopback servers. Every check fails closed."""
from __future__ import annotations

import hashlib
import hmac
import mmap
import os
import ssl
from typing import Collection

_BEGIN = b"-----BEGIN CERTIFICATE-----"
_END = b"-----END CERTIFICATE-----"
_MAX_BLOCK = 16 * 1024


class CertPinError(ssl.SSLError):
    """Raised when a peer certificate is missing or does not match any pinned fingerprint."""


def fingerprint_sha256(der: bytes | None) -> str | None:
    """Lowercase hex SHA-256 of a DER certificate, or None when there is none."""
    if not der:
        return None
    return hashlib.sha256(der).hexdigest()


def verify_cert_fingerprint(peer_der: bytes | None, allowed: Collection[str]) -> str:
    """Return the matched fingerprint; raise CertPinError (ssl.SSLError) on no pin, no peer cert or no match."""
    if not allowed:
        raise CertPinError("no certificate pin available to verify against")
    actual = fingerprint_sha256(peer_der)
    if actual is None:
        raise CertPinError("no peer certificate to verify")
    matched = False
    for entry in allowed:
        try:
            if hmac.compare_digest(actual, entry):
                matched = True
        except TypeError:
            continue
    if not matched:
        raise CertPinError("peer certificate does not match any pinned fingerprint")
    return actual


def pem_cert_fingerprints_in_file(path: str | os.PathLike[str]) -> frozenset[str]:
    """SHA-256 of every PEM certificate block embedded in a file (e.g. an executable)."""
    found: set[str] = set()
    try:
        with open(path, "rb") as fh:
            if os.fstat(fh.fileno()).st_size == 0:
                return frozenset()
            with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                pos = mm.find(_BEGIN)
                while pos != -1:
                    end = mm.find(_END, pos)
                    if end == -1:
                        break
                    stop = end + len(_END)
                    if stop - pos <= _MAX_BLOCK:
                        try:
                            pem = mm[pos:stop].decode("ascii")
                            found.add(hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest())
                        except (UnicodeDecodeError, ValueError):
                            pass
                    pos = mm.find(_BEGIN, pos + len(_BEGIN))
    except (OSError, ValueError):
        return frozenset(found)
    return frozenset(found)
