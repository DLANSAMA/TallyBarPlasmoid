"""The codex handshake reports the widget version stamped into metadata.json."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import providers.codex as codex_mod

_METADATA = Path(codex_mod.__file__).resolve().parents[3] / "metadata.json"


@pytest.fixture(autouse=True)
def _fresh_version_cache():
    codex_mod.widget_version.cache_clear()
    yield
    codex_mod.widget_version.cache_clear()


def test_widget_version_is_the_metadata_version():
    expected = json.loads(_METADATA.read_text(encoding="utf-8"))["KPlugin"]["Version"]
    assert codex_mod.widget_version() == expected


@pytest.mark.parametrize("content", [None, "not json", "{}", '{"KPlugin": {"Version": 5}}'])
def test_widget_version_is_never_fatal(tmp_path, content):
    path = tmp_path / "metadata.json"
    if content is not None:
        path.write_text(content)
    with patch.object(codex_mod, "_METADATA_PATH", path):
        assert codex_mod.widget_version() == "unknown"


def test_widget_version_is_read_once(tmp_path):
    path = tmp_path / "metadata.json"
    path.write_text('{"KPlugin": {"Version": "9.9.9"}}')
    with patch.object(codex_mod, "_METADATA_PATH", path):
        assert codex_mod.widget_version() == "9.9.9"
        path.write_text('{"KPlugin": {"Version": "1.0.0"}}')
        assert codex_mod.widget_version() == "9.9.9"


@pytest.mark.asyncio
async def test_codex_handshake_sends_the_widget_version():
    sent = []

    class Child:
        async def request(self, method, params=None, timeout=0.0):
            sent.append((method, params))
            return {"result": {}}

        def notify(self, method, params=None):
            pass

        async def drain(self):
            pass

        async def terminate(self):
            pass

    async def _start(codex, argv):
        return Child()

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_start), \
         patch.object(codex_mod, "widget_version", return_value="7.7.7"):
        await codex_mod.run_codex_rpc(timeout=2.0)
    init = next(p for m, p in sent if m == "initialize")
    assert init["clientInfo"]["version"] == "7.7.7"
