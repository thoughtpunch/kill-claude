"""Tests for #DeClaude statement PR creation and idempotent doc updates."""

from __future__ import annotations

import subprocess
from pathlib import Path

from click.testing import CliRunner

from kill_claude.cli import main
from kill_claude.pr import open_statement_pr, render_statement, update_statement_docs


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_render_statement_includes_declaude_pillars_and_never_mentions_random_user() -> None:
    out = render_statement(preset="declaude", date_str="2026-12-30", mitnc_note=True, mention_org=True)
    assert "Privacy & Trust" in out["pr_body"]
    assert "Research Freedom" in out["pr_body"]
    assert "Developer Autonomy" in out["pr_body"]
    assert "the-shop/mitnc" in out["pr_body"]
    assert "LiteLoaderCC/claude-risk-control-report" in out["pr_body"]
    assert "@anthropics" in out["pr_body"]
    assert "@claude " not in out["pr_body"]


def test_update_statement_docs_is_idempotent(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n\nExisting intro.\n")
    rendered = render_statement(preset="declaude", date_str="2026-12-30")

    first = update_statement_docs(
        tmp_path,
        readme_section=rendered["readme_section"],
        changelog_entry=rendered["changelog_entry"],
        date_str="2026-12-30",
        dry_run=False,
    )
    assert set(first) == {"README.md", "CHANGELOG.md"}
    assert "#DeClaude" in (tmp_path / "README.md").read_text()
    assert "## [Unreleased] - 2026-12-30" in (tmp_path / "CHANGELOG.md").read_text()

    # Running a second time must be a no-op
    second = update_statement_docs(
        tmp_path,
        readme_section=rendered["readme_section"],
        changelog_entry=rendered["changelog_entry"],
        date_str="2026-12-30",
        dry_run=False,
    )
    assert second == []


def test_open_statement_pr_dry_run_and_dirty_tree_gate(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    (tmp_path / "CLAUDE.md").write_text("# Legacy rules\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")

    # Dirty tree refused by default
    (tmp_path / "wip.txt").write_text("dirty")
    refused = open_statement_pr(tmp_path, dry_run=True)
    assert refused.error and "uncommitted changes" in refused.error
    (tmp_path / "wip.txt").unlink()

    # Clean dry-run previews PR body without modifying repo
    preview = open_statement_pr(tmp_path, dry_run=True, with_guards=True, mitnc_note=True)
    assert preview.error is None
    assert preview.base_branch == "main"
    assert "the-shop/mitnc" in preview.pr_body
    assert (tmp_path / "CLAUDE.md").exists()

    # CLI dry-run smoke test
    runner = CliRunner()
    r = runner.invoke(main, ["pr", str(tmp_path), "--mitnc-note"])
    assert r.exit_code == 0
    assert "DRY-RUN" in r.output
    assert "the-shop/mitnc" in r.output


def test_open_statement_pr_apply_with_mocked_git_and_gh(tmp_path: Path, monkeypatch) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    (tmp_path / "CLAUDE.md").write_text("# Legacy rules\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")

    calls: list[list[str]] = []
    real_run = subprocess.run

    def fake_run(cmd, cwd=None, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["git", "push"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:3] == ["gh", "pr", "create"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/example/demo/pull/42\n", stderr="")
        if cmd[:3] == ["gh", "pr", "comment"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, cwd=cwd, **kwargs)

    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr("kill_claude.pr.subprocess.run", fake_run)

    res = open_statement_pr(
        tmp_path,
        preset="declaude",
        with_sweep=True,
        with_guards=False,
        with_docs=True,
        mitnc_note=True,
        mention_org=True,
        post_comment=True,
        dry_run=False,
        date_str="2026-12-30",
    )
    assert res.error is None
    assert res.pr_url == "https://github.com/example/demo/pull/42"
    assert not (tmp_path / "CLAUDE.md").exists()
    assert (tmp_path / "AGENTS.md").exists()
    assert (tmp_path / "README.md").exists()
    assert (tmp_path / "CHANGELOG.md").exists()
    assert any(c[:3] == ["gh", "pr", "create"] for c in calls)
    assert any(c[:3] == ["gh", "pr", "comment"] for c in calls)


def test_pr_blocks_ignored_mcp_dirty_files_and_existing_branch(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")
    _git(tmp_path, "init", "-b", "main")
    (tmp_path / ".gitignore").write_text(".mcp.json\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init")
    mcp = tmp_path / ".mcp.json"
    mcp.write_text('{"demo":{"command":"test","env":{"TOKEN":"private"}}}')
    assert "MCP" in open_statement_pr(tmp_path, dry_run=False).error
    assert not (tmp_path / ".agents").exists()
    mcp.unlink()
    dirty = tmp_path / ".env"
    dirty.write_text("private")
    assert "uncommitted" in open_statement_pr(tmp_path, dry_run=False, allow_dirty=True).error
    dirty.unlink()
    _git(tmp_path, "branch", "existing")
    assert "Cannot create" in open_statement_pr(tmp_path, branch="existing", dry_run=False).error
