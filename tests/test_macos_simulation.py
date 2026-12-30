"""Симуляция установки на macOS (MacBook) и кроссплатформенные проверки kz-osint-sources.

Запуск:
    python tests/test_macos_simulation.py
    python -m unittest tests/test_macos_simulation.py -v

Что проверяет:
1. install.sh имеет Unix LF (без CRLF), не использует PowerShell и проходит bash -n.
2. Симуляция MacBook (Apple Silicon, uname -s == Darwin, uname -m == arm64) в реальном bash:
   - изолированный HOME с пробелами ("Library/Application Support/Claude/...");
   - запуск install.sh --offline --skip-venv --clients all;
   - проверка сгенерированных JSON (Claude Desktop, Claude Code, Antigravity) и TOML (Codex, Grok):
     UTF-8 без BOM, абсолютные POSIX-пути без ~ и без обратных слешей, сохранение
     существующих серверов и настроек, копирование skills/kz-factcheck/SKILL.md;
   - повторный запуск (идемпотентность, без дублей секций в TOML).
3. Симуляция Windows (KZ_OSINT_OS=Windows) через scripts/configure_clients.py.
4. Проверка JSON-манифестов плагина и маркетплейса (валидный UTF-8 без BOM).
5. Живой MCP stdio handshake (initialize + notifications/initialized + tools/list).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def find_bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found
    return None


def win_to_posix(path: Path) -> str:
    raw = str(path.resolve())
    if os.name == "nt" and len(raw) >= 2 and raw[1] == ":":
        return f"/{raw[0].lower()}/{raw[2:].lstrip(os.sep).replace(os.sep, '/')}"
    return raw


class MacOSSimulationTests(unittest.TestCase):
    def test_install_sh_lf_and_syntax(self) -> None:
        install_sh = ROOT / "install.sh"
        raw = install_sh.read_bytes()
        self.assertTrue(raw.startswith(b"#!/usr/bin/env bash\n"), "install.sh должен начинаться с #!/usr/bin/env bash и LF")
        self.assertNotIn(b"\r\n", raw, "install.sh содержит CRLF: на macOS это сломает shebang")
        text = raw.decode("utf-8")
        code_only = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("powershell", code_only.lower(), "install.sh не должен вызывать PowerShell")

        bash = find_bash()
        if not bash:
            self.skipTest("bash не найден в системе")
        res = subprocess.run(
            [bash, "-n", win_to_posix(install_sh)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, f"bash -n install.sh failed: {res.stderr}")

        update_cmd = ROOT / "update.command"
        upd_raw = update_cmd.read_bytes()
        self.assertTrue(upd_raw.startswith(b"#!/usr/bin/env bash\n"), "update.command должен иметь Unix LF")
        self.assertNotIn(b"\r\n", upd_raw, "update.command содержит CRLF")
        res_upd = subprocess.run(
            [bash, "-n", win_to_posix(update_cmd)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res_upd.returncode, 0, f"bash -n update.command failed: {res_upd.stderr}")
        self.assertTrue((ROOT / "update.bat").exists(), "Отсутствует update.bat для Windows")

    def test_macos_full_install_simulation(self) -> None:
        bash = find_bash()
        if not bash:
            self.skipTest("bash не найден в системе")

        with tempfile.TemporaryDirectory(prefix="kz_osint_macos_sim_") as tmp:
            tmp_path = Path(tmp)
            fake_home = tmp_path / "Users" / "macbook_student"
            fake_bin = tmp_path / "fake_bin"
            fake_bin.mkdir(parents=True)

            # Мок uname: имитируем MacBook на Apple Silicon (Darwin / arm64)
            uname_mock = fake_bin / "uname"
            uname_mock.write_text(
                "#!/usr/bin/env bash\n"
                "if [ \"${1:-}\" = \"-m\" ]; then echo arm64; else echo Darwin; fi\n",
                encoding="utf-8",
                newline="\n",
            )
            try:
                uname_mock.chmod(0o755)
            except OSError:
                pass

            # Предзаполненные конфиги пользователя MacBook (с пробелами в пути Claude!)
            claude_cfg = fake_home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
            claude_cfg.parent.mkdir(parents=True, exist_ok=True)
            claude_cfg.write_text(
                json.dumps({"mcpServers": {"existing-mcp": {"command": "/usr/local/bin/demo", "args": []}}}, indent=2),
                encoding="utf-8", newline="\n",
            )

            ag_cfg = fake_home / ".gemini" / "config" / "mcp_config.json"
            ag_cfg.parent.mkdir(parents=True, exist_ok=True)
            ag_cfg.write_text(
                json.dumps({"mcpServers": {"keep-me": {"command": "/opt/bin/x", "args": []}}}, indent=2),
                encoding="utf-8", newline="\n",
            )

            claude_code_cfg = fake_home / ".claude.json"
            claude_code_cfg.write_text(
                json.dumps({"numStartups": 3, "mcpServers": {"other-mcp": {"type": "stdio", "command": "/usr/bin/x", "args": []}}}, indent=2),
                encoding="utf-8", newline="\n",
            )

            codex_cfg = fake_home / ".codex" / "config.toml"
            codex_cfg.parent.mkdir(parents=True, exist_ok=True)
            codex_cfg.write_text('model = "gpt-5"\n', encoding="utf-8", newline="\n")

            grok_cfg = fake_home / ".grok" / "config.toml"
            grok_cfg.parent.mkdir(parents=True, exist_ok=True)
            grok_cfg.write_text('model = "grok-4"\n', encoding="utf-8", newline="\n")

            env = os.environ.copy()
            env["HOME"] = str(fake_home)
            env["KZ_OSINT_PYTHON"] = win_to_posix(Path(sys.executable))
            env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")

            install_cmd = [
                bash, "-c",
                f'export PATH="{win_to_posix(fake_bin)}:$PATH"; '
                f'exec bash "{win_to_posix(ROOT / "install.sh")}" --offline --skip-venv --clients all',
            ]
            # Первый прогон
            r1 = subprocess.run(install_cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r1.returncode, 0, f"install.sh failed:\nSTDOUT:\n{r1.stdout}\nSTDERR:\n{r1.stderr}")
            self.assertIn("Darwin / arm64", r1.stdout)
            self.assertIn("Всего инструментов:", r1.stdout)

            # Повторный прогон (проверка идемпотентности)
            r2 = subprocess.run(install_cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r2.returncode, 0, f"install.sh 2nd run failed:\n{r2.stderr}")

            # 1. Проверяем Claude Desktop (macOS Application Support)
            claude_bytes = claude_cfg.read_bytes()
            self.assertFalse(claude_bytes.startswith(b"\xef\xbb\xbf"), "JSON не должен содержать UTF-8 BOM")
            claude_data = json.loads(claude_bytes.decode("utf-8"))
            self.assertIn("existing-mcp", claude_data["mcpServers"])
            self.assertIn("kz-osint", claude_data["mcpServers"])
            kz_entry = claude_data["mcpServers"]["kz-osint"]
            self.assertNotIn("~", kz_entry["command"])
            self.assertNotIn("\\", kz_entry["command"])
            self.assertTrue(kz_entry["args"][0].endswith("/mcp/server.py"))
            self.assertEqual(kz_entry["args"][-1], "--compact")
            self.assertNotIn("\\", kz_entry["args"][0])

            # 2. Проверяем Antigravity и навык SKILL.md
            ag_bytes = ag_cfg.read_bytes()
            self.assertFalse(ag_bytes.startswith(b"\xef\xbb\xbf"))
            ag_data = json.loads(ag_bytes.decode("utf-8"))
            self.assertIn("keep-me", ag_data["mcpServers"])
            self.assertIn("kz-osint", ag_data["mcpServers"])
            self.assertEqual(ag_data["mcpServers"]["kz-osint"]["args"][-1], "--compact")
            ag_skill = fake_home / ".gemini" / "config" / "skills" / "kz-factcheck" / "SKILL.md"
            self.assertTrue(ag_skill.exists(), "Навык kz-factcheck должен копироваться для Antigravity")

            # 2b. Проверяем Claude Code (~/.claude.json + ~/.claude/skills)
            cc_bytes = claude_code_cfg.read_bytes()
            self.assertFalse(cc_bytes.startswith(b"\xef\xbb\xbf"))
            cc_data = json.loads(cc_bytes.decode("utf-8"))
            self.assertEqual(cc_data.get("numStartups"), 3)
            self.assertIn("other-mcp", cc_data["mcpServers"])
            cc_entry = cc_data["mcpServers"]["kz-osint"]
            self.assertEqual(cc_entry.get("type"), "stdio")
            self.assertNotIn("~", cc_entry["command"])
            self.assertNotIn("\\", cc_entry["command"])
            self.assertTrue(cc_entry["args"][0].endswith("/mcp/server.py"))
            self.assertEqual(cc_entry["args"][-1], "--compact")
            cc_skill = fake_home / ".claude" / "skills" / "kz-factcheck" / "SKILL.md"
            self.assertTrue(cc_skill.exists(), "Навык kz-factcheck должен копироваться для Claude Code")

            # 3. Проверяем Codex TOML (валидный TOML, без дублей после 2 запусков)
            codex_bytes = codex_cfg.read_bytes()
            self.assertFalse(codex_bytes.startswith(b"\xef\xbb\xbf"))
            codex_text = codex_bytes.decode("utf-8")
            self.assertEqual(codex_text.count("[mcp_servers.kz-osint]"), 1)
            codex_data = tomllib.loads(codex_text)
            self.assertEqual(codex_data.get("model"), "gpt-5")
            self.assertEqual(codex_data["mcp_servers"]["kz-osint"]["args"][-1], "--compact")
            self.assertTrue(codex_data["mcp_servers"]["kz-osint"]["args"][0].endswith("/mcp/server.py"))

            # 4. Проверяем Grok TOML и навык SKILL.md
            grok_data = tomllib.loads(grok_cfg.read_text(encoding="utf-8"))
            self.assertEqual(grok_data.get("model"), "grok-4")
            self.assertIn("kz-osint", grok_data["mcp_servers"])
            self.assertEqual(grok_data["mcp_servers"]["kz-osint"]["args"][-1], "--compact")
            grok_skill = fake_home / ".grok" / "skills" / "kz-factcheck" / "SKILL.md"
            self.assertTrue(grok_skill.exists(), "Навык kz-factcheck должен копироваться для Grok")

    def test_windows_config_generation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kz_osint_win_sim_") as tmp:
            fake_home = Path(tmp) / "User Profile"
            fake_appdata = fake_home / "AppData" / "Roaming"
            fake_appdata.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env["KZ_OSINT_OS"] = "Windows"
            env["USERPROFILE"] = str(fake_home)
            env["HOME"] = str(fake_home)
            env["APPDATA"] = str(fake_appdata)

            res = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "configure_clients.py"),
                    "--repo", str(ROOT),
                    "--python", r"C:\kz-osint-sources\.venv\Scripts\python.exe",
                    "--clients", "all",
                ],
                env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            claude_cfg = fake_appdata / "Claude" / "claude_desktop_config.json"
            self.assertTrue(claude_cfg.exists())
            self.assertFalse(claude_cfg.read_bytes().startswith(b"\xef\xbb\xbf"))
            data = json.loads(claude_cfg.read_text(encoding="utf-8"))
            self.assertEqual(data["mcpServers"]["kz-osint"]["command"], r"C:\kz-osint-sources\.venv\Scripts\python.exe")

            codex_cfg = fake_home / ".codex" / "config.toml"
            codex_data = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
            self.assertEqual(
                codex_data["mcp_servers"]["kz-osint"]["command"],
                r"C:\kz-osint-sources\.venv\Scripts\python.exe",
            )

            cc_cfg = fake_home / ".claude.json"
            self.assertTrue(cc_cfg.exists())
            self.assertFalse(cc_cfg.read_bytes().startswith(b"\xef\xbb\xbf"))
            cc_data = json.loads(cc_cfg.read_text(encoding="utf-8"))
            self.assertEqual(cc_data["mcpServers"]["kz-osint"]["type"], "stdio")
            self.assertEqual(
                cc_data["mcpServers"]["kz-osint"]["command"],
                r"C:\kz-osint-sources\.venv\Scripts\python.exe",
            )
            self.assertEqual(cc_data["mcpServers"]["kz-osint"]["args"][-1], "--compact")
            self.assertTrue((fake_home / ".claude" / "skills" / "kz-factcheck" / "SKILL.md").exists())
            self.assertTrue((fake_home / ".gemini" / "config" / "skills" / "kz-factcheck" / "SKILL.md").exists())

            # Автопоиск на чистом HOME не должен ложно находить claude_code (cfg.parent == home)
            empty_home = Path(tmp) / "CleanHome"
            empty_home.mkdir(parents=True, exist_ok=True)
            sys.path.insert(0, str(ROOT / "scripts"))
            try:
                import configure_clients
                self.assertEqual(configure_clients.detect_installed_clients(empty_home, "Linux"), [])
                (empty_home / ".claude.json").write_text("{}", encoding="utf-8")
                self.assertEqual(configure_clients.detect_installed_clients(empty_home, "Linux"), ["claude_code"])
                (empty_home / ".claude.json").unlink()
                (empty_home / ".claude").mkdir()
                self.assertEqual(configure_clients.detect_installed_clients(empty_home, "Linux"), ["claude_code"])
            finally:
                if str(ROOT / "scripts") in sys.path:
                    sys.path.remove(str(ROOT / "scripts"))

            # Проверяем --dry-run (не создает конфиги и скиллы)
            dry_home = Path(tmp) / "DryHome"
            dry_home.mkdir(parents=True, exist_ok=True)
            dry_env = env.copy()
            dry_env["USERPROFILE"] = str(dry_home)
            dry_env["HOME"] = str(dry_home)
            res_dry = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "configure_clients.py"),
                    "--repo", str(ROOT),
                    "--python", r"C:\kz-osint-sources\.venv\Scripts\python.exe",
                    "--clients", "claude_code,antigravity",
                    "--dry-run",
                ],
                env=dry_env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(res_dry.returncode, 0, res_dry.stderr)
            self.assertFalse((dry_home / ".claude.json").exists())
            self.assertFalse((dry_home / ".claude" / "skills" / "kz-factcheck" / "SKILL.md").exists())
            self.assertFalse((dry_home / ".gemini" / "config" / "skills" / "kz-factcheck" / "SKILL.md").exists())

            # Проверяем дедупликацию при наличии плагина маркетплейса ChatGPT Desktop
            codex_cfg.write_text(
                '[plugins."kz-osint@kz-osint-sources"]\nenabled = true\n',
                encoding="utf-8",
            )
            plugin_mcp = fake_home / ".codex" / "plugins" / "cache" / "kz-osint-sources" / "kz-osint" / "1.0.2" / "mcp.json"
            plugin_mcp.parent.mkdir(parents=True, exist_ok=True)
            plugin_mcp.write_text(
                json.dumps({
                    "mcpServers": {
                        "kz-osint": {
                            "type": "stdio",
                            "command": r"C:\old\path\python.exe",
                            "args": ["${PLUGIN_ROOT}/mcp/server.py", "--compact"],
                        }
                    }
                }),
                encoding="utf-8",
            )
            res2 = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "configure_clients.py"),
                    "--repo", str(ROOT),
                    "--python", r"C:\kz-osint-sources\.venv\Scripts\python.exe",
                    "--clients", "codex",
                ],
                env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            restored = json.loads(plugin_mcp.read_text(encoding="utf-8"))
            self.assertEqual(restored["mcpServers"]["kz-osint"]["command"], "python3")
            codex_after = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
            self.assertEqual(
                codex_after["mcp_servers"]["kz-osint"]["command"],
                r"C:\kz-osint-sources\.venv\Scripts\python.exe",
            )
            self.assertFalse(codex_after["plugins"]["kz-osint@kz-osint-sources"]["enabled"])

    def test_manifests_valid_utf8_no_bom(self) -> None:
        manifests = [
            ROOT / "plugin.json",
            ROOT / "mcp.json",
            ROOT / ".mcp.json",
            ROOT / ".agents" / "plugins" / "marketplace.json",
            ROOT / ".codex-plugin" / "plugin.json",
            ROOT / ".claude-plugin" / "marketplace.json",
            ROOT / ".claude-plugin" / "plugin.json",
        ]
        for path in manifests:
            self.assertTrue(path.exists(), f"Отсутствует манифест {path}")
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"BOM в {path}")
            parsed = json.loads(raw.decode("utf-8"))
            self.assertIsInstance(parsed, dict)

    def test_mcp_stdio_handshake_and_tools(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "mcp" / "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init_req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "macos-sim-test", "version": "1.0"},
                },
            }
            notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}

            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(init_req) + "\n")
            proc.stdin.flush()
            line1 = proc.stdout.readline()
            resp1 = json.loads(line1)
            self.assertEqual(resp1.get("id"), 1)
            self.assertIn("result", resp1)

            proc.stdin.write(json.dumps(notif) + "\n")
            proc.stdin.write(json.dumps(list_req) + "\n")
            proc.stdin.flush()
            line2 = proc.stdout.readline()
            resp2 = json.loads(line2)
            self.assertEqual(resp2.get("id"), 2)
            tools = resp2["result"]["tools"]
            self.assertGreaterEqual(len(tools), 100)
            names = {t["name"] for t in tools}
            for expected in ("zan_find_npa", "zan_get_npa_full_text", "kase_find_issuer", "nbk_current_base_rate", "egkn_get_parcel"):
                self.assertIn(expected, names)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

    def test_mcp_stdio_compact_mode_under_32_tools(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "mcp" / "server.py"), "--compact"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "codex-compact-test", "version": "1.0"}},
            }) + "\n")
            proc.stdin.flush()
            resp1 = json.loads(proc.stdout.readline())
            self.assertEqual(resp1.get("id"), 1)

            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
            proc.stdin.flush()
            resp2 = json.loads(proc.stdout.readline())
            tools = resp2["result"]["tools"]
            self.assertLessEqual(len(tools), 32, f"Compact mode must fit <= 32 tools for Codex, got {len(tools)}")
            self.assertLessEqual(len(tools), 28, f"Слишком много compact-инструментов (лимит <= 28 с учетом node_repl): {len(tools)}")
            names = {t["name"] for t in tools}
            for expected in ("zan", "adilet", "kase", "zakup", "nbk", "egkn", "ai_taldau",
                             "eqazyna", "aifc_aix", "govkz", "enbek", "stat", "nic", "developers"):
                self.assertIn(expected, names)

            # Проверяем живой офлайн-вызов через компактный диспетчер
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "zan", "arguments": {"action": "find_npa", "params": {"query": "прикреплен", "limit": 3}}},
            }) + "\n")
            proc.stdin.flush()
            resp3 = json.loads(proc.stdout.readline())
            self.assertEqual(resp3.get("id"), 3)
            self.assertFalse(resp3["result"].get("isError"), f"Unexpected error: {resp3}")
            body = json.dumps(resp3["result"], ensure_ascii=False)
            self.assertIn("148575", body)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

    def test_mcp_stdio_minimal_mode_2_tools(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "mcp" / "server.py"), "--minimal"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "minimal-test", "version": "1.0"}},
            }) + "\n")
            proc.stdin.flush()
            self.assertEqual(json.loads(proc.stdout.readline()).get("id"), 1)

            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
            proc.stdin.flush()
            resp2 = json.loads(proc.stdout.readline())
            tools = resp2["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], ["kz_catalog", "kz_call"])
            schema_chars = len(json.dumps(tools, ensure_ascii=False))
            self.assertLess(schema_chars, 2500, f"Minimal schema too large: {schema_chars} chars")

            # Проверяем kz_catalog(source="zan")
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "kz_catalog", "arguments": {"source": "zan"}},
            }) + "\n")
            proc.stdin.flush()
            resp3 = json.loads(proc.stdout.readline())
            self.assertFalse(resp3["result"].get("isError"))
            self.assertIn("zan_find_npa", json.dumps(resp3["result"], ensure_ascii=False))

            # Проверяем живой офлайн-вызов через kz_call (включая бытовой запрос)
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {
                    "name": "kz_call",
                    "arguments": {
                        "tool": "zan_find_npa",
                        "params": {"query": "прикрепление к поликлинике", "limit": 3},
                    },
                },
            }) + "\n")
            proc.stdin.flush()
            resp4 = json.loads(proc.stdout.readline())
            self.assertFalse(resp4["result"].get("isError"))
            self.assertIn("148575", json.dumps(resp4["result"], ensure_ascii=False))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
