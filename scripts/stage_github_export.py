#!/usr/bin/env python3
"""Gate G4 clean public GitHub repository staging script for MargaGrid.

Assembles a sanitized, < 15 MB public-ready repository under
`~/projects/Meta/github_staging/margagrid/` (code, schemas, Constitution,
SPINE_CONTRACT, tests, web UI, and lightweight sanitized aggregate demo JSON;
zero Parquet/PBF/CSV data files, zero local paths, zero Tailnet IPs, zero secrets)
and validates it against `Meta/scripts/github_check.py`.

Does NOT push to GitHub; publishing requires separate explicit owner confirmation.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from margagrid.policy import get_project_main_dir, load_policy

SANITIZE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"${MARGADATA_DIR}"), "${MARGADATA_DIR}"),
    (re.compile(r"${HYDRODATA_DIR}"), "${HYDRODATA_DIR}"),
    (re.compile(r"."), "."),
    (re.compile(r"../Meta"), "../Meta"),
    (re.compile(r".."), ".."),
    (re.compile(r"~/"), "~/"),
    (re.compile(r"http://100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d+\.\d+:\d+"), "http://127.0.0.1:8789"),
    (re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d+\.\d+\b"), "127.0.0.1"),
]

MIT_LICENSE = """MIT License

Copyright (c) 2026 sanh2o / MargaGrid Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

---
Upstream open datasets referenced or compiled by this pipeline retain their
respective open licenses (including OpenStreetMap ODbL 1.0, UK Open Government
Licence v3.0, US Public Domain / NHTSA / BLS, Open Data BCN CC-BY 4.0, France
Licence Ouverte v2.0, Datenlizenz Deutschland Namensnennung 2.0, OpenML
freMTPL2 CC0, Brazil PRF Dados Abertos, World Bank CC-BY 4.0, and WHO GHO).
No upstream raw data files are redistributed in this repository.
"""

PUBLIC_README = """# MargaGrid

> **Research & open geospatial benchmarking framework only.** Not an operational traffic-control, safety-engineering, or insurance-underwriting/ratemaking advisory tool.

- **Live Playable 3-City AV & EV Simulator:** https://sanh2o.github.io/margagrid/

**MargaGrid** (Sanskrit *mārga* = road/corridor + *Grid* = open geospatial & simulation lattice) is a reproducible, continental-scale **Open Geospatial Spine (Layer 0)**, **Empirical Mobility/Crash/Actuarial Reality Ledger (Layer 1)**, and **WIP-Capped Deterministic Simulation & Statistical Lens Suite (Layer 2/3)** built over OpenStreetMap and open public government/actuarial datasets across **6 regions**: North America, Western Europe, India, SE Asia, South America, and Africa (**25 road spines**, **13 multimodal spines**, **44 reality datasets**, **10 Art. 4 Data-Scarcity ledgers**).

## Architecture (Strict One-Way DAG)

1. **Layer 0 — Open Geospatial Spine (`src/margagrid/osm_compiler.py`, `docs/SPINE_CONTRACT.md`):**
   - Streams OpenStreetMap `.osm.pbf` extracts via `pyosmium` C++ `KeyFilter` into ZSTD-compressed GeoParquet (`edges.parquet`, `controls.parquet`, `signals.parquet`, `manifest.json`) indexed on canonical `edge_id`, `node_id`, and `h3_r8`.
   - Enforces the **Epistemic Triad (`MEASURED` / `ESTIMATED` / `ASSUMED` / `MISSING_IDEAL`)**: every physical road attribute carries an explicit `*_truth` column separating measured OSM tags from road-class defaults.
2. **Layer 1 — Empirical Reality & Public Actuarial Ledger (`crash_ingest.py`, `insurance_ingest.py`, `snapping.py`):**
   - Compiles open crash, traffic exposure, vehicle-mix, casualty, and public actuarial/valuation feeds into canonical ZSTD Parquet tables.
   - Vectorized GEOS C++ `STRtree` point-to-edge & traffic-signal snapping (`snapping.py`) attaches crash points and count stations directly to Layer-0 `edge_id` and `controls.parquet` nodes with sub-meter to few-meter median snap accuracy.
   - Quantifies the **Empirical Data-Scarcity Tax** (Constitution Art. 3): comparing road-km proxy rankings against measured traffic volume exposure (UK DfT AADF in London, NYC DOT Automated Counts in NYC) reveals a **90–100% Top-10 false-positive tax** when exposure denominators are missing.
