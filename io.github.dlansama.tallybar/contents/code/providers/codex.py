"""Codex / OpenAI provider: cookie API and `codex` CLI JSON-RPC."""
from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import shutil
from pathlib import Path
from typing import Any

from accounting import (
    codex_credit_balance,
    codex_rate_limit_rows,
    missing_cookie_provider,
)
from cookies import BrowserCookie, cookiejar_for_domains, has_session_cookies
from http_helpers import http_json_async
from parsers import (
    as_dict,
    extract_limits_from_json,
    normalize_tier,
    sanitize_terminal_text,
)


_METADATA_PATH = Path(__file__).resolve().parents[3] / "metadata.json"


@functools.lru_cache(maxsize=1)
def widget_version() -> str:
    """The installed widget's version: the release stamp lives in metadata.json, so reading
    it there keeps this in step with the tag. Never fatal: "unknown" when unreadable."""
    try:
        version = json.loads(_METADATA_PATH.read_text(encoding="utf-8"))["KPlugin"]["Version"]
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"
    return version if isinstance(version, str) and version else "unknown"


OPENAI_COOKIE_DOMAINS = ("chatgpt.com", "openai.com")
# ChatGPT plan ids from the codex CLI's plan schema whose keyword-ladder reading is wrong
# ("edu_plus" is not Plus, "prolite" is not Pro) or unreadable once title-cased.
CODEX_PLAN_NAMES = {
    "prolite": "Pro Lite",
    "go": "Go",
    "free_workspace": "Free",
    "business": "Business",
    "self_serve_business_usage_based": "Business",
    "enterprise_cbp_usage_based": "Enterprise",
    "enterprise_cbp_automation": "Enterprise",
    "edu": "Edu",
    "education": "Edu",
    "edu_plus": "Edu Plus",
    "edu_pro": "Edu Pro",
    "k12": "K-12",
    "finserv": "Financial Services",
    "hc": "Healthcare",
}


def codex_plan_name(plan_type: str) -> str:
    """Display name for a ChatGPT planType id; an unknown one keeps its words title-cased."""
    cleaned = sanitize_terminal_text(plan_type)
    key = cleaned.lower().replace("-", "_")
    return (CODEX_PLAN_NAMES.get(key) or normalize_tier(key)
            or key.replace("_", " ").title())
# A malformed stream can't grow the RPC read buffer past _RPC_BUFFER_CAP chars; on overflow
# the newest _RPC_BUFFER_KEEP are kept.
_RPC_BUFFER_CAP = 16_000_000
_RPC_BUFFER_KEEP = 4_000_000
OPENAI_ACCOUNT_CHECK_URL = "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27"




async def run_openai_cookie_api(
    cookies: list[BrowserCookie],
    timeout: float,
    pinned_store: tuple[str, str] | None = None,
    preferred_profile: str | None = None,
) -> dict[str, Any]:
    domains = OPENAI_COOKIE_DOMAINS
    if not has_session_cookies(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
    ):
        return missing_cookie_provider("Codex", "browser")
    jar = cookiejar_for_domains(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
    )
    try:
        status, data = await http_json_async(
            OPENAI_ACCOUNT_CHECK_URL,
            jar,
            timeout,
        )
    except Exception as exc:
        import urllib.error
        is_timeout = isinstance(exc, TimeoutError)
        if not is_timeout and isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError):
            is_timeout = True
        return {
            "label": "Codex",
            "status": "timeout" if is_timeout else "api-error",
            "source": "browser-api",
            "message": "Codex request timed out" if is_timeout else "Couldn't reach Codex",
            "messageKey": "timeout" if is_timeout else "unreachable",
            "limits": [],
        }
    if status == 401 or status == 403:
        return {
            "label": "Codex",
            "status": "unauthorized",
            "source": "browser-api",
            "message": "ChatGPT session expired — sign in to chatgpt.com in your browser",
            "messageKey": "unauthorized",
            "limits": [],
        }
    if status < 200 or status >= 300:
        return {
            "label": "Codex",
            "status": "api-error",
            "source": "browser-api",
            "message": "Codex usage service is temporarily unavailable",
            "messageKey": "service-unavailable",
            "limits": [],
        }
    limits = extract_limits_from_json(data)
    out: dict[str, Any] = {
        "label": "Codex",
        "status": "ok" if limits else "api-empty",
        "source": "browser-api",
        "message": "Read Codex usage" if limits else "Codex didn't return any usage limits",
        "limits": limits,
    }
    if not limits:
        out["messageKey"] = "no-usage-limits"
    return out




