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
Licence Ouverte v2.0, Datenlizenz Deutschland Namensnennung 2.0, and OpenML
freMTPL2 CC0). No upstream raw data files are redistributed in this repository.
"""

PUBLIC_README = """# MargaGrid

> **Research & open geospatial benchmarking framework only.** Not an operational traffic-control, safety-engineering, or insurance-underwriting/ratemaking advisory tool.

**MargaGrid** (Sanskrit *mārga* = road/corridor + *Grid* = open geospatial & simulation lattice) is a reproducible, continental-scale **Open Geospatial Spine (Layer 0)**, **Empirical Mobility/Crash/Actuarial Reality Ledger (Layer 1)**, and **WIP-Capped Deterministic Simulation & Statistical Lens Suite (Layer 2/3)** built over OpenStreetMap and open public government/actuarial datasets across North America, Western Europe, India, and Singapore.

## Architecture (Strict One-Way DAG)

1. **Layer 0 — Open Geospatial Spine (`src/margagrid/osm_compiler.py`, `docs/SPINE_CONTRACT.md`):**
   - Streams OpenStreetMap `.osm.pbf` extracts via `pyosmium` C++ `KeyFilter` into ZSTD-compressed GeoParquet (`edges.parquet`, `controls.parquet`, `signals.parquet`, `manifest.json`) indexed on canonical `edge_id`, `node_id`, and `h3_r8`.
   - Enforces the **Epistemic Triad (`MEASURED` / `ESTIMATED` / `ASSUMED` / `MISSING_IDEAL`)**: every physical road attribute carries an explicit `*_truth` column separating measured OSM tags from road-class defaults.
2. **Layer 1 — Empirical Reality & Public Actuarial Ledger (`crash_ingest.py`, `insurance_ingest.py`, `snapping.py`):**
   - Compiles open crash, traffic exposure, vehicle-mix, casualty, and public actuarial/valuation feeds into canonical ZSTD Parquet tables.
   - Vectorized GEOS C++ `STRtree` point-to-edge & traffic-signal snapping (`snapping.py`) attaches crash points and count stations directly to Layer-0 `edge_id` and `controls.parquet` nodes with sub-meter to few-meter median snap accuracy.
   - Quantifies the **Empirical Data-Scarcity Tax** (Constitution Art. 3): comparing road-km proxy rankings against measured traffic volume exposure (UK DfT AADF in London, NYC DOT Automated Counts in NYC) reveals a **90–100% Top-10 false-positive tax** when exposure denominators are missing.
3. **Layer 2/3 — Canonical Metro Packs & WIP-Capped Intelligence Lenses (`metro_packs.py`, `lenses/`):**
   - **Lens #1 (`urban_av_sim_v2`):** Deterministic BPR + V2I signal delay + nonlinear $p^2$ AV platooning + curb-bay + induced-demand counterfactual solver calibrated on canonical Metro Packs (explicitly separating `MEASURED` Layer-0/1 geometry from `ASSUMED` policy levers).
   - **Lens #2 (`actuarial_gap_lab`):** Strictly public-data (Constitution Art. 9) Hauer power-law SPF Poisson ridge-IRLS GLM + 5-fold CV + 90% split-conformal prediction intervals + adjacent H3-r8 cross-border permutation audit + UK DfT `RAS4001` GBP crash valuation + OpenML `freMTPL2` (CC0, 678k policies) frequency × severity benchmark + US BLS/FRED & UK ONS motor insurance inflation ledger.
4. **Gate G5 — Multimodal & Freight Expansion (`multimodal_compiler.py`, `freight_ingest.py`, `g5_pipeline.py`):**
   - Single-pass C++ `KeyFilter` extraction of rail, freight yards, ports, ferry terminals, airports, and logistics hubs onto canonical `h3_r8` keys (`SPINE_CONTRACT.md` v1.1).
   - Open Layer-1 freight & intermodal reality ledger: US BTS/FRED 6-series monthly intermodal indices, US BTS Land Port-of-Entry truck/rail crossings (`keg4-3bc2`), World Bank 8-country port TEU / rail / air freight benchmarks, and rail-road level-crossing conflict analytics.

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
- **Canada:** City of Toronto Open Data (Toronto Police Service KSI) — Open Government Licence – Toronto.
- **Europe:** Open Data BCN (Guàrdia Urbana Barcelona, CC-BY 4.0); France ONISR BAAC / `data.gouv.fr` (Licence Ouverte v2.0); Germany Statistische Ämter Unfallatlas (Datenlizenz Deutschland – Namensnennung 2.0); OpenML `freMTPL2freq` (ID 41214) & `freMTPL2sev` (ID 41215) (CC0 Public Domain).
- **Multimodal & Global Freight:** US Bureau of Transportation Statistics Border Crossing Data & Freight TSI (Public Domain); World Bank Open Data WDI (`IS.SHP.GOOD.TU`, `IS.RRS.GOOD.MT.K6`, `IS.AIR.GOOD.MT.K1`, CC-BY 4.0).

## License

Code is released under the [MIT License](LICENSE).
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
    copy_dirs = ("src", "docs", "data_audit", "config", "web", "scripts", "tests")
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
        }
        (examples_dir / "sample_benchmarks_summary.json").write_text(
            _sanitize_text(json.dumps(demo, indent=2) + "\n"), encoding="utf-8"
        )

    # Compute total staged size & file count
    files = [p for p in stage_dir.rglob("*") if p.is_file()]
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
