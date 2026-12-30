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


def test_working_content_survives_and_is_reported_after_history(tmp_path: Path) -> None:
    import subprocess

    from kill_claude.history import has_git_filter_repo

    if not has_git_filter_repo():
        pytest.skip("git-filter-repo unavailable")

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    files = {
        ".env": "ANTHROPIC_API_KEY=sk-ant-api03-SYNTHETICEXAMPLE",
        ".gitignore": ".claude/",
        "go.sum": "github.com/anthropics/anthropic-sdk-go v1",
        "uv.lock": 'name = "anthropic"',
        "requirements.txt": "anthropic>=0.40",
        ".github/workflows/claude.yml": "uses: anthropics/claude-code-action@v1",
        "README.md": "Claude",
        "app.py": '# Generated with Claude\nmodel = "claude-sonnet-4-5"',
        "api.js": "https://api.anthropic.com",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    (tmp_path / "CLAUDE.md").write_text("rules")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "initial")
    runner = CliRunner()
    sweep = runner.invoke(main, ["sweep", str(tmp_path), "--apply", "--force-delete"])
    assert sweep.exit_code == 2 and "SYNTHETICEXAMPLE" not in sweep.output
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "migration")
    history = runner.invoke(main, ["history", str(tmp_path), "--apply"])
    assert history.exit_code == 2 and "Review required" in history.output
    scan = runner.invoke(main, ["scan", str(tmp_path), "--json"])
    assert scan.exit_code == 1 and "SYNTHETICEXAMPLE" not in scan.output
    assert {m["path"] for m in json.loads(scan.output)["content_matches"]} == set(files)