class JsonRpcChild:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.next_id = 1
        self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.stderr_tail: list[str] = []
        self.stdout_task = asyncio.create_task(self._read_stdout())
        self.stderr_task = asyncio.create_task(self._read_stderr())

    @classmethod
    async def start(cls, executable: str, arguments: list[str]) -> JsonRpcChild:
        process = await asyncio.create_subprocess_exec(
            executable,
            *arguments,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return cls(process)

    async def _read_stdout(self) -> None:
        decoder = json.JSONDecoder()
        buffer = ""
        try:
            assert self.process.stdout is not None
            while True:
                chunk = await self.process.stdout.read(4096)
                if not chunk:
                    break
                buffer += chunk.decode("utf-8", errors="replace")
                if len(buffer) > _RPC_BUFFER_CAP:
                    buffer = buffer[-_RPC_BUFFER_KEEP:]
                    # A blind tail-slice can cut mid-message, leaving an undecodable
                    # partial at the head that raw_decode fails on forever (the parser then
                    # never recovers and the RPC hangs until timeout). Messages are newline-
                    # delimited (see _write), so realign to the next message boundary; if the
                    # 4MB tail holds no newline at all, drop it rather than spin on garbage.
                    nl = buffer.find("\n")
                    buffer = buffer[nl + 1:] if nl != -1 else ""

                while buffer:
                    buffer = buffer.lstrip()
                    if not buffer:
                        break
                    try:
                        message, index = decoder.raw_decode(buffer)
                        buffer = buffer[index:]
                    except json.JSONDecodeError:
                        break
                        
                    if isinstance(message, dict):
                        message_id = message.get("id")
                        if isinstance(message_id, int):
                            future = self.pending.pop(message_id, None)
                            if future and not future.done():
                                future.set_result(message)
        except Exception as exc:
            self._fail_pending(exc)
        finally:
            self._fail_pending(RuntimeError("JSON-RPC child stdout closed"))

    async def _read_stderr(self) -> None:
        # Read fixed-size chunks and split on newlines ourselves rather than
        # StreamReader.readline() — a child that emits a long burst without a newline makes
        # readline raise LimitOverrunError (default 64 KiB stream limit) and kills the reader,
        # losing all subsequent stderr. Chunked reads keep a bounded working buffer and keep
        # draining. stderr is diagnostic only (last 8 lines), so chunk boundaries don't matter.
        try:
            assert self.process.stderr is not None
            buffer = ""
            while True:
                chunk = await self.process.stderr.read(4096)
                if not chunk:
                    break
                buffer += chunk.decode("utf-8", errors="replace")
                if len(buffer) > 65536:
                    buffer = buffer[-65536:]
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    self.stderr_tail.append(line.strip())
                    self.stderr_tail = self.stderr_tail[-8:]
            tail = buffer.strip()
            if tail:
                self.stderr_tail.append(tail)
                self.stderr_tail = self.stderr_tail[-8:]
        except Exception:
            pass

    def _fail_pending(self, exc: Exception) -> None:
        for future in list(self.pending.values()):
            if not future.done():
                future.set_exception(exc)
        self.pending.clear()

    async def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 5.0) -> dict[str, Any]:
        message_id = self.next_id
        self.next_id += 1
        payload: dict[str, Any] = {"id": message_id, "method": method}
        if params is not None:
            payload["params"] = params
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self.pending[message_id] = future
        self._write(payload)
        await self.drain()
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except Exception:
            self.pending.pop(message_id, None)
            raise

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)

    def _write(self, payload: dict[str, Any]) -> None:
        if self.process.stdin is None or self.process.stdin.is_closing():
            raise RuntimeError("JSON-RPC child stdin is closed")
        self.process.stdin.write(json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n")

    async def drain(self) -> None:
        if self.process.stdin is not None and not self.process.stdin.is_closing():
            await self.process.stdin.drain()

    async def terminate(self) -> None:
        self._fail_pending(RuntimeError("JSON-RPC child terminated"))
        for task in (self.stdout_task, self.stderr_task):
            task.cancel()
        if self.process.returncode is None:
            # Suppress OSError (not just ProcessLookupError): terminate()/kill()
            # run in run_codex_rpc's finally, so a PermissionError/EPERM here must
            # not mask the real result/exception. ProcessLookupError ⊂ OSError.
            with contextlib.suppress(OSError):
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=1.0)
            except TimeoutError:
                with contextlib.suppress(OSError):
                    self.process.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.process.wait(), timeout=1.0)
        for task in (self.stdout_task, self.stderr_task):
            with contextlib.suppress(asyncio.CancelledError):
                await task


def _codex_rpc_error_message(error: Any) -> str:
    if isinstance(error, dict):
        msg = error.get("message")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
        return json.dumps(error)[:160]
    return str(error)


