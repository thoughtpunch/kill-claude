"""Safe migration to vendor-neutral AGENTS.md + removal of Claude/Anthropic traces."""

from __future__ import annotations

import json
import os
import re
import shutil
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from kill_claude.patterns import BANNED_DIRNAMES, BANNED_FILENAMES, PRUNE_DIRS
from kill_claude.scanner import review_only_machine_paths, scan_machine, scan_repo


@dataclass
class SweepResult:
    root: Path
    dry_run: bool
    migrated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    backup_archive: str | None = None
    failed: bool = False


def _ensure_safe_dest(dest: Path, root: Path) -> None:
    """Reject symlinked write paths and verify destination stays inside root."""
    root_resolved = root.resolve()
    # Check destination itself and every ancestor up to root for symlinks
    cur = dest
    while cur != root and cur != cur.parent:
        if cur.is_symlink():
            raise ValueError(f"Refusing to write through symlinked path: {cur}")
        cur = cur.parent
    # Verify resolved parent is strictly inside root
    parent_resolved = dest.parent.resolve()
    if not parent_resolved.is_relative_to(root_resolved):
        raise ValueError(f"Refusing to write outside target root: {dest}")


def _safe_source(path: Path, root: Path) -> None:
    """Reject symlinks and special filesystem entries before reading or copying."""
    _ensure_safe_dest(path, root)
    if not path.is_file() and not path.is_dir():
        raise ValueError(f"Unsupported source entry: {path.relative_to(root)}")
    if path.is_dir():
        for child in path.iterdir():
            _safe_source(child, root)


@dataclass
class SweepDirectory:
    parent: Path
    sources: list[Path]
    links: list[Path]
    destinations: list[Path]


def _inventory(root: Path) -> list[SweepDirectory]:
    def fail(exc: OSError) -> None:
        raise exc

    plan = []
    for path, dirs, files in os.walk(root, onerror=fail):
        parent = Path(path)
        if parent != root and (parent / ".git").exists():
            dirs.clear()
            continue
        sources = [parent / name for name in files if name.lower() in BANNED_FILENAMES | {".mcp.json"}]
        sources.extend(parent / name for name in dirs if name.lower() in BANNED_DIRNAMES)
        links = [parent / name for name in files if (parent / name).is_symlink()
                 and name.lower() not in BANNED_FILENAMES and name.lower() != ".mcp.json"]
        links = [link for link in links if "claude" in os.readlink(link).lower()
                 and (link.name.lower() == "agents.md" or Path(os.readlink(link)).name.lower() == "claude.md")]
        if sources or links:
            destinations = [parent / name for name in files + dirs if name.lower() in
                            {"agents.md", ".agents", ".codex", ".codex-plugin", "plugin.json"}]
            names = [item.name.lower() for item in sources + destinations]
            if len(names) != len(set(names)):
                raise OSError(f"Case-colliding migration paths under {parent}")
            plan.append(SweepDirectory(parent, sources, links, destinations))
        dirs[:] = [d for d in dirs if d not in PRUNE_DIRS and d.lower() not in BANNED_DIRNAMES]
    return plan


def _backup_repo(root: Path, plan: list[SweepDirectory]) -> str | None:
    """Archive the exact inventory consumed by the sweep, including ignored paths."""
    candidates = {path for row in plan for path in row.sources + row.links + row.destinations}
    candidates = {p for p in candidates if candidates.isdisjoint(p.parents)}
    if not candidates:
        return None
    # Private, unique sibling directory; never write archive into the target repo.
    backup_dir = Path(tempfile.mkdtemp(prefix=f".{root.name}-kill-claude-", dir=root.parent))
    archive = backup_dir / "repository-backup.tar.gz"
    with archive.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        with tarfile.open(fileobj=handle, mode="w:gz", dereference=False) as tar:
            for path in sorted(candidates):
                tar.add(path, arcname=str(path.relative_to(root)))
    # Confirm the archive contains each entry before changing anything.
    with tarfile.open(archive, "r:gz") as tar:
        members = set(tar.getnames())
        for path in candidates:
            if str(path.relative_to(root)) not in members:
                raise OSError("Repository backup missing an expected entry")
    return str(archive)


