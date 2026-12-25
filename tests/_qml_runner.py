"""Persistent ``qml6 tools/preview/probe.qml`` server for offscreen QML state probes.

Cold-starting ``qml6`` + QtQuick + PlasmaCore + Kirigami costs ~2 s per invocation.
One persistent ``probe.qml -- server=http://127.0.0.1:<port>`` process per pytest worker
reuses the warm QML engine and resets ``Loader.source`` between jobs so each test still
gets a fresh component instance with zero state bleed.
"""
from __future__ import annotations

import atexit
import json
import os
import queue
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load_shot_env() -> dict[str, str]:
    mk = (REPO / "Makefile").read_text(encoding="utf-8")
    qml_env = re.search(r"^QML_ENV := (.+)$", mk, re.M).group(1)
    shot = re.search(r"^SHOT_ENV := ((?:.*\\\n)*.*)$", mk, re.M).group(1)
    shot = shot.replace("\\\n", " ").replace("$(QML_ENV)", qml_env).replace("$(CURDIR)", str(REPO))
    return dict(tok.split("=", 1) for tok in shot.split())


class _QmlProbeServer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._job_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._result_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stderr_lock = threading.Lock()
        self._stderr_lines: list[str] = []
        self._done_events: dict[int, threading.Event] = {}
        self._next_id = 0
        self._unavailable_reason: str | None = None
        self._shot_env: dict[str, str] | None = None

    def _start(self) -> None:
        qml6 = shutil.which("qml6")
        if qml6 is None or os.environ.get("CI"):
            pytest.skip("qml6/QtQuick not available; probe skipped")
        if self._unavailable_reason is not None:
            pytest.skip(self._unavailable_reason)
        if self._proc is not None and self._proc.poll() is None:
            return

        self.close()
        self._job_q = queue.Queue()
        self._result_q = queue.Queue()
        self._stderr_lines = []
        self._done_events = {}

        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path != "/next":
                    self.send_error(404)
                    return
                try:
                    job = outer._job_q.get(timeout=300)
                except queue.Empty:
                    job = {"quit": True}
                body = json.dumps(job).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                if self.path != "/result":
                    self.send_error(404)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    payload = {"ok": False, "error": f"invalid JSON from probe: {exc}"}
                outer._result_q.put(payload)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        port = server.server_address[1]
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        if self._shot_env is None:
            self._shot_env = _load_shot_env()
        env = dict(os.environ, **self._shot_env)

        proc = subprocess.Popen(
            [qml6, "tools/preview/probe.qml", "--", f"server=http://127.0.0.1:{port}"],
            cwd=REPO,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stripped = line.rstrip("\n")
                m = re.search(r"PROBE_DONE (\d+)$", stripped)
                if m:
                    ev = outer._done_events.get(int(m.group(1)))
                    if ev is not None:
                        ev.set()
                    continue
                with outer._stderr_lock:
                    outer._stderr_lines.append(stripped)

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()

        self._server = server
        self._server_thread = server_thread
        self._proc = proc
        self._stderr_thread = stderr_thread

    def run_probe(
        self,
        snap: dict[str, Any],
        exprs: list[str],
        *,
        provider: str = "claude",
        component: str = "FullRepresentation",
        settle_ms: int = 80,
        timeout: float = 25.0,
        **flags: Any,
    ) -> tuple[list[Any], str]:
        with self._lock:
            self._start()
            self._next_id += 1
            job_id = self._next_id
            done_ev = threading.Event()
            self._done_events[job_id] = done_ev
            with self._stderr_lock:
                self._stderr_lines.clear()

            job: dict[str, Any] = {
                "id": job_id,
                "snapshotData": snap,
                "provider": provider,
                "component": component,
                "expr": exprs,
                "settleMs": settle_ms,
                "flags": {k: str(v) for k, v in flags.items()},
            }
            self._job_q.put(job)

            proc = self._proc
            assert proc is not None
            deadline_step = 0.05
            waited = 0.0
            resp: dict[str, Any] | None = None
            try:
                while waited < timeout:
                    try:
                        candidate = self._result_q.get(timeout=deadline_step)
                        if candidate.get("id") == job_id:
                            resp = candidate
                            break
                    except queue.Empty:
                        waited += deadline_step
                        if proc.poll() is not None:
                            break
            except BaseException:
                self._done_events.pop(job_id, None)
                self.close()
                raise

            if resp is None:
                # Snapshot process liveness BEFORE close() terminates it so a hung probe
                # is reported as a failure instead of a sticky skip.
                exited = proc.poll() is not None
                done_ev.wait(timeout=0.2)
                with self._stderr_lock:
                    stderr_text = "\n".join(self._stderr_lines)
                self._done_events.pop(job_id, None)
                self.close()
                if exited and re.search(
                    r"Could not load the Qt platform plugin|is not installed|module \".*\" is not installed",
                    stderr_text,
                ):
                    self._unavailable_reason = f"probe unavailable here: {stderr_text[-200:]}"
                    pytest.skip(self._unavailable_reason)
                if exited:
                    pytest.fail(f"qml6 probe exited before responding:\n{stderr_text[-600:]}")
                pytest.fail(f"qml6 probe timed out after {timeout}s:\n{stderr_text[-600:]}")

            done_ev.wait(timeout=0.5)
            self._done_events.pop(job_id, None)
            with self._stderr_lock:
                stderr_text = "\n".join(self._stderr_lines)

            if not resp.get("ok"):
                err_msg = str(resp.get("error") or stderr_text[-400:])
                if "expression failed" in err_msg or "failed to load" in err_msg:
                    pytest.fail(f"probe: {err_msg}\n{stderr_text[-400:]}")
                pytest.fail(f"probe failed: {err_msg}")

            return resp["result"], stderr_text

    def close(self) -> None:
        proc = self._proc
        server = self._server
        self._proc = None
        self._server = None
        if proc is not None and proc.poll() is None:
            try:
                self._job_q.put_nowait({"quit": True})
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass


_SERVER = _QmlProbeServer()
atexit.register(_SERVER.close)


def run_probe(
    snap: dict[str, Any],
    exprs: list[str],
    *,
    provider: str = "claude",
    component: str = "FullRepresentation",
    settle_ms: int = 80,
    **flags: Any,
) -> tuple[list[Any], str]:
    return _SERVER.run_probe(
        snap,
        exprs,
        provider=provider,
        component=component,
        settle_ms=settle_ms,
        **flags,
    )
