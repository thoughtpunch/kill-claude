"""Safe migration to vendor-neutral AGENTS.md + removal of Claude/Anthropic traces."""

from __future__ import annotations

import json
import os
import re
import shutil
import tarfile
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


def _toml_str(value: str) -> str:
    return json.dumps(value)


def _format_codex_mcp_block(name: str, cfg: dict) -> str:
    key = f'"{name}"' if not re.match(r"^[A-Za-z0-9_-]+$", name) else name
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


def _convert_command_to_skill(cmd_file: Path, dest_dir: Path, dry_run: bool) -> str:
    stem = re.sub(r"[^a-z0-9-]+", "-", cmd_file.stem.lower()).strip("-") or "custom-skill"
    skill_md = dest_dir / stem / "SKILL.md"
    if skill_md.exists():
        return f"skip existing {skill_md.name}"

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
    return str(skill_md)


def _port_mcp_json(mcp_file: Path, root: Path, dry_run: bool, result: SweepResult) -> None:
    try:
        raw = json.loads(mcp_file.read_text(encoding="utf-8"))
    except Exception as exc:
        result.warnings.append(f"Invalid JSON in {mcp_file.relative_to(root)}: {exc}")
        return

    servers = raw.get("mcpServers", raw)
    if not isinstance(servers, dict) or not servers:
        return

    # Antigravity: .agents/mcp_config.json
    ag_path = mcp_file.parent / ".agents" / "mcp_config.json"
    ag_data: dict = {"mcpServers": {}}
    if ag_path.exists():
        try:
            ag_data = json.loads(ag_path.read_text(encoding="utf-8"))
            ag_data.setdefault("mcpServers", {})
        except Exception:
            ag_data = {"mcpServers": {}}
    for name, cfg in servers.items():
        if isinstance(cfg, dict) and name not in ag_data["mcpServers"]:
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
            if entry:
                ag_data["mcpServers"][name] = entry

    if not dry_run:
        ag_path.parent.mkdir(parents=True, exist_ok=True)
        ag_path.write_text(json.dumps(ag_data, indent=2) + "\n", encoding="utf-8")
    result.migrated.append(f".mcp.json -> {ag_path.relative_to(root)}")

    # Codex: .codex/config.toml
    cx_path = mcp_file.parent / ".codex" / "config.toml"
    existing = cx_path.read_text(encoding="utf-8") if cx_path.exists() else ""
    appended = False
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            continue
        if f"[mcp_servers.{name}]" in existing or f'[mcp_servers."{name}"]' in existing:
            continue
        block = _format_codex_mcp_block(name, cfg)
        if existing and not existing.endswith("\n\n"):
            existing += "\n" if existing.endswith("\n") else "\n\n"
        existing += block
        appended = True

    if appended or not cx_path.exists():
        if not dry_run:
            cx_path.parent.mkdir(parents=True, exist_ok=True)
            cx_path.write_text(existing, encoding="utf-8")
        result.migrated.append(f".mcp.json -> {cx_path.relative_to(root)}")