def _toml_str(value: str) -> str:
    return json.dumps(value)


def _format_codex_mcp_block(name: str, cfg: dict) -> str:
    key = _toml_str(name) if not re.match(r"^[A-Za-z0-9_-]+$", name) else name
    lines = [f"[mcp_servers.{key}]"]
    url = cfg.get("url") or cfg.get("serverUrl")
    if url:
        lines.append(f"url = {_toml_str(str(url))}")
        if isinstance(cfg.get("headers"), dict) and cfg["headers"]:
            lines.append(f"\n[mcp_servers.{key}.http_headers]")
            for hk, hv in cfg["headers"].items():
                lines.append(f"{_toml_str(hk)} = {_toml_str(str(hv))}")
    else:
        if cfg.get("command"):
            lines.append(f"command = {_toml_str(str(cfg['command']))}")
        args = cfg.get("args") or []
        if args:
            lines.append("args = [" + ", ".join(_toml_str(str(a)) for a in args) + "]")
        if isinstance(cfg.get("env"), dict) and cfg["env"]:
            lines.append(f"\n[mcp_servers.{key}.env]")
            for ek, ev in cfg["env"].items():
                lines.append(f"{_toml_str(ek)} = {_toml_str(str(ev))}")
    return "\n".join(lines) + "\n"


def _neutralize_markdown(text: str) -> str:
    """Replace common Claude-only references with vendor-neutral equivalents."""
    out = text.replace("CLAUDE.md", "AGENTS.md")
    out = out.replace(".claude/skills/", ".agents/skills/")
    out = out.replace(".claude/commands/", ".agents/skills/")
    out = out.replace(".claude/", ".agents/")
    out = re.sub(r"\bClaude Code\b", "coding agents", out)
    return out


def _convert_command_to_skill(
    cmd_file: Path,
    dest_dir: Path,
    root: Path,
    dry_run: bool,
) -> tuple[bool, str]:
    """Return (converted_or_ok, detail_or_conflict_reason)."""
    stem = re.sub(r"[^a-z0-9-]+", "-", cmd_file.stem.lower()).strip("-") or "custom-skill"
    skill_md = dest_dir / stem / "SKILL.md"
    if skill_md.exists():
        return False, f"Conflict: destination skill already exists ({skill_md.relative_to(root)})"

    _ensure_safe_dest(skill_md, root)
    _safe_source(cmd_file, root)
    raw = cmd_file.read_text(encoding="utf-8", errors="replace")
    desc = None
    body = raw
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", raw, re.S)
    if m:
        fm, body = m.group(1), m.group(2)
        dm = re.search(r"^description:\s*(.+)$", fm, re.M)
        if dm:
            desc = dm.group(1).strip().strip('"').strip("'")
    if not desc:
        for line in body.splitlines():
            clean = line.strip().lstrip("#").strip()
            if clean:
                desc = clean[:140]
                break
        desc = desc or f"Migrated workflow from {cmd_file.name}"

    body_clean = _neutralize_markdown(body.replace("$ARGUMENTS", "<user arguments>"))
    content = f"---\nname: {stem}\ndescription: {json.dumps(desc)}\n---\n\n{body_clean.lstrip()}"
    if not dry_run:
        skill_md.parent.mkdir(parents=True, exist_ok=True)
        skill_md.write_text(content, encoding="utf-8")
    return True, str(skill_md.relative_to(root))


