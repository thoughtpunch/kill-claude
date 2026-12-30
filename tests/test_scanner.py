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


def test_dotenv_and_lockfiles_are_scanned_without_leaking_snippets(tmp_path: Path) -> None:
    key = "sk-ant-api03-FAKEKEY1234567890"
    (tmp_path / ".env.local").write_text(f"ANTHROPIC_API_KEY={key}\n")
    (tmp_path / "uv.lock").write_text('name = "anthropic"\n')
    report = scan_repo(tmp_path, include_history=False)
    assert {m.rule for m in report.content_matches} >= {
        "anthropic_api_key", "anthropic_env_var", "anthropic_py_dependency",
    }
    assert all(key not in m.snippet for m in report.content_matches)


def test_oversized_scan_is_incomplete(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("print(1)")
    report = scan_repo(tmp_path, include_history=False, max_file_bytes=1)
    assert report.errors and not report.is_clean


def test_declaude_readme_prose_is_informational_not_blocking(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n\nRemoved Claude and Anthropic on 2026-12-30 (#DeClaude).\n")
    (tmp_path / "CHANGELOG.md").write_text("## 2026-12-30\n- Removed Claude tooling.\n")
    report = scan_repo(tmp_path, include_history=False)
    assert report.is_clean
    assert not report.content_matches
    assert len(report.informational_matches) == 2

    # Real secrets or SDK imports inside README.md still block alongside benign prose!
    (tmp_path / "README.md").write_text(
        "# Demo\n\nRemoved Claude on 2026-12-30 (#DeClaude).\n"
        "import anthropic\n"
        "ANTHROPIC_API_KEY=sk-ant-api03-FAKEKEY1234567890\n"
    )
    (tmp_path / "requirements.txt").write_text("anthropic>=0.40\n")
    dirty = scan_repo(tmp_path, include_history=False)
    assert not dirty.is_clean
    assert {"anthropic_api_key", "anthropic_env_var", "anthropic_py_sdk"} <= {
        m.rule for m in dirty.content_matches if m.path == "README.md"
    }
    assert any(m.path == "README.md" for m in dirty.informational_matches)
    assert all(m.path != "requirements.txt" for m in dirty.informational_matches)


def test_scanner_admits_license_mdx_pipfile_and_blocks_code_named_readme(tmp_path: Path) -> None:
    (tmp_path / "LICENSE").write_text("MIT\nANTHROPIC_API_KEY=sk-ant-api03-SYNTHETICLICENSEKEY\n")
    (tmp_path / "guide.mdx").write_text("# Guide\n\nANTHROPIC_API_KEY=sk-ant-api03-SYNTHETICMDXKEY\n")
    (tmp_path / "Pipfile").write_text('[packages]\nanthropic = "*"\n')
    (tmp_path / "README.py").write_text("# Claude helper\n")
    (tmp_path / "license-check.sh").write_text("# Anthropic check\n")

    report = scan_repo(tmp_path, include_history=False)
    assert not report.is_clean
    matched_paths = {m.path for m in report.content_matches}
    assert {"LICENSE", "guide.mdx", "Pipfile", "README.py", "license-check.sh"} <= matched_paths
    info_paths = {m.path for m in report.informational_matches}
    assert "README.py" not in info_paths
    assert "license-check.sh" not in info_paths


def test_scan_machine_detects_darwin_keychain_metadata_only(tmp_path: Path, monkeypatch) -> None:
    from kill_claude.scanner import review_only_machine_paths

    called: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="keychain: ...", stderr="")

    monkeypatch.setattr("kill_claude.scanner.sys.platform", "darwin")
    monkeypatch.setattr("kill_claude.scanner.shutil.which", lambda name: "/usr/bin/security")
    monkeypatch.setattr("kill_claude.scanner.subprocess.run", fake_run)

    items = review_only_machine_paths(tmp_path, include_keychain=True)
    assert "keychain:Claude Code-credentials" in items
    assert called and "-w" not in called[0]
