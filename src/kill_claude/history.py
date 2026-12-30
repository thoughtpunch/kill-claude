"""Safe git history rewriting via newren/git-filter-repo with mandatory mirror backup."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from kill_claude.patterns import HISTORY_BANNED_PATHS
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


def rewrite_git_history(
    repo: Path,
    *,
    dry_run: bool = True,
    backup_root: Path | None = None,
    strip_paths: bool = True,
    strip_trailers: bool = True,
) -> HistoryRewriteResult:
    """Purge Claude paths and commit trailers from git history using git-filter-repo.

    Always creates a full ``git clone --mirror`` backup before rewriting.
    Never force-pushes automatically.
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

    # Build git-filter-repo command
    cmd = ["git-filter-repo", "--force"]
    if strip_paths:
        cmd.append("--invert-paths")
        for p in HISTORY_BANNED_PATHS:
            cmd.extend(["--path-glob", f"*{p}", "--path-glob", f"*{p}/*"])
    if strip_trailers:
        cmd.extend(["--message-callback", MESSAGE_CALLBACK])
    result.command_ran = cmd

    if dry_run:
        return result

    # Preserve origin URL because git-filter-repo strips remotes by default for safety
    rem_proc = subprocess.run(
        ["git", "-C", str(repo), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    origin_url = rem_proc.stdout.strip() if rem_proc.returncode == 0 else None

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

    # Restore origin remote so the user can inspect and force-push deliberately
    if origin_url:
        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", origin_url],
            capture_output=True,
            text=True,
            check=False,
        )
        result.force_push_hint = (
            f"git -C {repo} push --force-with-lease --all origin && "
            f"git -C {repo} push --force --tags origin"
        )

    result.hits_after = len(scan_git_history(repo))
    return result
