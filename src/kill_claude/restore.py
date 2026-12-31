"""Safe one-command backup restoration (`kill-claude restore`).

Supports restoring all three backup types produced by kill-claude:
1. Repository backup tarballs (`repository-backup.tar.gz`)
2. Machine backup tarballs (`claude-machine-backup-*.tar.gz`)
3. Git mirror backups (`*.git` bare mirror directories created before history rewrites)

Archive extraction uses strict lexical path validation, rejects TarSlip/device/
FIFO/escaping-symlink/root-overwrite entries, checks symlink ancestors before every
write, writes regular files atomically via O_CREAT|O_EXCL temp files (0o600) with
fchmod, and preserves private directory permissions. Dry-run by default.
"""

from __future__ import annotations

import os
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RestoreResult:
    backup: Path
    target: Path
    kind: str  # "tarball" | "git_mirror" | "unknown"
    dry_run: bool
    restored: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


def _is_git_mirror(path: Path) -> bool:
    if not path.is_dir():
        return False
    return (path / "HEAD").is_file() and (path / "objects").is_dir() and (path / "refs").is_dir()


def _normalize_rel_parts(raw_name: str) -> tuple[str, ...]:
    if not raw_name or raw_name.startswith(("/", "\\")):
        raise ValueError(f"Refusing absolute tar member path: {raw_name!r}")
    if "\\" in raw_name:
        raise ValueError(f"Refusing backslash tar member path: {raw_name!r}")
    raw_parts = Path(raw_name).parts
    if ".." in raw_parts:
        raise ValueError(f"Refusing path traversal tar member: {raw_name!r}")
    clean = tuple(p for p in raw_parts if p not in {"", "."})
    return clean


def _ensure_no_symlink_ancestors(lexical_dest: Path, target_root: Path) -> None:
    """Verify no ancestor between target_root and lexical_dest.parent is a symlink."""
    cur = lexical_dest.parent
    while cur != target_root:
        if cur.is_symlink():
            raise ValueError(f"Refusing to write through symlinked ancestor: {cur}")
        if cur == cur.parent:
            raise ValueError(f"Destination escaped target root: {lexical_dest}")
        cur = cur.parent


def _validate_tar_member(
    member: tarfile.TarInfo,
    target_root: Path,
    seen_regular: set[tuple[str, ...]],
    seen_entries: dict[tuple[str, ...], str],
) -> tuple[tuple[str, ...], Path]:
    """Validate tar member safety against TarSlip, root deletion, specials, and link escapes."""
    if member.isdev() or member.isfifo():
        raise ValueError(f"Refusing special device/FIFO tar member: {member.name!r}")

    parts = _normalize_rel_parts(member.name)
    if not parts:
        if member.isdir():
            return (), target_root
        raise ValueError(f"Refusing non-directory tar member targeting root: {member.name!r}")

    kind = "dir" if member.isdir() else "sym" if member.issym() else "lnk" if member.islnk() else "file"
    prev_kind = seen_entries.get(parts)
    if prev_kind is not None and (prev_kind != "dir" or kind != "dir"):
        raise ValueError(f"Refusing conflicting duplicate archive entry: {member.name!r}")
    # Also ensure no earlier non-directory entry is an ancestor of this entry
    for i in range(1, len(parts)):
        anc = parts[:i]
        if anc in seen_entries and seen_entries[anc] != "dir":
            raise ValueError(f"Refusing archive entry nested under non-directory {Path(*anc)!r}: {member.name!r}")
    seen_entries[parts] = kind

    lexical_dest = target_root.joinpath(*parts)

    if member.issym():
        link_raw = member.linkname
        if not link_raw:
            raise ValueError(f"Empty symlink target in archive: {member.name!r}")
        if link_raw.startswith(("/", "\\")):
            link_dest = Path(link_raw).resolve(strict=False)
        else:
            link_dest = (lexical_dest.parent / link_raw).resolve(strict=False)
        if not link_dest.is_relative_to(target_root):
            raise ValueError(f"Refusing symlink escaping target root: {member.name!r} -> {link_raw!r}")
    elif member.islnk():
        link_raw = member.linkname
        if not link_raw:
            raise ValueError(f"Empty hardlink target in archive: {member.name!r}")
        link_parts = _normalize_rel_parts(link_raw)
        if link_parts not in seen_regular:
            raise ValueError(f"Refusing hardlink to non-restored regular file: {member.name!r} -> {link_raw!r}")

    if member.isfile():
        seen_regular.add(parts)

    return parts, lexical_dest


def _mkdir_private(directory: Path, target_root: Path) -> None:
    """Create intermediate directories with restrictive 0o700 mode without traversing symlinks."""
    rel = directory.relative_to(target_root)
    cur = target_root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing to traverse symlinked directory: {cur}")
        if cur.exists():
            if not cur.is_dir():
                raise ValueError(f"Cannot create directory over existing non-directory: {cur}")
            continue
        cur.mkdir(mode=0o700)


