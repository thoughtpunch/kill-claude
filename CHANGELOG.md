# Changelog

All notable changes to `kill-claude` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.6.0] - 2026-12-31

### Added
- **Post-migration verifier (`kill-claude verify [path]`, `verify_repo`):** Validates migrated `AGENTS.md` (UTF-8, non-empty, no dangling Claude symlinks), `.agents/skills/*/SKILL.md` (strict YAML frontmatter `name`/`description` & body), `.codex/config.toml` (`tomllib` + MCP server schema), `.agents/mcp_config.json`, `plugin.json`, `.githooks/*` & `.kill-claude/*.sh` (`sh -n` + executable bit), `.kill-claude/*.toml`/`.json`, and CI YAML configs. Also runs automatically at the end of Step 3 local repo sweeps in the TUI.
- **One-command safe undo (`kill-claude restore <backup> [target]`, `restore_backup`):** Restores repository backup tarballs, machine backup tarballs (`~/backups/kill-claude/`), and bare Git mirror backups (`*.git`) with dry-run preview by default and `--apply` / `--force`. Hardened against TarSlip, root overwrite, symlink-ancestor escapes, hardlink attacks, external hardlink truncation (atomic `O_CREAT|O_EXCL` temp write + `fchmod` + `os.replace`), and mirror branch pruning.
- **Full E2E test coverage & CI coverage gate (`>=80%`):** Added full real-repo + CLI + Textual click-through TUI E2E workflows (`tests/test_e2e_workflows.py`, `tests/test_verify_restore.py`) and enforced `--cov=kill_claude --cov-fail-under=80` in CI and release workflows.

## [0.5.1] - 2026-12-31

### Fixed
- **Advisory sweep warnings no longer block PR creation (`pr.py`):** Separated hard migration errors (`sw.failed`, invalid configs, symlink escapes) from advisory review warnings (`.claudeignore`, `CLAUDE.local.md`, remaining source code references) so real-world repos open migration PRs cleanly while surfacing warnings.
- **Preserve migrated `AGENTS.md`/`.agents/` during combined Sweep + History Rewrite (`tui.py`):** Ordered execution as `sweep_repo` -> local migration commit -> `rewrite_git_history` -> `install_guards` so `git-filter-repo` purges legacy Claude history without wiping migrated configs.
- **Dry Run blocker transparency (`tui.py`):** Dry Run now displays all warnings alongside errors and keeps `Apply This Plan...` disabled whenever any blocker is detected.
- **Accurate Machine Sweep backup path & `80×24` Step 1 clickability (`tui.py`):** Corrected backup path copy to `~/backups/kill-claude/` and tightened Step 1 padding so all 4 sweep mode radios fit above the fold and register clicks cleanly on compact `80×24` terminals.

## [0.5.0] - 2026-12-31

### Added
- **Simple 3-Step Wizard TUI (`tui.py`):** Replaced the 6-tab cockpit with a calm 3-step wizard:
  1. **Welcome & Mode:** README link (`Open README`), live location/host detection, and 4 explicit modes — **Repo Sweep + PR**, **Repo Sweep (Local)**, **Machine Sweep (`~`)**, and **Global Sweep** (recursive directory + local machine, defaulting to local changes only).
  2. **Preview & Plan:** Safe defaults (Git history rewrite OFF by default, auto-detected stacks only, clean repos selected while dirty repos are skipped), collapsible file/finding inspection, and a dedicated **`Dry Run`** button simulating every selected file/guard/PR change with zero writes before **`Apply This Plan...`**.
  3. **Live Progress & Done:** Clean execution log with backup paths, created PR/MR URLs, manual compare URLs when a host CLI isn't installed, and `Open PR in Browser`.
- **Multi-Host Git PR/MR & 2-Phase PR Support (`pr.py`, `cli.py`):** Auto-detects GitHub (`gh`), GitLab (`glab` or native `git push -o merge_request.create` with description), Codeberg/Gitea/Forgejo (`tea`), Bitbucket, Azure DevOps (including SSH `v3` normalization), and generic Git hosts (pre-filled compare/PR URL fallback via `pr_manual_url`). Supports **One mega-PR** or **2 independent phased PRs** (`--phased`: Phase 1 Sweep & Statement, Phase 2 Ban Guards) with full preflight before publishing either.

