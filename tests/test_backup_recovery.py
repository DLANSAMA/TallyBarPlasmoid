"""A damaged state file is replaced by its .bak mirror, so later loads and saves keep the data."""
import json

import backend
import io_helpers
import pytest


def _is_dict(data):
    return isinstance(data, dict)


@pytest.fixture
def config(tmp_path, monkeypatch):
    cfg = tmp_path / ".tallybar" / "config.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg)
    backend.update_config_values({"monthlyBudget": 50, "panelDisplayMode": "cost"})
    return cfg


@pytest.mark.parametrize("damage", [b"", b"{not json", b"[]", b"\xff\xfe\x00bad"])
def test_damaged_config_keeps_every_setting_across_loads_and_saves(config, damage):
    before = backend.load_config()
    config.write_bytes(damage)
    # A background refresh only reads; the user's next change comes later.
    assert backend.load_config() == before
    assert backend.load_config() == before
    backend.update_config_values({"warningPulseEnabled": False})
    after = json.loads(config.read_text())
    assert after == {**before, "warningPulseEnabled": False}
    assert json.loads(config.with_name("config.json.bak").read_text()) == after
    assert config.with_name("config.json.corrupt").read_bytes() == damage


def test_failed_restore_leaves_the_damaged_file_so_the_next_load_recovers(config, monkeypatch):
    before = backend.load_config()
    config.write_text("{not json")

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(io_helpers, "atomic_write_text", full_disk)
        assert backend.load_config() == before
        assert config.exists()
    assert backend.load_config() == before
    assert json.loads(config.read_text()) == before


def test_restore_does_not_overwrite_a_newer_save(tmp_path):
    main = tmp_path / "s.json"
    main.write_text("{not json")
    damaged = main.stat()
    io_helpers.atomic_write_text(main, '{"new": 1}')
    io_helpers._restore_from_backup(main, damaged, '{"old": 1}')
    assert json.loads(main.read_text()) == {"new": 1}


def test_unreadable_main_is_not_quarantined(tmp_path):
    main = tmp_path / "s.json"
    main.mkdir()  # read_bytes raises OSError, even for root
    main.with_name("s.json.bak").write_text('{"a": 1}')
    assert io_helpers.load_json_with_backup(main, _is_dict, {}) == {"a": 1}
    assert main.is_dir() and not main.with_name("s.json.corrupt").exists()


def test_both_copies_damaged_reads_empty_and_keeps_the_evidence(tmp_path):
    main = tmp_path / "s.json"
    main.write_text("{main")
    main.with_name("s.json.bak").write_text("{bak")
    assert io_helpers.load_json_with_backup(main, _is_dict, {}) == {}
    assert main.with_name("s.json.corrupt").read_text() == "{main"