def _port_mcp_json(mcp_file: Path, root: Path, dry_run: bool, result: SweepResult) -> bool:
    """Port .mcp.json to .agents/mcp_config.json and .codex/config.toml. Returns True on success."""
    try:
        _safe_source(mcp_file, root)
        raw = json.loads(mcp_file.read_text(encoding="utf-8"))
    except Exception as exc:
        result.warnings.append(f"Invalid JSON in {mcp_file.relative_to(root)} (kept source): {exc}")
        return False

    if not isinstance(raw, dict):
        result.warnings.append(f"Invalid root type in {mcp_file.relative_to(root)} (kept source)")
        return False

    if "mcpServers" in raw and set(raw) != {"mcpServers"}:
        result.warnings.append(f"Unsupported top-level MCP settings in {mcp_file.relative_to(root)} (kept source)")
        return False
    servers = raw.get("mcpServers", raw) if "mcpServers" in raw else raw
    if not isinstance(servers, dict):
        result.warnings.append(f"Invalid mcpServers structure in {mcp_file.relative_to(root)} (kept source)")
        return False
    if not servers:
        return True

    ag_path = mcp_file.parent / ".agents" / "mcp_config.json"
    cx_path = mcp_file.parent / ".codex" / "config.toml"
    try:
        _ensure_safe_dest(ag_path, root)
        _ensure_safe_dest(cx_path, root)
    except ValueError as exc:
        result.warnings.append(str(exc))
        return False

    ag_data: dict = {"mcpServers": {}}
    if ag_path.exists():
        try:
            ag_data = json.loads(ag_path.read_text(encoding="utf-8"))
            if not isinstance(ag_data, dict):
                raise ValueError("root is not a JSON object")
            ag_data.setdefault("mcpServers", {})
            if not isinstance(ag_data["mcpServers"], dict):
                raise ValueError("mcpServers is not an object")
        except Exception as exc:
            result.warnings.append(f"Existing {ag_path.relative_to(root)} is invalid JSON (kept source): {exc}")
            return False

    had_conflict = False
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            result.warnings.append(f"Non-object MCP entry '{name}' in {mcp_file.relative_to(root)} (kept source)")
            return False
        args = cfg.get("args", [])
        maps = [cfg.get(field, {}) for field in ("env", "headers")]
        if (
            not isinstance(args, list)
            or any(not isinstance(value, str) for value in args)
            or any(not isinstance(mapping, dict) or any(not isinstance(v, str) for v in mapping.values())
                   for mapping in maps)
            or any(not isinstance(cfg[key], str) or not cfg[key].strip()
                   for key in ("command", "url", "serverUrl") if key in cfg)
        ):
            result.warnings.append(f"Invalid MCP field types for {name} (kept source)")
            return False
        url_fields = {"url", "serverUrl", "headers", "type"}
        command_fields = {"command", "args", "env", "type"}
        remote = bool(cfg.get("url") or cfg.get("serverUrl"))
        allowed_fields = url_fields if remote else command_fields
        valid_transport = cfg.get("type") in (None, "http", "streamable-http") if remote else cfg.get("type") in (None, "stdio")
        if set(cfg) - allowed_fields or not valid_transport or (cfg.get("url") and cfg.get("serverUrl") and cfg["url"] != cfg["serverUrl"]):
            result.warnings.append(f"Unsupported MCP settings for '{name}' (kept source)")
            return False
        entry: dict = {}
        url = cfg.get("url") or cfg.get("serverUrl")
        if url:
            entry["url"] = url
            if cfg.get("headers"):
                entry["headers"] = cfg["headers"]
        elif cfg.get("command"):
            entry["command"] = cfg["command"]
            if cfg.get("args"):
                entry["args"] = cfg["args"]
            if cfg.get("env"):
                entry["env"] = cfg["env"]
        if not entry:
            result.warnings.append(f"Unsupported MCP entry '{name}' in {mcp_file.relative_to(root)} (kept source)")
            return False
        if name in ag_data["mcpServers"]:
            if ag_data["mcpServers"][name] != entry:
                result.warnings.append(
                    f"Conflicting MCP server '{name}' in {ag_path.relative_to(root)} (kept .mcp.json)"
                )
                had_conflict = True
            continue
        ag_data["mcpServers"][name] = entry

    existing = cx_path.read_text(encoding="utf-8") if cx_path.exists() else ""
    existing_parsed: dict = {}
    if existing.strip():
        try:
            existing_parsed = tomllib.loads(existing)
        except Exception as exc:
            result.warnings.append(f"Existing {cx_path.relative_to(root)} is invalid TOML (kept source): {exc}")
            return False
    existing_cx_servers = existing_parsed.get("mcp_servers", {}) if isinstance(existing_parsed, dict) else {}

    if not isinstance(existing_cx_servers, dict):
        result.warnings.append("Invalid existing Codex MCP servers object (kept source)")
        return False

    new_toml = existing
    appended = False
    for name, cfg in servers.items():
        if name in existing_cx_servers:
            # Compare the complete emitted entry, not only its command/URL.
            prev = existing_cx_servers[name]
            expected = tomllib.loads(_format_codex_mcp_block(name, cfg))["mcp_servers"][name]
            if prev != expected:
                result.warnings.append(
                    f"Conflicting Codex MCP server '{name}' in {cx_path.relative_to(root)} (kept .mcp.json)"
                )
                had_conflict = True
            continue
        block = _format_codex_mcp_block(name, cfg)
        if new_toml and not new_toml.endswith("\n\n"):
            new_toml += "\n" if new_toml.endswith("\n") else "\n\n"
        new_toml += block
        appended = True

    # Validate resulting TOML before writing or allowing source deletion
    try:
        tomllib.loads(new_toml)
    except Exception as exc:
        result.warnings.append(f"Generated invalid TOML for {cx_path.relative_to(root)} (kept source): {exc}")
        return False

    if had_conflict:
        return False

    if not dry_run:
        ag_path.parent.mkdir(parents=True, exist_ok=True)
        ag_path.write_text(json.dumps(ag_data, indent=2) + "\n", encoding="utf-8")
        if appended or not cx_path.exists():
            cx_path.parent.mkdir(parents=True, exist_ok=True)
            cx_path.write_text(new_toml, encoding="utf-8")

    result.migrated.append(f".mcp.json -> {ag_path.relative_to(root)}")
    if appended or not cx_path.exists():
        result.migrated.append(f".mcp.json -> {cx_path.relative_to(root)}")
    return not had_conflict


