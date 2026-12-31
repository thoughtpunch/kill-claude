"""Tests for kill-claude verify and kill-claude restore (undo)."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from kill_claude.cli import main
from kill_claude.guards.registry import install_guards
from kill_claude.history import has_git_filter_repo, rewrite_git_history
from kill_claude.restore import restore_backup
from kill_claude.sweeper import sweep_machine, sweep_repo
from kill_claude.verify import verify_repo


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_verify_passes_on_migrated_and_guarded_repo(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# Instructions\n\nWrite clean code.\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    skills = tmp_path / ".claude" / "skills" / "demo-skill"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Demo\n---\nRun tests.\n")
    cmds = tmp_path / ".claude" / "commands"
    cmds.mkdir(parents=True)
    (cmds / "review.md").write_text("# Review\nCheck PRs.\n")
    (tmp_path / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"docs": {"command": "npx", "args": ["-y", "docs-mcp"]}}})
    )
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"name": "demo-plugin"}\n')

    sw = sweep_repo(tmp_path, migrate=True, dry_run=False)
    assert not sw.failed
    install_guards(tmp_path, all_stacks=True, dry_run=False, activate_githooks=False)

    res = verify_repo(tmp_path)
    assert res.ok, f"Unexpected verify errors: {res.errors}"
    assert len(res.checked) >= 15
    assert "AGENTS.md" in res.passed
    assert ".codex/config.toml" in res.passed
    assert ".agents/mcp_config.json" in res.passed
    assert ".githooks/pre-commit" in res.passed
    assert ".github/workflows/block-anthropic.yml" in res.passed

    # CLI verify JSON + human output
    runner = CliRunner()
    r_json = runner.invoke(main, ["verify", str(tmp_path), "--json"])
    assert r_json.exit_code == 0
    assert json.loads(r_json.output)["ok"] is True
    r_human = runner.invoke(main, ["verify", str(tmp_path)])
    assert r_human.exit_code == 0 and "OK" in r_human.output


def test_verify_catches_broken_artifacts_and_dangling_symlinks(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").symlink_to("CLAUDE.md")
    skill = tmp_path / ".agents" / "skills" / "bad"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("No frontmatter at all\n")
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text("[mcp_servers.bad\nbroken toml\n")
    (tmp_path / ".agents" / "mcp_config.json").write_text("{not json")
    (tmp_path / "plugin.json").write_text('{"version": "1.0"}\n')
    hooks = tmp_path / ".githooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nif then fi\n")
    kc = tmp_path / ".kill-claude"
    kc.mkdir()
    (kc / "bad.toml").write_text("=broken")
    (kc / "bad.json").write_text("{bad")
    (kc / "bad.yml").write_text("\tbad_tab: true\n")

    res = verify_repo(tmp_path)
    assert not res.ok
    joined = "\n".join(res.errors)
    assert "reverse symlink" in joined
    assert "missing YAML frontmatter" in joined
    assert "invalid TOML" in joined
    assert "invalid JSON" in joined
    assert "non-empty 'name'" in joined
    assert "shell syntax error" in joined

    r_cli = CliRunner().invoke(main, ["verify", str(tmp_path)])
    assert r_cli.exit_code == 1


def test_restore_repo_and_machine_backup_tarballs_and_reject_tarslip(tmp_path: Path) -> None:
    # 1. Repo backup round-trip (sweep -> restore dry-run -> restore apply)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text("# Original Claude rules\n")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text('{"allow": true}\n')
    sw = sweep_repo(repo, migrate=True, dry_run=False, force_delete=True)
    assert sw.backup_archive is not None
    assert not (repo / "CLAUDE.md").exists()
    assert not (repo / ".claude").exists()

    dry = restore_backup(Path(sw.backup_archive), repo, dry_run=True)
    assert dry.error is None and dry.kind == "tarball"
    assert not (repo / "CLAUDE.md").exists()

    runner = CliRunner()
    r_apply = runner.invoke(main, ["restore", sw.backup_archive, str(repo), "--apply"])
    assert r_apply.exit_code == 0, r_apply.output
    assert (repo / "CLAUDE.md").read_text() == "# Original Claude rules\n"
    assert (repo / ".claude" / "settings.json").read_text() == '{"allow": true}\n'

    # 2. Machine backup round-trip
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    (fake_home / ".claude.json").write_text('{"theme": "dark"}\n')
    msw = sweep_machine(dry_run=False, home_override=fake_home)
    assert msw.backup_archive is not None
    assert not (fake_home / ".claude.json").exists()
    m_res = restore_backup(Path(msw.backup_archive), fake_home, dry_run=False)
    assert m_res.error is None
    assert (fake_home / ".claude.json").read_text() == '{"theme": "dark"}\n'

    # 3. TarSlip & symlink escape rejection
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tar:
        info = tarfile.TarInfo(name="../escape.txt")
        payload = b"pwned"
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    blocked = restore_backup(evil_tar, repo, dry_run=False)
    assert blocked.error and "path traversal" in blocked.error
    assert not (tmp_path / "escape.txt").exists()

    evil_sym = tmp_path / "evil-sym.tar.gz"
    with tarfile.open(evil_sym, "w:gz") as tar:
        sinfo = tarfile.TarInfo(name="badlink")
        sinfo.type = tarfile.SYMTYPE
        sinfo.linkname = "../../etc/passwd"
        tar.addfile(sinfo)
    blocked_sym = restore_backup(evil_sym, repo, dry_run=False)
    assert blocked_sym.error and "escaping target root" in blocked_sym.error


def test_restore_git_mirror_undoes_history_rewrite(tmp_path: Path) -> None:
    if not has_git_filter_repo():
        pytest.skip("git-filter-repo unavailable")

    repo = tmp_path / "hist-repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "CLAUDE.md").write_text("# Old rules\n")
    (repo / "app.py").write_text("print('hi')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init\n\nCo-Authored-By: claude[bot] <noreply@anthropic.com>")
    orig_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    hres = rewrite_git_history(repo, dry_run=False)
    assert hres.error is None and hres.backup_mirror is not None
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() != orig_sha
    assert not (repo / "CLAUDE.md").exists()

    # Dry-run preview then real mirror restore brings back exact original commit & CLAUDE.md
    dry = restore_backup(Path(hres.backup_mirror), repo, dry_run=True)
    assert dry.error is None and dry.kind == "git_mirror"
    applied = restore_backup(Path(hres.backup_mirror), repo, dry_run=False)
    assert applied.error is None
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == orig_sha
    assert (repo / "CLAUDE.md").exists()

    # Dirty tree refused without --force, allowed with --force
    (repo / "dirty.txt").write_text("wip\n")
    dirty_refused = restore_backup(Path(hres.backup_mirror), repo, dry_run=False, force=False)
    assert dirty_refused.error and "uncommitted or untracked" in dirty_refused.error
    dirty_forced = restore_backup(Path(hres.backup_mirror), repo, dry_run=False, force=True)
    assert dirty_forced.error is None


def test_verify_and_restore_edge_cases(tmp_path: Path) -> None:
    # Missing directory & empty / broken edge cases in verify_repo
    missing = verify_repo(tmp_path / "does-not-exist")
    assert not missing.ok

    edge = tmp_path / "edge"
    edge.mkdir()
    (edge / "AGENTS.md").write_text("   \n")
    s1 = edge / ".agents" / "skills" / "no-name"
    s1.mkdir(parents=True)
    (s1 / "SKILL.md").write_text("---\ndescription: x\n---\nBody\n")
    s2 = edge / ".agents" / "skills" / "no-desc"
    s2.mkdir(parents=True)
    (s2 / "SKILL.md").write_text("---\nname: no-desc\n---\nBody\n")
    s3 = edge / ".agents" / "skills" / "empty-body"
    s3.mkdir(parents=True)
    (s3 / "SKILL.md").write_text("---\nname: empty-body\ndescription: x\n---\n   \n")
    (edge / ".codex").mkdir()
    (edge / ".codex" / "config.toml").write_text('[mcp_servers.bad]\nargs = [123]\n')
    (edge / ".agents" / "mcp_config.json").write_text('{"mcpServers": {"bad": {}}}\n')
    (edge / ".github" / "workflows").mkdir(parents=True)
    (edge / ".github" / "workflows" / "block-anthropic.yml").write_text("   \n")
    (edge / ".githooks").mkdir()
    (edge / ".githooks" / "commit-msg").write_text("#!/bin/sh\nexit 0\n")  # not chmod +x -> error

    vres = verify_repo(edge)
    assert not vres.ok
    errs = "\n".join(vres.errors)
    assert "file is empty" in errs
    assert "missing required non-empty string 'name'" in errs
    assert "missing required non-empty string 'description'" in errs
    assert "skill body is empty" in errs
    assert "must define 'command' or 'url'" in errs
    assert "YAML file is empty" in errs
    assert "not executable" in errs

    # Restore error paths: missing path, unsupported plain file, absolute tar path
    assert restore_backup(tmp_path / "nope.tar.gz", edge).error is not None
    plain = tmp_path / "plain.txt"
    plain.write_text("not a tarball\n")
    assert restore_backup(plain, edge).error is not None

    abs_tar = tmp_path / "abs.tar.gz"
    with tarfile.open(abs_tar, "w:gz") as tar:
        info = tarfile.TarInfo(name="/etc/evil.txt")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    assert "absolute" in (restore_backup(abs_tar, edge, dry_run=False).error or "")

    # Tarball containing a safe relative symlink restores cleanly
    sym_tar = tmp_path / "sym.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tar:
        finfo = tarfile.TarInfo(name="CLAUDE.md")
        finfo.size = 4
        tar.addfile(finfo, io.BytesIO(b"# ok"))
        sinfo = tarfile.TarInfo(name="AGENTS.md")
        sinfo.type = tarfile.SYMTYPE
        sinfo.linkname = "CLAUDE.md"
        tar.addfile(sinfo)
    target = tmp_path / "sym-dest"
    target.mkdir()
    r_sym = restore_backup(sym_tar, target, dry_run=False)
    assert r_sym.error is None
    assert (target / "AGENTS.md").is_symlink()
    assert (target / "CLAUDE.md").read_text() == "# ok"


def test_restore_security_hardening_regressions(tmp_path: Path) -> None:
    import os

    dest = tmp_path / "target"
    dest.mkdir()
    sentinel = dest / "keep.txt"
    sentinel.write_text("precious\n")

    # 1. Non-directory tar member targeting root (".") is rejected and does NOT wipe dest
    dot_tar = tmp_path / "dot-file.tar.gz"
    with tarfile.open(dot_tar, "w:gz") as tar:
        info = tarfile.TarInfo(name=".")
        info.type = tarfile.REGTYPE
        info.size = 3
        tar.addfile(info, io.BytesIO(b"bad"))
    r_dot = restore_backup(dot_tar, dest, dry_run=False)
    assert r_dot.error and "targeting root" in r_dot.error
    assert sentinel.read_text() == "precious\n"

    # 2. Symlink ancestor chain inside archive ("sub" symlink -> sibling, then "sub/pwn.txt") is rejected
    chain_tar = tmp_path / "sym-chain.tar.gz"
    with tarfile.open(chain_tar, "w:gz") as tar:
        s = tarfile.TarInfo(name="sub")
        s.type = tarfile.SYMTYPE
        s.linkname = "."
        tar.addfile(s)
        f = tarfile.TarInfo(name="sub/pwn.txt")
        f.size = 3
        tar.addfile(f, io.BytesIO(b"pwn"))
    r_chain = restore_backup(chain_tar, dest, dry_run=False)
    assert r_chain.error and "nested under non-directory" in r_chain.error

    # 3. Hardlink targeting a file NOT restored by the archive is rejected
    lnk_tar = tmp_path / "bad-hardlink.tar.gz"
    with tarfile.open(lnk_tar, "w:gz") as tar:
        h = tarfile.TarInfo(name="stolen.txt")
        h.type = tarfile.LNKTYPE
        h.linkname = "keep.txt"
        tar.addfile(h)
    r_lnk = restore_backup(lnk_tar, dest, dry_run=False)
    assert r_lnk.error and "hardlink to non-restored regular file" in r_lnk.error

    # 4. Atomic os.replace does NOT corrupt an external file hardlinked to a destination path
    outside = tmp_path / "outside.txt"
    outside.write_text("external-original\n")
    alias = dest / "alias.txt"
    os.link(outside, alias)
    atomic_tar = tmp_path / "atomic.tar.gz"
    with tarfile.open(atomic_tar, "w:gz") as tar:
        info = tarfile.TarInfo(name="alias.txt")
        info.mode = 0o600
        info.size = 8
        tar.addfile(info, io.BytesIO(b"restored"))
    r_atomic = restore_backup(atomic_tar, dest, dry_run=False)
    assert r_atomic.error is None
    assert alias.read_text() == "restored"
    assert outside.read_text() == "external-original\n"

    # 5. Zero-mode file (0o000) and private dir mode (0o700) are preserved cleanly
    mode_tar = tmp_path / "modes.tar.gz"
    with tarfile.open(mode_tar, "w:gz") as tar:
        d = tarfile.TarInfo(name="privdir")
        d.type = tarfile.DIRTYPE
        d.mode = 0o700
        tar.addfile(d)
        f = tarfile.TarInfo(name="privdir/secret.key")
        f.mode = 0o000
        f.size = 4
        tar.addfile(f, io.BytesIO(b"zero"))
    r_mode = restore_backup(mode_tar, dest, dry_run=False)
    assert r_mode.error is None
    assert (dest / "privdir").stat().st_mode & 0o777 == 0o700
    assert (dest / "privdir" / "secret.key").stat().st_mode & 0o777 == 0o000
    # Restore writable mode so pytest tmp_path cleanup succeeds cleanly
    os.chmod(dest / "privdir" / "secret.key", 0o600)

    # 6. Valid internal hardlink restores cleanly; backslash, duplicate conflict, FIFO, and dir-overwrite fail closed
    good_lnk = tmp_path / "good-hardlink.tar.gz"
    with tarfile.open(good_lnk, "w:gz") as tar:
        f = tarfile.TarInfo(name="orig.txt")
        f.size = 5
        tar.addfile(f, io.BytesIO(b"hello"))
        h = tarfile.TarInfo(name="copy.txt")
        h.type = tarfile.LNKTYPE
        h.linkname = "orig.txt"
        tar.addfile(h)
    r_good_lnk = restore_backup(good_lnk, dest, dry_run=False)
    assert r_good_lnk.error is None
    assert (dest / "copy.txt").read_text() == "hello"
    assert (dest / "orig.txt").stat().st_ino == (dest / "copy.txt").stat().st_ino

    bs_tar = tmp_path / "backslash.tar.gz"
    with tarfile.open(bs_tar, "w:gz") as tar:
        b = tarfile.TarInfo(name="a\\b.txt")
        b.size = 1
        tar.addfile(b, io.BytesIO(b"x"))
    assert "backslash" in (restore_backup(bs_tar, dest, dry_run=False).error or "")

    dup_tar = tmp_path / "dup.tar.gz"
    with tarfile.open(dup_tar, "w:gz") as tar:
        f1 = tarfile.TarInfo(name="dup.txt")
        f1.size = 1
        tar.addfile(f1, io.BytesIO(b"1"))
        f2 = tarfile.TarInfo(name="dup.txt")
        f2.size = 1
        tar.addfile(f2, io.BytesIO(b"2"))
    assert "conflicting duplicate" in (restore_backup(dup_tar, dest, dry_run=False).error or "")

    fifo_tar = tmp_path / "fifo.tar.gz"
    with tarfile.open(fifo_tar, "w:gz") as tar:
        p = tarfile.TarInfo(name="pipe")
        p.type = tarfile.FIFOTYPE
        tar.addfile(p)
    assert "special device/FIFO" in (restore_backup(fifo_tar, dest, dry_run=False).error or "")

    (dest / "existing_dir").mkdir()
    overwrite_dir_tar = tmp_path / "overwrite-dir.tar.gz"
    with tarfile.open(overwrite_dir_tar, "w:gz") as tar:
        f = tarfile.TarInfo(name="existing_dir")
        f.size = 1
        tar.addfile(f, io.BytesIO(b"x"))
    assert "existing directory" in (restore_backup(overwrite_dir_tar, dest, dry_run=False).error or "")


def test_mirror_restore_preserves_extra_branches_and_handles_detached_head(tmp_path: Path) -> None:
    repo = tmp_path / "mirror-edge"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "a.txt").write_text("v1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "v1")
    v1_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # Create bare mirror backup at v1
    mirror = tmp_path / "backup.git"
    subprocess.run(["git", "clone", "--mirror", str(repo), str(mirror)], check=True, capture_output=True)

    # Create a post-backup feature branch and advance main to v2
    _git(repo, "branch", "post-backup-branch")
    (repo / "a.txt").write_text("v2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "v2")
    assert _git(repo, "rev-parse", "main").stdout.strip() != v1_sha

    # Detach HEAD before restoring: mirror restore must preserve post-backup-branch AND restore detached HEAD to v1
    _git(repo, "checkout", "--detach", "HEAD")
    res = restore_backup(mirror, repo, dry_run=False)
    assert res.error is None, res.error
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == v1_sha
    assert _git(repo, "rev-parse", "main").stdout.strip() == v1_sha
    branches = _git(repo, "branch", "--list", "post-backup-branch").stdout.strip()
    assert "post-backup-branch" in branches

    # Restoring while checked out on a post-backup branch warns and keeps that branch intact
    _git(repo, "checkout", "post-backup-branch")
    res_post = restore_backup(mirror, repo, dry_run=False)
    assert res_post.error is None
    assert any("did not exist in the mirror backup" in w for w in res_post.warnings)

    # Restoring a git mirror into a non-git directory fails cleanly
    not_git = tmp_path / "not-git"
    not_git.mkdir()
    assert "not a Git repository" in (restore_backup(mirror, not_git, dry_run=False).error or "")


def test_verify_security_and_parsing_regressions(tmp_path: Path) -> None:
    # 1. Legitimate symlink inside a directory named "kill-claude" must NOT falsely trigger legacy-Claude error
    kc_repo = tmp_path / "kill-claude"
    kc_repo.mkdir()
    (kc_repo / "README.md").write_text("# Valid instructions\nSee CLAUDE.md history.\n")
    (kc_repo / "AGENTS.md").symlink_to("README.md")
    ok_res = verify_repo(kc_repo)
    assert ok_res.ok, ok_res.errors
    assert "AGENTS.md" in ok_res.passed
    assert any("still mentions legacy" in w for w in ok_res.warnings)

    # 2. Empty name followed by newline + description must fail (no cross-line regex capture),
    #    non-string MCP command/url must fail, non-string args must fail, malformed frontmatter fails,
    #    and dangling hook/workflow symlinks must fail.
    bad = tmp_path / "bad-checks"
    bad.mkdir()
    s = bad / ".agents" / "skills" / "newline-name"
    s.mkdir(parents=True)
    (s / "SKILL.md").write_text("---\nname:\ndescription: looks valid\n---\nBody\n")
    s2 = bad / ".agents" / "skills" / "malformed"
    s2.mkdir(parents=True)
    (s2 / "SKILL.md").write_text("---\nnot a valid mapping line\n---\nBody\n")
    (bad / ".codex").mkdir()
    (bad / ".codex" / "config.toml").write_text('[mcp_servers.bad]\ncommand = "npx"\nargs = [123]\n')
    (bad / ".agents" / "mcp_config.json").write_text('{"mcpServers": {"bad": {"url": 99}}}\n')
    (bad / ".githooks").mkdir()
    (bad / ".githooks" / "pre-commit").symlink_to("missing-hook.sh")
    (bad / ".github" / "workflows").mkdir(parents=True)
    (bad / ".github" / "workflows" / "block-anthropic.yml").symlink_to("missing.yml")

    bad_res = verify_repo(bad)
    assert not bad_res.ok
    joined = "\n".join(bad_res.errors)
    assert "missing required non-empty string 'name'" in joined
    assert "malformed frontmatter" in joined or "YAML" in joined
    assert ".args must be a list of strings" in joined
    assert ".url must be a non-empty string" in joined
    assert joined.count("broken symlink") == 2


def test_cli_restore_dry_run_error_and_phased_pr_preview(tmp_path: Path) -> None:
    runner = CliRunner()

    # 1. CLI restore dry-run & error exit code
    plain = tmp_path / "not-tar.txt"
    plain.write_text("oops\n")
    r_err = runner.invoke(main, ["restore", str(plain), str(tmp_path)])
    assert r_err.exit_code == 1
    assert "ERROR" in r_err.output

    tar_path = tmp_path / "demo.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        info = tarfile.TarInfo(name="CLAUDE.md")
        info.size = 5
        tar.addfile(info, io.BytesIO(b"# hi\n"))
    dest = tmp_path / "restore-dest"
    dest.mkdir()
    r_dry = runner.invoke(main, ["restore", str(tar_path), str(dest)])
    assert r_dry.exit_code == 0, r_dry.output
    assert "DRY-RUN" in r_dry.output
    assert "WOULD RESTORE" in r_dry.output
    assert not (dest / "CLAUDE.md").exists()

    # 2. CLI `pr --phased` dry-run preview against a real bare origin + UsageError guard
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    repo = tmp_path / "work"
    subprocess.run(["git", "clone", str(origin), str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "CLAUDE.md").write_text("# Old\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "main")

    r_bad_flags = runner.invoke(main, ["pr", str(repo), "--phased", "--branch", "custom"])
    assert r_bad_flags.exit_code != 0

    r_phased = runner.invoke(main, ["pr", str(repo), "--phased"])
    assert r_phased.exit_code == 0, r_phased.output
    assert "Phase 1 (DRY-RUN)" in r_phased.output
    assert "Phase 2 (DRY-RUN)" in r_phased.output
