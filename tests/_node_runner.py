"""Persistent Node.js worker for JS helper and parity tests.

Spawning ``node -e`` per assertion costs ~50 ms of V8 startup each across hundreds of
calls. One long-lived worker per pytest process executes the same CommonJS modules over
newline-delimited JSON in <0.2 ms per call while preserving ``process.argv`` and
``console.log`` semantics.
"""
from __future__ import annotations

import atexit
import json
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

_WORKER_JS = r"""
const readline = require("readline");
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
const mods = new Map();

function loadMod(p) {
    let m = mods.get(p);
    if (!m) {
        m = require(p);
        mods.set(p, m);
    }
    return m;
}

rl.on("line", (line) => {
    if (!line) return;
    let req;
    try {
        req = JSON.parse(line);
    } catch (e) {
        process.stdout.write(JSON.stringify({ ok: false, error: String(e) }) + "\n");
        return;
    }
    try {
        if (req.op === "call") {
            const m = loadMod(req.module);
            const res = m[req.fn].apply(null, req.args);
            process.stdout.write(JSON.stringify({ id: req.id, ok: true, result: res }) + "\n");
        } else if (req.op === "eval") {
            const logs = [];
            const fakeConsole = Object.assign({}, console, {
                log: (...a) => logs.push(a.map((x) => (typeof x === "string" ? x : String(x))).join(" ")),
            });
            const fakeProcess = Object.create(process, {
                argv: { value: ["node", ...(req.argv || [])], enumerable: true },
            });
            const mod = req.module ? loadMod(req.module) : undefined;
            if (req.bindName) {
                const fn = new Function("require", "process", "console", req.bindName, req.script);
                fn(require, fakeProcess, fakeConsole, mod);
            } else {
                const fn = new Function("require", "process", "console", req.script);
                fn(require, fakeProcess, fakeConsole);
            }
            process.stdout.write(JSON.stringify({ id: req.id, ok: true, stdout: logs.join("\n") }) + "\n");
        } else {
            process.stdout.write(JSON.stringify({ id: req.id, ok: false, error: "unknown op: " + req.op }) + "\n");
        }
    } catch (e) {
        process.stdout.write(JSON.stringify({ id: req.id, ok: false, error: (e && e.stack) || String(e) }) + "\n");
    }
});
""".strip()


class _NodeWorker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._node_path: str | None = shutil.which("node")
        self._next_id = 0

    @property
    def node_path(self) -> str | None:
        return self._node_path

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._node_path is None:
            pytest.skip("node not available")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            [self._node_path, "-e", _WORKER_JS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        return self._proc

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            framed = dict(payload, id=req_id)
            proc = self._ensure_started()
            assert proc.stdin is not None and proc.stdout is not None
            try:
                try:
                    proc.stdin.write(json.dumps(framed) + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                except BrokenPipeError:
                    self.close()
                    proc = self._ensure_started()
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(json.dumps(framed) + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
            except BaseException:
                # Discard any worker interrupted mid-request (e.g. SIGALRM / pytest-timeout)
                # so the next test never reads a stale response from this call.
                self.close()
                raise
            if not line:
                err = proc.stderr.read() if proc.stderr else ""
                self.close()
                raise RuntimeError(f"node worker exited unexpectedly: {err[-600:]}")
            resp = json.loads(line)
            if resp.get("id") != req_id:
                self.close()
                raise RuntimeError(f"node worker desynced: expected id={req_id}, got {resp.get('id')}")
            if not resp.get("ok"):
                raise RuntimeError(f"node worker error: {resp.get('error')}")
            return resp

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


_WORKER = _NodeWorker()
atexit.register(_WORKER.close)


def node_available() -> bool:
    return _WORKER.node_path is not None


def call_js(module: Path, fn_name: str, *args: Any, skip_reason: str = "node not available") -> Any:
    if _WORKER.node_path is None:
        pytest.skip(skip_reason)
    resp = _WORKER.request({
        "op": "call",
        "module": str(module.resolve()),
        "fn": fn_name,
        "args": list(args),
    })
    return resp.get("result")


def eval_js(
    script: str,
    *argv: str,
    module: Path | None = None,
    bind_name: str | None = None,
    skip_reason: str = "node not available",
) -> Any:
    if _WORKER.node_path is None:
        pytest.skip(skip_reason)
    resp = _WORKER.request({
        "op": "eval",
        "module": str(module.resolve()) if module is not None else None,
        "bindName": bind_name,
        "script": script,
        "argv": list(argv),
    })
    return json.loads(resp["stdout"])
