"""Universal CI workflows, pre-commit config, and native git hooks blocking Claude/Anthropic."""

from __future__ import annotations

from textwrap import indent

from kill_claude.patterns import BANNED_DIRNAMES, BANNED_FILENAMES

_PATHS = " ".join(
    f"':(icase,glob)**/{name}'" for name in sorted(BANNED_FILENAMES | BANNED_DIRNAMES)
) + " " + " ".join(f"':(icase,glob)**/{name}/**'" for name in sorted(BANNED_DIRNAMES))

_ATTRIBUTION = (
    r"^[[:space:]]*(co-authored-by:[[:space:]]*(claude\[bot\][[:space:]]*<[^>]+>|"
    r"[^<>]*<(noreply|claude-code)@anthropic\.com>)[[:space:]]*$|"
    r"(🤖[[:space:]]*)?generated with \[?claude( code)?\]?([[:space:](]|$)|claude-session-id:)"
)
_KEY_PATTERN = "sk-ant-(api|admin|oat)[A-Za-z0-9_-]{10,}"
_CONTENT = "((^|[^[:alnum:]_])(ANTHROPIC|CLAUDE)_[A-Z0-9_]+|anthropics/claude-code-(base-)?action|(^|[^[:alnum:]_])claude-((sonnet|opus|haiku)(-[0-9]|[^[:alnum:]_]|$)|[0-9])|(^|[^[:alnum:]_])(anthropic|bedrock/anthropic|vertex_ai|openrouter/anthropic|litellm_proxy/anthropic)[/:](anthropic\\.)?claude(-|[^[:alnum:]_]|$)|(^|[^[:alnum:]_])(bedrock|vertex_ai|openrouter)/anthropic($|[^[:alnum:]_])|@anthropic-ai/|@ai-sdk/anthropic|@langchain/anthropic|(^|[[:space:]])(import|from)[[:space:]]+(anthropic|claude_agent_sdk|langchain_anthropic)([^[:alnum:]_]|$)|claude_agent_sdk|github\\.com/anthropics/anthropic-sdk-go|anthropic\\.claude-|claude-plugins-official|api\\.anthropic\\.com)"

_INDEX_CHECK = r"""set -eu
check() {
  status=0
  "$@" >/dev/null || status=$?
  case "$status" in
    0) echo "BLOCKED by kill-claude: prohibited content or attribution." >&2; exit 1 ;;
    1) return 0 ;;
    *) echo "ERROR: policy scan failed." >&2; exit 2 ;;
  esac
}
""" + f"""banned=$(git ls-files -- {_PATHS}) || exit 2
if [ -n "$banned" ]; then
  echo "BLOCKED by kill-claude: prohibited configuration path." >&2
  exit 1
fi
check git grep --cached -I -E '{_KEY_PATTERN}'
check git grep --cached -I -E '{_CONTENT}' -- ':!.githooks/pre-commit' ':!.githooks/commit-msg' ':!.github/workflows/block-anthropic.yml' ':!.gitlab/ci/block-anthropic.yml' ':!.pre-commit-config.yaml' ':!.kill-claude/*'
""" + r"""check git grep --cached -iI -E "(^[[:space:]]*|[\"'])(anthropic|claude-agent-sdk|langchain-anthropic)([\"'<>=!~;[:space:]]|\\[|$)" -- '*requirements*.txt' '*pyproject.toml' '*uv.lock' '*poetry.lock' '*Pipfile*'
"""

_CI_CHECK = _INDEX_CHECK + r"""
range=HEAD
if [ -n "$PUSH_BEFORE" ] && [ "$PUSH_BEFORE" != "0000000000000000000000000000000000000000" ]; then
  range="$PUSH_BEFORE..HEAD"
fi
""" + f"""bad=$(git log "$range" --format=%H --extended-regexp --regexp-ignore-case --grep='{_ATTRIBUTION}' -1) || exit 2
if [ -n "$bad" ]; then
  echo "BLOCKED by kill-claude: prohibited commit attribution." >&2
  exit 1
fi
""" + """for script in .kill-claude/check-*.sh; do
  [ -f "$script" ] || continue
  sh "$script"
done
"""

GITHUB_WORKFLOW_YML = """\
# Managed by kill-claude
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

      - name: Check tracked paths, content and attribution
        env:
          PUSH_BEFORE: ${{ github.event.pull_request.base.sha || github.event.before }}
        run: |
""" + indent(_CI_CHECK, " " * 10)

GITLAB_CI_YML = """\
# Managed by kill-claude
# Include from your root .gitlab-ci.yml
block_anthropic:
  stage: test
  image:
    name: alpine/git:latest
    entrypoint: [""]
  variables:
    GIT_DEPTH: "0"
  script:
    - |
      export PUSH_BEFORE="$CI_COMMIT_BEFORE_SHA"
      if [ -n "$CI_MERGE_REQUEST_DIFF_BASE_SHA" ]; then export PUSH_BEFORE="$CI_MERGE_REQUEST_DIFF_BASE_SHA"; fi
""" + indent(_CI_CHECK, " " * 6)

PRE_COMMIT_HOOK_SH = """\
#!/usr/bin/env sh
# Installed by kill-claude
""" + _INDEX_CHECK

COMMIT_MSG_HOOK_SH = f"""\
#!/usr/bin/env sh
# Installed by kill-claude
set -eu
status=0
grep -iE '{_ATTRIBUTION}' "$1" >/dev/null || status=$?
case "$status" in
  0) echo "BLOCKED by kill-claude: prohibited commit attribution." >&2; exit 1 ;;
  1) exit 0 ;;
  *) exit 2 ;;
esac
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
