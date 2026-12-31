"""Full end-to-end workflows covering CLI, live git hooks, multi-host PRs, and all 4 TUI wizard modes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    DataTable,
    Input,
    RadioButton,
    SelectionList,
)

from kill_claude.cli import cli_entry, main
from kill_claude.history import has_git_filter_repo
from kill_claude.pr import open_statement_pr
from kill_claude.scanner import scan_machine
from kill_claude.sweeper import sweep_machine
from kill_claude.tui import KillClaudeApp
from kill_claude.verify import verify_repo


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=check
    )


def _seed_clauded_repo(
    repo: Path,
    *,
    bare_remote: Path | None = None,
    include_mcp: bool = False,
    make_dirty: bool = False,
) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    if bare_remote is not None:
        bare_remote.mkdir(parents=True, exist_ok=True)
        _git(bare_remote, "init", "--bare")
        _git(repo.parent, "clone", str(bare_remote), str(repo))
    else:
        _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "E2E Dev")
    _git(repo, "config", "user.email", "e2e@example.com")

    (repo / "CLAUDE.md").write_text("# Claude Rules\n\nAlways run tests.\n")
    (repo / "AGENTS.md").symlink_to("CLAUDE.md")
    sdir = repo / ".claude" / "skills" / "deploy-app"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text(
        "---\nname: deploy-app\ndescription: Deploy helper\n---\nDeploy cleanly.\n"
    )
    cdir = repo / ".claude" / "commands"
    cdir.mkdir(parents=True)
    (cdir / "review.md").write_text("# Review\nInspect diff.\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "e2e-demo"\n')
    (repo / "README.md").write_text("# E2E Demo\n")
    if include_mcp:
        (repo / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"docs": {"command": "npx", "args": ["-y", "docs-mcp"]}}})
        )

    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=claude[bot]",
        "-c",
        "user.email=claude[bot]@anthropic.com",
        "commit",
        "-m",
        "init\n\nCo-Authored-By: claude[bot] <noreply@anthropic.com>",
    )
    if bare_remote is not None:
        _git(repo, "push", "-u", "origin", "HEAD:main")
        _git(repo, "checkout", "-B", "main")
        _git(repo, "remote", "set-head", "origin", "main")
    if make_dirty:
        (repo / "wip.txt").write_text("uncommitted\n")


def test_cli_full_lifecycle_human_output_multihost_and_ctrl_c(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "cli-e2e"
    _seed_clauded_repo(repo, include_mcp=True)
    runner = CliRunner()

    # Human-readable scan table (non-JSON)
    r_scan = runner.invoke(main, ["scan", str(repo)])
    assert r_scan.exit_code == 1
    assert "Banned files" in r_scan.output

    # Sweep dry-run -> apply -> guard -> verify -> restore
    assert runner.invoke(main, ["sweep", str(repo)]).exit_code == 0
    assert runner.invoke(main, ["sweep", str(repo), "--apply"]).exit_code in (0, 2)
    assert runner.invoke(main, ["guard", str(repo)]).exit_code == 0
    assert runner.invoke(main, ["verify", str(repo)]).exit_code == 0

    # CLI phased PR rejects custom --branch / --title cleanly
    r_bad = runner.invoke(main, ["pr", str(repo), "--phased", "--branch", "custom"])
    assert r_bad.exit_code == 2 and "--phased" in r_bad.output

    # CLI machine sweep dry-run against isolated home
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    (fake_home / ".claude.json").write_text("{}\n")
    with patch(
        "kill_claude.cli.sweep_machine",
        side_effect=lambda dry_run=True, include_apps=False: sweep_machine(
            dry_run=dry_run, home_override=fake_home, include_apps=include_apps
        ),
    ):
        r_mach = runner.invoke(main, ["sweep", str(repo), "--machine-only"])
        assert r_mach.exit_code == 0 and "Machine sweep (DRY-RUN)" in r_mach.output

    # cli_entry catches KeyboardInterrupt and exits 130 cleanly
    def raise_kb(*_a, **_kw):
        raise KeyboardInterrupt

    monkeypatch.setattr("kill_claude.cli.main", raise_kb)
    with pytest.raises(SystemExit) as exc:
        cli_entry()
    assert exc.value.code == 130


def test_multihost_pr_glab_tea_and_bitbucket_manual_url(tmp_path: Path, monkeypatch) -> None:
    real_run = subprocess.run
    for provider_name, remote_url, cli_name, expect_manual in (
        ("gitlab", "git@gitlab.com:acme/api.git", "glab", False),
        ("gitea", "https://codeberg.org/acme/tool.git", "tea", False),
        ("bitbucket", "git@bitbucket.org:acme/svc.git", None, True),
    ):
        repo = tmp_path / f"repo-{provider_name}"
        _seed_clauded_repo(repo)
        _git(repo, "remote", "add", "origin", remote_url)
        head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

        def fake_run(cmd, cwd=None, _sha=head_sha, _cli=cli_name, _prov=provider_name, **kwargs):
            if cmd[:2] == ["git", "ls-remote"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=f"{_sha}\trefs/heads/main\n", stderr=""
                )
            if cmd[:2] == ["git", "push"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if _cli and cmd[0] == _cli:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=f"https://example.test/{_prov}/pr/1\n", stderr=""
                )
            return real_run(cmd, cwd=cwd, **kwargs)

        monkeypatch.setattr(
            "kill_claude.pr.shutil.which",
            lambda name, _cli=cli_name: f"/usr/bin/{name}" if name == _cli else None,
        )
        monkeypatch.setattr("kill_claude.pr.subprocess.run", fake_run)

        res = open_statement_pr(repo, dry_run=False, date_str="2026-12-31")
        assert res.error is None
        if expect_manual:
            assert (
                res.pr_url is None
                and res.pr_manual_url
                and "pull-requests/new" in res.pr_manual_url
            )
        else:
            assert res.pr_url == f"https://example.test/{provider_name}/pr/1"


@pytest.mark.asyncio
async def test_tui_all_four_modes_clicks_80x24_and_global_toctou(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    r_mega = ws / "repo-mega"
    b_mega = tmp_path / "origin-mega.git"
    _seed_clauded_repo(r_mega, bare_remote=b_mega)

    r_phased = ws / "repo-phased"
    b_phased = tmp_path / "origin-phased.git"
    _seed_clauded_repo(r_phased, bare_remote=b_phased)

    real_run = subprocess.run

    def fake_gh(cmd, cwd=None, **kwargs):
        if cmd and cmd[0] == "gh":
            return subprocess.CompletedProcess(
                cmd, 0, stdout="https://github.com/thoughtpunch/demo/pull/1\n", stderr=""
            )
        return real_run(cmd, cwd=cwd, **kwargs)

    # 1. Mode 1 (Mega-PR) + 80x24 all-4-radios click check + Edit Stacks + TargetPicker + Dry Run -> Apply
    opened_urls: list[str] = []
    with (
        patch("kill_claude.pr.shutil.which", return_value="/usr/bin/gh"),
        patch("kill_claude.pr.subprocess.run", side_effect=fake_gh),
        patch("kill_claude.tui.webbrowser.open", side_effect=lambda u: opened_urls.append(u)),
    ):
        app = KillClaudeApp(r_mega)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#btn-open-readme")
            await pilot.pause()
            assert opened_urls

            # Every mode radio must be clickable above the fold at 80x24
            for mid, expected in (
                ("#mode-repo-pr", "repo_pr"),
                ("#mode-repo-local", "repo_local"),
                ("#mode-machine", "machine"),
                ("#mode-global", "global"),
                ("#mode-repo-pr", "repo_pr"),
            ):
                await pilot.click(mid)
                await pilot.pause()
                assert app.selected_mode == expected

            await pilot.click("#btn-scan-preview")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#btn-edit-stacks")
            await pilot.pause()
            await pilot.click("#btn-stacks-all")
            await pilot.pause()
            await pilot.click("#btn-stacks-detected")
            await pilot.pause()
            await pilot.click("#btn-stacks-save")
            await pilot.pause()

            coll = app.query_one("#details-collapsible", Collapsible)
            coll.collapsed = False
            await pilot.pause()
            assert app.query_one("#details-table", DataTable).row_count >= 1
            coll.collapsed = True

            await pilot.click("#btn-dry-run")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert (r_mega / "CLAUDE.md").exists()
            await pilot.click("#btn-apply-dry-run")
            await pilot.pause()
            await pilot.click("#btn-modal-confirm")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(app._last_pr_urls) == 1

    # 2. Mode 1b (2 Phased PRs)
    with (
        patch("kill_claude.pr.shutil.which", return_value="/usr/bin/gh"),
        patch("kill_claude.pr.subprocess.run", side_effect=fake_gh),
    ):
        app_p = KillClaudeApp(r_phased)
        async with app_p.run_test(size=(106, 32)) as pilot:
            await pilot.pause()
            await app_p.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#btn-scan-preview")
            await app_p.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#pr-phased")
            await pilot.pause()
            await pilot.click("#btn-run-sweep")
            await pilot.pause()
            await pilot.click("#btn-modal-confirm")
            await app_p.workers.wait_for_complete()
            await pilot.pause()
            assert len(app_p._last_pr_urls) == 2
            assert _git(r_phased, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"

    # 3. Mode 2 (Local + History Rewrite -> AGENTS.md survives + verify passes)
    if has_git_filter_repo():
        r_loc = ws / "repo-local-hist"
        _seed_clauded_repo(r_loc, include_mcp=True)
        app_l = KillClaudeApp(r_loc)
        async with app_l.run_test(size=(106, 32)) as pilot:
            await pilot.pause()
            await app_l.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#mode-repo-local")
            await pilot.pause()
            await pilot.click("#btn-scan-preview")
            await app_l.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#chk-repo-history")
            await pilot.pause()
            await pilot.click("#btn-run-sweep")
            await pilot.pause()
            app_l.screen.query_one("#confirm-phrase-input", Input).value = "REWRITE repo-local-hist"
            await pilot.pause()
            await pilot.click("#btn-modal-confirm")
            await app_l.workers.wait_for_complete()
            await pilot.pause()
        assert (r_loc / "AGENTS.md").is_file() and not (r_loc / "CLAUDE.md").exists()
        assert verify_repo(r_loc).ok

    # 4. Mode 3 (Machine Sweep) + Mode 4 (Global Sweep + TOCTOU dirty repo skipped)
    gws = tmp_path / "global-ws"
    gws.mkdir()
    g_clean = gws / "clean-svc"
    g_toctou = gws / "late-dirty-svc"
    g_dirty = gws / "dirty-svc"
    _seed_clauded_repo(g_clean)
    _seed_clauded_repo(g_toctou)
    _seed_clauded_repo(g_dirty, make_dirty=True)

    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    (fake_home / ".claude.json").write_text('{"x": 1}\n')

    with (
        patch("pathlib.Path.home", return_value=fake_home),
        patch(
            "kill_claude.tui.scan_machine",
            side_effect=lambda cancel_event=None: scan_machine(
                home_override=fake_home, cancel_event=cancel_event
            ),
        ),
        patch(
            "kill_claude.tui.sweep_machine",
            side_effect=lambda dry_run=True, include_apps=False: sweep_machine(
                dry_run=dry_run, home_override=fake_home, include_apps=include_apps
            ),
        ),
    ):
        app_g = KillClaudeApp(gws)
        async with app_g.run_test(size=(106, 32)) as pilot:
            await pilot.pause()
            await app_g.workers.wait_for_complete()
            await pilot.pause()
            assert app_g.query_one("#mode-global", RadioButton).value is True
            await pilot.click("#btn-scan-preview")
            await app_g.workers.wait_for_complete()
            await pilot.pause()
            glist = app_g.query_one("#global-repo-list", SelectionList)
            assert str(g_clean) in glist.selected and str(g_dirty) not in glist.selected
            assert app_g.query_one("#chk-global-pr", Checkbox).value is False

            # Dirty g_toctou AFTER preview -> must be skipped by live pre-apply check!
            (g_toctou / "late.txt").write_text("dirty\n")

            await pilot.click("#btn-run-sweep")
            await pilot.pause()
            confirm_btn = app_g.screen.query_one("#btn-modal-confirm", Button)
            assert confirm_btn.disabled is True
            app_g.screen.query_one("#confirm-phrase-input", Input).value = "SWEEP ALL"
            await pilot.pause()
            await pilot.click("#btn-modal-confirm")
            await app_g.workers.wait_for_complete()
            await pilot.pause()

    assert (g_clean / "AGENTS.md").exists() and not (g_clean / "CLAUDE.md").exists()
    assert (g_toctou / "CLAUDE.md").exists()
    assert (g_dirty / "CLAUDE.md").exists()
    assert not (fake_home / ".claude.json").exists()


@pytest.mark.asyncio
async def test_tui_target_picker_machine_mode_and_global_dry_run(tmp_path: Path) -> None:
    ws = tmp_path / "ws2"
    ws.mkdir()
    ra = ws / "svc-a"
    rb = ws / "svc-b"
    _seed_clauded_repo(ra)
    _seed_clauded_repo(rb)

    fake_home = tmp_path / "home2"
    fake_home.mkdir()
    (fake_home / ".claude").mkdir()
    (fake_home / ".claude" / "CLAUDE.md").write_text("# Global rules\n")
    (fake_home / ".claude.json").write_text('{"k": 1}\n')

    with (
        patch("pathlib.Path.home", return_value=fake_home),
        patch("kill_claude.tui.scan_machine", side_effect=lambda cancel_event=None: scan_machine(home_override=fake_home, cancel_event=cancel_event)),
        patch("kill_claude.tui.sweep_machine", side_effect=lambda dry_run=True, include_apps=False: sweep_machine(dry_run=dry_run, home_override=fake_home, include_apps=include_apps)),
    ):
        # 1. TargetPickerModal switch + Global Dry Run (including PR toggle) + Adjust Plan + Back
        app = KillClaudeApp(ws)
        async with app.run_test(size=(106, 32)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()

            await pilot.click("#btn-scan-preview")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#chk-global-pr")
            await pilot.pause()
            await pilot.click("#gpr-phased")
            await pilot.pause()
            await pilot.click("#btn-dry-run")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.step == 3
            await pilot.click("#btn-adjust-plan")
            await pilot.pause()
            assert app.step == 2
            await pilot.click("#btn-step2-back")
            await pilot.pause()
            assert app.step == 1

            # Open TargetPickerModal via Change... and switch to svc-b
            await pilot.click("#btn-change-target")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(app.screen_stack) == 2
            app.screen.query_one("#picker-input", Input).value = "svc-b"
            await pilot.pause()
            await pilot.click("#btn-picker-select")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.target_dir == rb.resolve()

            # Switch to Machine Sweep (~) -> Dry Run -> DELETE MACHINE -> Apply -> Start Over -> Done
            await pilot.click("#mode-machine")
            await pilot.pause()
            await pilot.click("#btn-scan-preview")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#btn-dry-run")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert (fake_home / ".claude.json").exists()
            await pilot.click("#btn-apply-dry-run")
            await pilot.pause()
            app.screen.query_one("#confirm-phrase-input", Input).value = "DELETE MACHINE"
            await pilot.pause()
            await pilot.click("#btn-modal-confirm")
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.click("#btn-start-over")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.step == 1
            await pilot.click("#btn-step1-quit")
            await pilot.pause()

    assert not (fake_home / ".claude.json").exists()
    assert (fake_home / ".agents" / "AGENTS.md").is_file()
