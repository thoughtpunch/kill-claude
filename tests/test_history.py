"""Tests for git-filter-repo history rewriting with mandatory mirror backup."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from kill_claude.history import has_git_filter_repo, rewrite_git_history


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return proc.stdout.strip()


@pytest.mark.skipif(not has_git_filter_repo(), reason="git-filter-repo not installed")
def test_rewrite_git_history_purges_paths_and_trailers_with_backup(tmp_path: Path) -> None:
    repo = tmp_path / "sample-repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test Dev")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "remote", "add", "origin", "https://github.com/example/sample-repo.git")

    (repo / "README.md").write_text("# Sample\n")
    (repo / "CLAUDE.md").write_text("# Secret Claude instructions\n")
    (repo / "CLAUDE.md.example").write_text("Keep example")
    (repo / "nested").mkdir()
    (repo / "nested" / "claude.md").write_text("Remove this too")
    _git(repo, "add", ".")
    _git(
        repo,
        "commit",
        "-m",
        "feat: add app\n\n🤖 Generated with [Claude Code](https://claude.ai)\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
    )

    # Dry-run leaves history untouched
    dry = rewrite_git_history(repo, dry_run=True, backup_root=tmp_path / "backups")
    assert dry.error is None
    assert dry.hits_before >= 2
    assert dry.backup_mirror is None

    # Apply creates mirror backup, purges CLAUDE.md + trailers, restores origin
    res = rewrite_git_history(repo, dry_run=False, backup_root=tmp_path / "backups")
    assert res.error is None
    assert res.hits_after == 0
    assert res.backup_mirror is not None and Path(res.backup_mirror).exists()
    assert not (repo / "CLAUDE.md").exists()
    assert (repo / "README.md").exists()
    assert (repo / "CLAUDE.md.example").exists()
    assert not (repo / "nested" / "claude.md").exists()
    assert "Co-Authored-By: Claude" not in _git(repo, "log", "-1", "--format=%B")
    assert _git(repo, "remote", "get-url", "origin") == "https://github.com/example/sample-repo.git"
    assert res.force_push_hint is not None


def test_exact_path_and_attribution_patterns() -> None:
    import re

    from kill_claude.history import HISTORY_BANNED_PATH_REGEX, MESSAGE_CALLBACK

    assert re.search(HISTORY_BANNED_PATH_REGEX, "docs/CLAUDE.md")
    assert not re.search(HISTORY_BANNED_PATH_REGEX, "docs/CLAUDE.md.example")
    assert not re.search(HISTORY_BANNED_PATH_REGEX, "docs/CLAUDE.md.bak")
    namespace = {}
    exec("def callback(message):\n" + "\n".join("    " + line for line in MESSAGE_CALLBACK.splitlines()), namespace)
    callback = namespace["callback"]
    original = b"Human message\n\n\nCo-Authored-By: Claudette <human@example.com>\n\xff"
    assert callback(original) == original
    assert callback(b"Human message\nCo-Authored-By: Claude <noreply@anthropic.com>\n") == b"Human message\n"
