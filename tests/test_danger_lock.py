"""Tests for danger_lock: classification + atomic acquire / re-entrancy / stale recovery."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))

import danger_lock as dl


@pytest.fixture
def lockdir(tmp_path, monkeypatch):
    d = tmp_path / "locks"
    monkeypatch.setattr(dl, "LOCK_DIR", d)
    return d


def test_classify_matches_default_patterns():
    pats = dl.DEFAULT_PATTERNS
    assert dl.classify("gcloud run deploy svc --region x", pats) == "deploy"
    assert dl.classify("terraform destroy -auto-approve", pats) == "destroy"
    assert dl.classify("alembic upgrade head && alembic migrate", pats) == "db-migrate"
    assert dl.classify("ls -la", pats) is None


def test_acquire_then_reentrant(lockdir):
    ok, holder = dl.acquire("deploy", "sess-A", "tab A")
    assert ok and holder is None
    assert (lockdir / "deploy.lock").exists()
    # same session re-entering its own lock is allowed
    ok2, _ = dl.acquire("deploy", "sess-A", "tab A")
    assert ok2 is True


def test_other_live_session_is_blocked(lockdir, monkeypatch):
    dl.acquire("deploy", "sess-A", "tab A")
    monkeypatch.setattr(dl, "session_alive", lambda sid: True)  # holder is alive
    ok, holder = dl.acquire("deploy", "sess-B", "tab B")
    assert ok is False
    assert holder["sessionId"] == "sess-A"


def test_stale_lock_is_reclaimed(lockdir, monkeypatch):
    dl.acquire("deploy", "sess-A", "tab A")
    monkeypatch.setattr(dl, "session_alive", lambda sid: False)  # holder no longer alive
    ok, _ = dl.acquire("deploy", "sess-B", "tab B")
    assert ok is True
    info = dl.read_lock(lockdir / "deploy.lock")
    assert info["sessionId"] == "sess-B"


def test_release_only_removes_own_lock(lockdir):
    dl.acquire("deploy", "sess-A", "tab A")
    dl.release("deploy", "sess-B")          # not the owner -> no-op
    assert (lockdir / "deploy.lock").exists()
    dl.release("deploy", "sess-A")          # owner -> removed
    assert not (lockdir / "deploy.lock").exists()


def test_config_overrides_defaults(tmp_path, monkeypatch):
    cfg = tmp_path / "danger_lock.config.json"
    cfg.write_text('{"patterns": {"custom": ["\\\\bmake\\\\s+release\\\\b"]}}', encoding="utf-8")
    monkeypatch.setattr(dl, "CONFIG_PATH", cfg)
    pats = dl.load_patterns()
    assert "custom" in pats
    assert dl.classify("make release", pats) == "custom"
