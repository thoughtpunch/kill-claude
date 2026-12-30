"""Universal CI workflows, pre-commit config, and native git hooks blocking Claude/Anthropic."""

from __future__ import annotations

GITHUB_WORKFLOW_YML = """\
name: Block Anthropic & Claude

on:
  push:
  pull_request:

jobs:
  block-anthropic:
    name: Enforce No-Anthropic / No-Claude Policy
    runs-on: ubuntu-latest
    steps:
      - name: Checkout full history for PR/commit checks
        uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - name: Block Claude config files, skills, and plugins
        run: |
          set -euo pipefail
          BANNED=$(git ls-files | grep -iE '(^|/)(CLAUDE\\.md|CLAUDE\\.local\\.md|\\.claudeignore|\\.claude/|\\.claude-plugin/)' || true)
          if [ -n "$BANNED" ]; then
            echo "::error::Banned Claude/Anthropic files detected:"
            echo "$BANNED"
            exit 1
          fi

      - name: Block Claude commit trailers (Co-Authored-By / Generated with Claude Code)
        env:
          EVENT_NAME: ${{ github.event_name }}
          PUSH_BEFORE: ${{ github.event.before }}
          PR_BASE_REF: ${{ github.base_ref }}
        run: |
          set -euo pipefail
          if [ "$EVENT_NAME" = "pull_request" ]; then
            LOG_ARGS="origin/${PR_BASE_REF}..HEAD"
          elif [ -n "$PUSH_BEFORE" ] && [ "$PUSH_BEFORE" != "0000000000000000000000000000000000000000" ] && git cat-file -e "${PUSH_BEFORE}^{commit}" 2>/dev/null; then
            LOG_ARGS="${PUSH_BEFORE}..HEAD"
          else
            LOG_ARGS="HEAD"
          fi
          BAD=$(git log "$LOG_ARGS" --format="%H %s%n%b" | grep -iE '(co-authored-by:[[:space:]]*claude|noreply@anthropic\\.com|generated with \\[?claude code\\]?|claude-session-id:)' || true)
          if [ -n "$BAD" ]; then
            echo "::error::Banned Claude commit attribution detected:"
            echo "$BAD"
            exit 1
          fi

      - name: Block Anthropic SDKs, API keys, and Bedrock Claude model IDs (redacted output)
        run: |
          set -euo pipefail
          HITS=$(git grep -nI -E '(sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}|ANTHROPIC_API_KEY|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)\\b|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|anthropics/claude-code-action|claude-plugins-official)' -- ':!.github/workflows/block-anthropic.yml' ':!.gitlab/ci/block-anthropic.yml' ':!.githooks/*' ':!.pre-commit-config.yaml' ':!.kill-claude/*' ':!*kill_claude/patterns.py' ':!tests/*' | cut -d: -f1,2 || true)
          if [ -n "$HITS" ]; then
            echo "::error::Banned Anthropic/Claude SDK, secret, or plugin reference detected at (line content redacted):"
            echo "$HITS"
            exit 1
          fi

      - name: Run installed .kill-claude stack guards
        run: |
          set -euo pipefail
          if [ -d .kill-claude ]; then
            for script in .kill-claude/check-*.sh; do
              if [ -x "$script" ]; then
                "$script"
              fi
            done
          fi
"""

GITLAB_CI_YML = """\
# Include from your root .gitlab-ci.yml:
#   include:
#     - local: '.gitlab/ci/block-anthropic.yml'
block_anthropic:
  stage: test
  image: alpine/git:latest
  script:
    - |
      set -eu
      if git ls-files | grep -iE '(^|/)(CLAUDE\\.md|CLAUDE\\.local\\.md|\\.claudeignore|\\.claude/|\\.claude-plugin/)'; then
        echo "ERROR: Banned Claude/Anthropic configuration detected."
        exit 1
      fi
      if git log -n 20 --format="%B" | grep -iE '(co-authored-by:[[:space:]]*claude|noreply@anthropic\\.com|generated with \\[?claude code\\]?|claude-session-id:)'; then
        echo "ERROR: Banned Claude commit trailer detected."
        exit 1
      fi
      HITS=$(git grep -nI -E '(sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}|ANTHROPIC_API_KEY|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)\\b|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|claude-plugins-official)' -- ':!.gitlab/ci/block-anthropic.yml' ':!.github/workflows/block-anthropic.yml' ':!.githooks/*' ':!.kill-claude/*' | cut -d: -f1,2 || true)
      if [ -n "$HITS" ]; then
        echo "ERROR: Banned Anthropic/Claude reference detected at (line content redacted):"
        echo "$HITS"
        exit 1
      fi
      if [ -d .kill-claude ]; then
        for script in .kill-claude/check-*.sh; do
          if [ -x "$script" ]; then
            "$script"
          fi
        done
      fi
"""

