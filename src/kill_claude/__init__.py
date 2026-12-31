"""kill-claude: Migrate Claude/Anthropic configs to AGENTS.md and enforce CI/hook guardrails."""

from __future__ import annotations

from kill_claude.guards.registry import (
    TOP_20_STACKS,
    GuardInstallResult,
    StackGuard,
    detect_stacks,
    install_guards,
)
from kill_claude.history import HistoryRewriteResult, has_git_filter_repo, rewrite_git_history
from kill_claude.pr import (
    StatementPRResult,
    open_statement_pr,
    render_statement,
    update_statement_docs,
)
from kill_claude.scanner import (
    ContentMatch,
    HistoryHit,
    ScanReport,
    scan_git_history,
    scan_machine,
    scan_repo,
)
from kill_claude.sweeper import SweepResult, sweep_machine, sweep_repo

__version__ = "0.4.0"

__all__ = [
    "__version__",
    "ContentMatch",
    "GuardInstallResult",
    "HistoryHit",
    "HistoryRewriteResult",
    "ScanReport",
    "StackGuard",
    "StatementPRResult",
    "SweepResult",
    "TOP_20_STACKS",
    "detect_stacks",
    "has_git_filter_repo",
    "install_guards",
    "open_statement_pr",
    "render_statement",
    "rewrite_git_history",
    "scan_git_history",
    "scan_machine",
    "scan_repo",
    "sweep_machine",
    "sweep_repo",
    "update_statement_docs",
]
