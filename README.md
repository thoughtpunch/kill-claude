# kill-claude

Move repository instructions, commands, skills and supported MCP configuration to `AGENTS.md`,
`.agents/` and `.codex/`. Inspect remaining references, optionally rewrite selected Git paths
and attribution, and generate guards for future commits.

## What a clean scan covers

`scan` walks nested repositories and checks supported text files, including dotenv files,
ignore rules, common lockfiles, manifests and workflow definitions. The history check looks for
selected configuration paths, bot attribution, local `claude/` branches and changes containing
known key, workflow or endpoint patterns. Findings include documentation and comments. Review
the rule and location before editing. Exact copies of generated guard files are exempt from
working-tree content checks because they contain the prohibited patterns by design.

`sweep` operates on the selected repository. Run it separately in each nested repository.
It preserves application code, dependency declarations, workflow files and prose for manual
review. `--force-delete` permits removal of unmigrated configuration, including local settings.
Inspect the preview and archive first. Commit reviewed migration changes before rewriting history.

`history` removes selected paths and message trailers. Historical blobs in other files,
including workflows and MCP configurations, identities, branches and tags can still require
manual review. Exit 2 after a rewrite means findings or scan errors remain. The printed push
commands use explicit leases on the original local branch tips. A different remote tip requires
manual reconciliation. No tags are pushed. GitHub PRs, comments, forks, cached refs, apps and
hosted secrets require separate review. Rotate credentials that were committed.

For session archival, restoration and software removal see
[0xSero/claude-exit](https://github.com/0xSero/claude-exit).
For a separate device inspection check see
[LayoutXML/Umber-Finch-check](https://github.com/LayoutXML/Umber-Finch-check).
These tools run independently. Machine scanning covers known filesystem paths.
Review alternate profiles, editor extensions, installed binaries and OS credential stores separately.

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
kill-claude sweep . --apply           # Migrate CLAUDE.md/.claude/.mcp.json -> AGENTS.md/.agents/.codex
## Review and commit the sweep first
kill-claude history . --apply         # Mirror-backup + git-filter-repo purge of Claude paths & Co-Authored-By trailers
kill-claude guard .                   # Auto-detect stacks & install CI + git hooks + native linter bans
kill-claude guard . --all-stacks      # Install ban configs for all Top-20 languages & frameworks
kill-claude pr . --mitnc-note         # Dry-run preview of a #DeClaude statement PR (README + CHANGELOG + sweep)
kill-claude pr . --with-guards --mitnc-note --apply  # Commit, push branch, and open the PR via `gh`
```

---

## What It Sweeps & Bans

1. **Repository configs & plugins:** `CLAUDE.md`, `CLAUDE.local.md`, `.claudeignore`, `.claude/` (skills, commands, hooks, settings), `.claude-plugin/`, `.mcp.json` (supported entries migrate to `AGENTS.md`, `.agents/skills/`, `.agents/mcp_config.json`, `.codex/config.toml`, and native `plugin.json` before deletion, with unsupported entries retained by default).
2. **Reverse-symlink protection:** Automatically promotes `AGENTS.md -> CLAUDE.md` symlinks to standalone files before deleting `CLAUDE.md`.
3. **Git history (opt-in):** Uses `git-filter-repo` after creating a full `git clone --mirror` backup to purge historical `CLAUDE.md`/`.claude/` paths and strip `Co-Authored-By: Claude` / `Generated with Claude Code` trailers. Never force-pushes automatically.
4. **Local machine cleanup (`--machine`):** Repairs `~/.codex/AGENTS.md` if symlinked into `~/.claude/`, creates a timestamped `.tar.gz` backup of user config before removal, and removes known configuration and Desktop state. Alternate profiles and editor extensions are review-only.
5. **Public `#DeClaude` Statement PR (`kill-claude pr`):**
   - Dry-run preview by default; publishing requires a clean base branch. The dirty-tree override applies to previews only. Migrate MCP and ignored sources separately before publishing. Guard generation during PR creation leaves local hook activation to the owner.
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
- Local hooks inspect the entire Git index, including existing tracked content. They are
  advisory safeguards, not proof that an AI provider cannot be accessed.
  Stack detection searches monorepos, but native configuration fragments and
  shell scripts may still need project-specific paths and integration.
