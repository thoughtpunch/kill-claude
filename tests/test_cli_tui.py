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
    from textual.widgets import RichLog

    (tmp_path / "CLAUDE.md").write_text("# Detect me\n")
    # Verify instant non-blocking mount + clickability at BOTH 80x24 and 100x35 terminal sizes
    for size in ((80, 24), (100, 35)):
        app = KillClaudeApp(tmp_path)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            log = app.query_one("#log", RichLog)
            assert app.query_one("#stack-list") is not None
            assert log.region.height >= 6
            assert log.region.y + log.region.height <= size[1]
            assert len(log.lines) >= 2

            await pilot.click("#btn-scan-repo")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(log.lines) >= 2

            for tab_id, btn_id in (
                ("sweep", "#btn-run-sweep"),
                ("history", "#btn-run-history"),
                ("guards", "#btn-install-guards"),
                ("statement-pr", "#btn-open-pr"),
            ):
                before = len(log.lines)
                await pilot.click(f"#--content-tab-{tab_id}")
                await pilot.pause()
                await pilot.click(btn_id)
                await app.workers.wait_for_complete()
                await pilot.pause()
                assert len(log.lines) > before, f"Clicking {btn_id} on tab {tab_id} failed at {size}"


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
    payload = json.loads(scan.output)
    assert {m["path"] for m in payload["content_matches"]} == set(files) - {"README.md"}
    assert {m["path"] for m in payload["informational_matches"]} == {"README.md"}


def test_declaude_docs_scan_clean_while_doc_secrets_and_sdk_block(tmp_path: Path) -> None:
    from kill_claude.pr import render_statement, update_statement_docs

    (tmp_path / "CLAUDE.md").write_text("# Old rules\n")
    runner = CliRunner()
    assert runner.invoke(main, ["sweep", str(tmp_path), "--apply"]).exit_code == 0

    rendered = render_statement(preset="declaude", date_str="2026-12-30")
    update_statement_docs(
        tmp_path,
        readme_section=rendered["readme_section"],
        changelog_entry=rendered["changelog_entry"],
        date_str="2026-12-30",
        dry_run=False,
    )

    clean = runner.invoke(main, ["scan", str(tmp_path), "--no-history", "--json"])
    assert clean.exit_code == 0
    clean_data = json.loads(clean.output)
    assert clean_data["content_matches"] == []
    assert {"README.md", "CHANGELOG.md"} <= {m["path"] for m in clean_data["informational_matches"]}

    # Mixing benign #DeClaude prose with real SDK import & key in README.md must block & redact
    (tmp_path / "README.md").write_text(
        "# Project\n\nRemoved Claude on 2026-12-30 (#DeClaude).\n"
        "```python\nimport anthropic\n```\n"
        "ANTHROPIC_API_KEY=sk-ant-api03-SECRETVALUE123456\n"
    )
    dirty = runner.invoke(main, ["scan", str(tmp_path), "--no-history", "--json"])
    assert dirty.exit_code == 1
    assert "SECRETVALUE123456" not in dirty.output
    dirty_data = json.loads(dirty.output)
    blocking_rules = {m["rule"] for m in dirty_data["content_matches"] if m["path"] == "README.md"}
    assert {"anthropic_py_sdk", "anthropic_api_key", "anthropic_env_var"} <= blocking_rules
    assert any(m["path"] == "README.md" for m in dirty_data["informational_matches"])
