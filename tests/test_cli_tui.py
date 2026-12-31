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
async def test_textual_wizard_local_sweep_and_confirmation_modal(tmp_path: Path) -> None:
    from textual.widgets import Checkbox, RadioButton

    (tmp_path / "CLAUDE.md").write_text("# Detect me\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')

    # Verify Step 1 -> Step 2 Preview -> Cancel modal (no writes) -> Confirm modal -> Step 3 Done
    app = KillClaudeApp(tmp_path)
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.step == 1
        # Non-git folder defaults to Repo Sweep (Local)
        assert app.query_one("#mode-repo-local", RadioButton).value is True

        await pilot.click("#btn-scan-preview")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.step == 2
        # History rewrite must be OFF by default
        assert app.query_one("#chk-repo-history", Checkbox).value is False
        assert app._selected_stacks == ["python"]

        # Dry Run simulates the exact plan without modifying a single file
        await pilot.click("#btn-dry-run")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.step == 3
        assert not app.query_one("#dry-run-banner").has_class("hidden")
        assert (tmp_path / "CLAUDE.md").exists()
        assert not (tmp_path / "AGENTS.md").exists()

        # Apply directly from the Dry Run screen -> ConfirmModal (Cancel focused; Esc does NOT write)
        await pilot.click("#btn-apply-dry-run")
        await pilot.pause()
        assert len(app.screen_stack) == 2
        assert app.screen.focused is not None
        assert app.screen.focused.id == "btn-modal-cancel"
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert (tmp_path / "CLAUDE.md").exists()

        # Confirm applies sweep + guards for real and hides the dry-run banner
        await pilot.click("#btn-apply-dry-run")
        await pilot.pause()
        await pilot.click("#btn-modal-confirm")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.step == 3
        assert app.query_one("#dry-run-banner").has_class("hidden")
        assert not (tmp_path / "CLAUDE.md").exists()
        assert (tmp_path / "AGENTS.md").exists()
        assert (tmp_path / ".github" / "workflows" / "block-anthropic.yml").exists()


@pytest.mark.asyncio
async def test_textual_wizard_global_mode_typed_confirm_and_clean_exit(tmp_path: Path) -> None:
    import subprocess

    from textual.widgets import Button, Checkbox, Input, RadioButton

    ws = tmp_path / "workspace"
    ws.mkdir()
    for name in ("alpha", "beta"):
        repo = ws / name
        repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
        (repo / "CLAUDE.md").write_text("# Old\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init"],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    app = KillClaudeApp(ws)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.repo_ctx.is_workspace is True
        # Workspace parent defaults to Global Sweep
        assert app.query_one("#mode-global", RadioButton).value is True

        await pilot.click("#btn-scan-preview")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.step == 2
        # Global PRs and History rewrite must be OFF by default
        assert app.query_one("#chk-global-pr", Checkbox).value is False
        assert app.query_one("#chk-global-history", Checkbox).value is False

        # Clicking Run Global Sweep requires exact typed confirmation "SWEEP ALL"
        await pilot.click("#btn-run-sweep")
        await pilot.pause()
        assert len(app.screen_stack) == 2
        confirm_btn = app.screen.query_one("#btn-modal-confirm", Button)
        assert confirm_btn.disabled is True
        phrase = app.screen.query_one("#confirm-phrase-input", Input)
        phrase.value = "SWEEP ALL"
        await pilot.pause()
        assert confirm_btn.disabled is False
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == 1

        # Mutating guard blocks Ctrl+C and Ctrl+Q
        app.mutating = True
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app.is_running is True
        await pilot.press("ctrl+q")
        await pilot.pause()
        assert app.is_running is True
        app.mutating = False

        # Clean quit via Ctrl+C
        await pilot.press("ctrl+c")
        await pilot.pause()


def test_cooperative_cancellation_aborts_scan_and_stack_detection(tmp_path: Path) -> None:
    import threading

    from kill_claude.guards.registry import detect_stacks
    from kill_claude.scanner import ScanCancelledError, scan_machine, scan_repo

    (tmp_path / "CLAUDE.md").write_text("# Old\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')

    ev = threading.Event()
    ev.set()
    with pytest.raises(ScanCancelledError):
        scan_repo(tmp_path, include_history=True, cancel_event=ev)
    with pytest.raises(ScanCancelledError):
        scan_machine(home_override=tmp_path, cancel_event=ev)
    with pytest.raises(InterruptedError):
        detect_stacks(tmp_path, cancel_event=ev)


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
