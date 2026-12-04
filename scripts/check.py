"""Run jbot's local quality checks: Black, markdown lint, and the test suite.

Usage:
    python scripts/check.py              # check formatting, lint markdown, run tests
    python scripts/check.py --fix        # apply Black and markdown fixes first
    python scripts/check.py --coverage   # run tests under coverage (90% floor)
    python scripts/check.py --no-tests   # formatting and lint only

Used by the git pre-commit hook (.githooks/pre-commit) and the agent hooks
(scripts/agent_hook.py). Exits non-zero if any step fails.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COVERAGE_FLOOR = 90


def repo_python() -> str:
    """Prefer the repo's virtualenv so the right Black/coverage versions run."""
    for candidate in (
        REPO_ROOT / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv" / "bin" / "python",
    ):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def markdown_files() -> list[str]:
    """Tracked and untracked-but-not-ignored markdown files."""
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.md"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if (REPO_ROOT / line).exists()]


def run_step(name: str, cmd: list[str]) -> bool:
    print(f"\n=== {name} ===", flush=True)
    ok = subprocess.run(cmd, cwd=REPO_ROOT).returncode == 0
    print(f"--- {name}: {'OK' if ok else 'FAILED'}", flush=True)
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fix", action="store_true", help="apply fixes first")
    parser.add_argument("--coverage", action="store_true", help="enforce coverage")
    parser.add_argument("--no-tests", action="store_true", help="skip tests")
    args = parser.parse_args()

    py = repo_python()
    results: list[tuple[str, bool]] = []

    black_cmd = [py, "-m", "black", "."]
    if not args.fix:
        black_cmd.insert(3, "--check")
    results.append(("black", run_step("black", black_cmd)))

    md_files = markdown_files()
    if md_files:
        mode = "fix" if args.fix else "scan"
        if args.fix:
            # `fix` exits 3 when it changed files; follow up with a scan so
            # the step only fails on problems it could not fix.
            subprocess.run([py, "-m", "pymarkdown", "fix", *md_files], cwd=REPO_ROOT)
            mode = "scan"
        results.append(
            (
                "markdown",
                run_step("markdown", [py, "-m", "pymarkdown", mode, *md_files]),
            )
        )

    if not args.no_tests:
        discover = ["-m", "unittest", "discover", "-s", ".", "-p", "test_*.py"]
        if args.coverage:
            ok = run_step(
                "tests (coverage)",
                [
                    py,
                    "-m",
                    "coverage",
                    "run",
                    "--branch",
                    "--source=src,data,db",
                    *discover,
                ],
            )
            if ok:
                ok = run_step(
                    "coverage floor",
                    [
                        py,
                        "-m",
                        "coverage",
                        "report",
                        "--skip-covered",
                        f"--fail-under={COVERAGE_FLOOR}",
                    ],
                )
            results.append(("tests", ok))
        else:
            results.append(("tests", run_step("tests", [py, *discover])))

    print("\n=== summary ===")
    for name, ok in results:
        print(f"{name:10} {'OK' if ok else 'FAILED'}")
    if not all(ok for _, ok in results) and not args.fix:
        print("\nTip: `python scripts/check.py --fix` applies Black/markdown fixes.")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(main())
