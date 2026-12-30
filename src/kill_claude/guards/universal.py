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
    permissions:
      contents: read
    steps:
      - name: Checkout full history for PR/commit checks
        uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false

      - name: Block Claude config files, skills, and plugins
        run: |
          set -euo pipefail
          BANNED=$(git ls-files | grep -iE '(^|/)(CLAUDE\\.md$|CLAUDE\\.local\\.md$|\\.claudeignore$|\\.claude(/|$)|\\.claude-plugin(/|$))' || true)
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
          BAD=$(git log "$LOG_ARGS" --format="%B" | grep -iE '(^[[:space:]]*co-authored-by:[[:space:]]*(claude( code)?[[:space:]]*<[^>]+>|[^<>]*<(noreply|claude-code)@anthropic\\.com>)|^[[:space:]]*(🤖[[:space:]]*)?generated with \\[?claude code\\]?|^[[:space:]]*claude-session-id:)' || true)
          if [ -n "$BAD" ]; then
            echo "::error::Banned Claude commit attribution detected:"
            exit 1
          fi

      - name: Block Anthropic SDKs, API keys, and Bedrock Claude model IDs (redacted output)
        run: |
          set -euo pipefail
          STATUS=0
          git grep -qI -E '(sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}|ANTHROPIC_API_KEY|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)([^[:alnum:]_]|$)|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|anthropics/claude-code-action|claude-plugins-official|api\\.anthropic\\.com)' -- ':!.github/workflows/block-anthropic.yml' ':!.gitlab/ci/block-anthropic.yml' ':!.githooks/*' ':!.pre-commit-config.yaml' ':!.kill-claude/*' ':!*kill_claude/patterns.py' || STATUS=$?
          if [ "$STATUS" -eq 0 ]; then
            echo "::error::Banned Anthropic/Claude SDK, secret, or plugin reference detected (source redacted)."
            exit 1
          elif [ "$STATUS" -ne 1 ]; then
            echo "ERROR: Git content scan failed." >&2
            exit 2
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
      if git ls-files | grep -iE '(^|/)(CLAUDE\\.md$|CLAUDE\\.local\\.md$|\\.claudeignore$|\\.claude(/|$)|\\.claude-plugin(/|$))'; then
        echo "ERROR: Banned Claude/Anthropic configuration detected."
        exit 1
      fi
      if git log -n 20 --format="%B" | grep -iE '(^[[:space:]]*co-authored-by:[[:space:]]*(claude( code)?[[:space:]]*<[^>]+>|[^<>]*<(noreply|claude-code)@anthropic\\.com>)|^[[:space:]]*(🤖[[:space:]]*)?generated with \\[?claude code\\]?|^[[:space:]]*claude-session-id:)'; then
        echo "ERROR: Banned Claude commit trailer detected."
        exit 1
      fi
      STATUS=0
      git grep -qI -E '(sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}|ANTHROPIC_API_KEY|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)([^[:alnum:]_]|$)|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|claude-plugins-official|api\\.anthropic\\.com)' -- ':!.gitlab/ci/block-anthropic.yml' ':!.github/workflows/block-anthropic.yml' ':!.githooks/*' ':!.pre-commit-config.yaml' ':!.kill-claude/*' || STATUS=$?
      if [ "$STATUS" -eq 0 ]; then
        echo "ERROR: Banned Anthropic/Claude reference detected (source redacted)."
        exit 1
      elif [ "$STATUS" -ne 1 ]; then
        echo "ERROR: Git content scan failed." >&2
        exit 2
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

BANNED_PATHS="$(printf '%s\n' "$STAGED_FILES" | grep -iE '(^|/)(CLAUDE\\.md$|CLAUDE\\.local\\.md$|\\.claudeignore$|\\.claude(/|$)|\\.claude-plugin(/|$))' || true)"
if [ -n "$BANNED_PATHS" ]; then
  echo "BLOCKED by kill-claude: Claude/Anthropic files are forbidden in this repository." >&2
  exit 1
fi

# Scan staged blobs, never the mutable working tree or diff prefixes.
status=0
git grep --cached -qI -E '(sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}|ANTHROPIC_API_KEY|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)([^[:alnum:]_]|$)|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|claude-plugins-official|api\\.anthropic\\.com)' -- ':!.githooks/*' ':!.github/workflows/block-anthropic.yml' ':!.gitlab/ci/block-anthropic.yml' ':!.pre-commit-config.yaml' ':!.kill-claude/*' || status=$?
case "$status" in
  0) echo "BLOCKED by kill-claude: forbidden SDK, key, or provider reference in staged index." >&2; exit 1 ;;
  1) ;;
  *) echo "ERROR: kill-claude could not scan the Git index." >&2; exit 2 ;;
esac
# Native stack scripts run in CI against the committed tree, not unstaged local files.

"""

COMMIT_MSG_HOOK_SH = """\
#!/usr/bin/env sh
# Installed by kill-claude: blocks Claude Co-Authored-By and Generated-with commit trailers.
set -eu

MSG_FILE="${1:?commit message path required}"
if grep -iqE '(^[[:space:]]*co-authored-by:[[:space:]]*(claude( code)?[[:space:]]*<[^>]+>|[^<>]*<(noreply|claude-code)@anthropic\\.com>)|^[[:space:]]*(🤖[[:space:]]*)?generated with \\[?claude code\\]?|^[[:space:]]*claude-session-id:)' "$MSG_FILE"; then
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
