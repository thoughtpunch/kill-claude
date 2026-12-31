"""Click CLI entrypoint for kill-claude."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from kill_claude import __version__
from kill_claude.guards.registry import TOP_20_STACKS, detect_stacks, install_guards
from kill_claude.history import rewrite_git_history
from kill_claude.pr import DEFAULT_BRANCH, DEFAULT_PR_TITLE, open_phased_prs, open_statement_pr
from kill_claude.restore import restore_backup
from kill_claude.scanner import scan_machine, scan_repo
from kill_claude.sweeper import sweep_machine, sweep_repo
from kill_claude.verify import verify_repo

console = Console()


@click.group(invoke_without_command=True)
@click.version_option(__version__, prog_name="kill-claude")
@click.option("--path", "target_path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None, help="Target repository directory.")
@click.pass_context
def main(ctx: click.Context, target_path: Path | None) -> None:
    """Clean-sweep Claude/Anthropic traces and ban them across CI, git hooks, and Top-20 stacks.

    Run without a subcommand to launch the interactive TUI.
    """
    ctx.ensure_object(dict)
    if target_path is not None and ctx.invoked_subcommand:
        ctx.default_map = {ctx.invoked_subcommand: {"path": target_path}}
    ctx.obj["path"] = (target_path or Path.cwd()).resolve()
    if ctx.invoked_subcommand is None:
        from kill_claude.tui import run_tui

        run_tui(ctx.obj["path"])


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
@click.option("--no-history", is_flag=True, help="Skip scanning git history.")
@click.option("--machine", is_flag=True, help="Also scan local machine (~/.claude*, Claude Desktop).")
@click.option("--json", "as_json", is_flag=True, help="Output machine-readable JSON.")
def scan(path: Path, no_history: bool, machine: bool, as_json: bool) -> None:
    """Scan a repository (and optionally local machine) for Claude/Anthropic traces."""
    report = scan_repo(path, include_history=not no_history)
    if machine:
        report.machine_traces = scan_machine()

    if as_json:
        payload = {
            "root": str(report.root),
            "is_clean": report.is_clean,
            "total_findings": report.total_findings,
            "banned_files": report.banned_files,
            "banned_dirs": report.banned_dirs,
            "mcp_files": report.mcp_files,
            "reverse_symlinks": report.reverse_symlinks,
            "content_matches": [m.__dict__ for m in report.content_matches],
            "informational_matches": [m.__dict__ for m in report.informational_matches],
            "history_hits": [h.__dict__ for h in report.history_hits],
            "machine_traces": report.machine_traces,
            "errors": report.errors,
        }
        click.echo(json.dumps(payload, indent=2))
        sys.exit(2 if report.errors else 0 if report.is_clean else 1)

    table = Table(title=f"kill-claude scan: {report.root}")
    table.add_column("Category", style="bold")
    table.add_column("Count", justify="right")
    table.add_column("Sample")
    table.add_row("Banned files", str(len(report.banned_files)), ", ".join(report.banned_files[:4]))
    table.add_row("Banned dirs", str(len(report.banned_dirs)), ", ".join(report.banned_dirs[:4]))
    table.add_row(".mcp.json", str(len(report.mcp_files)), ", ".join(report.mcp_files[:4]))
    table.add_row("Reverse symlinks", str(len(report.reverse_symlinks)), ", ".join(report.reverse_symlinks[:3]))
    table.add_row("SDK/Key matches", str(len(report.content_matches)), ", ".join(f"{m.path}:{m.line_no}" for m in report.content_matches[:3]))
    if report.informational_matches:
        table.add_row("Informational docs", str(len(report.informational_matches)), ", ".join(f"{m.path}:{m.line_no}" for m in report.informational_matches[:3]))
    table.add_row("Git history hits", str(len(report.history_hits)), ", ".join(f"{h.commit}:{h.kind}" for h in report.history_hits[:3]))
    if machine:
        table.add_row("Machine traces", str(len(report.machine_traces)), ", ".join(report.machine_traces[:3]))
    console.print(table)
    for error in report.errors:
        console.print(f"Scan incomplete: {error}")
    sys.exit(2 if report.errors else 0 if report.is_clean else 1)


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
@click.option("--apply", is_flag=True, help="Apply changes (default is dry-run preview).")
@click.option("--no-migrate", is_flag=True, help="Delete Claude configs without migrating to AGENTS.md/.agents/.codex.")
@click.option("--force-delete", is_flag=True, help="Remove .claude/ and .mcp.json even when unmigrated files or conflicts remain.")
@click.option("--machine", is_flag=True, help="Also archive and remove local machine traces (~/.claude*, Claude Desktop).")
@click.option("--machine-only", is_flag=True, help="Clean local machine traces ONLY without touching the repository path.")
@click.option("--include-apps", is_flag=True, help="Also remove /Applications/Claude.app during machine cleanup (note: .app bundles are not archived).")
def sweep(
    path: Path,
    apply: bool,
    no_migrate: bool,
    force_delete: bool,
    machine: bool,
    machine_only: bool,
    include_apps: bool,
) -> None:
    """Migrate supported configurations and report remaining references."""
    dry_run = not apply
    mode = "DRY-RUN" if dry_run else "APPLIED"
    has_warnings = False
    if not machine_only:
        res = sweep_repo(path, migrate=not no_migrate, dry_run=dry_run, force_delete=force_delete)
        console.print(f"[bold cyan]Repo sweep ({mode}):[/bold cyan] {res.root}")
        if res.backup_archive:
            console.print(f"  Backup: {res.backup_archive}")
        has_warnings |= bool(res.warnings)
        for m in res.migrated:
            console.print(f"  [green]MIGRATE[/green] {m}")
        for r in res.removed:
            console.print(f"  [red]REMOVE [/red] {r}")
        for w in res.warnings:
            console.print(f"  [yellow]WARN   [/yellow] {w}")

    if machine or machine_only:
        mres = sweep_machine(dry_run=dry_run, include_apps=include_apps)
        console.print(f"[bold cyan]Machine sweep ({mode}):[/bold cyan] backup={mres.backup_archive}")
        has_warnings |= bool(mres.warnings)
        for m in mres.migrated:
            console.print(f"  [green]FIX    [/green] {m}")
        for r in mres.removed:
            console.print(f"  [red]REMOVE [/red] {r}")
        for w in mres.warnings:
            console.print(f"  [yellow]WARN   [/yellow] {w}")

    if dry_run:
        console.print("[dim]Dry-run complete. Re-run with --apply to execute.[/dim]")
    if has_warnings:
        sys.exit(2)


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
@click.option("--apply", is_flag=True, help="Execute history rewrite (creates mirror backup first; never auto-force-pushes).")
@click.option("--keep-paths", is_flag=True, help="Do not purge historical CLAUDE.md/.claude paths.")
@click.option("--keep-trailers", is_flag=True, help="Do not strip Co-Authored-By: Claude commit trailers.")
@click.option("--rewrite-authors", is_flag=True, help="Rewrite claude[bot] / @anthropic.com commit authors via --mailmap.")
@click.option("--author-name", default=None, help="Replacement author name for --rewrite-authors (defaults to git user.name).")
@click.option("--author-email", default=None, help="Replacement author email for --rewrite-authors (defaults to git user.email).")
@click.option("--prune-claude-branches", is_flag=True, help="Delete local claude/* branches after mirror backup and print remote delete hints.")
@click.option("--include-mcp-workflows", is_flag=True, help="Also purge .mcp.json and .github/workflows/claude*.yml from history.")
@click.option("--backup-dir", type=click.Path(path_type=Path), default=None, help="Directory for mandatory git mirror backup.")
def history(
    path: Path,
    apply: bool,
    keep_paths: bool,
    keep_trailers: bool,
    rewrite_authors: bool,
    author_name: str | None,
    author_email: str | None,
    prune_claude_branches: bool,
    include_mcp_workflows: bool,
    backup_dir: Path | None,
) -> None:
    """Rewrite git history via git-filter-repo to purge Claude files and commit trailers."""
    res = rewrite_git_history(
        path,
        dry_run=not apply,
        backup_root=backup_dir,
        strip_paths=not keep_paths,
        strip_trailers=not keep_trailers,
        rewrite_authors=rewrite_authors,
        author_name=author_name,
        author_email=author_email,
        prune_claude_branches=prune_claude_branches,
        include_mcp_workflows=include_mcp_workflows,
    )
    if res.error:
        console.print(f"[bold red]ERROR:[/bold red] {res.error}")
        sys.exit(1)
    if res.dry_run:
        console.print(f"[yellow]DRY-RUN:[/yellow] Found {res.hits_before} historical hit(s) in {res.repo}.")
        if res.pruned_branches:
            console.print(f"  Would prune local branches: {', '.join(res.pruned_branches)}")
        console.print("[dim]Re-run with --apply to create a mirror backup and run git-filter-repo.[/dim]")
        return

    console.print(f"[bold green]History findings:[/bold green] {res.hits_before} -> {res.hits_after} hit(s)")
    console.print(f"  Mirror backup: {res.backup_mirror}")
    if res.pruned_branches:
        console.print(f"  Pruned local branches: {', '.join(res.pruned_branches)}")
    remaining = scan_repo(path, include_history=False)
    if remaining.errors or not remaining.is_clean or res.hits_after:
        click.echo(f"Review required: {remaining.total_findings} working-tree findings, "
                   f"{len(remaining.errors)} scan errors, {res.hits_after} historical findings.")
        sys.exit(2)
    if res.force_push_hint:
        console.print(f"  Force-push when verified:\n    [bold]{res.force_push_hint}[/bold]")


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
@click.option("--stack", "stacks", multiple=True, help="Specific stack ID(s) to install (repeatable).")
@click.option("--all-stacks", is_flag=True, help="Install ban configs for ALL Top-20 languages/frameworks.")
@click.option("--dry-run", is_flag=True, help="Preview files that would be written.")
@click.option("--no-githooks", is_flag=True, help="Do not set git core.hooksPath to .githooks.")
@click.option("--overwrite", is_flag=True, help="Overwrite existing non-kill-claude hook/CI files and core.hooksPath.")
def guard(
    path: Path,
    stacks: tuple[str, ...],
    all_stacks: bool,
    dry_run: bool,
    no_githooks: bool,
    overwrite: bool,
) -> None:
    """Install CI workflows, pre-commit hooks, and Top-20 language/framework Anthropic bans."""
    try:
        res = install_guards(
            path,
            stack_ids=list(stacks) if stacks else None,
            all_stacks=all_stacks,
            dry_run=dry_run,
            activate_githooks=not no_githooks,
            overwrite=overwrite,
        )
    except ValueError as exc:
        console.print(f"[bold red]ERROR:[/bold red] {exc}")
        sys.exit(2)

    console.print(f"[bold green]Guards installed ({'DRY-RUN' if dry_run else 'APPLIED'}):[/bold green] stacks={res.stacks_selected}")
    for f in res.files_written:
        console.print(f"  [green]WROTE[/green] {f}")
    for c in res.skipped_conflicts:
        console.print(f"  [yellow]SKIP [/yellow] {c}")
    if res.git_hooks_configured:
        console.print("  [cyan]GIT[/cyan] core.hooksPath would be set to .githooks" if dry_run else "  [cyan]GIT[/cyan] core.hooksPath set to .githooks")
    if res.integration_required:
        console.print(f"Manual native linter integration required: {', '.join(res.integration_required)}")
    if res.ci_scripts_generated:
        console.print(f"CI scripts generated (not verified active): {', '.join(res.ci_scripts_generated)}")
    if res.skipped_conflicts:
        sys.exit(2)


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."), required=False)
def stacks(path: Path) -> None:
    """List all Top-20 supported languages/frameworks and show which are detected."""
    detected = set(detect_stacks(path))
    table = Table(title="Supported Top-20 Languages & Frameworks")
    table.add_column("ID", style="cyan")
    table.add_column("Stack", style="bold")
    table.add_column("Native Enforcement Tool")
    table.add_column("Detected", justify="center")
    for s in TOP_20_STACKS:
        table.add_row(s.id, s.name, s.tool, "YES" if s.id in detected else "")
    console.print(table)


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
@click.option("--preset", type=click.Choice(["declaude", "concise"]), default="declaude", help="Public statement template.")
@click.option("--statement-file", type=click.Path(exists=True, path_type=Path), default=None, help="Custom markdown statement file (overrides --preset).")
@click.option("--branch", default=DEFAULT_BRANCH, show_default=True, help="PR branch name.")
@click.option("--base", "base_branch", default=None, help="Target base branch (auto-detected from origin/HEAD if omitted).")
@click.option("--title", default=DEFAULT_PR_TITLE, show_default=True, help="Pull request title.")
@click.option("--no-sweep", is_flag=True, help="Skip sweeping/migrating Claude configs before opening the PR.")
@click.option("--with-guards", is_flag=True, help="Also install CI workflows, git hooks, and Top-20 stack bans in the PR.")
@click.option("--no-docs", is_flag=True, help="Skip updating README.md and CHANGELOG.md.")
@click.option("--mitnc-note", is_flag=True, help="Include an informational link to the-shop/mitnc (MIT + No Capture) in the PR body (does NOT change LICENSE).")
@click.option("--mention-org", is_flag=True, help="Tag @anthropics in the PR body/comment (never tags unrelated personal handles like @claude).")
@click.option("--comment", "post_comment", is_flag=True, help="Also post a statement comment on the created PR.")
@click.option("--phased", is_flag=True, help="Open 2 separate PRs from base: (1) Sweep & Statement, (2) Ban Guards.")
@click.option("--allow-dirty", is_flag=True, help="Allow preview with uncommitted changes. Publishing requires a clean tree.")
@click.option("--apply", is_flag=True, help="Create branch, commit, push, and open PR(s) (default is dry-run preview).")
def pr(
    path: Path,
    preset: str,
    statement_file: Path | None,
    branch: str,
    base_branch: str | None,
    title: str,
    no_sweep: bool,
    with_guards: bool,
    no_docs: bool,
    mitnc_note: bool,
    mention_org: bool,
    post_comment: bool,
    phased: bool,
    allow_dirty: bool,
    apply: bool,
) -> None:
    """Open a #DeClaude statement PR (GitHub, GitLab, Gitea/Forgejo, Bitbucket, or any Git host)."""
    if phased:
        if branch != DEFAULT_BRANCH or title != DEFAULT_PR_TITLE:
            raise click.UsageError("--phased uses standard per-phase branch names and titles; omit --branch/--title.")
        results = open_phased_prs(
            path,
            preset=preset,
            statement_file=statement_file,
            base_branch=base_branch,
            with_sweep=not no_sweep,
            with_guards=True,
            with_docs=not no_docs,
            mitnc_note=mitnc_note,
            mention_org=mention_org,
            post_comment=post_comment,
            allow_dirty=allow_dirty,
            dry_run=not apply,
        )
        for idx, res in enumerate(results, start=1):
            if res.error:
                console.print(f"[bold red]PHASE {idx} ERROR:[/bold red] {res.error}")
                sys.exit(1)
            mode = "DRY-RUN" if res.dry_run else ("PR CREATED" if res.pr_url else "BRANCH PUSHED")
            console.print(f"[bold cyan]Phase {idx} ({mode}):[/bold cyan] {res.branch} -> {res.base_branch}")
            if res.pr_url:
                console.print(f"  [bold green]URL:[/bold green] {res.pr_url}")
            elif res.pr_manual_url:
                console.print(f"  [bold yellow]Manual PR URL:[/bold yellow] {res.pr_manual_url}")
            console.print(f"  [bold]Files queued/updated:[/bold] {len(res.files_updated)}")
            for w in res.warnings:
                console.print(f"  [yellow]WARN[/yellow] {w}")
        if not apply:
            console.print("[dim]Dry-run complete. Re-run with --apply to push branches and open PR(s).[/dim]")
        return

    res = open_statement_pr(
        path,
        preset=preset,
        statement_file=statement_file,
        branch=branch,
        base_branch=base_branch,
        title=title,
        with_sweep=not no_sweep,
        with_guards=with_guards,
        with_docs=not no_docs,
        mitnc_note=mitnc_note,
        mention_org=mention_org,
        post_comment=post_comment,
        allow_dirty=allow_dirty,
        dry_run=not apply,
    )
    if res.error:
        console.print(f"[bold red]ERROR:[/bold red] {res.error}")
        sys.exit(1)

    mode = "DRY-RUN" if res.dry_run else ("PR CREATED" if res.pr_url else "BRANCH PUSHED")
    console.print(f"[bold cyan]Statement PR ({mode}):[/bold cyan] {res.branch} -> {res.base_branch}")
    if res.pr_url:
        console.print(f"  [bold green]URL:[/bold green] {res.pr_url}")
    elif res.pr_manual_url:
        console.print(f"  [bold yellow]Manual PR URL:[/bold yellow] {res.pr_manual_url}")
    console.print(f"  [bold]Title:[/bold] {res.pr_title}")
    console.print(f"  [bold]Files queued/updated:[/bold] {len(res.files_updated)}")
    for w in res.warnings:
        console.print(f"  [yellow]WARN[/yellow] {w}")
    if res.dry_run:
        console.print("\n[bold]--- PR Body Preview ---[/bold]")
        console.print(res.pr_body)
        console.print("[dim]Dry-run complete. Re-run with --apply to commit, push, and open the PR.[/dim]")


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
@click.option("--json", "as_json", is_flag=True, help="Output machine-readable JSON.")
def verify(path: Path, as_json: bool) -> None:
    """Validate migrated AGENTS.md, skills, Codex TOML, MCP JSON, hooks, and CI configs."""
    res = verify_repo(path)
    if as_json:
        payload = {
            "root": str(res.root),
            "ok": res.ok,
            "checked": res.checked,
            "passed": res.passed,
            "warnings": res.warnings,
            "errors": res.errors,
        }
        click.echo(json.dumps(payload, indent=2))
        sys.exit(0 if res.ok else 1)

    console.print(
        f"[bold cyan]Verify:[/bold cyan] {res.root}  "
        f"(checked={len(res.checked)}, passed={len(res.passed)}, "
        f"warnings={len(res.warnings)}, errors={len(res.errors)})"
    )
    for item in res.passed:
        console.print(f"  [green]OK  [/green] {item}")
    for w in res.warnings:
        console.print(f"  [yellow]WARN[/yellow] {w}")
    for e in res.errors:
        console.print(f"  [bold red]ERR [/bold red] {e}")
    sys.exit(0 if res.ok else 1)


