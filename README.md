# kill-claude

**Clean-sweep all traces of Claude and Anthropic from repositories, git history, and local machines — migrate cleanly to vendor-neutral `AGENTS.md`, and enforce CI, git-hook, and native linter bans across the top 20 languages and frameworks.**

Built on **2026-12-30** as part of the broader **`#DeClaude`** developer movement responding to three overlapping concerns with Anthropic:
1. **Privacy & Trust:** Undisclosed client-side device inspection and telemetry in Claude Desktop ([`LiteLoaderCC/claude-risk-control-report`](https://github.com/LiteLoaderCC/claude-risk-control-report), exposed by [`LiteLoaderCC/LiteloaderCC`](https://github.com/LiteLoaderCC/LiteloaderCC)).
2. **Research Freedom:** Asymmetric restrictions blocking external AI research while exempting internal research models.
3. **Developer Autonomy:** Reports of unilateral model overrides and undisclosed restrictions interfering with user workflows.

While projects like [`the-shop/mitnc`](https://github.com/the-shop/mitnc) (26.2k★, MIT + No Capture License) address licensing and `LiteLoaderCC` documents telemetry, **`kill-claude` solves the practical day-one engineering problem**: stripping Claude/Anthropic traces from your repos, git history, and local machine, migrating cleanly to vendor-neutral `AGENTS.md`, opening a public `#DeClaude` statement PR, and blocking Anthropic going forward across CI and the top 20 languages/frameworks.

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
kill-claude pr . --mitnc-note         # Dry-run preview of a #DeClaude statement PR (README + CHANGELOG + sweep)
kill-claude pr . --with-guards --mitnc-note --apply  # Commit, push branch, and open the PR via `gh`
```

---

## What It Sweeps & Bans

1. **Repository configs & plugins:** `CLAUDE.md`, `CLAUDE.local.md`, `.claudeignore`, `.claude/` (skills, commands, hooks, settings), `.claude-plugin/`, `.mcp.json` (safely migrated to `AGENTS.md`, `.agents/skills/`, `.agents/mcp_config.json`, `.codex/config.toml`, and native `plugin.json` before deletion).
2. **Reverse-symlink protection:** Automatically promotes `AGENTS.md -> CLAUDE.md` symlinks to standalone files before deleting `CLAUDE.md`.
3. **Git history (opt-in):** Uses `git-filter-repo` after creating a full `git clone --mirror` backup to purge historical `CLAUDE.md`/`.claude/` paths and strip `Co-Authored-By: Claude` / `Generated with Claude Code` trailers. Never force-pushes automatically.
4. **Local machine cleanup (`--machine`):** Repairs `~/.codex/AGENTS.md` if symlinked into `~/.claude/`, creates a timestamped `.tar.gz` backup of user config before removal, and removes `~/.claude*` and Claude Desktop state.
5. **Public `#DeClaude` Statement PR (`kill-claude pr`):**
   - Dry-run preview by default; refuses dirty trees unless `--allow-dirty`.
   - Optionally runs `sweep` + `guard`, idempotently adds a dated `#DeClaude` notice to `README.md` & `CHANGELOG.md`, and opens a PR via `gh pr create` with `--preset declaude|concise` or `--statement-file`.
   - Optional `--mitnc-note` links [`the-shop/mitnc`](https://github.com/the-shop/mitnc) in the PR review checklist without silently modifying your `LICENSE`.
   - Optional `--mention-org` tags `@anthropics` (never tags unrelated individual handles like `@claude` or `@Anthropic`).
6. **Continuous enforcement going forward:**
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