def sweep_repo(
    root: Path,
    *,
    migrate: bool = True,
    dry_run: bool = True,
) -> SweepResult:
    """Migrate Claude configs to AGENTS.md/.agents/.codex (optional) and remove Claude traces."""
    root = root.resolve()
    result = SweepResult(root=root, dry_run=dry_run)

    for dirpath, dirnames, filenames in os.walk(root):
        p = Path(dirpath)
        if p != root and (p / ".git").exists():
            dirnames[:] = []
            continue

        # Handle .claude and .claude-plugin directories
        next_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in PRUNE_DIRS:
                continue
            full_d = p / d
            rel_d = str(full_d.relative_to(root))
            if d in BANNED_DIRNAMES:
                if migrate and d == ".claude":
                    # Port skills -> .agents/skills
                    sdir = full_d / "skills"
                    if sdir.exists() and sdir.is_dir():
                        dest_skills = p / ".agents" / "skills"
                        for item in sorted(sdir.iterdir()):
                            if item.name.startswith("."):
                                continue
                            target = dest_skills / item.name
                            if not target.exists():
                                if not dry_run:
                                    dest_skills.mkdir(parents=True, exist_ok=True)
                                    if item.is_dir():
                                        shutil.copytree(item, target, symlinks=False)
                                    elif item.suffix == ".md":
                                        _convert_command_to_skill(item, dest_skills, dry_run=False)
                                result.migrated.append(f"{rel_d}/skills/{item.name} -> .agents/skills/{item.name}")

                    # Port custom commands -> .agents/skills
                    cdir = full_d / "commands"
                    if cdir.exists() and cdir.is_dir():
                        dest_skills = p / ".agents" / "skills"
                        for item in sorted(cdir.iterdir()):
                            if item.name.startswith(".") or item.name in ("opsx", "cospec"):
                                continue
                            if item.is_file() and item.suffix == ".md":
                                dest_str = _convert_command_to_skill(item, dest_skills, dry_run=dry_run)
                                result.migrated.append(f"{rel_d}/commands/{item.name} -> {dest_str}")

                if migrate and d == ".claude-plugin" and (full_d / "plugin.json").exists():
                    try:
                        pdata = json.loads((full_d / "plugin.json").read_text(encoding="utf-8"))
                        ag_p = p / "plugin.json"
                        if not ag_p.exists():
                            if not dry_run:
                                ag_p.write_text(json.dumps({"name": pdata.get("name", p.name)}, indent=2) + "\n")
                            result.migrated.append(f"{rel_d}/plugin.json -> plugin.json")
                        cx_p = p / ".codex-plugin" / "plugin.json"
                        if not cx_p.exists():
                            if not dry_run:
                                cx_p.parent.mkdir(parents=True, exist_ok=True)
                                cx_p.write_text(json.dumps(pdata, indent=2) + "\n")
                            result.migrated.append(f"{rel_d}/plugin.json -> .codex-plugin/plugin.json")
                    except Exception as exc:
                        result.warnings.append(f"Could not parse {rel_d}/plugin.json: {exc}")

                if not dry_run:
                    if full_d.is_symlink():
                        full_d.unlink()
                    else:
                        shutil.rmtree(full_d)
                result.removed.append(rel_d + "/")
                continue
            next_dirs.append(d)
        dirnames[:] = next_dirs

        files_lower = {f.lower(): p / f for f in filenames}
        claude_md = files_lower.get("claude.md")
        agents_md = files_lower.get("agents.md")

        # CRITICAL: Rescue reverse symlink AGENTS.md -> CLAUDE.md BEFORE deleting CLAUDE.md!
        if agents_md and agents_md.is_symlink():
            tgt = os.readlink(agents_md)
            if "claude" in tgt.lower() and claude_md and claude_md.exists():
                content = _neutralize_markdown(claude_md.read_text(encoding="utf-8", errors="replace"))
                if not dry_run:
                    agents_md.unlink()
                    agents_md.write_text(content, encoding="utf-8")
                result.migrated.append(f"Promoted reverse symlink {agents_md.relative_to(root)} -> real file")

        # Migrate CLAUDE.md -> AGENTS.md
        if claude_md and migrate:
            target_agents = p / "AGENTS.md"
            if not target_agents.exists():
                content = _neutralize_markdown(claude_md.read_text(encoding="utf-8", errors="replace"))
                if not dry_run:
                    target_agents.write_text(content, encoding="utf-8")
                result.migrated.append(f"{claude_md.relative_to(root)} -> {target_agents.relative_to(root)}")
            elif not claude_md.is_symlink():
                # Check if CLAUDE.md has non-trivial content missing from AGENTS.md
                ct = claude_md.read_text(encoding="utf-8", errors="replace").strip()
                at = target_agents.read_text(encoding="utf-8", errors="replace").strip()
                is_ptr = len(ct) < 450 and "AGENTS.md" in ct
                if ct and ct != at and not is_ptr:
                    merged = at + "\n\n<!-- Migrated from CLAUDE.md -->\n\n" + _neutralize_markdown(ct) + "\n"
                    if not dry_run:
                        target_agents.write_text(merged, encoding="utf-8")
                    result.migrated.append(
                        f"Merged {claude_md.relative_to(root)} into {target_agents.relative_to(root)}"
                    )

        # Port .mcp.json -> .agents/mcp_config.json + .codex/config.toml
        mcp_file = files_lower.get(".mcp.json")
        if mcp_file:
            if migrate:
                _port_mcp_json(mcp_file, root, dry_run=dry_run, result=result)
            if not dry_run:
                mcp_file.unlink()
            result.removed.append(str(mcp_file.relative_to(root)))

        # Remove banned files
        for fname in sorted(filenames):
            if fname.lower() in BANNED_FILENAMES:
                fpath = p / fname
                if not dry_run:
                    fpath.unlink()
                result.removed.append(str(fpath.relative_to(root)))

    return result


def sweep_machine(
    *,
    dry_run: bool = True,
    backup_dir: Path | None = None,
    home_override: Path | None = None,
) -> SweepResult:
    """Archive and remove local machine Claude/Anthropic state (~/.claude*, Claude Desktop)."""
    home = (home_override or Path.home()).resolve()
    result = SweepResult(root=home, dry_run=dry_run)
    traces = scan_machine(home_override=home_override)
    if not traces:
        return result

    # Repair ~/.codex/AGENTS.md if it symlinks into ~/.claude/
    codex_agents = home / ".codex" / "AGENTS.md"
    if codex_agents.is_symlink() and ".claude" in os.readlink(codex_agents):
        src = Path(os.readlink(codex_agents))
        canonical = home / ".agents" / "AGENTS.md"
        if src.exists():
            content = _neutralize_markdown(src.read_text(encoding="utf-8", errors="replace"))
            if not dry_run:
                canonical.parent.mkdir(parents=True, exist_ok=True)
                canonical.write_text(content, encoding="utf-8")
                codex_agents.unlink()
                codex_agents.symlink_to(canonical)
            result.migrated.append(f"Detached {codex_agents} from ~/.claude -> {canonical}")

    # Mandatory backup tarball before removal
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    bdir = (backup_dir or (home / "backups" / "kill-claude")).resolve()
    archive_path = bdir / f"claude-machine-backup-{ts}.tar.gz"
    result.backup_archive = str(archive_path)

    if not dry_run:
        bdir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive_path, "w:gz") as tar:
            for item in traces:
                p = Path(item)
                # Don't archive massive .app bundles into tarball; archive user config/state only
                if p.suffix == ".app":
                    continue
                if p.exists():
                    tar.add(p, arcname=p.name)

    for item in traces:
        p = Path(item)
        if not dry_run:
            if p.is_symlink() or p.is_file():
                p.unlink(missing_ok=True)
            elif p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
        result.removed.append(item)

    return result
