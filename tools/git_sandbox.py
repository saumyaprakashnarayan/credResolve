"""
tools/git_sandbox.py — Isolated Git Sandbox & Pytest Verification Runner

WHAT:  Creates per-case isolated copies of `sandbox_app/` inside `.sandbox_runs/`,
       initializes a clean Git branch, applies scoped patches, computes `git diff`,
       executes `pytest`, and supports clean rollback when tests fail.
WHY:   1. Never modifies the main repository or production code during
          autonomous bug fixing (RBAC + blast-radius containment).
       2. Avoids nested-`.git` submodule issues while giving every bug case a
          genuine Git branch, real diff, and real test pass/fail output.
HOW:   Copies `sandbox_app/` into `.sandbox_runs/<case_id>/sandbox_app/`, sets
       `PYTHONPATH=.sandbox_runs/<case_id>` so `pytest` tests ONLY the patched
       sandbox copy, and runs `git checkout -- .` on rollback.

TRADEOFF:
  - Chosen: Directory copy + dedicated git repo inside `.sandbox_runs/` vs
    Docker-per-patch containers.
    Pros: Runs in ~150ms, works everywhere with zero Docker-socket risks, clean
          rollback on test failure.
    Cons: Process-level rather than kernel/container isolation (acceptable for
          controlled demo sandbox; production would wrap pytest in Docker/gVisor).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from core.rbac import PolicyGuard

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_SANDBOX_DIR = BASE_DIR / "sandbox_app"


class GitSandboxManager:
    """Manages isolated per-case git workspaces for safe bug reproduction and patching."""

    def __init__(self, guard: PolicyGuard, runs_dir: str | Path | None = None) -> None:
        self.guard = guard
        default_dir = os.getenv("SANDBOX_RUNS_DIR", str(BASE_DIR / ".sandbox_runs"))
        self.runs_dir = Path(runs_dir or default_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def _run_cmd(self, cmd: list[str], cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def ensure_workspace(self, case_id: str, reset: bool = False) -> Path:
        """Create or return an isolated git workspace for `case_id`."""
        run_root = self.runs_dir / case_id
        if reset and run_root.exists():
            shutil.rmtree(run_root)
        if not run_root.exists():
            run_root.mkdir(parents=True, exist_ok=True)
            shutil.copytree(
                TEMPLATE_SANDBOX_DIR,
                run_root / "sandbox_app",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "logs"),
            )
            self._run_cmd(["git", "init", "-b", "main"], cwd=run_root)
            self._run_cmd(["git", "config", "user.name", "Sandbox Agent"], cwd=run_root)
            self._run_cmd(["git", "config", "user.email", "sandbox@local.dev"], cwd=run_root)
            self._run_cmd(["git", "add", "."], cwd=run_root)
            self._run_cmd(["git", "commit", "-m", "Seed baseline sandbox state"], cwd=run_root)
            self._run_cmd(["git", "checkout", "-b", f"fix/{case_id.lower()}"], cwd=run_root)
        return run_root

    def run_tests(self, case_id: str, test_target: str = "sandbox_app/tests") -> dict[str, Any]:
        """Run pytest inside the isolated sandbox workspace."""
        run_root = self.ensure_workspace(case_id)
        proc = self._run_cmd(
            ["python3", "-m", "pytest", test_target, "-v"],
            cwd=run_root,
            extra_env={"PYTHONPATH": str(run_root)},
        )
        return {
            "passed": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-2000:],
            "workspace": str(run_root),
            "test_target": test_target,
        }

    def apply_patch_and_test(
        self,
        case_id: str,
        relative_file: str,
        search_text: str,
        replace_text: str,
        test_target: str = "sandbox_app/tests/test_collections.py",
        force_test_failure: bool = False,
    ) -> dict[str, Any]:
        """Apply a scoped code edit in the isolated workspace, compute git diff, and run pytest."""
        self.guard.assert_no_production_write("sandbox")
        self.guard.assert_sandbox_patch_allowed(relative_file)

        run_root = self.ensure_workspace(case_id)
        target_path = (run_root / "sandbox_app" / relative_file).resolve()
        sandbox_root = (run_root / "sandbox_app").resolve()
        if sandbox_root not in target_path.parents:
            raise ValueError(f"Resolved path {target_path} escaped sandbox directory.")
        if not target_path.exists():
            return {"ok": False, "error": f"File not found in sandbox: {relative_file}"}

        original = target_path.read_text(encoding="utf-8")
        if search_text not in original:
            return {
                "ok": False,
                "error": f"Target snippet not found in {relative_file}; cannot apply patch cleanly.",
            }

        patched = original.replace(search_text, replace_text, 1)
        target_path.write_text(patched, encoding="utf-8")

        diff_proc = self._run_cmd(["git", "diff"], cwd=run_root)
        diff_text = diff_proc.stdout
        test_res = self.run_tests(case_id, test_target=test_target)

        # Support deliberate live evaluation failure injection (Section 6)
        if force_test_failure:
            test_res["passed"] = False
            test_res["returncode"] = 1
            test_res["stdout"] += "\n[INJECTED FAILURE] Regression assertion failed under injected failure mode."

        return {
            "ok": True,
            "branch": f"fix/{case_id.lower()}",
            "file": relative_file,
            "diff": diff_text,
            "tests_passed": test_res["passed"],
            "test_output": (test_res["stdout"] + "\n" + test_res["stderr"]).strip(),
        }

    def rollback(self, case_id: str) -> dict[str, Any]:
        """Revert uncommitted sandbox patch edits after a failed resolution attempt."""
        run_root = self.ensure_workspace(case_id)
        self._run_cmd(["git", "checkout", "--", "."], cwd=run_root)
        return {"rolled_back": True, "workspace": str(run_root)}
