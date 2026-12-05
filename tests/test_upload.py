"""Tests for the upload client (urlopen stubbed — no network needed)."""
import json
import urllib.error

from workforce_agent import upload


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _event_file(tmp_path):
    p = tmp_path / "events_2026-01-15.jsonl"
    p.write_text(
        json.dumps({"app": "excel.exe", "window_title": "B.xlsx"}) + "\n"
        + json.dumps({"app": "chrome.exe", "window_title": "Demo ERP"}) + "\n",
        encoding="utf-8",
    )
    return p


def test_upload_posts_machine_id_and_events(tmp_path, monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = req.data
        return FakeResponse()

    monkeypatch.setattr(upload.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("WORKFORCE_AGENT_TOKEN", "***")
    ok = upload.upload_file("http://localhost:9/ingest", "M-01", _event_file(tmp_path))
    assert ok is True
    body = json.loads(captured["body"])
    assert body["machine_id"] == "M-01"
    assert len(body["events"]) == 2
    assert captured["auth"] == "Bearer ***"


def test_upload_retries_then_gives_up(tmp_path, monkeypatch):
    attempts = {"n": 0}

    def failing_urlopen(req, timeout=None):
        attempts["n"] += 1
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(upload.urllib.request, "urlopen", failing_urlopen)
    monkeypatch.setattr(upload, "BACKOFF_SEC", 0.0)
    monkeypatch.setenv("WORKFORCE_AGENT_TOKEN", "")
    ok = upload.upload_file("http://localhost:9/ingest", "M-01", _event_file(tmp_path))
    assert ok is False
    assert attempts["n"] == upload.MAX_RETRIES


def test_upload_rejects_bad_token_with_401(tmp_path, monkeypatch):
    class Resp401(FakeResponse):
        status = 401

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(upload.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(upload, "BACKOFF_SEC", 0.0)
    monkeypatch.setenv("WORKFORCE_AGENT_TOKEN", "wrong")
    ok = upload.upload_file("http://localhost:9/ingest", "M-01", _event_file(tmp_path))
    assert ok is False