3. **Layer 2/3 — Canonical Metro Packs & WIP-Capped Intelligence Lenses (`metro_packs.py`, `lenses/`):**
   - **Lens #1 (`urban_av_sim_v2` + [Live Playable Simulator](https://sanh2o.github.io/margagrid/)):** 168-scenario deterministic BPR + V2I/AIM signal + CACC close-platooning + curb-bay + dynamic pooling + 2-tier EV lifecycle TCO solver across **New York City**, **Greater London**, and **Singapore**, modeling a **90% practical full-AV ceiling** (10% residual human/2W friction), dynamic-priced continuous fleet movement (`14.5–17.5 h/day`), median person-km expansion, and 850k-km/$28k long-life EV same-dollar extraction (`3.9×–4.3×/$`).
   - **Lens #2 (`actuarial_gap_lab`):** Strictly public-data (Constitution Art. 9) Hauer power-law SPF Poisson ridge-IRLS GLM + 5-fold CV + 90% split-conformal prediction intervals + adjacent H3-r8 cross-border permutation audit + UK DfT `RAS4001` GBP crash valuation + OpenML `freMTPL2` (CC0, 678k policies) frequency × severity benchmark + US BLS/FRED & UK ONS motor insurance inflation ledger.
4. **Gate G5 & Global Expansion — Multimodal, Freight & Road-Safety Ledger (`multimodal_compiler.py`, `freight_ingest.py`, `g5_pipeline.py`, `global_expansion_pipeline.py`):**
   - Single-pass C++ `KeyFilter` extraction of rail, freight yards, ports, ferry terminals, airports, and logistics hubs onto canonical `h3_r8` keys (`SPINE_CONTRACT.md` v1.1): **13 multimodal spines** across 6 regions (adding São Paulo, Bogotá, Jakarta, Bangkok, Johannesburg, Nairobi alongside India, Chicago, NYC, London, Toronto, Vancouver, and Singapore).
   - **25 Layer-0 OSM road spines** including South America (`sao_paulo`, `bogota`), SE Asia (`singapore`, `jakarta`, `bangkok`), and Africa (`johannesburg`, `nairobi`).
   - Open Layer-1 freight & road-safety reality ledger: US BTS/FRED 6-series monthly intermodal indices, US BTS Land Port-of-Entry truck/rail crossings (`keg4-3bc2`), World Bank **23-country** port TEU / rail / air freight benchmarks (`global_worldbank_freight.parquet`), **23-country** WHO modeled road-safety mortality (`SH.STA.TRAF.P5`, `ESTIMATED`), and Brazil PRF 2024–2025 geocoded federal-highway crashes (`73,202` + `72,529` rows, `3,226` snapped to Greater São Paulo).
   - **10 Art. 4 Data-Scarcity Ledgers** (`data_audit/*.yaml`), honestly documenting missing/restricted crash microdata in Global South metros (Data-Scarcity Tax).

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Configure your local data silo directory in config/silo_policy.yaml
./scripts/margactl preflight
pytest -v tests
```

## Governance & Constitution

See [`CONSTITUTION.md`](CONSTITUTION.md) for the 10 non-negotiable engineering and epistemic laws, [`PROJECT_SPEC.md`](PROJECT_SPEC.md) for the 4-layer architecture and gate cadence, and [`docs/SPINE_CONTRACT.md`](docs/SPINE_CONTRACT.md) for the zero-coupling read-only Parquet consumer contract.

## Open Data Attributions

All raw data is fetched directly from official upstream open portals at runtime and is **not** redistributed inside this Git repository:
- **Map Data:** © OpenStreetMap contributors, available under the Open Database License (ODbL 1.0).
- **United States:** NHTSA FARS & CRSS (Public Domain), NYC Open Data (NYPD Motor Vehicle Collisions & NYC DOT Automated Traffic Volume Counts `7ym2-wayt`), DataSF (SFPD/SFMTA), City of Chicago Data Portal (CDOT/CPD), US Bureau of Labor Statistics & FRED (Public Domain).
- **United Kingdom:** UK Department for Transport STATS19, AADF Road Traffic Counts, and `RAS4001` Value of Prevention; UK Office for National Statistics MM23 (`L7JE`) — Open Government Licence v3.0.
- **Singapore:** Land Transport Authority (LTA) public transport & vehicle fleet statistical baselines (Singapore Open Data Licence).
- **Canada:** City of Toronto Open Data (Toronto Police Service KSI) — Open Government Licence – Toronto.
- **Europe:** Open Data BCN (Guàrdia Urbana Barcelona, CC-BY 4.0); France ONISR BAAC / `data.gouv.fr` (Licence Ouverte v2.0); Germany Statistische Ämter Unfallatlas (Datenlizenz Deutschland – Namensnennung 2.0); OpenML `freMTPL2freq` (ID 41214) & `freMTPL2sev` (ID 41215) (CC0 Public Domain).
- **Multimodal & Global Freight:** US Bureau of Transportation Statistics Border Crossing Data & Freight TSI (Public Domain); World Bank Open Data WDI (`IS.SHP.GOOD.TU`, `IS.RRS.GOOD.MT.K6`, `IS.AIR.GOOD.MT.K1`, `SH.STA.TRAF.P5` WHO modeled road-safety mortality, CC-BY 4.0); Brazil Polícia Rodoviária Federal (PRF) Dados Abertos (2024–2025 federal highway crashes).

## License

Code is released under the [MIT License](LICENSE).
"""

PAGES_WORKFLOW_YML = """name: Deploy MargaGrid Playable Simulator to GitHub Pages
on:
  push:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read
  pages: write
  id-token: write

concurrency:
  group: pages
  cancel-in-progress: false

jobs:
  deploy:
    runs-on: ubuntu-latest
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: actions/upload-pages-artifact@v3
        with:
          path: site
      - name: Deploy
        id: deployment
        uses: actions/deploy-pages@v4
"""

PUBLIC_SIM_INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MargaGrid — Playable 3-City AV, Traffic Rules &amp; Long-Life EV Simulator</title>
  <link rel="stylesheet" href="./styles.css" />
</head>
<body>
  <header class="masthead">
    <div class="masthead-inner">
      <div class="brand">
        <span class="kicker">MĀRGA + GRID · OPEN GEOSPATIAL COUNTERFACTUAL SANDBOX</span>
        <h1>MargaGrid · Playable 3-City AV &amp; EV Simulator</h1>
        <p class="subtitle">Real-time 60 FPS micro-traffic, 90% practical AV cap (10% human friction), dynamic pricing &amp; long-life EV lifecycle economics across New York City, Greater London &amp; Singapore</p>
      </div>
      <div class="masthead-actions">
        <a class="btn" href="https://github.com/sanh2o/margagrid" target="_blank" rel="noopener">GitHub Repo</a>
        <a class="pill pill-teal" style="text-decoration:none;" href="https://github.com/sanh2o/margagrid/blob/main/CONSTITUTION.md" target="_blank" rel="noopener">Constitution</a>
        <a class="pill pill-sage" style="text-decoration:none;" href="https://github.com/sanh2o/margagrid/blob/main/docs/SPINE_CONTRACT.md" target="_blank" rel="noopener">Spine Contract</a>
      </div>
    </div>
  </header>

  <main class="container">
    <div id="sim-load-err" class="banner banner-terra hidden" role="alert"></div>

    <section id="tab-simulator" class="panel active">
      <div class="editorial-head">
        <span class="kicker">168 CALIBRATED SCENARIOS · NORTH AMERICA · EUROPE · SINGAPORE</span>
        <h2>Today vs. Future Self-Driving &amp; Long-Life EV Scenarios</h2>
        <p>Every slider step, vehicle class, and dollar metric is anchored to OpenStreetMap corridor geometry and public counts/mix baselines (UK DfT AADF in London, NYC DOT counts in New York, LTA baselines in Singapore). Compare <strong>90% practical AV</strong> (with 10% residual human/2-wheeler friction) against <strong>100% theoretical ideal</strong>, and see how pooling + 850k-km cheap EVs multiply same-dollar person-km extraction.</p>
      </div>

      <div id="playable-sim-root">
        <article class="card"><p class="muted">Loading calibrated 3-city simulator data…</p></article>
      </div>

      <article class="card" style="margin-top:16px;">
        <h3 style="margin-top:0;">3-City Summary: Current (0%) vs. 90% Practical New-Rules + Long-Life EV vs. 100% Ideal</h3>
        <div id="public-3city-summary" class="table-wrap"><p class="muted">Loading summary table…</p></div>
      </article>
    </section>
  </main>

  <footer class="footer">
    <span>MargaGrid · Research &amp; open geospatial benchmarking only · © OpenStreetMap contributors (ODbL 1.0), UK DfT OGL v3.0, NYC Open Data, Singapore LTA</span>
    <a href="https://github.com/sanh2o/margagrid" target="_blank" rel="noopener">sanh2o/margagrid</a>
  </footer>

  <script src="./simulator.js"></script>
  <script>
    (function () {
      "use strict";
      function esc(v) {
        return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
      }
      function fmt(n) { return Number(n || 0).toLocaleString("en-US"); }
      function renderSummaryTable(res) {
        var box = document.getElementById("public-3city-summary");
        if (!box || !res || !res.metro_summaries) return;
        var rows = res.metro_summaries.map(function (m) {
          var s0 = m.scen_0_baseline || {};
          var s90L = m.scen_90_legacy_solo_current_ev || {};
          var s90 = m.scen_90_new_rules_long_life_ev || {};
          var s100 = m.scen_100_new_rules_long_life_ev || {};
          return "<tr>" +
            "<td><strong>" + esc(m.city_name) + "</strong><div class='muted mono'>" + esc(m.region_label) + "</div></td>" +
            "<td class='mono'>" + fmt(m.corridor_count) + " (" + fmt(m.corridor_total_km) + " km)</td>" +
            "<td class='mono'>" + esc(m.baseline_peak_speed_kph) + " km/h · $" + esc(s0.baseline_cost_per_pax_km_usd) + "/pax-km</td>" +
            "<td class='mono'>" + esc(s90L.person_capacity_multiplier) + "× (" + (s90L.vehicles_needed_delta_pct >= 0 ? "+" : "") + esc(s90L.vehicles_needed_delta_pct) + "% veh)</td>" +
            "<td class='mono'><strong>" + esc(s90.person_capacity_multiplier) + "×</strong> (" + esc(s90.vehicles_needed_delta_pct) + "% veh)</td>" +
            "<td class='mono'>" + esc(s90.fleet_active_hours_per_day) + " h/d</td>" +
            "<td class='mono'><strong>+" + esc(s90.median_person_km_gain_pct) + "%</strong></td>" +
            "<td class='mono'><strong>$" + esc(s90.scenario_cost_per_pax_km_usd) + "</strong> (" + esc(s90.same_dollar_person_km_multiplier) + "×/$)</td>" +
            "<td class='mono'>" + esc(s100.person_capacity_multiplier) + "× (-" + esc(m.human_friction_cap_gap_90_vs_100_pct) + "% @ 90%)</td>" +
          "</tr>";
        }).join("");
        box.innerHTML = "<table><thead><tr><th>City</th><th>Corridors</th><th>0% Baseline</th><th>90% Legacy Solo AV</th><th>90% New Rules + Long EV</th><th>Fleet Active</th><th>Median Pax-km</th><th>$/Pax-km · Same-$</th><th>100% Ideal (Gap)</th></tr></thead><tbody>" + rows + "</tbody></table>";
      }
      fetch("./data/urban_av_sim_v2_results.json")
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
        .then(function (data) {
          if (window.MargaGridSimulator) {
            window.MargaGridSimulator.mount(data);
            window.MargaGridSimulator.setVisible(true);
          }
          renderSummaryTable(data);
        })
        .catch(function (err) {
          var el = document.getElementById("sim-load-err");
          if (el) { el.textContent = "Failed to load simulator data: " + err.message; el.classList.remove("hidden"); }
        });
    })();
  </script>
</body>
</html>
"""


def _sanitize_text(text: str) -> str:
    out = text
    for pat, repl in SANITIZE_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _copy_sanitized_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() in {
        ".py", ".js", ".html", ".css", ".md", ".json", ".yaml", ".yml", ".toml", ".sh", ".txt", ""
    }:
        txt = src.read_text(encoding="utf-8", errors="replace")
        dst.write_text(_sanitize_text(txt), encoding="utf-8")
        shutil.copymode(src, dst)
    else:
        shutil.copy2(src, dst)


def stage_public_repo(stage_dir: Path) -> dict[str, Any]:
    main_dir = get_project_main_dir()
    silo_dir = load_policy(main_dir / "config" / "silo_policy.yaml").local_silo_dir

    if stage_dir.exists():
        # Preserve existing .git directory when refreshing an already-published staged repo
        for child in list(stage_dir.iterdir()):
            if child.name == ".git":
                continue
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    else:
        stage_dir.mkdir(parents=True, exist_ok=True)

    # Required top-level files
    (stage_dir / "README.md").write_text(PUBLIC_README.strip() + "\n", encoding="utf-8")
    (stage_dir / "LICENSE").write_text(MIT_LICENSE.strip() + "\n", encoding="utf-8")
    _copy_sanitized_file(main_dir / ".gitignore", stage_dir / ".gitignore")
    _copy_sanitized_file(main_dir / "pyproject.toml", stage_dir / "pyproject.toml")

    for doc in ("CONSTITUTION.md", "PROJECT_SPEC.md", "IDEAS_BACKLOG.md", "DECISIONS.md"):
        if (main_dir / doc).exists():
            _copy_sanitized_file(main_dir / doc, stage_dir / doc)

    # Copy sanitized source, docs, data_audit, config, web, scripts, tests
    # Strictly exclude unapproved film assets (web/film, scripts/film, tests/test_film.py)
    # and unrevised paper drafts (web/paper).
    copy_dirs = ("src", "docs", "data_audit", "config", "web", "scripts", "tests")
    skip_rel_prefixes = (
        Path("web/film"),
        Path("web/paper"),
        Path("scripts/film"),
        Path("tests/test_film.py"),
    )
    for rel_dir in copy_dirs:
        src_root = main_dir / rel_dir
        if not src_root.exists():
            continue
        for p in sorted(src_root.rglob("*")):
            if p.is_dir() or p.is_symlink():
                continue
            if any(part in {"__pycache__", ".pytest_cache", "margagrid.egg-info"} for part in p.parts):
                continue
            if p.suffix.lower() in {".pyc", ".log", ".pid", ".parquet", ".pbf", ".zip", ".csv"}:
                continue
            rel = p.relative_to(main_dir)
            if any(rel == sp or sp in rel.parents for sp in skip_rel_prefixes):
                continue
            _copy_sanitized_file(p, stage_dir / rel)

    # Export lightweight sanitized aggregate demo JSON (zero local paths, < 100 KB)
    examples_dir = stage_dir / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)
    bench_p = silo_dir / "analytics" / "benchmarks.json"
    if bench_p.exists():
        b = json.loads(bench_p.read_text(encoding="utf-8"))
        demo = {
            "generated_at": b.get("generated_at"),
            "regional_scarcity": b.get("regional_scarcity", []),
            "data_scarcity_tax": b.get("data_scarcity_tax", {}),
            "us_body_type_lethality": b.get("us_body_type_lethality", []),
            "uk_vru_lethality": b.get("uk_vru_lethality", []),
            "snapped_city_profiles_summary": [
                {
                    "spine_id": s.get("spine_id"),
                    "row_count": s.get("row_count"),
                    "matched_pct": s.get("matched_pct"),
                    "median_snap_dist_m": s.get("median_snap_dist_m"),
                    "within_30m_signal_pct": s.get("within_30m_signal_pct"),
                }
                for s in b.get("snapped_city_profiles", [])
            ],
            "multimodal_freight": b.get("multimodal_freight", {}),
            "global_road_safety": b.get("global_road_safety", {}),
        }
        (examples_dir / "sample_benchmarks_summary.json").write_text(
            _sanitize_text(json.dumps(demo, indent=2) + "\n"), encoding="utf-8"
        )

    # Standalone static GitHub Pages bundle (site/) + Actions deploy workflow
    wf_dir = stage_dir / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    (wf_dir / "pages.yml").write_text(PAGES_WORKFLOW_YML.lstrip(), encoding="utf-8")

    site_dir = stage_dir / "site"
    site_data_dir = site_dir / "data"
    site_data_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")
    (site_dir / "index.html").write_text(PUBLIC_SIM_INDEX_HTML.lstrip(), encoding="utf-8")
    _copy_sanitized_file(main_dir / "web" / "styles.css", site_dir / "styles.css")
    _copy_sanitized_file(main_dir / "web" / "simulator.js", site_dir / "simulator.js")
    av_res_p = silo_dir / "lenses" / "urban_av_sim_v2" / "results.json"
    if av_res_p.exists():
        (site_data_dir / "urban_av_sim_v2_results.json").write_text(
            _sanitize_text(av_res_p.read_text(encoding="utf-8")), encoding="utf-8"
        )

    # Compute total staged size & file count (excluding .git)
    files = [
        p for p in stage_dir.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(stage_dir).parts
    ]
    total_bytes = sum(p.stat().st_size for p in files)
    return {
        "stage_dir": str(stage_dir),
        "file_count": len(files),
        "total_kb": round(total_bytes / 1024.0, 1),
        "under_15mb_cap": total_bytes < 15 * 1024 * 1024,
    }


def main() -> int:
    stage_dir = Path("../Meta/github_staging/margagrid")
    info = stage_public_repo(stage_dir)
    print(f"[STAGED] {info}")
    checker = Path("../Meta/scripts/github_check.py")
    if checker.exists():
        res = subprocess.run([sys.executable, str(checker), str(stage_dir)], text=True, capture_output=True)
        print(res.stdout.strip())
        if res.stderr.strip():
            print(res.stderr.strip(), file=sys.stderr)
        return res.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
