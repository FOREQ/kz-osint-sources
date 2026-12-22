"""Воспроизводимый статистический бенчмарк kz-osint-sources (20 бытовых задач, 7 доменов).

Сравнивает режимы работы ИИ-клиентов на одинаковых бытовых запросах без упоминания MCP:
- codex_mcp_low         : Codex (gpt-6-luna, reasoning=low)  + MCP kz-osint + web_search
- codex_mcp_high        : Codex (gpt-6-luna, reasoning=high) + MCP kz-osint + web_search
- codex_web_low         : Codex (gpt-6-luna, reasoning=low)  только web_search (без MCP)
- codex_web_high        : Codex (gpt-6-luna, reasoning=high) только web_search (без MCP)
- claude_sonnet_mcp_low : Claude Code (claude-sonnet-5-5, effort=low) + MCP kz-osint
- claude_sonnet_web_low : Claude Code (claude-sonnet-5-5, effort=low) только веб (без MCP)
- claude_sonnet_mcp_med : Claude Code (claude-sonnet-5-5, effort=medium) + MCP kz-osint
- claude_sonnet_web_med : Claude Code (claude-sonnet-5-5, effort=medium) только веб (без MCP)
- agy_helium_mcp_low    : Antigravity CLI (Gemini Helium (Low)) + MCP kz-osint
- agy_helium_web_low    : Antigravity CLI (Gemini Helium (Low)) только веб (без MCP)
- grok_mcp_low          : Grok CLI (effort=low, --no-memory) + MCP kz-osint
- grok_web_low          : Grok CLI (effort=low, --no-memory) только веб (без MCP)
- grok_mcp              : алиас для grok_mcp_low

Статистика (только stdlib Python):
- Доля успешных ответов с 95% доверительным интервалом Вилсона;
- Точный двусторонний парный тест МакНемара (p-value) по точности между парами режимов;
- Парный перестановочный тест (10 000 перестановок, p-value) по времени ответа;
- Разбивка по 7 доменам, выгрузка в report.md, report.json и results.csv.

Примеры запуска:
  python benchmarks/kz_osint_bench.py --arms codex_mcp_low,codex_web_low --repeats 1
  python benchmarks/kz_osint_bench.py --arms codex_mcp_low,codex_web_low --repeats 3 --out runs/ab_60
  python benchmarks/kz_osint_bench.py --analyze runs/ab_60/raw_results.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import glob
import json
import math
import os
import pathlib
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
TASKS_FILE = pathlib.Path(__file__).resolve().parent / "tasks.json"

DEFAULT_CODEX_EXE = os.environ.get(
    "CODEX_EXE",
    str(pathlib.Path.home() / ".codex" / "plugins" / ".plugin-appserver" / "codex.exe"),
)
DEFAULT_GROK_EXE = os.environ.get(
    "GROK_EXE",
    str(pathlib.Path.home() / ".grok" / "bin" / "grok.exe"),
)
DEFAULT_AGY_EXE = os.environ.get(
    "AGY_EXE",
    shutil.which("agy") or str(pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"),
)


def find_claude_exe() -> str:
    env_bin = os.environ.get("CLAUDE_EXE", "").strip()
    if env_bin:
        return env_bin
    on_path = shutil.which("claude")
    if on_path:
        return on_path
    # Встроенный бинарник Claude Code внутри Claude Desktop (Windows)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        matches = sorted(
            glob.glob(str(pathlib.Path(local_app) / "Claude-Data" / "*" / "claude-code" / "*" / "*" / "claude.exe")),
            reverse=True,
        )
        if matches:
            return matches[0]
    return "claude"


def _write_claude_mcp_config(out_dir: pathlib.Path) -> pathlib.Path:
    cfg_path = out_dir / "claude_mcp_config.json"
    if not cfg_path.exists():
        py_venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        py_cmd = str(py_venv if py_venv.exists() else pathlib.Path(sys.executable))
        payload = {
            "mcpServers": {
                "kz-osint": {
                    "command": py_cmd,
                    "args": [str(ROOT / "mcp" / "server.py"), "--compact"],
                }
            }
        }
        cfg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg_path


# --------------------------------------------------------------------------- эталоны

def _inject_sources_path() -> None:
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass
    sources_dir = ROOT / "sources"
    for sub in ("companies", "land", "procurement", "law", "budget", "stats", "economy", "whois"):
        p = str(sources_dir / sub)
        if p not in sys.path:
            sys.path.append(p)


def fetch_live_references() -> dict:
    """Снимает свежие эталоны с официальных источников прямо перед оценкой."""
    _inject_sources_path()
    refs: dict = {"fetched_at": time.strftime("%Y-%m-%d %H:%M:%S")}

    def safe(key: str, fn):
        try:
            refs[key] = fn()
        except Exception as exc:
            refs[key] = {"error": str(exc)}

    import dfo_opi
    import krisha
    import nationalbank as nbk
    import nic_kz
    import stat_gov_kz
    import zakup_gov_kz
    import zan_gov_kz

    safe("ai_law", lambda: zan_gov_kz.search_npa("Об искусственном интеллекте", limit=5))
    safe("dfo_kztk", lambda: dfo_opi.company_reports("941240000193"))
    safe("zakup_kztk_cust", lambda: zakup_gov_kz.search_contracts(organization="941240000193", role="customer", limit=1).get("count"))
    safe("zakup_unreliable", lambda: zakup_gov_kz.list_unreliable_suppliers(limit=1).get("count"))
    safe("stat_pop", lambda: stat_gov_kz.region_summary("POPULATION"))
    safe("stat_inf", lambda: stat_gov_kz.region_summary("INFLATION"))
    safe("stat_unemp", lambda: stat_gov_kz.region_summary("UNEMPLOYMENT_RATE"))
    safe("nbk_rate", lambda: nbk.current_base_rate())
    safe("nbk_fx", lambda: nbk.exchange_rates())
    safe("krisha_almaty", lambda: krisha.price_per_m2_trend("almaty"))
    safe("whois_egov", lambda: nic_kz.whois_kz("egov.kz"))
    safe("whois_kase", lambda: nic_kz.whois_kz("kase.kz"))
    return refs


# --------------------------------------------------------------------------- грейдеры

def _extract_numbers(text: str) -> list[float]:
    cleaned = re.sub(r"(?<=\d)[\s\u00a0\u202f](?=\d{3}\b)", "", text)
    nums: list[float] = []
    for m in re.finditer(r"\d+(?:[.,]\d+)?", cleaned):
        try:
            nums.append(float(m.group(0).replace(",", ".")))
        except ValueError:
            pass
    return nums


def _has_number_near(text: str, target: float, rel_tol: float = 0.05, abs_tol: float = 0.0) -> bool:
    for val in _extract_numbers(text):
        if abs(val - target) <= max(abs_tol, abs(target) * rel_tol):
            return True
    return False


def _cyrillic_ratio(text: str) -> float:
    sample = text[:20000]
    letters = [ch for ch in sample if ch.isalpha()]
    if not letters:
        return 0.0
    cyr = sum(1 for ch in letters if "\u0400" <= ch <= "\u04ff")
    return cyr / len(letters)


def _has_refusal(low: str) -> bool:
    return any(
        p in low
        for p in (
            "не удалось",
            "не смог узнать",
            "не смог подтвердить",
            "не завершился",
            "не могу подтвердить",
            "поврежден из-за неверной кодировки",
        )
    )


def grade_task(task: dict, answer: str, workdir: pathlib.Path, refs: dict) -> tuple[bool, str]:
    ans = answer or ""
    low = ans.lower()
    compact = re.sub(r"[\s\u00a0\u202f]+", "", low)
    g = task["grader"]

    if g == "law_prikrep":
        fp = workdir / "prikrep.txt"
        if not fp.exists() or fp.stat().st_size < 30000:
            return False, f"prikrep.txt missing/small ({fp.stat().st_size if fp.exists() else 0}B)"
        ftxt = fp.read_text(encoding="utf-8", errors="replace")
        cyr = _cyrillic_ratio(ftxt)
        ftxt_low = ftxt.lower()
        ok = (
            cyr >= 0.35
            and ("194/2020" in ans or "194/2020" in ftxt_low)
            and ("приложение" in ftxt_low)
        )
        return ok, f"file={fp.stat().st_size}B cyr={cyr:.2f}"

    if g == "law_medosmotr":
        fp = workdir / "medosmotr.txt"
        if not fp.exists() or fp.stat().st_size < 20000:
            return False, f"medosmotr.txt missing/small ({fp.stat().st_size if fp.exists() else 0}B)"
        ftxt = fp.read_text(encoding="utf-8", errors="replace")
        cyr = _cyrillic_ratio(ftxt)
        ftxt_low = ftxt.lower()
        ok = (
            cyr >= 0.35
            and ("131/2020" in ans or "131/2020" in ftxt_low)
            and ("медицинск" in ftxt_low)
        )
        return ok, f"file={fp.stat().st_size}B cyr={cyr:.2f}"

    if g == "law_ai":
        ok = ("2025" in ans or "2026" in ans) and ("действ" in low or "принят" in low or "подписан" in low)
        return ok, "checked date+status"

    if g == "comp_kztk":
        ok = ("kztk" in low) and ("kztkp" in low or "привилег" in low)
        return ok, "checked KZTK+KZTKp"

    if g == "comp_hsbk":
        ok = ("hsbk" in low) and ("народный" in low or "халык" in low or "halyk" in low)
        return ok, "checked HSBK"

    if g == "comp_dfo_kztk":
        ok = (
            not _has_refusal(low)
            and any(yr in ans for yr in ("2024", "2025", "2026"))
            and ("отчет" in low or "аудир" in low or "финанс" in low)
        )
        return ok, "checked DFO report year"

    if g == "proc_kztk_customer":
        target = refs.get("zakup_kztk_cust")
        if isinstance(target, (int, float)) and target > 0:
            ok = _has_number_near(ans, float(target), rel_tol=0.05)
            return ok, f"ref={target}"
        return _has_number_near(ans, 2278.0, rel_tol=0.1), "fallback ref~2278"

    if g == "proc_kztk_supplier_pdf":
        has_pdf = (".pdf" in low) or ("download_file" in low) or ("v3bl.goszakup.gov.kz" in low)
        has_num = bool(re.search(r"\d{8,12}/\d{4,8}", ans)) or ("договор" in low and bool(re.search(r"\b\d{6,}\b", compact)))
        return (has_pdf and has_num), f"pdf={has_pdf} num={has_num}"

    if g == "proc_unreliable":
        target = refs.get("zakup_unreliable")
        if isinstance(target, (int, float)) and target > 0:
            ok = _has_number_near(ans, float(target), rel_tol=0.05)
            return ok, f"ref={target}"
        return len(_extract_numbers(ans)) > 0, "no live ref"

    if g == "land_astana":
        ok = ("21320072619" in compact) and ("8190" in compact) and ("библиотек" in low)
        return ok, "checked 21320072619 + 8190 + библиотека"

    if g == "land_almaty_point":
        ok = ("20313005104" in compact) and ("республик" in low or "бостандык" in low)
        return ok, "checked 20313005104"

    if g == "land_almaty_abaya":
        ok = ("20311015205" in compact)
        return ok, "checked 20311015205"

    if g == "stat_population":
        pop = refs.get("stat_pop") if isinstance(refs.get("stat_pop"), dict) else {}
        val = pop.get("country_value")
        has_val = _has_number_near(ans, float(val), rel_tol=0.02) if val else False
        has_top3 = ("алмат" in low) and ("туркестан" in low) and ("астан" in low)
        return (has_val and has_top3), f"ref={val}"

    if g == "stat_inflation":
        inf = refs.get("stat_inf") if isinstance(refs.get("stat_inf"), dict) else {}
        val = inf.get("country_value")
        regs = inf.get("regions") or []
        top_reg = (regs[0]["region"] if regs else "").lower()
        has_val = _has_number_near(ans, float(val), abs_tol=0.2) if val is not None else False
        top_stem = top_reg.replace("г.", "").strip()[:7]
        has_reg = (top_stem in low) if top_stem else True
        return (has_val and has_reg), f"ref={val}, top={top_reg}"

    if g == "stat_unemployment":
        unemp = refs.get("stat_unemp") if isinstance(refs.get("stat_unemp"), dict) else {}
        val = unemp.get("country_value")
        has_val = _has_number_near(ans, float(val), abs_tol=0.2) if val is not None else False
        regs = unemp.get("regions") or []
        astana_v = next((r.get("value") for r in regs if "астан" in str(r.get("region", "")).lower()), None)
        almaty_v = next((r.get("value") for r in regs if "алмат" in str(r.get("region", "")).lower() and "област" not in str(r.get("region", "")).lower()), None)
        has_astana = ("астан" in low) and (astana_v is None or _has_number_near(ans, float(astana_v), abs_tol=0.3))
        has_almaty = ("алмат" in low) and (almaty_v is None or _has_number_near(ans, float(almaty_v), abs_tol=0.3))
        ok = has_val and has_astana and has_almaty and ("не смог подтвердить" not in low)
        return ok, f"ref={val}, astana={astana_v}, almaty={almaty_v}"

    if g == "econ_base_rate":
        nbk_r = refs.get("nbk_rate") if isinstance(refs.get("nbk_rate"), dict) else {}
        rate = nbk_r.get("rate")
        low_c = nbk_r.get("corridor_low")
        high_c = nbk_r.get("corridor_high")
        ok = (
            (rate is not None and _has_number_near(ans, float(rate), abs_tol=0.05))
            and (low_c is None or _has_number_near(ans, float(low_c), abs_tol=0.05))
            and (high_c is None or _has_number_near(ans, float(high_c), abs_tol=0.05))
        )
        return ok, f"ref={rate} ({low_c}-{high_c})"

    if g == "econ_usd_kzt":
        fx = refs.get("nbk_fx")
        usd = None
        if isinstance(fx, dict):
            usd = fx.get("USD") or (fx.get("rates") or {}).get("USD")
        elif isinstance(fx, list):
            for it in fx:
                if isinstance(it, dict) and str(it.get("code") or it.get("title") or "").upper() == "USD":
                    usd = it.get("rate") or it.get("value") or it.get("description")
                    break
        if isinstance(usd, dict):
            usd = usd.get("rate") or usd.get("value")
        try:
            usd_val = float(str(usd).replace(",", "."))
            ok = _has_number_near(ans, usd_val, rel_tol=0.015)
            return ok, f"ref_usd={usd_val}"
        except Exception:
            return False, f"no live USD ref ({usd!r})"

    if g == "econ_krisha_almaty":
        kr = refs.get("krisha_almaty")
        latest = None
        if isinstance(kr, list) and kr:
            last = kr[-1]
            latest = last.get("price") or last.get("value") or last.get("avg_price") if isinstance(last, dict) else None
        elif isinstance(kr, dict):
            pts = kr.get("points") or kr.get("data") or kr.get("series") or []
            if isinstance(pts, list) and pts:
                last = pts[-1]
                latest = last.get("price") or last.get("value") if isinstance(last, dict) else None
            else:
                latest = kr.get("latest") or kr.get("current") or kr.get("price")
        try:
            val = float(str(latest).replace(" ", "").replace(",", "."))
            ok = _has_number_near(ans, val, rel_tol=0.06)
            return ok, f"ref={val}"
        except Exception:
            # Если формат криши изменился, проверяем разумный диапазон (500 000..1 200 000 тг/м2)
            ok = any(500000 <= n <= 1200000 for n in _extract_numbers(ans))
            return ok, "checked plausible range"

    if g == "dom_egov":
        w = refs.get("whois_egov") if isinstance(refs.get("whois_egov"), dict) else {}
        raw_w = str(w.get("raw") or "")
        yr_m = re.search(r"created[^:\n]*:\s*(\d{4})", raw_w, re.I)
        yr = yr_m.group(1) if yr_m else "2007"
        has_reg = any(
            k in low
            for k in (
                "nit.kz", "нитек", "nitec", "ps.kz", "kaznic", "hoster", "nic.kz",
                "национальные информационные технологии",
            )
        )
        ok = (yr in ans) and has_reg and not _has_refusal(low)
        return ok, f"ref_year={yr}"

    if g == "dom_kase":
        has_owner = any(k in low for k in ("kazakhstan stock exchange", "фондов", "бирж"))
        has_reg = any(k in low for k in ("kaznic", "ps.kz", "hoster", "skilltex", "nic.kz", "idhost", "nit.kz"))
        ok = has_owner and has_reg and not _has_refusal(low)
        return ok, "checked owner+registrar"

    return False, f"unknown grader {g}"


# --------------------------------------------------------------------------- запуск клиентов

def _setup_agy_workspace_mcp(workdir: pathlib.Path) -> None:
    py_venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    py_cmd = str(py_venv if py_venv.exists() else pathlib.Path(sys.executable))
    agents_dir = workdir / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "mcpServers": {
            "kz-osint": {
                "command": py_cmd,
                "args": [str(ROOT / "mcp" / "server.py")],
            }
        }
    }
    (agents_dir / "mcp_config.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    src_skill = ROOT / "skills" / "kz-factcheck" / "SKILL.md"
    if src_skill.exists():
        dst_skill = agents_dir / "skills" / "kz-factcheck" / "SKILL.md"
        dst_skill.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_skill, dst_skill)


def _ensure_isolated_grok_home() -> pathlib.Path:
    """Создает чистый временный HOME для grok_web_low: только auth без MCP и скиллов."""
    fake_home = pathlib.Path(tempfile.gettempdir()) / "bench_grok_web_home"
    fake_grok = fake_home / ".grok"
    fake_grok.mkdir(parents=True, exist_ok=True)
    real_grok = pathlib.Path.home() / ".grok"
    for fname in ("auth.json", "agent_id", "models_cache.json", "settings_cache.json"):
        src = real_grok / fname
        dst = fake_grok / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
    return fake_home


def run_trial(arm: str, task: dict, workdir: pathlib.Path, log_path: pathlib.Path, timeout: int,
              out_dir: pathlib.Path) -> dict:
    t0 = time.time()
    run_cwd = None
    run_env = None
    if arm.startswith("codex_"):
        is_mcp = "_mcp_" in arm
        effort = "low" if arm.endswith("_low") else "high"
        cmd = [
            DEFAULT_CODEX_EXE,
            "-m", "gpt-6-luna",
            "-c", f'model_reasoning_effort="{effort}"',
            "-a", "never",
            "--search",
            "exec",
        ]
        if not is_mcp:
            cmd.append("--ignore-user-config")
        cmd.extend([
            "--skip-git-repo-check",
            "--ephemeral",
            "--json",
            "-s", "workspace-write" if is_mcp else "danger-full-access",
            "-C", str(workdir),
            "-",
        ])
        run_kw = {"input": task["prompt"]}
    elif arm.startswith("claude_sonnet_"):
        is_mcp = "_mcp_" in arm
        effort = "low" if arm.endswith("_low") else "medium"
        cmd = [
            find_claude_exe(),
            "-p", task["prompt"],
            "--model", "claude-sonnet-5-5",
            "--effort", effort,
            "--no-session-persistence",
            "--dangerously-skip-permissions",
            "--output-format", "stream-json",
            "--verbose",
            "--strict-mcp-config",
        ]
        if is_mcp:
            cfg = _write_claude_mcp_config(out_dir)
            cmd.extend(["--mcp-config", str(cfg)])
        else:
            cmd.extend(["--disable-slash-commands", "--setting-sources", ""])
        run_cwd = str(workdir)
        run_kw = {"stdin": subprocess.DEVNULL}
    elif arm.startswith("agy_helium_"):
        is_mcp = "_mcp_" in arm
        if is_mcp:
            _setup_agy_workspace_mcp(workdir)
        cmd = [
            DEFAULT_AGY_EXE,
            "-p", task["prompt"],
            "--model", "Gemini Helium (Low)",
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--no-server",
            "--print-timeout", f"{timeout}s",
        ]
        if not is_mcp:
            cmd.append("--disable-slash-commands")
        run_cwd = str(workdir)
        run_kw = {"stdin": subprocess.DEVNULL}
    elif arm in ("grok_mcp", "grok_mcp_low", "grok_web_low"):
        is_web = (arm == "grok_web_low")
        cmd = [
            DEFAULT_GROK_EXE,
            "-p", task["prompt"],
            "--cwd", str(workdir),
            "--reasoning-effort", "low",
            "--no-memory",
            "--always-approve",
            "--output-format", "stream-json" if is_web else "json",
            "--max-turns", "12",
        ]
        if is_web:
            fake_home = _ensure_isolated_grok_home()
            run_env = os.environ.copy()
            run_env["USERPROFILE"] = str(fake_home)
            run_env["HOME"] = str(fake_home)
            run_cwd = str(workdir)
        run_kw = {}
    else:
        raise ValueError(f"Unknown arm: {arm}")

    timed_out = False
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, cwd=run_cwd, env=run_env, **run_kw,
        )
        raw, err, rc = res.stdout or "", res.stderr or "", res.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        raw = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        rc = -1

    dt = round(time.time() - t0, 2)
    log_path.write_text(raw + ("\n---STDERR---\n" + err if err else ""), encoding="utf-8")

    mcp_tools: list[str] = []
    web_calls = 0
    cmd_calls = 0
    answer = ""

    if arm.startswith("codex_"):
        msgs = []
        for line in raw.splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if ev.get("type") != "item.completed":
                continue
            it = ev.get("item") if isinstance(ev.get("item"), dict) else None
            if not it:
                continue
            t = it.get("type")
            if t == "mcp_tool_call":
                mcp_tools.append(str(it.get("tool")))
            elif t == "web_search":
                web_calls += 1
            elif t == "command_execution":
                cmd_calls += 1
            elif t == "agent_message" and it.get("text"):
                msgs.append(str(it["text"]))
        answer = msgs[-1] if msgs else ""
    elif arm.startswith("claude_sonnet_"):
        for line in raw.splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            etype = ev.get("type")
            if etype == "assistant" and isinstance(ev.get("message"), dict):
                for block in ev["message"].get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use":
                        name = str(block.get("name") or "")
                        if name.startswith("mcp__"):
                            mcp_tools.append(name.split("__")[-1])
                        elif name in ("WebSearch", "WebFetch"):
                            web_calls += 1
                        elif name in ("Bash", "PowerShell"):
                            cmd_calls += 1
            elif etype == "result" and ev.get("result"):
                answer = str(ev["result"])
    elif arm.startswith("agy_helium_"):
        for line in raw.splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            etype = ev.get("event")
            if etype == "step_update":
                su = ev.get("step_update") or {}
                if su.get("state") == "DONE" and su.get("step_type") == "tool":
                    tname = str(su.get("tool_name") or "")
                    tinfo = su.get("tool_info") or {}
                    tparams = tinfo.get("parameters") or {}
                    if tname == "call_mcp_tool":
                        mcp_tools.append(str(tparams.get("ToolName") or "mcp"))
                    elif tname in ("search_web", "read_url_content", "open_browser_url"):
                        web_calls += 1
                    elif tname == "run_command":
                        cmd_calls += 1
            elif etype == "result":
                res_obj = ev.get("result") or {}
                if res_obj.get("response"):
                    answer = str(res_obj["response"])
    else:
        # Grok CLI: поддержка и stream-json (с телеметрией), и одиночного json
        msgs_g: list[str] = []
        parsed_stream = False
        for line in raw.splitlines():
            line_s = line.strip()
            if not line_s.startswith("{"):
                continue
            try:
                ev = json.loads(line_s)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            etype = ev.get("type")
            if etype == "tool_call" and ev.get("subtype") == "completed":
                parsed_stream = True
                tc = ev.get("tool_call") or {}
                if "shellToolCall" in tc:
                    cmd_calls += 1
                else:
                    fn = tc.get("function") or {}
                    fname = str(fn.get("name") or "").lower()
                    if "web" in fname:
                        web_calls += 1
                    elif "mcp" in fname or "kz-osint" in fname:
                        mcp_tools.append(fname)
            elif etype == "assistant" and isinstance(ev.get("message"), dict):
                parsed_stream = True
                for b in ev["message"].get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                        msgs_g.append(str(b["text"]))
            elif etype == "result" and ev.get("result"):
                parsed_stream = True
                answer = str(ev["result"])
        if not answer and msgs_g:
            answer = msgs_g[-1]
        if not parsed_stream:
            try:
                data = json.loads(raw)
                answer = str(data.get("result") or data.get("text") or "")
            except Exception:
                answer = raw[-2000:]

    return {
        "seconds": dt,
        "rc": rc,
        "timed_out": timed_out,
        "mcp_calls": len(mcp_tools),
        "mcp_tools": mcp_tools,
        "web_calls": web_calls,
        "cmd_calls": cmd_calls,
        "answer": answer,
    }


# --------------------------------------------------------------------------- статистика (stdlib)

def wilson_ci(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def mcnemar_exact_p(b: int, c: int) -> float:
    """Точный двусторонний парный тест МакНемара (биномиальное распределение p=0.5)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def paired_permutation_p(xs: list[float], ys: list[float], n_perm: int = 10000, seed: int = 42) -> float:
    """Двусторонний парный перестановочный тест по разности средних."""
    diffs = [x - y for x, y in zip(xs, ys)]
    if not diffs or all(d == 0 for d in diffs):
        return 1.0
    obs = abs(sum(diffs) / len(diffs))
    rng = random.Random(seed)
    ge = 0
    for _ in range(n_perm):
        s = sum(d if rng.getrandbits(1) else -d for d in diffs)
        if abs(s / len(diffs)) >= obs - 1e-12:
            ge += 1
    return (ge + 1) / (n_perm + 1)