_CODEX_RPC_UNAUTH_HINTS = (
    "unauthenticated",
    "unauthorized",
    "not logged in",
    "not authenticated",
    "log in",
    "sign in",
    "authentication required",
    "401",
)


def _codex_rpc_looks_unauthenticated(text: str) -> bool:
    lowered = text.lower()
    return any(hint in lowered for hint in _CODEX_RPC_UNAUTH_HINTS)


CODEX_NOT_INSTALLED = "Codex CLI not installed — install it, then run codex login."
CODEX_SIGNED_OUT = "Not signed in to Codex — run codex login in a terminal."
CODEX_API_KEY_SIGN_IN = ("Codex is signed in with an API key, which has no plan limits"
                         " — run codex login in a terminal to sign in with ChatGPT.")
# app-server's answer to account/rateLimits/read under API-key sign-in; signed out it says
# "codex account authentication required …" instead. → tests/test_providers.py::test_codex_rpc_api_key_sign_in_says_use_chatgpt
_CODEX_RPC_NEEDS_CHATGPT = "chatgpt authentication required"

CODEX_APP_SERVER_ARGS = ["-s", "read-only", "-a", "never", "app-server"]


async def run_codex_rpc(timeout: float) -> dict[str, Any]:
    codex = shutil.which("codex")
    result: dict[str, Any] = {
        "label": "Codex",
        "status": "missing-cli",
        "source": "json-rpc",
        "message": CODEX_NOT_INSTALLED,
        "messageKey": "codex-not-installed",
        "limits": [],
    }
    if not codex:
        return result

    child: JsonRpcChild | None = None
    try:
        # Newer codex builds accept only on-request/never for -a and exit on anything else;
        # reading rate limits never asks for an approval. → tests/test_providers.py::test_codex_rpc_launch_flags_are_accepted_by_the_installed_codex
        child = await JsonRpcChild.start(codex, CODEX_APP_SERVER_ARGS)
        deadline = asyncio.get_running_loop().time() + timeout

        def remaining() -> float:
            return max(0.1, deadline - asyncio.get_running_loop().time())

        await child.request(
            "initialize",
            {"clientInfo": {"name": "tallybar-plasma", "version": widget_version()}},
            timeout=remaining(),
        )
        child.notify("initialized")
        await child.drain()
        message = await child.request("account/rateLimits/read", timeout=remaining())
        rpc_error = message.get("error") if isinstance(message, dict) else None
        if rpc_error is not None:
            error_text = _codex_rpc_error_message(rpc_error)
            if _CODEX_RPC_NEEDS_CHATGPT in error_text.lower():
                result.update(
                    status="unauthorized",
                    message=CODEX_API_KEY_SIGN_IN,
                    messageKey="codex-api-key-sign-in",
                    signInHint="terminal",
                )
                return result
            if _codex_rpc_looks_unauthenticated(error_text):
                result.update(
                    status="unauthorized",
                    message=CODEX_SIGNED_OUT,
                    messageKey="codex-signed-out",
                    signInHint="terminal",
                )
                return result
            result.update(
                status="api-error",
                message="Couldn't read usage from Codex CLI",
                messageKey="codex-cli-error",
            )
            return result
        account_result = as_dict(message.get("result"))
        rate_limits = as_dict(account_result.get("rateLimits"))
        limits = codex_rate_limit_rows(rate_limits, account_result.get("rateLimitsByLimitId"))
        tier = ""
        # planType is nested INSIDE rateLimits on the live app-server payload,
        # not at the top level of the result. Check both.
        plan_type = (
            account_result.get("planType")
            or account_result.get("plan_type")
            or account_result.get("plan")
            or rate_limits.get("planType")
            or rate_limits.get("plan_type")
        )
        if isinstance(plan_type, str) and plan_type:
            tier = codex_plan_name(plan_type)

        provider: dict[str, Any] = {
            "label": "Codex",
            "status": "ok" if limits else "api-empty",
            "source": "codex-json-rpc",
            "message": "Read Codex usage" if limits else "Codex didn't return any usage limits",
            "limits": limits,
            "tier": tier,
        }
        if not limits:
            provider["messageKey"] = "no-usage-limits"
        credits = codex_credit_balance(rate_limits)
        if credits is not None:
            provider["creditBalance"] = credits
        return provider
    except TimeoutError:
        result.update(status="timeout", message="Codex request timed out", messageKey="timeout")
        return result
    except Exception:
        result.update(status="api-error", message="Couldn't reach Codex CLI", messageKey="codex-cli-unreachable")
        return result
    finally:
        if child is not None:
            await child.terminate()



