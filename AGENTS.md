# kill-claude — Agent Instructions

Vendor-neutral instructions for coding agents (Antigravity, OpenAI Codex, opencode).

## Project Purpose

`kill-claude` is an open-source Python CLI and Textual TUI that:
1. Scans repositories, multi-repo workspaces, git history, and local machines for Claude / Anthropic artifacts.
2. Migrates agent instructions, skills, commands, and MCP configs cleanly to vendor-neutral `AGENTS.md`, `.agents/`, and `.codex/`, then strips Anthropic/Claude traces.
3. Optionally rewrites git history via `git-filter-repo` (always creating a mirror backup first, never auto-force-pushing).
4. Installs CI workflows, git hooks, `pre-commit` rules, and native linter/package-manager ban rules across the top 20 languages and frameworks.

## Architecture

- `src/kill_claude/patterns.py` — Canonical banned file paths, commit trailer patterns, secret/API key regexes, SDK package names, and machine paths.
- `src/kill_claude/scanner.py` — Pure read-only scanners for repo trees, git history, and local machine traces.
- `src/kill_claude/sweeper.py` — Safe migration + removal engine (always supports `dry_run=True`; rescues reverse symlinks `AGENTS.md -> CLAUDE.md` before deletion; archives `~/.claude*` before machine removal).
- `src/kill_claude/history.py` — Wrapper around `git-filter-repo` (`newren/git-filter-repo`) with mandatory `git clone --mirror` backup and `--message-callback` trailer scrubbing.
- `src/kill_claude/guards/` — Universal CI/hook generators (`universal.py`) and Top-20 language/framework auto-detector & idiomatic ban rule generators (`registry.py`).
- `src/kill_claude/tui.py` — Interactive Textual TUI (`Textualize/textual`).
- `src/kill_claude/cli.py` — Click CLI (`scan`, `sweep`, `history`, `guard`, `tui`).

## Safety Invariants (Tests Enforce These)

- **Dry-run safe:** `sweep` and `history` never mutate without explicit `--apply` / confirmation.
- **No silent force-push:** `history` rewrites locally after creating a mirror backup and prints the explicit `git push --force` command for the human to run.
- **Reverse-symlink rescue:** If `AGENTS.md -> CLAUDE.md`, always materialize `AGENTS.md` before removing `CLAUDE.md`.
- **Synthetic tests only:** Tests must operate exclusively inside `tmp_path` sandboxes and never touch the developer's real `~` or real repos.

## Commands

```bash
uv sync --extra dev
uv run pytest
uv run ruff check src tests
```