def sweep_repo(
    root: Path,
    *,
    migrate: bool = True,
    dry_run: bool = True,
    force_delete: bool = False,
) -> SweepResult:
    """Migrate Claude configs to AGENTS.md/.agents/.codex (optional) and remove Claude traces."""
    root = root.resolve()
    result = SweepResult(root=root, dry_run=dry_run)
    if not root.is_dir():
        result.failed = True
        result.warnings.append("Sweep root is not a directory")
        return result
    try:
        plan = _inventory(root)
    except OSError as exc:
        result.failed = True
        result.warnings.append(f"Inventory failed before migration: {exc}")
        return result
    if not dry_run:
        try:
            result.backup_archive = _backup_repo(root, plan)
        except (OSError, tarfile.TarError) as exc:
            result.failed = True
            result.warnings.append(f"Backup failed; no changes made: {exc}")
            return result

    try:
        _apply_inventory(plan, result, migrate=migrate, force_delete=force_delete)
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        result.failed = True
        result.warnings.append(f"Migration stopped. Review the backup before retrying ({type(exc).__name__}).")
        return result

    if not dry_run:
        report = scan_repo(root, include_history=False)
        result.warnings.extend(report.errors)
        result.warnings.extend(f"Review remaining content: {hit.path}:{hit.line_no} ({hit.rule})"
                               for hit in report.content_matches)
        for path in report.banned_files + report.banned_dirs + report.mcp_files + report.reverse_symlinks:
            result.warnings.append(f"Remaining configuration: {path}")
    return result

