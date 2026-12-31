# kill-claude

[![PyPI](https://img.shields.io/pypi/v/kill-claude.svg)](https://pypi.org/project/kill-claude/)
[![CI](https://github.com/thoughtpunch/kill-claude/actions/workflows/ci.yml/badge.svg)](https://github.com/thoughtpunch/kill-claude/actions/workflows/ci.yml)
[![Policy Check](https://github.com/thoughtpunch/kill-claude/actions/workflows/block-anthropic.yml/badge.svg)](https://github.com/thoughtpunch/kill-claude/actions/workflows/block-anthropic.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![declauded](https://raw.githubusercontent.com/delip/declauded/main/declauded.svg)](https://github.com/delip/declauded)

> **Unofficial & Unaffiliated Notice:** `kill-claude` is an independent open-source migration and policy tool. It is not affiliated with, endorsed by, or sponsored by Anthropic, PBC.

A Python library, CLI, and interactive TUI to **migrate repositories and developer machines off Claude / Anthropic** onto vendor-neutral [`AGENTS.md`](https://github.com/agentsmd/agents.md), `.agents/`, and `.codex/` workflows — and keep Claude/Anthropic traces out going forward.

---

## Why

In 2026, independent reverse-engineering exposed undisclosed prompt-steganography tracking in Claude Code, Anthropic confirmed undisclosed device inspection in Claude Desktop (`Umber Finch`), admitted silently degrading model responses starting in June, enacted asymmetric restrictions blocking external LLM pretraining research, and drew developer reports of Opus 5.6 silently editing code and research data (while independent checks also found a disabled `Glistening Summit` fingerprinting component in `20.3155.2` and third-party Sift login fingerprinting).

Neither OpenAI nor Google is above scrutiny either, and self-hosted open-weight models are a longer-term path. Moving your repos to open `AGENTS.md` and `.agents/` formats lets you leave Claude cleanly today without locking into the next vendor.

**[Read the full statement, timeline, and community quotes → `STATEMENT.md`](STATEMENT.md)**

---

## What This Does

`kill-claude` provides seven commands (via CLI, Python library API, and interactive Textual TUI):

| Command | Mode Default | What It Does | Safety Guarantees |
| :--- | :--- | :--- | :--- |
| **`scan`** | Read-only | Audits a repository (including nested repos, dotfiles, lockfiles, manifests, workflows, and Git history) plus optional `--machine` paths for `sk-ant-*` API keys, all `ANTHROPIC_*`/`CLAUDE_*` env vars, SDK imports, model IDs, LiteLLM/OpenRouter/Vertex/Bedrock Claude routes (`anthropic/claude-*`, `bedrock/anthropic.claude-*`, `vertex_ai/claude-*`), and `claude`/`anthropic` identifiers & mentions. | Read-only; redacts secret snippets; separates benign `#DeClaude` doc prose (`informational_matches`) from blocking findings (`content_matches`); metadata-only macOS Keychain check. |
| **`sweep`** | Dry-run (`--apply` writes) | Migrates `CLAUDE.md` → `AGENTS.md`, `.claude/skills/` & `.claude/commands/` → `.agents/skills/`, `.claude-plugin/` → native `plugin.json` + `.codex-plugin/plugin.json`, and `.mcp.json` → `.agents/mcp_config.json` + `.codex/config.toml` before removing the old Claude files. | Creates a private (`0600`) `.tar.gz` backup before editing; promotes valid `AGENTS.md -> CLAUDE.md` reverse symlinks before deletion (refusing chains to non-instruction files like `.env`); preserves unmigrated files/settings/extensions by default. |
| **`verify`** | Read-only | Validates that migrated `AGENTS.md`, `.agents/skills/*/SKILL.md`, `.codex/config.toml`, `.agents/mcp_config.json`, `plugin.json`, `.githooks/*`, `.kill-claude/*`, and CI YAML configs are readable, syntactically valid, executable, and free of dangling Claude symlinks. | Read-only; supports `--json` for CI; runs automatically after local TUI repo sweeps. |
| **`restore`** | Dry-run (`--apply` writes) | One-command undo for repository backup tarballs, machine backup tarballs (`~/backups/kill-claude/`), and bare Git mirror backups (`*.git`). | Dry-run by default; rejects TarSlip, root overwrites, symlink-ancestor escapes, and unsafe hardlinks; atomic `0600` file writes; preserves post-backup branches (never `--prune`); refuses dirty Git trees without `--force`. |
| **`history`** | Dry-run (`--apply` rewrites) | Rewrites Git history via [`git-filter-repo`](https://github.com/newren/git-filter-repo) to purge historical `CLAUDE.md`/`.claude/` paths and strip `Co-Authored-By: Claude` / `Generated with Claude Code` trailers. Optional flags add `--rewrite-authors` (`--mailmap`), `--prune-claude-branches`, and `--include-mcp-workflows`. | Refuses dirty working trees; creates a full `git clone --mirror` backup first; preserves human co-authors (e.g., "Claude Monet"); never auto-force-pushes (prints explicit OID-bound `--force-with-lease` commands). |
| **`guard`** | Writes (`--dry-run` previews) | Installs forward-looking bans: GitHub Actions workflow, GitLab CI template, `.pre-commit-config.yaml`, native `.githooks/` (`pre-commit` + `commit-msg`), and native linter/dependency ban fragments for the **Top 20 languages & frameworks**. | Never overwrites any differing existing workflow, hook, or config file without `--overwrite`; scans all staged text files (including custom `.githooks/*.sh`) for `sk-ant-*` keys (`git grep -I`). |
| **`pr`** | Dry-run (`--apply` publishes) | Runs a clean migration branch, idempotently adds a dated `#DeClaude` policy note to `README.md` and `CHANGELOG.md`, pushes, and opens a PR/MR (single mega-PR or `--phased` 2-PR split) across GitHub (`gh`), GitLab (`glab` / push options), Codeberg/Gitea/Forgejo (`tea`), or pre-filled compare URLs on any Git host. | Verifies clean tree, exact base SHA against live `origin/<base>`, non-ignored destinations, case-preserving `AGENTS.md`/`agents.md` staging, and scoped index verification; never alters your `LICENSE` (optional `--mitnc-note` adds an informational review link only). |

**What this intentionally does *not* do:**
- Does **not** silently edit your application source code, dependencies, or CI workflows — those are reported for deliberate manual review.
- Does **not** auto-force-push rewritten Git history, auto-delete unmigrated local settings, or silently modify your `LICENSE`.
- Does **not** bundle or auto-install external archival, uninstaller, or forensic tools (see [Related Projects & Scope Boundary](#related-projects--scope-boundary)).

---

## Quickstart

```bash
# Run directly from PyPI with uvx (zero global install)
uvx kill-claude

# Or install globally via pip / Homebrew
pip install kill-claude
brew install thoughtpunch/tap/kill-claude

# Or use as a pre-commit hook in .pre-commit-config.yaml:
#   - repo: https://github.com/thoughtpunch/kill-claude
#     rev: v0.6.0
#     hooks:
#       - id: kill-claude-scan

# Headless CLI commands
kill-claude scan . --machine          # Read-only audit (repo + git history + local machine)
kill-claude sweep .                   # Dry-run preview of migration & removal
kill-claude sweep . --apply           # Migrate CLAUDE.md/.claude/.mcp.json -> AGENTS.md/.agents/.codex
kill-claude verify .                  # Validate migrated AGENTS.md, skills, MCP TOML/JSON, hooks & CI
kill-claude restore <backup> .        # Dry-run preview restoring a repo/machine tarball or .git mirror
kill-claude restore <backup> . --apply  # Apply one-command rollback from a backup tarball or mirror
# Review and commit the sweep first
kill-claude history . --apply         # Mirror-backup + git-filter-repo purge of Claude paths & Co-Authored-By trailers
kill-claude history . --apply --rewrite-authors --prune-claude-branches --include-mcp-workflows  # Opt-in deep history cleanup
kill-claude guard . --dry-run         # Preview CI + git hooks + native linter bans
kill-claude guard .                   # Auto-detect stacks & install guards (use --all-stacks for all Top-20)
kill-claude pr . --mitnc-note         # Dry-run preview of a #DeClaude statement PR (README + CHANGELOG + sweep)
kill-claude pr . --with-guards --mitnc-note --apply  # Commit, push branch, and open the PR/MR
```

*(Note: Running `kill-claude` with no arguments launches the 3-step interactive wizard with built-in **Dry Run** preview and explicit confirmation before any write.)*

---

## Python Library API

`kill-claude` is a typed Python library (`py.typed`, Python 3.11+) that you can embed in custom migration scripts or internal compliance tools:

```python
from pathlib import Path
import kill_claude

# 1. Read-only audit
report = kill_claude.scan_repo(Path("."), include_history=True)
print(report.is_clean, report.banned_files, len(report.content_matches))

# 2. Preview or apply migration (creates private 0600 backup on apply)
result = kill_claude.sweep_repo(Path("."), dry_run=True)

# 3. Auto-detect stacks and preview guard files
stacks = kill_claude.detect_stacks(Path("."))
guards = kill_claude.install_guards(Path("."), stack_ids=stacks, dry_run=True)

# 4. Validate migrated configs & guards, or undo from any backup tarball / .git mirror
check = kill_claude.verify_repo(Path("."))
undo = kill_claude.restore_backup(Path("/path/to/repository-backup.tar.gz"), Path("."), dry_run=True)
```

---

## Top 20 Supported Languages & Frameworks

| # | Stack ID | Language / Framework | Native Enforcement Mechanism |
| :-: | :--- | :--- | :--- |
| 1 | `javascript` | JavaScript / Node.js | ESLint `no-restricted-imports` (`@anthropic-ai/*`, `@ai-sdk/anthropic`) |
| 2 | `typescript` | TypeScript | Biome `noRestrictedImports` + ESLint |
| 3 | `react-nextjs` | React / Next.js | ESLint `no-restricted-imports` (incl. Bedrock/Vertex Anthropic SDKs) |
| 4 | `vue-nuxt` | Vue / Nuxt | ESLint `no-restricted-imports` |
| 5 | `angular` | Angular | ESLint `no-restricted-imports` |
| 6 | `python` | Python | Ruff `TID251` (`banned-api`: `anthropic`, `claude_agent_sdk`, `langchain_anthropic`) |
| 7 | `django` | Django | Ruff `TID251` `banned-api` |
| 8 | `fastapi` | FastAPI | Ruff `TID251` `banned-api` |
| 9 | `go` | Go | `golangci-lint` `depguard` (`github.com/anthropics/*`) |
| 10 | `rust` | Rust | `cargo-deny` (`deny.toml` `[bans]`) |
| 11 | `java-spring` | Java / Spring Boot | Maven Enforcer `bannedDependencies` (`com.anthropic:*`, `spring-ai-anthropic*`) |
| 12 | `kotlin-gradle` | Kotlin / Gradle | Gradle `resolutionStrategy.eachDependency` hard fail |
| 13 | `csharp-dotnet` | C# / .NET | Roslyn `BannedSymbols.txt` (`Microsoft.CodeAnalysis.BannedApiAnalyzers`) |
| 14 | `ruby-rails` | Ruby / Rails | Bundler `Gemfile` / `Gemfile.lock` guard script |
| 15 | `php-laravel` | PHP / Laravel | Composer `"conflict"` constraints (`anthropic-ai/sdk: "*"`) |
| 16 | `swift-ios` | Swift / iOS | SwiftLint `custom_rules` (`no_anthropic_import`) |
| 17 | `elixir-phoenix` | Elixir / Phoenix | `mix.exs` / `mix.lock` guard script |
| 18 | `cpp-cmake` | C / C++ | CMake / header / vcpkg guard script |
| 19 | `dart-flutter` | Dart / Flutter | `pubspec.yaml` / `pubspec.lock` guard script |
| 20 | `terraform-iac` | Terraform / IaC / Docker | Bedrock `anthropic.claude-*` & `ANTHROPIC_API_KEY` IaC guard script |

---

## What a Clean Scan Covers

- `scan` walks nested repositories and checks supported text files, including dotenv files, ignore rules, common lockfiles, manifests (`Pipfile`, `pyproject.toml`, `requirements*.txt`, `go.sum`, etc.), and workflow definitions.
- History checks look for banned configuration paths, `claude[bot]` identities, prohibited attribution trailers, local `claude/*` branches, and commits adding known key, workflow, or endpoint patterns (with `sk-ant-*` credential scanning across all text diffs in history).
- Prose mentions of Claude or Anthropic inside documentation files (`README.md`, `CHANGELOG.md`, `STATEMENT.md`, `LICENSE`, `NOTICE`, `CONTRIBUTING.md`, etc.) are separated into `informational_matches` so `#DeClaude` statements do not trigger false-dirty scans, while real keys, SDK imports, model IDs, or endpoints inside docs — as well as code files named `README.py` or `license-check.sh` — remain blocking `content_matches`.
- Exact copies of generated guard files are exempt from working-tree content checks because they contain the prohibited patterns by design.
- `sweep` operates on the selected repository (run separately per nested repo) and preserves application code, dependency declarations, workflow files, and prose for manual review. `--force-delete` permits removal of unmigrated configuration, including local settings.
- `history` removes selected paths and message trailers by default (with opt-in flags for `--rewrite-authors`, `--prune-claude-branches`, and `--include-mcp-workflows`). Exit `1` indicates an execution or historical scan error; exit `2` means working-tree or historical findings remain for manual review. Printed push/delete commands use explicit OID-bound leases on the original branch tips; no tags are pushed.

---

## Related Projects & Scope Boundary

`kill-claude` focuses on **immediate, recoverable migration off Claude**: migrating repo/user configs to `AGENTS.md` / `.agents/` / `.codex/`, opening `#DeClaude` statement PRs, installing forward-looking CI/hook/linter guards, and reporting remaining traces honestly. It intentionally does **not** bundle, vendor, or auto-install external archival, uninstaller, or forensic tools. Use these dedicated community projects directly when you need their scope:

| Project | License | What It Covers (Separate Scope) |
| :--- | :--- | :--- |
| [`0xSero/claude-exit`](https://github.com/0xSero/claude-exit) | MIT | Full session backup, encrypted archive, uninstall, and restoration for Claude Code & Claude Desktop. |
| [`LayoutXML/Umber-Finch-check`](https://github.com/LayoutXML/Umber-Finch-check) | None declared *(link only)* | Read-only forensic check for Claude Desktop's undisclosed device inspection module across macOS/Linux/Windows. |
| [`tornikeo/declaude`](https://github.com/tornikeo/declaude) | MIT | Forensic audit skill for scanning codebases and instruction files for Claude-authored patterns. |
| [`delip/declauded`](https://github.com/delip/declauded) | MITNC-1.0 *(link only)* | `#DeClaude` community badges and protest declarations (different license from MIT; not vendored here). |
| [`ediiloupatty/declaude`](https://github.com/ediiloupatty/declaude) | MIT | Rewriting/flushing Claude co-author attribution from GitHub's Contributors graph. |
| [`no-claude/guard`](https://github.com/no-claude/guard) | MIT | Crawler opt-out (`robots.txt`, Anthropic CIDR blocklists) and optional `MITNC-1.1` / `MITNC-1.0` adoption tooling. |

---

## Manual Follow-Ups Outside Local Repo Scope

Local repo/machine tooling cannot reach hosted services or OS secret stores. Complete these steps manually:

- **Rotate credentials:** Immediately revoke and rotate any `ANTHROPIC_API_KEY` or OAuth token that was ever committed to Git or stored in `.env` / `.mcp.json` (even after `git-filter-repo`).
- **OS credential stores & alternate profiles:** Check macOS Keychain (e.g., `Claude Code-credentials`, surfaced metadata-only by `scan --machine`), Linux Secret Service / Windows Credential Manager, alternate `CLAUDE_CONFIG_DIR` folders (e.g., `~/.claude-work`), IDE extensions (VS Code / Cursor / JetBrains), and installed CLI binaries.
- **GitHub / GitLab hosted surfaces:** Remove the Claude GitHub App installation, delete hosted repository/organization secrets (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`), review historical PR comments/reviews by `claude[bot]`, note that GitHub retains cached `refs/pull/*` refs and public forks outside your clone, and reconcile any diverged remote branches before force-pushing.

---

## Prior Art (Reused vs. Built)

| Component | Prior Art Reused | Why |
| :--- | :--- | :--- |
| **Git History Rewriting** | [`newren/git-filter-repo`](https://github.com/newren/git-filter-repo) (13.6k★) | Official Git-recommended history rewriter — avoids fragile custom git plumbing. `kill-claude` wraps it with a mandatory `git clone --mirror` backup and never auto-force-pushes. |
| **Interactive TUI** | [`Textualize/textual`](https://github.com/Textualize/textual) (37.9k★, MIT) | Cross-platform Python TUI with checkboxes, tabs, live scan logs, and explicit confirmation gates. |
| **Agent Instructions** | [`agentsmd/agents.md`](https://github.com/agentsmd/agents.md) (26.2k★, MIT) | Open `AGENTS.md` standard natively read by Antigravity, Codex, opencode, and other harnesses. |
| **Agent Skills** | [`vercel-labs/skills`](https://github.com/vercel-labs/skills) (45.7k★, MIT) | Open `.agents/skills/<name>/SKILL.md` format shared across harnesses. |
| **Git Hook Enforcement** | [`pre-commit/pre-commit`](https://github.com/pre-commit/pre-commit) (15.7k★, MIT) + native `.githooks/` | Zero-dependency shell hooks + `.pre-commit-config.yaml` + GitHub Actions & GitLab CI workflows. |
| **Built Here** | `kill-claude` Library, CLI & TUI | Unifies scanning, safe migration (including reverse-symlink rescue and `.mcp.json` dual-emit), history scrubbing, machine cleanup, `#DeClaude` statement PRs, and Top-20 stack ban generation in one workflow. |

---

## Safety and Enforcement Status

- An applied repository sweep creates a private (`0600`) tar archive of affected source and existing destination entries in a unique sibling directory before changing files (machine sweeps archive into `~/backups/kill-claude/`, and history rewrites create a bare `.git` mirror backup). Keep these backups private: they may contain confidential data. Preview or roll back any backup with `kill-claude restore <backup> [target]` (add `--apply` to write).
- Unsupported local instructions, ignore files, symlinked sources, or conflicting configurations are kept for manual review by default. Review any warnings before opting to delete them.
- Scan results do not include source-line snippets. Exit code `0` is a clean completed scan, `1` indicates findings, and `2` indicates an incomplete scan. Sweep and guard return `2` if warnings or conflicts remain.
- Native linter fragments are **generated**, not automatically integrated or validated as active. Follow the instructions in each fragment and configure your CI to invoke the corresponding linter. GitLab CI requires importing its generated workflow from the root pipeline. A generated CI workflow is not a required check unless the repository owner configures branch protection.
- Local hooks inspect the entire Git index (text files via `git grep -I`), including existing tracked content. They are advisory safeguards, not proof that an AI provider cannot be accessed. Stack detection searches monorepos, but native configuration fragments and shell scripts may still need project-specific paths and integration.

---

## Contributing & Security

- Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
- Report security issues privately per [SECURITY.md](SECURITY.md).

## Development

```bash
uv sync --extra dev
uv run pytest
uv run ruff check src tests
```

## License

MIT
