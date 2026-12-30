# kill-claude

**Clean-sweep all traces of Claude and Anthropic from repositories, git history, and local machines — migrate cleanly to vendor-neutral `AGENTS.md`, and enforce CI, git-hook, and native linter bans across the top 20 languages and frameworks.**

Built on **2026-12-30** in response to Anthropic's ethical violations (including the undisclosed "Umber Finch" device-scanning module and unilateral model interference with user code) for teams and developers moving exclusively to vendor-neutral standards and other cloud LLM providers.

---

## Prior Art (Reused vs. Built)

| Component | Prior Art Reused | Why |
| :--- | :--- | :--- |
| **Git History Rewriting** | [`newren/git-filter-repo`](https://github.com/newren/git-filter-repo) (13.6k★) | Official Git-recommended history rewriter — faster and vastly safer than custom plumbing. `kill-claude` wraps it with a mandatory `git clone --mirror` backup and never auto-force-pushes. |
| **Interactive TUI** | [`Textualize/textual`](https://github.com/Textualize/textual) (37.9k★, MIT) | Modern cross-platform Python TUI with checkboxes, tabs, live scan logs, and explicit confirmation gates. |
| **Agent Instructions** | [`agentsmd/agents.md`](https://github.com/agentsmd/agents.md) (26.2k★, MIT) | Open `AGENTS.md` standard natively read by Antigravity, Codex, opencode, and other harnesses. |
| **Agent Skills** | [`vercel-labs/skills`](https://github.com/vercel-labs/skills) (45.7k★, MIT) | Open `.agents/skills/<name>/SKILL.md` format shared across harnesses. |
| **Git Hook Enforcement** | [`pre-commit/pre-commit`](https://github.com/pre-commit/pre-commit) (15.7k★, MIT) + native `.githooks/` | Zero-dependency shell hooks + `.pre-commit-config.yaml` + GitHub Actions & GitLab CI workflows. |
| **Built Here** | `kill-claude` CLI & TUI | Unifies scanning, safe migration (including reverse-symlink rescue `AGENTS.md -> CLAUDE.md` and `.mcp.json` dual-emit), history scrubbing, machine cleanup, and Top-20 stack ban generation in one workflow. |

---

## Quickstart

```bash
# Launch the interactive TUI in the current repository
uvx --from git+https://github.com/thoughtpunch/kill-claude kill-claude

# Or run headless CLI commands
kill-claude scan . --machine          # Read-only audit (repo + git history + local machine)
kill-claude sweep .                   # Dry-run preview of migration & removal
kill-claude sweep . --apply           # Migrate CLAUDE.md/.claude/.mcp.json -> AGENTS.md/.agents/.codex & remove Claude
kill-claude history . --apply         # Mirror-backup + git-filter-repo purge of Claude paths & Co-Authored-By trailers
kill-claude guard .                   # Auto-detect stacks & install CI + git hooks + native linter bans
kill-claude guard . --all-stacks      # Install ban configs for all Top-20 languages & frameworks
```

---

## What It Sweeps & Bans

1. **Repository configs & plugins:** `CLAUDE.md`, `CLAUDE.local.md`, `.claudeignore`, `.claude/` (skills, commands, hooks, settings), `.claude-plugin/`, `.mcp.json` (safely migrated to `AGENTS.md`, `.agents/skills/`, `.agents/mcp_config.json`, `.codex/config.toml`, and native `plugin.json` before deletion).
2. **Reverse-symlink protection:** Automatically promotes `AGENTS.md -> CLAUDE.md` symlinks to standalone files before deleting `CLAUDE.md`.
3. **Git history (opt-in):** Uses `git-filter-repo` after creating a full `git clone --mirror` backup to purge historical `CLAUDE.md`/`.claude/` paths and strip `Co-Authored-By: Claude` / `Generated with Claude Code` trailers. Never force-pushes automatically.
4. **Local machine cleanup (`--machine`):** Repairs `~/.codex/AGENTS.md` if symlinked into `~/.claude/`, creates a timestamped `.tar.gz` backup of user config before removal, and removes `~/.claude*` and Claude Desktop state.
5. **Continuous enforcement going forward:**
   - `.github/workflows/block-anthropic.yml` (GitHub Actions)
   - `.gitlab/ci/block-anthropic.yml` (GitLab CI)
   - `.pre-commit-config.yaml` + `.githooks/pre-commit` + `.githooks/commit-msg`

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

## Development

```bash
uv sync --extra dev
uv run pytest
uv run ruff check src tests
```

## License

MIT

## Safety and enforcement status

- An applied repository sweep creates a private (0600) tar archive of affected
  source and existing destination entries in a unique sibling directory before
  changing files. Keep this archive private: it may contain confidential data.
  Restore relevant paths manually after inspecting the archive; automatic
  rollback is not yet implemented.
- Unsupported local instructions, ignore files, symlinked sources, or conflicting
  configurations are kept for manual review by default. Review any warnings
  before opting to delete them.
- Scan results do not include source-line snippets. Exit code 0 is a clean
  completed scan, 1 indicates findings, and 2 indicates an incomplete scan.
  Sweep and guard return 2 if warnings or conflicts remain.
- Native linter fragments are **generated**, not automatically integrated or
  validated as active. Follow the instructions in each fragment and configure
  your CI to invoke the corresponding linter. GitLab CI requires importing its
  generated workflow from the root pipeline. A generated CI workflow is not
  a required check unless the repository owner configures branch protection.
- Local hooks inspect the staged Git index, not unstaged edits. They are
  advisory safeguards, not proof that an AI provider cannot be accessed.
  Stack detection searches monorepos, but native configuration fragments and
  shell scripts may still need project-specific paths and integration.
