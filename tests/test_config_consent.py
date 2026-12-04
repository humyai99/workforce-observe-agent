"""Tests for config loading and consent management."""
import json

from workforce_agent.config import load_config
from workforce_agent.consent import ConsentManager


def _write_cfg(tmp_path, body):
    p = tmp_path / "config.yaml"
    p.write_text(body, encoding="utf-8")
    return p


def test_load_config_defaults_and_overrides(tmp_path):
    p = _write_cfg(tmp_path, """
poll_interval_sec: 5
deny_apps:
  - Foo.exe
machine_id: "M-01"
""")
    cfg = load_config(p)
    assert cfg.poll_interval_sec == 5.0
    assert cfg.heartbeat_sec == 60.0
    assert cfg.deny_apps == ["Foo.exe"]
    assert cfg.machine_id == "M-01"
    assert cfg.ingest_url == ""


def test_load_config_rejects_bad_values(tmp_path):
    import pytest

    p = _write_cfg(tmp_path, "poll_interval_sec: 0\n")
    with pytest.raises(ValueError):
        load_config(p)


def test_consent_lifecycle(tmp_path):
    cm = ConsentManager(tmp_path)
    assert not cm.has_consent()
    record = cm.grant()
    assert record["accepted"] is True
    assert cm.has_consent()
    # persisted as JSON with scope
    on_disk = json.loads((tmp_path / "consent.json").read_text(encoding="utf-8"))
    assert on_disk["scope"]
    cm.revoke()
    assert not cm.has_consent()