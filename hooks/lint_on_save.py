#!/usr/bin/env python3
"""
lint_on_save.py — lint only the file Claude just edited, and surface *only* breakage.

A PostToolUse hook for Edit/Write/NotebookEdit. It checks the single file that was just
written and reports back only "this won't run" errors — syntax errors, undefined names,
broken control flow. Style nits and unused imports are deliberately ignored to keep the
signal high and the noise low.

  Python : ruff --select E9,F63,F7,F82 (syntax / comparison / control-flow / undefined),
           falling back to py_compile if ruff isn't installed.
  JS     : node --check (.js/.mjs/.cjs only; TS/JSX skipped unless you add a checker).
  Shell  : bash -n
  JSON   : json.load syntax check

On a problem it exits 2 and writes to stderr, so Claude sees it as feedback (PostToolUse
does not block). Unknown extensions, missing linters, and dependency dirs exit 0 silently.
"""
import json
import os
import shutil
import subprocess
import sys

SKIP_DIR_MARKERS = ("/node_modules/", "/venv/", "/.venv/", "/env/",
                    "/site-packages/", "/__pycache__/", "/.git/",
                    "/backups/", "/dist/", "/build/", "/.next/", "/.vercel/")


def read_target():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return None
    ti = data.get("tool_input", {}) or {}
    return ti.get("file_path") or ti.get("notebook_path")


def lint_python(fp):
    if shutil.which("ruff"):
        r = subprocess.run(
            ["ruff", "check", "--select", "E9,F63,F7,F82",
             "--output-format", "concise", "--no-cache", fp],
            capture_output=True, text=True)
        if r.returncode != 0 and r.stdout.strip():
            return r.stdout.strip()
        return None
    r = subprocess.run([sys.executable, "-m", "py_compile", fp],
                       capture_output=True, text=True)
    return r.stderr.strip() if r.returncode != 0 else None


def node_check(fp):
    if not shutil.which("node"):
        return None
    r = subprocess.run(["node", "--check", fp], capture_output=True, text=True)
    if r.returncode != 0:
        out = (r.stderr or r.stdout)
        keep = [ln for ln in out.splitlines()
                if not ln.strip().startswith("at ")
                and not ln.strip().startswith("Node.js v")]
        return "\n".join(keep).strip()
    return None


def lint_shell(fp):
    r = subprocess.run(["bash", "-n", fp], capture_output=True, text=True)
    return r.stderr.strip() if r.returncode != 0 else None


def lint_json(fp):
    try:
        json.load(open(fp, encoding="utf-8"))
    except Exception as e:
        return f"JSON syntax error: {e}"
    return None


def main():
    fp = read_target()
    if not fp:
        sys.exit(0)
    fp = os.path.abspath(fp)
    if not os.path.isfile(fp):
        sys.exit(0)
    if any(m in fp for m in SKIP_DIR_MARKERS):
        sys.exit(0)

    ext = os.path.splitext(fp)[1].lower()
    if ext == ".py":
        err = lint_python(fp)
    elif ext in (".js", ".mjs", ".cjs"):
        err = node_check(fp)
    elif ext in (".sh", ".bash"):
        err = lint_shell(fp)
    elif ext == ".json":
        err = lint_json(fp)
    else:
        sys.exit(0)

    if err:
        lines = err.splitlines()
        if len(lines) > 12:
            err = "\n".join(lines[:12]) + f"\n…({len(lines) - 12} more lines)"
        print(f"[lint] {os.path.basename(fp)} has an error that can break execution. "
              f"Fix this before moving on:\n{err}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
