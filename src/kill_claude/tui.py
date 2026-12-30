"""Interactive Textual TUI for kill-claude."""

from __future__ import annotations

from pathlib import Path

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Header,
    RichLog,
    SelectionList,
    Static,
    TabbedContent,
    TabPane,
)

from kill_claude.guards.registry import TOP_20_STACKS, detect_stacks, install_guards
from kill_claude.history import has_git_filter_repo, rewrite_git_history
from kill_claude.pr import open_statement_pr
from kill_claude.scanner import scan_machine, scan_repo
from kill_claude.sweeper import sweep_machine, sweep_repo


class KillClaudeApp(App[None]):
    """Interactive terminal UI for sweeping, rewriting history, and blocking Claude/Anthropic."""

    TITLE = "kill-claude — Clean Sweep & Ban Anthropic/Claude"
    SUB_TITLE = "Migrate to AGENTS.md • Optional git-filter-repo History Rewrite • Top-20 CI/Hook Guards"
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "run_scan", "Rescan"),
    ]

    CSS = """
    Screen {
        layout: vertical;
    }
    .panel {
        padding: 1 2;
    }
    .controls {
        height: auto;
        margin-bottom: 1;
    }
    Button {
        margin-right: 1;
    }
    #log {
        height: 1fr;
        border: solid $accent;
        padding: 0 1;
    }
    #stack-list {
        height: 14;
        border: solid $primary;
        margin-bottom: 1;
    }
    .warn-box {
        border: heavy $error;
        padding: 1;
        margin-bottom: 1;
    }
    """

    def __init__(self, target_dir: Path) -> None:
        super().__init__()
        self.target_dir = target_dir.resolve()
        self.detected_stacks = detect_stacks(self.target_dir)

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="scan"):
            with TabPane("1. Scan", id="scan"):
                with Vertical(classes="panel"):
                    yield Static(f"Target repository: [bold]{self.target_dir}[/bold]")
                    with Horizontal(classes="controls"):
                        yield Button("Scan Repo + Git History", id="btn-scan-repo", variant="primary")
                        yield Button("Scan Local Machine (~)", id="btn-scan-machine", variant="warning")

            with TabPane("2. Sweep & Migrate", id="sweep"):
                with Vertical(classes="panel"):
                    yield Checkbox("Migrate CLAUDE.md, skills, commands, and .mcp.json -> AGENTS.md / .agents / .codex", value=True, id="chk-migrate")
                    yield Checkbox("Dry-run only (preview without writing)", value=True, id="chk-sweep-dry")
                    with Horizontal(classes="controls"):
                        yield Button("Run Repo Sweep", id="btn-run-sweep", variant="primary")
                        yield Button("Run Machine Cleanup (~)", id="btn-run-machine", variant="error")

            with TabPane("3. Rewrite Git History", id="history"):
                with Vertical(classes="panel"):
                    yield Static(
                        "[bold red]Destructive Operation (Opt-In):[/bold red] Rewrites commits using "
                        "[bold]git-filter-repo[/bold]. A full [bold]git clone --mirror[/bold] backup is "
                        "ALWAYS created first, and kill-claude NEVER force-pushes automatically.",
                        classes="warn-box",
                    )
                    yield Checkbox("Purge CLAUDE.md, .claude/, .claude-plugin/ from all commits", value=True, id="chk-hist-paths")
                    yield Checkbox("Strip Co-Authored-By: Claude & Generated-with trailers", value=True, id="chk-hist-trailers")
                    yield Checkbox("I understand history SHAs will change (uncheck for dry-run)", value=False, id="chk-hist-confirm")
                    with Horizontal(classes="controls"):
                        yield Button("Preview / Run History Rewrite", id="btn-run-history", variant="error")

            with TabPane("4. Top-20 Ban Guards", id="guards"):
                with VerticalScroll(classes="panel"):
                    yield Static(
                        f"Auto-detected stacks: [bold]{', '.join(self.detected_stacks) or 'none (universal CI + hooks will still be installed)'}[/bold]"
                    )
                    selections = [
                        (f"{s.name} — {s.tool}", s.id, s.id in self.detected_stacks)
                        for s in TOP_20_STACKS
                    ]
                    yield SelectionList[str](*selections, id="stack-list")
                    yield Checkbox("Configure git core.hooksPath = .githooks", value=True, id="chk-hooks")
                    with Horizontal(classes="controls"):
                        yield Button("Install Selected Guards + CI", id="btn-install-guards", variant="success")
                        yield Button("Install ALL Top-20 Guards", id="btn-install-all", variant="primary")

            with TabPane("5. Open Statement PR", id="statement-pr"):
                with VerticalScroll(classes="panel"):
                    yield Static(
                        "Create a clean [bold]#DeClaude[/bold] PR migrating this repo, updating "
                        "[bold]README.md[/bold] & [bold]CHANGELOG.md[/bold], and explaining why "
                        "(privacy/telemetry, research freedom, developer autonomy)."
                    )
                    yield Checkbox("Sweep & migrate Claude configs -> AGENTS.md / .agents / .codex", value=True, id="chk-pr-sweep")
                    yield Checkbox("Also install CI workflows & Top-20 stack ban guards", value=False, id="chk-pr-guards")
                    yield Checkbox("Update README.md & CHANGELOG.md with dated #DeClaude statement", value=True, id="chk-pr-docs")
                    yield Checkbox("Include informational link to the-shop/mitnc (MIT + No Capture; does not change LICENSE)", value=False, id="chk-pr-mitnc")
                    yield Checkbox("Tag @anthropics in PR body/comment (never tags unrelated personal @claude handle)", value=False, id="chk-pr-mention")
                    yield Checkbox("Post a separate PR comment", value=False, id="chk-pr-comment")
                    yield Checkbox("Dry-run preview only (uncheck to push branch & open PR via gh)", value=True, id="chk-pr-dry")
                    with Horizontal(classes="controls"):
                        yield Button("Preview / Open Statement PR", id="btn-open-pr", variant="primary")

        yield RichLog(id="log", highlight=True, markup=True)
        yield Footer()

    def on_mount(self) -> None:
        self.action_run_scan()

    def _log(self, text: str) -> None:
        self.query_one("#log", RichLog).write(text)

    def action_run_scan(self) -> None:
        log = self.query_one("#log", RichLog)
        log.clear()
        self._log(f"[bold cyan]Scanning {self.target_dir}...[/bold cyan]")
        rep = scan_repo(self.target_dir, include_history=True)
        self._log(
            f"Files: {len(rep.banned_files)} | Dirs: {len(rep.banned_dirs)} | "
            f".mcp.json: {len(rep.mcp_files)} | Reverse symlinks: {len(rep.reverse_symlinks)} | "
            f"Content hits: {len(rep.content_matches)} | Info docs: {len(rep.informational_matches)} | "
            f"History hits: {len(rep.history_hits)}"
        )
        for item in rep.banned_files:
            self._log(f"  [red]FILE[/red] {item}")
        for item in rep.banned_dirs:
            self._log(f"  [red]DIR [/red] {item}/")
        for item in rep.mcp_files:
            self._log(f"  [yellow]MCP [/yellow] {item}")
        for item in rep.reverse_symlinks:
            self._log(f"  [bold yellow]REVERSE SYMLINK[/bold yellow] {item}")
        for m in rep.content_matches[:25]:
            self._log(f"  [magenta]{m.rule}[/magenta] {m.path}:{m.line_no} -> {m.snippet}")
        for h in rep.history_hits[:25]:
            self._log(f"  [blue]HISTORY[/blue] {h.commit} [{h.kind}] {h.detail}")
        for error in rep.errors:
            self._log(f"[yellow]Scan incomplete: {error}[/yellow]")
        if rep.is_clean:
            self._log("[bold green]Clean! Zero Claude/Anthropic traces found in repo.[/bold green]")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-scan-repo":
            self.action_run_scan()
        elif bid == "btn-scan-machine":
            traces = scan_machine()
            self._log(f"[bold cyan]Machine scan found {len(traces)} trace(s):[/bold cyan]")
            for t in traces:
                self._log(f"  [red]TRACE[/red] {t}")
        elif bid == "btn-run-sweep":
            migrate = self.query_one("#chk-migrate", Checkbox).value
            dry_run = self.query_one("#chk-sweep-dry", Checkbox).value
            res = sweep_repo(self.target_dir, migrate=migrate, dry_run=dry_run)
            mode = "DRY-RUN" if dry_run else "APPLIED"
            self._log(f"[bold cyan]Sweep ({mode}): migrated={len(res.migrated)}, removed={len(res.removed)}[/bold cyan]")
            if res.backup_archive:
                self._log(f"Backup: {res.backup_archive}")
            for m in res.migrated:
                self._log(f"  [green]MIGRATE[/green] {m}")
            for r in res.removed:
                self._log(f"  [red]REMOVE [/red] {r}")
            for w in res.warnings:
                self._log(f"  [yellow]WARN[/yellow] {w}")
        elif bid == "btn-run-machine":
            dry_run = self.query_one("#chk-sweep-dry", Checkbox).value
            res = sweep_machine(dry_run=dry_run)
            mode = "DRY-RUN" if dry_run else "APPLIED"
            self._log(f"[bold cyan]Machine cleanup ({mode}): backup={res.backup_archive}[/bold cyan]")
            for r in res.removed:
                self._log(f"  [red]REMOVE[/red] {r}")
            for warning in res.warnings:
                self._log(f"Warning: {warning}")
        elif bid == "btn-run-history":
            if not has_git_filter_repo():
                self._log("[bold red]git-filter-repo not installed (`brew install git-filter-repo`).[/bold red]")
                return
            strip_paths = self.query_one("#chk-hist-paths", Checkbox).value
            strip_trailers = self.query_one("#chk-hist-trailers", Checkbox).value
            confirmed = self.query_one("#chk-hist-confirm", Checkbox).value
            res = rewrite_git_history(
                self.target_dir,
                dry_run=not confirmed,
                strip_paths=strip_paths,
                strip_trailers=strip_trailers,
            )
            if res.error:
                self._log(f"[bold red]ERROR:[/bold red] {res.error}")
            elif res.dry_run:
                self._log(f"[yellow]DRY-RUN:[/yellow] {res.hits_before} history finding(s). Rewrite covers selected paths and trailers. Check confirmation box to execute.")
            else:
                self._log(
                    f"[bold green]History findings after path and trailer rewrite[/bold green] hits {res.hits_before} -> {res.hits_after}\n"
                    f"  Mirror backup: {res.backup_mirror}\n"
                )
                remaining = scan_repo(self.target_dir, include_history=False)
                if res.hits_after or not remaining.is_clean:
                    self._log(f"Review required: {remaining.total_findings} working-tree findings, "
                              f"{len(remaining.errors)} scan errors, {res.hits_after} historical findings.")
                elif res.force_push_hint:
                    self._log(f"Push after review: {res.force_push_hint}")
        elif bid in ("btn-install-guards", "btn-install-all"):
            sel_list = self.query_one("#stack-list", SelectionList)
            stacks = None if bid == "btn-install-all" else list(sel_list.selected)
            hooks = self.query_one("#chk-hooks", Checkbox).value
            res = install_guards(
                self.target_dir,
                stack_ids=stacks,
                all_stacks=(bid == "btn-install-all"),
                dry_run=False,
                activate_githooks=hooks,
            )
            self._log(f"[bold green]Installed {len(res.files_written)} guard files for stacks: {res.stacks_selected}[/bold green]")
            for f in res.files_written:
                self._log(f"  [green]WROTE[/green] {f}")
            for conflict in res.skipped_conflicts:
                self._log(f"  [yellow]CONFLICT[/yellow] {conflict}")
            if res.integration_required:
                self._log(f"Manual native linter integration required: {', '.join(res.integration_required)}")
            if res.ci_scripts_generated:
                self._log(f"CI scripts generated (not verified active): {', '.join(res.ci_scripts_generated)}")
        elif bid == "btn-open-pr":
            dry_run = self.query_one("#chk-pr-dry", Checkbox).value
            res = open_statement_pr(
                self.target_dir,
                preset="declaude",
                with_sweep=self.query_one("#chk-pr-sweep", Checkbox).value,
                with_guards=self.query_one("#chk-pr-guards", Checkbox).value,
                with_docs=self.query_one("#chk-pr-docs", Checkbox).value,
                mitnc_note=self.query_one("#chk-pr-mitnc", Checkbox).value,
                mention_org=self.query_one("#chk-pr-mention", Checkbox).value,
                post_comment=self.query_one("#chk-pr-comment", Checkbox).value,
                dry_run=dry_run,
            )
            if res.error:
                self._log(f"[bold red]ERROR:[/bold red] {res.error}")
            elif res.dry_run:
                self._log(f"[yellow]PR DRY-RUN:[/yellow] {res.branch} -> {res.base_branch} ({len(res.files_updated)} change(s))")
                self._log(res.pr_body)
            else:
                self._log(f"[bold green]PR CREATED:[/bold green] {res.pr_url}")


def run_tui(target_dir: Path) -> None:
    KillClaudeApp(target_dir).run()