def _apply_inventory(
    plan: list[SweepDirectory], result: SweepResult, *, migrate: bool, force_delete: bool,
) -> None:
    root = result.root
    dry_run = result.dry_run
    # Rescue all consumers before any source disappears, including cross-directory links.
    # Only materialize links whose resolved terminal target is an approved Claude instruction file.
    rescued_paths: set[Path] = set()
    for row in plan:
        for link in row.links:
            target = link.resolve()
            if Path(os.readlink(link)).name.lower() != "claude.md" and ".claude" not in target.parts:
                continue
            if not target.is_relative_to(root) or not target.is_file():
                result.warnings.append(f"Unresolved or external instruction link: {link.relative_to(root)}")
                continue
            rel_parts = target.relative_to(root).parts
            is_approved_target = (
                target.name.lower() == "claude.md"
                or (".claude" in rel_parts and target.suffix.lower() == ".md")
            )
            if not is_approved_target:
                result.warnings.append(
                    f"Instruction link resolves outside approved Claude instruction files (kept for manual review): {link.relative_to(root)}"
                )
                continue
            content = _neutralize_markdown(target.read_text(encoding="utf-8"))
            if not dry_run:
                with tempfile.NamedTemporaryFile(dir=link.parent, mode="w", encoding="utf-8", delete=False) as handle:
                    handle.write(content)
                os.replace(handle.name, link)
            if link.name.lower() == "agents.md" and target.parent in {link.parent, link.parent / ".claude"}:
                rescued_paths.add(target)
            result.migrated.append(f"Promoted reverse symlink {link.relative_to(root)} to real file")

    for row in plan:
        p = row.parent
        filenames = [item.name for item in row.sources if item.name.lower() not in BANNED_DIRNAMES]
        dirnames = [item.name for item in row.sources if item.name.lower() in BANNED_DIRNAMES]
        files_lower = {item.name.lower(): item for item in row.sources + row.destinations}
        claude_md = files_lower.get("claude.md")
        agents_md = files_lower.get("agents.md")

        # STEP 2: Migrate CLAUDE.md -> AGENTS.md
        claude_md_migrated_ok = True
        if claude_md and migrate and claude_md.resolve() not in rescued_paths:
            target_agents = agents_md or p / "AGENTS.md"
            try:
                if target_agents.is_symlink():
                    raise ValueError(f"Refusing to write through symlinked {target_agents.relative_to(root)}")
                if not target_agents.is_symlink():
                    _ensure_safe_dest(target_agents, root)
                if claude_md.is_symlink():
                    if not target_agents.is_file() or claude_md.resolve() != target_agents.resolve():
                        raise ValueError("Source instruction symlink requires manual review")
                elif not target_agents.exists():
                    _safe_source(claude_md, root)
                    content = _neutralize_markdown(claude_md.read_text(encoding="utf-8", errors="replace"))
                    if not dry_run:
                        target_agents.write_text(content, encoding="utf-8")
                    result.migrated.append(f"{claude_md.relative_to(root)} -> {target_agents.relative_to(root)}")
                elif not claude_md.is_symlink() and not target_agents.is_symlink():
                    ct = claude_md.read_text(encoding="utf-8", errors="replace").strip()
                    at = target_agents.read_text(encoding="utf-8", errors="replace").strip()
                    is_ptr = ct in {"@AGENTS.md", "AGENTS.md", "@./AGENTS.md"}
                    if ct and _neutralize_markdown(ct) != at and not is_ptr:
                        merged = at + "\n\n" + _neutralize_markdown(ct) + "\n"
                        if not dry_run:
                            target_agents.write_text(merged, encoding="utf-8")
                        result.migrated.append(
                            f"Merged {claude_md.relative_to(root)} into {target_agents.relative_to(root)}"
                        )
            except Exception as exc:
                claude_md_migrated_ok = False
                result.warnings.append(f"Could not migrate {claude_md.relative_to(root)} (kept source): {exc}")

        # STEP 3: Port .mcp.json -> .agents/mcp_config.json + .codex/config.toml
        mcp_file = files_lower.get(".mcp.json")
        if mcp_file:
            mcp_ok = True
            if migrate:
                mcp_ok = _port_mcp_json(mcp_file, root, dry_run=dry_run, result=result)
            if mcp_ok or force_delete:
                if not dry_run:
                    mcp_file.unlink()
                result.removed.append(str(mcp_file.relative_to(root)))

        # STEP 4: Handle .claude and .claude-plugin directories AFTER reverse-symlink rescue
        for d in sorted(dirnames):
            if d in PRUNE_DIRS:
                continue
            full_d = p / d
            rel_d = str(full_d.relative_to(root))
            if d.lower() in BANNED_DIRNAMES:
                dir_ok = True
                if migrate and full_d.is_symlink():
                    result.warnings.append(f"Source symlink {rel_d} requires manual review (kept source)")
                    dir_ok = False
                    if not force_delete:
                        continue
                    if not dry_run:
                        full_d.unlink()
                    result.removed.append(rel_d + "/")
                    continue
                if migrate and d.lower() == ".claude":
                    # Any entry outside skills/, commands/, and already-rescued symlink targets is unmigrated
                    handled_top = {"skills", "commands", ".DS_Store"}
                    for entry in sorted(full_d.iterdir()):
                        if entry.name not in handled_top and entry.resolve() not in rescued_paths:
                            result.warnings.append(
                                f"Unmigrated {rel_d}/{entry.name} requires manual review (kept {rel_d}/; pass --force-delete to remove)"
                            )
                            dir_ok = False

                    sdir = full_d / "skills"
                    if sdir.is_symlink() or (sdir.exists() and not sdir.is_dir()):
                        result.warnings.append(f"Unsupported skills directory {rel_d}/skills (kept source)")
                        dir_ok = False
                    elif sdir.is_dir():
                        dest_skills = p / ".agents" / "skills"
                        for item in sorted(sdir.iterdir()):
                            if item.name.startswith("."):
                                result.warnings.append(f"Hidden entry requires manual review: {item.relative_to(root)}")
                                dir_ok = False
                                continue
                            target = dest_skills / item.name
                            if target.exists():
                                result.warnings.append(
                                    f"Skill conflict: {target.relative_to(root)} already exists (kept {rel_d}/)"
                                )
                                dir_ok = False
                                continue
                            try:
                                _safe_source(item, root)
                                if item.is_dir():
                                    _ensure_safe_dest(target, root)
                                    if not dry_run:
                                        dest_skills.mkdir(parents=True, exist_ok=True)
                                        shutil.copytree(item, target, symlinks=True)
                                        for markdown in target.rglob("*.md"):
                                            original = markdown.read_text(encoding="utf-8")
                                            cleaned = _neutralize_markdown(original)
                                            if cleaned != original:
                                                markdown.write_text(cleaned, encoding="utf-8")
                                    result.migrated.append(f"{item.relative_to(root)} -> {target.relative_to(root)}")
                                elif item.suffix == ".md":
                                    ok, detail = _convert_command_to_skill(item, dest_skills, root, dry_run=dry_run)
                                    if ok:
                                        result.migrated.append(f"{item.relative_to(root)} -> {detail}")
                                    else:
                                        result.warnings.append(detail)
                                        dir_ok = False
                                else:
                                    result.warnings.append(f"Unmigrated skill file: {item.relative_to(root)}")
                                    dir_ok = False
                            except Exception as exc:
                                result.warnings.append(f"Skill copy failed for {item.name}: {exc}")
                                dir_ok = False

                    cdir = full_d / "commands"
                    if cdir.is_symlink() or (cdir.exists() and not cdir.is_dir()):
                        result.warnings.append(f"Unsupported commands directory {rel_d}/commands (kept source)")
                        dir_ok = False
                    elif cdir.is_dir():
                        dest_skills = p / ".agents" / "skills"
                        for item in sorted(cdir.iterdir()):
                            if item.name.startswith("."):
                                result.warnings.append(f"Hidden entry requires manual review: {item.relative_to(root)}")
                                dir_ok = False
                                continue
                            if item.is_dir():
                                result.warnings.append(
                                    f"Nested command directory {rel_d}/commands/{item.name}/ not auto-migrated (kept {rel_d}/; pass --force-delete to remove)"
                                )
                                dir_ok = False
                                continue
                            if item.is_file() and item.suffix == ".md":
                                try:
                                    ok, detail = _convert_command_to_skill(item, dest_skills, root, dry_run=dry_run)
                                    if ok:
                                        result.migrated.append(f"{rel_d}/commands/{item.name} -> {detail}")
                                    else:
                                        result.warnings.append(detail)
                                        dir_ok = False
                                except Exception as exc:
                                    result.warnings.append(f"Command conversion failed for {item.name}: {exc}")
                                    dir_ok = False
                            else:
                                result.warnings.append(
                                    f"Unmigrated file {rel_d}/commands/{item.name} (kept {rel_d}/)"
                                )
                                dir_ok = False

                if migrate and d.lower() == ".claude-plugin":
                    try:
                        manifest = full_d / "plugin.json"
                        _safe_source(manifest, root)
                        if any(entry != manifest for entry in full_d.iterdir()):
                            raise ValueError("Additional plugin files require manual review")
                        pdata = json.loads(manifest.read_text(encoding="utf-8"))
                        if not isinstance(pdata, dict):
                            raise ValueError("Plugin manifest must be an object")
                        ag_p = p / "plugin.json"
                        cx_p = p / ".codex-plugin" / "plugin.json"
                        _ensure_safe_dest(ag_p, root)
                        _ensure_safe_dest(cx_p, root)
                        ag_expected = {"name": pdata.get("name", p.name)}
                        if ag_p.exists() and json.loads(ag_p.read_text()) != ag_expected:
                            raise ValueError("Conflicting existing plugin.json")
                        if cx_p.exists() and json.loads(cx_p.read_text()) != pdata:
                            raise ValueError("Conflicting existing Codex plugin.json")
                        if not ag_p.exists():
                            if not dry_run:
                                ag_p.write_text(json.dumps({"name": pdata.get("name", p.name)}, indent=2) + "\n")
                            result.migrated.append(f"{rel_d}/plugin.json -> plugin.json")
                        if not cx_p.exists():
                            if not dry_run:
                                cx_p.parent.mkdir(parents=True, exist_ok=True)
                                cx_p.write_text(json.dumps(pdata, indent=2) + "\n")
                            result.migrated.append(f"{rel_d}/plugin.json -> .codex-plugin/plugin.json")
                    except Exception as exc:
                        result.warnings.append(f"Could not parse {rel_d}/plugin.json (kept source): {exc}")
                        dir_ok = False

                if dir_ok or not migrate or force_delete:
                    if not dry_run:
                        if full_d.is_symlink():
                            full_d.unlink()
                        else:
                            shutil.rmtree(full_d)
                    result.removed.append(rel_d + "/")
                continue

        # STEP 5: Remove banned files only when migrated cleanly (or migrate=False / force_delete)
        for fname in sorted(filenames):
            if fname.lower() in BANNED_FILENAMES:
                if fname.lower() == "claude.md" and not claude_md_migrated_ok and not force_delete:
                    continue
                fpath = p / fname
                if migrate and fname.lower() in {"claude.local.md", ".claudeignore"} and not force_delete:
                    result.warnings.append(f"No safe portable equivalent for {fpath.relative_to(root)} (kept source)")
                    continue
                if not dry_run:
                    fpath.unlink()
                result.removed.append(str(fpath.relative_to(root)))


