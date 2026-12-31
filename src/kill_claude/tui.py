"""Interactive Textual TUI for kill-claude (non-blocking background workers)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from textual import work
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

    TITLE = "kill-claude — Migrate off Claude/Anthropic"
    SUB_TITLE = "AGENTS.md • Safe History Rewrite • Top-20 CI/Hook Guards"
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "run_scan", "Rescan"),
        ("c", "clear_log", "Clear Log"),
    ]

    CSS = """
    Screen {
        layout: vertical;
    }
    TabbedContent {
        height: 60%;
        min-height: 11;
    }
    TabbedContent ContentSwitcher {
        height: 1fr;
    }
    TabPane {
        height: 1fr;
        padding: 0;
    }
    .panel {
        height: 1fr;
        padding: 1 2;
    }
    .tab-body {
        height: 1fr;
        padding: 0 2 0 2;
    }
    .scroll-opts {
        height: 1fr;
        padding: 0;
    }
    .controls {
        height: auto;
        margin-top: 0;
        margin-bottom: 0;
    }
    Button {
        margin-right: 1;
    }
    #log {
        height: 1fr;
        min-height: 6;
        border: solid $accent;
        padding: 0 1;
    }
    #stack-list {
        height: 6;
        border: solid $primary;
        margin: 0 0 1 0;
    }
    .warn-box {
        border: heavy $error;
        padding: 0 1;
        margin-bottom: 1;
    }
    """

    def __init__(self, target_dir: Path) -> None:
        super().__init__()
        # Never walk the filesystem in __init__ — paint immediately even in huge workspace dirs.
        self.target_dir = target_dir.resolve()
        self.detected_stacks: list[str] = []
        self._stacks_loaded = False

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="scan"):
            with TabPane("1. Scan", id="scan"):
                with Vertical(classes="panel"):
                    yield Static(f"Target directory: [bold]{self.target_dir}[/bold]")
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
                with Vertical(classes="tab-body"):
                    with VerticalScroll(classes="scroll-opts"):
                        yield Static(
                            "[bold red]Destructive Operation (Opt-In):[/bold red] Rewrites commits using "
                            "[bold]git-filter-repo[/bold]. A full [bold]git clone --mirror[/bold] backup is "
                            "created first, and kill-claude NEVER force-pushes automatically.",
                            classes="warn-box",
                        )
                        yield Checkbox("Purge CLAUDE.md, .claude/, .claude-plugin/ from all commits", value=True, id="chk-hist-paths")
                        yield Checkbox("Strip Co-Authored-By: Claude & Generated-with trailers", value=True, id="chk-hist-trailers")
                        yield Checkbox("Rewrite claude[bot] / @anthropic.com authors via --mailmap", value=False, id="chk-hist-authors")
                        yield Checkbox("Prune local claude/* branches & print leased remote delete hints", value=False, id="chk-hist-branches")
                        yield Checkbox("Also purge .mcp.json & .github/workflows/claude*.yml from history", value=False, id="chk-hist-mcp-wf")
                        yield Checkbox("I understand history SHAs will change (uncheck for dry-run)", value=False, id="chk-hist-confirm")
                    with Horizontal(classes="controls"):
                        yield Button("Preview / Run History Rewrite", id="btn-run-history", variant="error")

            with TabPane("4. Top-20 Ban Guards", id="guards"):
                with Vertical(classes="tab-body"):
                    with VerticalScroll(classes="scroll-opts"):
                        yield Static("Auto-detected stacks: [dim]pending detection...[/dim]", id="stack-status")
                        selections = [(f"{s.name} — {s.tool}", s.id, False) for s in TOP_20_STACKS]
                        yield SelectionList[str](*selections, id="stack-list")
                        yield Checkbox("Configure git core.hooksPath = .githooks", value=True, id="chk-hooks")
                        yield Checkbox("Dry-run only (preview files without writing)", value=True, id="chk-guards-dry")
                    with Horizontal(classes="controls"):
                        yield Button("Install Selected Guards + CI", id="btn-install-guards", variant="success")
                        yield Button("Install ALL Top-20 Guards", id="btn-install-all", variant="primary")

            with TabPane("5. Open Statement PR", id="statement-pr"):
                with Vertical(classes="tab-body"):
                    with VerticalScroll(classes="scroll-opts"):
                        yield Static(
                            "Create a [bold]#DeClaude[/bold] PR migrating this repo, updating "
                            "[bold]README.md[/bold] & [bold]CHANGELOG.md[/bold], and explaining why."
                        )
                        yield Checkbox("Sweep & migrate Claude configs -> AGENTS.md / .agents / .codex", value=True, id="chk-pr-sweep")
                        yield Checkbox("Also install CI workflows & Top-20 stack ban guards", value=False, id="chk-pr-guards")
                        yield Checkbox("Update README.md & CHANGELOG.md with dated #DeClaude statement", value=True, id="chk-pr-docs")
                        yield Checkbox("Include informational link to the-shop/mitnc (does not change LICENSE)", value=False, id="chk-pr-mitnc")
                        yield Checkbox("Tag @anthropics in PR body/comment (never tags unrelated @claude)", value=False, id="chk-pr-mention")
                        yield Checkbox("Post a separate PR comment", value=False, id="chk-pr-comment")
                        yield Checkbox("Dry-run preview only (uncheck to push branch & open PR via gh)", value=True, id="chk-pr-dry")
                    with Horizontal(classes="controls"):
                        yield Button("Preview / Open Statement PR", id="btn-open-pr", variant="primary")

        log = RichLog(id="log", highlight=True, markup=True, wrap=True)
        log.border_title = "Output Log"
        yield log
        yield Footer()

    def on_mount(self) -> None:
        if (self.target_dir / ".git").exists():
            self._detect_stacks_worker()
            self.action_run_scan()
        else:
            self._log(f"[bold cyan]Ready:[/bold cyan] {self.target_dir}")
            self._log(
                "[yellow]Note:[/yellow] This folder is not a single Git repository root. "
                "Click [bold]Scan Repo + Git History[/bold] to scan recursively, "
                "[bold]Scan Local Machine (~)[/bold] for machine traces, "
                "or run [bold]kill-claude --path <repo>[/bold] inside a specific repository."
            )
            self._update_stack_status("click Tab 4 or run inside a repository to auto-detect")

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if event.pane.id == "guards" and not self._stacks_loaded:
            self._detect_stacks_worker()

    def _log(self, text: str) -> None:
        self.query_one("#log", RichLog).write(text)

    def _clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()

    def _update_stack_status(self, text: str) -> None:
        self.query_one("#stack-status", Static).update(f"Auto-detected stacks: [bold]{text}[/bold]")

    def _apply_detected_stacks(self, stacks: list[str]) -> None:
        self.detected_stacks = stacks
        self._stacks_loaded = True
        label = ", ".join(stacks) or "none (universal CI + hooks will still be installed)"
        self._update_stack_status(label)
        sel_list = self.query_one("#stack-list", SelectionList)
        for sid in stacks:
            sel_list.select(sid)

    @work(thread=True, exclusive=True, group="stacks")
    def _detect_stacks_worker(self) -> None:
        try:
            found = detect_stacks(self.target_dir)
            self.call_from_thread(self._apply_detected_stacks, found)
        except Exception as exc:
            self.call_from_thread(self._update_stack_status, f"detection failed ({exc})")

    def action_clear_log(self) -> None:
        self._clear_log()

    def action_run_scan(self) -> None:
        self._clear_log()
        self._log(f"[bold cyan]Scanning {self.target_dir} in background...[/bold cyan]")
        self._scan_repo_worker()

    @work(thread=True, exclusive=True, group="op")
    def _scan_repo_worker(self) -> None:
        try:
            rep = scan_repo(self.target_dir, include_history=True)
            lines = [
                f"Files: {len(rep.banned_files)} | Dirs: {len(rep.banned_dirs)} | "
                f".mcp.json: {len(rep.mcp_files)} | Reverse symlinks: {len(rep.reverse_symlinks)} | "
                f"Content hits: {len(rep.content_matches)} | Info docs: {len(rep.informational_matches)} | "
                f"History hits: {len(rep.history_hits)}"
            ]
            lines.extend(f"  [red]FILE[/red] {item}" for item in rep.banned_files)
            lines.extend(f"  [red]DIR [/red] {item}/" for item in rep.banned_dirs)
            lines.extend(f"  [yellow]MCP [/yellow] {item}" for item in rep.mcp_files)
            lines.extend(f"  [bold yellow]REVERSE SYMLINK[/bold yellow] {item}" for item in rep.reverse_symlinks)
            lines.extend(
                f"  [magenta]{m.rule}[/magenta] {m.path}:{m.line_no} -> {m.snippet}"
                for m in rep.content_matches[:25]
            )
            if len(rep.content_matches) > 25:
                lines.append(f"  [dim]... and {len(rep.content_matches) - 25} more content hit(s)[/dim]")
            lines.extend(
                f"  [blue]HISTORY[/blue] {h.commit} [{h.kind}] {h.detail}"
                for h in rep.history_hits[:25]
            )
            if len(rep.history_hits) > 25:
                lines.append(f"  [dim]... and {len(rep.history_hits) - 25} more history hit(s)[/dim]")
            lines.extend(f"[yellow]Scan incomplete: {error}[/yellow]" for error in rep.errors)
            if rep.is_clean:
                lines.append("[bold green]Clean! Zero blocking Claude/Anthropic traces found in repo.[/bold green]")
            self.call_from_thread(self._emit_lines, lines, "Repository scan complete", "information")
        except Exception as exc:
            self.call_from_thread(self._emit_lines, [f"[bold red]ERROR:[/bold red] {exc}"], f"Error: {exc}", "error")

    def _emit_lines(self, lines: list[str], toast: str | None = None, severity: Any = "information") -> None:
        for line in lines:
            self._log(line)
        if toast:
            self.notify(toast, severity=severity)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-scan-repo":
            self.action_run_scan()
        elif bid == "btn-scan-machine":
            self._log("[bold cyan]Scanning local machine (~) in background...[/bold cyan]")
            self._run_action_worker("scan-machine", {})
        elif bid == "btn-run-sweep":
            opts = {
                "migrate": self.query_one("#chk-migrate", Checkbox).value,
                "dry_run": self.query_one("#chk-sweep-dry", Checkbox).value,
            }
            self._log("[bold cyan]Running repository sweep in background...[/bold cyan]")
            self._run_action_worker("sweep-repo", opts)
        elif bid == "btn-run-machine":
            opts = {"dry_run": self.query_one("#chk-sweep-dry", Checkbox).value}
            self._log("[bold cyan]Running machine cleanup in background...[/bold cyan]")
            self._run_action_worker("sweep-machine", opts)
        elif bid == "btn-run-history":
            if not has_git_filter_repo():
                self._log("[bold red]git-filter-repo not installed (`brew install git-filter-repo`).[/bold red]")
                self.notify("git-filter-repo not installed", severity="error")
                return
            opts = {
                "strip_paths": self.query_one("#chk-hist-paths", Checkbox).value,
                "strip_trailers": self.query_one("#chk-hist-trailers", Checkbox).value,
                "rewrite_authors": self.query_one("#chk-hist-authors", Checkbox).value,
                "prune_claude_branches": self.query_one("#chk-hist-branches", Checkbox).value,
                "include_mcp_workflows": self.query_one("#chk-hist-mcp-wf", Checkbox).value,
                "confirmed": self.query_one("#chk-hist-confirm", Checkbox).value,
            }
            self._log("[bold cyan]Running history rewrite check in background...[/bold cyan]")
            self._run_action_worker("history", opts)
        elif bid in ("btn-install-guards", "btn-install-all"):
            sel_list = self.query_one("#stack-list", SelectionList)
            opts = {
                "stacks": None if bid == "btn-install-all" else list(sel_list.selected),
                "all_stacks": bid == "btn-install-all",
                "hooks": self.query_one("#chk-hooks", Checkbox).value,
                "dry_run": self.query_one("#chk-guards-dry", Checkbox).value,
            }
            self._log("[bold cyan]Running guard generator in background...[/bold cyan]")
            self._run_action_worker("guards", opts)
        elif bid == "btn-open-pr":
            opts = {
                "with_sweep": self.query_one("#chk-pr-sweep", Checkbox).value,
                "with_guards": self.query_one("#chk-pr-guards", Checkbox).value,
                "with_docs": self.query_one("#chk-pr-docs", Checkbox).value,
                "mitnc_note": self.query_one("#chk-pr-mitnc", Checkbox).value,
                "mention_org": self.query_one("#chk-pr-mention", Checkbox).value,
                "post_comment": self.query_one("#chk-pr-comment", Checkbox).value,
                "dry_run": self.query_one("#chk-pr-dry", Checkbox).value,
            }
            self._log("[bold cyan]Running statement PR pre-flight in background...[/bold cyan]")
            self._run_action_worker("pr", opts)

    @work(thread=True, exclusive=True, group="op")
    def _run_action_worker(self, action: str, opts: dict[str, Any]) -> None:
        lines: list[str] = []
        toast = "Done"
        severity = "information"
        try:
            if action == "scan-machine":
                traces = scan_machine()
                lines.append(f"[bold cyan]Machine scan found {len(traces)} trace(s):[/bold cyan]")
                lines.extend(f"  [red]TRACE[/red] {t}" for t in traces)
                if not traces:
                    lines.append("  [bold green]Clean! Zero machine traces found.[/bold green]")
                toast = f"Machine scan: {len(traces)} trace(s)"
            elif action == "sweep-repo":
                res = sweep_repo(self.target_dir, migrate=opts["migrate"], dry_run=opts["dry_run"])
                mode = "DRY-RUN" if opts["dry_run"] else "APPLIED"
                lines.append(f"[bold cyan]Sweep ({mode}): migrated={len(res.migrated)}, removed={len(res.removed)}[/bold cyan]")
                if res.backup_archive:
                    lines.append(f"Backup: {res.backup_archive}")
                lines.extend(f"  [green]MIGRATE[/green] {m}" for m in res.migrated)
                lines.extend(f"  [red]REMOVE [/red] {r}" for r in res.removed)
                lines.extend(f"  [yellow]WARN[/yellow] {w}" for w in res.warnings)
                toast = f"Repo sweep ({mode}) finished"
            elif action == "sweep-machine":
                res = sweep_machine(dry_run=opts["dry_run"])
                mode = "DRY-RUN" if opts["dry_run"] else "APPLIED"
                lines.append(f"[bold cyan]Machine cleanup ({mode}): backup={res.backup_archive}[/bold cyan]")
                lines.extend(f"  [red]REMOVE[/red] {r}" for r in res.removed)
                lines.extend(f"  [yellow]WARN[/yellow] {w}" for w in res.warnings)
                toast = f"Machine cleanup ({mode}) finished"
            elif action == "history":
                res = rewrite_git_history(
                    self.target_dir,
                    dry_run=not opts["confirmed"],
                    strip_paths=opts["strip_paths"],
                    strip_trailers=opts["strip_trailers"],
                    rewrite_authors=opts["rewrite_authors"],
                    prune_claude_branches=opts["prune_claude_branches"],
                    include_mcp_workflows=opts["include_mcp_workflows"],
                )
                if res.error:
                    lines.append(f"[bold red]ERROR:[/bold red] {res.error}")
                    toast, severity = "History rewrite error", "error"
                elif res.dry_run:
                    lines.append(f"[yellow]DRY-RUN:[/yellow] {res.hits_before} history finding(s). Check confirmation box to execute.")
                    if res.pruned_branches:
                        lines.append(f"  Would prune local branches: {', '.join(res.pruned_branches)}")
                    toast = f"History dry-run: {res.hits_before} hit(s)"
                else:
                    lines.append(
                        f"[bold green]History rewrite complete:[/bold green] {res.hits_before} -> {res.hits_after} hit(s)\n"
                        f"  Mirror backup: {res.backup_mirror}"
                    )
                    if res.pruned_branches:
                        lines.append(f"  Pruned local branches: {', '.join(res.pruned_branches)}")
                    remaining = scan_repo(self.target_dir, include_history=False)
                    if res.hits_after or not remaining.is_clean:
                        lines.append(
                            f"[yellow]Review required:[/yellow] {remaining.total_findings} working-tree findings, "
                            f"{len(remaining.errors)} scan errors, {res.hits_after} historical findings."
                        )
                    elif res.force_push_hint:
                        lines.append(f"Push after review:\n{res.force_push_hint}")
                    toast = "History rewrite complete"
            elif action == "guards":
                mode = "DRY-RUN" if opts["dry_run"] else "APPLIED"
                res = install_guards(
                    self.target_dir,
                    stack_ids=opts["stacks"],
                    all_stacks=opts["all_stacks"],
                    dry_run=opts["dry_run"],
                    activate_githooks=opts["hooks"],
                )
                lines.append(f"[bold green]Guards ({mode}): {len(res.files_written)} file(s) for stacks: {res.stacks_selected}[/bold green]")
                lines.extend(
                    f"  [green]{'WOULD WRITE' if opts['dry_run'] else 'WROTE'}[/green] {f}"
                    for f in res.files_written
                )
                lines.extend(f"  [yellow]CONFLICT[/yellow] {c}" for c in res.skipped_conflicts)
                if res.integration_required:
                    lines.append(f"Manual native linter integration required: {', '.join(res.integration_required)}")
                if res.ci_scripts_generated:
                    lines.append(f"CI scripts generated (not verified active): {', '.join(res.ci_scripts_generated)}")
                toast = f"Guards ({mode}): {len(res.files_written)} file(s)"
            elif action == "pr":
                res = open_statement_pr(
                    self.target_dir,
                    preset="declaude",
                    with_sweep=opts["with_sweep"],
                    with_guards=opts["with_guards"],
                    with_docs=opts["with_docs"],
                    mitnc_note=opts["mitnc_note"],
                    mention_org=opts["mention_org"],
                    post_comment=opts["post_comment"],
                    dry_run=opts["dry_run"],
                )
                if res.error:
                    lines.append(f"[bold red]ERROR:[/bold red] {res.error}")
                    toast, severity = "PR pre-flight blocked", "error"
                elif res.dry_run:
                    lines.append(f"[yellow]PR DRY-RUN:[/yellow] {res.branch} -> {res.base_branch} ({len(res.files_updated)} change(s))")
                    lines.append(res.pr_body)
                    toast = "PR preview ready"
                else:
                    lines.append(f"[bold green]PR CREATED:[/bold green] {res.pr_url}")
                    toast = "PR created"
        except Exception as exc:
            lines.append(f"[bold red]ERROR:[/bold red] {exc}")
            toast, severity = f"Error: {exc}", "error"

        self.call_from_thread(self._emit_lines, lines, toast, severity)


def run_tui(target_dir: Path) -> None:
    KillClaudeApp(target_dir).run()
