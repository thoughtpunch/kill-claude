"""Tests for the public Python library API and version parity."""

from __future__ import annotations

import tomllib
from pathlib import Path

import kill_claude


def test_public_library_exports_and_version_parity() -> None:
    pyproject = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert kill_claude.__version__ == pyproject["project"]["version"]
    assert (Path(kill_claude.__file__).parent / "py.typed").is_file()

    expected = {
        "scan_repo",
        "scan_git_history",
        "scan_machine",
        "sweep_repo",
        "sweep_machine",
        "verify_repo",
        "restore_backup",
        "install_guards",
        "detect_stacks",
        "open_statement_pr",
        "render_statement",
        "update_statement_docs",
        "ScanReport",
        "SweepResult",
        "VerifyResult",
        "RestoreResult",
        "GuardInstallResult",
        "StatementPRResult",
        "TOP_20_STACKS",
    }
    assert expected <= set(kill_claude.__all__)
    assert not hasattr(kill_claude, "rewrite_git_history")
    for symbol in expected:
        assert hasattr(kill_claude, symbol)


def test_library_end_to_end_scan_and_sweep(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Team rules\n")
    before = kill_claude.scan_repo(tmp_path, include_history=False)
    assert not before.is_clean
    assert before.banned_files == ["CLAUDE.md"]

    sw = kill_claude.sweep_repo(tmp_path, dry_run=False)
    assert not sw.failed and not sw.warnings
    assert (tmp_path / "AGENTS.md").is_file()

    after = kill_claude.scan_repo(tmp_path, include_history=False)
    assert after.is_clean