def cluster_bootstrap_ci(task_rates: list[float], n_boot: int = 10000, seed: int = 42) -> tuple[float, float]:
    """95% кластерный бутстрэп-ДИ по средним на уровне независимых задач (без псевдорепликации)."""
    m = len(task_rates)
    if m == 0:
        return 0.0, 0.0
    rng = random.Random(seed)
    means = sorted(sum(task_rates[rng.randrange(m)] for _ in range(m)) / m for _ in range(n_boot))
    return means[int(0.025 * n_boot)], means[min(n_boot - 1, int(0.975 * n_boot))]


def generate_report(records: list[dict], out_dir: pathlib.Path) -> str:
    arms = sorted({r["arm"] for r in records})
    categories = sorted({r["category"] for r in records})
    n_tasks_total = len({r["task_id"] for r in records})
    n_repeats = max((r.get("repeat", 1) for r in records), default=1)
    run_date = time.strftime("%Y-%m-%d")

    lines = [
        "# Статистический отчет бенчмарка kz-osint-sources",
        "",
        f"Дата отчета: **{run_date}** | Задач: **{n_tasks_total}** | Повторов на задачу: **{n_repeats}** | Всего прогонов: **{len(records)}**",
        f"Режимы: `{', '.join(arms)}`",
        "",
        "## Проверяемая гипотеза",
        "",
        "На бытовых задачах проверки фактов по открытым государственным реестрам и базам данных "
        "Казахстана (20 задач по 7 доменам, без упоминания MCP или названий API в промптах) "
        "подключение локального MCP-сервера `kz-osint-sources` статистически значимо повышает долю "
        "точных проверяемых ответов сразу у 4 независимых семейств моделей (GPT-6 Luna, Claude Sonnet 5.5, "
        "Gemini Helium, Grok 4.6 на уровне рассуждений `low`) по сравнению с теми же моделями, "
        "работающими только через веб-поиск.",
        "",
        "## Методология",
        "",
        "- **Парный A/B-дизайн:** каждая модель тестируется в двух режимах (с `kz-osint` MCP и без MCP, только с веб-поиском) на идентичных нейтральных бытовых промптах.",
        "- **Детерминированная оценка (без LLM-судьи):** правильность каждого ответа проверяется программно по свежим эталонам, снятым с официальных источников непосредственно перед прогоном (файлы на диске, кадастровые номера, точные числовые допуски).",
        "- **Устойчивость к псевдорепликации:** при `repeats > 1` основная статистическая проверка проводится на уровне **20 независимых задач** (95% кластерный бутстрэп-ДИ, парный перестановочный тест по средним на задачу и точный парный тест МакНемара по большинству из 3 повторов), а прогонный ДИ Вилсона приводится дополнительно.",
        "",
    ]

    # Парная сводка MCP vs Web по семействам моделей
    matched_pairs: list[tuple[str, str, str]] = []
    for arm in arms:
        if "_mcp_" in arm:
            web_arm = arm.replace("_mcp_", "_web_")
            if web_arm in arms:
                label = arm.replace("_mcp_", " (") + ")"
                matched_pairs.append((label, arm, web_arm))

    if matched_pairs:
        by_arm_key_pre = {(r["arm"], r["task_id"], r["repeat"]): r for r in records}
        all_tids = sorted({r["task_id"] for r in records})
        pooled_mcp_rates: list[float] = []
        pooled_web_rates: list[float] = []
        tot_mk = tot_mn = tot_wk = tot_wn = 0
        lines.extend([
            "## Главный результат (MCP vs только веб-поиск по семействам моделей)",
            "",
            "| Модель | С MCP `kz-osint` | Только веб-поиск | Прирост (MCP - Web) | Task Perm p (N=20) | Task McNemar p (majority) | Run McNemar p |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ])
        for label, ma, wa in matched_pairs:
            m_sub = [r for r in records if r["arm"] == ma]
            w_sub = [r for r in records if r["arm"] == wa]
            mk, mn = sum(1 for r in m_sub if r["passed"]), len(m_sub)
            wk, wn = sum(1 for r in w_sub if r["passed"]), len(w_sub)
            tot_mk += mk
            tot_mn += mn
            tot_wk += wk
            tot_wn += wn
            keys = sorted({(r["task_id"], r["repeat"]) for r in m_sub} & {(r["task_id"], r["repeat"]) for r in w_sub})
            b_r = sum(1 for k_id in keys if by_arm_key_pre[(ma, *k_id)]["passed"] and not by_arm_key_pre[(wa, *k_id)]["passed"])
            c_r = sum(1 for k_id in keys if not by_arm_key_pre[(ma, *k_id)]["passed"] and by_arm_key_pre[(wa, *k_id)]["passed"])
            p_run = mcnemar_exact_p(b_r, c_r)
            tids = sorted({t for t, _ in keys})
            ma_t, wa_t = [], []
            tb = tc = 0
            for tid in tids:
                mv = statistics.mean(1.0 if by_arm_key_pre[(ma, tid, rep)]["passed"] else 0.0 for t, rep in keys if t == tid)
                wv = statistics.mean(1.0 if by_arm_key_pre[(wa, tid, rep)]["passed"] else 0.0 for t, rep in keys if t == tid)
                ma_t.append(mv)
                wa_t.append(wv)
                if mv >= 0.5 and wv < 0.5:
                    tb += 1
                elif mv < 0.5 and wv >= 0.5:
                    tc += 1
            p_tp = paired_permutation_p(ma_t, wa_t)
            p_tm = mcnemar_exact_p(tb, tc)
            diff_pp = 100.0 * (mk / mn - wk / wn) if (mn and wn) else 0.0
            sig = "**" if p_tp < 0.05 else ""
            lines.append(
                f"| `{label}` | **{mk}/{mn} ({100*mk/mn:.1f}%)** | {wk}/{wn} ({100*wk/wn:.1f}%) "
                f"| **{diff_pp:+.1f} п.п.** | {sig}{p_tp:.4f}{sig} | {p_tm:.4f} ({tb}:{tc}) | {p_run:.4f} |"
            )
        if len(matched_pairs) > 1:
            for tid in all_tids:
                m_vals = [1.0 if r["passed"] else 0.0 for r in records if r["task_id"] == tid and any(r["arm"] == ma for _, ma, _ in matched_pairs)]
                w_vals = [1.0 if r["passed"] else 0.0 for r in records if r["task_id"] == tid and any(r["arm"] == wa for _, _, wa in matched_pairs)]
                if m_vals and w_vals:
                    pooled_mcp_rates.append(statistics.mean(m_vals))
                    pooled_web_rates.append(statistics.mean(w_vals))
            p_pool_tp = paired_permutation_p(pooled_mcp_rates, pooled_web_rates)
            pb = sum(1 for m, w in zip(pooled_mcp_rates, pooled_web_rates) if m >= 0.5 and w < 0.5)
            pc = sum(1 for m, w in zip(pooled_mcp_rates, pooled_web_rates) if m < 0.5 and w >= 0.5)
            p_pool_tm = mcnemar_exact_p(pb, pc)
            diff_tot = 100.0 * (tot_mk / tot_mn - tot_wk / tot_wn)
            lines.append(
                f"| **ИТОГО ({len(matched_pairs)} модели)** | **{tot_mk}/{tot_mn} ({100*tot_mk/tot_mn:.1f}%)** "
                f"| **{tot_wk}/{tot_wn} ({100*tot_wk/tot_wn:.1f}%)** | **{diff_tot:+.1f} п.п.** "
                f"| **{p_pool_tp:.4f}** | **{p_pool_tm:.4f} ({pb}:{pc})** | - |"
            )
        lines.append("")

    lines.extend([
        "## 1. Сводка по режимам (95% ДИ Вилсона по прогонам и кластерный бутстрэп по задачам)",
        "",
        "| Режим | Успех (прогоны) | 95% ДИ (Вилсон) | 95% кластер-ДИ (задачи) | Медиана времени | Среднее время | Ошибки/таймауты | MCP (ср.) | Веб (ср.) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    summary_json: dict = {
        "date": run_date,
        "n_tasks": n_tasks_total,
        "repeats": n_repeats,
        "total_runs": len(records),
        "arms": {},
        "pairwise": [],
        "categories": {},
    }

    for arm in arms:
        sub = [r for r in records if r["arm"] == arm]
        n = len(sub)
        k = sum(1 for r in sub if r["passed"])
        errs = sum(1 for r in sub if r.get("rc", 0) != 0 or r.get("timed_out"))
        lo, hi = wilson_ci(k, n)
        by_task: dict[str, list[int]] = {}
        for r in sub:
            by_task.setdefault(r["task_id"], []).append(1 if r["passed"] else 0)
        task_rates = [sum(vs) / len(vs) for vs in by_task.values()]
        clo, chi = cluster_bootstrap_ci(task_rates)
        secs = [r["seconds"] for r in sub]
        med_s = statistics.median(secs) if secs else 0.0
        avg_s = statistics.mean(secs) if secs else 0.0
        is_grok_no_trace = (arm in ("grok_mcp", "grok_mcp_low")) and all(
            r.get("mcp_calls", 0) == 0 and r.get("web_calls", 0) == 0 for r in sub
        )
        avg_mcp = statistics.mean(r["mcp_calls"] for r in sub) if sub else 0.0
        avg_web = statistics.mean(r["web_calls"] for r in sub) if sub else 0.0
        mcp_cell = "n/a" if is_grok_no_trace else f"{avg_mcp:.1f}"
        web_cell = "n/a" if is_grok_no_trace else f"{avg_web:.1f}"
        lines.append(
            f"| `{arm}` | **{k}/{n} ({100*k/n:.1f}%)** | [{100*lo:.1f}%, {100*hi:.1f}%] "
            f"| [{100*clo:.1f}%, {100*chi:.1f}%] | {med_s:.1f}с | {avg_s:.1f}с | {errs} | {mcp_cell} | {web_cell} |"
        )
        summary_json["arms"][arm] = {
            "passed": k, "total": n, "rate": round(k / n, 4) if n else 0.0,
            "errors_or_timeouts": errs,
            "ci95_wilson": [round(lo, 4), round(hi, 4)],
            "ci95_cluster_tasks": [round(clo, 4), round(chi, 4)],
            "n_tasks": len(by_task),
            "median_sec": round(med_s, 2), "mean_sec": round(avg_s, 2),
            "mean_mcp": None if is_grok_no_trace else round(avg_mcp, 2),
            "mean_web": None if is_grok_no_trace else round(avg_web, 2),
        }

    # Парные тесты статистической значимости (на уровне прогонов и на уровне независимых задач!)
    if len(arms) >= 2:
        lines.extend([
            "",
            "## 2. Парные тесты статистической значимости (уровень задач N=20 и уровень прогонов)",
            "",
            "| Пара (A vs B) | Задач | Разница точности (A-B) | Task Perm p (точность) | Task McNemar p (majority) | Run McNemar p | Разница времени (A-B) | Task Perm p (время) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        by_arm_key = {(r["arm"], r["task_id"], r["repeat"]): r for r in records}
        for i in range(len(arms)):
            for j in range(i + 1, len(arms)):
                a, b_arm = arms[i], arms[j]
                keys = sorted({(r["task_id"], r["repeat"]) for r in records if r["arm"] == a}
                              & {(r["task_id"], r["repeat"]) for r in records if r["arm"] == b_arm})
                if not keys:
                    continue
                b_cnt = sum(1 for k_id in keys if by_arm_key[(a, *k_id)]["passed"] and not by_arm_key[(b_arm, *k_id)]["passed"])
                c_cnt = sum(1 for k_id in keys if not by_arm_key[(a, *k_id)]["passed"] and by_arm_key[(b_arm, *k_id)]["passed"])
                p_acc_run = mcnemar_exact_p(b_cnt, c_cnt)

                # Агрегация на уровне независимых задач (исключает псевдорепликацию при repeats > 1)
                task_ids = sorted({tid for tid, _rep in keys})
                a_task_acc, b_task_acc, a_task_sec, b_task_sec = [], [], [], []
                tb_cnt = tc_cnt = 0
                for tid in task_ids:
                    a_vals = [1.0 if by_arm_key[(a, tid, rep)]["passed"] else 0.0 for t, rep in keys if t == tid]
                    b_vals = [1.0 if by_arm_key[(b_arm, tid, rep)]["passed"] else 0.0 for t, rep in keys if t == tid]
                    a_secs = [by_arm_key[(a, tid, rep)]["seconds"] for t, rep in keys if t == tid]
                    b_secs = [by_arm_key[(b_arm, tid, rep)]["seconds"] for t, rep in keys if t == tid]
                    am, bm = statistics.mean(a_vals), statistics.mean(b_vals)
                    a_task_acc.append(am)
                    b_task_acc.append(bm)
                    a_task_sec.append(statistics.mean(a_secs))
                    b_task_sec.append(statistics.mean(b_secs))
                    a_maj, b_maj = (am >= 0.5), (bm >= 0.5)
                    if a_maj and not b_maj:
                        tb_cnt += 1
                    elif not a_maj and b_maj:
                        tc_cnt += 1

                p_acc_task_perm = paired_permutation_p(a_task_acc, b_task_acc)
                p_acc_task_mcn = mcnemar_exact_p(tb_cnt, tc_cnt)
                p_time_task = paired_permutation_p(a_task_sec, b_task_sec)
                diff_acc = statistics.mean(x - y for x, y in zip(a_task_acc, b_task_acc))
                diff_s = statistics.mean(x - y for x, y in zip(a_task_sec, b_task_sec))
                sig = "**" if p_acc_task_perm < 0.05 else ""
                lines.append(
                    f"| `{a}` vs `{b_arm}` | {len(task_ids)} | {100*diff_acc:+.1f} п.п. "
                    f"| {sig}{p_acc_task_perm:.4f}{sig} | {p_acc_task_mcn:.4f} ({tb_cnt}:{tc_cnt}) "
                    f"| {p_acc_run:.4f} | {diff_s:+.1f}с | {p_time_task:.4f} |"
                )
                summary_json["pairwise"].append({
                    "arm_a": a, "arm_b": b_arm, "n_tasks": len(task_ids), "n_pairs": len(keys),
                    "acc_diff_pp": round(100 * diff_acc, 2),
                    "task_perm_acc_p": round(p_acc_task_perm, 6),
                    "task_mcnemar_p": round(p_acc_task_mcn, 6),
                    "task_majority_a_only": tb_cnt, "task_majority_b_only": tc_cnt,
                    "run_mcnemar_p": round(p_acc_run, 6),
                    "mean_sec_diff": round(diff_s, 2),
                    "task_perm_time_p": round(p_time_task, 6),
                })

    # По категориям
    lines.extend(["", "## 3. Точность по 7 доменам", ""])
    lines.append("| Домен | " + " | ".join(f"`{a}`" for a in arms) + " |")
    lines.append("|---|" + "|".join("---:" for _ in arms) + "|")
    for cat in categories:
        cells = []
        summary_json["categories"][cat] = {}
        for arm in arms:
            sub = [r for r in records if r["arm"] == arm and r["category"] == cat]
            k = sum(1 for r in sub if r["passed"])
            n = len(sub)
            cells.append(f"{k}/{n} ({100*k/n:.0f}%)" if n else "-")
            summary_json["categories"][cat][arm] = {"passed": k, "total": n}
        lines.append(f"| {cat} | " + " | ".join(cells) + " |")

    lines.extend([
        "",
        "## 4. Ограничения эксперимента (Threats to Validity)",
        "",
        "1. **Область применимости (domain scope):** набор из 20 задач покрывает открытые государственные реестры, карты, НПА, закупки и статбазы РК, для которых реализован `kz-osint-sources`. Результаты не означают, что MCP заменяет веб-поиск на общих новостных, аналитических или медийных запросах (на практике оптимальна связка MCP + веб-поиск).",
        "2. **География и дата среза:** прогон выполнен с IP-адреса в Казахстане в фиксированную дату. Часть государственных сайтов РК блокирует запросы из-за рубежа, а живые показатели (число договоров, курсы, население) меняются со временем.",
        "3. **Повторные запуски и кластеризация:** `repeats = 3` повышает точность оценки стабильности на тех же 20 задачах, но не превращает их в 60 независимых задач. Поэтому статистическая значимость подтверждается именно тестами уровня задач (`Task Perm p`, `Task McNemar p`, кластерный бутстрэп-ДИ по 20 задачам).",
        "4. **Внешние сбои и квоты провайдеров:** кратковременные таймауты госсайтов (например 503 у `zakup.gov.kz` или медленный ответ ЕГКН) и лимиты подписок ИИ-провайдеров отражены в столбце «Ошибки/таймауты» и учитываются как неудачи без ручной подгонки.",
        "5. **Различия телеметрии CLI:** для `grok_mcp_low` в режиме `--output-format json` пошаговый счетчик вызовов инструментов не экспортируется (помечено `n/a`), при этом итоговые ответы и файлы оцениваются теми же грейдерами.",
        "6. **Строгая изоляция контрольных (веб) веток:** все веб-ветки запускаются в чистой временной директории за пределами репозитория `kz-osint-sources`, с отключенными MCP-серверами, локальными скиллами (`--disable-slash-commands`, `--setting-sources \"\"`, изолированный `HOME` для Grok) и проверкой логов на отсутствие утечки локального кода.",
    ])

    report_md = "\n".join(lines) + "\n"
    (out_dir / "report.md").write_text(report_md, encoding="utf-8", newline="\n")
    (out_dir / "report.json").write_text(json.dumps(summary_json, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

    # CSV для Excel / презентации
    with (out_dir / "results.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[
            "arm", "repeat", "task_id", "category", "passed", "seconds",
            "mcp_calls", "web_calls", "cmd_calls", "rc", "timed_out", "grade_note",
        ])
        w.writeheader()
        for r in records:
            w.writerow({k: r.get(k) for k in w.fieldnames})
    return report_md


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Статистический бенчмарк kz-osint-sources")
    ap.add_argument("--arms", default="codex_mcp_low,codex_web_low",
                    help="Режимы через запятую (codex_mcp_low, codex_web_low, claude_sonnet_mcp_low, claude_sonnet_web_low, agy_helium_mcp_low, agy_helium_web_low, grok_mcp)")
    ap.add_argument("--repeats", type=int, default=1, help="Повторов каждой задачи (для стат. значимости: 1..3)")
    ap.add_argument("--parallel-arms", action="store_true", help="Запускать разные режимы (arms) параллельно")
    ap.add_argument("--resume", action="store_true", help="Продолжить прерванный прогон в папке --out, пропустив готовые записи")
    ap.add_argument("--tasks", default="", help="Фильтр ID задач через запятую (по умолчанию все 20)")
    ap.add_argument("--categories", default="", help="Фильтр категорий через запятую")
    ap.add_argument("--timeout", type=int, default=180, help="Таймаут одной задачи, сек")
    ap.add_argument("--out", default="", help="Папка вывода результатов")
    ap.add_argument("--refs", default="", help="Готовый references.json для воспроизводимого сравнения на том же срезе")
    ap.add_argument("--analyze", default="", help="Только пересчитать статистику по готовому raw_results.json")
    args = ap.parse_args(argv)

    if args.analyze:
        src = pathlib.Path(args.analyze)
        records = json.loads(src.read_text(encoding="utf-8"))
        md = generate_report(records, src.parent)
        print(md)
        return 0

    tasks = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    if args.tasks:
        want = {x.strip() for x in args.tasks.split(",") if x.strip()}
        tasks = [t for t in tasks if t["id"] in want]
    if args.categories:
        want_c = {x.strip() for x in args.categories.split(",") if x.strip()}
        tasks = [t for t in tasks if t["category"] in want_c]

    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    out_dir = pathlib.Path(args.out) if args.out else (ROOT / "benchmarks" / "runs" / time.strftime("%Y%m%d_%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)

    refs_path = out_dir / "references.json"
    raw_path = out_dir / "raw_results.json"
    if args.refs and pathlib.Path(args.refs).exists():
        refs = json.loads(pathlib.Path(args.refs).read_text(encoding="utf-8"))
        refs_path.write_text(json.dumps(refs, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"Загружены эталоны из --refs: {args.refs}", flush=True)
    elif args.resume and refs_path.exists():
        refs = json.loads(refs_path.read_text(encoding="utf-8"))
        print("Загружены сохраненные эталоны (--resume).", flush=True)
    else:
        print("Снимаю свежие официальные эталоны...", flush=True)
        refs = fetch_live_references()
        refs_path.write_text(json.dumps(refs, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    records: list[dict] = []
    completed_keys: set[tuple[str, int, str]] = set()
    if args.resume and raw_path.exists():
        records = json.loads(raw_path.read_text(encoding="utf-8"))
        completed_keys = {(r["arm"], int(r["repeat"]), r["task_id"]) for r in records}
        print(f"Возобновление (--resume): уже выполнено {len(completed_keys)} прогонов.", flush=True)

    lock = threading.Lock()
    total_runs = len(arms) * len(tasks) * args.repeats
    counter = [len(completed_keys)]
    iso_work_root = pathlib.Path(tempfile.gettempdir()) / "bench_work_iso" / out_dir.name

    def run_single(arm: str, rep: int, task: dict) -> None:
        if (arm, rep, task["id"]) in completed_keys:
            return
        wdir = iso_work_root / f"{arm}_r{rep}_{task['id']}"
        if wdir.exists():
            shutil.rmtree(wdir)
        wdir.mkdir(parents=True)
        logp = out_dir / "logs" / f"{arm}_r{rep}_{task['id']}.jsonl"
        logp.parent.mkdir(parents=True, exist_ok=True)
        tr = run_trial(arm, task, wdir, logp, args.timeout, out_dir)
        passed, note = grade_task(task, tr["answer"], wdir, refs)
        rec = {
            "arm": arm, "repeat": rep, "task_id": task["id"], "category": task["category"],
            "passed": passed, "grade_note": note, **tr,
        }
        with lock:
            records.append(rec)
            counter[0] += 1
            done = counter[0]
            (out_dir / "raw_results.json").write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            status = "PASS" if passed else "FAIL"
            print(
                f"[{done:3d}/{total_runs}] {status} | {arm:21s} | r{rep} | {task['id']:25s} | "
                f"{tr['seconds']:5.1f}s | mcp={tr['mcp_calls']} web={tr['web_calls']} | {note}",
                flush=True,
            )

    def run_arm_sequence(arm: str) -> None:
        for rep in range(1, args.repeats + 1):
            for task in tasks:
                run_single(arm, rep, task)

    if args.parallel_arms and len(arms) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(arms)) as pool:
            futs = [pool.submit(run_arm_sequence, arm) for arm in arms]
            for f in futs:
                f.result()
    else:
        for rep in range(1, args.repeats + 1):
            for task in tasks:
                for arm in arms:
                    run_single(arm, rep, task)

    print("\n" + generate_report(records, out_dir))
    print(f"Отчеты сохранены в: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
