# claude-code-power-env

[![CI](https://github.com/keitashimoda24-maker/claude-code-power-env/actions/workflows/ci.yml/badge.svg)](https://github.com/keitashimoda24-maker/claude-code-power-env/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE) ![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)

Guardrail hooks that make a **multi-session, high-throughput [Claude Code](https://claude.com/claude-code)
setup safe and self-correcting.** If you run several Claude Code tabs at once and let them move
fast, two failure modes show up: sessions stepping on each other during dangerous operations, and
"it ran green but crashes later" breakage slipping through. These hooks close both.

Companion to [claude-code-smart-hooks](https://github.com/keitashimoda24-maker/claude-code-smart-hooks)
(reasoning-quality injection); this repo is about **operational safety**.

## Hooks

### 1. `danger_lock.py` — cross-session lock for dangerous operations
A `PreToolUse` + `PostToolUse` hook on Bash. It gives each dangerous **operation category**
(`deploy`, `db-migrate`, `destroy`, …) a physical lock. If another *live* session already holds
that category, the second attempt is **denied** with a clear message — so two tabs can't both
deploy or both run a prod migration at the same time and clobber each other.

```
Tab B: gcloud run deploy ...
  -> [danger-lock/deploy] Another live session "Tab A" is running a 'deploy' operation
     (acquired 0m12s ago). ... Only if you truly must override: rm ~/.claude/locks/deploy.lock
```

Engineering details that matter:
- **Atomic acquisition** via `O_CREAT|O_EXCL` — race-safe between simultaneous tabs.
- **Stale recovery** — a lock is reclaimed if its owner is no longer alive (no recent session
  heartbeat) or it exceeds the TTL. No manual cleanup after a crash.
- **Re-entrant** — a session never blocks on its own lock.
- **No secrets, no transcript content** are read or written. Lock files hold only a session id + timestamp.
- **Configurable** — edit [`config/danger_lock.config.json`](config/danger_lock.config.json);
  lock only operations where concurrency truly causes damage (over-locking just creates friction).

### 2. `lint_on_save.py` — lint only the file just edited, surface only breakage
A `PostToolUse` hook on Edit/Write. It checks the single file Claude just wrote and reports back
**only** "this won't run" errors (syntax, undefined names, broken control flow) — style nits are
ignored to keep the signal high. Supports Python (ruff → py_compile fallback), JS (`node --check`),
shell (`bash -n`), and JSON. Exits 2 with feedback so Claude fixes it before moving on.

## Install

```bash
git clone https://github.com/keitashimoda24-maker/claude-code-power-env.git
```

Merge [`examples/settings.json`](examples/settings.json) into your `~/.claude/settings.json`
(or a project `.claude/settings.json`), pointing the paths at your clone:

```json
{
  "hooks": {
    "PreToolUse":  [{ "matcher": "Bash", "hooks": [{ "type": "command", "command": "python3 /ABS/PATH/claude-code-power-env/hooks/danger_lock.py" }] }],
    "PostToolUse": [
      { "matcher": "Bash",                 "hooks": [{ "type": "command", "command": "python3 /ABS/PATH/claude-code-power-env/hooks/danger_lock.py" }] },
      { "matcher": "Edit|Write|NotebookEdit", "hooks": [{ "type": "command", "command": "python3 /ABS/PATH/claude-code-power-env/hooks/lint_on_save.py" }] }
    ]
  }
}
```

`lint_on_save.py` uses `ruff`/`node` if present and degrades gracefully if not.

## Tests

```bash
pip install pytest ruff
pytest tests/ -q   # 6 tests: classification, atomic acquire, re-entrancy, stale recovery, release scoping, config override
```

## Design notes

- **Lock categories, not commands.** Locking "the deploy category" (not one exact command)
  matches how damage actually happens: any two deploys racing is the problem, regardless of flags.
- **Liveness over timeouts alone.** A pure TTL either blocks too long or releases too early. Tying
  the lock to a session heartbeat means a crashed tab frees its lock promptly while a long-running
  deploy keeps it.
- **Fail open, never closed.** Any hook error (bad input, missing dir) exits 0 — a guardrail must
  never become the thing that blocks legitimate work.

## License

MIT — see [LICENSE](LICENSE).
