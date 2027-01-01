# kill-claude — Agent Instructions

Vendor-neutral instructions for coding agents (Antigravity, OpenAI Codex, opencode).

## Project Purpose

`kill-claude` is an open-source Python CLI and Textual TUI that:
1. Scans repositories, multi-repo workspaces, git history (read-only), and local machines for Claude / Anthropic artifacts.
2. Migrates agent instructions, skills, commands, and MCP configs cleanly to vendor-neutral `AGENTS.md`, `.agents/`, and `.codex/`, then strips Anthropic/Claude traces (with private backups, post-migration `verify`, and one-command `restore`).
3. Installs CI workflows, git hooks, `pre-commit` rules, and native linter/package-manager ban rules across the top 20 languages and frameworks, and optionally opens `#DeClaude` statement PRs/MRs.

## Architecture

- `src/kill_claude/patterns.py` — Canonical banned file paths, commit trailer patterns, secret/API key regexes, SDK package names, and machine paths.
- `src/kill_claude/scanner.py` — Pure read-only scanners for repo trees, git history, and local machine traces.
- `src/kill_claude/sweeper.py` — Safe migration + removal engine (always supports `dry_run=True`; rescues reverse symlinks `AGENTS.md -> CLAUDE.md` before deletion; archives `~/.claude*` before machine removal).
- `src/kill_claude/verify.py` — Post-migration validator for `AGENTS.md`, `.agents/skills/*/SKILL.md`, `.codex/config.toml`, `.agents/mcp_config.json`, hooks, and CI YAML.
- `src/kill_claude/restore.py` — Safe dry-run-first rollback engine for repo/machine backup tarballs (and legacy `.git` mirrors).
- `src/kill_claude/guards/` — Universal CI/hook generators (`universal.py`) and Top-20 language/framework auto-detector & idiomatic ban rule generators (`registry.py`).
- `src/kill_claude/pr.py` — Multi-host Git PR/MR creator (mega-PR or 2-phase PRs) with `#DeClaude` statement doc updates.
- `src/kill_claude/tui.py` — Interactive 3-step wizard Textual TUI (`Textualize/textual`).
- `src/kill_claude/cli.py` — Click CLI (`scan`, `sweep`, `verify`, `restore`, `guard`, `pr`, `tui`).

## Safety Invariants (Tests Enforce These)

- **Dry-run safe:** `sweep`, `restore`, and `pr` never mutate without explicit `--apply` / confirmation.
- **No history rewriting:** `kill-claude` intentionally does not rewrite Git history or force-push commits.
- **Reverse-symlink rescue:** If `AGENTS.md -> CLAUDE.md`, always materialize `AGENTS.md` before removing `CLAUDE.md`.
- **Synthetic tests only:** Tests must operate exclusively inside `tmp_path` sandboxes and never touch the developer's real `~` or real repos.

## Commands

```bash
uv sync --extra dev
uv run pytest
uv run ruff check src tests
```