@main.command()
@click.argument("backup", type=click.Path(exists=True, path_type=Path))
@click.argument("target", type=click.Path(exists=True, file_okay=False, path_type=Path), required=False, default=None)
@click.option("--apply", is_flag=True, help="Execute restore (default is dry-run preview).")
@click.option("--force", is_flag=True, help="Allow mirror restore on a dirty Git working tree.")
def restore(backup: Path, target: Path | None, apply: bool, force: bool) -> None:
    """Undo a sweep or history rewrite by restoring a repo/machine backup tarball or Git mirror."""
    res = restore_backup(backup, target, dry_run=not apply, force=force)
    if res.error:
        console.print(f"[bold red]ERROR:[/bold red] {res.error}")
        sys.exit(1)
    mode = "DRY-RUN" if res.dry_run else "RESTORED"
    console.print(f"[bold cyan]Restore ({mode}, {res.kind}):[/bold cyan] {res.backup} -> {res.target}")
    for item in res.restored[:30]:
        console.print(f"  [green]{'WOULD RESTORE' if res.dry_run else 'RESTORED'}[/green] {item}")
    if len(res.restored) > 30:
        console.print(f"  [dim]... and {len(res.restored) - 30} more item(s)[/dim]")
    for w in res.warnings:
        console.print(f"  [yellow]WARN[/yellow] {w}")
    if res.dry_run:
        console.print("[dim]Dry-run complete. Re-run with --apply to restore.[/dim]")


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=Path("."))
def tui(path: Path) -> None:
    """Launch the interactive Textual TUI."""
    from kill_claude.tui import run_tui

    run_tui(path)


def cli_entry() -> None:
    """Process entrypoint with clean Ctrl+C / SIGINT shutdown (no tracebacks)."""
    try:
        main(standalone_mode=False)
    except click.exceptions.Abort:
        click.echo("Interrupted.", err=True)
        sys.exit(130)
    except click.ClickException as exc:
        exc.show()
        sys.exit(exc.exit_code)
    except click.exceptions.Exit as exc:
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        click.echo("Interrupted.", err=True)
        sys.exit(130)
