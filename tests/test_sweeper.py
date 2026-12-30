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