def sweep_machine(
    *,
    dry_run: bool = True,
    backup_dir: Path | None = None,
    home_override: Path | None = None,
    include_apps: bool = False,
) -> SweepResult:
    """Archive and remove local machine Claude/Anthropic state (~/.claude*, optional Claude Desktop)."""
    home = (home_override or Path.home()).resolve()
    result = SweepResult(root=home, dry_run=dry_run)
    traces = scan_machine(home_override=home_override)
    if not traces:
        return result

    # Mandatory backup tarball BEFORE modifying or deleting anything, preserving relative paths
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    bdir = (backup_dir or (home / "backups" / "kill-claude")).resolve()
    archive_path = bdir / f"claude-machine-backup-{ts}-{os.urandom(6).hex()}.tar.gz"
    result.backup_archive = str(archive_path)

    review_only = set(review_only_machine_paths(home, include_keychain=home_override is None))
    removable: list[Path] = []
    for item in traces:
        if item in review_only:
            result.warnings.append(f"Review manually (kept): {item}")
            continue
        p = Path(item)
        if p.suffix == ".app" and not include_apps:
            result.warnings.append(
                f"Skipped app bundle {p} (not archived; re-run with --include-apps to remove)"
            )
            continue
        removable.append(p)

    if not removable:
        result.backup_archive = None
        return result
    if any(bdir.is_relative_to(p.resolve()) for p in removable):
        result.failed = True
        result.warnings.append("Backup directory is inside a removal target")
        return result
    if not dry_run:
        bdir.mkdir(parents=True, exist_ok=True)
        os.chmod(bdir, 0o700)
        with archive_path.open("xb") as handle, tarfile.open(fileobj=handle, mode="w:gz") as tar:
            os.fchmod(handle.fileno(), 0o600)
            for p in removable:
                if p.suffix == ".app" or not (p.exists() or p.is_symlink()):
                    continue
                try:
                    arcname = str(p.relative_to(home))
                except ValueError:
                    arcname = str(p).lstrip("/")
                tar.add(p, arcname=arcname)


    global_rules = home / ".claude" / "CLAUDE.md"
    canonical = home / ".agents" / "AGENTS.md"
    if global_rules.is_file() and not global_rules.parent.is_symlink() and not global_rules.is_symlink():
        _ensure_safe_dest(canonical, home)
        content = _neutralize_markdown(global_rules.read_text(encoding="utf-8"))
        if canonical.exists() and canonical.read_text(encoding="utf-8") != content:
            result.warnings.append("Global instructions conflict. Kept machine state for manual review.")
            return result
        if not dry_run and not canonical.exists():
            canonical.parent.mkdir(parents=True, exist_ok=True)
            canonical.write_text(content, encoding="utf-8")
        result.migrated.append(f"Global instructions -> {canonical}")

    # Repair ~/.codex/AGENTS.md if it symlinks into ~/.claude/ (resolve relative to link's parent!)
    codex_agents = home / ".codex" / "AGENTS.md"
    if not codex_agents.parent.is_symlink() and codex_agents.is_symlink() and ".claude" in os.readlink(codex_agents):
        raw_link = os.readlink(codex_agents)
        src = (codex_agents.parent / raw_link).resolve()
        canonical = home / ".agents" / "AGENTS.md"
        if not src.is_relative_to(home) or not src.is_file():
            result.warnings.append("External or missing instruction link requires manual review")
            return result
        is_approved_machine_target = (
            src.is_relative_to(home / ".claude") and src.suffix.lower() == ".md"
        )
        if not is_approved_machine_target:
            result.warnings.append(
                "Codex instruction link resolves outside approved ~/.claude instruction files (kept machine state for manual review)."
            )
            return result
        _ensure_safe_dest(canonical, home)
        if src.is_file() and canonical.exists() and canonical.read_text() != _neutralize_markdown(src.read_text()):
            result.warnings.append("Codex instruction conflict. Kept machine state for manual review.")
            return result
        if src.exists() and src.is_file():
            if not dry_run:
                canonical.parent.mkdir(parents=True, exist_ok=True)
                if not canonical.exists():
                    content = _neutralize_markdown(src.read_text(encoding="utf-8", errors="replace"))
                    canonical.write_text(content, encoding="utf-8")
                codex_agents.unlink()
                codex_agents.symlink_to(canonical)
            result.migrated.append(f"Detached {codex_agents} from ~/.claude -> {canonical}")

    for p in removable:
        if not dry_run:
            try:
                if p.is_symlink() or p.is_file():
                    p.unlink(missing_ok=True)
                elif p.is_dir():
                    shutil.rmtree(p)
            except OSError as exc:
                result.warnings.append(f"Failed to remove {p}: {exc}")
                continue
        result.removed.append(str(p))

    return result
