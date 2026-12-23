# MargaGrid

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
