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
from kill_claude.scanner import scan_machine, scan_repo
from kill_claude.sweeper import sweep_machine, sweep_repo

console = Console()


@click.group(invoke_without_command=True)
@click.version_option(__version__, prog_name="kill-claude")
@click.option("--path", "target_path", type=click.Path(path_type=Path), default=Path("."), help="Target repository directory.")
@click.pass_context
def main(ctx: click.Context, target_path: Path) -> None:
    """Clean-sweep Claude/Anthropic traces and ban them across CI, git hooks, and Top-20 stacks.

    Run without a subcommand to launch the interactive TUI.
    """
    ctx.ensure_object(dict)
    ctx.obj["path"] = target_path.resolve()
    if ctx.invoked_subcommand is None:
        from kill_claude.tui import run_tui

        run_tui(ctx.obj["path"])


@main.command()
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=Path("."))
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
    table.add_row("Git history hits", str(len(report.history_hits)), ", ".join(f"{h.commit}:{h.kind}" for h in report.history_hits[:3]))
    if machine:
        table.add_row("Machine traces", str(len(report.machine_traces)), ", ".join(report.machine_traces[:3]))
    console.print(table)
    for error in report.errors:
        console.print(f"Scan incomplete: {error}")
    sys.exit(2 if report.errors else 0 if report.is_clean else 1)


@main.command()
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=Path("."))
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
    """Migrate to vendor-neutral AGENTS.md and remove all Claude/Anthropic traces."""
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
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=Path("."))
@click.option("--apply", is_flag=True, help="Execute history rewrite (creates mirror backup first; never auto-force-pushes).")
@click.option("--keep-paths", is_flag=True, help="Do not purge historical CLAUDE.md/.claude paths.")
@click.option("--keep-trailers", is_flag=True, help="Do not strip Co-Authored-By: Claude commit trailers.")
@click.option("--backup-dir", type=click.Path(path_type=Path), default=None, help="Directory for mandatory git mirror backup.")
def history(path: Path, apply: bool, keep_paths: bool, keep_trailers: bool, backup_dir: Path | None) -> None:
    """Rewrite git history via git-filter-repo to purge Claude files and commit trailers."""
    res = rewrite_git_history(
        path,
        dry_run=not apply,
        backup_root=backup_dir,
        strip_paths=not keep_paths,
        strip_trailers=not keep_trailers,
    )
    if res.error:
        console.print(f"[bold red]ERROR:[/bold red] {res.error}")
        sys.exit(1)
    if res.dry_run:
        console.print(f"[yellow]DRY-RUN:[/yellow] Found {res.hits_before} historical hit(s) in {res.repo}.")
        console.print("[dim]Re-run with --apply to create a mirror backup and run git-filter-repo.[/dim]")
        return

    console.print(f"[bold green]History rewritten:[/bold green] {res.hits_before} -> {res.hits_after} hit(s)")
    console.print(f"  Mirror backup: {res.backup_mirror}")
    if res.force_push_hint:
        console.print(f"  Force-push when verified:\n    [bold]{res.force_push_hint}[/bold]")


@main.command()
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=Path("."))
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
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=Path("."), required=False)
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
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=Path("."))
def tui(path: Path) -> None:
    """Launch the interactive Textual TUI."""
    from kill_claude.tui import run_tui

    run_tui(path)
