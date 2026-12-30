# Changelog

All notable changes to `kill-claude` will be documented in this file.

## [0.2.0] - 2026-12-30

### Added
- **`kill-claude pr` command & TUI Tab 5 (`Open Statement PR`):** Creates a branch, optionally runs `sweep` and `guard`, idempotently updates `README.md` and `CHANGELOG.md` with a dated `#DeClaude` statement (covering privacy/telemetry, research freedom, and developer autonomy), and opens a PR via `gh` (dry-run by default).
- Verified `#DeClaude` ecosystem references (`the-shop/mitnc`, `LiteLoaderCC/claude-risk-control-report`, `LiteLoaderCC/LiteloaderCC`), opt-in `--mitnc-note` informational checklist (never silently relicenses), and safe opt-in `--mention-org` (`@anthropics` only).

## [0.1.0] - 2026-12-30

### Added
- Initial public release of `kill-claude` CLI and interactive Textual TUI.
- **Scanner:** Detects Claude/Anthropic config files (`CLAUDE.md`, `.claude/`, `.claude-plugin/`, `.mcp.json`), SDK imports/dependencies, API key patterns (`sk-ant-*`), git history commits/trailers, and local machine traces (`~/.claude*`, Claude Desktop app).
- **Sweeper & Migrator:** Safely promotes reverse symlinks (`AGENTS.md -> CLAUDE.md`), migrates skills/commands/MCPs to vendor-neutral `AGENTS.md`, `.agents/`, and `.codex/`, and removes Anthropic traces (with optional `--machine` archive + cleanup).
- **Git History Rewriter:** Wraps `git-filter-repo` with mandatory pre-rewrite mirror backup, path purging, and commit-message trailer stripping (`Co-Authored-By: Claude`, `Generated with Claude Code`).
- **Top-20 Language & Framework Guards:** Auto-detects project stacks and generates idiomatic ban rules + GitHub Actions, GitLab CI, `.pre-commit-config.yaml`, and native `.githooks/{pre-commit,commit-msg}` blocking Claude/Anthropic commits, files, skills, plugins, and SDKs going forward.
