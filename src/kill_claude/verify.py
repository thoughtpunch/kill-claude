"""Post-migration & guard artifact verifier (`kill-claude verify`).

Validates that migrated agent instructions, Open Agent Skills, MCP configs,
Codex TOML, plugin manifests, generated CI workflows, and executable git hooks
are readable, syntactically valid, and free of dangling Claude pointers.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from kill_claude.patterns import BANNED_DIRNAMES, BANNED_FILENAMES, PRUNE_DIRS

_DANGLING_CLAUDE_RE = re.compile(r"(?:CLAUDE\.md|\.claude/(?:skills|commands|settings\.json))")


@dataclass
class VerifyResult:
    root: Path
    checked: list[str] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _check_utf8_text(path: Path, rel: str, res: VerifyResult) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        res.errors.append(f"{rel}: unreadable or invalid UTF-8 ({exc})")
        return None


def _points_to_legacy_claude(path: Path, root: Path) -> bool:
    """Safely check whether a symlink chain targets a banned Claude file or directory."""
    cur = path
    seen: set[Path] = set()
    for _ in range(20):
        if cur in seen:
            return False
        seen.add(cur)
        if not cur.is_symlink():
            break
        raw = os.readlink(cur)
        nxt = Path(raw) if os.path.isabs(raw) else (cur.parent / raw)
        rel_parts = tuple(p.lower() for p in nxt.parts)
        if nxt.name.lower() in BANNED_FILENAMES or any(p in BANNED_DIRNAMES for p in rel_parts):
            return True
        cur = nxt
    resolved = path.resolve(strict=False)
    try:
        rel_resolved = resolved.relative_to(root)
        parts_l = tuple(p.lower() for p in rel_resolved.parts)
    except ValueError:
        parts_l = tuple(p.lower() for p in resolved.parts)
    return resolved.name.lower() in BANNED_FILENAMES or any(p in BANNED_DIRNAMES for p in parts_l)


def _verify_agents_md(path: Path, rel: str, root: Path, res: VerifyResult) -> None:
    res.checked.append(rel)
    if path.is_symlink():
        raw_target = os.readlink(path)
        if _points_to_legacy_claude(path, root):
            res.errors.append(f"{rel}: reverse symlink still points to Claude config ({raw_target})")
            return
        if not path.exists():
            res.errors.append(f"{rel}: broken symlink ({raw_target})")
            return
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    if not text.strip():
        res.errors.append(f"{rel}: file is empty")
        return
    if _DANGLING_CLAUDE_RE.search(text):
        res.warnings.append(f"{rel}: still mentions legacy CLAUDE.md or .claude/ paths")
    res.passed.append(rel)


def _parse_frontmatter_fields(fm: str) -> tuple[dict[str, object] | None, str | None]:
    try:
        import yaml  # type: ignore[import-untyped]

        parsed = yaml.safe_load(fm)
        if not isinstance(parsed, dict):
            return None, "frontmatter must be a YAML mapping"
        return parsed, None
    except ImportError:
        fields: dict[str, object] = {}
        for line in fm.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if ":" not in line:
                return None, f"malformed frontmatter line: {stripped!r}"
            key, _, val = line.partition(":")
            key_s = key.strip()
            val_s = val.strip()
            if val_s.startswith('"') and val_s.endswith('"'):
                try:
                    val_s = json.loads(val_s)
                except json.JSONDecodeError as exc:
                    return None, f"invalid quoted string for '{key_s}': {exc}"
            elif val_s.startswith("'") and val_s.endswith("'"):
                val_s = val_s[1:-1]
            fields[key_s] = val_s
        return fields, None
    except Exception as exc:
        return None, f"invalid YAML frontmatter ({exc})"


def _verify_skill_md(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    m = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n(.*)$", text, re.S)
    if not m:
        res.errors.append(f"{rel}: missing YAML frontmatter (expected --- name/description ---)")
        return
    fm, body = m.group(1), m.group(2)
    fields, fm_err = _parse_frontmatter_fields(fm)
    if fm_err or fields is None:
        res.errors.append(f"{rel}: {fm_err}")
        return
    name_val = fields.get("name")
    desc_val = fields.get("description")
    if not isinstance(name_val, str) or not name_val.strip():
        res.errors.append(f"{rel}: frontmatter missing required non-empty string 'name' field")
        return
    if not isinstance(desc_val, str) or not desc_val.strip():
        res.errors.append(f"{rel}: frontmatter missing required non-empty string 'description' field")
        return
    if not body.strip():
        res.errors.append(f"{rel}: skill body is empty")
        return
    if _DANGLING_CLAUDE_RE.search(body):
        res.warnings.append(f"{rel}: skill body still references legacy CLAUDE.md or .claude/")
    res.passed.append(rel)


def _validate_mcp_server_entry(rel: str, name: str, cfg: object, res: VerifyResult, *, is_toml: bool) -> bool:
    if not isinstance(cfg, dict):
        res.errors.append(f"{rel}: MCP server '{name}' must be an object/table")
        return False
    cmd = cfg.get("command")
    url = cfg.get("url") if is_toml else (cfg.get("serverUrl") or cfg.get("url"))
    has_cmd = isinstance(cmd, str) and bool(cmd.strip())
    has_url = isinstance(url, str) and bool(url.strip())
    if cmd is not None and not has_cmd:
        res.errors.append(f"{rel}: MCP server '{name}'.command must be a non-empty string")
        return False
    if url is not None and not has_url:
        res.errors.append(f"{rel}: MCP server '{name}'.url must be a non-empty string")
        return False
    if not has_cmd and not has_url:
        res.errors.append(f"{rel}: MCP server '{name}' must define 'command' or 'url'")
        return False
    args = cfg.get("args")
    if args is not None and (not isinstance(args, list) or not all(isinstance(a, str) for a in args)):
        res.errors.append(f"{rel}: MCP server '{name}'.args must be a list of strings")
        return False
    return True


def _verify_codex_toml(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        res.errors.append(f"{rel}: invalid TOML ({exc})")
        return
    servers = parsed.get("mcp_servers")
    if servers is not None:
        if not isinstance(servers, dict):
            res.errors.append(f"{rel}: [mcp_servers] must be a table")
            return
        for name, cfg in servers.items():
            if not _validate_mcp_server_entry(rel, str(name), cfg, res, is_toml=True):
                return
    res.passed.append(rel)


def _verify_mcp_json(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        res.errors.append(f"{rel}: invalid JSON ({exc})")
        return
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
        res.errors.append(f"{rel}: expected JSON object with 'mcpServers' map")
        return
    for name, cfg in data["mcpServers"].items():
        if not _validate_mcp_server_entry(rel, str(name), cfg, res, is_toml=False):
            return
    res.passed.append(rel)


def _verify_plugin_json(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        res.errors.append(f"{rel}: invalid JSON ({exc})")
        return
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
        res.errors.append(f"{rel}: plugin manifest must be an object with non-empty 'name'")
        return
    res.passed.append(rel)


def _verify_shell_script(path: Path, rel: str, res: VerifyResult, *, require_exec: bool = True) -> None:
    res.checked.append(rel)
    if path.is_symlink() and not path.exists():
        res.errors.append(f"{rel}: broken symlink ({os.readlink(path)})")
        return
    if _check_utf8_text(path, rel, res) is None:
        return
    proc = subprocess.run(["sh", "-n", str(path)], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        res.errors.append(f"{rel}: shell syntax error ({proc.stderr.strip() or f'exit {proc.returncode}'})")
        return
    if require_exec and not os.access(path, os.X_OK):
        res.errors.append(f"{rel}: hook/guard script is not executable (run chmod +x {rel})")
        return
    res.passed.append(rel)


def _verify_toml_file(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        res.errors.append(f"{rel}: invalid TOML ({exc})")
        return
    res.passed.append(rel)


def _verify_json_file(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        res.errors.append(f"{rel}: invalid JSON ({exc})")
        return
    res.passed.append(rel)


def _verify_yaml_file(path: Path, rel: str, res: VerifyResult) -> None:
    res.checked.append(rel)
    if path.is_symlink() and not path.exists():
        res.errors.append(f"{rel}: broken symlink ({os.readlink(path)})")
        return
    text = _check_utf8_text(path, rel, res)
    if text is None:
        return
    if not text.strip():
        res.errors.append(f"{rel}: YAML file is empty")
        return
    try:
        import yaml  # type: ignore[import-untyped]

        parsed = yaml.safe_load(text)
        if not isinstance(parsed, dict):
            res.errors.append(f"{rel}: expected YAML mapping at root")
            return
    except ImportError:
        for idx, line in enumerate(text.splitlines(), start=1):
            if line.startswith("\t"):
                res.errors.append(f"{rel}:{idx}: tabs are invalid for YAML indentation")
                return
        if ":" not in text:
            res.errors.append(f"{rel}: does not look like valid YAML")
            return
        res.warnings.append(f"{rel}: PyYAML not installed; basic indentation check only")
    except Exception as exc:
        res.errors.append(f"{rel}: invalid YAML ({exc})")
        return
    res.passed.append(rel)


def verify_repo(root: Path) -> VerifyResult:
    """Validate all migrated agent configs, skills, MCP files, and generated guards in a repository."""
    root = root.resolve()
    res = VerifyResult(root=root)
    if not root.is_dir():
        res.errors.append(f"Target directory does not exist: {root}")
        return res

    for dirpath, dirnames, filenames in os.walk(root):
        parent = Path(dirpath)
        if parent != root and (parent / ".git").exists():
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in sorted(dirnames) if d not in PRUNE_DIRS]

        for fname in sorted(filenames):
            fpath = parent / fname
            rel = str(fpath.relative_to(root))
            fl = fname.lower()

            if fl == "agents.md":
                _verify_agents_md(fpath, rel, root, res)
            elif fl == "skill.md" and ".agents" in fpath.parts and "skills" in fpath.parts:
                _verify_skill_md(fpath, rel, res)
            elif rel.endswith(".codex/config.toml"):
                _verify_codex_toml(fpath, rel, res)
            elif rel.endswith(".agents/mcp_config.json"):
                _verify_mcp_json(fpath, rel, res)
            elif fl == "plugin.json" and (parent == root or parent.name == ".codex-plugin"):
                _verify_plugin_json(fpath, rel, res)

    for hook_rel in (".githooks/pre-commit", ".githooks/commit-msg"):
        hp = root / hook_rel
        if hp.is_file() or hp.is_symlink():
            _verify_shell_script(hp, hook_rel, res, require_exec=True)

    for yaml_rel in (
        ".github/workflows/block-anthropic.yml",
        ".gitlab/ci/block-anthropic.yml",
        ".pre-commit-config.yaml",
    ):
        yp = root / yaml_rel
        if yp.is_file() or yp.is_symlink():
            _verify_yaml_file(yp, yaml_rel, res)

    kc_dir = root / ".kill-claude"
    if kc_dir.is_dir():
        for item in sorted(kc_dir.iterdir()):
            if not (item.is_file() or item.is_symlink()):
                continue
            rel = str(item.relative_to(root))
            if item.suffix == ".sh":
                _verify_shell_script(item, rel, res, require_exec=True)
            elif item.suffix == ".toml":
                _verify_toml_file(item, rel, res)
            elif item.suffix == ".json":
                _verify_json_file(item, rel, res)
            elif item.suffix in {".yml", ".yaml"}:
                _verify_yaml_file(item, rel, res)
            else:
                res.checked.append(rel)
                if _check_utf8_text(item, rel, res) is not None:
                    res.passed.append(rel)

    return res
