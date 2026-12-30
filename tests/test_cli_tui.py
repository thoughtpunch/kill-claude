"""Tests for Click CLI commands and headless Textual TUI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from kill_claude.cli import main
from kill_claude.tui import KillClaudeApp


def test_cli_scan_sweep_guard_and_stacks(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Old rules\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')

    runner = CliRunner()

    # Scan JSON exits 1 when dirty
    r_scan = runner.invoke(main, ["scan", str(tmp_path), "--no-history", "--json"])
    assert r_scan.exit_code == 1
    data = json.loads(r_scan.output)
    assert "CLAUDE.md" in data["banned_files"]

    # Sweep apply cleans repo
    r_sweep = runner.invoke(main, ["sweep", str(tmp_path), "--apply"])
    assert r_sweep.exit_code == 0
    assert not (tmp_path / "CLAUDE.md").exists()
    assert (tmp_path / "AGENTS.md").exists()

    # Re-scan is now clean (exit 0)
    r_clean = runner.invoke(main, ["scan", str(tmp_path), "--no-history", "--json"])
    assert r_clean.exit_code == 0

    # Stacks command lists Top-20
    r_stacks = runner.invoke(main, ["stacks", str(tmp_path)])
    assert r_stacks.exit_code == 0
    assert "Python" in r_stacks.output

    # Guard installs universal + python ban config
    r_guard = runner.invoke(main, ["guard", str(tmp_path), "--no-githooks"])
    assert r_guard.exit_code == 0
    assert (tmp_path / ".github" / "workflows" / "block-anthropic.yml").exists()
    assert (tmp_path / ".kill-claude" / "ruff-ban-anthropic.toml").exists()


@pytest.mark.asyncio
async def test_textual_tui_mounts_and_scans(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Detect me\n")
    app = KillClaudeApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one("#log") is not None
        assert app.query_one("#stack-list") is not None


def test_global_target(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "target"
    target.mkdir()
    monkeypatch.chdir(tmp_path)
    for root in (target, tmp_path):
        (root / "CLAUDE.md").write_text("rules")
    result = CliRunner().invoke(main, ["--path", str(target), "sweep", "--apply"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "CLAUDE.md").exists()
    assert (target / "AGENTS.md").exists()
