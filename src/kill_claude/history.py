"""Safe git history rewriting via newren/git-filter-repo with mandatory mirror backup."""

from __future__ import annotations

import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from kill_claude.scanner import scan_git_history


@dataclass
class HistoryRewriteResult:
    repo: Path
    dry_run: bool
    hits_before: int
    hits_after: int = 0
    backup_mirror: str | None = None
    command_ran: list[str] = field(default_factory=list)
    force_push_hint: str | None = None
    error: str | None = None


# Exact path-component, case-insensitive regex for git-filter-repo --invert-paths
HISTORY_BANNED_PATH_REGEX = r"(?i)(^|/)(claude\.md|claude\.local\.md|\.claudeignore|\.claude/|\.claude-plugin/)"

MESSAGE_CALLBACK = r"""
import re
text = message.decode("utf-8", errors="replace")
patterns = [
    r"(?im)^\s*Co-Authored-By:\s*Claude[^\n]*\n?",
    r"(?im)^\s*Co-Authored-By:[^\n]*noreply@anthropic\.com[^\n]*\n?",
    r"(?im)^\s*(?:🤖\s*)?Generated with \[?Claude Code\]?[^\n]*\n?",
    r"(?im)^\s*Claude-Session-Id:[^\n]*\n?",
]
for pat in patterns:
    text = re.sub(pat, "", text)
text = re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"
return text.encode("utf-8")
""".strip()


def has_git_filter_repo() -> bool:
    return shutil.which("git-filter-repo") is not None


def _read_origin_config(repo: Path) -> list[tuple[str, str]]:
    """Capture all remote.origin.* config entries (fetch URL, push URL, refspecs)."""
    proc = subprocess.run(
        ["git", "-C", str(repo), "config", "--get-regexp", r"^remote\.origin\."],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    entries: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if " " in line:
            k, v = line.split(" ", 1)
            entries.append((k, v))
    return entries


def rewrite_git_history(
    repo: Path,
    *,
    dry_run: bool = True,
    backup_root: Path | None = None,
    strip_paths: bool = True,
    strip_trailers: bool = True,
) -> HistoryRewriteResult:
    """Purge Claude paths and commit trailers from git history using git-filter-repo.

    Requires a clean working tree, creates a full ``git clone --mirror`` backup first,
    restores full ``remote.origin.*`` settings, and never force-pushes automatically.
    """
    repo = repo.resolve()
    hits_before = scan_git_history(repo)
    result = HistoryRewriteResult(
        repo=repo,
        dry_run=dry_run,
        hits_before=len(hits_before),
        hits_after=len(hits_before),
    )

    if not (repo / ".git").exists():
        result.error = f"{repo} is not a git repository"
        return result

    if not has_git_filter_repo():
        result.error = (
            "git-filter-repo is not installed. Install it first "
            "(e.g. `brew install git-filter-repo` or `pipx install git-filter-repo`)."
        )
        return result

    cmd = ["git-filter-repo", "--force"]
    if strip_paths:
        cmd.extend(["--invert-paths", "--path-regex", HISTORY_BANNED_PATH_REGEX])
    if strip_trailers:
        cmd.extend(["--message-callback", MESSAGE_CALLBACK])
    result.command_ran = cmd

    if dry_run:
        return result

    # Safety gate: refuse to rewrite a dirty working tree / index (uncommitted work isn't in mirror)
    st = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    if st.returncode != 0 or st.stdout.strip():
        result.error = (
            "Refusing to rewrite git history with uncommitted changes. "
            "Commit or stash your working tree first."
        )
        return result

    # Capture complete origin remote config before git-filter-repo strips it
    origin_entries = _read_origin_config(repo)

    # Mandatory mirror backup before touching a single git object
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    broot = (backup_root or (repo.parent / ".kill-claude-backups")).resolve()
    broot.mkdir(parents=True, exist_ok=True)
    mirror_path = broot / f"{repo.name}-{ts}.git"
    bak_proc = subprocess.run(
        ["git", "clone", "--mirror", str(repo), str(mirror_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if bak_proc.returncode != 0:
        result.error = f"Backup mirror failed; aborting rewrite: {bak_proc.stderr.strip()}"
        return result
    result.backup_mirror = str(mirror_path)

    # Execute git-filter-repo
    proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        result.error = f"git-filter-repo failed (backup intact at {mirror_path}): {proc.stderr.strip()}"
        return result

    # Restore complete origin remote config (URL, pushurl, refspecs) and verify
    if origin_entries:
        restore_failed = False
        for key, val in origin_entries:
            rc = subprocess.run(
                ["git", "-C", str(repo), "config", "--add", key, val],
                capture_output=True,
                text=True,
                check=False,
            )
            if rc.returncode != 0:
                restore_failed = True
                result.error = f"History rewritten, but restoring {key} failed: {rc.stderr.strip()}"
                break
        if not restore_failed:
            qrepo = shlex.quote(str(repo))
            result.force_push_hint = (
                f"git -C {qrepo} push --force-with-lease --all origin && "
                f"git -C {qrepo} push --force --tags origin"
            )

    result.hits_after = len(scan_git_history(repo))
    return result
