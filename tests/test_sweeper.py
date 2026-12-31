"""Tests for safe migration & sweeping engine."""

from __future__ import annotations

import json
import tarfile
import tomllib
from pathlib import Path

from kill_claude.sweeper import sweep_machine, sweep_repo


def test_sweep_repo_rescues_reverse_symlink_and_ports_all(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Rules\nUse Claude Code with .claude/skills/.\n")
    (tmp_path / "AGENTS.md").symlink_to("CLAUDE.md")
    (tmp_path / ".claude" / "skills" / "my-skill").mkdir(parents=True)
    (tmp_path / ".claude" / "skills" / "my-skill" / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: demo\n---\nBody\n"
    )
    (tmp_path / ".claude" / "commands").mkdir(parents=True)
    (tmp_path / ".claude" / "commands" / "deploy.md").write_text(
        "---\ndescription: Deploy service\n---\nRun deploy for $ARGUMENTS\n"
    )
    (tmp_path / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"docs": {"url": "https://docs.example.com/mcp"}}})
    )
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"name": "demo-plugin"}')

    # Dry-run must not mutate anything
    dry = sweep_repo(tmp_path, migrate=True, dry_run=True)
    assert dry.dry_run
    assert (tmp_path / "CLAUDE.md").exists()
    assert (tmp_path / "AGENTS.md").is_symlink()

    # Apply must migrate safely and delete Claude traces
    applied = sweep_repo(tmp_path, migrate=True, dry_run=False)
    assert not applied.dry_run
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / ".claude").exists()
    assert not (tmp_path / ".mcp.json").exists()
    assert not (tmp_path / ".claude-plugin").exists()

    # Reverse symlink promoted to standalone neutralized AGENTS.md
    agents = tmp_path / "AGENTS.md"
    assert agents.exists() and not agents.is_symlink()
    text = agents.read_text()
    assert "Claude Code" not in text
    assert ".agents/skills/" in text

    # Skills & commands ported
    assert (tmp_path / ".agents" / "skills" / "my-skill" / "SKILL.md").exists()
    deploy_skill = (tmp_path / ".agents" / "skills" / "deploy" / "SKILL.md").read_text()
    assert "name: deploy" in deploy_skill
    assert "$ARGUMENTS" not in deploy_skill

    # Dual MCP emit valid JSON + TOML
    ag_mcp = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text())
    assert ag_mcp["mcpServers"]["docs"]["url"] == "https://docs.example.com/mcp"
    cx_toml = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text())
    assert cx_toml["mcp_servers"]["docs"]["url"] == "https://docs.example.com/mcp"

    # Plugin manifests ported
    assert json.loads((tmp_path / "plugin.json").read_text())["name"] == "demo-plugin"
    assert json.loads((tmp_path / ".codex-plugin" / "plugin.json").read_text())["name"] == "demo-plugin"


def test_sweep_machine_detaches_codex_symlink_and_archives(tmp_path: Path) -> None:
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "CLAUDE.md").write_text("# Global instructions\n")
    (tmp_path / ".claude.json").write_text('{"mcpServers": {}}')
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "AGENTS.md").symlink_to(claude_dir / "CLAUDE.md")

    res = sweep_machine(dry_run=False, backup_dir=tmp_path / "backups", home_override=tmp_path)
    assert not claude_dir.exists()
    assert not (tmp_path / ".claude.json").exists()
    assert (codex_dir / "AGENTS.md").exists()
    assert (tmp_path / ".agents" / "AGENTS.md").exists()
    assert res.backup_archive is not None
    with tarfile.open(res.backup_archive, "r:gz") as tar:
        names = tar.getnames()
        assert ".claude.json" in names


def test_repository_backup_and_unmigrated_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text("Project guidance")
    (repo / "CLAUDE.local.md").write_text("Private guidance")
    (repo / ".claude" / "skills").mkdir(parents=True)
    (repo / ".claude" / "skills" / "notes.txt").write_text("Keep me")
    (repo / ".claude" / "skills" / ".hidden").write_text("Keep me too")
    (repo / ".claude-plugin").mkdir()
    (repo / ".claude-plugin" / "unmigrated.json").write_text("{}")
    result = sweep_repo(repo, dry_run=False)
    assert result.backup_archive
    archive = Path(result.backup_archive)
    assert archive.stat().st_mode & 0o777 == 0o600
    with tarfile.open(archive) as tar:
        assert tar.extractfile("CLAUDE.md").read() == b"Project guidance"
        assert tar.extractfile("CLAUDE.local.md").read() == b"Private guidance"
    assert not (repo / "CLAUDE.md").exists()
    assert (repo / "CLAUDE.local.md").exists()
    assert (repo / ".claude" / "skills" / "notes.txt").exists()
    assert (repo / ".claude" / "skills" / ".hidden").exists()
    assert (repo / ".claude-plugin" / "unmigrated.json").exists()


