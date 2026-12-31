"""Canonical Claude/Anthropic detection patterns across repos, history, and machines."""

from __future__ import annotations

import re

# Repository config files and directories owned by Claude Code / Anthropic plugins
BANNED_FILENAMES: frozenset[str] = frozenset({
    "claude.md",
    "claude.local.md",
    ".claudeignore",
})

BANNED_DIRNAMES: frozenset[str] = frozenset({
    ".claude",
    ".claude-plugin",
})

# Directories pruned during workspace scanning
PRUNE_DIRS: frozenset[str] = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    ".turbo",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "vendor",
    "Pods",
    "DerivedData",
    ".gradle",
    "bin",
    "obj",
})

# Regex patterns matched in source files / manifests / workflows
BANNED_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("anthropic_api_key", re.compile(r"\bsk-ant-(?:api|admin|oat)[A-Za-z0-9_-]{10,}")),
    ("claude_model", re.compile(r"\bclaude-(?:(?:sonnet|opus|haiku)(?:-\d[\w.-]*)?|\d[\w.-]*)\b", re.I)),
    (
        "anthropic_provider_route",
        re.compile(
            r"\b(?:anthropic|bedrock/anthropic|vertex_ai|openrouter/anthropic|litellm_proxy/anthropic)"
            r"[/:](?:anthropic\.)?claude(?:-[a-z0-9._-]+)?\b|\b(?:bedrock|vertex_ai|openrouter)/anthropic\b",
            re.I,
        ),
    ),
    (
        "claude_reference",
        # Case-sensitive boundaries avoid matching "misanthropic" / "Claudette" / "kill-claude" while catching
        # camelCase/PascalCase/snake_case identifiers like ClaudeClient, useClaudeClient, anthropicClient, claude_client.
        re.compile(
            r"(?<!kill-)(?<!kill_)(?:(?<![A-Za-z])(?:[Cc]laude|CLAUDE|[Aa]nthropic|ANTHROPIC)|(?<=[a-z])(?:Claude|Anthropic))(?![a-z])"
        ),
    ),
    ("anthropic_endpoint", re.compile(r"\bapi\.anthropic\.com\b", re.I)),
    ("anthropic_env_var", re.compile(r"\b(?:ANTHROPIC|CLAUDE)_[A-Z0-9_]+\b")),
    ("anthropic_js_sdk", re.compile(r"""['"]@anthropic-ai/[a-z0-9._-]+['"]|['"]@ai-sdk/anthropic['"]|['"]@langchain/anthropic['"]""")),
    ("anthropic_py_sdk", re.compile(r"(?:^|\s)(?:import|from)\s+(?:anthropic|claude_agent_sdk|langchain_anthropic)\b")),
    ("anthropic_go_sdk", re.compile(r"github\.com/anthropics/anthropic-sdk-go")),
    ("anthropic_bedrock_model", re.compile(r"\banthropic\.claude-[a-z0-9._-]+")),
    ("anthropic_gh_action", re.compile(r"anthropics/claude-code-action|anthropics/claude-code-base-action")),
    ("claude_plugin_marketplace", re.compile(r"claude-plugins-official|anthropics/claude-plugins")),
)

# Exact path components shared by inspection, rewriting and guards.
HISTORY_BANNED_PATH_REGEX = r"(?i)(^|/)(claude\.md|claude\.local\.md|\.claudeignore)$|(^|/)(\.claude|\.claude-plugin)(/|$)"
# Match known bot attribution, not humans whose names begin with Claude.
BANNED_COMMIT_PATTERNS = (
    r"(?im)^[ \t]*Co-Authored-By:[ \t]*(?:claude\[bot\][ \t]*<[^>\r\n]+>|[^\r\n]*<(?:noreply|claude-code)@anthropic\.com>)[ \t]*(?:\r?\n|$)",
    r"(?im)^[ \t]*(?:🤖[ \t]*)?Generated with \[?Claude(?: Code)?\]?(?=[ \t(\r\n]|$)[^\r\n]*(?:\r?\n|$)",
    r"(?im)^[ \t]*Claude-Session-Id:[^\r\n]*(?:\r?\n|$)",
)
BANNED_COMMIT_CHECK_RE = re.compile("|".join(f"(?:{p.removeprefix('(?im)')})" for p in BANNED_COMMIT_PATTERNS), re.I | re.M)

# Machine-level Claude/Anthropic traces (macOS & Linux)
MACHINE_TRACE_PATHS: tuple[str, ...] = (
    "~/.claude",
    "~/.claude.json",
    "~/.claude.json.backup",
    "~/.config/claude",
    "~/.config/Claude",
    "~/.cache/claude-cli-nodejs",
    "~/.local/share/claude",
    "~/Library/Caches/claude-cli-nodejs",
    "~/Library/Logs/Claude",
    "~/Library/Application Support/Claude",
    "~/Library/Caches/com.anthropic.claudefordesktop",
    "~/Library/Caches/com.anthropic.claudefordesktop.ShipIt",
    "~/Library/Preferences/com.anthropic.claudefordesktop.plist",
    "~/Library/Saved Application State/com.anthropic.claudefordesktop.savedState",
    "/Applications/Claude.app",
)

# History paths purged by git-filter-repo
HISTORY_BANNED_PATHS: tuple[str, ...] = (
    "CLAUDE.md",
    "CLAUDE.local.md",
    ".claude",
    ".claude-plugin",
    ".claudeignore",
)
