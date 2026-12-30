"""Tests for read-only repo, history, and machine scanners."""

from __future__ import annotations

import subprocess
from pathlib import Path

from kill_claude.scanner import scan_machine, scan_repo


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_scan_repo_detects_files_dirs_mcps_symlinks_and_sdks(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Old Claude rules\n")
    (tmp_path / "AGENTS.md").symlink_to("CLAUDE.md")
    (tmp_path / ".claude" / "skills" / "demo").mkdir(parents=True)
    (tmp_path / ".claude" / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n")
    (tmp_path / ".mcp.json").write_text('{"mcpServers": {}}')
    (tmp_path / "app.py").write_text("import anthropic\nKEY = 'sk-ant-api03-FAKEKEY1234567890'\n")

    report = scan_repo(tmp_path, include_history=False)
    assert not report.is_clean
    assert "CLAUDE.md" in report.banned_files
    assert ".claude" in report.banned_dirs
    assert ".mcp.json" in report.mcp_files
    assert any("AGENTS.md -> CLAUDE.md" in s for s in report.reverse_symlinks)
    rules = {m.rule for m in report.content_matches}
    assert "anthropic_py_sdk" in rules
    assert "anthropic_api_key" in rules
    # Ensure secret value is redacted in output snippet
    key_match = [m for m in report.content_matches if m.rule == "anthropic_api_key"][0]
    assert "FAKEKEY" not in key_match.snippet


def test_scan_git_history_detects_trailers_and_paths(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    (tmp_path / "CLAUDE.md").write_text("hello\n")
    _git(tmp_path, "add", "CLAUDE.md")
    _git(
        tmp_path,
        "commit",
        "-m",
        "feat: initial\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
    )

    report = scan_repo(tmp_path, include_history=True)
    kinds = {h.kind for h in report.history_hits}
    assert "commit_message" in kinds
    assert "banned_path" in kinds


def test_scan_machine_uses_home_override(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude.json").write_text("{}")
    traces = scan_machine(home_override=tmp_path)
    assert len(traces) == 2
