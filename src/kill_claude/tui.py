"""Interactive Textual TUI workbench for kill-claude.

Design principles:
- One visible target, one explicit next action, no persistent armed state.
- Checkboxes choose *what* to change, never authorize execution.
- Every write runs Preview -> ModalScreen confirmation (typed confirmation for
  destructive Git history rewrites and local machine cleanup) with an immutable
  target snapshot and frozen inputs.
- Findings-first DataTable with responsive Inspector pane, collapsible log drawer,
  universal Command Palette (Ctrl+P), and cooperatively cancellable workers.
"""

from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.markup import escape
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import Hit, Hits, Provider
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    ContentSwitcher,
    DataTable,
    Footer,
    Input,
    OptionList,
    RichLog,
    SelectionList,
    Static,
)
from textual.widgets.option_list import Option

from kill_claude.guards.registry import (
    TOP_20_STACKS,
    GuardInstallResult,
    detect_stacks,
    install_guards,
)
from kill_claude.history import HistoryRewriteResult, has_git_filter_repo, rewrite_git_history
from kill_claude.patterns import PRUNE_DIRS
from kill_claude.pr import StatementPRResult, open_statement_pr
from kill_claude.scanner import (
    ScanCancelledError,
    ScanReport,
    _run_cancellable,
    scan_machine,
    scan_repo,
)
from kill_claude.sweeper import SweepResult, sweep_machine, sweep_repo


@dataclass(frozen=True)
class FindingRow:
    kind: str
    severity: str  # "blocking" | "history" | "info"
    location: str
    detail: str
    action: str
    notes: str


@dataclass(frozen=True)
class RepoContext:
    path: Path
    is_git_repo: bool
    is_workspace: bool
    branch: str = ""
    dirty_count: int = 0

    @property
    def scope_label(self) -> str:
        if self.is_git_repo:
            return "REPO"
        if self.is_workspace:
            return "WORKSPACE"
        return "FOLDER"


def _shorten_path(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(Path.home().resolve())
        return f"~/{rel}" if str(rel) != "." else "~"
    except ValueError:
        return str(path)


def _has_nested_git_repos(
    root: Path,
    *,
    max_depth: int = 2,
    limit: int = 2,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Fast bounded check to detect multi-repo parent folders like ~/sites."""
    found = 0
    root_depth = len(root.parts)
    for dirpath, dirnames, _ in os.walk(root):
        if cancel_event is not None and cancel_event.is_set():
            raise ScanCancelledError("Context inspection cancelled")
        p = Path(dirpath)
        depth = len(p.parts) - root_depth
        if depth > 0 and (p / ".git").exists():
            found += 1
            dirnames[:] = []
            if found >= limit:
                return True
            continue
        if depth >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in sorted(dirnames) if d not in PRUNE_DIRS and not d.startswith(".")]
    return False


def _inspect_repo_context(
    raw_path: Path,
    *,
    cancel_event: threading.Event | None = None,
) -> RepoContext:
    """Resolve target directory to its Git root (if inside a repo) and gather branch/dirty status."""
    resolved = raw_path.resolve()
    if resolved.is_dir():
        top = _run_cancellable(
            ["git", "-C", str(resolved), "rev-parse", "--show-toplevel"],
            cancel_event=cancel_event,
            text=True,
        )
        if top.returncode == 0 and top.stdout.strip():
            repo_root = Path(top.stdout.strip()).resolve()
            br = _run_cancellable(
                ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
                cancel_event=cancel_event,
                text=True,
            )
            branch = br.stdout.strip() if br.returncode == 0 and br.stdout.strip() else "HEAD"
            st = _run_cancellable(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                cancel_event=cancel_event,
                text=True,
            )
            dirty = len([ln for ln in st.stdout.splitlines() if ln.strip()]) if st.returncode == 0 else 0
            return RepoContext(
                path=repo_root,
                is_git_repo=True,
                is_workspace=False,
                branch=branch,
                dirty_count=dirty,
            )
        is_ws = _has_nested_git_repos(resolved, cancel_event=cancel_event)
        return RepoContext(path=resolved, is_git_repo=False, is_workspace=is_ws)
    return RepoContext(path=resolved, is_git_repo=False, is_workspace=False)


def _discover_git_repos(
    base_dir: Path,
    *,
    max_depth: int = 3,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Discover Git repositories under base_dir cooperatively."""
    base_dir = base_dir.resolve()
    repos: list[Path] = []
    base_depth = len(base_dir.parts)
    for dirpath, dirnames, _ in os.walk(base_dir):
        if cancel_event is not None and cancel_event.is_set():
            raise ScanCancelledError("Repository discovery cancelled")
        p = Path(dirpath)
        depth = len(p.parts) - base_depth
        if (p / ".git").exists():
            repos.append(p)
            dirnames[:] = []
            continue
        if depth >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in sorted(dirnames) if d not in PRUNE_DIRS and not d.startswith(".")]
    return sorted(repos)


def _findings_from_report(report: ScanReport) -> list[FindingRow]:
    rows: list[FindingRow] = []
    for item in report.banned_files:
        rows.append(
            FindingRow(
                kind="FILE",
                severity="blocking",
                location=item,
                detail="Claude config file",
                action="Migrate -> AGENTS.md",
                notes="Sweep merges unique content into AGENTS.md and backs up the original before removing it.",
            )
        )
    for item in report.banned_dirs:
        rows.append(
            FindingRow(
                kind="DIR",
                severity="blocking",
                location=f"{item}/",
                detail="Claude plugin/config dir",
                action="Migrate + Remove",
                notes="Sweep migrates skills/commands to .agents/ and .codex/, archives a backup, and removes the directory.",
            )
        )
    for item in report.mcp_files:
        rows.append(
            FindingRow(
                kind="MCP",
                severity="blocking",
                location=item,
                detail="Claude MCP config",
                action="Convert -> .codex/.agents",
                notes="Sweep converts MCP server definitions into .codex/config.toml and .agents/mcp.json.",
            )
        )
    for item in report.reverse_symlinks:
        rows.append(
            FindingRow(
                kind="SYMLINK",
                severity="blocking",
                location=item,
                detail="Reverse symlink -> Claude",
                action="Materialize AGENTS.md",
                notes="Sweep replaces the symlink with a standalone AGENTS.md copy before removing the Claude target.",
            )
        )
    for m in report.content_matches:
        rows.append(
            FindingRow(
                kind="CODE",
                severity="blocking",
                location=f"{m.path}:{m.line_no}",
                detail=m.rule,
                action="Review & replace",
                notes=(
                    f"Rule '{m.rule}' matched in {m.path} line {m.line_no}. "
                    "Source content is redacted in scanner output to avoid leaking secrets."
                ),
            )
        )
    for h in report.history_hits:
        rows.append(
            FindingRow(
                kind="HISTORY",
                severity="history",
                location=h.commit,
                detail=f"{h.kind}: {h.detail}",
                action="Optional rewrite (View 5)",
                notes=(
                    f"Commit {h.commit} matched '{h.kind}' ({h.detail}). "
                    "Rewriting Git history is optional and lives in View 5 (History)."
                ),
            )
        )
    for m in report.informational_matches:
        rows.append(
            FindingRow(
                kind="INFO",
                severity="info",
                location=f"{m.path}:{m.line_no}",
                detail=f"{m.rule} (docs)",
                action="Informational",
                notes="Prose mention in documentation (README/CHANGELOG/etc.). Does not block clean status.",
            )
        )
    return rows


class ConfirmModal(ModalScreen[bool]):
    """Tiered confirmation dialog (standard or typed-phrase destructive gate).

    Default focus is always on Cancel. Esc always dismisses with False.
    Sized so summary scrolls while phrase input and buttons always fit at 80x24.
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    CSS = """
    ConfirmModal {
        align: center middle;
        background: $background 72%;
    }
    #confirm-card {
        width: 70;
        max-width: 94%;
        height: 20;
        max-height: 92%;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    #confirm-card.standard {
        height: 16;
    }
    #confirm-card.destructive {
        border: round $error;
        height: 21;
    }
    #confirm-title {
        height: auto;
        text-style: bold;
    }
    #confirm-target {
        height: auto;
        color: $text-muted;
        margin-bottom: 1;
    }
    #confirm-summary {
        height: 1fr;
        min-height: 3;
        background: $panel;
        border: solid $panel-lighten-1;
        padding: 0 1;
    }
    #confirm-phrase-prompt {
        height: auto;
        color: $error;
        text-style: bold;
        margin-top: 1;
    }
    #confirm-phrase-input {
        height: 3;
        margin-top: 0;
    }
    #confirm-actions {
        height: 3;
        align-horizontal: right;
        margin-top: 1;
    }
    #confirm-actions Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        *,
        title: str,
        target_line: str,
        summary_lines: list[str],
        confirm_label: str,
        destructive: bool = False,
        confirm_phrase: str | None = None,
    ) -> None:
        super().__init__()
        self._title = title
        self._target_line = target_line
        self._summary_lines = summary_lines
        self._confirm_label = confirm_label
        self._destructive = destructive
        self._confirm_phrase = confirm_phrase

    def compose(self) -> ComposeResult:
        card_class = "destructive" if self._destructive else "standard"
        with Vertical(id="confirm-card", classes=card_class):
            title_style = "bold red" if self._destructive else "bold cyan"
            yield Static(f"[{title_style}]{escape(self._title)}[/{title_style}]", id="confirm-title")
            yield Static(escape(self._target_line), id="confirm-target")
            with VerticalScroll(id="confirm-summary"):
                yield Static("\n".join(self._summary_lines) if self._summary_lines else "No changes queued.")
            if self._confirm_phrase:
                yield Static(
                    f"Type {escape(self._confirm_phrase)} to continue:",
                    id="confirm-phrase-prompt",
                )
                yield Input(placeholder=self._confirm_phrase, id="confirm-phrase-input")
            with Horizontal(id="confirm-actions"):
                yield Button("Cancel", id="btn-modal-cancel", variant="default")
                yield Button(
                    self._confirm_label,
                    id="btn-modal-confirm",
                    variant="error" if self._destructive else "primary",
                    disabled=bool(self._confirm_phrase),
                )

    def on_mount(self) -> None:
        # Always default focus to Cancel so accidental Enter never executes a write.
        self.query_one("#btn-modal-cancel", Button).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "confirm-phrase-input" and self._confirm_phrase:
            matched = event.value.strip() == self._confirm_phrase
            self.query_one("#btn-modal-confirm", Button).disabled = not matched

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "confirm-phrase-input" and self._confirm_phrase:
            if event.value.strip() == self._confirm_phrase:
                self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-modal-confirm":
            if self._confirm_phrase:
                typed = self.query_one("#confirm-phrase-input", Input).value.strip()
                if typed != self._confirm_phrase:
                    return
            self.dismiss(True)
        else:
            self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)


