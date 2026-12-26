import ssl


class CertPinError(ssl.SSLError):
    """Raised when the loopback HTTPS peer certificate does not match the pin."""


def fetch_from_daemon(https_port, http_port, csrf_token, transport):
    """Query the local Antigravity daemon endpoint for usage metadata.

    transport provides:
      - https_post(port, csrf_token, pinned=True) -> dict (may raise CertPinError)
      - http_post(port, csrf_token) -> dict
    """
    if https_port:
        return transport.https_post(https_port, csrf_token, pinned=True)
    if http_port:
        return transport.http_post(http_port, csrf_token)
    return {"ok": False, "error": "no daemon endpoint available"}
