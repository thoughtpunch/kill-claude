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


@pytest.mark.skipif(not has_git_filter_repo(), reason="git-filter-repo not installed")
def test_legacy_message_workspace_and_quoted_paths(tmp_path: Path) -> None:
    from kill_claude.scanner import scan_repo

    repo = tmp_path / "nested"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "i18n.commitEncoding", "ISO-8859-1")
    _git(repo, "remote", "add", "origin", "https://example.invalid/repo.git")
    (repo / "keep").write_text("keep")
    for folder in ["café", "new\nline"]:
        (repo / folder).mkdir()
        (repo / folder / "CLAUDE.md").write_text("legacy")
        _git(repo, "add", ".")
        subprocess.run(["git", "commit", "-F", "-"], cwd=repo, input=b"caf\xe9\n", check=True, capture_output=True)
    report = scan_repo(tmp_path)
    assert len(report.history_hits) == len(report.banned_files) == 2
    result = rewrite_git_history(repo, dry_run=False)
    assert result.error is None and result.hits_after == 0
    assert _git(repo, "remote", "get-url", "origin") == "https://example.invalid/repo.git"
    assert subprocess.check_output(["git", "cat-file", "commit", "HEAD"], cwd=repo).endswith(b"caf\xe9\n")


@pytest.mark.skipif(not has_git_filter_repo(), reason="git-filter-repo not installed")
def test_lease_works_with_removed_tracking_refs(tmp_path: Path) -> None:
    import shlex

    repo = tmp_path / "repo"
    origin = tmp_path / "origin.git"
    repo.mkdir()
    _git(tmp_path, "init", "--bare", str(origin))
    _git(repo, "init", "-b", "main")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "keep").write_text("content")
    (repo / "CLAUDE.md").write_text("rules")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "main")
    old = _git(repo, "rev-parse", "HEAD")
    result = rewrite_git_history(repo, dry_run=False)
    assert not result.error and f"--force-with-lease=refs/heads/main:{old}" in result.force_push_hint
    subprocess.run(shlex.split(result.force_push_hint), check=True, capture_output=True)
    assert _git(origin, "rev-parse", "main") == _git(repo, "rev-parse", "HEAD") != old


@pytest.mark.skipif(not has_git_filter_repo(), reason="git-filter-repo not installed")
def test_lease_rejects_diverged_bare_origin_without_clobbering(tmp_path: Path) -> None:
    import shlex

    repo = tmp_path / "repo"
    peer = tmp_path / "peer"
    origin = tmp_path / "origin.git"
    repo.mkdir()
    _git(tmp_path, "init", "--bare", str(origin))
    _git(repo, "init", "-b", "main")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "keep").write_text("content")
    (repo / "CLAUDE.md").write_text("rules")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "main")
    old = _git(repo, "rev-parse", "HEAD")

    # Another collaborator pushes a newer commit to origin/main
    _git(tmp_path, "clone", str(origin), str(peer))
    _git(peer, "checkout", "main")
    (peer / "upstream.txt").write_text("keep remote work\n")
    _git(peer, "add", "upstream.txt")
    _git(peer, "-c", "user.name=Peer", "-c", "user.email=peer@example.com", "commit", "-m", "peer commit")
    _git(peer, "push", "origin", "main")
    remote_tip = _git(origin, "rev-parse", "main")
    assert remote_tip != old

    result = rewrite_git_history(repo, dry_run=False)
    assert not result.error and result.force_push_hint
    assert f"--force-with-lease=refs/heads/main:{old}" in result.force_push_hint

    push = subprocess.run(shlex.split(result.force_push_hint), capture_output=True, text=True)
    assert push.returncode != 0
    assert _git(origin, "rev-parse", "main") == remote_tip


@pytest.mark.skipif(not has_git_filter_repo(), reason="git-filter-repo not installed")
def test_history_rewrite_authors_prune_branches_and_mcp_workflows(tmp_path: Path) -> None:
    import shlex

    from kill_claude.scanner import scan_git_history

    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))

    repo = tmp_path / "full-hist"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Real Maintainer")
    _git(repo, "config", "user.email", "maintainer@example.com")
    _git(repo, "remote", "add", "origin", str(origin))

    (repo / "app.py").write_text("print('ok')\n")
    (repo / ".mcp.json").write_text('{"mcpServers":{}}\n')
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "claude.yml").write_text("uses: anthropics/claude-code-action@v1\n")
    _git(repo, "add", ".")
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "bot commit"],
        env={
            "PATH": subprocess.os.environ["PATH"],
            "GIT_AUTHOR_NAME": "claude[bot]",
            "GIT_AUTHOR_EMAIL": "claude[bot]@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "claude[bot]",
            "GIT_COMMITTER_EMAIL": "claude[bot]@users.noreply.github.com",
        },
        check=True,
        capture_output=True,
    )
    _git(repo, "branch", "claude/auto-fix")
    _git(repo, "branch", "claude/stale-remote")
    _git(repo, "push", "-u", "origin", "main", "claude/auto-fix", "claude/stale-remote")
    auto_fix_oid = _git(repo, "rev-parse", "refs/remotes/origin/claude/auto-fix")
    stale_oid = _git(repo, "rev-parse", "refs/remotes/origin/claude/stale-remote")

    # Peer pushes a newer commit to origin/claude/stale-remote so leased delete MUST reject it
    peer = tmp_path / "peer"
    _git(tmp_path, "clone", str(origin), str(peer))
    _git(peer, "checkout", "claude/stale-remote")
    (peer / "new.txt").write_text("collaborator work\n")
    _git(peer, "add", "new.txt")
    _git(peer, "-c", "user.name=Peer", "-c", "user.email=peer@example.com", "commit", "-m", "peer work")
    _git(peer, "push", "origin", "claude/stale-remote")
    remote_stale_tip = _git(origin, "rev-parse", "claude/stale-remote")
    assert remote_stale_tip != stale_oid

    res = rewrite_git_history(
        repo,
        dry_run=False,
        backup_root=tmp_path / "bak",
        rewrite_authors=True,
        prune_claude_branches=True,
        include_mcp_workflows=True,
    )
    assert res.error is None
    assert res.hits_after == 0
    assert set(res.pruned_branches) == {"claude/auto-fix", "claude/stale-remote"}
    assert "claude/auto-fix" not in _git(repo, "branch", "--list")
    assert "claude/stale-remote" not in _git(repo, "branch", "--list")
    assert f"--force-with-lease=refs/heads/claude/auto-fix:{auto_fix_oid}" in (res.force_push_hint or "")
    assert f"--force-with-lease=refs/heads/claude/stale-remote:{stale_oid}" in (res.force_push_hint or "")
    assert not (repo / ".mcp.json").exists()
    assert not (repo / ".github" / "workflows" / "claude.yml").exists()
    assert _git(repo, "log", "-1", "--format=%an <%ae>") == "Real Maintainer <maintainer@example.com>"
    assert scan_git_history(repo) == []

    # Execute generated push hints: unchanged claude/auto-fix deletes cleanly; diverged claude/stale-remote rejects!
    for line in (res.force_push_hint or "").splitlines():
        proc = subprocess.run(shlex.split(line), capture_output=True, text=True)
        if "claude/stale-remote" in line:
            assert proc.returncode != 0
        else:
            assert proc.returncode == 0, proc.stderr
    origin_branches = _git(origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    assert "claude/auto-fix" not in origin_branches
    assert "claude/stale-remote" in origin_branches
    assert _git(origin, "rev-parse", "claude/stale-remote") == remote_stale_tip
