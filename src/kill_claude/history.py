"""Safe git history rewriting via newren/git-filter-repo with mandatory mirror backup."""

from __future__ import annotations

import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from kill_claude.patterns import BANNED_COMMIT_PATTERNS, HISTORY_BANNED_PATH_REGEX
from kill_claude.scanner import scan_git_history

HISTORY_MCP_AND_WORKFLOW_REGEX = (
    r"(?i)(^|/)\.mcp\.json$|(^|/)\.github/workflows/claude[^/]*\.ya?ml$"
)


@dataclass
class HistoryRewriteResult:
    repo: Path
    dry_run: bool
    hits_before: int
    hits_after: int = 0
    backup_mirror: str | None = None
    command_ran: list[str] = field(default_factory=list)
    pruned_branches: list[str] = field(default_factory=list)
    force_push_hint: str | None = None
    error: str | None = None


# Surrogateescape preserves non-UTF8 bytes; leave unrelated messages unchanged.
MESSAGE_CALLBACK = f"""
import re
text = message.decode("utf-8", errors="surrogateescape")
for pat in {BANNED_COMMIT_PATTERNS!r}:
    text = re.sub(pat, "", text)
return text.encode("utf-8", errors="surrogateescape")
""".strip()


def has_git_filter_repo() -> bool:
    return shutil.which("git-filter-repo") is not None


