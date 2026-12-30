"""Настройка MCP-клиентов для kz-osint-sources на macOS, Linux и Windows.

Безопасно добавляет или обновляет запись kz-osint в конфигах:
- Claude Desktop (macOS: ~/Library/Application Support/Claude/claude_desktop_config.json,
  Linux: ~/.config/Claude/claude_desktop_config.json, Windows: %APPDATA%/Claude/claude_desktop_config.json)
- Claude Code CLI (~/.claude.json + ~/.claude/skills/kz-factcheck/SKILL.md)
- Google Antigravity (~/.gemini/config/mcp_config.json + ~/.gemini/config/skills/kz-factcheck/SKILL.md)
- ChatGPT Desktop / Codex CLI (~/.codex/config.toml + ~/.codex/skills/kz-factcheck/SKILL.md)
- Grok CLI (~/.grok/config.toml + ~/.grok/skills/kz-factcheck/SKILL.md)

Всегда пишет UTF-8 без BOM и абсолютные пути (без ~), сохраняя остальные серверы и настройки.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path

ALL_CLIENTS = ("claude", "claude_code", "antigravity", "codex", "grok")


def detect_os() -> str:
    override = os.environ.get("KZ_OSINT_OS", "").strip()
    if override:
        return override
    return platform.system()


def to_posix_if_needed(path_str: str, os_name: str) -> str:
    if os_name != "Windows":
        # На Windows при симуляции macOS/Linux через Git Bash конвертируем C:\... -> /c/...
        m = re.match(r"^([A-Za-z]):[\\/](.*)$", path_str)
        if m:
            drive = m.group(1).lower()
            rest = m.group(2).replace("\\", "/")
            return f"/{drive}/{rest}"
        return path_str.replace("\\", "/")
    return path_str


def default_python_path(repo_root: Path, os_name: str) -> str:
    if os_name == "Windows":
        venv_py = repo_root / ".venv" / "Scripts" / "python.exe"
        return str(venv_py if venv_py.exists() else Path(sys.executable))
    venv_py = repo_root / ".venv" / "bin" / "python"
    raw = str(venv_py if venv_py.exists() else Path(sys.executable))
    return to_posix_if_needed(raw, os_name)


def claude_config_path(home: Path, os_name: str) -> Path:
    if os_name == "Darwin":
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if os_name == "Windows":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else (home / "AppData" / "Roaming")
        return base / "Claude" / "claude_desktop_config.json"
    return home / ".config" / "Claude" / "claude_desktop_config.json"


def client_targets(home: Path, os_name: str) -> dict[str, Path]:
    return {
        "claude": claude_config_path(home, os_name),
        "claude_code": home / ".claude.json",
        "antigravity": home / ".gemini" / "config" / "mcp_config.json",
        "codex": home / ".codex" / "config.toml",
        "grok": home / ".grok" / "config.toml",
    }


def detect_installed_clients(home: Path, os_name: str) -> list[str]:
    targets = client_targets(home, os_name)
    found: list[str] = []
    for name, cfg in targets.items():
        if name == "claude_code":
            # ~/.claude.json лежит прямо в home, поэтому проверяем сам файл или ~/.claude/
            if cfg.exists() or (home / ".claude").exists():
                found.append(name)
        elif cfg.exists() or cfg.parent.exists():
            found.append(name)
        elif name == "claude" and os_name == "Darwin" and Path("/Applications/Claude.app").exists():
            found.append(name)
    return found


def update_json_config(
    path: Path,
    python_cmd: str,
    server_args: list[str],
    dry_run: bool,
    entry_type: str | None = None,
) -> str:
    data: dict = {}
    if path.exists():
        raw = path.read_text(encoding="utf-8-sig").strip()
        if raw:
            data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Ожидался JSON-объект в {path}")
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"Поле mcpServers в {path} не является объектом")
    entry: dict = {}
    if entry_type:
        entry["type"] = entry_type
    entry["command"] = python_cmd
    entry["args"] = server_args
    servers["kz-osint"] = entry
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8", newline="\n")
    return str(path)


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _strip_toml_section(text: str, section_prefix: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    for line in lines:
        m = header_re.match(line)
        if m:
            sec = m.group(1).strip()
            if sec == section_prefix or sec.startswith(section_prefix + "."):
                skipping = True
                continue
            skipping = False
        if not skipping:
            out.append(line)
    # Убираем лишние пустые строки в конце
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def update_toml_config(path: Path, python_cmd: str, server_args: list[str], dry_run: bool) -> str:
    existing = ""
    if path.exists():
        existing = path.read_text(encoding="utf-8-sig")
    cleaned = _strip_toml_section(existing, "mcp_servers.kz-osint")
    args_toml = ", ".join(_toml_str(a) for a in server_args)
    block = (
        "[mcp_servers.kz-osint]\n"
        f"command = {_toml_str(python_cmd)}\n"
        f"args = [{args_toml}]\n"
    )
    rendered = (cleaned + "\n\n" + block) if cleaned.strip() else block
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8", newline="\n")
    return str(path)


def restore_codex_marketplace_plugins(home: Path, dry_run: bool) -> list[str]:
    """Возвращает command='python3' в кэше плагина маркетплейса, если прошлый запуск
    записал туда абсолютный путь (ChatGPT Desktop не допускает абсолютные пути в plugin mcp.json)."""
    plugin_root = home / ".codex" / "plugins" / "cache" / "kz-osint-sources"
    if not plugin_root.exists():
        return []
    restored: list[str] = []
    for mcp_file in sorted(plugin_root.rglob("mcp.json")):
        try:
            raw = mcp_file.read_text(encoding="utf-8-sig").strip()
            data = json.loads(raw) if raw else {}
        except Exception:
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict) or "kz-osint" not in servers:
            continue
        entry = servers["kz-osint"]
        if not isinstance(entry, dict) or entry.get("command") == "python3":
            continue
        entry["command"] = "python3"
        rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if not dry_run:
            mcp_file.write_text(rendered, encoding="utf-8", newline="\n")
        restored.append(str(mcp_file))
    return restored


def disable_codex_marketplace_plugin(path: Path, dry_run: bool) -> bool:
    """Если в config.toml включен плагин kz-osint@kz-osint-sources, переводит его в enabled = false,
    чтобы не было сломанного дубля рядом с рабочим [mcp_servers.kz-osint]."""
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    out: list[str] = []
    in_plugin = False
    changed = False
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    for line in lines:
        m = header_re.match(line)
        if m:
            sec = m.group(1).strip()
            in_plugin = sec in ('plugins."kz-osint@kz-osint-sources"', "plugins.'kz-osint@kz-osint-sources'")
            out.append(line)
            continue
        if in_plugin and re.match(r"^\s*enabled\s*=\s*true\s*$", line, re.I):
            out.append("enabled = false")
            changed = True
            continue
        out.append(line)
    if changed and not dry_run:
        path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    return changed


def install_skill(repo_root: Path, dest_dir: Path, dry_run: bool) -> str | None:
    src = repo_root / "skills" / "kz-factcheck" / "SKILL.md"
    if not src.exists():
        return None
    dst = dest_dir / "kz-factcheck" / "SKILL.md"
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    return str(dst)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Настройка MCP-клиентов для kz-osint-sources")
    parser.add_argument("--repo", default="", help="Путь к корню репозитория")
    parser.add_argument("--python", dest="python_cmd", default="", help="Путь к интерпретатору Python")
    parser.add_argument("--clients", default="auto",
                        help="auto, all или список через запятую: claude,claude_code,antigravity,codex,grok")
    parser.add_argument("--mode", choices=("compact", "full", "minimal"), default="compact",
                        help="Режим MCP-сервера для клиентов (по умолчанию compact: 24 инструмента)")
    parser.add_argument("--dry-run", action="store_true", help="Показать изменения без записи файлов")
    args = parser.parse_args(argv)

    os_name = detect_os()
    repo_root = Path(args.repo).resolve() if args.repo else Path(__file__).resolve().parent.parent
    home = Path(os.environ.get("HOME") or Path.home()).resolve() if os_name != "Windows" else Path.home().resolve()
    python_cmd = args.python_cmd or default_python_path(repo_root, os_name)
    server_path = to_posix_if_needed(str(repo_root / "mcp" / "server.py"), os_name)
    python_cmd = to_posix_if_needed(python_cmd, os_name)

    if args.clients == "all":
        selected = list(ALL_CLIENTS)
    elif args.clients == "auto":
        selected = detect_installed_clients(home, os_name)
    else:
        selected = [c.strip().lower() for c in args.clients.split(",") if c.strip()]
        unknown = [c for c in selected if c not in ALL_CLIENTS]
        if unknown:
            print(f"Неизвестные клиенты: {', '.join(unknown)}. Доступны: {', '.join(ALL_CLIENTS)}", file=sys.stderr)
            return 2

    if not selected:
        print("Установленные MCP-клиенты не найдены автоматически.")
        print("Можно настроить вручную или запустить с --clients all (claude, claude_code, antigravity, codex, grok).")
        return 0

    targets = client_targets(home, os_name)
    prefix = "[dry-run] " if args.dry_run else ""
    server_args = [server_path] if args.mode == "full" else [server_path, f"--{args.mode}"]
    for name in selected:
        cfg = targets[name]
        if name == "claude":
            out = update_json_config(cfg, python_cmd, server_args, args.dry_run)
            print(f"{prefix}OK {name:12s} -> {out}")
        elif name == "claude_code":
            out = update_json_config(cfg, python_cmd, server_args, args.dry_run, entry_type="stdio")
            print(f"{prefix}OK {name:12s} -> {out}")
            sk = install_skill(repo_root, home / ".claude" / "skills", args.dry_run)
            if sk:
                print(f"{prefix}OK claude skill -> {sk}")
        elif name == "antigravity":
            out = update_json_config(cfg, python_cmd, server_args, args.dry_run)
            print(f"{prefix}OK {name:12s} -> {out}")
            sk = install_skill(repo_root, home / ".gemini" / "config" / "skills", args.dry_run)
            if sk:
                print(f"{prefix}OK agy skill    -> {sk}")
        elif name == "codex":
            # Всегда подключаем рабочий [mcp_servers.kz-osint] в config.toml с точным путем к .venv
            # и --compact (24 инструмента по источникам = доступ ко всем 152 функциям).
            # В кэше плагина маркетплейса абсолютные пути не допускаются, поэтому восстанавливаем его
            # при необходимости и отключаем дубль плагина в config.toml.
            codex_args = [server_path, "--minimal"] if args.mode == "minimal" else [server_path, "--compact"]
            restore_codex_marketplace_plugins(home, args.dry_run)
            if disable_codex_marketplace_plugin(cfg, args.dry_run):
                print(f"{prefix}OK codex dedup  -> отключен дубль плагина kz-osint@kz-osint-sources в {cfg}")
            out = update_toml_config(cfg, python_cmd, codex_args, args.dry_run)
            print(f"{prefix}OK {name:12s} -> {out}")
            sk = install_skill(repo_root, home / ".codex" / "skills", args.dry_run)
            if sk:
                print(f"{prefix}OK codex skill  -> {sk}")
        else:
            out = update_toml_config(cfg, python_cmd, server_args, args.dry_run)
            print(f"{prefix}OK {name:12s} -> {out}")
            sk = install_skill(repo_root, home / ".grok" / "skills", args.dry_run)
            if sk:
                print(f"{prefix}OK grok skill   -> {sk}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