class TargetPickerModal(ModalScreen[Path | None]):
    """Searchable Git repository & directory switcher (inspired by Television / Yazi)."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    CSS = """
    TargetPickerModal {
        align: center middle;
        background: $background 72%;
    }
    #picker-card {
        width: 76;
        max-width: 94%;
        height: 20;
        max-height: 90%;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    #picker-title {
        height: auto;
        text-style: bold;
    }
    #picker-status {
        height: auto;
        color: $text-muted;
        margin-bottom: 1;
    }
    #picker-input {
        margin-bottom: 1;
    }
    #picker-list {
        height: 1fr;
        border: solid $panel-lighten-1;
        margin-bottom: 1;
    }
    #picker-actions {
        height: 3;
        align-horizontal: right;
    }
    #picker-actions Button {
        margin-left: 1;
    }
    """

    def __init__(self, search_root: Path, current_target: Path) -> None:
        super().__init__()
        self._search_root = search_root.resolve()
        self._current_target = current_target.resolve()
        self._all_repos: list[Path] = []
        self._filtered_repos: list[Path] = []
        self._cancel_event = threading.Event()

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-card"):
            yield Static("[bold cyan]Switch Target Repository[/bold cyan]", id="picker-title")
            yield Static(
                f"Discovering repositories under {escape(_shorten_path(self._search_root))}...",
                id="picker-status",
            )
            yield Input(
                placeholder="Filter repos or enter a directory path (Enter to select)...",
                id="picker-input",
            )
            yield OptionList(id="picker-list")
            with Horizontal(id="picker-actions"):
                yield Button("Cancel", id="btn-picker-cancel")
                yield Button("Select", id="btn-picker-select", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#picker-input", Input).focus()
        app = self.app
        if isinstance(app, KillClaudeApp):
            app._register_cancel_event(self._cancel_event)
        self._discover_worker()

    def on_unmount(self) -> None:
        self._cancel_event.set()
        app = self.app
        if isinstance(app, KillClaudeApp):
            app._release_cancel_event(self._cancel_event)

    @work(thread=True, exclusive=True, group="picker")
    def _discover_worker(self) -> None:
        try:
            repos = _discover_git_repos(self._search_root, cancel_event=self._cancel_event)
            if not self._cancel_event.is_set():
                self.app.call_from_thread(self._populate_repos, repos)
        except ScanCancelledError:
            return
        except Exception as exc:
            if not self._cancel_event.is_set():
                self.app.call_from_thread(self._set_status, f"Discovery error: {exc}")

    def _set_status(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#picker-status", Static).update(text)

    def _populate_repos(self, repos: list[Path]) -> None:
        if not self.is_mounted:
            return
        self._all_repos = repos
        self._set_status(f"{len(repos)} repository(ies) found under {_shorten_path(self._search_root)}")
        self._refresh_list(self.query_one("#picker-input", Input).value)

    def _refresh_list(self, query: str) -> None:
        q = query.strip().lower()
        matches = [r for r in self._all_repos if not q or q in str(r).lower()]
        self._filtered_repos = matches
        olist = self.query_one("#picker-list", OptionList)
        olist.clear_options()
        for repo in matches[:200]:
            marker = "● " if repo == self._current_target else "  "
            olist.add_option(Option(f"{marker}{_shorten_path(repo)}", id=str(repo)))
        if matches:
            olist.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "picker-input":
            self._refresh_list(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "picker-input":
            self._select_current()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_id:
            self._cancel_event.set()
            self.dismiss(Path(event.option_id))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-picker-select":
            self._select_current()
        else:
            self.action_cancel()

    def _select_current(self) -> None:
        raw = self.query_one("#picker-input", Input).value.strip()
        if raw:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = self._search_root / candidate
            if candidate.is_dir():
                self._cancel_event.set()
                self.dismiss(candidate.resolve())
                return
        olist = self.query_one("#picker-list", OptionList)
        if self._filtered_repos and olist.highlighted is not None and 0 <= olist.highlighted < len(self._filtered_repos):
            self._cancel_event.set()
            self.dismiss(self._filtered_repos[olist.highlighted])
            return
        if self._filtered_repos:
            self._cancel_event.set()
            self.dismiss(self._filtered_repos[0])
            return
        self._set_status("No matching repository or valid directory path.")

    def action_cancel(self) -> None:
        self._cancel_event.set()
        self.dismiss(None)


class HelpModal(ModalScreen[None]):
    """Discoverable keyboard shortcuts and safety tiers modal."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("question_mark", "close", "Close", show=False),
    ]

    CSS = """
    HelpModal {
        align: center middle;
        background: $background 72%;
    }
    #help-card {
        width: 72;
        max-width: 92%;
        height: 20;
        max-height: 90%;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    #help-body {
        height: 1fr;
        margin: 1 0;
    }
    #help-actions {
        height: 3;
        align-horizontal: right;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="help-card"):
            yield Static("[bold cyan]kill-claude — Keyboard & Safety Guide[/bold cyan]")
            with VerticalScroll(id="help-body"):
                yield Static(
                    "[bold]Navigation[/bold]\n"
                    "  1-6         Switch views (Scan, Sweep, Guards, PR, History, Machine)\n"
                    "  p           Open Target Repository Picker\n"
                    "  /           Filter findings in Scan view\n"
                    "  r           Rescan current target\n"
                    "  l           Toggle Activity Log drawer\n"
                    "  Ctrl+P      Open universal Command Palette\n"
                    "  ?           Show / hide this guide\n"
                    "  Esc         Cancel active read-only scan / dismiss modal / clear filter\n"
                    "  q / ^C / ^Q Quit cleanly (protected while a write is running)\n\n"
                    "[bold]Safety Model[/bold]\n"
                    "  • Checkboxes select [italic]what[/italic] to include — never arm writes.\n"
                    "  • Sweep, Guards, and PR preview fresh state first, then confirm via modal.\n"
                    "  • Git History rewrite requires typing [bold]REWRITE <repo>[/bold].\n"
                    "  • Local Machine (~) cleanup requires typing [bold]DELETE MACHINE[/bold].\n"
                    "  • History rewrite creates a mirror backup and never auto-force-pushes."
                )
            with Horizontal(id="help-actions"):
                yield Button("Close (Esc)", id="btn-help-close", variant="primary")

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class KillClaudeCommands(Provider):
    """Universal Command Palette provider (Ctrl+P) for all workbench actions."""

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        app = self.app
        assert isinstance(app, KillClaudeApp)
        commands = [
            ("Switch Target Repository", "Open searchable repo picker (p)", app.action_switch_target),
            ("Rescan Repository", "Scan target repo and git history (r)", app.action_rescan),
            ("View 1: Scan Findings", "Inspect blocking, history, and info findings", lambda: app.action_goto_view("scan")),
            ("View 2: Sweep & Migrate", "Migrate CLAUDE.md / .claude / .mcp.json", lambda: app.action_goto_view("sweep")),
            ("View 3: Top-20 Ban Guards", "Install CI workflows, hooks, and stack bans", lambda: app.action_goto_view("guards")),
            ("View 4: Open Statement PR", "Preview or publish a #DeClaude PR", lambda: app.action_goto_view("pr")),
            ("View 5: Rewrite Git History", "Optional git-filter-repo purge with mirror backup", lambda: app.action_goto_view("history")),
            ("View 6: Local Machine (~)", "Scan or clean ~/.claude* and Claude Desktop", lambda: app.action_goto_view("machine")),
            ("Preview Repo Sweep", "Run read-only sweep preview", app.trigger_sweep_preview),
            ("Scan Local Machine (~)", "Inspect ~/.claude*, Desktop, and Keychain metadata", app.trigger_machine_scan),
            ("Toggle Activity Log", "Show or hide diagnostics drawer (l)", app.action_toggle_log),
            ("Clear Activity Log", "Clear log drawer output", app.action_clear_log),
            ("Keyboard & Safety Guide", "Show shortcuts and confirmation rules (?)", app.action_show_help),
        ]
        for label, help_text, callback in commands:
            score = matcher.match(f"{label} {help_text}")
            if score > 0:
                yield Hit(score, matcher.highlight(label), callback, help=help_text)


class KillClaudeApp(App[None]):
    """Calm, keyboard-first remediation workbench for removing and banning Claude/Anthropic."""

    TITLE = "kill-claude"
    SUB_TITLE = "Migrate to AGENTS.md • Top-20 Guards • Safe History Rewrite"
    COMMANDS = App.COMMANDS | {KillClaudeCommands}

    BINDINGS = [
        Binding("1", "goto_view('scan')", "1 Scan", show=False),
        Binding("2", "goto_view('sweep')", "2 Sweep", show=False),
        Binding("3", "goto_view('guards')", "3 Guards", show=False),
        Binding("4", "goto_view('pr')", "4 PR", show=False),
        Binding("5", "goto_view('history')", "5 History", show=False),
        Binding("6", "goto_view('machine')", "6 Machine", show=False),
        Binding("p", "switch_target", "Target"),
        Binding("r", "rescan", "Rescan"),
        Binding("slash", "focus_filter", "Filter"),
        Binding("l", "toggle_log", "Log"),
        Binding("question_mark", "show_help", "Help"),
        Binding("escape", "handle_escape", "Cancel", show=False),
        Binding("q", "request_quit", "Quit"),
        Binding("ctrl+c", "interrupt_quit", "Quit", show=False, priority=True),
        Binding("ctrl+q", "interrupt_quit", "Quit", show=False, priority=True),
    ]

    CSS = """
    Screen {
        layout: vertical;
        background: $background;
    }

    #context-bar {
        height: 1;
        background: $surface;
        padding: 0 1;
        align-vertical: middle;
    }
    #brand-label {
        width: auto;
        text-style: bold;
        color: $accent;
        margin-right: 1;
    }
    #scope-pill {
        width: auto;
        padding: 0 1;
        background: $primary 30%;
        color: $text;
        text-style: bold;
        margin-right: 1;
    }
    #scope-pill.workspace {
        background: $warning 35%;
    }
    #scope-pill.machine {
        background: $error 40%;
    }
    #target-label {
        width: 1fr;
        color: $text;
        margin-right: 1;
    }
    #git-meta {
        width: auto;
        color: $text-muted;
        margin-right: 1;
    }
    #btn-switch-target {
        min-width: 12;
        height: 1;
        border: none;
        padding: 0 1;
        background: $panel-lighten-1;
        color: $text;
    }

    #nav-bar {
        height: 1;
        background: $panel;
        border-bottom: none;
        padding: 0 1;
    }
    .nav-btn {
        height: 1;
        min-width: 9;
        border: none;
        background: transparent;
        color: $text-muted;
        padding: 0 1;
        margin-right: 1;
    }
    .nav-btn:hover {
        background: $surface;
        color: $text;
    }
    .nav-btn.active {
        background: $primary;
        color: $text;
        text-style: bold;
    }

    #workspace {
        height: 1fr;
        layout: horizontal;
    }
    #main-pane {
        width: 2fr;
        height: 1fr;
        padding: 0 1;
    }
    #views {
        height: 1fr;
    }
    .view-root {
        height: 1fr;
        padding: 1 1 0 1;
    }

    #inspector-pane {
        width: 1fr;
        min-width: 34;
        height: 1fr;
        border-left: solid $panel-lighten-1;
        background: $surface 60%;
        padding: 1 2;
    }
    #inspector-pane.hidden {
        display: none;
    }
    #inspector-title {
        text-style: bold;
        color: $accent;
        margin-bottom: 1;
    }
    #inspector-scroll {
        height: 1fr;
    }

    #scan-summary {
        height: auto;
        color: $text;
        margin-bottom: 1;
    }
    #scan-filter-row {
        height: auto;
        margin-bottom: 1;
    }
    #scan-filter {
        width: 1fr;
    }

    DataTable {
        height: 1fr;
        border: solid $panel-lighten-1;
        background: $surface 40%;
    }

    Checkbox {
        border: none;
        background: transparent;
        padding: 0;
        margin: 0;
        height: auto;
    }
    Checkbox:focus {
        background: $panel-lighten-1;
    }

    .opts-card {
        height: auto;
        background: $surface;
        border: solid $panel-lighten-1;
        padding: 0 1;
        margin-bottom: 1;
    }
    .opts-scroll {
        height: 1fr;
        background: $surface;
        border: solid $panel-lighten-1;
        padding: 1 2;
        margin-bottom: 1;
    }
    .callout {
        height: auto;
        background: $panel;
        border-left: thick $accent;
        padding: 0 1;
        margin-bottom: 1;
    }
    .callout-danger {
        height: auto;
        background: $error 12%;
        border-left: thick $error;
        padding: 0 1;
        margin-bottom: 1;
    }

    #stack-list {
        height: 1fr;
        min-height: 5;
        border: solid $panel-lighten-1;
        margin-bottom: 1;
    }
    #guards-detected {
        height: auto;
        margin-bottom: 1;
        color: $text-muted;
    }

    .action-bar {
        height: auto;
        padding: 1 0 0 0;
        align-vertical: middle;
    }
    .action-bar Button {
        margin-right: 1;
    }

    #log-drawer {
        height: 9;
        display: none;
        border-top: solid $accent;
        background: $surface;
    }
    #log-drawer.open {
        display: block;
    }
    #log {
        height: 1fr;
        padding: 0 1;
    }

    #status-bar {
        height: 1;
        background: $panel;
        color: $text-muted;
        padding: 0 1;
    }
    #status-left {
        width: 1fr;
    }
    #status-right {
        width: auto;
        color: $text-muted;
    }
    """

    busy: reactive[bool] = reactive(False)
    mutating: reactive[bool] = reactive(False)
    active_view: reactive[str] = reactive("scan")
    log_open: reactive[bool] = reactive(False)

    def __init__(self, target_dir: Path) -> None:
        super().__init__()
        self._launch_dir = target_dir.resolve()
        self.repo_ctx = RepoContext(path=self._launch_dir, is_git_repo=False, is_workspace=False)
        self.target_dir = self._launch_dir
        self.detected_stacks: list[str] = []
        self._stacks_loaded = False
        self._all_findings: list[FindingRow] = []
        self._visible_findings: list[FindingRow] = []
        self._machine_traces: list[str] = []
        self._last_report: ScanReport | None = None
        self._last_backup: str | None = None
        self._sweep_preview: SweepResult | None = None
        self._guards_preview: GuardInstallResult | None = None
        self._pr_preview: StatementPRResult | None = None
        self._history_preview: HistoryRewriteResult | None = None
        self._machine_preview: SweepResult | None = None
        self._ro_cancel_events: set[threading.Event] = set()
        self._ro_lock = threading.Lock()
        self._op_seq = 0
        self._active_op_id: int | None = None
        self._active_op_cancellable = False
        self._context_gen = 0
        self._stacks_gen = 0

    def compose(self) -> ComposeResult:
        with Horizontal(id="context-bar"):
            yield Static("kill-claude", id="brand-label")
            yield Static("REPO", id="scope-pill")
            yield Static(escape(_shorten_path(self.target_dir)), id="target-label")
            yield Static("", id="git-meta")
            yield Button(r"\[p] Target", id="btn-switch-target")

        with Horizontal(id="nav-bar"):
            yield Button("1 Scan", id="nav-scan", classes="nav-btn active")
            yield Button("2 Sweep", id="nav-sweep", classes="nav-btn")
            yield Button("3 Guards", id="nav-guards", classes="nav-btn")
            yield Button("4 PR", id="nav-pr", classes="nav-btn")
            yield Button("5 History", id="nav-history", classes="nav-btn")
            yield Button("6 Machine (~)", id="nav-machine", classes="nav-btn")

        with Horizontal(id="workspace"):
            with Vertical(id="main-pane"):
                with ContentSwitcher(id="views", initial="view-scan"):
                    # 1. Scan — findings-first
                    with Vertical(id="view-scan", classes="view-root"):
                        yield Static("Preparing scan...", id="scan-summary")
                        with Horizontal(id="scan-filter-row"):
                            yield Input(
                                placeholder="/ Filter findings by path, kind, or rule...",
                                id="scan-filter",
                            )
                        yield DataTable(id="findings-table", cursor_type="row", zebra_stripes=True)
                        with Horizontal(classes="action-bar"):
                            yield Button("Rescan (r)", id="btn-rescan", variant="default")
                            yield Button("Preview Sweep ->", id="btn-next-step", variant="primary")

                    # 2. Sweep & Migrate (Repo scope)
                    with Vertical(id="view-sweep", classes="view-root"):
                        yield Static(
                            "Migrates CLAUDE.md, .claude/, and .mcp.json into AGENTS.md / .agents / .codex "
                            "with a backup archive. Always previews before asking to apply.",
                            classes="callout",
                        )
                        with Vertical(classes="opts-card"):
                            yield Checkbox(
                                "Migrate CLAUDE.md, skills & .mcp.json -> AGENTS.md/.agents/.codex",
                                value=True,
                                id="chk-sweep-migrate",
                            )
                            yield Checkbox(
                                "Force-delete .claude/ & .mcp.json even with unmigrated files",
                                value=False,
                                id="chk-sweep-force",
                            )
                        yield DataTable(id="sweep-preview-table", cursor_type="row", zebra_stripes=True)
                        with Horizontal(classes="action-bar"):
                            yield Button("Preview Sweep", id="btn-sweep-preview", variant="default")
                            yield Button("Apply Sweep...", id="btn-sweep-apply", variant="primary")

                    # 3. Top-20 Ban Guards
                    with Vertical(id="view-guards", classes="view-root"):
                        yield Static("Auto-detected stacks: pending...", id="guards-detected")
                        selections = [(f"{s.name}  —  {s.tool}", s.id, False) for s in TOP_20_STACKS]
                        yield SelectionList[str](*selections, id="stack-list")
                        with Vertical(classes="opts-card"):
                            yield Checkbox(
                                "Activate git core.hooksPath = .githooks",
                                value=True,
                                id="chk-guards-hooks",
                            )
                            yield Checkbox(
                                "Overwrite existing non-kill-claude hook/CI configs",
                                value=False,
                                id="chk-guards-overwrite",
                            )
                        with Horizontal(classes="action-bar"):
                            yield Button("Preview Selected", id="btn-guards-preview", variant="default")
                            yield Button("Install Selected...", id="btn-guards-apply", variant="primary")
                            yield Button("Install All 20...", id="btn-guards-all", variant="warning")

                    # 4. Statement PR (Optional publication)
                    with Vertical(id="view-pr", classes="view-root"):
                        yield Static(
                            "[bold]Optional Publication:[/bold] Creates a dated #DeClaude branch, updates "
                            "README.md & CHANGELOG.md, and opens a GitHub PR via [bold]gh[/bold].",
                            classes="callout",
                        )
                        with VerticalScroll(classes="opts-scroll"):
                            yield Checkbox(
                                "Sweep & migrate Claude configs -> AGENTS.md / .agents / .codex",
                                value=True,
                                id="chk-pr-sweep",
                            )
                            yield Checkbox(
                                "Also install CI workflows & Top-20 stack ban guards",
                                value=False,
                                id="chk-pr-guards",
                            )
                            yield Checkbox(
                                "Update README.md & CHANGELOG.md with dated #DeClaude note",
                                value=True,
                                id="chk-pr-docs",
                            )
                            yield Checkbox(
                                "Include informational link to the-shop/mitnc (no LICENSE edit)",
                                value=False,
                                id="chk-pr-mitnc",
                            )
                            yield Checkbox(
                                "Tag @anthropics in PR body/comment (never unrelated @claude)",
                                value=False,
                                id="chk-pr-mention",
                            )
                            yield Checkbox(
                                "Post a separate statement comment on the PR",
                                value=False,
                                id="chk-pr-comment",
                            )
                        with Horizontal(classes="action-bar"):
                            yield Button("Preview PR", id="btn-pr-preview", variant="default")
                            yield Button("Push & Open PR...", id="btn-pr-apply", variant="primary")

                    # 5. Rewrite Git History (Optional advanced — typed confirmation)
                    with Vertical(id="view-history", classes="view-root"):
                        yield Static(
                            "[bold red]Optional Advanced Rewrite:[/bold red] Uses [bold]git-filter-repo[/bold] to "
                            "rewrite commit SHAs. Creates a full [bold]git clone --mirror[/bold] backup first, "
                            "requires a clean tree, and [bold]never auto-force-pushes[/bold].",
                            classes="callout-danger",
                        )
                        with VerticalScroll(classes="opts-scroll"):
                            yield Checkbox(
                                "Purge CLAUDE.md, .claude/, .claude-plugin/ from all commits",
                                value=True,
                                id="chk-hist-paths",
                            )
                            yield Checkbox(
                                "Strip Co-Authored-By: Claude & Generated-with trailers",
                                value=True,
                                id="chk-hist-trailers",
                            )
                            yield Checkbox(
                                r"Rewrite claude\[bot] / @anthropic.com authors via --mailmap",
                                value=False,
                                id="chk-hist-authors",
                            )
                            yield Checkbox(
                                "Prune local claude/* branches & print leased remote hints",
                                value=False,
                                id="chk-hist-branches",
                            )
                            yield Checkbox(
                                "Also purge .mcp.json & .github/workflows/claude*.yml",
                                value=False,
                                id="chk-hist-mcp-wf",
                            )
                        with Horizontal(classes="action-bar"):
                            yield Button("Preview History", id="btn-hist-preview", variant="default")
                            yield Button("Rewrite History...", id="btn-hist-apply", variant="error")

                    # 6. Local Machine (~) — completely separated scope
                    with Vertical(id="view-machine", classes="view-root"):
                        yield Static(
                            f"[bold red]Local Machine Scope:[/bold red] Operates on [bold]{escape(str(Path.home()))}[/bold] "
                            "(~/.claude*, Claude Desktop). Backed up to ~/.kill-claude-backups/ first.",
                            classes="callout-danger",
                        )
                        yield DataTable(id="machine-table", cursor_type="row", zebra_stripes=True)
                        with Vertical(classes="opts-card"):
                            yield Checkbox(
                                "Also remove /Applications/Claude.app (not archived)",
                                value=False,
                                id="chk-machine-apps",
                            )
                        with Horizontal(classes="action-bar"):
                            yield Button("Scan Machine (~)", id="btn-machine-scan", variant="default")
                            yield Button("Preview Cleanup", id="btn-machine-preview", variant="default")
                            yield Button("Clean Machine...", id="btn-machine-apply", variant="error")

            with Vertical(id="inspector-pane"):
                yield Static("Inspector", id="inspector-title")
                with VerticalScroll(id="inspector-scroll"):
                    yield Static(
                        "Select any finding or run a preview to inspect details and recovery instructions.",
                        id="inspector-body",
                    )

        with Vertical(id="log-drawer"):
            log = RichLog(id="log", highlight=True, markup=True, wrap=True)
            log.border_title = "Activity Log"
            yield log

        with Horizontal(id="status-bar"):
            yield Static("Ready", id="status-left")
            yield Static(r"\[l] Log  \[?] Help  \[^p] Palette", id="status-right")

        yield Footer()

    # ------------------------------------------------------------------
    # Lifecycle, responsive layout, and cooperative cancellation
    # ------------------------------------------------------------------

    def on_mount(self) -> None:
        self.theme = "tokyo-night"
        self._init_tables()
        self._update_responsive_layout(self.size.width)
        self._start_context_resolution(self._launch_dir)

    def on_resize(self, event: Any) -> None:
        self._update_responsive_layout(event.size.width)

    def on_unmount(self) -> None:
        self.cancel_read_only_work()

    def _init_tables(self) -> None:
        ft = self.query_one("#findings-table", DataTable)
        ft.add_columns("Kind", "Location", "Detail")

        st = self.query_one("#sweep-preview-table", DataTable)
        st.add_columns("Action", "Target")

        mt = self.query_one("#machine-table", DataTable)
        mt.add_columns("Scope", "Path")

    def _update_responsive_layout(self, width: int) -> None:
        inspector = self.query_one("#inspector-pane", Vertical)
        if width < 110:
            inspector.add_class("hidden")
        else:
            inspector.remove_class("hidden")

    def _register_cancel_event(self, ev: threading.Event) -> None:
        with self._ro_lock:
            self._ro_cancel_events.add(ev)

    def _new_ro_cancel_event(self) -> threading.Event:
        ev = threading.Event()
        self._register_cancel_event(ev)
        return ev

    def _release_cancel_event(self, ev: threading.Event) -> None:
        with self._ro_lock:
            self._ro_cancel_events.discard(ev)

    def cancel_read_only_work(self) -> None:
        """Cooperatively abort all in-flight read-only scans, context checks, and git subprocesses."""
        with self._ro_lock:
            for ev in list(self._ro_cancel_events):
                ev.set()
        for group in ("scan", "stacks", "context", "picker"):
            self.workers.cancel_group(self, group)

    def _begin_op(self, *, cancellable: bool, mutating: bool = False) -> int:
        self._op_seq += 1
        op_id = self._op_seq
        self._active_op_id = op_id
        self._active_op_cancellable = cancellable
        self.busy = True
        self.mutating = mutating
        return op_id

    def _is_active_op(self, op_id: int) -> bool:
        return self._active_op_id == op_id

    def _finish_op(self, op_id: int) -> bool:
        if self._active_op_id != op_id:
            return False
        self._active_op_id = None
        self._active_op_cancellable = False
        self.busy = False
        self.mutating = False
        return True

    def watch_busy(self, is_busy: bool) -> None:
        if not self.is_mounted:
            return
        for btn in self.query(".action-bar Button"):
            btn.disabled = is_busy
        for chk in self.query("Checkbox"):
            chk.disabled = is_busy
        for sel in self.query("SelectionList"):
            sel.disabled = is_busy
        self.query_one("#btn-switch-target", Button).disabled = is_busy

    def watch_log_open(self, is_open: bool) -> None:
        if not self.is_mounted:
            return
        drawer = self.query_one("#log-drawer", Vertical)
        if is_open:
            drawer.add_class("open")
        else:
            drawer.remove_class("open")

    def watch_active_view(self, view_id: str) -> None:
        if not self.is_mounted:
            return
        self.query_one("#views", ContentSwitcher).current = f"view-{view_id}"
        for vid in ("scan", "sweep", "guards", "pr", "history", "machine"):
            btn = self.query_one(f"#nav-{vid}", Button)
            if vid == view_id:
                btn.add_class("active")
            else:
                btn.remove_class("active")
        self._refresh_scope_pill()
        if view_id == "guards" and not self._stacks_loaded and not self.repo_ctx.is_workspace:
            self._start_stack_detection(self.target_dir)
        elif view_id == "machine" and not self._machine_traces and not self.busy:
            self.trigger_machine_scan()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        focused = self.focused
        if isinstance(focused, Input) and action in {
            "goto_view",
            "switch_target",
            "rescan",
            "focus_filter",
            "toggle_log",
            "show_help",
            "request_quit",
        }:
            return False
        if self.busy and action in {"switch_target", "rescan"}:
            return False
        return True

    # ------------------------------------------------------------------
    # Context & target management (locked, generation-checked)
    # ------------------------------------------------------------------

    def _start_context_resolution(self, target: Path) -> None:
        self._context_gen += 1
        gen = self._context_gen
        op_id = self._begin_op(cancellable=True, mutating=False)
        cancel_ev = self._new_ro_cancel_event()
        self._set_status(f"Inspecting target {_shorten_path(target)}...")
        self._init_context_worker(target, gen, op_id, cancel_ev)

    @work(thread=True, exclusive=True, group="context")
    def _init_context_worker(
        self,
        target: Path,
        gen: int,
        op_id: int,
        cancel_ev: threading.Event,
    ) -> None:
        try:
            ctx = _inspect_repo_context(target, cancel_event=cancel_ev)
            self.call_from_thread(self._apply_repo_context, ctx, gen, op_id)
        except ScanCancelledError:
            self.call_from_thread(self._finish_op, op_id)
            return
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Target inspection failed: {exc}")
        finally:
            self._release_cancel_event(cancel_ev)

    def _apply_repo_context(self, ctx: RepoContext, gen: int, op_id: int) -> None:
        if gen != self._context_gen or not self._finish_op(op_id):
            return
        self.repo_ctx = ctx
        self.target_dir = ctx.path
        self._invalidate_all_state()
        self._refresh_scope_pill()
        self._log(f"[bold cyan]Target:[/bold cyan] {escape(str(ctx.path))} ({ctx.scope_label})")

        if ctx.is_workspace:
            self.query_one("#scan-summary", Static).update(
                "[yellow]Workspace folder detected.[/yellow] Press [bold]p[/bold] to pick a repository, "
                "or click [bold]Rescan[/bold] for a read-only multi-repo scan."
            )
            self.query_one("#btn-next-step", Button).label = "Pick Repository (p)"
            self._set_status("Workspace mode — select a repository before mutating")
            self._set_inspector(
                "Workspace Mode",
                "You launched kill-claude in a folder containing multiple Git repositories.\n\n"
                "• Press [bold]p[/bold] (or click [bold]Target[/bold]) to search and select a repository.\n"
                "• Read-only scanning works across the workspace, but mutating operations require an explicit repository.\n"
                "• Press [bold]6[/bold] to inspect or clean local machine (~) traces.",
            )
            self.query_one("#guards-detected", Static).update(
                "Auto-detected stacks: [yellow]select a repository first (p)[/yellow]"
            )
        else:
            self.query_one("#btn-next-step", Button).label = "Preview Sweep ->"
            self._start_stack_detection(ctx.path)
            self._start_repo_scan(ctx.path)

    def _invalidate_all_state(self) -> None:
        self._all_findings = []
        self._visible_findings = []
        self._last_report = None
        self._stacks_loaded = False
        self.detected_stacks = []
        self._invalidate_previews()
        self.query_one("#findings-table", DataTable).clear()
        self.query_one("#sweep-preview-table", DataTable).clear()
        self.query_one("#stack-list", SelectionList).deselect_all()
        self.query_one("#guards-detected", Static).update("Auto-detected stacks: pending...")

    def _invalidate_previews(self) -> None:
        self._sweep_preview = None
        self._guards_preview = None
        self._pr_preview = None
        self._history_preview = None
        self._machine_preview = None

    def _refresh_scope_pill(self) -> None:
        pill = self.query_one("#scope-pill", Static)
        pill.remove_class("workspace", "machine")
        if self.active_view == "machine":
            pill.update("MACHINE")
            pill.add_class("machine")
            self.query_one("#target-label", Static).update(escape(_shorten_path(Path.home())))
            self.query_one("#git-meta", Static).update("local user scope")
            return
        pill.update(self.repo_ctx.scope_label)
        if self.repo_ctx.is_workspace:
            pill.add_class("workspace")
        self.query_one("#target-label", Static).update(escape(_shorten_path(self.repo_ctx.path)))
        if self.repo_ctx.is_git_repo:
            if self.repo_ctx.dirty_count:
                meta = f"{self.repo_ctx.branch} · [yellow]dirty ({self.repo_ctx.dirty_count})[/yellow]"
            else:
                meta = f"{self.repo_ctx.branch} · [green]clean[/green]"
            self.query_one("#git-meta", Static).update(meta)
        elif self.repo_ctx.is_workspace:
            self.query_one("#git-meta", Static).update("multi-repo folder")
        else:
            self.query_one("#git-meta", Static).update("non-git folder")

    def _require_repo_for_mutation(self, *, require_git: bool = False) -> bool:
        if self.repo_ctx.is_workspace:
            self.notify("Select a specific repository first (press p).", severity="warning")
            self._set_status("Blocked: select a single repository via [p] before applying changes")
            self.action_switch_target()
            return False
        if require_git and not self.repo_ctx.is_git_repo:
            self.notify("This operation requires a Git repository.", severity="error")
            self._set_status("Blocked: target directory is not a Git repository")
            return False
        return True

    # ------------------------------------------------------------------
    # Logging, status bar, and Inspector helpers
    # ------------------------------------------------------------------

    def _log(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#log", RichLog).write(text)

    def _set_status(self, text: str) -> None:
        if not self.is_mounted:
            return
        suffix = f"  ·  Backup: {escape(_shorten_path(Path(self._last_backup)))}" if self._last_backup else ""
        self.query_one("#status-left", Static).update(f"{text}{suffix}")

    def _set_inspector(self, title: str, body: str) -> None:
        if not self.is_mounted:
            return
        self.query_one("#inspector-title", Static).update(escape(title))
        self.query_one("#inspector-body", Static).update(body)

    # ------------------------------------------------------------------
    # Navigation & global keyboard actions
    # ------------------------------------------------------------------

    def action_goto_view(self, view_id: str) -> None:
        self.active_view = view_id

    def action_toggle_log(self) -> None:
        self.log_open = not self.log_open

    def action_clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()
        self._set_status("Activity log cleared")

    def action_show_help(self) -> None:
        self.push_screen(HelpModal())

    def action_focus_filter(self) -> None:
        if self.active_view != "scan":
            self.active_view = "scan"
        self.query_one("#scan-filter", Input).focus()

    def action_switch_target(self) -> None:
        if self.busy:
            self.notify("Wait for current operation to finish before switching targets.", severity="warning")
            return
        search_root = self._launch_dir if self.repo_ctx.is_workspace else self.target_dir.parent
        if not search_root.is_dir():
            search_root = self.target_dir
        self.push_screen(TargetPickerModal(search_root, self.target_dir), self._on_target_picked)

    def _on_target_picked(self, selected: Path | None) -> None:
        if selected is None or selected.resolve() == self.target_dir or self.busy:
            return
        self.cancel_read_only_work()
        self._start_context_resolution(selected)

    def action_rescan(self) -> None:
        if self.busy:
            return
        if self.active_view == "machine":
            self.trigger_machine_scan()
        else:
            self._start_repo_scan(self.target_dir)

    def action_handle_escape(self) -> None:
        focused = self.focused
        if isinstance(focused, Input) and focused.id == "scan-filter":
            if focused.value:
                focused.value = ""
            self.query_one("#findings-table", DataTable).focus()
            return
        if self.busy and self._active_op_cancellable and not self.mutating:
            self._active_op_id = None
            self._active_op_cancellable = False
            self.cancel_read_only_work()
            self.busy = False
            self._set_status("Read-only scan cancelled")
            self._log("[yellow]Read-only scan cancelled by user.[/yellow]")
            self.notify("Scan cancelled", severity="warning")
            return
        if self.log_open:
            self.log_open = False

    def action_request_quit(self) -> None:
        if self.mutating:
            self.notify("Write operation in progress — wait for it to finish before quitting.", severity="warning")
            self._set_status("Cannot quit while a mutating write is in progress")
            return
        self.cancel_read_only_work()
        self.exit()

    def action_interrupt_quit(self) -> None:
        self.action_request_quit()

    async def action_quit(self) -> None:
        """Override Textual's built-in quit action so Ctrl+Q obeys the mutation guard."""
        self.action_request_quit()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def on_checkbox_changed(self, _event: Checkbox.Changed) -> None:
        self._invalidate_previews()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "scan-filter":
            self._render_findings_table(event.value)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "findings-table":
            idx = event.cursor_row
            if 0 <= idx < len(self._visible_findings):
                row = self._visible_findings[idx]
                self._set_inspector(
                    f"{row.kind} Finding",
                    f"[bold]Location:[/bold]\n{escape(row.location)}\n\n"
                    f"[bold]Detail:[/bold]\n{escape(row.detail)}\n\n"
                    f"[bold]Suggested Action:[/bold]\n{escape(row.action)}\n\n"
                    f"[bold]Notes:[/bold]\n{escape(row.notes)}",
                )
        elif event.data_table.id == "machine-table":
            idx = event.cursor_row
            if 0 <= idx < len(self._machine_traces):
                trace = self._machine_traces[idx]
                review_only = trace.startswith("keychain:") or ".vscode/extensions/" in trace or "/.claude-" in trace
                kind = "Review only (manual removal)" if review_only else "Backed up & removable"
                self._set_inspector(
                    "Machine Trace",
                    f"[bold]Path:[/bold]\n{escape(trace)}\n\n"
                    f"[bold]Handling:[/bold]\n{kind}\n\n"
                    "Machine cleanup archives standard traces to ~/.kill-claude-backups/ before removal.",
                )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("nav-"):
            self.active_view = bid.removeprefix("nav-")
            return
        if bid == "btn-switch-target":
            self.action_switch_target()
        elif bid == "btn-rescan":
            if not self.busy:
                self._start_repo_scan(self.target_dir)
        elif bid == "btn-next-step":
            if self.repo_ctx.is_workspace:
                self.action_switch_target()
            elif self._last_report and not self._last_report.is_clean:
                self.active_view = "sweep"
                self.trigger_sweep_preview()
            else:
                self.active_view = "guards"
        elif bid == "btn-sweep-preview":
            self.trigger_sweep_preview()
        elif bid == "btn-sweep-apply":
            self._prepare_sweep_apply()
        elif bid == "btn-guards-preview":
            self._trigger_guards_preview(all_stacks=False)
        elif bid == "btn-guards-apply":
            self._prepare_guards_apply(all_stacks=False)
        elif bid == "btn-guards-all":
            self._prepare_guards_apply(all_stacks=True)
        elif bid == "btn-pr-preview":
            self._trigger_pr_preview()
        elif bid == "btn-pr-apply":
            self._prepare_pr_apply()
        elif bid == "btn-hist-preview":
            self._trigger_history_preview()
        elif bid == "btn-hist-apply":
            self._prepare_history_apply()
        elif bid == "btn-machine-scan":
            self.trigger_machine_scan()
        elif bid == "btn-machine-preview":
            self._trigger_machine_preview()
        elif bid == "btn-machine-apply":
            self._prepare_machine_apply()

    # ------------------------------------------------------------------
    # View 1: Scan & Stack Detection (cancellable read-only workers)
    # ------------------------------------------------------------------

    def _start_repo_scan(self, target: Path) -> None:
        op_id = self._begin_op(cancellable=True, mutating=False)
        cancel_ev = self._new_ro_cancel_event()
        self._set_status("Scanning repository & git history... (Esc to cancel)")
        self._log(f"[cyan]Scanning {escape(str(target))}...[/cyan]")
        self._scan_repo_worker(target, op_id, cancel_ev)

    @work(thread=True, exclusive=True, group="scan")
    def _scan_repo_worker(self, target: Path, op_id: int, cancel_ev: threading.Event) -> None:
        try:
            report = scan_repo(target, include_history=True, cancel_event=cancel_ev)
            self.call_from_thread(self._on_scan_complete, op_id, report)
        except ScanCancelledError:
            self.call_from_thread(self._finish_op, op_id)
            return
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Scan failed: {exc}")
        finally:
            self._release_cancel_event(cancel_ev)

    def _on_scan_complete(self, op_id: int, report: ScanReport) -> None:
        if not self._finish_op(op_id):
            return
        self._last_report = report
        self._all_findings = _findings_from_report(report)
        filter_val = self.query_one("#scan-filter", Input).value
        self._render_findings_table(filter_val)

        blocking_count = report.total_findings
        nav_btn = self.query_one("#nav-scan", Button)
        nav_btn.label = "1 Scan ✓" if report.is_clean else f"1 Scan ({blocking_count})"

        summary = (
            f"[bold]{blocking_count}[/bold] blocking · "
            f"Files: {len(report.banned_files)} · Dirs: {len(report.banned_dirs)} · "
            f"MCP: {len(report.mcp_files)} · Code: {len(report.content_matches)} · "
            f"History: {len(report.history_hits)} · Info: {len(report.informational_matches)}"
        )
        if report.errors:
            summary += f" · [yellow]Errors: {len(report.errors)}[/yellow]"
        if report.is_clean:
            summary = f"[bold green]Clean![/bold green] Zero blocking traces. ({len(report.informational_matches)} info doc mention(s))"
            self.query_one("#btn-next-step", Button).label = "Configure Guards ->"
            self._set_status("✓ Scan complete · Clean repository")
        else:
            self.query_one("#btn-next-step", Button).label = (
                "Pick Repository (p)" if self.repo_ctx.is_workspace else "Preview Sweep ->"
            )
            self._set_status(f"Scan complete · {blocking_count} finding(s) · No changes made")

        self.query_one("#scan-summary", Static).update(summary)
        self._log(
            f"[green]Scan complete:[/green] blocking={blocking_count}, "
            f"history={len(report.history_hits)}, info={len(report.informational_matches)}, errors={len(report.errors)}"
        )
        for err in report.errors:
            self._log(f"  [yellow]SCAN WARN[/yellow] {escape(err)}")

        if self._visible_findings:
            first = self._visible_findings[0]
            self._set_inspector(
                f"{first.kind} Finding",
                f"[bold]Location:[/bold]\n{escape(first.location)}\n\n"
                f"[bold]Detail:[/bold]\n{escape(first.detail)}\n\n"
                f"[bold]Suggested Action:[/bold]\n{escape(first.action)}\n\n"
                f"[bold]Notes:[/bold]\n{escape(first.notes)}",
            )
        else:
            self._set_inspector(
                "Repository Clean",
                "Zero blocking Claude/Anthropic traces were detected.\n\n"
                "Recommended next step: press [bold]3[/bold] to install Top-20 CI & Git hook guards "
                "so Claude configs and SDKs stay blocked going forward.",
            )

    def _render_findings_table(self, query: str) -> None:
        q = query.strip().lower()
        ft = self.query_one("#findings-table", DataTable)
        ft.clear()
        self._visible_findings = [
            row
            for row in self._all_findings
            if not q or q in row.kind.lower() or q in row.location.lower() or q in row.detail.lower()
        ]
        for row in self._visible_findings:
            ft.add_row(row.kind, row.location, row.detail)

    def _start_stack_detection(self, target: Path) -> None:
        self._stacks_gen += 1
        gen = self._stacks_gen
        cancel_ev = self._new_ro_cancel_event()
        self._detect_stacks_worker(target, gen, cancel_ev)

    @work(thread=True, exclusive=True, group="stacks")
    def _detect_stacks_worker(self, target: Path, gen: int, cancel_ev: threading.Event) -> None:
        try:
            found = detect_stacks(target, cancel_event=cancel_ev)
            self.call_from_thread(self._apply_detected_stacks, gen, found)
        except InterruptedError:
            return
        except Exception as exc:
            self.call_from_thread(
                self._set_guards_detected,
                gen,
                f"Auto-detected stacks: [yellow]detection failed ({escape(str(exc))})[/yellow]",
            )
        finally:
            self._release_cancel_event(cancel_ev)

    def _set_guards_detected(self, gen: int, text: str) -> None:
        if self.is_mounted and gen == self._stacks_gen:
            self.query_one("#guards-detected", Static).update(text)

    def _apply_detected_stacks(self, gen: int, stacks: list[str]) -> None:
        if gen != self._stacks_gen:
            return
        self.detected_stacks = stacks
        self._stacks_loaded = True
        label = ", ".join(stacks) if stacks else "none (universal CI + Git hooks still install)"
        self._set_guards_detected(gen, f"Auto-detected stacks: [bold]{escape(label)}[/bold]")
        sel_list = self.query_one("#stack-list", SelectionList)
        sel_list.deselect_all()
        for sid in stacks:
            sel_list.select(sid)

    # ------------------------------------------------------------------
    # View 2: Sweep & Migrate (Preview -> Standard ConfirmModal -> Apply)
    # ------------------------------------------------------------------

    def _sweep_opts(self) -> dict[str, bool]:
        return {
            "migrate": self.query_one("#chk-sweep-migrate", Checkbox).value,
            "force_delete": self.query_one("#chk-sweep-force", Checkbox).value,
        }

    def trigger_sweep_preview(self) -> None:
        if self.busy or not self._require_repo_for_mutation():
            return
        target = self.target_dir
        branch = self.repo_ctx.branch if self.repo_ctx.is_git_repo else ""
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Generating repository sweep preview...")
        self._sweep_preview_worker(op_id, target, branch, self._sweep_opts(), prompt_after=False)

    def _prepare_sweep_apply(self) -> None:
        if self.busy or not self._require_repo_for_mutation():
            return
        target = self.target_dir
        branch = self.repo_ctx.branch if self.repo_ctx.is_git_repo else ""
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Refreshing sweep preview before confirmation...")
        self._sweep_preview_worker(op_id, target, branch, self._sweep_opts(), prompt_after=True)

    @work(thread=True, exclusive=True, group="op")
    def _sweep_preview_worker(
        self,
        op_id: int,
        target: Path,
        branch: str,
        opts: dict[str, bool],
        *,
        prompt_after: bool,
    ) -> None:
        try:
            res = sweep_repo(
                target,
                migrate=opts["migrate"],
                dry_run=True,
                force_delete=opts["force_delete"],
            )
            self.call_from_thread(self._on_sweep_preview_ready, op_id, target, branch, res, opts, prompt_after)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Sweep preview failed: {exc}")

    def _on_sweep_preview_ready(
        self,
        op_id: int,
        target: Path,
        branch: str,
        res: SweepResult,
        opts: dict[str, bool],
        prompt_after: bool,
    ) -> None:
        if not self._finish_op(op_id):
            return
        self._sweep_preview = res
        table = self.query_one("#sweep-preview-table", DataTable)
        table.clear()
        for item in res.migrated:
            table.add_row("MIGRATE", item)
        for item in res.removed:
            table.add_row("REMOVE", item)
        for item in res.warnings:
            table.add_row("WARN", item)
        self._set_status(
            f"Sweep preview ready · {len(res.migrated)} migrate, {len(res.removed)} remove, {len(res.warnings)} warning(s)"
        )
        self._log(
            f"[cyan]Sweep preview:[/cyan] migrated={len(res.migrated)}, removed={len(res.removed)}, warnings={len(res.warnings)}"
        )
        self._set_inspector(
            "Sweep Preview",
            f"[bold]Target:[/bold] {escape(_shorten_path(target))}\n"
            f"[bold]Migrated:[/bold] {len(res.migrated)}\n"
            f"[bold]Removed:[/bold] {len(res.removed)}\n"
            f"[bold]Warnings:[/bold] {len(res.warnings)}\n"
            f"[bold]Force-delete:[/bold] {'Yes' if opts['force_delete'] else 'No'}\n\n"
            "No files have been modified yet. Click [bold]Apply Sweep...[/bold] to confirm.",
        )
        if not prompt_after:
            return
        if not res.migrated and not res.removed:
            self.notify("Nothing to migrate or remove in this repository.", severity="information")
            return
        summary = [
            f"  [green]{len(res.migrated)}[/green] item(s) migrated to AGENTS.md / .agents / .codex",
            f"  [red]{len(res.removed)}[/red] file(s)/dir(s) removed after backup archive",
            f"  [yellow]{len(res.warnings)}[/yellow] warning(s) requiring manual review",
        ]
        if opts["force_delete"]:
            summary.append("  [bold yellow]Force-delete enabled:[/bold yellow] removes .claude/ & .mcp.json even with unmigrated files.")
        if not opts["migrate"]:
            summary.append("  [bold yellow]Migration disabled:[/bold yellow] deletes Claude configs without writing AGENTS.md/.agents/.codex.")
        summary.append("  A timestamped backup archive is created first.")
        target_line = _shorten_path(target) + (f" · {branch}" if branch else "")
        self.push_screen(
            ConfirmModal(
                title="Apply repository sweep?",
                target_line=target_line,
                summary_lines=summary,
                confirm_label="Apply Sweep",
            ),
            lambda ok: self._on_sweep_confirmed(ok, target, opts),
        )

    def _on_sweep_confirmed(self, confirmed: bool | None, target: Path, opts: dict[str, bool]) -> None:
        if not confirmed:
            self._set_status("Sweep cancelled · No changes made")
            return
        op_id = self._begin_op(cancellable=False, mutating=True)
        self._set_status("Applying repository sweep...")
        self._sweep_apply_worker(op_id, target, opts)

    @work(thread=True, exclusive=True, group="op")
    def _sweep_apply_worker(self, op_id: int, target: Path, opts: dict[str, bool]) -> None:
        try:
            res = sweep_repo(
                target,
                migrate=opts["migrate"],
                dry_run=False,
                force_delete=opts["force_delete"],
            )
            self.call_from_thread(self._on_sweep_applied, op_id, target, res)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Sweep failed: {exc}")

    def _on_sweep_applied(self, op_id: int, target: Path, res: SweepResult) -> None:
        if not self._finish_op(op_id):
            return
        if res.backup_archive:
            self._last_backup = str(res.backup_archive)
        self._log(
            f"[bold green]Sweep applied:[/bold green] migrated={len(res.migrated)}, "
            f"removed={len(res.removed)}, warnings={len(res.warnings)}"
        )
        if res.backup_archive:
            self._log(f"  Backup archive: {escape(str(res.backup_archive))}")
        self.notify(f"Sweep complete ({len(res.migrated)} migrated, {len(res.removed)} removed)", severity="information")
        self._start_context_resolution(target)

    # ------------------------------------------------------------------
    # View 3: Top-20 Ban Guards (Preview -> Standard ConfirmModal -> Apply)
    # ------------------------------------------------------------------

    def _guards_opts(self, *, all_stacks: bool) -> dict[str, Any]:
        sel_list = self.query_one("#stack-list", SelectionList)
        return {
            "stacks": None if all_stacks else list(sel_list.selected),
            "all_stacks": all_stacks,
            "hooks": self.query_one("#chk-guards-hooks", Checkbox).value,
            "overwrite": self.query_one("#chk-guards-overwrite", Checkbox).value,
        }

    def _trigger_guards_preview(self, *, all_stacks: bool) -> None:
        if self.busy or not self._require_repo_for_mutation():
            return
        target = self.target_dir
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Previewing guard files...")
        self._guards_preview_worker(op_id, target, self._guards_opts(all_stacks=all_stacks), prompt_after=False)

    def _prepare_guards_apply(self, *, all_stacks: bool) -> None:
        if self.busy or not self._require_repo_for_mutation():
            return
        target = self.target_dir
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Refreshing guards preview before confirmation...")
        self._guards_preview_worker(op_id, target, self._guards_opts(all_stacks=all_stacks), prompt_after=True)

    @work(thread=True, exclusive=True, group="op")
    def _guards_preview_worker(
        self, op_id: int, target: Path, opts: dict[str, Any], *, prompt_after: bool
    ) -> None:
        try:
            res = install_guards(
                target,
                stack_ids=opts["stacks"],
                all_stacks=opts["all_stacks"],
                dry_run=True,
                activate_githooks=opts["hooks"],
                overwrite=opts["overwrite"],
            )
            self.call_from_thread(self._on_guards_preview_ready, op_id, target, res, opts, prompt_after)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Guard preview failed: {exc}")

    def _on_guards_preview_ready(
        self,
        op_id: int,
        target: Path,
        res: GuardInstallResult,
        opts: dict[str, Any],
        prompt_after: bool,
    ) -> None:
        if not self._finish_op(op_id):
            return
        self._guards_preview = res
        self._set_status(
            f"Guards preview · {len(res.files_written)} file(s), {len(res.skipped_conflicts)} conflict(s)"
        )
        self._log(
            f"[cyan]Guards preview:[/cyan] {len(res.files_written)} file(s) for stacks {res.stacks_selected}"
        )
        for path in res.files_written:
            self._log(f"  [green]WOULD WRITE[/green] {escape(path)}")
        for conflict in res.skipped_conflicts:
            self._log(f"  [yellow]CONFLICT[/yellow] {escape(conflict)}")

        file_list = "\n".join(f"• {escape(f)}" for f in res.files_written[:18])
        if len(res.files_written) > 18:
            file_list += f"\n… and {len(res.files_written) - 18} more"
        self._set_inspector(
            "Guards Preview",
            f"[bold]Stacks:[/bold] {escape(', '.join(res.stacks_selected) or 'universal only')}\n"
            f"[bold]Files to write:[/bold] {len(res.files_written)}\n"
            f"[bold]Skipped conflicts:[/bold] {len(res.skipped_conflicts)}\n"
            f"[bold]Git hooksPath:[/bold] {'.githooks' if res.git_hooks_configured else 'unchanged'}\n"
            f"[bold]Overwrite existing:[/bold] {'Yes' if opts['overwrite'] else 'No'}\n\n"
            f"{file_list}",
        )
        if not prompt_after:
            return
        summary = [
            f"  [green]{len(res.files_written)}[/green] guard/CI/hook file(s) to write",
            f"  [yellow]{len(res.skipped_conflicts)}[/yellow] skipped conflict(s)",
            f"  Stacks: {escape(', '.join(res.stacks_selected) or 'universal CI + hooks only')}",
            f"  Git core.hooksPath: {'.githooks' if res.git_hooks_configured else 'unchanged'}",
        ]
        if opts["overwrite"]:
            summary.append("  [bold yellow]Overwrite enabled:[/bold yellow] replaces existing non-kill-claude hook/CI configs.")
        self.push_screen(
            ConfirmModal(
                title="Install Anthropic/Claude ban guards?",
                target_line=_shorten_path(target),
                summary_lines=summary,
                confirm_label="Install Guards",
            ),
            lambda ok: self._on_guards_confirmed(ok, target, opts),
        )

    def _on_guards_confirmed(self, confirmed: bool | None, target: Path, opts: dict[str, Any]) -> None:
        if not confirmed:
            self._set_status("Guard installation cancelled · No files written")
            return
        op_id = self._begin_op(cancellable=False, mutating=True)
        self._set_status("Installing guard workflows & hooks...")
        self._guards_apply_worker(op_id, target, opts)

    @work(thread=True, exclusive=True, group="op")
    def _guards_apply_worker(self, op_id: int, target: Path, opts: dict[str, Any]) -> None:
        try:
            res = install_guards(
                target,
                stack_ids=opts["stacks"],
                all_stacks=opts["all_stacks"],
                dry_run=False,
                activate_githooks=opts["hooks"],
                overwrite=opts["overwrite"],
            )
            self.call_from_thread(self._on_guards_applied, op_id, res)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Guard install failed: {exc}")

    def _on_guards_applied(self, op_id: int, res: GuardInstallResult) -> None:
        if not self._finish_op(op_id):
            return
        self._log(
            f"[bold green]Guards installed:[/bold green] {len(res.files_written)} file(s), "
            f"{len(res.skipped_conflicts)} conflict(s)"
        )
        self._set_status(f"✓ Guards installed ({len(res.files_written)} file(s))")
        self.notify(f"Installed {len(res.files_written)} guard file(s)", severity="information")

    # ------------------------------------------------------------------
    # View 4: Statement PR (Preview -> Publish ConfirmModal -> Push & PR)
    # ------------------------------------------------------------------

    def _pr_opts(self) -> dict[str, bool]:
        return {
            "with_sweep": self.query_one("#chk-pr-sweep", Checkbox).value,
            "with_guards": self.query_one("#chk-pr-guards", Checkbox).value,
            "with_docs": self.query_one("#chk-pr-docs", Checkbox).value,
            "mitnc_note": self.query_one("#chk-pr-mitnc", Checkbox).value,
            "mention_org": self.query_one("#chk-pr-mention", Checkbox).value,
            "post_comment": self.query_one("#chk-pr-comment", Checkbox).value,
        }

    def _trigger_pr_preview(self) -> None:
        if self.busy or not self._require_repo_for_mutation(require_git=True):
            return
        target = self.target_dir
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Running Statement PR pre-flight preview...")
        self._pr_preview_worker(op_id, target, self._pr_opts(), prompt_after=False)

    def _prepare_pr_apply(self) -> None:
        if self.busy or not self._require_repo_for_mutation(require_git=True):
            return
        target = self.target_dir
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Refreshing PR preview before publish confirmation...")
        self._pr_preview_worker(op_id, target, self._pr_opts(), prompt_after=True)

    @work(thread=True, exclusive=True, group="op")
    def _pr_preview_worker(
        self, op_id: int, target: Path, opts: dict[str, bool], *, prompt_after: bool
    ) -> None:
        try:
            res = open_statement_pr(
                target,
                preset="declaude",
                with_sweep=opts["with_sweep"],
                with_guards=opts["with_guards"],
                with_docs=opts["with_docs"],
                mitnc_note=opts["mitnc_note"],
                mention_org=opts["mention_org"],
                post_comment=opts["post_comment"],
                dry_run=True,
            )
            self.call_from_thread(self._on_pr_preview_ready, op_id, target, res, opts, prompt_after)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"PR preview failed: {exc}")

    def _on_pr_preview_ready(
        self,
        op_id: int,
        target: Path,
        res: StatementPRResult,
        opts: dict[str, bool],
        prompt_after: bool,
    ) -> None:
        if not self._finish_op(op_id):
            return
        self._pr_preview = res
        if res.error:
            self._log(f"[bold red]PR pre-flight blocked:[/bold red] {escape(res.error)}")
            self._set_status(f"PR blocked: {res.error}")
            self._set_inspector("PR Pre-flight Blocked", f"[red]{escape(res.error)}[/red]")
            self.notify(res.error, severity="error")
            return
        self._set_status(f"PR preview ready · {res.branch} -> {res.base_branch} ({len(res.files_updated)} change(s))")
        self._log(
            f"[cyan]PR preview:[/cyan] {escape(res.branch)} -> {escape(res.base_branch)} ({len(res.files_updated)} change(s))"
        )
        self._set_inspector(
            "Statement PR Preview",
            f"[bold]Branch:[/bold] {escape(res.branch)} -> {escape(res.base_branch)}\n"
            f"[bold]Title:[/bold] {escape(res.pr_title)}\n"
            f"[bold]Files queued:[/bold] {len(res.files_updated)}\n\n"
            f"{escape(res.pr_body[:1400])}",
        )
        if not prompt_after:
            return
        summary = [
            f"  Branch: [bold]{escape(res.branch)} -> {escape(res.base_branch)}[/bold]",
            f"  Title: {escape(res.pr_title)}",
            f"  Files queued: {len(res.files_updated)}",
            f"  Tag @anthropics: {'Yes' if opts['mention_org'] else 'No'} · Post comment: {'Yes' if opts['post_comment'] else 'No'}",
            "  [yellow]Commits to a new branch, pushes to origin, and opens a PR via gh.[/yellow]",
        ]
        self.push_screen(
            ConfirmModal(
                title="Push branch & open Statement PR?",
                target_line=_shorten_path(target),
                summary_lines=summary,
                confirm_label="Push & Open PR",
            ),
            lambda ok: self._on_pr_confirmed(ok, target, opts),
        )

    def _on_pr_confirmed(self, confirmed: bool | None, target: Path, opts: dict[str, bool]) -> None:
        if not confirmed:
            self._set_status("PR publish cancelled · Nothing pushed")
            return
        op_id = self._begin_op(cancellable=False, mutating=True)
        self._set_status("Creating branch, pushing, and opening PR...")
        self._pr_apply_worker(op_id, target, opts)

    @work(thread=True, exclusive=True, group="op")
    def _pr_apply_worker(self, op_id: int, target: Path, opts: dict[str, bool]) -> None:
        try:
            res = open_statement_pr(
                target,
                preset="declaude",
                with_sweep=opts["with_sweep"],
                with_guards=opts["with_guards"],
                with_docs=opts["with_docs"],
                mitnc_note=opts["mitnc_note"],
                mention_org=opts["mention_org"],
                post_comment=opts["post_comment"],
                dry_run=False,
            )
            self.call_from_thread(self._on_pr_applied, op_id, res)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"PR creation failed: {exc}")

    def _on_pr_applied(self, op_id: int, res: StatementPRResult) -> None:
        if not self._finish_op(op_id):
            return
        if res.error:
            self._log(f"[bold red]PR error:[/bold red] {escape(res.error)}")
            self._set_status(f"PR error: {res.error}")
            self.notify(res.error, severity="error")
            return
        self._log(f"[bold green]PR created:[/bold green] {escape(res.pr_url or '')}")
        self._set_status(f"✓ PR created: {res.pr_url}")
        self._set_inspector("PR Created", f"[bold green]{escape(res.pr_url or '')}[/bold green]")
        self.notify("Statement PR created", severity="information")

    # ------------------------------------------------------------------
    # View 5: Rewrite Git History (Preview -> Typed ConfirmModal -> Apply)
    # ------------------------------------------------------------------

    def _history_opts(self) -> dict[str, bool]:
        return {
            "strip_paths": self.query_one("#chk-hist-paths", Checkbox).value,
            "strip_trailers": self.query_one("#chk-hist-trailers", Checkbox).value,
            "rewrite_authors": self.query_one("#chk-hist-authors", Checkbox).value,
            "prune_claude_branches": self.query_one("#chk-hist-branches", Checkbox).value,
            "include_mcp_workflows": self.query_one("#chk-hist-mcp-wf", Checkbox).value,
        }

    def _trigger_history_preview(self) -> None:
        if self.busy or not self._require_repo_for_mutation(require_git=True):
            return
        target = self.target_dir
        branch = self.repo_ctx.branch
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Inspecting Git history...")
        self._history_preview_worker(op_id, target, branch, self._history_opts(), prompt_after=False)

    def _prepare_history_apply(self) -> None:
        if self.busy or not self._require_repo_for_mutation(require_git=True):
            return
        if not has_git_filter_repo():
            msg = "git-filter-repo is not installed (`brew install git-filter-repo`)."
            self._log(f"[bold red]{msg}[/bold red]")
            self.notify(msg, severity="error")
            return
        if self.repo_ctx.dirty_count > 0:
            msg = f"Working tree has {self.repo_ctx.dirty_count} uncommitted change(s). Commit or stash first."
            self._log(f"[bold yellow]{msg}[/bold yellow]")
            self._set_status("History rewrite blocked on dirty working tree")
            self.notify(msg, severity="warning")
            return
        target = self.target_dir
        branch = self.repo_ctx.branch
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Refreshing history preview before confirmation...")
        self._history_preview_worker(op_id, target, branch, self._history_opts(), prompt_after=True)

    @work(thread=True, exclusive=True, group="op")
    def _history_preview_worker(
        self,
        op_id: int,
        target: Path,
        branch: str,
        opts: dict[str, bool],
        *,
        prompt_after: bool,
    ) -> None:
        try:
            res = rewrite_git_history(
                target,
                dry_run=True,
                strip_paths=opts["strip_paths"],
                strip_trailers=opts["strip_trailers"],
                rewrite_authors=opts["rewrite_authors"],
                prune_claude_branches=opts["prune_claude_branches"],
                include_mcp_workflows=opts["include_mcp_workflows"],
            )
            self.call_from_thread(self._on_history_preview_ready, op_id, target, branch, res, opts, prompt_after)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"History preview failed: {exc}")

    def _on_history_preview_ready(
        self,
        op_id: int,
        target: Path,
        branch: str,
        res: HistoryRewriteResult,
        opts: dict[str, bool],
        prompt_after: bool,
    ) -> None:
        if not self._finish_op(op_id):
            return
        self._history_preview = res
        if res.error:
            self._log(f"[bold red]History error:[/bold red] {escape(res.error)}")
            self.notify(res.error, severity="error")
            return
        self._set_status(f"History preview · {res.hits_before} historical hit(s)")
        self._log(f"[cyan]History preview:[/cyan] {res.hits_before} hit(s), branches={res.pruned_branches}")
        self._set_inspector(
            "History Rewrite Preview",
            f"[bold]Repository:[/bold] {escape(_shorten_path(target))}\n"
            f"[bold]Historical hits:[/bold] {res.hits_before}\n"
            f"[bold]Branches to prune:[/bold] {len(res.pruned_branches)}\n\n"
            "• A full [bold]git clone --mirror[/bold] backup is created before rewriting.\n"
            "• Commit SHAs will change.\n"
            "• kill-claude never runs git push --force automatically.",
        )
        if not prompt_after:
            return
        phrase = f"REWRITE {target.name}"
        summary = [
            f"  [bold]{res.hits_before}[/bold] historical hit(s) · [bold]{len(res.pruned_branches)}[/bold] local branch(es) to prune",
            "  Commit SHAs will change. Full mirror backup created first.",
            "  No automatic force-push will occur.",
        ]
        self.push_screen(
            ConfirmModal(
                title="Rewrite Git history?",
                target_line=f"{_shorten_path(target)} · {branch}",
                summary_lines=summary,
                confirm_label="Rewrite History",
                destructive=True,
                confirm_phrase=phrase,
            ),
            lambda ok: self._on_history_confirmed(ok, target, opts),
        )

    def _on_history_confirmed(self, confirmed: bool | None, target: Path, opts: dict[str, bool]) -> None:
        if not confirmed:
            self._set_status("History rewrite cancelled · Repository unchanged")
            return
        op_id = self._begin_op(cancellable=False, mutating=True)
        self._set_status("Creating mirror backup & rewriting Git history...")
        self._history_apply_worker(op_id, target, opts)

    @work(thread=True, exclusive=True, group="op")
    def _history_apply_worker(self, op_id: int, target: Path, opts: dict[str, bool]) -> None:
        try:
            res = rewrite_git_history(
                target,
                dry_run=False,
                strip_paths=opts["strip_paths"],
                strip_trailers=opts["strip_trailers"],
                rewrite_authors=opts["rewrite_authors"],
                prune_claude_branches=opts["prune_claude_branches"],
                include_mcp_workflows=opts["include_mcp_workflows"],
            )
            self.call_from_thread(self._on_history_applied, op_id, target, res)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"History rewrite failed: {exc}")

    def _on_history_applied(self, op_id: int, target: Path, res: HistoryRewriteResult) -> None:
        if not self._finish_op(op_id):
            return
        if res.error:
            self._log(f"[bold red]History rewrite failed:[/bold red] {escape(res.error)}")
            self.notify(res.error, severity="error")
            return
        if res.backup_mirror:
            self._last_backup = str(res.backup_mirror)
        self._log(
            f"[bold green]History rewritten:[/bold green] {res.hits_before} -> {res.hits_after} hit(s)"
        )
        if res.backup_mirror:
            self._log(f"  Mirror backup: {escape(str(res.backup_mirror))}")
        if res.force_push_hint:
            self._log(f"  Push after review: {escape(res.force_push_hint)}")
        self._set_inspector(
            "History Rewrite Complete",
            f"[bold]Findings:[/bold] {res.hits_before} -> {res.hits_after}\n"
            f"[bold]Mirror backup:[/bold]\n{escape(str(res.backup_mirror or ''))}\n\n"
            f"[bold]Push when verified:[/bold]\n{escape(res.force_push_hint or 'Review remaining findings first.')}",
        )
        self.notify(f"History rewritten ({res.hits_before} -> {res.hits_after})", severity="information")
        self._start_repo_scan(target)

    # ------------------------------------------------------------------
    # View 6: Local Machine (~) (Preview -> Typed ConfirmModal -> Apply)
    # ------------------------------------------------------------------

    def trigger_machine_scan(self) -> None:
        if self.busy:
            return
        op_id = self._begin_op(cancellable=True, mutating=False)
        cancel_ev = self._new_ro_cancel_event()
        self._set_status("Scanning local machine (~) for Claude traces... (Esc to cancel)")
        self._machine_scan_worker(op_id, cancel_ev)

    @work(thread=True, exclusive=True, group="scan")
    def _machine_scan_worker(self, op_id: int, cancel_ev: threading.Event) -> None:
        try:
            traces = scan_machine(cancel_event=cancel_ev)
            self.call_from_thread(self._on_machine_scan_complete, op_id, traces)
        except ScanCancelledError:
            self.call_from_thread(self._finish_op, op_id)
            return
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Machine scan failed: {exc}")
        finally:
            self._release_cancel_event(cancel_ev)

    def _on_machine_scan_complete(self, op_id: int, traces: list[str]) -> None:
        if not self._finish_op(op_id):
            return
        self._machine_traces = traces
        mt = self.query_one("#machine-table", DataTable)
        mt.clear()
        for t in traces:
            review_only = t.startswith("keychain:") or ".vscode/extensions/" in t or "/.claude-" in t
            mt.add_row("REVIEW" if review_only else "REMOVE", t)
        self._log(f"[cyan]Machine scan:[/cyan] {len(traces)} trace(s) found under {escape(str(Path.home()))}")
        self._set_status(
            "✓ Machine clean" if not traces else f"Machine scan · {len(traces)} trace(s) found"
        )
        if not traces:
            self._set_inspector("Machine Clean", "Zero Claude/Anthropic traces found in your home directory.")

    def _trigger_machine_preview(self) -> None:
        if self.busy:
            return
        include_apps = self.query_one("#chk-machine-apps", Checkbox).value
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Previewing local machine cleanup...")
        self._machine_preview_worker(op_id, include_apps, prompt_after=False)

    def _prepare_machine_apply(self) -> None:
        if self.busy:
            return
        include_apps = self.query_one("#chk-machine-apps", Checkbox).value
        op_id = self._begin_op(cancellable=False, mutating=False)
        self._set_status("Refreshing machine cleanup preview before confirmation...")
        self._machine_preview_worker(op_id, include_apps, prompt_after=True)

    @work(thread=True, exclusive=True, group="op")
    def _machine_preview_worker(self, op_id: int, include_apps: bool, *, prompt_after: bool) -> None:
        try:
            res = sweep_machine(dry_run=True, include_apps=include_apps)
            self.call_from_thread(self._on_machine_preview_ready, op_id, res, include_apps, prompt_after)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Machine preview failed: {exc}")

    def _on_machine_preview_ready(
        self, op_id: int, res: SweepResult, include_apps: bool, prompt_after: bool
    ) -> None:
        if not self._finish_op(op_id):
            return
        self._machine_preview = res
        self._set_status(
            f"Machine preview · {len(res.removed)} removable, {len(res.warnings)} warning(s)"
        )
        self._log(
            f"[cyan]Machine cleanup preview:[/cyan] remove={len(res.removed)}, warnings={len(res.warnings)}"
        )
        self._set_inspector(
            "Machine Cleanup Preview",
            f"[bold]Home:[/bold] {escape(str(Path.home()))}\n"
            f"[bold]Removable traces:[/bold] {len(res.removed)}\n"
            f"[bold]Review-only warnings:[/bold] {len(res.warnings)}\n"
            f"[bold]Backup archive:[/bold] {escape(str(res.backup_archive or '~/.kill-claude-backups/'))}",
        )
        if not prompt_after:
            return
        if not res.removed:
            self.notify("No removable machine traces found.", severity="information")
            return
        summary = [
            f"  Home: [bold]{escape(str(Path.home()))}[/bold]",
            f"  [red]{len(res.removed)}[/red] trace(s) archived & removed · [yellow]{len(res.warnings)}[/yellow] review-only",
            f"  Backup: {escape(str(res.backup_archive or '~/.kill-claude-backups/'))}",
        ]
        if include_apps:
            summary.append("  [bold red]Includes /Applications/Claude.app (not archived).[/bold red]")
        self.push_screen(
            ConfirmModal(
                title="Clean local machine (~) traces?",
                target_line=str(Path.home()),
                summary_lines=summary,
                confirm_label="Clean Machine",
                destructive=True,
                confirm_phrase="DELETE MACHINE",
            ),
            lambda ok: self._on_machine_confirmed(ok, include_apps),
        )

    def _on_machine_confirmed(self, confirmed: bool | None, include_apps: bool) -> None:
        if not confirmed:
            self._set_status("Machine cleanup cancelled · No changes made")
            return
        op_id = self._begin_op(cancellable=False, mutating=True)
        self._set_status("Archiving & cleaning local machine traces...")
        self._machine_apply_worker(op_id, include_apps)

    @work(thread=True, exclusive=True, group="op")
    def _machine_apply_worker(self, op_id: int, include_apps: bool) -> None:
        try:
            res = sweep_machine(dry_run=False, include_apps=include_apps)
            self.call_from_thread(self._on_machine_applied, op_id, res)
        except Exception as exc:
            self.call_from_thread(self._on_worker_error, op_id, f"Machine cleanup failed: {exc}")

    def _on_machine_applied(self, op_id: int, res: SweepResult) -> None:
        if not self._finish_op(op_id):
            return
        if res.backup_archive:
            self._last_backup = str(res.backup_archive)
        self._log(
            f"[bold green]Machine cleanup complete:[/bold green] removed={len(res.removed)}, "
            f"backup={escape(str(res.backup_archive or 'none'))}"
        )
        self.notify(f"Machine cleanup complete ({len(res.removed)} removed)", severity="information")
        self.trigger_machine_scan()

    def _on_worker_error(self, op_id: int, message: str) -> None:
        if not self._finish_op(op_id):
            return
        self._log(f"[bold red]ERROR:[/bold red] {escape(message)}")
        self._set_status(f"Error: {message}")
        self.notify(message, severity="error")


def run_tui(target_dir: Path) -> None:
    """Run the interactive TUI with clean Ctrl+C / SIGINT shutdown."""
    app = KillClaudeApp(target_dir)
    try:
        app.run()
    except KeyboardInterrupt:
        app.cancel_read_only_work()
        sys.stderr.write("Interrupted.\n")
        sys.exit(130)
    finally:
        app.cancel_read_only_work()