def _read_origin_config(repo: Path) -> list[tuple[str, str]]:
    """Capture all remote.origin.* config entries (fetch URL, push URL, refspecs)."""
    proc = subprocess.run(
        ["git", "-C", str(repo), "config", "--get-regexp", r"^remote\.origin\."],
        capture_output=True,
        text=True, errors="surrogateescape",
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


def _build_claude_mailmap(repo: Path, author_name: str, author_email: str) -> str:
    """Build a git-filter-repo --mailmap mapping Claude bot identities to the requested human identity."""
    identities: set[tuple[str, str]] = {
        ("claude[bot]", "claude[bot]@users.noreply.github.com"),
        ("Claude", "noreply@anthropic.com"),
        ("Claude Code", "claude-code@anthropic.com"),
    }
    log = subprocess.run(
        ["git", "-C", str(repo), "log", "--all", "--format=%an%x1f%ae%n%cn%x1f%ce"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if log.returncode == 0:
        for line in log.stdout.splitlines():
            if "\x1f" not in line:
                continue
            name, email = line.split("\x1f", 1)
            if "claude[bot]" in name.lower() or email.lower().endswith("@anthropic.com"):
                identities.add((name.strip(), email.strip()))
    lines = [
        f"{author_name} <{author_email}> {old_name} <{old_email}>"
        for old_name, old_email in sorted(identities)
        if old_email
    ]
    return "\n".join(lines) + "\n"


def rewrite_git_history(
    repo: Path,
    *,
    dry_run: bool = True,
    backup_root: Path | None = None,
    strip_paths: bool = True,
    strip_trailers: bool = True,
    rewrite_authors: bool = False,
    author_name: str | None = None,
    author_email: str | None = None,
    prune_claude_branches: bool = False,
    include_mcp_workflows: bool = False,
) -> HistoryRewriteResult:
    """Purge Claude paths and commit trailers from git history using git-filter-repo.

    Requires a clean working tree, creates a full ``git clone --mirror`` backup first,
    restores full ``remote.origin.*`` settings, and never force-pushes automatically.
    Opt-in flags also support ``--mailmap`` author rewriting for ``claude[bot]`` /
    ``@anthropic.com``, local ``claude/*`` branch pruning, and ``.mcp.json`` /
    ``.github/workflows/claude*.yml`` history purging.
    """
    repo = repo.resolve()
    errors: list[str] = []
    hits_before = scan_git_history(repo, errors=errors)
    result = HistoryRewriteResult(
        repo=repo,
        dry_run=dry_run,
        hits_before=len(hits_before),
        hits_after=len(hits_before),
    )

    if not (repo / ".git").exists():
        result.error = f"{repo} is not a git repository"
        return result

    if errors:
        result.error = "; ".join(errors)
        return result
    if not any((strip_paths, strip_trailers, rewrite_authors, prune_claude_branches, include_mcp_workflows)):
        result.error = "No history rewrite operation selected"
        return result
    needs_filter_repo = any((strip_paths, strip_trailers, rewrite_authors, include_mcp_workflows))
    if needs_filter_repo and not has_git_filter_repo():
        result.error = (
            "git-filter-repo is not installed. Install it first "
            "(e.g. `brew install git-filter-repo` or `pipx install git-filter-repo`)."
        )
        return result

    resolved_name = author_name
    resolved_email = author_email
    if rewrite_authors:
        if not resolved_name:
            gn = subprocess.run(["git", "-C", str(repo), "config", "--get", "user.name"], capture_output=True, text=True, check=False)
            resolved_name = gn.stdout.strip() if gn.returncode == 0 else ""
        if not resolved_email:
            ge = subprocess.run(["git", "-C", str(repo), "config", "--get", "user.email"], capture_output=True, text=True, check=False)
            resolved_email = ge.stdout.strip() if ge.returncode == 0 else ""
        if not resolved_name or not resolved_email:
            result.error = (
                "Author rewriting requires git user.name and user.email (or pass --author-name and --author-email)."
            )
            return result
        if any(ch in resolved_name or ch in resolved_email for ch in ("\n", "\r", "<", ">")):
            result.error = "Author name and email must not contain newlines or angle brackets."
            return result

    path_regexes: list[str] = []
    if strip_paths:
        path_regexes.append(HISTORY_BANNED_PATH_REGEX)
    if include_mcp_workflows:
        path_regexes.append(HISTORY_MCP_AND_WORKFLOW_REGEX)

    cmd = ["git-filter-repo", "--force", "--preserve-commit-encoding", "--preserve-commit-hashes"]
    if path_regexes:
        combined_rx = "(?i)" + "|".join(f"(?:{rx.removeprefix('(?i)')})" for rx in path_regexes)
        cmd.extend(["--invert-paths", "--path-regex", combined_rx])
    if strip_trailers:
        cmd.extend(["--message-callback", MESSAGE_CALLBACK])
    result.command_ran = cmd if needs_filter_repo else []

    if dry_run:
        if prune_claude_branches:
            cl_refs = subprocess.run(
                ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads/claude/"],
                capture_output=True, text=True, errors="surrogateescape", check=False,
            )
            if cl_refs.returncode == 0:
                result.pruned_branches = [b for b in cl_refs.stdout.splitlines() if b.strip()]
        return result

    # Safety gate: refuse to rewrite a dirty working tree / index (uncommitted work isn't in mirror)
    st = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True, errors="surrogateescape",
        check=False,
    )
    if st.returncode != 0 or st.stdout.strip():
        result.error = (
            "Refusing to rewrite git history with uncommitted changes. "
            "Commit or stash your working tree first."
        )
        return result

    if prune_claude_branches:
        cur_branch = subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "--short", "HEAD"],
            capture_output=True, text=True, errors="surrogateescape", check=False,
        )
        if cur_branch.returncode == 0 and cur_branch.stdout.strip().lower().startswith("claude/"):
            result.error = (
                f"Currently checked out on '{cur_branch.stdout.strip()}'. "
                "Check out another branch (e.g. main) before pruning claude/* branches."
            )
            return result

    # Capture complete origin remote config before git-filter-repo strips it
    origin_entries = _read_origin_config(repo)
    # Capture local branch tips AND remote-tracking claude/* tips before filter-repo strips tracking refs.
    # A remote that differs from the captured tip must reject the generated push/delete hint.
    refs = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads"],
        capture_output=True, text=True, errors="surrogateescape", check=False,
    )
    if refs.returncode:
        result.error = "Cannot capture branch tips for recovery"
        return result
    remote_claude_refs: dict[str, str] = {}
    if prune_claude_branches:
        rem_refs = subprocess.run(
            ["git", "-C", str(repo), "for-each-ref", "--format=%(objectname) %(refname)", "refs/remotes/origin/claude/"],
            capture_output=True, text=True, errors="surrogateescape", check=False,
        )
        if rem_refs.returncode == 0:
            for line in rem_refs.stdout.splitlines():
                if " " in line:
                    r_oid, r_ref = line.split(" ", 1)
                    short = r_ref.removeprefix("refs/remotes/origin/")
                    remote_claude_refs[short] = r_oid

    # Mandatory mirror backup before touching a single git object
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    broot = (backup_root or (repo.parent / ".kill-claude-backups")).resolve()
    if broot.is_relative_to(repo):
        result.error = "Choose a mirror location outside the repository"
        return result
    broot.mkdir(parents=True, exist_ok=True, mode=0o700)
    mirror_path = broot / f"{repo.name}-{ts}.git"
    bak_proc = subprocess.run(
        ["git", "clone", "--mirror", "--no-hardlinks", str(repo), str(mirror_path)],
        capture_output=True,
        text=True, errors="surrogateescape",
        check=False,
    )
    if bak_proc.returncode != 0:
        result.error = f"Backup mirror failed; aborting rewrite: {bak_proc.stderr.strip()}"
        return result
    result.backup_mirror = str(mirror_path)

    # Execute git-filter-repo (with temporary --mailmap file if rewrite_authors is enabled)
    mailmap_path: Path | None = None
    try:
        run_cmd = list(cmd)
        if needs_filter_repo:
            if rewrite_authors and resolved_name and resolved_email:
                mailmap_text = _build_claude_mailmap(repo, resolved_name, resolved_email)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".mailmap", delete=False) as mf:
                    mf.write(mailmap_text)
                    mailmap_path = Path(mf.name)
                run_cmd.extend(["--mailmap", str(mailmap_path)])
                result.command_ran = run_cmd
            proc = subprocess.run(run_cmd, cwd=repo, capture_output=True, check=False)
            if proc.returncode:
                detail = proc.stderr.decode(errors="replace").strip()
                result.error = f"git-filter-repo failed (backup at {mirror_path}): {detail}"
    except OSError as exc:
        result.error = f"Rewrite failed (backup at {mirror_path}): {exc}"
    finally:
        if mailmap_path and mailmap_path.exists():
            mailmap_path.unlink(missing_ok=True)

    # The filter can remove origin before failing. Restore only missing entries.
    remaining = _read_origin_config(repo)
    for key, value in origin_entries:
        if (key, value) in remaining:
            remaining.remove((key, value))
            continue
        restored = subprocess.run(["git", "-C", str(repo), "config", "--add", key, value],
                                  capture_output=True, check=False)
        if restored.returncode:
            result.error = f"{result.error or ''} Failed to restore {key}. Backup at {mirror_path}"
            return result
    if result.error:
        return result

    # Prune local claude/* branches AFTER git-filter-repo so tracking refs cannot recreate them.
    if prune_claude_branches:
        post_claude = subprocess.run(
            ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads/claude/"],
            capture_output=True, text=True, errors="surrogateescape", check=False,
        )
        if post_claude.returncode != 0:
            result.error = "Unable to list claude/* branches after history rewrite."
            return result
        for short in [b for b in post_claude.stdout.splitlines() if b.strip()]:
            del_proc = subprocess.run(
                ["git", "-C", str(repo), "branch", "-D", short],
                capture_output=True, text=True, errors="surrogateescape", check=False,
            )
            if del_proc.returncode != 0:
                result.error = f"Failed to delete local branch {short}: {del_proc.stderr.strip()}"
                return result
            result.pruned_branches.append(short)
        verify_claude = subprocess.run(
            ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads/claude/"],
            capture_output=True, text=True, errors="surrogateescape", check=False,
        )
        if verify_claude.returncode != 0 or verify_claude.stdout.strip():
            result.error = "Local claude/* branches still remain after pruning."
            return result

    if origin_entries:
        qrepo = shlex.quote(str(repo))
        hints = []
        seen_delete: set[str] = set()
        for line in refs.stdout.splitlines():
            oid, ref = line.split(" ", 1)
            if ref.lower().startswith("refs/heads/claude/"):
                if prune_claude_branches:
                    short = ref.removeprefix("refs/heads/")
                    expected_oid = remote_claude_refs.get(short, oid)
                    lease = shlex.quote(f"--force-with-lease=refs/heads/{short}:{expected_oid}")
                    hints.append(f"git -C {qrepo} push {lease} origin {shlex.quote(f':refs/heads/{short}')}")
                    seen_delete.add(short)
                continue
            lease = shlex.quote(f"--force-with-lease={ref}:{oid}")
            hints.append(f"git -C {qrepo} push {lease} origin {shlex.quote(ref)}")
        if prune_claude_branches:
            for short, r_oid in sorted(remote_claude_refs.items()):
                if short not in seen_delete:
                    lease = shlex.quote(f"--force-with-lease=refs/heads/{short}:{r_oid}")
                    hints.append(f"git -C {qrepo} push {lease} origin {shlex.quote(f':refs/heads/{short}')}")
        result.force_push_hint = "\n".join(hints) or None

    result.hits_after = len(scan_git_history(repo, errors=errors))
    if errors or result.hits_after:
        result.force_push_hint = None
    if errors:
        result.error = "; ".join(errors)
    return result