### Fixed
- **Checkbox & SelectionList clarity:** Eliminated Textual's dim ghost `X` on unchecked boxes so only selected items show a bright green check.
- **Safety hardening (Codex audit):** Fail-closed `git status` checks, live pre-apply cleanliness re-verification across Repo and Global sweeps, history rewrite ordered before working-tree mutations and blocked from combining with normal PRs, explicit `--repo` targeting for host CLIs, op-ID-gated worker logging, and PyPI CDN retry in `publish.yml`.

## [0.4.0] - 2026-12-31

### Added
- **Guided Remediation Workbench TUI (`tui.py`):** Redesigned into a calm, keyboard-first operating console (`tokyo-night` palette) with a persistent context bar (`REPO`/`WORKSPACE`/`FOLDER`/`MACHINE`, branch, dirty count, `[p] Target`), compact 6-view navigation (`1 Scan`, `2 Sweep`, `3 Guards`, `4 PR`, `5 History`, `6 Machine (~)`), searchable/filterable Findings `DataTable` (zero 25-hit truncation), responsive right-hand Inspector pane (`>=110` cols), collapsible Activity Log drawer (`l`), persistent status & backup recovery bar, Help modal (`?`), and universal Command Palette (`Ctrl+P`).
- **Tiered Confirmation Modals (`ConfirmModal`):** Eliminated all dry-run/arming checkboxes. Checkboxes only pick *what* to include; every write runs a fresh preview first, freezes options & captures an immutable target path, and prompts via `ModalScreen[bool]` (default focus on `Cancel`, `Esc` always dismisses). Destructive operations require exact typed confirmation (`REWRITE <repo>` for Git history, `DELETE MACHINE` for local machine cleanup).
- **Searchable Repository Picker (`TargetPickerModal`):** Launching inside multi-repo parent directories (such as `~/sites`) enters `WORKSPACE` mode, discovers Git repositories asynchronously, and requires selecting a specific repository before running any mutation.
- **Cooperative Cancellation & Clean `Ctrl+C` Exit (`scanner.py`, `guards/registry.py`, `cli.py`, `tui.py`):** Threaded optional `cancel_event: threading.Event` through `scan_repo`, `scan_git_history`, `scan_machine`, `detect_stacks`, and context/repo discovery with bounded `subprocess.Popen` termination. Pressing `q`, `Ctrl+C`, or `Ctrl+Q` cancels in-flight read-only scans cleanly (zero `atexit` `ThreadPoolExecutor` hangs or tracebacks, clean exit code `130`), while protecting active write mutations from accidental interruption.

## [0.3.1] - 2026-12-31

### Fixed
- **Instant, non-blocking TUI startup & responsive clicks (`tui.py`):** Removed synchronous `detect_stacks()` from `KillClaudeApp.__init__` and moved all scan, sweep, history, guard, and PR operations to background Textual `@work(thread=True)` workers so launching `kill-claude` inside large workspace directories (such as `~/sites`) renders immediately instead of freezing on a blank screen.
- Non-repo parent directories now open immediately with a clear prompt instead of recursively crawling hundreds of nested repos before the user clicks Scan.

## [0.3.0] - 2026-12-30

