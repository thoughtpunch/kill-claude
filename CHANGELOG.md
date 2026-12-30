# Changelog

All notable changes to `kill-claude` will be documented in this file.

## [0.1.0] - 2026-12-30

### Added
- Initial public release of `kill-claude` CLI and interactive Textual TUI.
- **Scanner:** Detects Claude/Anthropic config files (`CLAUDE.md`, `.claude/`, `.claude-plugin/`, `.mcp.json`), SDK imports/dependencies, API key patterns (`sk-ant-*`), git history commits/trailers, and local machine traces (`~/.claude*`, Claude Desktop app).
- **Sweeper & Migrator:** Safely promotes reverse symlinks (`AGENTS.md -> CLAUDE.md`), migrates skills/commands/MCPs to vendor-neutral `AGENTS.md`, `.agents/`, and `.codex/`, and removes Anthropic traces (with optional `--machine` archive + cleanup).
- **Git History Rewriter:** Wraps `git-filter-repo` with mandatory pre-rewrite mirror backup, path purging, and commit-message trailer stripping (`Co-Authored-By: Claude`, `Generated with Claude Code`).
- **Top-20 Language & Framework Guards:** Auto-detects project stacks and generates idiomatic ban rules + GitHub Actions, GitLab CI, `.pre-commit-config.yaml`, and native `.githooks/{pre-commit,commit-msg}` blocking Claude/Anthropic commits, files, skills, plugins, and SDKs going forward.
