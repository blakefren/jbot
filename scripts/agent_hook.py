"""Agent lifecycle hooks shared by Antigravity (.agents/hooks.json) and
Claude Code (.claude/settings.json).

    python scripts/agent_hook.py format [--claude]   # after a file edit
    python scripts/agent_hook.py stop [--claude]     # when the agent finishes

`format` runs Black on an edited .py file or the markdown fixer on an edited
.md file. `stop` runs `scripts/check.py --coverage` if Python/markdown files
changed since the last passing run, and asks the agent to keep going (once)
if it fails. Hooks read a JSON payload on stdin and must print JSON on stdout,
so this script never raises.
"""

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RECENT_EDIT_SECONDS = 60
PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "file_path", "path")


def state_file() -> Path:
    git_dir = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    base = Path(git_dir) if git_dir else REPO_ROOT / ".git"
    return (base if base.is_absolute() else REPO_ROOT / base) / "jbot-agent-check"


sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import repo_python  # noqa: E402


def read_payload() -> dict:
    try:
        return json.loads(sys.stdin.read() or "{}")
    except (json.JSONDecodeError, OSError):
        return {}


def edited_path(payload: dict) -> Path | None:
    args = (payload.get("toolCall") or {}).get("args") or payload.get("tool_input")
    if not isinstance(args, dict):
        return None
    for key in PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value:
            path = Path(value)
            return path if path.is_absolute() else REPO_ROOT / path
    return None


def format_file(payload: dict) -> dict:
    path = edited_path(payload)
    if path is None or path.suffix not in (".py", ".md") or not path.is_file():
        return {}
    try:
        path.resolve().relative_to(REPO_ROOT)
    except ValueError:
        return {}  # outside the repo (e.g. agent scratch files)
    # Matching every tool keeps this robust to tool naming; skip files that
    # were only read, not written.
    if time.time() - path.stat().st_mtime > RECENT_EDIT_SECONDS:
        return {}
    py = repo_python()
    if path.suffix == ".py":
        cmd = [py, "-m", "black", "-q", str(path)]
    else:
        cmd = [py, "-m", "pymarkdown", "fix", str(path)]
    subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, timeout=60)
    return {}


def change_fingerprint() -> str | None:
    """Hash of uncommitted .py/.md changes, or None if there are none."""
    diff = subprocess.run(
        ["git", "diff", "HEAD", "--", "*.py", "*.md", "*.ipynb"],
        cwd=REPO_ROOT,
        capture_output=True,
    ).stdout
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "*.py", "*.md"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    ).stdout.split()
    if not diff and not untracked:
        return None
    digest = hashlib.sha256(diff)
    for name in sorted(untracked):
        digest.update(name.encode())
        digest.update((REPO_ROOT / name).read_bytes())
    return digest.hexdigest()


def run_checks(payload: dict, claude: bool) -> dict:
    if payload.get("continuationActive") or payload.get("stop_hook_active"):
        return {}  # already asked once this turn; don't loop
    if payload.get("terminationReason") not in (None, "NO_TOOL_CALL"):
        return {}  # canceled, errored, or hit limits
    fingerprint = change_fingerprint()
    if fingerprint is None:
        return {}
    marker = state_file()
    if marker.exists() and marker.read_text().strip() == fingerprint:
        return {}  # nothing changed since the last passing run

    result = subprocess.run(
        [repo_python(), str(REPO_ROOT / "scripts" / "check.py"), "--coverage"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode == 0:
        marker.write_text(fingerprint)
        return {}

    output = (result.stdout + result.stderr)[-4000:]
    reason = (
        "`python scripts/check.py --coverage` failed. Fix the problems below "
        "(or explain to the user why they can't be fixed now), then rerun it.\n\n"
        + output
    )
    return {"decision": "block" if claude else "continue", "reason": reason}


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    claude = "--claude" in sys.argv
    payload = read_payload()
    try:
        if mode == "format":
            response = format_file(payload)
        elif mode == "stop":
            response = run_checks(payload, claude)
        else:
            response = {}
    except Exception as exc:  # a broken hook must never wedge the agent
        print(f"agent_hook {mode} error: {exc}", file=sys.stderr)
        response = {}
    print(json.dumps(response))


if __name__ == "__main__":
    main()