### Added
- **Public Python library API (`kill_claude.__all__`) & PEP 561 `py.typed`:** Exports `scan_repo`, `scan_git_history`, `scan_machine`, `sweep_repo`, `sweep_machine`, `rewrite_git_history`, `install_guards`, `detect_stacks`, `open_statement_pr`, `render_statement`, `update_statement_docs`, `TOP_20_STACKS`, and all typed result dataclasses.
- **Public [`STATEMENT.md`](STATEMENT.md):** Sourced 2026 timeline, developer/researcher reactions, and vendor-neutral rationale linked from `README.md`.
- **Deep opt-in history flags (`kill-claude history`):** `--rewrite-authors` (`--mailmap` with `--author-name`/`--author-email`), `--prune-claude-branches` (pruned post-`git-filter-repo` with OID-bound `--force-with-lease` remote delete hints), and `--include-mcp-workflows` (`.mcp.json` + `.github/workflows/claude*.yml`).
- **Broadened codebase & guard detection:** Scans all `ANTHROPIC_*` / `CLAUDE_*` env vars, LiteLLM / OpenRouter / Vertex / Bedrock Claude routing strings (`anthropic/claude-*`, `bedrock/anthropic.claude-*`, `vertex_ai/claude-*`, `openrouter/anthropic/*`), camelCase/snake_case identifiers (`ClaudeClient`, `useClaudeClient`, `claude_client`), `LICENSE`, `Pipfile`, `.mdx/.rst/.adoc`, and metadata-only macOS Keychain existence checks (`security find-generic-password`, never `-w`).
- **OSS governance & PyPI Trusted Publishing:** Added `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, GitHub issue/PR templates, `.github/dependabot.yml`, multi-Python/macOS CI + wheel build verification, and tokenless OIDC `.github/workflows/publish.yml`.

### Fixed
- **Symlink exfiltration protection:** Both repo and machine reverse-symlink rescue refuse chains resolving outside approved `CLAUDE.md` / `.claude/*.md` targets (e.g., `AGENTS.md -> CLAUDE.md -> .env`).
- **Statement PR publication safety:** Unified dry-run/apply pre-flight, fail-closed live `origin/<base>` SHA verification via `git ls-remote`, `.gitignore` destination checks via `git check-ignore --stdin -z` (including nested skills and case-preserving `agents.md`), and credential-redacted stderr.
- **Guard overwrite & credential coverage:** Never overwrites any differing existing workflow/hook without `--overwrite`; unconditionally scans all staged text files (including custom `.githooks/*.sh`) and Git history for `sk-ant-*` keys.
- **Informational doc separation:** Benign `#DeClaude` prose in Markdown/doc files reports under `informational_matches` while keys, SDK imports, endpoints, and code files (`README.py`, `license-check.sh`) remain blocking `content_matches`.

## [0.2.0] - 2026-12-30

### Added
- **`kill-claude pr` command & TUI Tab 5 (`Open Statement PR`):** Creates a branch, optionally runs `sweep` and `guard`, idempotently updates `README.md` and `CHANGELOG.md` with a dated `#DeClaude` statement, and opens a PR via `gh` (dry-run by default).
- Verified `#DeClaude` ecosystem references (`the-shop/mitnc`, `LiteLoaderCC/claude-risk-control-report`), opt-in `--mitnc-note` informational checklist (never silently relicenses), and safe opt-in `--mention-org` (`@anthropics` only).

## [0.1.0] - 2026-12-30

### Added
- Initial public release of `kill-claude` CLI and interactive Textual TUI.
- **Scanner:** Detects Claude/Anthropic config files (`CLAUDE.md`, `.claude/`, `.claude-plugin/`, `.mcp.json`), SDK imports/dependencies, API key patterns (`sk-ant-*`), git history commits/trailers, and local machine traces (`~/.claude*`, Claude Desktop app).
- **Sweeper & Migrator:** Promotes reverse symlinks (`AGENTS.md -> CLAUDE.md`), migrates skills/commands/MCPs to vendor-neutral `AGENTS.md`, `.agents/`, and `.codex/`, and removes Anthropic traces (with optional `--machine` archive + cleanup).
- **Git History Rewriter:** Wraps `git-filter-repo` with mandatory pre-rewrite mirror backup, path purging, and commit-message trailer stripping (`Co-Authored-By: Claude`, `Generated with Claude Code`).
- **Top-20 Language & Framework Guards:** Auto-detects project stacks and generates idiomatic ban rules + GitHub Actions, GitLab CI, `.pre-commit-config.yaml`, and native `.githooks/{pre-commit,commit-msg}`.

[0.3.1]: https://github.com/thoughtpunch/kill-claude/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/thoughtpunch/kill-claude/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/thoughtpunch/kill-claude/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/thoughtpunch/kill-claude/releases/tag/v0.1.0