def _atomic_write_from_stream(src_f, lexical_dest: Path, mode: int) -> None:
    """Write file atomically with restrictive initial 0o600 permissions, then fchmod & os.replace."""
    parent = lexical_dest.parent
    tmp_name = f".kill-claude-restore-{os.urandom(8).hex()}.tmp"
    tmp_path = parent / tmp_name
    fd = os.open(str(tmp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as out_f:
            while True:
                chunk = src_f.read(65536)
                if not chunk:
                    break
                out_f.write(chunk)
            out_f.flush()
            os.fchmod(out_f.fileno(), mode & 0o777)
        os.replace(tmp_path, lexical_dest)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _restore_tarball(backup: Path, target: Path, *, dry_run: bool) -> RestoreResult:
    target_root = target.resolve()
    res = RestoreResult(backup=backup, target=target_root, kind="tarball", dry_run=dry_run)
    if not target_root.is_dir():
        res.error = f"Restore target directory does not exist: {target_root}"
        return res

    try:
        with tarfile.open(backup, "r:*") as tar:
            members = tar.getmembers()
            seen_regular: set[tuple[str, ...]] = set()
            seen_entries: dict[tuple[str, ...], str] = {}
            validated: list[tuple[tarfile.TarInfo, tuple[str, ...], Path]] = []
            for m in members:
                parts, lexical_dest = _validate_tar_member(m, target_root, seen_regular, seen_entries)
                validated.append((m, parts, lexical_dest))

            dir_modes: list[tuple[Path, int]] = []
            for m, parts, lexical_dest in validated:
                if not parts:
                    continue
                res.restored.append(str(Path(*parts)))
                if dry_run:
                    continue
                _mkdir_private(lexical_dest.parent, target_root)
                _ensure_no_symlink_ancestors(lexical_dest, target_root)

                if m.isdir():
                    if lexical_dest.is_symlink():
                        raise ValueError(f"Refusing to restore directory over existing symlink: {lexical_dest}")
                    if lexical_dest.exists() and not lexical_dest.is_dir():
                        raise ValueError(f"Refusing to overwrite non-directory with directory: {lexical_dest}")
                    if not lexical_dest.exists():
                        lexical_dest.mkdir(mode=0o700)
                    dir_modes.append((lexical_dest, m.mode & 0o777))
                elif m.issym():
                    if lexical_dest.is_dir() and not lexical_dest.is_symlink():
                        raise ValueError(f"Refusing to replace existing directory with symlink: {lexical_dest}")
                    if lexical_dest.is_symlink() or lexical_dest.exists():
                        lexical_dest.unlink()
                    os.symlink(m.linkname, lexical_dest)
                elif m.isfile():
                    if lexical_dest.is_dir() and not lexical_dest.is_symlink():
                        raise ValueError(f"Refusing to replace existing directory with file: {lexical_dest}")
                    src_f = tar.extractfile(m)
                    if src_f is None:
                        continue
                    with src_f:
                        _atomic_write_from_stream(src_f, lexical_dest, m.mode)
                elif m.islnk():
                    if lexical_dest.is_dir() and not lexical_dest.is_symlink():
                        raise ValueError(f"Refusing to replace existing directory with hardlink: {lexical_dest}")
                    link_parts = _normalize_rel_parts(m.linkname)
                    link_src = target_root.joinpath(*link_parts)
                    if link_src.is_symlink() or not link_src.is_file():
                        raise ValueError(f"Hardlink source is not a regular file: {link_src}")
                    if lexical_dest.is_symlink() or lexical_dest.exists():
                        lexical_dest.unlink()
                    os.link(link_src, lexical_dest)

            if not dry_run:
                # Apply directory permissions deepest-first so restrictive parent perms don't block children
                for dpath, mode in sorted(dir_modes, key=lambda x: len(x[0].parts), reverse=True):
                    if dpath.is_dir() and not dpath.is_symlink():
                        os.chmod(dpath, mode)
    except (OSError, tarfile.TarError, ValueError) as exc:
        res.error = f"Restore failed: {exc}"
    return res


def _restore_git_mirror(backup: Path, target: Path, *, dry_run: bool, force: bool) -> RestoreResult:
    res = RestoreResult(backup=backup, target=target, kind="git_mirror", dry_run=dry_run)
    if not (target / ".git").exists():
        res.error = f"Target is not a Git repository: {target}"
        return res

    # Explicitly include all untracked files so user git config cannot hide dirty worktree files.
    st = subprocess.run(
        ["git", "-C", str(target), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=False,
    )
    if st.returncode != 0:
        res.error = "Unable to inspect Git working tree status before mirror restore."
        return res
    if st.stdout.strip() and not force:
        res.error = "Working tree has uncommitted or untracked files. Commit/stash first or pass --force to restore mirror."
        return res

    refs = subprocess.run(
        ["git", "-C", str(backup), "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/", "refs/tags/"],
        capture_output=True,
        text=True,
        check=False,
    )
    if refs.returncode != 0:
        res.error = f"Unable to read refs from mirror backup: {refs.stderr.strip()}"
        return res

    ref_lines = [ln for ln in refs.stdout.splitlines() if ln.strip()]
    if not ref_lines:
        res.error = "Mirror backup contains no branches or tags to restore."
        return res

    mirror_branches: dict[str, str] = {}
    for ln in ref_lines:
        refname, _, sha = ln.partition(" ")
        res.restored.append(f"{refname} -> {sha[:10]}")
        if refname.startswith("refs/heads/"):
            mirror_branches[refname.removeprefix("refs/heads/")] = sha

    mirror_head_sha = subprocess.run(
        ["git", "-C", str(backup), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()

    if dry_run:
        return res

    orig_head = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    orig_branch_proc = subprocess.run(
        ["git", "-C", str(target), "symbolic-ref", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    orig_branch = orig_branch_proc.stdout.strip() if orig_branch_proc.returncode == 0 else ""

    def _restore_orig_checkout() -> None:
        if orig_branch:
            subprocess.run(["git", "-C", str(target), "checkout", orig_branch], capture_output=True, text=True, check=False)
        elif orig_head:
            subprocess.run(["git", "-C", str(target), "checkout", "--detach", orig_head], capture_output=True, text=True, check=False)

    # Detach HEAD before updating local branch refs (preserving any extra branches/tags not in backup — never --prune!)
    det = subprocess.run(
        ["git", "-C", str(target), "checkout", "--detach", *(["-f"] if force else []), "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if det.returncode != 0:
        res.error = f"Unable to prepare HEAD for mirror restore: {det.stderr.strip()}"
        return res

    fetch = subprocess.run(
        [
            "git", "-C", str(target), "fetch", "--force",
            str(backup),
            "+refs/heads/*:refs/heads/*",
            "+refs/tags/*:refs/tags/*",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if fetch.returncode != 0:
        _restore_orig_checkout()
        res.error = f"Mirror restore failed: {fetch.stderr.strip()}"
        return res

    # Restore exact branch or mirror detached HEAD
    if orig_branch and orig_branch in mirror_branches:
        chk = subprocess.run(
            ["git", "-C", str(target), "checkout", *(["-f"] if force else []), orig_branch],
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.returncode != 0:
            res.error = f"Refs restored, but checkout of '{orig_branch}' failed: {chk.stderr.strip()}"
            return res
    elif not orig_branch and mirror_head_sha:
        # Fetch mirror HEAD commit explicitly in case it was detached
        subprocess.run(["git", "-C", str(target), "fetch", str(backup), mirror_head_sha], capture_output=True, text=True, check=False)
        chk = subprocess.run(
            ["git", "-C", str(target), "checkout", "--detach", *(["-f"] if force else []), mirror_head_sha],
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.returncode != 0:
            res.error = f"Refs restored, but detached HEAD restore to {mirror_head_sha[:10]} failed: {chk.stderr.strip()}"
            return res
    elif orig_branch:
        chk = subprocess.run(
            ["git", "-C", str(target), "checkout", orig_branch],
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.returncode != 0:
            res.error = f"Refs restored, but branch '{orig_branch}' could not be checked out: {chk.stderr.strip()}"
            return res
        res.warnings.append(f"Branch '{orig_branch}' did not exist in the mirror backup and was left unchanged.")

    return res


def restore_backup(
    backup: Path,
    target: Path | None = None,
    *,
    dry_run: bool = True,
    force: bool = False,
) -> RestoreResult:
    """Restore a kill-claude repo tarball, machine tarball, or Git mirror backup."""
    backup_p = backup.resolve()
    if not backup_p.exists():
        t = (target or Path.cwd()).resolve()
        return RestoreResult(
            backup=backup_p,
            target=t,
            kind="unknown",
            dry_run=dry_run,
            error=f"Backup path does not exist: {backup_p}",
        )

    if _is_git_mirror(backup_p):
        t = (target or Path.cwd()).resolve()
        return _restore_git_mirror(backup_p, t, dry_run=dry_run, force=force)

    if backup_p.is_file() and tarfile.is_tarfile(backup_p):
        if target is None and "machine-backup" in backup_p.name:
            t = Path.home().resolve()
        else:
            t = (target or Path.cwd()).resolve()
        return _restore_tarball(backup_p, t, dry_run=dry_run)

    t = (target or Path.cwd()).resolve()
    return RestoreResult(
        backup=backup_p,
        target=t,
        kind="unknown",
        dry_run=dry_run,
        error=f"Unsupported backup format (expected .tar.gz archive or bare .git mirror): {backup_p}",
    )
