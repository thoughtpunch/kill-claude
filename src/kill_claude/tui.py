"""Simple 3-step wizard TUI for kill-claude.

Step 1: Welcome, README link, target location, and 4 clear modes:
        Repo Sweep + PR | Repo Sweep (Local) | Machine Sweep (~) | Global Sweep
Step 2: Preview & Plan (one calm screen, collapsed file details, safe defaults)
        -> Confirmation modal (standard or typed confirmation for destructive ops)
Step 3: Live Progress Checklist & Done (backup paths, PR/MR URLs, manual review)
"""

from __future__ import annotations

import os
import sys
import threading
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.markup import escape
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    ContentSwitcher,
    DataTable,
    Footer,
    Input,
    OptionList,
    RadioButton,
    RadioSet,
    RichLog,
    SelectionList,
    Static,
)
from textual.widgets.option_list import Option

from kill_claude.guards.registry import TOP_20_STACKS, detect_stacks, install_guards
from kill_claude.history import has_git_filter_repo, rewrite_git_history
from kill_claude.patterns import PRUNE_DIRS
from kill_claude.pr import (
    GitHostInfo,
    detect_git_host,
    open_phased_prs,
    open_statement_pr,
)
from kill_claude.scanner import (
    ScanCancelledError,
    ScanReport,
    _run_cancellable,
    scan_machine,
    scan_repo,
)
from kill_claude.sweeper import sweep_machine, sweep_repo
from kill_claude.verify import verify_repo

README_URL = "https://github.com/thoughtpunch/kill-claude#readme"


@dataclass(frozen=True)
class RepoContext:
    path: Path
    is_git_repo: bool
    is_workspace: bool
    branch: str = ""
    dirty_count: int = 0
    host: GitHostInfo = field(default_factory=lambda: GitHostInfo(provider="none", label="Local only"))


@dataclass(frozen=True)
class GlobalRepoHit:
    path: Path
    rel_label: str
    report: ScanReport
    is_dirty: bool
    host: GitHostInfo
    stacks: list[str]


