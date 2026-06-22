#!/usr/bin/env python3
"""
danger_lock.py — a cross-session lock for dangerous operations in Claude Code.

If you run several Claude Code sessions at once (multiple terminal tabs / IDE windows),
two of them can fire the *same* dangerous command — a deploy, a prod DB migration, a
project delete — at the same time, and clobber each other. This PreToolUse hook gives
each dangerous **operation category** a physical lock. If another live session already
holds that category, the second attempt is denied with a clear message.

Wiring (settings.json): register on PreToolUse + PostToolUse for the Bash tool.
    PreToolUse(Bash)  -> acquire the lock; deny if held by another live session.
    PostToolUse(Bash) -> release this session's lock.

What it locks is configurable (config/danger_lock.config.json). Only lock operations
where *concurrent execution actually causes damage*; over-locking just creates friction.

Safety properties:
  - Lock files are created with O_CREAT|O_EXCL — acquisition is atomic (race-safe).
  - A lock records its owning sessionId + timestamp. It is reclaimed if the owner is no
    longer alive (no recent session heartbeat) or it exceeds the TTL (stale recovery).
  - The same session re-entering its own lock is always allowed.
  - No secrets and no transcript content are ever read or written.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

LOCK_DIR = Path.home() / ".claude" / "locks"
SESS_DIR = Path.home() / ".claude" / "sessions"
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "danger_lock.config.json"

TTL_SEC = 20 * 60                 # max hold time (covers a long deploy)
ALIVE_WINDOW_MS = 15 * 60 * 1000  # a session updated within this window counts as alive

# Built-in defaults. Generic, provider-agnostic dangerous operations. Override these in
# config/danger_lock.config.json for your own stack.
DEFAULT_PATTERNS = {
    "deploy": [
        r"\bgcloud\s+run\s+deploy\b",
        r"\bgcloud\s+functions\s+deploy\b",
        r"\bvercel\b.*--prod\b",
        r"\bvercel\s+deploy\b",
        r"\bnetlify\s+deploy\b.*--prod\b",
        r"\bkubectl\s+apply\b",
        r"\bterraform\s+apply\b",
        r"\bserverless\s+deploy\b",
    ],
    "db-migrate": [
        r"\b(alembic|prisma|knex|rails)\b[^\n]*\b(migrate|deploy|db:migrate)\b",
        r"\bgcloud\s+firestore\b[^\n]*\b(import|export)\b",
    ],
    "destroy": [
        r"\bgcloud\s+projects\s+delete\b",
        r"\bgcloud\s+secrets\b[^\n]*\b(delete|destroy)\b",
        r"\bterraform\s+destroy\b",
        r"\baws\s+s3\s+rb\b",
    ],
}


def load_patterns():
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        pats = cfg.get("patterns")
        if isinstance(pats, dict) and pats:
            return {k: list(v) for k, v in pats.items()}
    except Exception:
        pass
    return DEFAULT_PATTERNS


def classify(cmd: str, patterns) -> str | None:
    for kind, pats in patterns.items():
        for p in pats:
            if re.search(p, cmd):
                return kind
    return None


def session_info(sid: str):
    """Return (name, updatedAt_ms) for a sessionId, or ('', 0) if unknown."""
    if sid and SESS_DIR.is_dir():
        for f in SESS_DIR.glob("*.json"):
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if str(s.get("sessionId") or "") == sid:
                return str(s.get("name") or ""), int(s.get("updatedAt") or 0)
    return "", 0


def session_alive(sid: str) -> bool:
    _, updated = session_info(sid)
    return updated > 0 and (int(time.time() * 1000) - updated) < ALIVE_WINDOW_MS


def read_lock(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def is_stale(info) -> bool:
    if not info:
        return True
    if time.time() - float(info.get("ts") or 0) > TTL_SEC:
        return True
    if not session_alive(str(info.get("sessionId") or "")):
        return True
    return False


def _write_excl(path: Path, payload: str) -> bool:
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        f.write(payload)
    return True


def acquire(kind: str, sid: str, name: str):
    """Return (acquired: bool, holder_info or None)."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = LOCK_DIR / f"{kind}.lock"
    payload = json.dumps({"sessionId": sid, "name": name, "ts": time.time(), "kind": kind})
    if _write_excl(path, payload):
        return True, None
    info = read_lock(path)
    if info and str(info.get("sessionId") or "") == sid:
        return True, None  # re-entrant: our own lock
    if is_stale(info):
        try:
            os.unlink(str(path))
        except Exception:
            pass
        if _write_excl(path, payload):
            return True, None
        return False, read_lock(path)  # lost the acquisition race
    return False, info  # held by another live session


def release(kind: str, sid: str) -> None:
    path = LOCK_DIR / f"{kind}.lock"
    info = read_lock(path)
    if info and str(info.get("sessionId") or "") == sid:
        try:
            os.unlink(str(path))
        except Exception:
            pass


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if str(data.get("tool_name") or "") != "Bash":
        return 0
    cmd = str((data.get("tool_input") or {}).get("command") or "")
    kind = classify(cmd, load_patterns())
    if not kind:
        return 0

    event = str(data.get("hook_event_name") or "")
    sid = str(data.get("session_id") or "")

    if event == "PostToolUse":
        release(kind, sid)
        return 0

    # PreToolUse
    name, _ = session_info(sid)
    ok, holder = acquire(kind, sid, name)
    if ok:
        return 0  # allow (pass through silently)

    hn = (holder or {}).get("name") or "(untitled)"
    ago = int(time.time() - float((holder or {}).get("ts") or 0))
    reason = (
        f"[danger-lock/{kind}] Another live session \"{hn}\" is running a '{kind}' "
        f"operation (acquired {ago // 60}m{ago % 60}s ago). Running the same dangerous "
        f"operation from two sessions at once risks clobbering each other.\n"
        f"- Wait for it to finish, or check on that session before retrying.\n"
        f"- Only if you truly must override: rm ~/.claude/locks/{kind}.lock"
    )
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
