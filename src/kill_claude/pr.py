"""Create a clean #DeClaude statement PR with idempotent README.md & CHANGELOG.md updates."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from kill_claude.guards.registry import install_guards
from kill_claude.sweeper import _ensure_safe_dest, _inventory, sweep_repo

DEFAULT_BRANCH = "chore/declaude-remove-anthropic"
DEFAULT_PR_TITLE = "chore(declaude): remove Claude/Anthropic and migrate to vendor-neutral AGENTS.md"

ECOSYSTEM_REFS = """\
### Ecosystem & References (#DeClaude)
- **Open agent standards:** [`AGENTS.md`](https://github.com/agentsmd/agents.md) & [Open Agent Skills](https://github.com/vercel-labs/skills) (`.agents/skills/`)
- **Device telemetry investigation:** [`LiteLoaderCC/claude-risk-control-report`](https://github.com/LiteLoaderCC/claude-risk-control-report)
- **License movement:** [`the-shop/mitnc`](https://github.com/the-shop/mitnc) (MIT + No Capture License — informational link; this PR does **not** alter this repository's license)
- **Automated cleanup & CI guards:** [`thoughtpunch/kill-claude`](https://github.com/thoughtpunch/kill-claude)
"""

PRESETS: dict[str, dict[str, str]] = {
    "declaude": {
        "readme_section": """\
## Agent Policy (#DeClaude — {date})

As of **{date}**, this repository targets a transition from Claude and Anthropic tooling to vendor-neutral [`AGENTS.md`](https://github.com/agentsmd/agents.md) and `.agents/` workflows for other cloud and local LLM providers.

This decision reflects three core concerns shared across the `#DeClaude` developer movement:
1. **Privacy & Trust:** Undisclosed client-side device inspection and telemetry in Claude Desktop ([`LiteLoaderCC/claude-risk-control-report`](https://github.com/LiteLoaderCC/claude-risk-control-report)).
2. **Research Freedom:** Asymmetric restrictions blocking external AI research while exempting internal models.
3. **Developer Autonomy:** Reports of unilateral model overrides and undisclosed restrictions interfering with developer workflows.
""",
        "changelog_entry": """\
## [Unreleased] - {date}

### Policy
- **#DeClaude:** Review Claude / Anthropic configuration (`CLAUDE.md`, `.claude/`, `.claude-plugin/`, `.mcp.json`) due to privacy/telemetry, research-freedom, and developer-autonomy concerns.

### Changed
- Migrate agent instructions, skills, commands, and MCP configurations to vendor-neutral `AGENTS.md`, `.agents/`, and `.codex/` for non-Anthropic LLM providers.
""",
        "pr_body": """\
## Summary (#DeClaude — {date})

As of **{date}**, this pull request proposes moving from Claude and Anthropic configuration to vendor-neutral [`AGENTS.md`](https://github.com/agentsmd/agents.md) and `.agents/` workflows exclusively with other cloud/local LLM providers.

### Why We Are Making This Change
1. **Privacy & Trust:** Undisclosed client-side device scanning and telemetry in Claude Desktop ([`LiteLoaderCC/claude-risk-control-report`](https://github.com/LiteLoaderCC/claude-risk-control-report)).
2. **Research Freedom:** Asymmetric restrictions blocking external AI research while exempting internal models.
3. **Developer Autonomy:** Concerns over unilateral model overrides and undisclosed workflow restrictions.

### Scope
Review the file diff for the proposed changes and any remaining manual migration steps.
{guards_bullet}
{mitnc_section}
{ecosystem_refs}
{mention_line}
""",
        "pr_comment": (
            "{mention_prefix}As of {date}, this repository is transitioning away from Claude and Anthropic tooling "
            "(#DeClaude) due to privacy/telemetry, research-freedom, and developer-autonomy concerns. "
            "Going forward, we use vendor-neutral `AGENTS.md` / `.agents/` with other cloud and local "
            "LLM providers exclusively. Generated with `thoughtpunch/kill-claude`."
        ),
    },
    "concise": {
        "readme_section": """\
## Agent Policy ({date})

As of **{date}**, this repository is moving toward vendor-neutral `AGENTS.md` and `.agents/` configuration exclusively with alternative LLM providers.
""",
        "changelog_entry": """\
## [Unreleased] - {date}

### Policy
- Transition away from Claude/Anthropic configuration and tooling.

### Changed
- Adopt vendor-neutral `AGENTS.md` and `.agents/` configuration.
""",
        "pr_body": """\
## Summary ({date})

Proposes migrating agent configuration to vendor-neutral `AGENTS.md` and `.agents/` for alternative LLM providers.
{guards_bullet}
{mitnc_section}
{mention_line}
""",
        "pr_comment": (
            "{mention_prefix}Transition away from Claude/Anthropic configuration as of {date} and move to "
            "vendor-neutral `AGENTS.md` / `.agents/` for alternative LLM providers."
        ),
    },
}

MITNC_NOTE = """\
### Optional License Review (Not Applied Automatically)
- If your maintainers wish to evaluate an explicit anti-capture software license, review [`the-shop/mitnc`](https://github.com/the-shop/mitnc) (MIT + No Capture License, MITNC-1.1). This PR intentionally leaves your existing `LICENSE` untouched so copyright holders can make any licensing decision separately.
"""


@dataclass(frozen=True)
class GitHostInfo:
    provider: str  # "github" | "gitlab" | "bitbucket" | "gitea" | "azure" | "generic" | "none"
    label: str
    remote_url: str = ""
    web_base_url: str = ""
    host_name: str = ""
    repo_path: str = ""
    is_local_path: bool = False

    def compare_url(self, base_branch: str, head_branch: str) -> str | None:
        if not self.web_base_url:
            return None
        b = quote(base_branch, safe="")
        h = quote(head_branch, safe="")
        if self.provider == "github":
            return f"{self.web_base_url}/compare/{b}...{h}?expand=1"
        if self.provider == "gitlab":
            return (
                f"{self.web_base_url}/-/merge_requests/new"
                f"?merge_request%5Bsource_branch%5D={h}&merge_request%5Btarget_branch%5D={b}"
            )
        if self.provider == "bitbucket":
            return f"{self.web_base_url}/pull-requests/new?source={h}&dest={b}"
        if self.provider == "gitea":
            return f"{self.web_base_url}/compare/{b}...{h}"
        if self.provider == "azure":
            return f"{self.web_base_url}/pullrequestcreate?sourceRef={h}&targetRef={b}"
        return f"{self.web_base_url}/compare/{b}...{h}"


def _sanitize_url(url: str) -> str:
    """Strip embedded credentials and sensitive query/fragment tokens from any URL."""
    raw = url.strip()
    if "://" not in raw:
        return re.sub(r"^[^@\s:]+:[^@\s]+@", "", raw)
    parsed = urlparse(raw)
    if not parsed.hostname:
        return _URL_CREDS_RE.sub(r"\1", raw)
    host_port = f"{parsed.hostname}:{parsed.port}" if parsed.port else parsed.hostname
    return f"{parsed.scheme.lower()}://{host_port}{parsed.path}"


def parse_git_host(remote_url: str) -> GitHostInfo:
    """Detect Git hosting provider and normalized HTTPS web base URL from any SSH/HTTPS remote."""
    raw = remote_url.strip()
    if not raw:
        return GitHostInfo(provider="none", label="Local only")

    host = ""
    port: int | None = None
    path = ""
    scheme = "https"

    # SCP-style SSH: git@gitlab.com:org/sub/repo.git (or user:pass@host:path)
    scp = re.match(r"^(?:[^@\s]+@)?([A-Za-z0-9._-]+):(.+)$", raw)
    if scp and "://" not in raw and not raw.startswith("/"):
        host = scp.group(1).lower()
        path = scp.group(2).strip("/")
    elif "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme.lower() == "file":
            return GitHostInfo(provider="generic", label="Git remote", remote_url=parsed.path, is_local_path=True)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        path = parsed.path.strip("/")
        if parsed.scheme.lower() in {"http", "https"}:
            scheme = parsed.scheme.lower()
    else:
        return GitHostInfo(provider="generic", label="Git remote", remote_url=raw, is_local_path=True)

    if path.endswith(".git"):
        path = path[:-4]

    # Normalize Azure DevOps SSH (ssh.dev.azure.com:v3/org/project/repo) to HTTPS browser path
    web_host = host
    web_path = path
    if host == "ssh.dev.azure.com":
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 4 and parts[0] == "v3":
            web_host = "dev.azure.com"
            web_path = f"{parts[1]}/{parts[2]}/_git/{'/'.join(parts[3:])}"

    netloc = f"{web_host}:{port}" if (port and scheme in {"http", "https"}) else web_host
    web_base = f"{scheme}://{netloc}/{web_path}" if web_host and web_path else ""
    safe_remote = web_base or _sanitize_url(raw)

    if host == "github.com" or "github" in host:
        return GitHostInfo(
            provider="github", label="GitHub", remote_url=safe_remote, web_base_url=web_base, host_name=host, repo_path=path
        )
    if host == "gitlab.com" or "gitlab" in host:
        return GitHostInfo(
            provider="gitlab", label="GitLab", remote_url=safe_remote, web_base_url=web_base, host_name=host, repo_path=path
        )
    if host == "bitbucket.org" or "bitbucket" in host:
        return GitHostInfo(
            provider="bitbucket", label="Bitbucket", remote_url=safe_remote, web_base_url=web_base, host_name=host, repo_path=path
        )
    if host in {"codeberg.org"} or "gitea" in host or "forgejo" in host:
        lbl = "Codeberg" if host == "codeberg.org" else "Gitea/Forgejo"
        return GitHostInfo(
            provider="gitea", label=lbl, remote_url=safe_remote, web_base_url=web_base, host_name=host, repo_path=path
        )
    if "dev.azure.com" in host or "visualstudio.com" in host:
        return GitHostInfo(
            provider="azure", label="Azure DevOps", remote_url=safe_remote, web_base_url=web_base, host_name=web_host, repo_path=web_path
        )
    return GitHostInfo(
        provider="generic", label=host or "Git remote", remote_url=safe_remote, web_base_url=web_base, host_name=host, repo_path=path
    )


def detect_git_host(repo: Path) -> GitHostInfo:
    """Detect the hosting provider for a repository's 'origin' remote."""
    if not (repo / ".git").exists():
        return GitHostInfo(provider="none", label="Local only")
    out = _run(["git", "remote", "get-url", "origin"], cwd=repo, timeout=10)
    if out.returncode != 0 or not out.stdout.strip():
        return GitHostInfo(provider="none", label="No origin remote")
    return parse_git_host(out.stdout.strip())


@dataclass
class StatementPRResult:
    repo: Path
    dry_run: bool
    preset: str
    branch: str
    base_branch: str | None = None
    pr_title: str = DEFAULT_PR_TITLE
    pr_body: str = ""
    pr_comment: str = ""
    pr_url: str | None = None
    pr_manual_url: str | None = None
    pr_host: str | None = None
    files_updated: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


_URL_CREDS_RE = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^/@\s]+@")


def _redact_stderr(text: str) -> str:
    """Redact userinfo credentials in remote URLs before surfacing git errors."""
    return _URL_CREDS_RE.sub(r"\1***@", text.strip())


def _run(
    cmd: list[str], cwd: Path, timeout: int = 90, *, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=cwd, input=input_text, capture_output=True, text=True, timeout=timeout, check=False
    )


def _is_advisory_sweep_warning(warning: str) -> bool:
    """Return True for post-sweep manual review advisories that should NOT block opening a migration PR."""
    advisory_prefixes = (
        "Review remaining content:",
        "Remaining configuration:",
        "No safe portable equivalent for ",
        "Skipped oversized file:",
    )
    return warning.startswith(advisory_prefixes)


def _blocking_sweep_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if not _is_advisory_sweep_warning(w)]
def _find_gitignored_paths(repo: Path, rel_paths: list[str]) -> tuple[list[str], str | None]:
    """Return paths matched by .gitignore via NUL-delimited stdin (no pathspec magic)."""
    if not rel_paths:
        return [], None
    payload = "\0".join(rel_paths) + "\0"
    chk = _run(["git", "check-ignore", "--stdin", "-z"], cwd=repo, input_text=payload)
    if chk.returncode == 1:
        return [], None
    if chk.returncode == 0:
        return [p for p in chk.stdout.split("\0") if p], None
    return [], f"Unable to verify .gitignore rules ({chk.stderr.strip() or f'exit {chk.returncode}'})."


def render_statement(
    *,
    preset: str = "declaude",
    date_str: str | None = None,
    custom_statement: str | None = None,
    include_guards: bool = False,
    mitnc_note: bool = False,
    mention_org: bool = False,
) -> dict[str, str]:
    """Render README notice, CHANGELOG entry, PR body, and optional PR comment."""
    date = date_str or datetime.now(UTC).strftime("%Y-%m-%d")
    if preset not in PRESETS and not custom_statement:
        raise ValueError(f"Unknown preset '{preset}'. Choose from {sorted(PRESETS)} or pass --statement-file.")

    guards_bullet = (
        "- Generated CI workflows, hooks, and native linter fragments via `kill-claude guard`."
        if include_guards
        else ""
    )
    mitnc_section = MITNC_NOTE if mitnc_note else ""
    # Note: @claude and @Anthropic are unrelated individual GitHub users; only @anthropics is Anthropic's org.
    mention_line = (
        "cc @anthropics — moving forward exclusively with other cloud/local LLM providers."
        if mention_org
        else ""
    )
    mention_prefix = "@anthropics — " if mention_org else ""

    if custom_statement:
        body = custom_statement.strip() + "\n"
        if mitnc_section:
            body += "\n" + mitnc_section
        if mention_line:
            body += "\n" + mention_line + "\n"
        return {
            "readme_section": f"## Agent Policy ({date})\n\n{custom_statement.strip()}\n",
            "changelog_entry": f"## [Unreleased] - {date}\n\n### Changed\n- {custom_statement.strip().splitlines()[0]}\n",
            "pr_body": body,
            "pr_comment": f"{mention_prefix}{custom_statement.strip()}",
        }

    tpl = PRESETS[preset]
    ctx = {
        "date": date,
        "guards_bullet": guards_bullet,
        "mitnc_section": mitnc_section,
        "ecosystem_refs": ECOSYSTEM_REFS,
        "mention_line": mention_line,
        "mention_prefix": mention_prefix,
    }
    return {
        "readme_section": tpl["readme_section"].format(**ctx),
        "changelog_entry": tpl["changelog_entry"].format(**ctx),
        "pr_body": "\n".join(line for line in tpl["pr_body"].format(**ctx).splitlines() if line is not None).strip() + "\n",
        "pr_comment": tpl["pr_comment"].format(**ctx),
    }


def update_statement_docs(
    repo: Path,
    *,
    readme_section: str,
    changelog_entry: str,
    date_str: str,
    dry_run: bool,
) -> list[str]:
    """Idempotently update README.md and CHANGELOG.md inside repo."""
    updated: list[str] = []

    readme = repo / "README.md"
    _ensure_safe_dest(readme, repo)
    if readme.exists():
        text = readme.read_text(encoding="utf-8", errors="replace")
        if "#DeClaude" not in text and f"Agent Policy ({date_str})" not in text and f"Agent Policy (#DeClaude — {date_str})" not in text:
            new_text = text.rstrip() + "\n\n" + readme_section.strip() + "\n"
            if not dry_run:
                readme.write_text(new_text, encoding="utf-8")
            updated.append("README.md")
    else:
        if not dry_run:
            readme.write_text(f"# {repo.name}\n\n{readme_section.strip()}\n", encoding="utf-8")
        updated.append("README.md")

    changelog = repo / "CHANGELOG.md"
    _ensure_safe_dest(changelog, repo)
    if changelog.exists():
        text = changelog.read_text(encoding="utf-8", errors="replace")
        if f"## [Unreleased] - {date_str}" not in text and "#DeClaude" not in text:
            # Insert right after first heading if present
            lines = text.splitlines()
            if lines and lines[0].startswith("#"):
                new_text = lines[0] + "\n\n" + changelog_entry.strip() + "\n\n" + "\n".join(lines[1:]).lstrip() + "\n"
            else:
                new_text = changelog_entry.strip() + "\n\n" + text
            if not dry_run:
                changelog.write_text(new_text, encoding="utf-8")
            updated.append("CHANGELOG.md")
    else:
        header = "# Changelog\n\nAll notable changes to this project will be documented in this file.\n\n"
        if not dry_run:
            changelog.write_text(header + changelog_entry.strip() + "\n", encoding="utf-8")
        updated.append("CHANGELOG.md")

    return updated


def open_statement_pr(
    repo: Path,
    *,
    preset: str = "declaude",
    statement_file: Path | None = None,
    branch: str = DEFAULT_BRANCH,
    base_branch: str | None = None,
    title: str = DEFAULT_PR_TITLE,
    with_sweep: bool = True,
    with_guards: bool = False,
    stack_ids: list[str] | None = None,
    with_docs: bool = True,
    mitnc_note: bool = False,
    mention_org: bool = False,
    post_comment: bool = False,
    allow_dirty: bool = False,
    dry_run: bool = True,
    date_str: str | None = None,
) -> StatementPRResult:
    """Create a branch, optionally sweep + install guards + update docs, push, and open a statement PR."""
    repo = repo.resolve()
    date = date_str or datetime.now(UTC).strftime("%Y-%m-%d")
    custom_text = statement_file.read_text(encoding="utf-8") if statement_file else None
    rendered = render_statement(
        preset=preset,
        date_str=date,
        custom_statement=custom_text,
        include_guards=with_guards,
        mitnc_note=mitnc_note,
        mention_org=mention_org,
    )

    res = StatementPRResult(
        repo=repo,
        dry_run=dry_run,
        preset=preset,
        branch=branch,
        base_branch=base_branch,
        pr_title=title,
        pr_body=rendered["pr_body"],
        pr_comment=rendered["pr_comment"],
    )

    if not (repo / ".git").exists():
        res.error = f"{repo} is not a git repository"
        return res

    # Detect default base branch if not supplied
    if not res.base_branch:
        sym = _run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=repo)
        if sym.returncode == 0 and "/" in sym.stdout.strip():
            res.base_branch = sym.stdout.strip().split("/", 1)[1]
        else:
            cur = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo)
            res.base_branch = cur.stdout.strip() if cur.returncode == 0 and cur.stdout.strip() else "main"

    # Dirty-tree safety gate
    st = _run(["git", "status", "--porcelain"], cwd=repo)
    if st.returncode:
        res.error = "Unable to inspect working tree."
        return res
    if st.stdout.strip() and not (allow_dirty and dry_run):
        res.error = (
            "Working tree has uncommitted changes. Commit or stash before publishing."
        )
        return res

    # Verify HEAD is on intended base branch and matches origin/<base> (prevent shipping unrelated local commits)
    current = _run(["git", "symbolic-ref", "--short", "HEAD"], cwd=repo)
    if current.returncode or current.stdout.strip() != res.base_branch:
        res.error = f"Check out the intended base branch {res.base_branch} before publishing."
        return res

    remote_base = _run(["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{res.base_branch}"], cwd=repo)
    local_head = _run(["git", "rev-parse", "HEAD"], cwd=repo)
    if local_head.returncode != 0 or not local_head.stdout.strip():
        res.error = "Unable to resolve HEAD commit."
        return res
    head_sha = local_head.stdout.strip()
    if remote_base.returncode == 0 and remote_base.stdout.strip():
        if head_sha != remote_base.stdout.strip():
            res.error = (
                f"Local base branch '{res.base_branch}' differs from origin/{res.base_branch} "
                f"(unpushed or behind commits would be shipped). Sync with origin/{res.base_branch} before publishing."
            )
            return res

    existing_branch = _run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=repo)
    if existing_branch.returncode == 0:
        res.error = f"Cannot create branch {branch}: branch already exists."
        return res

    # Pre-flight source & destination inventory check (shared across dry_run and apply for parity)
    paths: set[str] = set()
    dest_checks: set[str] = set()
    if with_sweep:
        for row in _inventory(repo):
            existing_agents = next((d for d in row.destinations if d.name.lower() == "agents.md"), None)
            target_agents = existing_agents or (row.parent / "AGENTS.md")
            for source in row.sources + row.links:
                if source.name.lower() == ".mcp.json":
                    res.error = "Review MCP credentials and migrate separately before publication."
                    return res
                relative = str(source.relative_to(repo))
                ignored = _run(["git", "--literal-pathspecs", "ls-files", "--others", "--ignored",
                                "--exclude-standard", "--", relative], cwd=repo)
                if ignored.returncode or ignored.stdout:
                    res.error = "Review ignored migration sources before publication."
                    return res
                if source.is_symlink():
                    target = source.resolve()
                    is_approved = (
                        target.is_relative_to(repo)
                        and target.is_file()
                        and (
                            target.name.lower() == "claude.md"
                            or (".claude" in target.relative_to(repo).parts and target.suffix.lower() == ".md")
                        )
                    )
                    if not is_approved:
                        res.error = (
                            f"Symlink '{relative}' does not resolve to an approved CLAUDE.md source; "
                            "review manually before publication."
                        )
                        return res
                    target_rel = str(target.relative_to(repo))
                    t_ign = _run(["git", "--literal-pathspecs", "ls-files", "--others", "--ignored",
                                  "--exclude-standard", "--", target_rel], cwd=repo)
                    t_trk = _run(["git", "--literal-pathspecs", "ls-files", "--error-unmatch", "--", target_rel], cwd=repo)
                    if t_ign.returncode or t_ign.stdout or t_trk.returncode != 0:
                        res.error = (
                            f"Symlink target '{target_rel}' for '{relative}' is ignored or untracked; "
                            "review manually before publication."
                        )
                        return res
                paths.add(relative)
                sl = source.name.lower()
                if source in row.links:
                    dest_checks.add(relative)
                if sl == "claude.md":
                    dest_checks.add(str(target_agents.relative_to(repo)))
                elif sl == ".claude" and source.is_dir() and not source.is_symlink():
                    dest_skills = row.parent / ".agents" / "skills"
                    dest_checks.add(str(dest_skills.relative_to(repo)))
                    sdir = source / "skills"
                    if sdir.is_dir() and not sdir.is_symlink():
                        for item in sorted(sdir.iterdir()):
                            if item.name.startswith("."):
                                continue
                            if item.is_dir() and not item.is_symlink():
                                dest_checks.add(str((dest_skills / item.name).relative_to(repo)))
                                for child in item.rglob("*"):
                                    if child.is_file() or child.is_symlink():
                                        rel_child = child.relative_to(item)
                                        dest_checks.add(str((dest_skills / item.name / rel_child).relative_to(repo)))
                            elif item.is_file() and item.suffix == ".md":
                                dest_checks.add(str((dest_skills / item.stem / "SKILL.md").relative_to(repo)))
                    cdir = source / "commands"
                    if cdir.is_dir() and not cdir.is_symlink():
                        for item in sorted(cdir.iterdir()):
                            if not item.name.startswith(".") and item.is_file() and item.suffix == ".md":
                                dest_checks.add(str((dest_skills / item.stem / "SKILL.md").relative_to(repo)))
                elif sl == ".claude-plugin":
                    dest_checks.add(str((row.parent / "plugin.json").relative_to(repo)))
                    dest_checks.add(str((row.parent / ".codex-plugin/plugin.json").relative_to(repo)))
            paths.add(str(target_agents.relative_to(repo)))
            for dest in row.destinations:
                paths.add(str(dest.relative_to(repo)))
            for name in ("AGENTS.md", ".agents/skills", "plugin.json", ".codex-plugin/plugin.json"):
                paths.add(str((row.parent / name).relative_to(repo)))
    if with_docs:
        dest_checks.update(["README.md", "CHANGELOG.md"])
    if with_guards:
        gr_preview = install_guards(repo, stack_ids=stack_ids, dry_run=True, activate_githooks=False)
        dest_checks.update(gr_preview.files_written)

    ignored_dests, ign_err = _find_gitignored_paths(repo, sorted(dest_checks))
    if ign_err:
        res.error = ign_err
        return res
    if ignored_dests:
        res.error = (
            f"Migration destination '{ignored_dests[0]}' is ignored by .gitignore; tracked deletions would ship "
            "without migrated files. Update .gitignore before publishing."
        )
        return res

    # Verify live origin/<base> SHA: fail closed on apply (and on local remotes during dry-run)
    # when origin is missing, the base branch does not exist remotely, or the SHA differs.
    origin_url = _run(["git", "remote", "get-url", "origin"], cwd=repo)
    has_origin = origin_url.returncode == 0 and bool(origin_url.stdout.strip())
    host_info = parse_git_host(origin_url.stdout.strip()) if has_origin else GitHostInfo(provider="none", label="No origin remote")
    res.pr_host = host_info.label
    if not has_origin:
        if not dry_run:
            res.error = "Remote 'origin' is not configured; cannot verify base branch before publishing."
            return res
    else:
        url = origin_url.stdout.strip()
        is_local_remote = url.startswith("/") or url.startswith("file://") or (repo / url).exists()
        if not dry_run or is_local_remote:
            live = _run(["git", "ls-remote", "--heads", "origin", f"refs/heads/{res.base_branch}"], cwd=repo, timeout=30)
            if live.returncode != 0:
                res.error = f"Unable to verify live origin/{res.base_branch}: {_redact_stderr(live.stderr)}"
                return res
            live_lines = [line for line in live.stdout.splitlines() if line.strip()]
            if len(live_lines) != 1:
                res.error = (
                    f"Base branch '{res.base_branch}' was not found on origin. "
                    "Push or select an existing remote base before publishing."
                )
                return res
            live_sha = live_lines[0].split()[0]
            if live_sha != head_sha:
                res.error = (
                    f"Local base branch '{res.base_branch}' differs from live origin/{res.base_branch} "
                    f"(stale tracking ref). Run `git fetch origin` and sync before publishing."
                )
                return res

    if dry_run:
        if with_sweep:
            sw = sweep_repo(repo, migrate=True, dry_run=True)
            res.files_updated.extend(sw.migrated + [f"delete:{r}" for r in sw.removed])
            res.warnings.extend(sw.warnings)
            blockers = _blocking_sweep_warnings(sw.warnings)
            if sw.failed or blockers:
                res.error = "Preview detected sweep errors that would block publication; review warnings first."
                return res
        if with_guards:
            gr = install_guards(repo, stack_ids=stack_ids, dry_run=True, activate_githooks=False)
            res.files_updated.extend(gr.files_written)
            res.warnings.extend(gr.skipped_conflicts)
            if gr.skipped_conflicts:
                res.error = "Preview detected guard conflicts that would block publication; resolve conflicts first."
                return res
        if with_docs:
            res.files_updated.extend(
                update_statement_docs(
                    repo,
                    readme_section=rendered["readme_section"],
                    changelog_entry=rendered["changelog_entry"],
                    date_str=date,
                    dry_run=True,
                )
            )
        return res

    chk = _run(["git", "checkout", "-b", branch], cwd=repo)
    if chk.returncode != 0:
        res.error = f"Cannot create branch {branch}: {_redact_stderr(chk.stderr)}"
        return res

    if with_sweep:
        sw = sweep_repo(repo, migrate=True, dry_run=False)
        res.files_updated.extend(sw.migrated + [f"delete:{r}" for r in sw.removed])
        res.warnings.extend(sw.warnings)
        blockers = _blocking_sweep_warnings(sw.warnings)
        if sw.failed or blockers:
            res.error = f"Review incomplete sweep before publishing. Backup: {sw.backup_archive}"
            return res

    if with_guards:
        gr = install_guards(repo, stack_ids=stack_ids, dry_run=False, activate_githooks=False)
        res.files_updated.extend(gr.files_written)
        res.warnings.extend(gr.skipped_conflicts)
        if gr.skipped_conflicts:
            res.error = "Resolve guard conflicts before publishing."
            return res
        paths.update(gr.files_written)

    if with_docs:
        paths.update(["README.md", "CHANGELOG.md"])
        res.files_updated.extend(
            update_statement_docs(
                repo,
                readme_section=rendered["readme_section"],
                changelog_entry=rendered["changelog_entry"],
                date_str=date,
                dry_run=False,
            )
        )

    # Limit staging to changed files inside the migration inventory.
    changed = _run(["git", "ls-files", "-z", "--modified", "--others", "--exclude-standard"], cwd=repo)
    if changed.returncode:
        res.error = "Cannot determine changed paths."
        return res
    staged = sorted({path for path in changed.stdout.split("\0") if path and
                     any(path == root or path.startswith(root + "/") for root in paths)})
    if not staged:
        res.error = "No changes to commit after sweep/guard/docs pass."
        return res
    add = _run(["git", "--literal-pathspecs", "add", "--", *staged], cwd=repo)
    if add.returncode != 0:
        res.error = f"git add failed: {_redact_stderr(add.stderr)}"
        return res

    index = _run(["git", "diff", "--cached", "--no-renames", "--name-only", "-z"], cwd=repo)
    if index.returncode or set(index.stdout.split("\0")) - {""} != set(staged):
        res.error = "Unexpected staged changes. Review the index before publishing."
        return res
    commit_msg = f"{title}\n\n{rendered['pr_body']}"
    cmt = _run(["git", "commit", "-m", commit_msg], cwd=repo)
    if cmt.returncode != 0:
        res.error = f"git commit failed: {_redact_stderr(cmt.stderr)}"
        return res

    # Push & open PR/MR via detected host CLI (GitHub gh, GitLab glab / native push options, Gitea tea)
    # or fall back to pushing the branch and returning a manual pr_manual_url (never misreported as created).
    if host_info.provider == "gitlab" and shutil.which("glab") is None:
        one_line_desc = " ".join(rendered["pr_body"].splitlines()[:6]).strip()[:400]
        push = _run(
            [
                "git", "push", "-u",
                "-o", "merge_request.create",
                "-o", f"merge_request.target={res.base_branch}",
                "-o", f"merge_request.title={title}",
                "-o", f"merge_request.description={one_line_desc}",
                "origin", branch,
            ],
            cwd=repo,
            timeout=120,
        )
        if push.returncode != 0:
            push = _run(["git", "push", "-u", "origin", branch], cwd=repo, timeout=120)
            if push.returncode != 0:
                res.error = f"git push failed: {_redact_stderr(push.stderr)}"
                return res
        url_match = re.search(r"https?://\S+/merge_requests/\d+", push.stderr + "\n" + push.stdout)
        if url_match:
            res.pr_url = _sanitize_url(url_match.group(0))
        else:
            res.pr_manual_url = host_info.compare_url(res.base_branch, branch)
            res.warnings.append("Branch pushed. Open the pre-filled GitLab MR URL to finalize.")
        if post_comment:
            res.warnings.append("Separate PR comments are only automated for GitHub (`gh`); post comment manually on GitLab.")
        return res

    push = _run(["git", "push", "-u", "origin", branch], cwd=repo, timeout=120)
    if push.returncode != 0:
        res.error = f"git push failed: {_redact_stderr(push.stderr)}"
        return res

    if host_info.provider == "gitlab" and shutil.which("glab"):
        glab_cmd = [
            "glab", "mr", "create",
            "--source-branch", branch,
            "--target-branch", res.base_branch,
            "--title", title,
            "--description", rendered["pr_body"],
            "--yes",
        ]
        if host_info.host_name and host_info.repo_path:
            glab_cmd.extend(["--repo", f"{host_info.host_name}/{host_info.repo_path}"])
        mr = _run(glab_cmd, cwd=repo, timeout=60)
        if mr.returncode != 0:
            res.pr_manual_url = host_info.compare_url(res.base_branch, branch)
            res.warnings.append(f"glab mr create failed ({_redact_stderr(mr.stderr)}); branch pushed — use manual MR URL.")
            return res
        url_match = re.search(r"https?://\S+", mr.stdout)
        res.pr_url = _sanitize_url(url_match.group(0)) if url_match else mr.stdout.strip()
        if post_comment:
            res.warnings.append("Separate PR comments are only automated for GitHub (`gh`); post comment manually on GitLab.")
        return res

    if host_info.provider == "gitea" and shutil.which("tea"):
        tea_cmd = [
            "tea", "pr", "create",
            "--base", res.base_branch,
            "--head", branch,
            "--title", title,
            "--description", rendered["pr_body"],
        ]
        if host_info.repo_path:
            tea_cmd.extend(["--repo", host_info.repo_path])
        pr = _run(tea_cmd, cwd=repo, timeout=60)
        if pr.returncode != 0:
            res.pr_manual_url = host_info.compare_url(res.base_branch, branch)
            res.warnings.append(f"tea pr create failed ({_redact_stderr(pr.stderr)}); branch pushed — use manual PR URL.")
            return res
        url_match = re.search(r"https?://\S+", pr.stdout)
        res.pr_url = _sanitize_url(url_match.group(0)) if url_match else pr.stdout.strip()
        if post_comment:
            res.warnings.append("Separate PR comments are only automated for GitHub (`gh`).")
        return res

    if (host_info.provider == "github" or host_info.is_local_path) and shutil.which("gh"):
        gh_cmd = [
            "gh", "pr", "create",
            "--base", res.base_branch,
            "--head", branch,
            "--title", title,
            "--body", rendered["pr_body"],
        ]
        if host_info.provider == "github" and host_info.host_name and host_info.repo_path:
            gh_cmd.extend(["--repo", f"{host_info.host_name}/{host_info.repo_path}"])
        pr = _run(gh_cmd, cwd=repo, timeout=60)
        if pr.returncode != 0:
            fallback = host_info.compare_url(res.base_branch, branch)
            if fallback:
                res.pr_manual_url = fallback
                res.warnings.append(f"gh pr create failed ({_redact_stderr(pr.stderr)}); branch pushed — use manual PR URL.")
                return res
            res.error = f"gh pr create failed: {_redact_stderr(pr.stderr)}"
            return res
        res.pr_url = _sanitize_url(pr.stdout.strip())
        if post_comment and res.pr_url:
            c_cmd = ["gh", "pr", "comment", res.pr_url, "--body", rendered["pr_comment"]]
            if host_info.provider == "github" and host_info.host_name and host_info.repo_path:
                c_cmd.extend(["--repo", f"{host_info.host_name}/{host_info.repo_path}"])
            c = _run(c_cmd, cwd=repo)
            if c.returncode != 0:
                res.warnings.append(f"PR created, but posting comment failed: {_redact_stderr(c.stderr)}")
        return res

    # Universal fallback for Bitbucket, Azure DevOps, generic Git hosts, or missing host CLI:
    fallback = host_info.compare_url(res.base_branch, branch)
    if fallback:
        res.pr_manual_url = fallback
        res.warnings.append(
            f"Branch '{branch}' pushed to {host_info.label}. Open the manual URL to submit the PR/MR."
        )
    else:
        res.warnings.append(
            f"Branch '{branch}' pushed to origin. Create a pull/merge request targeting '{res.base_branch}' on your Git host."
        )
    if post_comment:
        res.warnings.append("Separate PR comments are only automated for GitHub (`gh`).")
    return res


def open_phased_prs(
    repo: Path,
    *,
    preset: str = "declaude",
    statement_file: Path | None = None,
    base_branch: str | None = None,
    with_sweep: bool = True,
    with_guards: bool = True,
    stack_ids: list[str] | None = None,
    with_docs: bool = True,
    mitnc_note: bool = False,
    mention_org: bool = False,
    post_comment: bool = False,
    allow_dirty: bool = False,
    dry_run: bool = True,
    date_str: str | None = None,
) -> list[StatementPRResult]:
    """Open up to 2 independent PRs from base_branch: (1) Sweep & Statement, (2) Ban Guards.

    Preflights all enabled phases before publishing either so a Phase 2 branch or guard conflict
    never leaves Phase 1 half-published, and restores checkout to base_branch on completion.
    """
    repo = repo.resolve()
    phases: list[dict[str, Any]] = []
    if with_sweep or with_docs:
        phases.append(
            {
                "branch": "chore/declaude-phase-1-sweep",
                "title": "chore(declaude): remove Claude/Anthropic configs & add #DeClaude statement",
                "with_sweep": with_sweep,
                "with_guards": False,
                "stack_ids": None,
                "with_docs": with_docs,
                "mitnc_note": mitnc_note,
                "mention_org": mention_org,
                "post_comment": post_comment,
            }
        )
    if with_guards:
        phases.append(
            {
                "branch": "chore/declaude-phase-2-guards",
                "title": "chore(declaude): add Anthropic/Claude CI workflows, git hooks & stack guards",
                "with_sweep": False,
                "with_guards": True,
                "stack_ids": stack_ids,
                "with_docs": False,
                "mitnc_note": False,
                "mention_org": False,
                "post_comment": False,
            }
        )
    if not phases:
        return [
            StatementPRResult(
                repo=repo,
                dry_run=dry_run,
                preset=preset,
                branch=DEFAULT_BRANCH,
                base_branch=base_branch,
                error="No phased PR actions enabled (sweep, docs, and guards are all disabled).",
            )
        ]

    # Pre-flight EVERY enabled phase cleanly before touching any branch or pushing.
    preflight: list[StatementPRResult] = []
    for cfg in phases:
        pf = open_statement_pr(
            repo,
            preset=preset,
            statement_file=statement_file,
            branch=cfg["branch"],
            base_branch=base_branch,
            title=cfg["title"],
            with_sweep=cfg["with_sweep"],
            with_guards=cfg["with_guards"],
            stack_ids=cfg["stack_ids"],
            with_docs=cfg["with_docs"],
            mitnc_note=cfg["mitnc_note"],
            mention_org=cfg["mention_org"],
            post_comment=cfg["post_comment"],
            allow_dirty=allow_dirty,
            dry_run=True,
            date_str=date_str,
        )
        preflight.append(pf)
    if dry_run or any(pf.error for pf in preflight):
        return preflight

    results: list[StatementPRResult] = []
    resolved_base = preflight[0].base_branch or base_branch
    for idx, cfg in enumerate(phases):
        if idx > 0 and resolved_base:
            back = _run(["git", "checkout", resolved_base], cwd=repo)
            if back.returncode != 0:
                results.append(
                    StatementPRResult(
                        repo=repo,
                        dry_run=False,
                        preset=preset,
                        branch=cfg["branch"],
                        base_branch=resolved_base,
                        pr_title=cfg["title"],
                        error=f"Phase {idx} succeeded, but could not return to {resolved_base}: {_redact_stderr(back.stderr)}",
                    )
                )
                return results
        res = open_statement_pr(
            repo,
            preset=preset,
            statement_file=statement_file,
            branch=cfg["branch"],
            base_branch=resolved_base,
            title=cfg["title"],
            with_sweep=cfg["with_sweep"],
            with_guards=cfg["with_guards"],
            stack_ids=cfg["stack_ids"],
            with_docs=cfg["with_docs"],
            mitnc_note=cfg["mitnc_note"],
            mention_org=cfg["mention_org"],
            post_comment=cfg["post_comment"],
            allow_dirty=False,
            dry_run=False,
            date_str=date_str,
        )
        results.append(res)
        if res.error:
            return results

    if resolved_base:
        _run(["git", "checkout", resolved_base], cwd=repo)
    return results
