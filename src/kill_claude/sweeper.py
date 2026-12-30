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
from kill_claude.scanner import scan_machine


@dataclass
class SweepResult:
    root: Path
    dry_run: bool
    migrated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    backup_archive: str | None = None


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


def _backup_repo(root: Path) -> str | None:
    """Archive affected source/destination entries, including ignored and untracked files."""
    candidates: set[Path] = set()
    for dirpath, dirs, files in os.walk(root):
        parent = Path(dirpath)
        if parent != root and (parent / ".git").exists():
            dirs[:] = []
            continue
        banned_dirs = [d for d in dirs if d.lower() in BANNED_DIRNAMES]
        banned_files = [f for f in files if f.lower() in BANNED_FILENAMES or f.lower() == ".mcp.json"]
        if banned_dirs or banned_files or any(f.lower() == "agents.md" and (parent / f).is_symlink() for f in files):
            candidates.update(parent / n for n in banned_dirs + banned_files)
            for n in files + dirs:
                if n.lower() in {"agents.md", ".agents", ".codex", ".codex-plugin", "plugin.json"}:
                    candidates.add(parent / n)
        dirs[:] = [d for d in dirs if d not in PRUNE_DIRS and d not in banned_dirs
                   and d not in {".agents", ".codex", ".codex-plugin"}]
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
        result.warnings.append("Sweep root is not a directory")
        return result
    if not dry_run:
        try:
            result.backup_archive = _backup_repo(root)
        except (OSError, tarfile.TarError) as exc:
            result.warnings.append(f"Backup failed; no changes made: {exc}")
            return result

    for dirpath, dirnames, filenames in os.walk(root):
        p = Path(dirpath)
        if p != root and (p / ".git").exists():
            dirnames[:] = []
            continue

        files_lower = {f.lower(): p / f for f in filenames}
        claude_md = files_lower.get("claude.md")
        agents_md = files_lower.get("agents.md")

        # STEP 1 (BEFORE removing .claude/ or CLAUDE.md): Rescue reverse symlink AGENTS.md -> *claude*
        rescued_paths: set[Path] = set()
        if migrate and agents_md and agents_md.is_symlink():
            raw_tgt = os.readlink(agents_md)
            resolved_tgt = (agents_md.parent / raw_tgt).resolve()
            if "claude" in raw_tgt.lower():
                if not resolved_tgt.is_relative_to(root):
                    result.warnings.append(
                        f"Refusing to read reverse-symlink target outside repo: {agents_md.relative_to(root)} -> {raw_tgt}"
                    )
                elif resolved_tgt.exists() and resolved_tgt.is_file():
                    content = _neutralize_markdown(resolved_tgt.read_text(encoding="utf-8", errors="replace"))
                    if not dry_run:
                        agents_md.unlink()
                        agents_md.write_text(content, encoding="utf-8")
                    rescued_paths.add(resolved_tgt)
                    result.migrated.append(
                        f"Promoted reverse symlink {agents_md.relative_to(root)} -> real file (from {raw_tgt})"
                    )
                else:
                    result.warnings.append(
                        f"Dangling reverse symlink {agents_md.relative_to(root)} -> {raw_tgt}; manual fix needed"
                    )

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
                        merged = at + "\n\n<!-- Migrated from CLAUDE.md -->\n\n" + _neutralize_markdown(ct) + "\n"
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
        next_dirs: list[str] = []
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
            next_dirs.append(d)
        dirnames[:] = next_dirs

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

    return result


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
    archive_path = bdir / f"claude-machine-backup-{ts}.tar.gz"
    result.backup_archive = str(archive_path)

    removable: list[Path] = []
    for item in traces:
        p = Path(item)
        if p.suffix == ".app" and not include_apps:
            result.warnings.append(
                f"Skipped app bundle {p} (not archived; re-run with --include-apps to remove)"
            )
            continue
        removable.append(p)

    if not dry_run:
        bdir.mkdir(parents=True, exist_ok=True)
        os.chmod(bdir, 0o700)
        with tarfile.open(archive_path, "w:gz") as tar:
            for p in removable:
                if p.suffix == ".app" or not p.exists():
                    continue
                try:
                    arcname = str(p.resolve().relative_to(home))
                except ValueError:
                    arcname = str(p).lstrip("/")
                tar.add(p, arcname=arcname)
        os.chmod(archive_path, 0o600)

    # Repair ~/.codex/AGENTS.md if it symlinks into ~/.claude/ (resolve relative to link's parent!)
    codex_agents = home / ".codex" / "AGENTS.md"
    if codex_agents.is_symlink() and ".claude" in os.readlink(codex_agents):
        raw_link = os.readlink(codex_agents)
        src = (codex_agents.parent / raw_link).resolve()
        canonical = home / ".agents" / "AGENTS.md"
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
