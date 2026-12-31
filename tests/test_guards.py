"""Tests for Top-20 language/framework guards and live git hook execution."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

from kill_claude.guards.registry import TOP_20_STACKS, detect_stacks, install_guards


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], check=check, capture_output=True, text=True)


def test_top_20_stacks_registry_complete() -> None:
    assert len(TOP_20_STACKS) == 20
    ids = [s.id for s in TOP_20_STACKS]
    assert len(set(ids)) == 20


def test_detect_stacks_and_install_all_20(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('dependencies = ["fastapi"]\n')
    (tmp_path / "package.json").write_text('{"dependencies": {"react": "19.0.0"}}\n')
    (tmp_path / "tsconfig.json").write_text("{}\n")
    (tmp_path / "go.mod").write_text("module example.com/app\n")
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "app"\n')

    detected = set(detect_stacks(tmp_path))
    assert {"python", "fastapi", "javascript", "typescript", "react-nextjs", "go", "rust"} <= detected

    res = install_guards(tmp_path, all_stacks=True, dry_run=False, activate_githooks=False)
    assert len(res.stacks_selected) == 20
    # Validate structured generated files parse cleanly
    json.loads((tmp_path / ".kill-claude" / "biome.no-anthropic.json").read_text())
    json.loads((tmp_path / ".kill-claude" / "composer.no-anthropic.json").read_text())
    tomllib.loads((tmp_path / ".kill-claude" / "ruff-ban-anthropic.toml").read_text())
    tomllib.loads((tmp_path / ".kill-claude" / "deny.no-anthropic.toml").read_text())


def test_git_hooks_actually_block_claude_commits(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")

    install_guards(tmp_path, stack_ids=["python"], dry_run=False, activate_githooks=True)

    # 1. Clean commit succeeds
    (tmp_path / "main.py").write_text("print('hello')\n")
    _git(tmp_path, "add", "main.py")
    ok = _git(tmp_path, "commit", "-m", "feat: clean commit", check=False)
    assert ok.returncode == 0, ok.stderr

    # 2. Staging CLAUDE.md is BLOCKED by pre-commit hook
    (tmp_path / "CLAUDE.md").write_text("# forbidden\n")
    _git(tmp_path, "add", "CLAUDE.md")
    blocked_file = _git(tmp_path, "commit", "-m", "chore: add file", check=False)
    assert blocked_file.returncode != 0
    assert "BLOCKED by kill-claude" in blocked_file.stderr
    _git(tmp_path, "reset", "HEAD", "CLAUDE.md")
    (tmp_path / "CLAUDE.md").unlink()

    # 3. Staging Anthropic SDK import is BLOCKED by pre-commit hook
    (tmp_path / "sdk.ts").write_text('import Anthropic from "@anthropic-ai/sdk";\n')
    _git(tmp_path, "add", "sdk.ts")
    blocked_sdk = _git(tmp_path, "commit", "-m", "feat: add sdk", check=False)
    assert blocked_sdk.returncode != 0
    _git(tmp_path, "reset", "HEAD", "sdk.ts")
    (tmp_path / "sdk.ts").unlink()

    # 4. Commit message with Co-Authored-By: Claude is BLOCKED by commit-msg hook
    (tmp_path / "main.py").write_text("print('updated')\n")
    _git(tmp_path, "add", "main.py")
    blocked_msg = _git(
        tmp_path,
        "commit",
        "-m",
        "feat: update\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
        check=False,
    )
    assert blocked_msg.returncode != 0
    assert "BLOCKED by kill-claude" in blocked_msg.stderr


def test_staged_content_not_worktree_and_exact_attribution(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    install_guards(tmp_path, stack_ids=["python"], activate_githooks=True)
    app = tmp_path / "app.py"
    app.write_text("import anthropic\n")
    _git(tmp_path, "add", "app.py")
    app.write_text("print('clean working tree but bad staged file')\n")
    bad = _git(tmp_path, "commit", "-m", "change", check=False)
    assert bad.returncode != 0
    _git(tmp_path, "add", "app.py")
    app.write_text("import anthropic\n")
    (tmp_path / "CLAUDE.md.example").write_text("example")
    _git(tmp_path, "add", "CLAUDE.md.example")
    ok = _git(tmp_path, "commit", "-m", "change\n\nCo-Authored-By: Claudette <human@example.com>", check=False)
    assert ok.returncode == 0, ok.stderr


def test_nested_stack_detection_and_fragment_status(tmp_path: Path) -> None:
    sub = tmp_path / "apps" / "api"
    sub.mkdir(parents=True)
    (sub / "pyproject.toml").write_text('[project]\ndependencies=["fastapi"]\n')
    (sub / "node_modules").mkdir()
    (sub / "node_modules" / "go.mod").write_text("not a real project")
    assert {"python", "fastapi"} <= set(detect_stacks(tmp_path))
    assert "go" not in detect_stacks(tmp_path)
    result = install_guards(tmp_path, stack_ids=["python", "ruby-rails"], activate_githooks=False)
    assert result.integration_required == ["python"]
    assert result.ci_scripts_generated == ["ruby-rails"]


def test_nested_scripts_block_only_matching_manifests_and_fail_closed(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    nested = tmp_path / "apps" / "client"
    nested.mkdir(parents=True)
    examples = {
        "ruby-rails": ("Gemfile", "gem 'anthropic'"),
        "elixir-phoenix": ("mix.exs", '{:anthropix, "~> 1"}'),
        "dart-flutter": ("pubspec.yaml", "  flutter_claude: any"),
        "cpp-cmake": ("CMakeLists.txt", "add_library(anthropic-cpp)"),
        "terraform-iac": ("Dockerfile", "RUN claude-code"),
    }
    for stack in TOP_20_STACKS:
        if not stack.executable:
            continue
        name, content = examples[stack.id]
        manifest = nested / name
        for value, status in [("clean", 0), (content, 1)]:
            manifest.write_text(value)
            _git(tmp_path, "add", ".")
            run = subprocess.run(["sh", "-c", stack.content], cwd=tmp_path, capture_output=True)
            assert run.returncode == status, (name, run.stderr)
    install_guards(tmp_path, all_stacks=True, activate_githooks=False)
    assert not install_guards(tmp_path, all_stacks=True, activate_githooks=False).skipped_conflicts


def test_generated_ci_and_hook_paths_attribution_and_git_errors(tmp_path: Path) -> None:
    import os

    from kill_claude.guards.universal import _CI_CHECK, PRE_COMMIT_HOOK_SH

    def run(script: str, before: str = "") -> int:
        return subprocess.run(["sh", "-c", script], cwd=tmp_path, capture_output=True,
                              env={**os.environ, "PUSH_BEFORE": before}).returncode

    assert run(_CI_CHECK) == 2
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "commit", "--allow-empty", "-m", "Co-Authored-By: Claude <human@example.com>")
    assert run(_CI_CHECK) == 0
    assert run(_CI_CHECK, "unknown-ref") == 2
    _git(tmp_path, "commit", "--allow-empty", "-m", "msg\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
    assert run(_CI_CHECK) == 1
    for name, expected in [("CLAUDE.md.example", 0), ("CLAUDE.md", 1), ("requirements.txt", 1)]:
        path = tmp_path / "café" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("anthropic>=0.40" if name == "requirements.txt" else "rules")
        _git(tmp_path, "add", ".")
        assert run(PRE_COMMIT_HOOK_SH) == expected
        _git(tmp_path, "reset", "HEAD")
        path.unlink()


def test_worktree_does_not_disable_shared_hooks(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", "init")
    hook = root / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    checkout = tmp_path / "linked"
    _git(root, "worktree", "add", "--detach", str(checkout))
    result = install_guards(checkout)
    assert result.skipped_conflicts and not result.git_hooks_configured
    assert _git(root, "config", "--local", "--get", "core.hooksPath", check=False).returncode == 1


def test_custom_workflow_not_overwritten_and_custom_hook_key_blocked(tmp_path: Path) -> None:
    from kill_claude.scanner import scan_git_history

    _git(tmp_path, "init", "-b", "main")
    wf = tmp_path / ".github" / "workflows" / "block-anthropic.yml"
    wf.parent.mkdir(parents=True)
    custom_body = "name: Block Anthropic & Claude\njobs:\n  custom:\n    runs-on: ubuntu-latest\n"
    wf.write_text(custom_body)

    res = install_guards(tmp_path, dry_run=False, activate_githooks=False)
    assert any("block-anthropic.yml" in c for c in res.skipped_conflicts)
    assert wf.read_text() == custom_body

    # A key staged inside .githooks/custom.sh MUST be blocked by .githooks/pre-commit AND caught in history
    custom_hook = tmp_path / ".githooks" / "custom.sh"
    custom_hook.write_text("KEY=sk-ant-api03-SYNTHETICKEY123456\n")
    _git(tmp_path, "add", ".githooks/pre-commit", ".githooks/custom.sh")
    hook_run = subprocess.run(["sh", str(tmp_path / ".githooks" / "pre-commit")], cwd=tmp_path, capture_output=True)
    assert hook_run.returncode == 1

    # Even if committed with --no-verify and later deleted, scan_git_history catches it
    _git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--no-verify", "-m", "add key")
    custom_hook.unlink()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--no-verify", "-m", "rm key")
    hits = scan_git_history(tmp_path)
    assert any(h.kind == "historical_content" for h in hits)


def test_hook_blocks_anthropic_base_url_and_litellm_claude_but_allows_litellm_openai(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    install_guards(tmp_path, dry_run=False, activate_githooks=False)
    _git(tmp_path, "add", ".githooks/pre-commit")

    # Customized managed workflow MUST NOT be overwritten without --overwrite
    wf = tmp_path / ".github" / "workflows" / "block-anthropic.yml"
    customized = wf.read_text() + "\n# user custom step\n"
    wf.write_text(customized)
    res_again = install_guards(tmp_path, dry_run=False, activate_githooks=False)
    assert any("block-anthropic.yml" in c for c in res_again.skipped_conflicts)
    assert wf.read_text() == customized

    # Clean litellm OpenAI usage + near-miss tokens must pass
    (tmp_path / "ok.py").write_text(
        'import litellm\n'
        'litellm.completion(model="openai/gpt-5")\n'
        'flag = "DECLAUDE_MODE"\n'
        'route = "openrouter/anthropical"\n'
        'poem = "claude-sonnets"\n'
    )
    _git(tmp_path, "add", "ok.py")
    ok = subprocess.run(["sh", str(tmp_path / ".githooks" / "pre-commit")], cwd=tmp_path, capture_output=True)
    assert ok.returncode == 0

    # Provider-only route without model version must be blocked
    (tmp_path / "bad_route.py").write_text('provider = "openrouter/anthropic"\n')
    _git(tmp_path, "add", "bad_route.py")
    bad1 = subprocess.run(["sh", str(tmp_path / ".githooks" / "pre-commit")], cwd=tmp_path, capture_output=True)
    assert bad1.returncode == 1
    _git(tmp_path, "rm", "--cached", "bad_route.py")
    (tmp_path / "bad_route.py").unlink()

    # ANTHROPIC_BASE_URL must be blocked
    (tmp_path / "cfg.env").write_text("ANTHROPIC_BASE_URL=https://proxy.example.invalid\n")
    _git(tmp_path, "add", "cfg.env")
    bad2 = subprocess.run(["sh", str(tmp_path / ".githooks" / "pre-commit")], cwd=tmp_path, capture_output=True)
    assert bad2.returncode == 1