PRE_COMMIT_HOOK_SH = """\
#!/usr/bin/env sh
# Installed by kill-claude: blocks staged Claude/Anthropic files, skills, plugins, and SDKs.
set -eu

STAGED_FILES="$(git diff --cached --name-only --diff-filter=ACMR)"
[ -z "$STAGED_FILES" ] && exit 0

BANNED_PATHS="$(printf '%s\n' "$STAGED_FILES" | grep -iE '(^|/)(CLAUDE\\.md|CLAUDE\\.local\\.md|\\.claudeignore|\\.claude/|\\.claude-plugin/)' || true)"
if [ -n "$BANNED_PATHS" ]; then
  echo "BLOCKED by kill-claude: Claude/Anthropic files are forbidden in this repository:" >&2
  printf '%s\n' "$BANNED_PATHS" >&2
  exit 1
fi

STAGED_DIFF="$(git diff --cached -U0 -- ':!.githooks/*' ':!.github/workflows/block-anthropic.yml' ':!.gitlab/ci/block-anthropic.yml' ':!.pre-commit-config.yaml' ':!.kill-claude/*' || true)"
if printf '%s\n' "$STAGED_DIFF" | grep -E '^\\+' | grep -vE '^\\+\\+\\+' | grep -qE '(sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}|ANTHROPIC_API_KEY|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)\\b|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|claude-plugins-official)'; then
  echo "BLOCKED by kill-claude: Anthropic/Claude SDK, API key, or plugin reference found in staged diff." >&2
  exit 1
fi

if [ -d .kill-claude ]; then
  for script in .kill-claude/check-*.sh; do
    if [ -x "$script" ]; then
      "$script"
    fi
  done
fi
"""

COMMIT_MSG_HOOK_SH = """\
#!/usr/bin/env sh
# Installed by kill-claude: blocks Claude Co-Authored-By and Generated-with commit trailers.
set -eu

MSG_FILE="${1:?commit message path required}"
if grep -iqE '(co-authored-by:[[:space:]]*claude|noreply@anthropic\\.com|generated with \\[?claude code\\]?|claude-session-id:)' "$MSG_FILE"; then
  echo "BLOCKED by kill-claude: Commit message contains forbidden Claude/Anthropic attribution." >&2
  exit 1
fi
"""

PRE_COMMIT_CONFIG_SNIPPET = """\
# Managed by kill-claude (https://github.com/thoughtpunch/kill-claude)
repos:
  - repo: local
    hooks:
      - id: kill-claude-files-and-sdks
        name: Block Claude/Anthropic files, skills, plugins, and SDKs
        entry: .githooks/pre-commit
        language: script
        pass_filenames: false
      - id: kill-claude-commit-msg
        name: Block Claude commit attribution trailers
        entry: .githooks/commit-msg
        language: script
        stages: [commit-msg]
"""


def generate_universal_guards() -> dict[str, tuple[str, bool]]:
    """Return mapping of relative_path -> (file_content, is_executable)."""
    return {
        ".github/workflows/block-anthropic.yml": (GITHUB_WORKFLOW_YML, False),
        ".gitlab/ci/block-anthropic.yml": (GITLAB_CI_YML, False),
        ".githooks/pre-commit": (PRE_COMMIT_HOOK_SH, True),
        ".githooks/commit-msg": (COMMIT_MSG_HOOK_SH, True),
        ".pre-commit-config.yaml": (PRE_COMMIT_CONFIG_SNIPPET, False),
    }
