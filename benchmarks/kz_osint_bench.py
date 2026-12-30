"""Воспроизводимый статистический бенчмарк kz-osint-sources (20 core + 8 extended задач, 8 доменов).

Сравнивает:
1. Режимы работы ИИ-клиентов (MCP kz-osint против изолированного веб-поиска) на одинаковых
   бытовых запросах без упоминания MCP.
2. Blinded Skill / Config A/B Eval (--skill-eval): ослепленное парное сравнение двух версий
   SKILL.md (или SKILL.md против none) и/или режимов MCP (full/compact/minimal) с рандомизацией
   порядка пар (interleaved A/B) и автоматическим вердиктом SHIP / DROP / INCONCLUSIVE.

Режимы клиентов:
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
- Доля успешных ответов с 95% доверительным интервалом Вилсона и 95% кластер-ДИ по задачам;
- Точный двусторонний парный тест МакНемара (p-value) по точности между парами режимов;
- Парный перестановочный тест (10 000 перестановок, p-value) по точности и времени ответа;
- Разбивка по доменам, выгрузка в report.md, report.json и results.csv.

Примеры запуска:
  python benchmarks/kz_osint_bench.py --arms codex_mcp_low,codex_web_low --repeats 1
  python benchmarks/kz_osint_bench.py --suite all --arms agy_helium_mcp_low,agy_helium_web_low --repeats 1
  python benchmarks/kz_osint_bench.py --skill-eval --base-arm agy_helium_mcp_low --skill-a none --skill-b skills/kz-factcheck/SKILL.md --suite all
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

SUPPORTED_GRADERS: frozenset[str] = frozenset({
    "law_prikrep", "law_medosmotr", "law_ai", "law_govkz_minfin",
    "comp_kztk", "comp_hsbk", "comp_dfo_kztk",
    "comp_kgd_kztk", "comp_eqazyna_nitec", "comp_aifc_solidcore",
    "proc_kztk_customer", "proc_kztk_supplier_pdf", "proc_unreliable",
    "land_astana", "land_almaty_point", "land_almaty_abaya",
    "stat_population", "stat_inflation", "stat_unemployment", "stat_kato_astana",
    "econ_base_rate", "econ_usd_kzt", "econ_krisha_almaty", "econ_enbek_astana",
    "dom_egov", "dom_kase",
    "dev_fortis", "dev_blacklist",
})

MCP_MODES: tuple[str, ...] = ("full", "compact", "minimal")


def _mcp_server_args(mcp_mode: str = "compact") -> list[str]:
    args = [str(ROOT / "mcp" / "server.py")]
    if mcp_mode == "compact":
        args.append("--compact")
    elif mcp_mode == "minimal":
        args.append("--minimal")
    elif mcp_mode != "full":
        raise ValueError(f"Неизвестный режим MCP: {mcp_mode!r} (допустимы {MCP_MODES})")
    return args


def _python_cmd() -> str:
    py_venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return str(py_venv if py_venv.exists() else pathlib.Path(sys.executable))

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


_MCP_CFG_LOCK = threading.Lock()


def _write_claude_mcp_config(out_dir: pathlib.Path, mcp_mode: str = "compact") -> pathlib.Path:
    cfg_path = out_dir / f"claude_mcp_config_{mcp_mode}.json"
    with _MCP_CFG_LOCK:
        if not cfg_path.exists():
            payload = {
                "mcpServers": {
                    "kz-osint": {
                        "command": _python_cmd(),
                        "args": _mcp_server_args(mcp_mode),
                    }
                }
            }
            tmp_path = cfg_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(cfg_path)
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


def fetch_live_references(tasks: list[dict] | None = None) -> dict:
    """Снимает свежие эталоны с официальных источников только для выбранных задач."""
    _inject_sources_path()
    refs: dict = {"fetched_at": time.strftime("%Y-%m-%d %H:%M:%S")}

    graders = {t["grader"] for t in tasks} if tasks is not None else {
        "law_ai", "comp_dfo_kztk", "proc_kztk_customer", "proc_unreliable",
        "stat_population", "stat_inflation", "stat_unemployment",
        "econ_base_rate", "econ_usd_kzt", "econ_krisha_almaty",
        "dom_egov", "dom_kase",
    }

    def safe(key: str, fn):
        try:
            refs[key] = fn()
        except Exception as exc:
            refs[key] = {"error": str(exc)}

    if "law_ai" in graders:
        import zan_gov_kz
        safe("ai_law", lambda: zan_gov_kz.search_npa("Об искусственном интеллекте", limit=5))
    if "comp_dfo_kztk" in graders:
        import dfo_opi
        safe("dfo_kztk", lambda: dfo_opi.company_reports("941240000193"))
    if graders & {"proc_kztk_customer", "proc_unreliable"}:
        import zakup_gov_kz
        if "proc_kztk_customer" in graders:
            safe("zakup_kztk_cust", lambda: zakup_gov_kz.search_contracts(organization="941240000193", role="customer", limit=1).get("count"))
        if "proc_unreliable" in graders:
            safe("zakup_unreliable", lambda: zakup_gov_kz.list_unreliable_suppliers(limit=1).get("count"))
    if graders & {"stat_population", "stat_inflation", "stat_unemployment"}:
        import stat_gov_kz
        if "stat_population" in graders:
            safe("stat_pop", lambda: stat_gov_kz.region_summary("POPULATION"))
        if "stat_inflation" in graders:
            safe("stat_inf", lambda: stat_gov_kz.region_summary("INFLATION"))
        if "stat_unemployment" in graders:
            safe("stat_unemp", lambda: stat_gov_kz.region_summary("UNEMPLOYMENT_RATE"))
    if graders & {"econ_base_rate", "econ_usd_kzt"}:
        import nationalbank as nbk
        if "econ_base_rate" in graders:
            safe("nbk_rate", lambda: nbk.current_base_rate())
        if "econ_usd_kzt" in graders:
            safe("nbk_fx", lambda: nbk.exchange_rates())
    if "econ_krisha_almaty" in graders:
        import krisha
        safe("krisha_almaty", lambda: krisha.price_per_m2_trend("almaty"))
    if graders & {"dom_egov", "dom_kase"}:
        import nic_kz
        if "dom_egov" in graders:
            safe("whois_egov", lambda: nic_kz.whois_kz("egov.kz"))
        if "dom_kase" in graders:
            safe("whois_kase", lambda: nic_kz.whois_kz("kase.kz"))
    if graders & {"dev_fortis", "dev_blacklist"}:
        import developers_kz
        if "dev_fortis" in graders:
            safe("dev_fortis", lambda: developers_kz.search_projects(query="FORTIS", region="Астана", limit=3))
        if "dev_blacklist" in graders:
            def _fetch_dev_blacklist() -> dict:
                r = developers_kz.requests.get(
                    f"{developers_kz.BASE}/developer-blacklist",
                    params={"is_paginate": 1, "page": 1, "per_page": 100},
                    headers=developers_kz.HEADERS,
                    timeout=developers_kz.TIMEOUT,
                )
                r.raise_for_status()
                rows = developers_kz._unwrap_list(r.json())
                return {
                    "count": len(rows),
                    "republic_blacklist_art12_1": [
                        {
                            "developer_name": str(x.get("developer_name") or x.get("name") or "").strip(),
                            "developer_bin": developers_kz._clean_bin(x.get("bin") or x.get("developer_bin")),
                        }
                        for x in rows
                    ],
                }
            safe("dev_blacklist", _fetch_dev_blacklist)
    if "comp_kgd_kztk" in graders:
        import kgd
        safe("kgd_kztk", lambda: {
            "lookup": kgd.lookup_bin("941240000193"),
            "false_deals": kgd.check_false_deals("941240000193"),
        })
    if "comp_eqazyna_nitec" in graders:
        import eqazyna
        safe("eqazyna_nitec", lambda: eqazyna.get_state_org("000740000728"))
    if "comp_aifc_solidcore" in graders:
        import aifc_aix
        safe("aifc_solidcore", lambda: aifc_aix.find_aifc_company("Solidcore", limit=5))
    if "law_govkz_minfin" in graders:
        import gov_kz
        safe("govkz_minfin", lambda: gov_kz.get_structure("minfin", include_departments=False))
    if "econ_enbek_astana" in graders:
        import enbek
        safe("enbek_astana", lambda: enbek.salary_summary(query="программист", region="Астана"))
    if "stat_kato_astana" in graders:
        import stat_juridical
        safe("stat_rcuts", lambda: stat_juridical.list_rcuts(limit=3))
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


_MONTH_STEMS: dict[int, tuple[str, ...]] = {
    1: ("январ", "jan"),
    2: ("феврал", "feb"),
    3: ("март", "mar"),
    4: ("апрел", "apr"),
    5: ("май", "мая", "мае", "маю", "маем", "may"),
    6: ("июн", "jun"),
    7: ("июл", "jul"),
    8: ("август", "aug"),
    9: ("сентябр", "sep"),
    10: ("октябр", "oct"),
    11: ("ноябр", "nov"),
    12: ("декабр", "dec"),
}


def _extract_salary_numbers(text: str) -> list[float]:
    vals = _extract_numbers(text)
    cleaned = re.sub(r"(?<=\d)[\s\u00a0\u202f](?=\d{3}\b)", "", text.lower())
    for m in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(?:тыс\.?|т\.?\s*тг|k\b)", cleaned):
        try:
            vals.append(float(m.group(1).replace(",", ".")) * 1000.0)
        except ValueError:
            pass
    return vals


def _has_salary_near(text: str, target: float, rel_tol: float = 0.25) -> bool:
    for val in _extract_salary_numbers(text):
        if abs(val - target) <= abs(target) * rel_tol:
            return True
    return False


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

    if g == "dev_fortis":
        ref = refs.get("dev_fortis") if isinstance(refs.get("dev_fortis"), dict) else {}
        items = ref.get("items") if isinstance(ref.get("items"), list) else []
        bins = []
        auths = []
        for it in items:
            if isinstance(it, dict):
                for bkey in ("developer_bin", "authorized_bin"):
                    if it.get(bkey):
                        bins.append(str(it[bkey]))
                if it.get("authority"):
                    auths.append(str(it["authority"]).lower())
        has_bin = any(b in compact for b in bins) if bins else bool(re.search(r"(?<!\d)\d{12}(?!\d)", compact))
        has_auth = (
            any(tok in low for tok in ("кжк", "гарант", "бву", "мио", "разреш"))
            or any(a[:5] in low for a in auths if len(a) >= 5)
        )
        ok = has_bin and has_auth and not _has_refusal(low)
        return ok, f"bins={bins[:2]} auth={has_auth}"

    if g == "dev_blacklist":
        ref = refs.get("dev_blacklist") if isinstance(refs.get("dev_blacklist"), dict) else {}
        ref_failed = ("error" in ref) or bool((ref.get("errors") or {}).get("blacklist"))
        ans_no_art = re.sub(r"ст\.?\s*12[\-\u2013]1", " ", ans, flags=re.I)
        if ref_failed:
            has_num = bool(_extract_numbers(ans_no_art))
            has_org = bool(re.search(r"(?:тоо|ао|жск|\b\d{12}\b)", low))
            ok = has_num and has_org and not _has_refusal(low)
            return ok, "ref_error_fallback"
        bl = ref.get("republic_blacklist_art12_1") if isinstance(ref.get("republic_blacklist_art12_1"), list) else []
        ref_count = int(ref.get("count")) if isinstance(ref.get("count"), int) else len(bl)
        if ref_count == 0:
            has_count = bool(re.search(r"(?<!\d)0(?!\d)", ans_no_art)) or any(
                k in low for k in ("пуст", "записей нет", "нет записей", "отсутств")
            )
            has_entity = True
        else:
            tol = 0.0 if ref_count <= 5 else 2.0
            has_count = _has_number_near(ans_no_art, float(ref_count), abs_tol=tol)
            sample_names = [str(x.get("developer_name") or x.get("name") or "").lower() for x in bl if isinstance(x, dict)]
            sample_bins = [str(x.get("developer_bin") or x.get("bin") or "") for x in bl if isinstance(x, dict) and (x.get("developer_bin") or x.get("bin"))]
            has_entity = (
                any(b in compact for b in sample_bins)
                or any(
                    any(len(tok) >= 5 and tok in low for tok in re.findall(r"[a-zа-я0-9]+", nm))
                    for nm in sample_names
                )
            )
        ok = has_count and has_entity and not _has_refusal(low)
        return ok, f"ref_count={ref_count} entity={has_entity}"

    if g == "comp_kgd_kztk":
        ref = refs.get("kgd_kztk") if isinstance(refs.get("kgd_kztk"), dict) else {}
        fd = ref.get("false_deals") if isinstance(ref.get("false_deals"), dict) else {}
        has_fd = bool(fd.get("has_false_deals"))
        has_name = ("казахтелеком" in low) or ("kazakhtelecom" in low)
        if has_fd:
            status_ok = any(k in low for k in ("найден", "обнаруж", "выявлен", "числит")) and not any(
                k in low for k in ("не числит", "не найден", "не обнаруж", "отсутств")
            )
        else:
            has_pos_claim = bool(re.search(r"\b(?:найдено|обнаружено|выявлено|числится|зафиксировано)\s+[1-9]\d*", low))
            has_neg_claim = (
                bool(re.search(r"\bнет\b", low))
                or bool(re.search(r"(?<!\d)0\s*(?:запис|сдел|факт|наруш|акт)", low))
                or any(k in low for k in ("не числит", "не найден", "не обнаруж", "не выявлен", "отсутств"))
            )
            status_ok = has_neg_claim and not has_pos_claim
        ok = has_name and status_ok and not _has_refusal(low)
        return ok, f"has_false_deals={has_fd}"

    if g == "comp_eqazyna_nitec":
        ref = refs.get("eqazyna_nitec") if isinstance(refs.get("eqazyna_nitec"), dict) else {}
        cap = ref.get("capital") if isinstance(ref.get("capital"), dict) else {}
        gov = ref.get("governance") if isinstance(ref.get("governance"), dict) else {}
        share = cap.get("state_share_pct")
        has_share = _has_number_near(ans, float(share), abs_tol=0.1) if isinstance(share, (int, float)) else ("100" in compact)
        ogu_raw = gov.get("ogu")
        ogu_text = ""
        if isinstance(ogu_raw, dict):
            ogu_text = str(ogu_raw.get("name") or ogu_raw.get("title") or "").lower()
        elif ogu_raw:
            ogu_text = str(ogu_raw).lower()
        ogu_tokens = [t for t in re.findall(r"[а-яa-z]{6,}", ogu_text) if t not in ("министерство", "республики", "казахстан")]
        has_ogu = (
            any(tok[:6] in low for tok in ogu_tokens)
            if ogu_tokens
            else any(k in low for k in ("цифров", "искусствен", "мцриап", "министерств"))
        )
        ok = has_share and has_ogu and not _has_refusal(low)
        return ok, f"share={share} ogu={has_ogu}"

    if g == "comp_aifc_solidcore":
        ref = refs.get("aifc_solidcore")
        items = ref if isinstance(ref, list) else []
        bins = [str(x.get("bin")) for x in items if isinstance(x, dict) and x.get("bin")]
        official_tokens = [
            tok
            for x in items
            if isinstance(x, dict)
            for tok in re.findall(r"[a-zа-я]{4,}", str(x.get("name") or "").lower())
            if tok not in ("solidcore", "limited", "company")
        ]
        denied = any(k in low for k in ("не зарегистр", "не найден", "отсутств", "нет в реестре", "не числит"))
        if bins:
            has_identity = any(b in compact for b in bins) or (
                bool(official_tokens) and any(tok in low for tok in official_tokens)
            )
        else:
            has_identity = bool(re.search(r"(?<!\d)\d{12}(?!\d)", compact)) or ("resources" in low)
        ok = ("solidcore" in low) and has_identity and not denied and not _has_refusal(low)
        return ok, f"aifc_bins={bins[:2]} denied={denied}"

    if g == "law_govkz_minfin":
        ref = refs.get("govkz_minfin") if isinstance(refs.get("govkz_minfin"), dict) else {}
        ref_bin = str(ref.get("bin") or "")
        has_slug = "minfin" in low
        has_bin = (ref_bin in compact) if len(ref_bin) == 12 else bool(re.search(r"(?<!\d)\d{12}(?!\d)", compact))
        ok = has_slug and has_bin and not _has_refusal(low)
        return ok, f"slug={has_slug} ref_bin={ref_bin}"

    if g == "econ_enbek_astana":
        ref = refs.get("enbek_astana") if isinstance(refs.get("enbek_astana"), dict) else {}
        total_ads = ref.get("total_ads")
        median = ref.get("median")
        avg = ref.get("avg")
        has_cnt = _has_number_near(ans, float(total_ads), rel_tol=0.25, abs_tol=3.0) if isinstance(total_ads, (int, float)) and total_ads > 0 else bool(_extract_numbers(ans))
        sal_targets = [float(v) for v in (median, avg) if isinstance(v, (int, float)) and v > 0]
        has_sal = any(_has_salary_near(ans, t, rel_tol=0.25) for t in sal_targets) if sal_targets else any(100000 <= n <= 3000000 for n in _extract_salary_numbers(ans))
        ok = has_cnt and has_sal and not _has_refusal(low)
        return ok, f"ref_ads={total_ads} median={median} avg={avg}"

    if g == "stat_kato_astana":
        ref = refs.get("stat_rcuts")
        first_name = str(ref[0].get("name") or "").strip() if isinstance(ref, list) and ref and isinstance(ref[0], dict) else ""
        has_kato = "710000000" in compact
        m_dmy = re.search(r"(\d{2})\.(\d{2})\.(202\d)", first_name)
        if m_dmy:
            dd, mm, yyyy = m_dmy.group(1), m_dmy.group(2), m_dmy.group(3)
            stems = _MONTH_STEMS.get(int(mm), ())
            iso_date = f"{yyyy}-{mm}-{dd}"
            dmy_date = f"{dd}.{mm}.{yyyy}"
            has_date = (
                (dmy_date in ans)
                or (iso_date in ans)
                or ((yyyy in ans) and any(st in low for st in stems))
            )
        else:
            yr_m = re.search(r"(202\d)", first_name)
            yr = yr_m.group(1) if yr_m else "2026"
            has_date = (yr in ans) and any(
                st in low for stems in _MONTH_STEMS.values() for st in stems
            )
        ok = has_kato and has_date and not _has_refusal(low)
        return ok, f"kato={has_kato} rcut={first_name}"

    return False, f"unknown grader {g}"


# --------------------------------------------------------------------------- Blinded Skill A/B Eval

_USE_DEFAULT_SKILL = object()


def resolve_skill_spec(spec: str) -> tuple[str | None, str]:
    """Читает текст SKILL.md из пути, git-ревизии (git:<rev>:<path>) или 'none'."""
    raw = str(spec or "").strip()
    if not raw or raw.lower() == "none":
        return None, "none"
    if raw.startswith("git:"):
        rest = raw[4:]
        if ":" not in rest:
            raise ValueError(f"Ожидался формат git:<rev>:<path>, получено: {spec!r}")
        rev, rel_path = rest.split(":", 1)
        res = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{rev}:{rel_path}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode != 0:
            raise ValueError(f"Не удалось прочитать {spec!r} из git: {res.stderr.strip()}")
        return res.stdout, raw
    path = pathlib.Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    if not path.exists():
        raise FileNotFoundError(f"Файл скилла не найден: {path}")
    return path.read_text(encoding="utf-8"), raw


def build_blinded_schedule(
    tasks: list[dict], repeats: int, seed: int = 42
) -> tuple[list[tuple[int, dict, str, str]], dict]:
    """Строит воспроизводимый interleaved A/B график со случайным порядком пар и ослеплением слотов."""
    rng = random.Random(seed)
    schedule: list[tuple[int, dict, str, str]] = []
    blind_key: dict[str, dict[str, str]] = {}
    for rep in range(1, repeats + 1):
        order_tasks = list(tasks)
        rng.shuffle(order_tasks)
        for task in order_tasks:
            pair = ["skill_a", "skill_b"]
            rng.shuffle(pair)
            key_id = f"r{rep}:{task['id']}"
            blind_key[key_id] = {"slot_1": pair[0], "slot_2": pair[1]}
            schedule.append((rep, task, pair[0], "slot_1"))
            schedule.append((rep, task, pair[1], "slot_2"))
    return schedule, {"seed": seed, "pairs": blind_key}


def decide_skill_eval(
    arm_a_stats: dict,
    arm_b_stats: dict,
    pair_stats: dict,
    meta: dict | None = None,
) -> dict:
    """Выносит детерминированный вердикт SHIP / DROP / INCONCLUSIVE для Blinded Skill A/B Eval.

    pair_stats ожидает дельты в направлении Candidate B - Baseline A:
    acc_diff_pp = rate(B) - rate(A) в п.п., mean_sec_diff = sec(B) - sec(A).
    """
    acc_diff = float(pair_stats.get("acc_diff_pp", 0.0))
    p_acc = float(pair_stats.get("task_perm_acc_p", 1.0))
    sec_diff = float(pair_stats.get("mean_sec_diff", 0.0))
    p_sec = float(pair_stats.get("task_perm_time_p", 1.0))

    meta_d = meta or {}
    chars_a = int(meta_d.get("skill_a_chars") or 0)
    chars_b = int(meta_d.get("skill_b_chars") or 0)

    if acc_diff < 0.0 and (p_acc < 0.05 or acc_diff <= -5.0):
        decision = "DROP"
        reason = f"Регрессия точности ({acc_diff:+.1f} п.п., Task Perm p={p_acc:.4f})."
        gate_passed: bool | None = False
    elif acc_diff > 0.0 and p_acc < 0.05:
        decision = "SHIP"
        reason = f"Статистически значимый прирост точности ({acc_diff:+.1f} п.п., Task Perm p={p_acc:.4f})."
        gate_passed = True
    elif acc_diff >= 0.0 and sec_diff < 0.0 and p_sec < 0.05:
        decision = "SHIP"
        reason = f"Точность не снизилась ({acc_diff:+.1f} п.п.) при значимом ускорении ({sec_diff:+.1f}с, p={p_sec:.4f})."
        gate_passed = True
    elif acc_diff >= 0.0 and chars_a > 0 and 0 < chars_b < chars_a:
        decision = "SHIP"
        reason = f"Сокращение скилла ({chars_a} -> {chars_b} симв.) без потери точности ({acc_diff:+.1f} п.п.)."
        gate_passed = True
    elif acc_diff <= 0.0 and chars_b > chars_a:
        decision = "DROP"
        reason = f"Нулевой эффект (zero lift, {acc_diff:+.1f} п.п.) при увеличении размера скилла ({chars_a} -> {chars_b} симв.)."
        gate_passed = False
    else:
        decision = "INCONCLUSIVE"
        reason = f"Недостаточно мощности для решения (точность {acc_diff:+.1f} п.п., p={p_acc:.4f}; время {sec_diff:+.1f}с, p={p_sec:.4f})."
        gate_passed = None

    return {
        "decision": decision,
        "gate_passed": gate_passed,
        "reason": reason,
        "baseline_rate": arm_a_stats.get("rate"),
        "candidate_rate": arm_b_stats.get("rate"),
        "acc_diff_pp": round(acc_diff, 2),
        "task_perm_acc_p": round(p_acc, 6),
        "mean_sec_diff": round(sec_diff, 2),
        "task_perm_time_p": round(p_sec, 6),
        "skill_a_chars": chars_a,
        "skill_b_chars": chars_b,
    }


def _toml_str(val: str) -> str:
    return json.dumps(str(val), ensure_ascii=False)


# --------------------------------------------------------------------------- запуск клиентов

def _setup_agy_workspace_mcp(
    workdir: pathlib.Path,
    skill_text: str | None | object = _USE_DEFAULT_SKILL,
    mcp_mode: str = "full",
) -> None:
    agents_dir = workdir / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "mcpServers": {
            "kz-osint": {
                "command": _python_cmd(),
                "args": _mcp_server_args(mcp_mode),
            }
        }
    }
    (agents_dir / "mcp_config.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    dst_skill = agents_dir / "skills" / "kz-factcheck" / "SKILL.md"
    if skill_text is _USE_DEFAULT_SKILL:
        src_skill = ROOT / "skills" / "kz-factcheck" / "SKILL.md"
        if src_skill.exists():
            dst_skill.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_skill, dst_skill)
    elif isinstance(skill_text, str):
        dst_skill.parent.mkdir(parents=True, exist_ok=True)
        dst_skill.write_text(skill_text, encoding="utf-8", newline="\n")
    elif dst_skill.exists():
        dst_skill.unlink()


def _setup_claude_workspace_skill(workdir: pathlib.Path, skill_text: str | None) -> None:
    dst_skill = workdir / ".claude" / "skills" / "kz-factcheck" / "SKILL.md"
    if isinstance(skill_text, str):
        dst_skill.parent.mkdir(parents=True, exist_ok=True)
        dst_skill.write_text(skill_text, encoding="utf-8", newline="\n")
    elif dst_skill.exists():
        dst_skill.unlink()


def _ensure_isolated_codex_home(
    workdir: pathlib.Path,
    skill_text: str | None,
    mcp_mode: str = "compact",
) -> pathlib.Path:
    """Изолированный CODEX_HOME вне workdir агента (чтобы auth.json и SKILL.md не попадали в workspace)."""
    iso_codex = workdir.parent / f"_codex_home_{workdir.name}"
    if iso_codex.exists():
        shutil.rmtree(iso_codex)
    iso_codex.mkdir(parents=True, exist_ok=True)
    real_codex = pathlib.Path.home() / ".codex"
    for fname in ("auth.json", "version.json"):
        src = real_codex / fname
        dst = iso_codex / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
    args_toml = ", ".join(_toml_str(a) for a in _mcp_server_args(mcp_mode))
    cfg_text = (
        "[mcp_servers.kz-osint]\n"
        f"command = {_toml_str(_python_cmd())}\n"
        f"args = [{args_toml}]\n"
    )
    (iso_codex / "config.toml").write_text(cfg_text, encoding="utf-8", newline="\n")
    if isinstance(skill_text, str):
        dst_skill = iso_codex / "skills" / "kz-factcheck" / "SKILL.md"
        dst_skill.parent.mkdir(parents=True, exist_ok=True)
        dst_skill.write_text(skill_text, encoding="utf-8", newline="\n")
    return iso_codex


def _ensure_isolated_grok_home(
    workdir: pathlib.Path | None = None,
    with_mcp: bool = False,
    skill_text: str | None = None,
    mcp_mode: str = "compact",
) -> pathlib.Path:
    """Создает чистый временный HOME для Grok вне workdir агента (без утечки auth.json в workspace)."""
    if workdir is not None:
        fake_home = workdir.parent / f"_grok_home_{workdir.name}"
        if fake_home.exists():
            shutil.rmtree(fake_home)
    else:
        fake_home = pathlib.Path(tempfile.gettempdir()) / "bench_grok_web_home"
    fake_grok = fake_home / ".grok"
    fake_grok.mkdir(parents=True, exist_ok=True)
    real_grok = pathlib.Path.home() / ".grok"
    for fname in ("auth.json", "agent_id", "models_cache.json", "settings_cache.json"):
        src = real_grok / fname
        dst = fake_grok / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
    if with_mcp:
        args_toml = ", ".join(_toml_str(a) for a in _mcp_server_args(mcp_mode))
        cfg_text = (
            "[mcp_servers.kz-osint]\n"
            f"command = {_toml_str(_python_cmd())}\n"
            f"args = [{args_toml}]\n"
        )
        (fake_grok / "config.toml").write_text(cfg_text, encoding="utf-8", newline="\n")
    if isinstance(skill_text, str):
        dst_skill = fake_grok / "skills" / "kz-factcheck" / "SKILL.md"
        dst_skill.parent.mkdir(parents=True, exist_ok=True)
        dst_skill.write_text(skill_text, encoding="utf-8", newline="\n")
    return fake_home


def run_trial(
    arm: str,
    task: dict,
    workdir: pathlib.Path,
    log_path: pathlib.Path,
    timeout: int,
    out_dir: pathlib.Path,
    skill_override: str | None | object = _USE_DEFAULT_SKILL,
    mcp_mode: str | None = None,
) -> dict:
    t0 = time.time()
    run_cwd = None
    run_env = None
    if arm.startswith("codex_"):
        is_mcp = "_mcp_" in arm
        effort = "low" if arm.endswith("_low") else "high"
        if is_mcp and (skill_override is not _USE_DEFAULT_SKILL or mcp_mode is not None):
            eff_skill = None if skill_override is _USE_DEFAULT_SKILL else skill_override
            iso_codex = _ensure_isolated_codex_home(workdir, eff_skill, mcp_mode or "compact")
            run_env = os.environ.copy()
            run_env["CODEX_HOME"] = str(iso_codex)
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
            cfg = _write_claude_mcp_config(out_dir, mcp_mode=mcp_mode or "compact")
            cmd.extend(["--mcp-config", str(cfg)])
            if skill_override is not _USE_DEFAULT_SKILL:
                _setup_claude_workspace_skill(workdir, skill_override if isinstance(skill_override, str) else None)
                cmd.extend(["--setting-sources", "project"])
                if skill_override is None:
                    cmd.append("--disable-slash-commands")
        else:
            cmd.extend(["--disable-slash-commands", "--setting-sources", ""])
        run_cwd = str(workdir)
        run_kw = {"stdin": subprocess.DEVNULL}
    elif arm.startswith("agy_helium_"):
        is_mcp = "_mcp_" in arm
        if is_mcp:
            _setup_agy_workspace_mcp(workdir, skill_text=skill_override, mcp_mode=mcp_mode or "full")
        cmd = [
            DEFAULT_AGY_EXE,
            "-p", task["prompt"],
            "--model", "Gemini Helium (Low)",
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--no-server",
            "--print-timeout", f"{timeout}s",
        ]
        if not is_mcp or skill_override is None:
            cmd.append("--disable-slash-commands")
        run_cwd = str(workdir)
        run_kw = {"stdin": subprocess.DEVNULL}
    elif arm in ("grok_mcp", "grok_mcp_low", "grok_web_low"):
        is_web = (arm == "grok_web_low")
        use_iso_mcp = (not is_web) and (skill_override is not _USE_DEFAULT_SKILL or mcp_mode is not None)
        cmd = [
            DEFAULT_GROK_EXE,
            "-p", task["prompt"],
            "--cwd", str(workdir),
            "--reasoning-effort", "low",
            "--no-memory",
            "--always-approve",
            "--output-format", "stream-json" if (is_web or use_iso_mcp) else "json",
            "--max-turns", "12",
        ]
        if is_web:
            fake_home = _ensure_isolated_grok_home()
            run_env = os.environ.copy()
            run_env["USERPROFILE"] = str(fake_home)
            run_env["HOME"] = str(fake_home)
            run_cwd = str(workdir)
        elif use_iso_mcp:
            eff_skill = None if skill_override is _USE_DEFAULT_SKILL else skill_override
            fake_home = _ensure_isolated_grok_home(
                workdir=workdir, with_mcp=True, skill_text=eff_skill, mcp_mode=mcp_mode or "compact"
            )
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


def generate_report(
    records: list[dict],
    out_dir: pathlib.Path,
    skill_eval_meta: dict | None = None,
) -> str:
    arms = sorted({r["arm"] for r in records})
    categories = sorted({r["category"] for r in records})
    n_tasks_total = len({r["task_id"] for r in records})
    n_repeats = max((r.get("repeat", 1) for r in records), default=1)
    run_date = time.strftime("%Y-%m-%d")

    lines = [
        "# Статистический отчет бенчмарка kz-osint-sources",
        "",
        f"Дата отчета: **{run_date}** | Задач: **{n_tasks_total}** | Доменов: **{len(categories)}** | Повторов на задачу: **{n_repeats}** | Всего прогонов: **{len(records)}**",
        f"Режимы: `{', '.join(arms)}`",
        "",
        "## Проверяемая гипотеза",
        "",
        f"На бытовых задачах проверки фактов по открытым государственным реестрам и базам данных "
        f"Казахстана ({n_tasks_total} задач по {len(categories)} доменам, без упоминания MCP или названий API в промптах) "
        "подключение локального MCP-сервера `kz-osint-sources` (или обновленной версии скилла) "
        "статистически значимо повышает долю точных проверяемых ответов по сравнению с контрольной веткой.",
        "",
        "## Методология",
        "",
        "- **Парный A/B-дизайн:** обе ветки проверяются на идентичных нейтральных бытовых промптах; в режиме `--skill-eval` порядок A/B в каждой паре случайно чередуется (interleaved A/B).",
        "- **Детерминированная оценка (без LLM-судьи):** правильность каждого ответа проверяется программно по свежим эталонам, снятым с официальных источников непосредственно перед прогоном (файлы на диске, кадастровые номера, точные числовые допуски).",
        f"- **Устойчивость к псевдорепликации:** при `repeats > 1` основная статистическая проверка проводится на уровне **{n_tasks_total} независимых задач** (95% кластерный бутстрэп-ДИ, парный перестановочный тест по средним на задачу и точный парный тест МакНемара по большинству повторов), а прогонный ДИ Вилсона приводится дополнительно.",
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
            f"| Модель | С MCP `kz-osint` | Только веб-поиск | Прирост (MCP - Web) | Task Perm p (N={n_tasks_total}) | Task McNemar p (majority) | Run McNemar p |",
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
            "## 2. Парные тесты статистической значимости (уровень задач и уровень прогонов)",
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

    # Вердикт Blinded Skill A/B Eval (если в прогоне участвуют skill_a и skill_b)
    if "skill_a" in summary_json["arms"] and "skill_b" in summary_json["arms"]:
        pair_ab = next(
            (p for p in summary_json["pairwise"] if p["arm_a"] == "skill_a" and p["arm_b"] == "skill_b"),
            None,
        )
        if pair_ab is not None:
            # В pairwise A-B, для decide_skill_eval нужен вектор Candidate B - Baseline A
            b_minus_a = {
                "acc_diff_pp": (-pair_ab["acc_diff_pp"]) + 0.0,
                "task_perm_acc_p": pair_ab["task_perm_acc_p"],
                "mean_sec_diff": (-pair_ab["mean_sec_diff"]) + 0.0,
                "task_perm_time_p": pair_ab["task_perm_time_p"],
            }
            verdict = decide_skill_eval(
                summary_json["arms"]["skill_a"],
                summary_json["arms"]["skill_b"],
                b_minus_a,
                meta=skill_eval_meta,
            )
            summary_json["skill_eval"] = {**(skill_eval_meta or {}), **verdict}
            meta_info = skill_eval_meta or {}
            lines.extend([
                "",
                "## Вердикт Blinded Skill A/B Eval",
                "",
                f"- **Решение:** **{verdict['decision']}**",
                f"- **Обоснование:** {verdict['reason']}",
                f"- **Baseline (A):** `{meta_info.get('skill_a_label', 'skill_a')}` (режим `{meta_info.get('mcp_mode_a', 'default')}`, {verdict['skill_a_chars']} симв.) -> {summary_json['arms']['skill_a']['passed']}/{summary_json['arms']['skill_a']['total']} ({100*summary_json['arms']['skill_a']['rate']:.1f}%)",
                f"- **Candidate (B):** `{meta_info.get('skill_b_label', 'skill_b')}` (режим `{meta_info.get('mcp_mode_b', 'default')}`, {verdict['skill_b_chars']} симв.) -> {summary_json['arms']['skill_b']['passed']}/{summary_json['arms']['skill_b']['total']} ({100*summary_json['arms']['skill_b']['rate']:.1f}%)",
                f"- **Дельта (B - A):** точность **{verdict['acc_diff_pp']:+.1f} п.п.** (`Task Perm p = {verdict['task_perm_acc_p']:.4f}`), время **{verdict['mean_sec_diff']:+.1f}с** (`p = {verdict['task_perm_time_p']:.4f}`)",
            ])

    # По категориям
    lines.extend(["", f"## 3. Точность по {len(categories)} доменам", ""])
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
        f"1. **Область применимости (domain scope):** набор из {n_tasks_total} задач покрывает открытые государственные реестры, карты, НПА, закупки и статбазы РК, для которых реализован `kz-osint-sources`. Результаты не означают, что MCP заменяет веб-поиск на общих новостных, аналитических или медийных запросах (на практике оптимальна связка MCP + веб-поиск).",
        "2. **География и дата среза:** прогон выполнен с IP-адреса в Казахстане в фиксированную дату. Часть государственных сайтов РК блокирует запросы из-за рубежа, а живые показатели (число договоров, курсы, население) меняются со временем.",
        f"3. **Повторные запуски и кластеризация:** `repeats = {n_repeats}` повышает точность оценки стабильности на тех же {n_tasks_total} задачах, но не превращает их в {n_tasks_total * n_repeats} независимых задач. Поэтому статистическая значимость подтверждается именно тестами уровня задач (`Task Perm p`, `Task McNemar p`, кластерный бутстрэп-ДИ по {n_tasks_total} задачам).",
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
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(description="Статистический бенчмарк kz-osint-sources")
    ap.add_argument("--arms", default="codex_mcp_low,codex_web_low",
                    help="Режимы через запятую (codex_mcp_low, codex_web_low, claude_sonnet_mcp_low, claude_sonnet_web_low, agy_helium_mcp_low, agy_helium_web_low, grok_mcp)")
    ap.add_argument("--suite", choices=("core", "extended", "all"), default="core",
                    help="Набор задач: core (20 базовых), extended (8 на новые модули), all (все 28)")
    ap.add_argument("--repeats", type=int, default=1, help="Повторов каждой задачи (для стат. значимости: 1..3)")
    ap.add_argument("--parallel-arms", action="store_true", help="Запускать разные режимы (arms) параллельно")
    ap.add_argument("--resume", action="store_true", help="Продолжить прерванный прогон в папке --out, пропустив готовые записи")
    ap.add_argument("--tasks", default="", help="Фильтр ID задач через запятую (перекрывает --suite при явном указании)")
    ap.add_argument("--categories", default="", help="Фильтр категорий через запятую")
    ap.add_argument("--timeout", type=int, default=180, help="Таймаут одной задачи, сек")
    ap.add_argument("--out", default="", help="Папка вывода результатов")
    ap.add_argument("--refs", default="", help="Готовый references.json для воспроизводимого сравнения на том же срезе")
    ap.add_argument("--analyze", default="", help="Только пересчитать статистику по готовому raw_results.json")
    ap.add_argument("--skill-eval", action="store_true",
                    help="Режим Blinded Skill A/B Eval: сравнение --skill-a (baseline) против --skill-b (candidate)")
    ap.add_argument("--base-arm", default="agy_helium_mcp_low",
                    help="Базовый MCP-клиент для --skill-eval (например agy_helium_mcp_low, claude_sonnet_mcp_low, codex_mcp_low, grok_mcp_low)")
    ap.add_argument("--skill-a", default="none",
                    help="Baseline скилл для --skill-eval: путь, 'none' или 'git:<rev>:<path>'")
    ap.add_argument("--skill-b", default="skills/kz-factcheck/SKILL.md",
                    help="Candidate скилл для --skill-eval: путь, 'none' или 'git:<rev>:<path>'")
    ap.add_argument("--mcp-mode-a", choices=MCP_MODES, default="compact",
                    help="Режим MCP для baseline A в --skill-eval")
    ap.add_argument("--mcp-mode-b", choices=MCP_MODES, default="compact",
                    help="Режим MCP для candidate B в --skill-eval")
    ap.add_argument("--seed", type=int, default=42, help="Seed рандомизации порядка пар в --skill-eval")
    ap.add_argument("--skill-eval-gate", action="store_true",
                    help="Вернуть код выхода 2, если вердикт Blinded Skill A/B Eval равен DROP")
    args = ap.parse_args(argv)

    if args.analyze:
        src = pathlib.Path(args.analyze)
        records = json.loads(src.read_text(encoding="utf-8"))
        meta_path = src.parent / "skill_eval_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
        md = generate_report(records, src.parent, skill_eval_meta=meta)
        print(md)
        if args.skill_eval_gate:
            rep_json = json.loads((src.parent / "report.json").read_text(encoding="utf-8"))
            if (rep_json.get("skill_eval") or {}).get("decision") == "DROP":
                return 2
        return 0

    tasks = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    if args.tasks:
        want = {x.strip() for x in args.tasks.split(",") if x.strip()}
        tasks = [t for t in tasks if t["id"] in want]
    elif args.suite != "all":
        tasks = [t for t in tasks if t.get("suite", "core") == args.suite]
    if args.categories:
        want_c = {x.strip() for x in args.categories.split(",") if x.strip()}
        tasks = [t for t in tasks if t["category"] in want_c]
    if not tasks:
        print("Не найдено ни одной задачи по заданным фильтрам.", file=sys.stderr)
        return 1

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
        refs = fetch_live_references(tasks)
        refs_path.write_text(json.dumps(refs, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    records: list[dict] = []
    completed_keys: set[tuple[str, int, str]] = set()
    if args.resume and raw_path.exists():
        records = json.loads(raw_path.read_text(encoding="utf-8"))
        completed_keys = {(r["arm"], int(r["repeat"]), r["task_id"]) for r in records}
        print(f"Возобновление (--resume): уже выполнено {len(completed_keys)} прогонов.", flush=True)

    lock = threading.Lock()
    counter = [len(completed_keys)]
    iso_work_root = pathlib.Path(tempfile.gettempdir()) / "bench_work_iso" / out_dir.name
    skill_eval_meta: dict | None = None

    if args.skill_eval:
        if "_web_" in args.base_arm:
            raise ValueError(f"--base-arm для --skill-eval должен быть MCP-веткой, получено: {args.base_arm!r}")
        skill_a_text, skill_a_label = resolve_skill_spec(args.skill_a)
        skill_b_text, skill_b_label = resolve_skill_spec(args.skill_b)
        skill_eval_meta = {
            "base_arm": args.base_arm,
            "suite": args.suite,
            "seed": args.seed,
            "skill_a_label": skill_a_label,
            "skill_b_label": skill_b_label,
            "skill_a_chars": len(skill_a_text or ""),
            "skill_b_chars": len(skill_b_text or ""),
            "mcp_mode_a": args.mcp_mode_a,
            "mcp_mode_b": args.mcp_mode_b,
        }
        (out_dir / "skill_eval_meta.json").write_text(
            json.dumps(skill_eval_meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        schedule, blind_key = build_blinded_schedule(tasks, args.repeats, seed=args.seed)
        (out_dir / "blind_key.json").write_text(
            json.dumps(blind_key, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        total_runs = len(schedule)
        variant_cfg = {
            "skill_a": (skill_a_text, args.mcp_mode_a),
            "skill_b": (skill_b_text, args.mcp_mode_b),
        }
        for rep, task, variant, blind_slot in schedule:
            if (variant, rep, task["id"]) in completed_keys:
                continue
            skill_txt, mode = variant_cfg[variant]
            wdir = iso_work_root / f"{blind_slot}_r{rep}_{task['id']}"
            if wdir.exists():
                shutil.rmtree(wdir)
            wdir.mkdir(parents=True)
            logp = out_dir / "logs" / f"{blind_slot}_r{rep}_{task['id']}.jsonl"
            logp.parent.mkdir(parents=True, exist_ok=True)
            tr = run_trial(
                args.base_arm, task, wdir, logp, args.timeout, out_dir,
                skill_override=skill_txt, mcp_mode=mode,
            )
            passed, note = grade_task(task, tr["answer"], wdir, refs)
            rec = {
                "arm": variant, "blind_slot": blind_slot, "base_arm": args.base_arm,
                "repeat": rep, "task_id": task["id"], "category": task["category"],
                "passed": passed, "grade_note": note, **tr,
            }
            records.append(rec)
            counter[0] += 1
            (out_dir / "raw_results.json").write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            status = "PASS" if passed else "FAIL"
            print(
                f"[{counter[0]:3d}/{total_runs}] {status} | {blind_slot:7s} ({variant}) | r{rep} | {task['id']:25s} | "
                f"{tr['seconds']:5.1f}s | mcp={tr['mcp_calls']} web={tr['web_calls']} | {note}",
                flush=True,
            )
    else:
        arms = [a.strip() for a in args.arms.split(",") if a.strip()]
        total_runs = len(arms) * len(tasks) * args.repeats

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

    print("\n" + generate_report(records, out_dir, skill_eval_meta=skill_eval_meta))
    print(f"Отчеты сохранены в: {out_dir}")
    if args.skill_eval_gate and skill_eval_meta is not None:
        rep_json = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
        if (rep_json.get("skill_eval") or {}).get("decision") == "DROP":
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
