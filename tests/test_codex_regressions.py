"""Regression tests for Codex peer-review P0/P1/P2 findings."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from kill_claude.guards.registry import install_guards
from kill_claude.history import has_git_filter_repo, rewrite_git_history
from kill_claude.scanner import scan_repo
from kill_claude.sweeper import sweep_repo


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], check=check, capture_output=True, text=True)


def test_p0_sweeper_keeps_invalid_mcp_and_unmigrated_settings(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text("{not valid json")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"hooks": {}}')

    res = sweep_repo(tmp_path, migrate=True, dry_run=False)
    assert (tmp_path / ".mcp.json").exists()
    assert (tmp_path / ".claude" / "settings.json").exists()
    assert len(res.warnings) >= 2


def test_p0_sweeper_rescues_symlink_pointing_into_dot_claude(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "guide.md").write_text("# Real guide from .claude\n")
    (tmp_path / "AGENTS.md").symlink_to(".claude/guide.md")

    sweep_repo(tmp_path, migrate=True, dry_run=False)
    agents = tmp_path / "AGENTS.md"
    assert agents.exists() and not agents.is_symlink()
    assert "Real guide" in agents.read_text()
    assert not (tmp_path / ".claude").exists()


def test_p0_guard_preserves_existing_precommit_and_hookspath(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "core.hooksPath", ".husky")
    (tmp_path / ".pre-commit-config.yaml").write_text("# existing custom pre-commit\n")

    res = install_guards(tmp_path, stack_ids=["javascript"], dry_run=False, activate_githooks=True)
    assert (tmp_path / ".pre-commit-config.yaml").read_text() == "# existing custom pre-commit\n"
    assert _git(tmp_path, "config", "--get", "core.hooksPath").stdout.strip() == ".husky"
    assert len(res.skipped_conflicts) >= 2


def test_p1_guard_does_not_block_its_own_javascript_eslint_fragment(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")

    install_guards(tmp_path, stack_ids=["javascript"], dry_run=False, activate_githooks=True)
    _git(tmp_path, "add", ".")
    ok = _git(tmp_path, "commit", "-m", "chore: install kill-claude guards", check=False)
    assert ok.returncode == 0, ok.stderr


@pytest.mark.skipif(not has_git_filter_repo(), reason="git-filter-repo not installed")
def test_p0_history_refuses_dirty_tree_and_preserves_similar_filename(tmp_path: Path) -> None:
    repo = tmp_path / "hist"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test Dev")
    _git(repo, "config", "user.email", "dev@example.com")
    (repo / "NOT_CLAUDE.md").write_text("# Keep me\n")
    (repo / "claude.md").write_text("# Lowercase banned\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # Dirty tree must be refused
    (repo / "uncommitted.txt").write_text("wip")
    refused = rewrite_git_history(repo, dry_run=False, backup_root=tmp_path / "bak")
    assert refused.error and "uncommitted changes" in refused.error
    (repo / "uncommitted.txt").unlink()

    # Clean tree rewrites lowercase claude.md while keeping NOT_CLAUDE.md
    ok = rewrite_git_history(repo, dry_run=False, backup_root=tmp_path / "bak")
    assert ok.error is None
    assert (repo / "NOT_CLAUDE.md").exists()
    assert not (repo / "claude.md").exists()


def test_p2_scan_counts_reverse_symlink_alone(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").symlink_to("missing_claude.md")
    rep = scan_repo(tmp_path, include_history=False)
    assert not rep.is_clean
    assert rep.total_findings == 1


def test_pass2_mcp_conflict_and_nested_commands_keep_sources(tmp_path: Path) -> None:
    # Conflicting .mcp.json must NOT be deleted
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "mcp_config.json").write_text(
        '{"mcpServers": {"docs": {"url": "https://old.example/mcp"}}}'
    )
    (tmp_path / ".mcp.json").write_text(
        '{"mcpServers": {"docs": {"url": "https://new.example/mcp"}}}'
    )
    # Nested .claude/commands/opsx/ must NOT be silently deleted
    (tmp_path / ".claude" / "commands" / "opsx").mkdir(parents=True)
    (tmp_path / ".claude" / "commands" / "opsx" / "custom.md").write_text("# custom\n")

    res = sweep_repo(tmp_path, migrate=True, dry_run=False)
    assert (tmp_path / ".mcp.json").exists()
    assert (tmp_path / ".claude" / "commands" / "opsx" / "custom.md").exists()
    assert len(res.warnings) >= 2


def test_pass2_machine_backup_has_private_permissions(tmp_path: Path) -> None:
    import stat

    from kill_claude.sweeper import sweep_machine

    (tmp_path / ".claude.json").write_text("{}")
    bdir = tmp_path / "priv-bak"
    res = sweep_machine(dry_run=False, backup_dir=bdir, home_override=tmp_path)
    assert res.backup_archive is not None
    assert stat.S_IMODE(bdir.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(res.backup_archive).stat().st_mode) == 0o600


def test_pass2_guard_preserves_active_dot_git_hooks(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    hook = tmp_path / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    res = install_guards(tmp_path, stack_ids=["python"], dry_run=False, activate_githooks=True)
    assert not res.git_hooks_configured
    assert any(".git/hooks" in c for c in res.skipped_conflicts)