@dataclass
class PreviewSnapshot:
    mode: str  # "repo_pr" | "repo_local" | "machine" | "global"
    target: Path
    repo_ctx: RepoContext
    repo_report: ScanReport | None = None
    detected_stacks: list[str] = field(default_factory=list)
    machine_traces: list[str] = field(default_factory=list)
    global_repos: list[GlobalRepoHit] = field(default_factory=list)
    global_total_scanned: int = 0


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
    found = 0
    root_depth = len(root.parts)
    for dirpath, dirnames, _ in os.walk(root):
        if cancel_event is not None and cancel_event.is_set():
            raise ScanCancelledError("Cancelled")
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
            # Fail closed: -1 means git status could not be verified (treated as not clean).
            dirty = (
                len([ln for ln in st.stdout.splitlines() if ln.strip()])
                if st.returncode == 0
                else -1
            )
            host = detect_git_host(repo_root)
            return RepoContext(
                path=repo_root,
                is_git_repo=True,
                is_workspace=False,
                branch=branch,
                dirty_count=dirty,
                host=host,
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
    base_dir = base_dir.resolve()
    repos: list[Path] = []
    base_depth = len(base_dir.parts)
    for dirpath, dirnames, _ in os.walk(base_dir):
        if cancel_event is not None and cancel_event.is_set():
            raise ScanCancelledError("Cancelled")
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


def _is_review_only_machine_trace(trace: str) -> bool:
    return trace.startswith("keychain:") or ".vscode/extensions/" in trace or "/.claude-" in trace


class ConfirmModal(ModalScreen[bool]):
    """Clean confirmation modal with Cancel focused by default."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    CSS = """
    ConfirmModal {
        align: center middle;
        background: $background 72%;
    }
    #confirm-card {
        width: 72;
        max-width: 94%;
        height: auto;
        max-height: 92%;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    #confirm-card.destructive {
        border: round $error;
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
        height: auto;
        max-height: 9;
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
        with Vertical(id="confirm-card", classes="destructive" if self._destructive else ""):
            style = "bold red" if self._destructive else "bold cyan"
            yield Static(f"[{style}]{escape(self._title)}[/{style}]", id="confirm-title")
            yield Static(escape(self._target_line), id="confirm-target")
            with VerticalScroll(id="confirm-summary"):
                yield Static("\n".join(self._summary_lines))
            if self._confirm_phrase:
                yield Static(
                    f"Type {escape(self._confirm_phrase)} to confirm:",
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
        self.query_one("#btn-modal-cancel", Button).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "confirm-phrase-input" and self._confirm_phrase:
            self.query_one("#btn-modal-confirm", Button).disabled = (
                event.value.strip() != self._confirm_phrase
            )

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
    """Simple searchable repository & directory picker."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    CSS = """
    TargetPickerModal {
        align: center middle;
        background: $background 72%;
    }
    #picker-card {
        width: 76;
        max-width: 94%;
        height: 82%;
        max-height: 26;
        min-height: 16;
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
        self._filtered: list[Path] = []
        self._cancel_event = threading.Event()

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-card"):
            yield Static("[bold cyan]Select Repository or Directory[/bold cyan]", id="picker-title")
            yield Static(
                f"Searching under {escape(_shorten_path(self._search_root))}...",
                id="picker-status",
            )
            yield Input(placeholder="Filter repos or enter a path...", id="picker-input")
            yield OptionList(id="picker-list")
            with Horizontal(id="picker-actions"):
                yield Button("Cancel", id="btn-picker-cancel")
                yield Button("Select", id="btn-picker-select", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#picker-input", Input).focus()
        if isinstance(self.app, KillClaudeApp):
            self.app._register_cancel_event(self._cancel_event)
        self._discover_worker()

    def on_unmount(self) -> None:
        self._cancel_event.set()
        if isinstance(self.app, KillClaudeApp):
            self.app._release_cancel_event(self._cancel_event)

    @work(thread=True, exclusive=True, group="picker")
    def _discover_worker(self) -> None:
        try:
            repos = _discover_git_repos(self._search_root, cancel_event=self._cancel_event)
            if not self._cancel_event.is_set():
                self.app.call_from_thread(self._populate, repos)
        except ScanCancelledError:
            return
        except Exception as exc:
            if not self._cancel_event.is_set():
                self.app.call_from_thread(self._set_status, f"Discovery error: {exc}")

    def _set_status(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#picker-status", Static).update(text)

    def _populate(self, repos: list[Path]) -> None:
        if not self.is_mounted:
            return
        self._all_repos = repos
        self._set_status(f"{len(repos)} repository(ies) found under {_shorten_path(self._search_root)}")
        self._refresh(self.query_one("#picker-input", Input).value)

    def _refresh(self, query: str) -> None:
        q = query.strip().lower()
        self._filtered = [r for r in self._all_repos if not q or q in str(r).lower()]
        olist = self.query_one("#picker-list", OptionList)
        olist.clear_options()
        for repo in self._filtered[:200]:
            marker = "● " if repo == self._current_target else "  "
            try:
                display = str(repo.relative_to(self._search_root))
            except ValueError:
                display = _shorten_path(repo)
            olist.add_option(Option(f"{marker}{display}", id=str(repo)))
        if self._filtered:
            olist.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "picker-input":
            self._refresh(event.value)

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
            cand = Path(raw).expanduser()
            if not cand.is_absolute():
                cand = self._search_root / cand
            if cand.is_dir():
                self._cancel_event.set()
                self.dismiss(cand.resolve())
                return
        olist = self.query_one("#picker-list", OptionList)
        if self._filtered and olist.highlighted is not None and 0 <= olist.highlighted < len(self._filtered):
            self._cancel_event.set()
            self.dismiss(self._filtered[olist.highlighted])
            return
        if self._filtered:
            self._cancel_event.set()
            self.dismiss(self._filtered[0])
            return
        self._set_status("No matching repository or directory found.")

    def action_cancel(self) -> None:
        self._cancel_event.set()
        self.dismiss(None)


class StackPickerModal(ModalScreen[list[str] | None]):
    """Optional modal to customize Top-20 stack guards (only detected stacks checked by default)."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    CSS = """
    StackPickerModal {
        align: center middle;
        background: $background 72%;
    }
    #stack-card {
        width: 74;
        max-width: 94%;
        height: 82%;
        max-height: 26;
        min-height: 16;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    #stack-modal-title {
        height: auto;
        text-style: bold;
        margin-bottom: 1;
    }
    #stack-modal-list {
        height: 1fr;
        border: solid $panel-lighten-1;
        margin-bottom: 1;
    }
    #stack-modal-actions {
        height: 3;
        align-horizontal: right;
    }
    #stack-modal-actions Button {
        margin-left: 1;
    }
    """

    def __init__(self, detected: list[str], selected: list[str]) -> None:
        super().__init__()
        self._detected = set(detected)
        self._selected = set(selected)

    def compose(self) -> ComposeResult:
        ordered = [s for s in TOP_20_STACKS if s.id in self._detected] + [
            s for s in TOP_20_STACKS if s.id not in self._detected
        ]
        items = [
            (
                f"{s.name} — {s.tool}{'  (detected)' if s.id in self._detected else ''}",
                s.id,
                s.id in self._selected,
            )
            for s in ordered
        ]
        with Vertical(id="stack-card"):
            yield Static("[bold cyan]Select Stack Ban Guards[/bold cyan]", id="stack-modal-title")
            yield SelectionList[str](*items, id="stack-modal-list")
            with Horizontal(id="stack-modal-actions"):
                yield Button("Select All 20", id="btn-stacks-all")
                yield Button("Detected Only", id="btn-stacks-detected")
                yield Button("Cancel", id="btn-stacks-cancel")
                yield Button("Save", id="btn-stacks-save", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        sl = self.query_one("#stack-modal-list", SelectionList)
        if bid == "btn-stacks-all":
            sl.select_all()
        elif bid == "btn-stacks-detected":
            sl.deselect_all()
            for sid in self._detected:
                sl.select(sid)
        elif bid == "btn-stacks-save":
            self.dismiss(list(sl.selected))
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class KillClaudeApp(App[None]):
    """Simple 3-step wizard for sweeping Claude/Anthropic and adding CI/hook guards."""

    TITLE = "kill-claude"
    SUB_TITLE = "Clean Sweep & Ban Claude/Anthropic"

    BINDINGS = [
        Binding("p", "pick_target", "Change Target"),
        Binding("escape", "handle_escape", "Back/Cancel", show=False),
        Binding("q", "request_quit", "Quit"),
        Binding("ctrl+c", "interrupt_quit", "Quit", show=False, priority=True),
        Binding("ctrl+q", "interrupt_quit", "Quit", show=False, priority=True),
    ]

    CSS = """
    Screen {
        layout: vertical;
        background: $background;
    }

    #top-bar {
        height: 1;
        background: $surface;
        padding: 0 2;
    }
    #brand {
        width: auto;
        text-style: bold;
        color: $accent;
        margin-right: 2;
    }
    #step-indicator {
        width: 1fr;
        color: $text-muted;
    }
    #top-status {
        width: auto;
        color: $text-muted;
    }

    #wizard {
        height: 1fr;
        padding: 0 2 0 2;
    }
    .step-root {
        height: 1fr;
    }
    .step-scroll {
        height: 1fr;
    }

    .welcome-card {
        height: auto;
        background: $surface;
        border: round $primary;
        padding: 0 2;
        margin-bottom: 0;
    }
    .welcome-title {
        text-style: bold;
        color: $text;
    }
    .welcome-sub {
        color: $text-muted;
        margin-top: 0;
    }
    .readme-row {
        height: auto;
        margin-top: 0;
        align-vertical: middle;
    }
    #readme-link {
        width: 1fr;
        color: $accent;
    }
    #btn-open-readme {
        height: 1;
        border: none;
        min-width: 13;
        background: $panel-lighten-1;
        padding: 0 1;
    }

    .location-card {
        height: auto;
        background: $surface;
        border: solid $panel-lighten-1;
        padding: 0 2;
        margin-top: 0;
        margin-bottom: 0;
        align-vertical: middle;
    }
    #location-info {
        width: 1fr;
        padding: 0;
    }
    #btn-change-target {
        height: 1;
        border: none;
        min-width: 11;
        background: $panel-lighten-1;
        padding: 0 1;
        margin-left: 1;
    }

    .section-label {
        height: auto;
        text-style: bold;
        margin-bottom: 0;
        color: $text;
    }

    RadioSet {
        width: 100%;
        height: auto;
        background: $surface;
        border: solid $panel-lighten-1;
        padding: 0 1;
        margin-bottom: 0;
    }
    RadioButton {
        border: none;
        background: transparent;
        padding: 0 1;
    }

    Checkbox {
        border: none;
        background: transparent;
        padding: 0;
        margin: 0;
        height: auto;
    }
    Checkbox > .toggle--button {
        color: $panel;
        background: $panel;
    }
    Checkbox.-on > .toggle--button {
        color: $background;
        background: $success;
        text-style: bold;
    }
    Checkbox:focus {
        background: $panel-lighten-1;
    }

    SelectionList > .selection-list--button,
    SelectionList > .selection-list--button-highlighted {
        color: $panel;
        background: $panel;
    }
    SelectionList > .selection-list--button-selected,
    SelectionList > .selection-list--button-selected-highlighted {
        color: $background;
        background: $success;
        text-style: bold;
    }

    .plan-card {
        height: auto;
        background: $surface;
        border: solid $panel-lighten-1;
        padding: 1 2;
        margin-bottom: 1;
    }
    .plan-row {
        height: auto;
        align-vertical: middle;
    }
    .plan-row Checkbox {
        width: 1fr;
    }
    #btn-edit-stacks {
        height: 1;
        border: none;
        min-width: 15;
        background: $panel-lighten-1;
        padding: 0 1;
    }

    #preview-summary {
        height: auto;
        background: $panel;
        border-left: thick $accent;
        padding: 0 1;
        margin-bottom: 1;
    }

    #global-repo-list {
        height: 8;
        border: solid $panel-lighten-1;
        margin-bottom: 1;
    }

    #details-collapsible {
        height: auto;
        margin-bottom: 1;
    }
    #details-table {
        height: 10;
        border: solid $panel-lighten-1;
    }

    #run-log {
        height: 1fr;
        background: $surface;
        border: solid $panel-lighten-1;
        padding: 1 2;
        margin-bottom: 1;
    }
    #dry-run-banner {
        height: auto;
        background: $warning 18%;
        border-left: thick $warning;
        padding: 0 2;
        margin-bottom: 1;
        color: $warning;
        text-style: bold;
    }

    .wizard-footer {
        height: auto;
        padding: 0;
        align-vertical: middle;
    }
    .spacer {
        width: 1fr;
    }
    .wizard-footer Button {
        margin-left: 1;
    }
    .hidden {
        display: none;
    }
    """

    step: reactive[int] = reactive(1)
    busy: reactive[bool] = reactive(False)
    mutating: reactive[bool] = reactive(False)

    def __init__(self, target_dir: Path) -> None:
        super().__init__()
        self._launch_dir = target_dir.resolve()
        self.target_dir = self._launch_dir
        self.repo_ctx = RepoContext(path=self._launch_dir, is_git_repo=False, is_workspace=False)
        self.selected_mode = "repo_pr"
        self._preview: PreviewSnapshot | None = None
        self._selected_stacks: list[str] = []
        self._last_pr_urls: list[str] = []
        self._last_dry_run_plan: dict[str, Any] | None = None
        self._last_dry_run_confirm: dict[str, Any] | None = None
        self._ro_cancel_events: set[threading.Event] = set()
        self._ro_lock = threading.Lock()
        self._op_seq = 0
        self._active_op_id: int | None = None
        self._active_op_cancellable = False
        self._pending_scan_after_pick = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Static("kill-claude", id="brand")
            yield Static("Step 1 of 3 — Welcome", id="step-indicator")
            yield Static("Ready", id="top-status")

        with ContentSwitcher(id="wizard", initial="step-1"):
            # ==================== STEP 1: WELCOME & MODE ====================
            with Vertical(id="step-1", classes="step-root"):
                with VerticalScroll(classes="step-scroll"):
                    with Vertical(classes="welcome-card"):
                        yield Static(
                            "Welcome to kill-claude",
                            classes="welcome-title",
                        )
                        yield Static(
                            "Migrate configs to AGENTS.md, delete Claude traces with backups, add CI/hook bans & open PRs.",
                            classes="welcome-sub",
                        )
                        with Horizontal(classes="readme-row"):
                            yield Static(f"README: {README_URL}", id="readme-link")
                            yield Button("Open README", id="btn-open-readme")

                    with Horizontal(classes="location-card"):
                        yield Static(
                            f"Location: [bold]{escape(_shorten_path(self.target_dir))}[/bold]  (inspecting...)",
                            id="location-info",
                        )
                        yield Button("Change...", id="btn-change-target")

                    yield Static("Choose sweep mode:", classes="section-label")
                    with RadioSet(id="mode-select"):
                        yield RadioButton(
                            "Repo Sweep + PR      Clean this repo, add guards, and open PR(s)",
                            id="mode-repo-pr",
                            value=True,
                        )
                        yield RadioButton(
                            "Repo Sweep (Local)   Clean this repo & add guards locally (no PR)",
                            id="mode-repo-local",
                        )
                        yield RadioButton(
                            "Machine Sweep (~)    Archive & remove ~/.claude* and Claude Desktop",
                            id="mode-machine",
                        )
                        yield RadioButton(
                            "Global Sweep         Every repo under this dir recursively + Machine (~)",
                            id="mode-global",
                        )

                with Horizontal(classes="wizard-footer"):
                    yield Button("Quit", id="btn-step1-quit")
                    yield Static("", classes="spacer")
                    yield Button("Scan & Preview ->", id="btn-scan-preview", variant="primary")

            # ==================== STEP 2: PREVIEW & PLAN ====================
            with Vertical(id="step-2", classes="step-root"):
                with VerticalScroll(classes="step-scroll"):
                    yield Static("Scanning...", id="preview-summary")

                    # Repo Plan (shown for repo_pr and repo_local)
                    with Vertical(id="plan-repo", classes="plan-card"):
                        yield Checkbox(
                            "Migrate & sweep Claude configs (CLAUDE.md, .claude/, .mcp.json)",
                            value=True,
                            id="chk-repo-sweep",
                        )
                        with Horizontal(classes="plan-row"):
                            yield Checkbox(
                                "Install CI/hook ban guards (auto-detected stacks)",
                                value=True,
                                id="chk-repo-guards",
                            )
                            yield Button("Edit Stacks...", id="btn-edit-stacks")
                        yield Checkbox(
                            "Rewrite Git history via git-filter-repo (optional — mirror backup, no force-push)",
                            value=False,
                            id="chk-repo-history",
                        )

                    # PR Options (shown only for repo_pr)
                    with Vertical(id="plan-pr", classes="plan-card"):
                        yield Static("Pull Request options:", id="pr-host-label", classes="section-label")
                        with RadioSet(id="pr-style"):
                            yield RadioButton(
                                "One mega-PR  (Sweep + Guards + README/CHANGELOG statement)",
                                id="pr-mega",
                                value=True,
                            )
                            yield RadioButton(
                                "One PR per phase  (PR 1: Sweep & Statement, PR 2: Ban Guards)",
                                id="pr-phased",
                            )
                        yield Checkbox(
                            "Update README.md & CHANGELOG.md with dated #DeClaude statement",
                            value=True,
                            id="chk-pr-docs",
                        )

                    # Machine Plan (shown only for machine)
                    with Vertical(id="plan-machine", classes="plan-card hidden"):
                        yield Static(
                            f"Home directory: [bold]{escape(str(Path.home()))}[/bold]\n"
                            "Backups saved to ~/backups/kill-claude/ before removing traces.",
                            id="machine-plan-info",
                        )
                        yield Checkbox(
                            "Also remove /Applications/Claude.app (note: .app bundles are not archived)",
                            value=False,
                            id="chk-machine-apps",
                        )

                    # Global Plan (shown only for global)
                    with Vertical(id="plan-global", classes="plan-card hidden"):
                        yield Static(
                            "Repositories with Claude traces (uncheck any to skip):",
                            classes="section-label",
                        )
                        yield SelectionList[str](id="global-repo-list")
                        yield Checkbox(
                            "Migrate & sweep configs + install auto-detected stack guards",
                            value=True,
                            id="chk-global-repo",
                        )
                        yield Checkbox(
                            "Clean local machine (~/.claude*, Claude Desktop) with backup",
                            value=True,
                            id="chk-global-machine",
                        )
                        yield Checkbox(
                            "Also remove /Applications/Claude.app (not archived)",
                            value=False,
                            id="chk-global-apps",
                        )
                        yield Checkbox(
                            "Rewrite Git history on selected clean repos (optional, mirror backup)",
                            value=False,
                            id="chk-global-history",
                        )
                        yield Checkbox(
                            "Also open PRs on selected clean repos (off = local changes only)",
                            value=False,
                            id="chk-global-pr",
                        )
                        with RadioSet(id="global-pr-style", classes="hidden"):
                            yield RadioButton("One mega-PR per repo", id="gpr-mega", value=True)
                            yield RadioButton(
                                "One PR per phase (PR 1: Sweep & Statement, PR 2: Ban Guards)",
                                id="gpr-phased",
                            )

                    with Collapsible(
                        title="Inspect exact files & findings",
                        collapsed=True,
                        id="details-collapsible",
                    ):
                        yield DataTable(id="details-table", cursor_type="row", zebra_stripes=True)

                with Horizontal(classes="wizard-footer"):
                    yield Button("<- Back", id="btn-step2-back")
                    yield Static("", classes="spacer")
                    yield Button("Dry Run", id="btn-dry-run", variant="default")
                    yield Button("Run Sweep...", id="btn-run-sweep", variant="primary")

            # ==================== STEP 3: DRY RUN / PROGRESS & DONE ====================
            with Vertical(id="step-3", classes="step-root"):
                yield Static(
                    "DRY RUN — NO FILES MODIFIED, NO COMMITS, NO PRs PUSHED",
                    id="dry-run-banner",
                    classes="hidden",
                )
                yield RichLog(id="run-log", highlight=True, markup=True, wrap=True)
                with Horizontal(classes="wizard-footer"):
                    yield Button("<- Adjust Plan", id="btn-adjust-plan", classes="hidden")
                    yield Button("Open PR in Browser", id="btn-open-pr-url", classes="hidden")
                    yield Button("Start Over", id="btn-start-over")
                    yield Static("", classes="spacer")
                    yield Button("Apply This Plan...", id="btn-apply-dry-run", variant="primary", classes="hidden")
                    yield Button("Done", id="btn-done", variant="primary")

        yield Footer()

    # ------------------------------------------------------------------
    # Lifecycle & cancellation
    # ------------------------------------------------------------------

    def on_mount(self) -> None:
        self.theme = "tokyo-night"
        self.query_one("#details-table", DataTable).add_columns("Scope", "Item", "Detail")
        self._start_context_inspection(self._launch_dir)

    def on_unmount(self) -> None:
        self.cancel_read_only_work()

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
        with self._ro_lock:
            for ev in list(self._ro_cancel_events):
                ev.set()
        for group in ("context", "preview", "picker", "dryrun"):
            self.workers.cancel_group(self, group)

    def _begin_op(self, *, cancellable: bool, mutating: bool = False) -> int:
        self._op_seq += 1
        op_id = self._op_seq
        self._active_op_id = op_id
        self._active_op_cancellable = cancellable
        self.busy = True
        self.mutating = mutating
        return op_id

    def _finish_op(self, op_id: int) -> bool:
        if self._active_op_id != op_id:
            return False
        self._active_op_id = None
        self._active_op_cancellable = False
        self.busy = False
        self.mutating = False
        return True

    def watch_step(self, new_step: int) -> None:
        if not self.is_mounted:
            return
        self.query_one("#wizard", ContentSwitcher).current = f"step-{new_step}"
        labels = {
            1: "Step 1 of 3 — Welcome & Mode",
            2: "Step 2 of 3 — Preview & Plan",
            3: "Step 3 of 3 — Running & Done",
        }
        self.query_one("#step-indicator", Static).update(labels.get(new_step, ""))

    def watch_busy(self, is_busy: bool) -> None:
        if not self.is_mounted:
            return
        for w in self.query(".wizard-footer Button, #btn-change-target, #btn-edit-stacks, Checkbox, RadioSet, SelectionList"):
            w.disabled = is_busy

    def _set_top_status(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#top-status", Static).update(text)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if isinstance(self.focused, Input) and action in {"pick_target", "request_quit"}:
            return False
        if self.busy and action == "pick_target":
            return False
        return True

    # ------------------------------------------------------------------
    # Global actions (Esc, Quit, Target Picker)
    # ------------------------------------------------------------------

    def action_pick_target(self) -> None:
        if self.busy or self.step == 3:
            return
        search_root = self._launch_dir if self.repo_ctx.is_workspace else self.target_dir.parent
        if not search_root.is_dir():
            search_root = self.target_dir
        self.push_screen(TargetPickerModal(search_root, self.target_dir), self._on_target_picked)

    def _on_target_picked(self, selected: Path | None) -> None:
        if selected is None:
            self._pending_scan_after_pick = False
            return
        self.cancel_read_only_work()
        self._start_context_inspection(selected)

    def action_handle_escape(self) -> None:
        if self.busy and self._active_op_cancellable and not self.mutating:
            self._active_op_id = None
            self._active_op_cancellable = False
            self._last_dry_run_plan = None
            self._last_dry_run_confirm = None
            self.cancel_read_only_work()
            self.busy = False
            self._set_top_status("Cancelled")
            if self.step == 2 and self._preview is None:
                self.step = 1
            elif self.step == 3:
                self.query_one("#btn-apply-dry-run", Button).disabled = True
            return
        if not self.busy and self.step == 2:
            self.step = 1

    def action_request_quit(self) -> None:
        if self.mutating:
            self.notify("Sweep is writing changes — wait for completion before quitting.", severity="warning")
            return
        self.cancel_read_only_work()
        self.exit()

    def action_interrupt_quit(self) -> None:
        self.action_request_quit()

    async def action_quit(self) -> None:
        self.action_request_quit()

    # ------------------------------------------------------------------
    # Step 1: Context inspection & Mode selection
    # ------------------------------------------------------------------

    def _start_context_inspection(self, target: Path) -> None:
        op_id = self._begin_op(cancellable=True, mutating=False)
        ev = self._new_ro_cancel_event()
        self._set_top_status("Inspecting location...")
        self._context_worker(op_id, target, ev)

    @work(thread=True, exclusive=True, group="context")
    def _context_worker(self, op_id: int, target: Path, cancel_ev: threading.Event) -> None:
        try:
            ctx = _inspect_repo_context(target, cancel_event=cancel_ev)
            self.call_from_thread(self._on_context_ready, op_id, ctx)
        except ScanCancelledError:
            self.call_from_thread(self._finish_op, op_id)
        except Exception as exc:
            self.call_from_thread(self._on_error, op_id, f"Inspect failed: {exc}")
        finally:
            self._release_cancel_event(cancel_ev)

    def _on_context_ready(self, op_id: int, ctx: RepoContext) -> None:
        if not self._finish_op(op_id):
            return
        self.repo_ctx = ctx
        self.target_dir = ctx.path
        self._preview = None

        if ctx.is_git_repo:
            if ctx.dirty_count < 0:
                tree_state = "[red]status unknown[/red]"
            elif ctx.dirty_count > 0:
                tree_state = f"[yellow]dirty ({ctx.dirty_count})[/yellow]"
            else:
                tree_state = "[green]clean[/green]"
            meta = f"{escape(ctx.host.label)} · {escape(ctx.branch)} · {tree_state}"
            default_mode_id = "mode-repo-pr"
        elif ctx.is_workspace:
            meta = "[yellow]multi-repo folder[/yellow]"
            default_mode_id = "mode-global"
        else:
            meta = "local folder (not a git repo)"
            default_mode_id = "mode-repo-local"

        self.query_one("#location-info", Static).update(
            f"Location: [bold]{escape(_shorten_path(ctx.path))}[/bold]  ({meta})"
        )
        self._set_top_status("Ready")

        if not self._pending_scan_after_pick:
            self.query_one(f"#{default_mode_id}", RadioButton).value = True
            self._sync_selected_mode()
        else:
            self._pending_scan_after_pick = False
            if ctx.is_workspace:
                self.notify("Please select an individual repository.", severity="warning")
            else:
                self._start_preview()

    def _sync_selected_mode(self) -> str:
        rs = self.query_one("#mode-select", RadioSet)
        bid = rs.pressed_button.id if rs.pressed_button else "mode-repo-pr"
        mapping = {
            "mode-repo-pr": "repo_pr",
            "mode-repo-local": "repo_local",
            "mode-machine": "machine",
            "mode-global": "global",
        }
        self.selected_mode = mapping.get(bid or "", "repo_pr")
        return self.selected_mode

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        if event.radio_set.id == "mode-select":
            self._sync_selected_mode()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "chk-global-pr":
            prs = self.query_one("#global-pr-style", RadioSet)
            if event.value:
                prs.remove_class("hidden")
            else:
                prs.add_class("hidden")

    # ------------------------------------------------------------------
    # Step 2: Scan & Preview
    # ------------------------------------------------------------------

    def _start_preview(self) -> None:
        mode = self._sync_selected_mode()
        if mode in {"repo_pr", "repo_local"} and self.repo_ctx.is_workspace:
            self._pending_scan_after_pick = True
            self.notify("Pick a repository for Repo Sweep.", severity="information")
            self.action_pick_target()
            return
        if mode == "repo_pr" and not self.repo_ctx.is_git_repo:
            self.notify("Repo Sweep + PR requires a Git repository. Switching to Repo Sweep (Local).", severity="warning")
            self.query_one("#mode-repo-local", RadioButton).value = True
            mode = self._sync_selected_mode()

        self.step = 2
        self._preview = None
        self.query_one("#preview-summary", Static).update("Scanning & building preview... (Esc to cancel)")
        self._toggle_step2_cards(mode)

        target = self.target_dir
        ctx = self.repo_ctx
        op_id = self._begin_op(cancellable=True, mutating=False)
        ev = self._new_ro_cancel_event()
        self._set_top_status("Scanning...")
        self._preview_worker(op_id, mode, target, ctx, ev)

    def _toggle_step2_cards(self, mode: str) -> None:
        show_repo = mode in {"repo_pr", "repo_local"}
        show_pr = mode == "repo_pr"
        show_machine = mode == "machine"
        show_global = mode == "global"

        for cid, visible in (
            ("#plan-repo", show_repo),
            ("#plan-pr", show_pr),
            ("#plan-machine", show_machine),
            ("#plan-global", show_global),
        ):
            card = self.query_one(cid)
            if visible:
                card.remove_class("hidden")
            else:
                card.add_class("hidden")

        run_labels = {
            "repo_pr": "Run Repo Sweep + PR...",
            "repo_local": "Run Local Sweep...",
            "machine": "Run Machine Sweep...",
            "global": "Run Global Sweep...",
        }
        self.query_one("#btn-run-sweep", Button).label = run_labels[mode]

    @work(thread=True, exclusive=True, group="preview")
    def _preview_worker(
        self,
        op_id: int,
        mode: str,
        target: Path,
        ctx: RepoContext,
        cancel_ev: threading.Event,
    ) -> None:
        try:
            snap = PreviewSnapshot(mode=mode, target=target, repo_ctx=ctx)
            if mode in {"repo_pr", "repo_local"}:
                snap.repo_report = scan_repo(target, include_history=True, cancel_event=cancel_ev)
                snap.detected_stacks = detect_stacks(target, cancel_event=cancel_ev)
            elif mode == "machine":
                snap.machine_traces = scan_machine(cancel_event=cancel_ev)
            elif mode == "global":
                snap.machine_traces = scan_machine(cancel_event=cancel_ev)
                repos = [target] if ctx.is_git_repo else _discover_git_repos(target, cancel_event=cancel_ev)
                snap.global_total_scanned = len(repos)
                for idx, rpath in enumerate(repos, start=1):
                    if cancel_ev.is_set():
                        raise ScanCancelledError("Cancelled")
                    if idx == 1 or idx % 5 == 0 or idx == len(repos):
                        self.call_from_thread(
                            self._update_scan_progress,
                            op_id,
                            f"Scanning repository {idx} of {len(repos)}... (Esc to cancel)",
                        )
                    rep = scan_repo(rpath, include_history=False, cancel_event=cancel_ev)
                    if not rep.is_clean:
                        rctx = _inspect_repo_context(rpath, cancel_event=cancel_ev)
                        stacks = detect_stacks(rpath, cancel_event=cancel_ev)
                        try:
                            rel = str(rpath.relative_to(target))
                        except ValueError:
                            rel = rpath.name
                        if rel == ".":
                            rel = rpath.name
                        snap.global_repos.append(
                            GlobalRepoHit(
                                path=rpath,
                                rel_label=rel,
                                report=rep,
                                is_dirty=rctx.dirty_count != 0,
                                host=rctx.host,
                                stacks=stacks,
                            )
                        )
            self.call_from_thread(self._on_preview_ready, op_id, snap)
        except (ScanCancelledError, InterruptedError):
            self.call_from_thread(self._finish_op, op_id)
        except Exception as exc:
            self.call_from_thread(self._on_error, op_id, f"Preview failed: {exc}")
        finally:
            self._release_cancel_event(cancel_ev)

    def _update_scan_progress(self, op_id: int, text: str) -> None:
        if self._active_op_id == op_id and self.is_mounted:
            self.query_one("#preview-summary", Static).update(text)
            self._set_top_status(text)

    def _on_preview_ready(self, op_id: int, snap: PreviewSnapshot) -> None:
        if not self._finish_op(op_id):
            return
        self._preview = snap
        self._selected_stacks = list(snap.detected_stacks)
        table = self.query_one("#details-table", DataTable)
        table.clear()

        if snap.mode in {"repo_pr", "repo_local"} and snap.repo_report is not None:
            rep = snap.repo_report
            summary = (
                f"[bold]{escape(_shorten_path(snap.target))}[/bold]  ·  "
                f"Files: {len(rep.banned_files)} · Dirs: {len(rep.banned_dirs)} · "
                f"MCP: {len(rep.mcp_files)} · Code: {len(rep.content_matches)} · "
                f"History: {len(rep.history_hits)}"
            )
            if rep.is_clean:
                summary += "  ·  [bold green]Already clean![/bold green]"
            self.query_one("#preview-summary", Static).update(summary)
            self._update_stacks_checkbox_label()
            self.query_one("#pr-host-label", Static).update(
                f"Pull Request on [bold]{escape(snap.repo_ctx.host.label)}[/bold] ({escape(snap.repo_ctx.branch)}):"
            )
            for item in rep.banned_files:
                table.add_row("FILE", item, "Migrate -> AGENTS.md")
            for item in rep.banned_dirs:
                table.add_row("DIR", f"{item}/", "Migrate + Remove")
            for item in rep.mcp_files:
                table.add_row("MCP", item, "Convert -> .codex/.agents")
            for m in rep.content_matches:
                table.add_row("CODE", f"{m.path}:{m.line_no}", f"{m.rule} (manual review)")
            for h in rep.history_hits:
                table.add_row("HISTORY", h.commit, f"{h.kind}: {h.detail}")

        elif snap.mode == "machine":
            removable = [t for t in snap.machine_traces if not _is_review_only_machine_trace(t)]
            review = [t for t in snap.machine_traces if _is_review_only_machine_trace(t)]
            self.query_one("#preview-summary", Static).update(
                f"[bold]Local Machine (~)[/bold]  ·  "
                f"Removable traces: {len(removable)} · Review-only: {len(review)}"
            )
            for t in removable:
                table.add_row("REMOVE", t, "Archive + Delete")
            for t in review:
                table.add_row("REVIEW", t, "Manual review only")

        elif snap.mode == "global":
            clean_hits = [r for r in snap.global_repos if not r.is_dirty]
            dirty_hits = [r for r in snap.global_repos if r.is_dirty]
            removable_m = [t for t in snap.machine_traces if not _is_review_only_machine_trace(t)]
            self.query_one("#preview-summary", Static).update(
                f"[bold]Global Sweep[/bold] ({escape(_shorten_path(snap.target))} + ~)  ·  "
                f"Scanned {snap.global_total_scanned} repo(s): {len(snap.global_repos)} with traces "
                f"({len(clean_hits)} clean, {len(dirty_hits)} dirty/skipped)  ·  "
                f"Machine traces: {len(removable_m)}"
            )
            glist = self.query_one("#global-repo-list", SelectionList)
            glist.clear_options()
            for hit in snap.global_repos:
                status = "dirty — skipped by default" if hit.is_dirty else f"{hit.host.label} · clean"
                glist.add_option(
                    (
                        f"{hit.rel_label}  ({hit.report.total_findings} hit(s) · {status})",
                        str(hit.path),
                        not hit.is_dirty,
                    )
                )
                table.add_row("REPO", hit.rel_label, f"{hit.report.total_findings} finding(s) ({status})")
            for t in removable_m:
                table.add_row("MACHINE", t, "Archive + Delete")

        self.query_one("#details-collapsible", Collapsible).title = (
            f"Inspect exact files & findings ({table.row_count} item(s))"
        )
        self._set_top_status("Preview ready — nothing changed yet")

    def _update_stacks_checkbox_label(self) -> None:
        label = ", ".join(self._selected_stacks) if self._selected_stacks else "universal CI + hooks only"
        self.query_one("#chk-repo-guards", Checkbox).label = f"Install ban guards ({label})"

    # ------------------------------------------------------------------
    # Plan Builder, Dry Run, Confirmation & Execution
    # ------------------------------------------------------------------

    def _build_plan(self, *, for_dry_run: bool) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if self._preview is None:
            return None
        snap = self._preview
        mode = snap.mode

        if mode in {"repo_pr", "repo_local"}:
            do_sweep = self.query_one("#chk-repo-sweep", Checkbox).value
            do_guards = self.query_one("#chk-repo-guards", Checkbox).value
            do_history = self.query_one("#chk-repo-history", Checkbox).value
            if mode == "repo_pr" and do_history:
                self.notify(
                    "History rewrite changes SHAs and cannot be combined with a normal PR. Run it in Repo Sweep (Local) separately.",
                    severity="warning",
                )
                return None

            pr_style_rs = self.query_one("#pr-style", RadioSet)
            phased = pr_style_rs.pressed_button is not None and pr_style_rs.pressed_button.id == "pr-phased"
            with_docs = self.query_one("#chk-pr-docs", Checkbox).value

            plan: dict[str, Any] = {
                "mode": mode,
                "target": snap.target,
                "do_sweep": do_sweep,
                "do_guards": do_guards,
                "stacks": list(self._selected_stacks),
                "do_history": do_history,
                "phased": phased,
                "with_docs": with_docs,
                "dirty_count": snap.repo_ctx.dirty_count,
            }
            if not for_dry_run and not self._validate_apply_plan(plan):
                return None
            lines: list[str] = []
            if do_sweep:
                lines.append("  • Migrate & sweep Claude configs (backup created first)")
            if do_history:
                if do_sweep:
                    lines.append("  • Commit migrated AGENTS.md/.agents/ locally, then [bold red]rewrite Git history[/bold red] (mirror backup, no force-push)")
                else:
                    lines.append("  • [bold red]Rewrite Git history[/bold red] (mirror backup, no force-push)")
            if do_guards:
                stk = ", ".join(self._selected_stacks) or "universal CI + hooks"
                lines.append(f"  • Install ban guards ({stk})")
            if mode == "repo_pr":
                if phased:
                    phase_parts = []
                    if do_sweep or with_docs:
                        phase_parts.append("Sweep & Statement")
                    if do_guards:
                        phase_parts.append("Ban Guards")
                    pr_desc = f"{len(phase_parts)} phased PR(s) ({' + '.join(phase_parts)})"
                else:
                    pr_desc = "1 mega-PR"
                lines.append(f"  • Push & open {pr_desc} on {escape(snap.repo_ctx.host.label)}")
            if not lines:
                self.notify("Select at least one action to run.", severity="warning")
                return None

            confirm_spec = {
                "title": "Are you sure you want to apply this sweep?",
                "target_line": _shorten_path(snap.target),
                "summary_lines": lines,
                "confirm_label": "Apply Sweep",
                "destructive": do_history,
                "confirm_phrase": f"REWRITE {snap.target.name}" if do_history else None,
            }
            return plan, confirm_spec

        if mode == "machine":
            include_apps = self.query_one("#chk-machine-apps", Checkbox).value
            removable = [t for t in snap.machine_traces if not _is_review_only_machine_trace(t)]
            if not for_dry_run and not removable:
                self.notify("No removable machine traces found.", severity="information")
                return None
            plan = {"mode": "machine", "include_apps": include_apps}
            lines = [
                f"  • Archive & remove {len(removable)} trace(s) under {escape(str(Path.home()))}",
                "  • Backup saved to ~/backups/kill-claude/",
            ]
            if include_apps:
                lines.append("  • [bold red]Remove /Applications/Claude.app (not archived)[/bold red]")
            confirm_spec = {
                "title": "Clean local machine (~) traces?",
                "target_line": str(Path.home()),
                "summary_lines": lines,
                "confirm_label": "Clean Machine",
                "destructive": True,
                "confirm_phrase": "DELETE MACHINE",
            }
            return plan, confirm_spec

        if mode == "global":
            glist = self.query_one("#global-repo-list", SelectionList)
            selected_paths = set(glist.selected)
            chosen_repos = [h for h in snap.global_repos if str(h.path) in selected_paths]
            do_repo = self.query_one("#chk-global-repo", Checkbox).value
            do_machine = self.query_one("#chk-global-machine", Checkbox).value
            include_apps = self.query_one("#chk-global-apps", Checkbox).value
            do_history = self.query_one("#chk-global-history", Checkbox).value
            do_pr = self.query_one("#chk-global-pr", Checkbox).value
            gprs = self.query_one("#global-pr-style", RadioSet)
            phased = gprs.pressed_button is not None and gprs.pressed_button.id == "gpr-phased"

            if do_pr and do_history:
                self.notify(
                    "History rewrite cannot be combined with opening PRs in Global Sweep. Run separately.",
                    severity="warning",
                )
                return None
            if not (do_repo and chosen_repos) and not do_machine:
                self.notify("Select at least one repository or local machine cleanup.", severity="warning")
                return None

            plan = {
                "mode": "global",
                "repos": chosen_repos if do_repo else [],
                "do_machine": do_machine,
                "include_apps": include_apps,
                "do_history": do_history,
                "do_pr": do_pr,
                "phased": phased,
            }
            if not for_dry_run and not self._validate_apply_plan(plan):
                return None
            lines = [
                f"  • Sweep & install guards on {len(plan['repos'])} selected repository(ies)",
                f"  • PRs: {'Open PR(s) per clean repo' if do_pr else 'Local changes only (no push/PR)'}",
                f"  • Local machine (~): {'Archive & clean' if do_machine else 'Untouched'}",
            ]
            if do_history:
                lines.append("  • [bold red]Rewrite Git history[/bold red] on clean repos (mirror backup first)")
            if include_apps and do_machine:
                lines.append("  • [bold red]Remove /Applications/Claude.app (not archived)[/bold red]")
            confirm_spec = {
                "title": "Execute Global Sweep?",
                "target_line": f"{_shorten_path(snap.target)} + {Path.home()}",
                "summary_lines": lines,
                "confirm_label": "Run Global Sweep",
                "destructive": True,
                "confirm_phrase": "SWEEP ALL",
            }
            return plan, confirm_spec

        return None

    def _validate_apply_plan(self, plan: dict[str, Any]) -> bool:
        """Shared fail-closed apply validator used by both Direct Run and Apply-from-Dry-Run."""
        mode = plan["mode"]
        if plan.get("do_history") and not has_git_filter_repo():
            self.notify("git-filter-repo is not installed (`brew install git-filter-repo`).", severity="error")
            return False
        if mode in {"repo_pr", "repo_local"}:
            target: Path = plan["target"]
            if mode == "repo_pr" and plan.get("do_history"):
                self.notify("History rewrite cannot be combined with opening a PR.", severity="warning")
                return False
            if mode == "repo_pr" or plan.get("do_history"):
                live_ctx = _inspect_repo_context(target)
                if not live_ctx.is_git_repo:
                    self.notify("Target is not a Git repository.", severity="error")
                    return False
                if live_ctx.dirty_count != 0:
                    msg = (
                        "Unable to verify Git working tree status."
                        if live_ctx.dirty_count < 0
                        else f"Working tree has {live_ctx.dirty_count} uncommitted change(s). Commit or stash first."
                    )
                    self.notify(msg, severity="warning")
                    return False
        return True

    def _start_dry_run(self) -> None:
        if self.busy:
            return
        built = self._build_plan(for_dry_run=True)
        if built is None:
            return
        plan, confirm_spec = built
        self._last_dry_run_plan = None
        self._last_dry_run_confirm = None

        self.step = 3
        self.query_one("#step-indicator", Static).update("Step 3 of 3 — Dry Run (Simulation)")
        self.query_one("#dry-run-banner", Static).remove_class("hidden")
        self.query_one("#btn-adjust-plan", Button).remove_class("hidden")
        apply_btn = self.query_one("#btn-apply-dry-run", Button)
        apply_btn.remove_class("hidden")
        apply_btn.disabled = True
        self.query_one("#btn-open-pr-url", Button).add_class("hidden")
        self.query_one("#btn-done", Button).variant = "default"

        log = self.query_one("#run-log", RichLog)
        log.clear()
        log.write("[bold yellow]Simulating plan (dry-run)... zero files will be modified.[/bold yellow]")
        op_id = self._begin_op(cancellable=True, mutating=False)
        ev = self._new_ro_cancel_event()
        self._set_top_status("Running dry-run simulation...")
        self._dry_run_worker(op_id, plan, confirm_spec, ev)

    @work(thread=True, exclusive=True, group="dryrun")
    def _dry_run_worker(
        self,
        op_id: int,
        plan: dict[str, Any],
        confirm_spec: dict[str, Any],
        cancel_ev: threading.Event,
    ) -> None:
        has_blockers = False
        try:
            mode = plan["mode"]
            if mode == "repo_pr":
                target: Path = plan["target"]
                if plan["phased"]:
                    results = open_phased_prs(
                        target,
                        with_sweep=plan["do_sweep"],
                        with_guards=plan["do_guards"],
                        stack_ids=plan["stacks"] if plan["do_guards"] else None,
                        with_docs=plan["with_docs"],
                        allow_dirty=True,
                        dry_run=True,
                    )
                    for idx, res in enumerate(results, start=1):
                        if cancel_ev.is_set():
                            raise ScanCancelledError("Cancelled")
                        if res.error:
                            has_blockers = True
                            self.call_from_thread(self._append_run_line, op_id, f"  [bold red]BLOCKER (Phase {idx}):[/bold red] {escape(res.error)}")
                            for w in res.warnings[:15]:
                                self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                        else:
                            self.call_from_thread(
                                self._append_run_line,
                                op_id,
                                f"\n[bold cyan]Phase {idx} PR ({escape(res.pr_host or 'Git')}):[/bold cyan] "
                                f"{escape(res.branch)} -> {escape(res.base_branch or 'main')}",
                            )
                            self.call_from_thread(self._append_run_line, op_id, f"  Title: {escape(res.pr_title)}")
                            for item in res.files_updated:
                                self.call_from_thread(self._append_run_line, op_id, f"    • {escape(item)}")
                            for w in res.warnings[:15]:
                                self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                else:
                    res = open_statement_pr(
                        target,
                        with_sweep=plan["do_sweep"],
                        with_guards=plan["do_guards"],
                        stack_ids=plan["stacks"] if plan["do_guards"] else None,
                        with_docs=plan["with_docs"],
                        allow_dirty=True,
                        dry_run=True,
                    )
                    if plan.get("dirty_count", 0) != 0:
                        has_blockers = True
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            "  [bold yellow]! Blocker:[/bold yellow] Working tree is dirty or unverified — commit/stash before applying a PR.",
                        )
                    if res.error:
                        has_blockers = True
                        self.call_from_thread(self._append_run_line, op_id, f"  [bold red]BLOCKER:[/bold red] {escape(res.error)}")
                        for w in res.warnings[:15]:
                            self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                    else:
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            f"\n[bold cyan]Mega-PR ({escape(res.pr_host or 'Git')}):[/bold cyan] "
                            f"{escape(res.branch)} -> {escape(res.base_branch or 'main')}",
                        )
                        self.call_from_thread(self._append_run_line, op_id, f"  Title: {escape(res.pr_title)}")
                        self.call_from_thread(self._append_run_line, op_id, f"  Queued changes ({len(res.files_updated)}):")
                        for item in res.files_updated:
                            self.call_from_thread(self._append_run_line, op_id, f"    • {escape(item)}")
                        for w in res.warnings[:15]:
                            self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")

            elif mode == "repo_local":
                target = plan["target"]
                if plan["do_history"]:
                    hres = rewrite_git_history(target, dry_run=True)
                    if hres.error:
                        self.call_from_thread(self._append_run_line, op_id, f"  [bold red]History blocker:[/bold red] {escape(hres.error)}")
                    else:
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            f"\n[bold cyan]History rewrite (dry-run, runs first):[/bold cyan] {hres.hits_before} historical hit(s) would be rewritten.",
                        )
                if plan["do_sweep"]:
                    sw = sweep_repo(target, migrate=True, dry_run=True)
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"\n[bold cyan]Repo sweep (dry-run):[/bold cyan] {len(sw.migrated)} migrate, {len(sw.removed)} remove, {len(sw.warnings)} warning(s)",
                    )
                    for m in sw.migrated:
                        self.call_from_thread(self._append_run_line, op_id, f"  [green]MIGRATE[/green] {escape(m)}")
                    for r in sw.removed:
                        self.call_from_thread(self._append_run_line, op_id, f"  [red]REMOVE [/red] {escape(r)}")
                    for w in sw.warnings[:15]:
                        self.call_from_thread(self._append_run_line, op_id, f"  [yellow]WARN   [/yellow] {escape(w)}")
                if plan["do_guards"]:
                    gr = install_guards(target, stack_ids=plan["stacks"], dry_run=True, activate_githooks=True)
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"\n[bold cyan]Guards (dry-run):[/bold cyan] {len(gr.files_written)} file(s), {len(gr.skipped_conflicts)} conflict(s)",
                    )
                    for f in gr.files_written:
                        self.call_from_thread(self._append_run_line, op_id, f"  [green]WRITE  [/green] {escape(f)}")
                    for c in gr.skipped_conflicts:
                        self.call_from_thread(self._append_run_line, op_id, f"  [yellow]SKIP   [/yellow] {escape(c)}")

            elif mode == "machine":
                msw = sweep_machine(dry_run=True, include_apps=plan["include_apps"])
                self.call_from_thread(
                    self._append_run_line,
                    op_id,
                    f"\n[bold cyan]Machine cleanup (dry-run):[/bold cyan] {len(msw.removed)} removable, {len(msw.warnings)} warning(s)",
                )
                for r in msw.removed:
                    self.call_from_thread(self._append_run_line, op_id, f"  [red]REMOVE[/red] {escape(r)}")
                for w in msw.warnings:
                    self.call_from_thread(self._append_run_line, op_id, f"  [yellow]WARN  [/yellow] {escape(w)}")

            elif mode == "global":
                for hit in plan["repos"]:
                    if cancel_ev.is_set():
                        raise ScanCancelledError("Cancelled")
                    rpath = hit.path
                    live = _inspect_repo_context(rpath, cancel_event=cancel_ev)
                    self.call_from_thread(self._append_run_line, op_id, f"\n[bold cyan]{escape(hit.rel_label)}[/bold cyan]")
                    if live.dirty_count != 0:
                        self.call_from_thread(self._append_run_line, op_id, "  [yellow]! Would skip (working tree is dirty or unverified)[/yellow]")
                        continue
                    if plan["do_pr"]:
                        if plan["phased"]:
                            for idx, res in enumerate(open_phased_prs(rpath, stack_ids=hit.stacks, dry_run=True), start=1):
                                if res.error:
                                    self.call_from_thread(self._append_run_line, op_id, f"  [red]BLOCKER Phase {idx}:[/red] {escape(res.error)}")
                                else:
                                    self.call_from_thread(self._append_run_line, op_id, f"  [green]WOULD OPEN Phase {idx}:[/green] {escape(res.branch)} ({len(res.files_updated)} change(s))")
                        else:
                            res = open_statement_pr(rpath, with_sweep=True, with_guards=True, stack_ids=hit.stacks, dry_run=True)
                            if res.error:
                                self.call_from_thread(self._append_run_line, op_id, f"  [red]BLOCKER:[/red] {escape(res.error)}")
                            else:
                                self.call_from_thread(self._append_run_line, op_id, f"  [green]WOULD OPEN PR:[/green] {escape(res.branch)} ({len(res.files_updated)} change(s))")
                    else:
                        if plan["do_history"]:
                            hres = rewrite_git_history(rpath, dry_run=True)
                            self.call_from_thread(
                                self._append_run_line,
                                op_id,
                                f"  [magenta]HISTORY:[/magenta] {hres.hits_before} historical hit(s)" if not hres.error else f"  [red]HISTORY BLOCKER:[/red] {escape(hres.error)}",
                            )
                        sw = sweep_repo(rpath, migrate=True, dry_run=True)
                        gr = install_guards(rpath, stack_ids=hit.stacks, dry_run=True, activate_githooks=True)
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            f"  [green]WOULD SWEEP:[/green] {len(sw.migrated)} migrate, {len(sw.removed)} remove, {len(gr.files_written)} guards",
                        )
                if plan["do_machine"]:
                    msw = sweep_machine(dry_run=True, include_apps=plan["include_apps"])
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"\n[bold cyan]Local Machine (~) (dry-run):[/bold cyan] {len(msw.removed)} trace(s) would be archived & removed",
                    )
                    for r in msw.removed:
                        self.call_from_thread(self._append_run_line, op_id, f"  [red]REMOVE[/red] {escape(r)}")

            self.call_from_thread(self._on_dry_run_done, op_id, plan, confirm_spec, has_blockers)
        except ScanCancelledError:
            self.call_from_thread(self._finish_op, op_id)
        except Exception as exc:
            self.call_from_thread(self._on_error, op_id, f"Dry-run failed: {exc}")
        finally:
            self._release_cancel_event(cancel_ev)

    def _on_dry_run_done(
        self,
        op_id: int,
        plan: dict[str, Any],
        confirm_spec: dict[str, Any],
        has_blockers: bool,
    ) -> None:
        if not self._finish_op(op_id):
            return
        if has_blockers:
            self._last_dry_run_plan = None
            self._last_dry_run_confirm = None
            self.query_one("#btn-apply-dry-run", Button).disabled = True
            self.query_one("#run-log", RichLog).write(
                "\n[bold red]Dry run detected blocker(s) — zero files modified.[/bold red] "
                "Resolve the blocker(s) above or click [bold]<- Adjust Plan[/bold]."
            )
            self._set_top_status("! Dry run found blocker(s)")
            return
        self._last_dry_run_plan = plan
        self._last_dry_run_confirm = confirm_spec
        self.query_one("#btn-apply-dry-run", Button).disabled = False
        self.query_one("#run-log", RichLog).write(
            "\n[bold yellow]Dry run complete — zero files modified.[/bold yellow] "
            "Click [bold]Apply This Plan...[/bold] to execute, or [bold]<- Adjust Plan[/bold] to change options."
        )
        self._set_top_status("✓ Dry run complete — no changes made")

    def _confirm_and_run(self) -> None:
        if self.busy:
            return
        built = self._build_plan(for_dry_run=False)
        if built is None:
            return
        plan, confirm_spec = built
        self._open_confirm_modal(plan, confirm_spec)

    def _confirm_last_dry_run(self) -> None:
        if self.busy or self._last_dry_run_plan is None or self._last_dry_run_confirm is None:
            return
        if not self._validate_apply_plan(self._last_dry_run_plan):
            return
        self._open_confirm_modal(self._last_dry_run_plan, self._last_dry_run_confirm)

    def _open_confirm_modal(self, plan: dict[str, Any], confirm_spec: dict[str, Any]) -> None:
        self.push_screen(
            ConfirmModal(
                title=confirm_spec["title"],
                target_line=confirm_spec["target_line"],
                summary_lines=confirm_spec["summary_lines"],
                confirm_label=confirm_spec["confirm_label"],
                destructive=confirm_spec["destructive"],
                confirm_phrase=confirm_spec["confirm_phrase"],
            ),
            lambda ok: self._execute_plan(ok, plan),
        )

    def _execute_plan(self, confirmed: bool | None, plan: dict[str, Any]) -> None:
        if not confirmed:
            self._set_top_status("Cancelled — no changes made")
            return
        self.step = 3
        self.query_one("#step-indicator", Static).update("Step 3 of 3 — Running & Done")
        self.query_one("#dry-run-banner", Static).add_class("hidden")
        self.query_one("#btn-adjust-plan", Button).add_class("hidden")
        self.query_one("#btn-apply-dry-run", Button).add_class("hidden")
        self.query_one("#btn-done", Button).variant = "primary"
        self._last_pr_urls = []
        self.query_one("#btn-open-pr-url", Button).add_class("hidden")
        log = self.query_one("#run-log", RichLog)
        log.clear()
        log.write("[bold cyan]Starting sweep...[/bold cyan]")
        op_id = self._begin_op(cancellable=False, mutating=True)
        self._set_top_status("Applying changes...")
        self._execute_worker(op_id, plan)

    def _append_run_line(self, op_id: int, line: str) -> None:
        if self.is_mounted and self._active_op_id == op_id:
            self.query_one("#run-log", RichLog).write(line)

    @work(thread=True, exclusive=True, group="exec")
    def _execute_worker(self, op_id: int, plan: dict[str, Any]) -> None:
        pr_urls: list[str] = []
        try:
            mode = plan["mode"]
            if mode == "repo_pr":
                target: Path = plan["target"]
                if plan["phased"]:
                    self.call_from_thread(self._append_run_line, op_id, "Opening phased PRs...")
                    results = open_phased_prs(
                        target,
                        with_sweep=plan["do_sweep"],
                        with_guards=plan["do_guards"],
                        stack_ids=plan["stacks"] if plan["do_guards"] else None,
                        with_docs=plan["with_docs"],
                        dry_run=False,
                    )
                    for idx, res in enumerate(results, start=1):
                        if res.error:
                            self.call_from_thread(self._append_run_line, op_id, f"  [bold red]✗ Phase {idx}:[/bold red] {escape(res.error)}")
                        elif res.pr_url:
                            self.call_from_thread(
                                self._append_run_line,
                                op_id,
                                f"  [bold green]✓ Phase {idx} PR ({escape(res.pr_host or 'Git')}):[/bold green] {escape(res.pr_url)}",
                            )
                            pr_urls.append(res.pr_url)
                        else:
                            manual = res.pr_manual_url or res.branch
                            self.call_from_thread(
                                self._append_run_line,
                                op_id,
                                f"  [bold yellow]→ Phase {idx} pushed ({escape(res.pr_host or 'Git')}):[/bold yellow] {escape(manual)}",
                            )
                            if res.pr_manual_url:
                                pr_urls.append(res.pr_manual_url)
                        for w in res.warnings:
                            self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                else:
                    self.call_from_thread(self._append_run_line, op_id, "Creating mega-PR...")
                    res = open_statement_pr(
                        target,
                        with_sweep=plan["do_sweep"],
                        with_guards=plan["do_guards"],
                        stack_ids=plan["stacks"] if plan["do_guards"] else None,
                        with_docs=plan["with_docs"],
                        dry_run=False,
                    )
                    if res.error:
                        self.call_from_thread(self._append_run_line, op_id, f"  [bold red]✗ PR failed:[/bold red] {escape(res.error)}")
                    elif res.pr_url:
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            f"  [bold green]✓ PR created ({escape(res.pr_host or 'Git')}):[/bold green] {escape(res.pr_url)}",
                        )
                        pr_urls.append(res.pr_url)
                    else:
                        manual = res.pr_manual_url or res.branch
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            f"  [bold yellow]→ Branch pushed ({escape(res.pr_host or 'Git')}):[/bold yellow] {escape(manual)}",
                        )
                        if res.pr_manual_url:
                            pr_urls.append(res.pr_manual_url)
                    for w in res.warnings:
                        self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")

            elif mode == "repo_local":
                target = plan["target"]
                history_ready = True
                if plan["do_history"]:
                    live = _inspect_repo_context(target)
                    if live.dirty_count != 0:
                        history_ready = False
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            "  [bold red]✗ History skipped:[/bold red] working tree is dirty or unverified.",
                        )
                if plan["do_sweep"]:
                    sw = sweep_repo(target, migrate=True, dry_run=False)
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"  [bold green]✓ Swept repo:[/bold green] {len(sw.migrated)} migrated, {len(sw.removed)} removed",
                    )
                    if sw.backup_archive:
                        self.call_from_thread(self._append_run_line, op_id, f"    Backup: {escape(str(sw.backup_archive))}")
                    for w in sw.warnings[:10]:
                        self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                if plan["do_history"] and history_ready:
                    # Commit migrated AGENTS.md/.agents/ locally before git-filter-repo so migrated files survive history purge.
                    if plan["do_sweep"]:
                        st_chk = _run_cancellable(["git", "-C", str(target), "status", "--porcelain"], text=True)
                        if st_chk.returncode == 0 and st_chk.stdout.strip():
                            _run_cancellable(["git", "-C", str(target), "add", "-A"], text=True)
                            cmt = _run_cancellable(
                                ["git", "-C", str(target), "commit", "--no-verify", "-m", "chore(declaude): migrate Claude configs to AGENTS.md"],
                                text=True,
                            )
                            if cmt.returncode != 0:
                                history_ready = False
                                self.call_from_thread(
                                    self._append_run_line,
                                    op_id,
                                    f"  [bold red]✗ Pre-rewrite commit failed:[/bold red] {escape(cmt.stderr.strip())}",
                                )
                    if history_ready:
                        hres = rewrite_git_history(target, dry_run=False)
                        if hres.error:
                            self.call_from_thread(self._append_run_line, op_id, f"  [bold red]✗ History:[/bold red] {escape(hres.error)}")
                        else:
                            self.call_from_thread(
                                self._append_run_line,
                                op_id,
                                f"  [bold green]✓ History rewritten:[/bold green] {hres.hits_before} -> {hres.hits_after} (mirror: {escape(str(hres.backup_mirror))})",
                            )
                if plan["do_guards"]:
                    gr = install_guards(target, stack_ids=plan["stacks"], dry_run=False, activate_githooks=True)
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"  [bold green]✓ Installed guards:[/bold green] {len(gr.files_written)} file(s), {len(gr.skipped_conflicts)} conflict(s)",
                    )
                vres = verify_repo(target)
                if vres.ok:
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"  [bold green]✓ Verified artifacts:[/bold green] {len(vres.passed)}/{len(vres.checked)} valid (0 errors, {len(vres.warnings)} warning(s))",
                    )
                else:
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"  [bold red]! Verification found {len(vres.errors)} error(s):[/bold red]",
                    )
                    for err in vres.errors[:10]:
                        self.call_from_thread(self._append_run_line, op_id, f"    [red]• {escape(err)}[/red]")

            elif mode == "machine":
                msw = sweep_machine(dry_run=False, include_apps=plan["include_apps"])
                self.call_from_thread(
                    self._append_run_line,
                    op_id,
                    f"  [bold green]✓ Machine cleaned:[/bold green] {len(msw.removed)} removed (backup: {escape(str(msw.backup_archive))})",
                )
                for w in msw.warnings:
                    self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")

            elif mode == "global":
                for hit in plan["repos"]:
                    rpath = hit.path
                    live = _inspect_repo_context(rpath)
                    self.call_from_thread(self._append_run_line, op_id, f"\n[bold cyan]{escape(hit.rel_label)}[/bold cyan]")
                    if live.dirty_count != 0:
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            "  [yellow]! Skipped (repository became dirty or status could not be verified)[/yellow]",
                        )
                        continue
                    if plan["do_pr"]:
                        if plan["phased"]:
                            for idx, res in enumerate(open_phased_prs(rpath, stack_ids=hit.stacks, dry_run=False), start=1):
                                if res.error:
                                    self.call_from_thread(self._append_run_line, op_id, f"  [red]✗ Phase {idx}:[/red] {escape(res.error)}")
                                elif res.pr_url:
                                    self.call_from_thread(self._append_run_line, op_id, f"  [green]✓ Phase {idx} PR:[/green] {escape(res.pr_url)}")
                                    pr_urls.append(res.pr_url)
                                else:
                                    manual = res.pr_manual_url or res.branch
                                    self.call_from_thread(self._append_run_line, op_id, f"  [yellow]→ Phase {idx} pushed:[/yellow] {escape(manual)}")
                                    if res.pr_manual_url:
                                        pr_urls.append(res.pr_manual_url)
                                for w in res.warnings:
                                    self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                        else:
                            res = open_statement_pr(rpath, with_sweep=True, with_guards=True, stack_ids=hit.stacks, dry_run=False)
                            if res.error:
                                self.call_from_thread(self._append_run_line, op_id, f"  [red]✗ PR:[/red] {escape(res.error)}")
                            elif res.pr_url:
                                self.call_from_thread(self._append_run_line, op_id, f"  [green]✓ PR:[/green] {escape(res.pr_url)}")
                                pr_urls.append(res.pr_url)
                            else:
                                manual = res.pr_manual_url or res.branch
                                self.call_from_thread(self._append_run_line, op_id, f"  [yellow]→ Pushed:[/yellow] {escape(manual)}")
                                if res.pr_manual_url:
                                    pr_urls.append(res.pr_manual_url)
                            for w in res.warnings:
                                self.call_from_thread(self._append_run_line, op_id, f"    [yellow]! {escape(w)}[/yellow]")
                    else:
                        sw = sweep_repo(rpath, migrate=True, dry_run=False)
                        if plan["do_history"]:
                            st_chk = _run_cancellable(["git", "-C", str(rpath), "status", "--porcelain"], text=True)
                            hist_ok = True
                            if st_chk.returncode == 0 and st_chk.stdout.strip():
                                _run_cancellable(["git", "-C", str(rpath), "add", "-A"], text=True)
                                cmt = _run_cancellable(
                                    ["git", "-C", str(rpath), "commit", "--no-verify", "-m", "chore(declaude): migrate Claude configs to AGENTS.md"],
                                    text=True,
                                )
                                hist_ok = cmt.returncode == 0
                            if hist_ok:
                                hres = rewrite_git_history(rpath, dry_run=False)
                                if hres.error:
                                    self.call_from_thread(self._append_run_line, op_id, f"  [red]✗ History:[/red] {escape(hres.error)}")
                                else:
                                    self.call_from_thread(self._append_run_line, op_id, f"  [green]✓ History:[/green] {hres.hits_before} -> {hres.hits_after}")
                            else:
                                self.call_from_thread(self._append_run_line, op_id, "  [red]✗ History skipped (pre-rewrite commit failed)[/red]")
                        gr = install_guards(rpath, stack_ids=hit.stacks, dry_run=False, activate_githooks=True)
                        self.call_from_thread(
                            self._append_run_line,
                            op_id,
                            f"  [green]✓ Local sweep:[/green] {len(sw.migrated)} migrated, {len(sw.removed)} removed, {len(gr.files_written)} guards",
                        )

                if plan["do_machine"]:
                    self.call_from_thread(self._append_run_line, op_id, "\n[bold cyan]Local Machine (~)[/bold cyan]")
                    msw = sweep_machine(dry_run=False, include_apps=plan["include_apps"])
                    self.call_from_thread(
                        self._append_run_line,
                        op_id,
                        f"  [green]✓ Machine cleaned:[/green] {len(msw.removed)} removed (backup: {escape(str(msw.backup_archive))})",
                    )

            self.call_from_thread(self._on_execute_done, op_id, pr_urls)
        except Exception as exc:
            self.call_from_thread(self._on_error, op_id, f"Execution failed: {exc}")

    def _on_execute_done(self, op_id: int, pr_urls: list[str]) -> None:
        if not self._finish_op(op_id):
            return
        self._last_pr_urls = pr_urls
        if pr_urls:
            self.query_one("#btn-open-pr-url", Button).remove_class("hidden")
        self.query_one("#run-log", RichLog).write("\n[bold green]All done.[/bold green]")
        self._set_top_status("✓ Complete")

    def _on_error(self, op_id: int, message: str) -> None:
        if not self._finish_op(op_id):
            return
        self._last_dry_run_plan = None
        self._last_dry_run_confirm = None
        self._set_top_status(f"Error: {message}")
        self.notify(message, severity="error")
        if self.step == 3:
            self.query_one("#btn-apply-dry-run", Button).disabled = True
            self.query_one("#run-log", RichLog).write(f"[bold red]ERROR:[/bold red] {escape(message)}")

    # ------------------------------------------------------------------
    # Button router
    # ------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-open-readme":
            webbrowser.open(README_URL)
            self.notify("Opened README in browser", severity="information")
        elif bid == "btn-change-target":
            self.action_pick_target()
        elif bid in {"btn-step1-quit", "btn-done"}:
            self.action_request_quit()
        elif bid == "btn-scan-preview":
            self._start_preview()
        elif bid == "btn-step2-back":
            self.step = 1
        elif bid == "btn-edit-stacks" and self._preview is not None:
            self.push_screen(
                StackPickerModal(self._preview.detected_stacks, self._selected_stacks),
                self._on_stacks_edited,
            )
        elif bid == "btn-dry-run":
            self._start_dry_run()
        elif bid == "btn-adjust-plan":
            self.step = 2
        elif bid == "btn-apply-dry-run":
            self._confirm_last_dry_run()
        elif bid == "btn-run-sweep":
            self._confirm_and_run()
        elif bid == "btn-open-pr-url" and self._last_pr_urls:
            for url in self._last_pr_urls:
                webbrowser.open(url)
            self.notify(f"Opened {len(self._last_pr_urls)} PR URL(s) in browser", severity="information")
        elif bid == "btn-start-over":
            self.step = 1
            self._start_context_inspection(self.target_dir)

    def _on_stacks_edited(self, selected: list[str] | None) -> None:
        if selected is not None:
            self._selected_stacks = selected
            self._update_stacks_checkbox_label()


def run_tui(target_dir: Path) -> None:
    """Run the 3-step kill-claude wizard with clean Ctrl+C / SIGINT shutdown."""
    app = KillClaudeApp(target_dir)
    try:
        app.run()
    except KeyboardInterrupt:
        app.cancel_read_only_work()
        sys.stderr.write("Interrupted.\n")
        sys.exit(130)
    finally:
        app.cancel_read_only_work()
