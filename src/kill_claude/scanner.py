"""Read-only scanners for repos, git history, and local machine traces."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kill_claude.guards import TOP_20_STACKS, generate_universal_guards
from kill_claude.patterns import (
    BANNED_COMMIT_CHECK_RE,
    BANNED_CONTENT_PATTERNS,
    BANNED_DIRNAMES,
    BANNED_FILENAMES,
    HISTORY_BANNED_PATH_REGEX,
    MACHINE_TRACE_PATHS,
    PRUNE_DIRS,
)


class ScanCancelledError(Exception):
    """Raised when a read-only scan is cancelled cooperatively."""


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ScanCancelledError("Scan cancelled")


def _run_cancellable(
    cmd: list[str],
    *,
    cancel_event: threading.Event | None = None,
    text: bool = False,
    errors: str | None = None,
) -> subprocess.CompletedProcess[Any]:
    if cancel_event is None:
        kwargs: dict[str, Any] = {"capture_output": True, "check": False}
        if text:
            kwargs["text"] = True
            if errors is not None:
                kwargs["errors"] = errors
        return subprocess.run(cmd, **kwargs)

    _check_cancelled(cancel_event)
    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if text:
        popen_kwargs["text"] = True
        if errors is not None:
            popen_kwargs["errors"] = errors
    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        while True:
            _check_cancelled(cancel_event)
            try:
                stdout, stderr = proc.communicate(timeout=0.05)
                return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=0.5)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        raise


@dataclass
class ContentMatch:
    path: str
    line_no: int
    rule: str
    snippet: str


@dataclass
class HistoryHit:
    commit: str
    kind: str  # "commit_message" | "banned_path"
    detail: str


@dataclass
class ScanReport:
    root: Path
    banned_files: list[str] = field(default_factory=list)
    banned_dirs: list[str] = field(default_factory=list)
    mcp_files: list[str] = field(default_factory=list)
    reverse_symlinks: list[str] = field(default_factory=list)
    content_matches: list[ContentMatch] = field(default_factory=list)
    informational_matches: list[ContentMatch] = field(default_factory=list)
    history_hits: list[HistoryHit] = field(default_factory=list)
    machine_traces: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return not (
            self.banned_files
            or self.banned_dirs
            or self.mcp_files
            or self.reverse_symlinks
            or self.content_matches
            or self.history_hits
            or self.machine_traces
            or self.errors
        )

    @property
    def total_findings(self) -> int:
        return (
            len(self.banned_files)
            + len(self.banned_dirs)
            + len(self.mcp_files)
            + len(self.reverse_symlinks)
            + len(self.content_matches)
            + len(self.history_hits)
            + len(self.machine_traces)
        )


TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".go", ".rs", ".java", ".kt", ".kts", ".cs", ".fs", ".rb", ".php",
    ".swift", ".ex", ".exs", ".c", ".cc", ".cpp", ".h", ".hpp", ".dart",
    ".sh", ".bash", ".zsh", ".tf", ".tfvars", ".hcl", ".yml", ".yaml",
    ".json", ".toml", ".xml", ".gradle", ".props", ".csproj", ".gemspec",
    ".md", ".mdx", ".rst", ".adoc", ".txt", ".env", ".example", ".dockerfile",
})

TEXT_FILENAMES: frozenset[str] = frozenset({
    "dockerfile", "makefile", "gemfile", "rakefile", "cmakelists.txt",
    "package.json", "pyproject.toml", "cargo.toml", "go.mod", "pom.xml",
    "pipfile", "pipfile.lock",
    ".gitignore", "go.sum", "readme", "license", "copying", "notice",
    "changelog", "contributing", "security", "code_of_conduct",
    "composer.json", "pubspec.yaml", "mix.exs", "package.swift",
})


DOC_PROSE_EXTENSIONS: frozenset[str] = frozenset({".md", ".mdx", ".rst", ".adoc"})
DOC_PROSE_PREFIXES: tuple[str, ...] = ("readme", "changelog", "license", "copying", "notice", "contributing")
AGENT_DOC_FILENAMES: frozenset[str] = frozenset({"agents.md", "agents.override.md", "gemini.md", "skill.md"})


def _is_informational_doc(path: Path) -> bool:
    """Return True for prose documentation files where bare Claude/Anthropic mentions are informational."""
    name_l = path.name.lower()
    if name_l in AGENT_DOC_FILENAMES:
        return False
    suffix_l = path.suffix.lower()
    if suffix_l in DOC_PROSE_EXTENSIONS:
        return True
    if suffix_l in {"", ".txt"} and name_l.startswith(DOC_PROSE_PREFIXES):
        return True
    return False


def _is_scannable_text(path: Path) -> bool:
    name_l = path.name.lower()
    suffix_l = path.suffix.lower()
    if name_l.startswith((".env", "requirements")) or name_l.endswith(".lock") or name_l in TEXT_FILENAMES:
        return True
    if suffix_l in {"", ".txt"} and name_l.startswith(DOC_PROSE_PREFIXES):
        return True
    if suffix_l in TEXT_EXTENSIONS:
        return True
    return False


def scan_repo(
    root: Path,
    *,
    include_history: bool = True,
    max_file_bytes: int = 512_000,
    cancel_event: threading.Event | None = None,
) -> ScanReport:
    """Scan a repository directory (read-only) for Claude/Anthropic traces."""
    _check_cancelled(cancel_event)
    root = root.resolve()
    report = ScanReport(root=root)
    generated = {name: content for name, (content, _) in generate_universal_guards().items()}
    generated.update({guard.output_path: guard.content for guard in TOP_20_STACKS})

    if not root.is_dir():
        report.errors.append("Scan root is not a directory")
        return report

    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda exc: report.errors.append(str(exc))):
        _check_cancelled(cancel_event)
        p = Path(dirpath)
        if include_history and (p / ".git").exists():
            hits = scan_git_history(p, errors=report.errors, cancel_event=cancel_event)
            for hit in hits:
                if p != root:
                    hit.detail = f"{p.relative_to(root)}: {hit.detail}"
                report.history_hits.append(hit)

        # Record banned directories before pruning them
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in PRUNE_DIRS:
                continue
            if d.lower() in BANNED_DIRNAMES:
                report.banned_dirs.append(str((p / d).relative_to(root)))
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            _check_cancelled(cancel_event)
            fpath = p / fname
            rel = str(fpath.relative_to(root))
            fl = fname.lower()

            if fl == "agents.md" and fpath.is_symlink():
                tgt = os.readlink(fpath)
                if "claude" in tgt.lower():
                    report.reverse_symlinks.append(f"{rel} -> {tgt}")

            if fl in BANNED_FILENAMES:
                report.banned_files.append(rel)
                continue

            if fl == ".mcp.json":
                report.mcp_files.append(rel)
                continue

            if fpath.is_symlink() or not fpath.is_file():
                continue

            if not _is_scannable_text(fpath):
                continue

            try:
                if fpath.stat().st_size > max_file_bytes:
                    report.errors.append(f"Skipped oversized file: {rel}")
                    continue
                text = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                report.errors.append(f"Unable to read: {rel}")
                continue

            # Only exact copies of generated policy files are exempt.
            if generated.get(rel) == text:
                continue

            for idx, line in enumerate(text.splitlines(), start=1):
                if (fpath.name.lower().startswith("requirements") or fpath.name.lower() in
                        {"pyproject.toml", "uv.lock", "poetry.lock", "pipfile", "pipfile.lock"}):
                    if re.search(r'(?i)(?:^\s*|["\'])(?:anthropic|claude-agent-sdk|langchain-anthropic)(?:["\']|[<>=!~;\[\s]|$)', line):
                        report.content_matches.append(ContentMatch(rel, idx, "anthropic_py_dependency", "<REDACTED source content>"))

                for rule_name, regex in BANNED_CONTENT_PATTERNS:
                    if regex.search(line):
                        snippet = "<REDACTED source content>"
                        match = ContentMatch(path=rel, line_no=idx, rule=rule_name, snippet=snippet)
                        if rule_name == "claude_reference" and _is_informational_doc(fpath):
                            report.informational_matches.append(match)
                        else:
                            report.content_matches.append(match)


    return report


def scan_git_history(
    root: Path,
    max_commits: int | None = None,
    *,
    errors: list[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[HistoryHit]:
    """Inspect git history for Claude commit trailers and historical banned paths."""
    _check_cancelled(cancel_event)
    hits: list[HistoryHit] = []
    if not (root / ".git").exists():
        return hits

    refs = _run_cancellable(
        ["git", "-C", str(root), "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads/claude/"],
        cancel_event=cancel_event,
        text=True,
        errors="replace",
    )
    if refs.returncode and errors is not None:
        errors.append("Unable to inspect branch names")
    for line in refs.stdout.splitlines():
        sha, _, branch = line.partition(" ")
        hits.append(HistoryHit(commit=sha[:10], kind="branch", detail=branch))

    # 1. Commit messages mentioning Claude co-authorship / generation
    proc = _run_cancellable(
        ["git", "-C", str(root), "log", "--all", *([f"-n{max_commits}"] if max_commits is not None else []), "--format=%H%x1f%an%x1f%cn%x1f%B%x1e"],
        cancel_event=cancel_event,
        text=True,
        errors="replace",
    )
    if proc.returncode == 0:
        for record in proc.stdout.split("\x1e"):
            _check_cancelled(cancel_event)
            record = record.strip()
            if not record or "\x1f" not in record:
                continue
            fields = record.split("\x1f", 3)
            if len(fields) != 4:
                continue
            sha, author, committer, msg = fields
            if "claude[bot]" in (author.lower(), committer.lower()):
                hits.append(HistoryHit(commit=sha[:10], kind="bot_identity", detail="Claude bot identity"))
            m = BANNED_COMMIT_CHECK_RE.search(msg)
            if m:
                hits.append(HistoryHit(commit=sha[:10], kind="commit_message", detail="Matched prohibited attribution"))

    elif errors is not None:
        errors.append("Unable to inspect Git commit history")

    # Git performs the diff search locally. Return only commit identifiers.
    # 1a. Unconditional API key check across ALL paths (generated guard files only hold regexes, never real keys).
    seen_content_oids: set[str] = set()
    key_content = _run_cancellable(
        ["git", "-C", str(root), "log", "--all", "--format=%H", "--no-ext-diff",
         "--no-textconv", "--diff-filter=AM", "-G",
         r"sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}"],
        cancel_event=cancel_event,
    )
    if key_content.returncode and errors is not None:
        errors.append("Unable to inspect historical credentials")
    for oid in key_content.stdout.decode("ascii", errors="replace").splitlines():
        if oid and oid not in seen_content_oids:
            seen_content_oids.add(oid)
            hits.append(HistoryHit(commit=oid[:10], kind="historical_content",
                                   detail="Review historical credential, workflow or endpoint reference"))

    # 1b. Non-key workflow/endpoint/env references (exclude only exact managed guard paths, not arbitrary .githooks/*).
    content = _run_cancellable(
        ["git", "-C", str(root), "log", "--all", "--format=%H", "--no-ext-diff",
         "--no-textconv", "--diff-filter=AM", "-G",
         r"(^|[^[:alnum:]_])(ANTHROPIC|CLAUDE)_[A-Z0-9_]+|anthropics/claude-code-(base-)?action|api\.anthropic\.com",
         "--", ":!.kill-claude/*", ":!.githooks/pre-commit", ":!.githooks/commit-msg",
         ":!.github/workflows/block-anthropic.yml", ":!.gitlab/ci/block-anthropic.yml"],
        cancel_event=cancel_event,
    )
    if content.returncode and errors is not None:
        errors.append("Unable to inspect historical content")
    for oid in content.stdout.decode("ascii", errors="replace").splitlines():
        if oid and oid not in seen_content_oids:
            seen_content_oids.add(oid)
            hits.append(HistoryHit(commit=oid[:10], kind="historical_content",
                                   detail="Review historical credential, workflow or endpoint reference"))

    # 2. Historical paths matching CLAUDE.md / .claude / .claude-plugin
    proc_p = _run_cancellable(
        [
            "git", "-C", str(root), "log", "--all", "--diff-filter=A", "--no-renames",
            "--name-only", "-z", "--format=%x00%H", "--",
            ":(icase,glob)**/CLAUDE.md", ":(icase,glob)**/CLAUDE.local.md",
            ":(icase,glob)**/.claudeignore", ":(icase,glob)**/.claude/**",
            ":(icase,glob)**/.claude-plugin/**",
        ],
        cancel_event=cancel_event,
    )
    if proc_p.returncode == 0:
        # With -z and a leading NUL in the format, only commits have a double delimiter.
        for record in os.fsdecode(proc_p.stdout).removeprefix("\0").split("\0\0"):
            sha, _, paths = record.partition("\0")
            for path in paths.removeprefix("\n").split("\0"):
                if path and re.search(HISTORY_BANNED_PATH_REGEX, path):
                    hits.append(HistoryHit(commit=sha[:10], kind="banned_path", detail=path))

    elif errors is not None:
        errors.append("Unable to inspect Git historical paths")
    return hits


def scan_machine(
    home_override: Path | None = None,
    *,
    cancel_event: threading.Event | None = None,
) -> list[str]:
    """Scan local machine paths for Claude/Anthropic state and desktop apps."""
    _check_cancelled(cancel_event)
    home = (home_override or Path.home()).resolve()
    found: list[str] = []
    for raw in MACHINE_TRACE_PATHS:
        _check_cancelled(cancel_event)
        if raw.startswith("~/"):
            candidate = home / raw[2:]
        else:
            # Skip /Applications when running in a synthetic home_override sandbox
            if home_override is not None:
                continue
            candidate = Path(raw)
        if candidate.exists() or candidate.is_symlink():
            found.append(str(candidate))
    return found + review_only_machine_paths(
        home,
        include_keychain=home_override is None,
        cancel_event=cancel_event,
    )


def review_only_machine_paths(
    home: Path,
    *,
    include_keychain: bool = False,
    cancel_event: threading.Event | None = None,
) -> list[str]:
    """Surface possible alternate profiles and OS credential entries without authorizing removal."""
    _check_cancelled(cancel_event)
    found = []
    for pattern in (".claude-*", ".vscode/extensions/anthropic.claude-code-*"):
        _check_cancelled(cancel_event)
        for path in sorted(home.glob(pattern)):
            if str(path) not in found:
                found.append(str(path))
    if include_keychain and sys.platform == "darwin" and shutil.which("security"):
        # Metadata-only existence check (never pass -w to print secrets).
        proc = _run_cancellable(
            ["security", "find-generic-password", "-s", "Claude Code-credentials"],
            cancel_event=cancel_event,
        )
        if proc.returncode == 0:
            found.append("keychain:Claude Code-credentials")
    return found
