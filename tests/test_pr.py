"""Tests for #DeClaude statement PR creation and idempotent doc updates."""

from __future__ import annotations

import subprocess
from pathlib import Path

from click.testing import CliRunner

from kill_claude.cli import main
from kill_claude.pr import open_statement_pr, render_statement, update_statement_docs


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_render_statement_includes_declaude_pillars_and_never_mentions_random_user() -> None:
    out = render_statement(preset="declaude", date_str="2026-12-30", mitnc_note=True, mention_org=True)
    assert "Privacy & Trust" in out["pr_body"]
    assert "Research Freedom" in out["pr_body"]
    assert "Developer Autonomy" in out["pr_body"]
    assert "the-shop/mitnc" in out["pr_body"]
    assert "LiteLoaderCC/claude-risk-control-report" in out["pr_body"]
    assert "@anthropics" in out["pr_body"]
    assert "@claude " not in out["pr_body"]


def test_update_statement_docs_is_idempotent(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n\nExisting intro.\n")
    rendered = render_statement(preset="declaude", date_str="2026-12-30")

    first = update_statement_docs(
        tmp_path,
        readme_section=rendered["readme_section"],
        changelog_entry=rendered["changelog_entry"],
        date_str="2026-12-30",
        dry_run=False,
    )
    assert set(first) == {"README.md", "CHANGELOG.md"}
    assert "#DeClaude" in (tmp_path / "README.md").read_text()
    assert "## [Unreleased] - 2026-12-30" in (tmp_path / "CHANGELOG.md").read_text()

    # Running a second time must be a no-op
    second = update_statement_docs(
        tmp_path,
        readme_section=rendered["readme_section"],
        changelog_entry=rendered["changelog_entry"],
        date_str="2026-12-30",
        dry_run=False,
    )
    assert second == []


def test_open_statement_pr_dry_run_and_dirty_tree_gate(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    (tmp_path / "CLAUDE.md").write_text("# Legacy rules\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")

    # Dirty tree refused by default
    (tmp_path / "wip.txt").write_text("dirty")
    refused = open_statement_pr(tmp_path, dry_run=True)
    assert refused.error and "uncommitted changes" in refused.error
    (tmp_path / "wip.txt").unlink()

    # Clean dry-run previews PR body without modifying repo
    preview = open_statement_pr(tmp_path, dry_run=True, with_guards=True, mitnc_note=True)
    assert preview.error is None
    assert preview.base_branch == "main"
    assert "the-shop/mitnc" in preview.pr_body
    assert (tmp_path / "CLAUDE.md").exists()

    # CLI dry-run smoke test
    runner = CliRunner()
    r = runner.invoke(main, ["pr", str(tmp_path), "--mitnc-note"])
    assert r.exit_code == 0
    assert "DRY-RUN" in r.output
    assert "the-shop/mitnc" in r.output


def test_open_statement_pr_apply_with_mocked_git_and_gh(tmp_path: Path, monkeypatch) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    (tmp_path / "CLAUDE.md").write_text("# Legacy rules\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")
    _git(tmp_path, "remote", "add", "origin", "https://github.com/example/demo.git")
    head_sha = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()

    calls: list[list[str]] = []
    real_run = subprocess.run

    def fake_run(cmd, cwd=None, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["git", "ls-remote"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{head_sha}\trefs/heads/main\n", stderr="")
        if cmd[:2] == ["git", "push"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:3] == ["gh", "pr", "create"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/example/demo/pull/42\n", stderr="")
        if cmd[:3] == ["gh", "pr", "comment"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, cwd=cwd, **kwargs)

    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr("kill_claude.pr.subprocess.run", fake_run)

    res = open_statement_pr(
        tmp_path,
        preset="declaude",
        with_sweep=True,
        with_guards=False,
        with_docs=True,
        mitnc_note=True,
        mention_org=True,
        post_comment=True,
        dry_run=False,
        date_str="2026-12-30",
    )
    assert res.error is None
    assert res.pr_url == "https://github.com/example/demo/pull/42"
    assert not (tmp_path / "CLAUDE.md").exists()
    assert (tmp_path / "AGENTS.md").exists()
    assert (tmp_path / "README.md").exists()
    assert (tmp_path / "CHANGELOG.md").exists()
    assert any(c[:3] == ["gh", "pr", "create"] for c in calls)
    assert any(c[:3] == ["gh", "pr", "comment"] for c in calls)


def test_pr_blocks_ignored_mcp_dirty_files_and_existing_branch(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")
    _git(tmp_path, "init", "-b", "main")
    (tmp_path / ".gitignore").write_text(".mcp.json\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init")
    mcp = tmp_path / ".mcp.json"
    mcp.write_text('{"demo":{"command":"test","env":{"TOKEN":"private"}}}')
    assert "MCP" in open_statement_pr(tmp_path, dry_run=False).error
    assert not (tmp_path / ".agents").exists()
    mcp.unlink()
    dirty = tmp_path / ".env"
    dirty.write_text("private")
    assert "uncommitted" in open_statement_pr(tmp_path, dry_run=False, allow_dirty=True).error
    dirty.unlink()
    _git(tmp_path, "branch", "existing")
    assert "Cannot create" in open_statement_pr(tmp_path, branch="existing", dry_run=False).error


def test_pr_blocks_ahead_of_origin_base_and_gitignored_destination(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")

    # 1. Ahead-of-origin local base must be refused in BOTH dry-run and apply
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(bare))
    repo = tmp_path / "ahead"
    _git(tmp_path, "clone", str(bare), str(repo))
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "CLAUDE.md").write_text("# Old\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "HEAD:main")
    _git(repo, "checkout", "-B", "main")
    _git(repo, "remote", "set-head", "origin", "main")

    (repo / "unpushed.txt").write_text("unrelated wip\n")
    _git(repo, "add", "unpushed.txt")
    _git(repo, "commit", "-m", "wip: unpushed commit")

    for dry in (True, False):
        r_ahead = open_statement_pr(repo, dry_run=dry)
        assert r_ahead.error and "differs from origin/main" in r_ahead.error

    # 2. Gitignored destination (.agents/) with tracked .claude/skills must be refused in BOTH dry-run and apply
    repo2 = tmp_path / "ignored-dest"
    repo2.mkdir()
    _git(repo2, "init", "-b", "main")
    _git(repo2, "config", "user.name", "Test")
    _git(repo2, "config", "user.email", "test@example.com")
    (repo2 / ".gitignore").write_text(".agents/\n")
    (repo2 / ".claude" / "skills" / "demo").mkdir(parents=True)
    (repo2 / ".claude" / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: x\n---\nBody\n")
    _git(repo2, "add", "-A")
    _git(repo2, "commit", "-m", "init")

    for dry in (True, False):
        r_ign = open_statement_pr(repo2, dry_run=dry)
        assert r_ign.error and "ignored by .gitignore" in r_ign.error

    # 3. Ignored individual child under a tracked skill directory must be refused (both dry-run and apply)
    repo3 = tmp_path / "ignored-child"
    repo3.mkdir()
    _git(repo3, "init", "-b", "main")
    _git(repo3, "config", "user.name", "Test")
    _git(repo3, "config", "user.email", "test@example.com")
    (repo3 / ".gitignore").write_text("*.secret\n")
    (repo3 / ".claude" / "skills" / "demo").mkdir(parents=True)
    (repo3 / ".claude" / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: x\n---\nBody\n")
    (repo3 / ".claude" / "skills" / "demo" / "extra.secret").write_text("tracked-force-added\n")
    _git(repo3, "add", "-f", ".gitignore", ".claude/skills/demo/SKILL.md", ".claude/skills/demo/extra.secret")
    _git(repo3, "commit", "-m", "init")

    for dry in (True, False):
        r_child = open_statement_pr(repo3, dry_run=dry)
        assert r_child.error and "ignored by .gitignore" in r_child.error

    # 4. Ignored AGENTS.md must be refused (both dry-run and apply)
    repo4 = tmp_path / "ignored-agents"
    repo4.mkdir()
    _git(repo4, "init", "-b", "main")
    _git(repo4, "config", "user.name", "Test")
    _git(repo4, "config", "user.email", "test@example.com")
    (repo4 / ".gitignore").write_text("AGENTS.md\n")
    (repo4 / "CLAUDE.md").write_text("# Old rules\n")
    _git(repo4, "add", "-A")
    _git(repo4, "commit", "-m", "init")

    for dry in (True, False):
        r_agents = open_statement_pr(repo4, dry_run=dry)
        assert r_agents.error and "ignored by .gitignore" in r_agents.error

    # 5. Stale tracking ref (origin/main advanced by another clone) must be refused (both dry-run and apply)
    bare_stale = tmp_path / "origin-stale.git"
    _git(tmp_path, "init", "--bare", str(bare_stale))
    c1 = tmp_path / "clone1"
    _git(tmp_path, "clone", str(bare_stale), str(c1))
    _git(c1, "config", "user.name", "Test")
    _git(c1, "config", "user.email", "test@example.com")
    (c1 / "CLAUDE.md").write_text("# Old\n")
    _git(c1, "add", ".")
    _git(c1, "commit", "-m", "init")
    _git(c1, "push", "-u", "origin", "HEAD:main")
    _git(c1, "checkout", "-B", "main")
    _git(c1, "remote", "set-head", "origin", "main")

    c2 = tmp_path / "clone2"
    _git(tmp_path, "clone", str(bare_stale), str(c2))
    _git(c2, "config", "user.name", "Other")
    _git(c2, "config", "user.email", "other@example.com")
    _git(c2, "checkout", "main")
    (c2 / "remote-update.txt").write_text("upstream change\n")
    _git(c2, "add", "remote-update.txt")
    _git(c2, "commit", "-m", "upstream commit")
    _git(c2, "push", "origin", "main")

    for dry in (True, False):
        r_stale = open_statement_pr(c1, dry_run=dry)
        assert r_stale.error and "stale tracking ref" in r_stale.error


def test_pr_apply_against_real_bare_remote_pushes_only_migration_files(tmp_path: Path, monkeypatch) -> None:
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(bare))
    repo = tmp_path / "work"
    _git(tmp_path, "clone", str(bare), str(repo))
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "CLAUDE.md").write_text("# Old rules\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "HEAD:main")
    _git(repo, "checkout", "-B", "main")
    _git(repo, "remote", "set-head", "origin", "main")

    real_run = subprocess.run
    gh_calls: list[list[str]] = []

    def fake_gh(cmd, cwd=None, **kwargs):
        if cmd and cmd[0] == "gh":
            gh_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/example/work/pull/9\n", stderr="")
        return real_run(cmd, cwd=cwd, **kwargs)

    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr("kill_claude.pr.subprocess.run", fake_gh)

    preview = open_statement_pr(repo, dry_run=True, date_str="2026-12-30")
    assert preview.error is None
    assert preview.files_updated

    res = open_statement_pr(repo, dry_run=False, date_str="2026-12-30")
    assert res.error is None
    assert res.pr_url == "https://github.com/example/work/pull/9"
    assert set(res.files_updated) == set(preview.files_updated)
    # Verify branch genuinely pushed to bare remote with only migration + doc files
    refs = subprocess.run(
        ["git", "-C", str(bare), "for-each-ref", "--format=%(refname:short)"],
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert "chore/declaude-remove-anthropic" in refs
    changed = subprocess.run(
        ["git", "-C", str(bare), "diff", "--no-renames", "--name-only", "main..chore/declaude-remove-anthropic"],
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert set(changed) == {"AGENTS.md", "CHANGELOG.md", "CLAUDE.md", "README.md"}
    assert len(gh_calls) == 1 and gh_calls[0][:3] == ["gh", "pr", "create"]


def test_pr_blocks_symlink_chain_to_ignored_secret_and_missing_remote_base(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: "/usr/bin/gh")

    # 1. P0 regression: AGENTS.md -> CLAUDE.md -> ignored .env must be refused before materializing or pushing
    bare = tmp_path / "origin-sym.git"
    _git(tmp_path, "init", "--bare", str(bare))
    repo = tmp_path / "sym-repo"
    _git(tmp_path, "clone", str(bare), str(repo))
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / ".gitignore").write_text(".env\n")
    (repo / ".env").write_text("DATABASE_PASSWORD=synthetic-secret\n")
    (repo / "CLAUDE.md").symlink_to(".env")
    (repo / "AGENTS.md").symlink_to("CLAUDE.md")
    _git(repo, "add", ".gitignore", "CLAUDE.md", "AGENTS.md")
    _git(repo, "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "HEAD:main")
    _git(repo, "checkout", "-B", "main")
    _git(repo, "remote", "set-head", "origin", "main")

    for dry in (True, False):
        r = open_statement_pr(repo, dry_run=dry)
        assert r.error and "approved CLAUDE.md" in r.error
    assert (repo / "AGENTS.md").is_symlink()

    # 2. P1 regression: missing remote base branch must fail closed BEFORE pushing any local commits
    bare2 = tmp_path / "origin-other.git"
    _git(tmp_path, "init", "--bare", str(bare2))
    other = tmp_path / "other-init"
    _git(tmp_path, "clone", str(bare2), str(other))
    _git(other, "config", "user.name", "Test")
    _git(other, "config", "user.email", "test@example.com")
    (other / "README.md").write_text("other\n")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "other")
    _git(other, "push", "-u", "origin", "HEAD:other")

    repo_missing = tmp_path / "missing-base"
    repo_missing.mkdir()
    _git(repo_missing, "init", "-b", "main")
    _git(repo_missing, "config", "user.name", "Test")
    _git(repo_missing, "config", "user.email", "test@example.com")
    _git(repo_missing, "remote", "add", "origin", str(bare2))
    (repo_missing / "CLAUDE.md").write_text("# Old\n")
    (repo_missing / "private.txt").write_text("unpublished\n")
    _git(repo_missing, "add", ".")
    _git(repo_missing, "commit", "-m", "private local main")

    for dry in (True, False):
        r2 = open_statement_pr(repo_missing, base_branch="main", dry_run=dry)
        assert r2.error and "was not found on origin" in r2.error
    refs = subprocess.check_output(
        ["git", "-C", str(bare2), "for-each-ref", "--format=%(refname:short)"], text=True
    ).splitlines()
    assert refs == ["other"]


def test_parse_git_host_and_multihost_pr_urls() -> None:
    from kill_claude.pr import parse_git_host

    gh = parse_git_host("git@github.com:thoughtpunch/kill-claude.git")
    assert gh.provider == "github" and gh.label == "GitHub"
    assert gh.compare_url("main", "feat/x") == "https://github.com/thoughtpunch/kill-claude/compare/main...feat%2Fx?expand=1"

    gl = parse_git_host("https://user:secret@gitlab.com/acme/group/api.git")
    assert gl.provider == "gitlab" and "secret" not in gl.remote_url
    assert "/-/merge_requests/new" in (gl.compare_url("main", "declaude") or "")

    bb = parse_git_host("git@bitbucket.org:acme/service.git")
    assert bb.provider == "bitbucket"
    assert "/pull-requests/new?" in (bb.compare_url("main", "declaude") or "")

    cb = parse_git_host("https://codeberg.org/acme/tool.git")
    assert cb.provider == "gitea" and cb.label == "Codeberg"

    # Explicit port preservation + credential/query stripping + Azure SSH normalization
    gl_port = parse_git_host("HTTPS://user:tok@gitlab.internal:8443/acme/repo.git?private_token=xyz")
    assert gl_port.provider == "gitlab"
    assert gl_port.web_base_url == "https://gitlab.internal:8443/acme/repo"
    assert "tok" not in gl_port.remote_url and "xyz" not in gl_port.remote_url

    az = parse_git_host("git@ssh.dev.azure.com:v3/acme/platform/service")
    assert az.provider == "azure"
    assert az.web_base_url == "https://dev.azure.com/acme/platform/_git/service"
    assert "/pullrequestcreate?" in (az.compare_url("main", "declaude") or "")


def test_phased_preflight_blocks_phase1_when_phase2_branch_exists(tmp_path: Path) -> None:
    from kill_claude.pr import open_phased_prs

    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    (tmp_path / "CLAUDE.md").write_text("# Old\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")
    _git(tmp_path, "branch", "chore/declaude-phase-2-guards")

    results = open_phased_prs(tmp_path, dry_run=False)
    assert any(r.error and "already exists" in r.error for r in results)
    # Phase 1 branch must NOT have been created because preflight caught Phase 2 conflict first
    branches = subprocess.check_output(["git", "-C", str(tmp_path), "branch", "--list"], text=True)
    assert "chore/declaude-phase-1-sweep" not in branches


def test_advisory_sweep_warnings_do_not_block_pr_creation(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    # CLAUDE.md heading mentions Claude + .claudeignore exists — both produce advisory warnings
    (tmp_path / "CLAUDE.md").write_text("# Claude Project Rules\n\nAlways test.\n")
    (tmp_path / ".claudeignore").write_text("secrets/\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", "init")

    preview = open_statement_pr(tmp_path, dry_run=True, date_str="2026-12-31")
    assert preview.error is None
    assert any("No safe portable equivalent" in w for w in preview.warnings)


def test_gitlab_push_option_and_two_phase_prs(tmp_path: Path, monkeypatch) -> None:
    from kill_claude.pr import open_phased_prs

    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    (tmp_path / "CLAUDE.md").write_text("# Legacy\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")
    _git(tmp_path, "remote", "add", "origin", "git@gitlab.com:acme/demo.git")
    head_sha = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()

    real_run = subprocess.run
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        seen_cmds.append(cmd)
        if cmd[:2] == ["git", "ls-remote"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{head_sha}\trefs/heads/main\n", stderr="")
        if cmd[:2] == ["git", "push"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="", stderr="remote: https://gitlab.com/acme/demo/-/merge_requests/7\n"
            )
        return real_run(cmd, cwd=cwd, **kwargs)

    # Even with NO glab installed, GitLab push-options create the MR cleanly
    monkeypatch.setattr("kill_claude.pr.shutil.which", lambda name: None)
    monkeypatch.setattr("kill_claude.pr.subprocess.run", fake_run)

    results = open_phased_prs(tmp_path, dry_run=False, date_str="2026-12-31")
    assert len(results) == 2
    assert all(r.error is None for r in results)
    assert results[0].branch == "chore/declaude-phase-1-sweep"
    assert results[1].branch == "chore/declaude-phase-2-guards"
    assert results[0].pr_url == "https://gitlab.com/acme/demo/-/merge_requests/7"
    assert any("merge_request.create" in c for c in seen_cmds)