def test_source_symlinks_are_not_copied(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    confidential = tmp_path / "private.txt"
    confidential.write_text("private")
    (repo / "CLAUDE.md").symlink_to(confidential)
    skill = repo / ".claude" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "private.txt").symlink_to(confidential)
    result = sweep_repo(repo, dry_run=False)
    assert result.warnings
    assert (repo / "CLAUDE.md").is_symlink()
    assert not (repo / "AGENTS.md").exists()
    assert not (repo / ".agents" / "skills" / "demo").exists()


def test_mcp_args_conflict_keeps_original(tmp_path: Path) -> None:
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('[mcp_servers.demo]\ncommand = "cmd"\nargs = ["first"]\n')
    (tmp_path / ".mcp.json").write_text('{"mcpServers":{"demo":{"command":"cmd","args":["second"]}}}')
    result = sweep_repo(tmp_path, dry_run=False)
    assert result.warnings
    assert (tmp_path / ".mcp.json").exists()
    assert not (tmp_path / ".agents" / "mcp_config.json").exists()


def test_backup_covers_nested_sources_and_multiple_instruction_links(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    rules = root / ".agents" / "CLAUDE.md"
    rules.parent.mkdir(parents=True)
    rules.write_text("Claude Code")
    for name in ("AGENTS.md", "GEMINI.md"):
        (rules.parent / name).symlink_to("CLAUDE.md")
    result = sweep_repo(root, dry_run=False, migrate=False)
    assert not result.warnings
    assert not rules.exists()
    for name in ("AGENTS.md", "GEMINI.md"):
        assert (rules.parent / name).read_text() == "coding agents"
    with tarfile.open(result.backup_archive) as archive:
        assert archive.extractfile(".agents/CLAUDE.md").read() == b"Claude Code"
        assert archive.getmember(".agents/AGENTS.md").issym()


def test_invalid_mcp_and_failed_backup_leave_sources(tmp_path: Path, monkeypatch) -> None:
    mcp = tmp_path / ".mcp.json"
    for invalid in [{"args": "--flag"}, {"env": []}, {"headers": "invalid"}]:
        config = {"url": "https://example.invalid"} if "headers" in invalid else {"command": "demo"}
        mcp.write_text(json.dumps({"demo": config | invalid}))
        assert sweep_repo(tmp_path, dry_run=False).warnings
        assert mcp.exists() and not (tmp_path / ".codex").exists()
    def fail(*args):
        raise OSError("full disk")
    monkeypatch.setattr("kill_claude.sweeper._backup_repo", fail)
    assert sweep_repo(tmp_path, dry_run=False, force_delete=True).failed
    assert mcp.exists()


def test_machine_link_names_and_review_only_profiles(tmp_path: Path) -> None:
    (tmp_path / "custom").mkdir()
    (tmp_path / ".claude").symlink_to("custom")
    (tmp_path / ".claude-work").mkdir()
    result = sweep_machine(home_override=tmp_path, dry_run=False)
    assert (tmp_path / ".claude-work").exists() and result.warnings
    with tarfile.open(result.backup_archive) as archive:
        assert archive.getmember(".claude").linkname == "custom"


def test_sweeper_refuses_reverse_symlink_chain_to_arbitrary_secret_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("DATABASE_PASSWORD=synthetic-secret\n")
    (tmp_path / "CLAUDE.md").symlink_to(".env")
    (tmp_path / "AGENTS.md").symlink_to("CLAUDE.md")

    res = sweep_repo(tmp_path, dry_run=False)
    assert res.warnings
    assert any("approved Claude instruction files" in w for w in res.warnings)
    assert (tmp_path / "AGENTS.md").is_symlink()
    assert (tmp_path / "CLAUDE.md").is_symlink()


def test_sweep_machine_refuses_codex_symlink_chain_to_arbitrary_secret(tmp_path: Path) -> None:
    (tmp_path / "secret.key").write_text("PRIVATE_KEY_MATERIAL\n")
    (tmp_path / "other-project").mkdir()
    (tmp_path / "other-project" / "CLAUDE.md").write_text("# Unrelated repo instructions\n")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "CLAUDE.md").symlink_to(tmp_path / "other-project" / "CLAUDE.md")
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "AGENTS.md").symlink_to(tmp_path / ".claude" / "CLAUDE.md")

    res = sweep_machine(home_override=tmp_path, dry_run=False)
    assert any("approved ~/.claude instruction files" in w for w in res.warnings)
    assert not (tmp_path / ".agents" / "AGENTS.md").exists()
    assert (tmp_path / ".claude").exists()
