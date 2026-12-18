# MargaGrid — Project Specification

> Research and open geospatial benchmarking system only. Not an operational traffic-control, safety-engineering, or insurance-underwriting advisory tool.

## 1. Mission & Geographic Scope
**MargaGrid** builds a reproducible, continental-scale **Open Geospatial Spine** and **Empirical Reality Ledger** over OpenStreetMap and open public datasets across:
- **North America:** United States & Canada
- **Western Europe:** UK, Ireland, France, Germany, Netherlands, Belgium, Switzerland, Austria, Spain, Portugal, Italy, Nordics
- **India:** National spine + priority metro corridors
- **High-Data Benchmark Flagships:** Singapore and selected global cities

## 2. Four-Layer Architecture (Strict One-Way DAG)
```
Layer 3: Observatories & Public Repos   (WIP Cap: 2 active lenses)
         ├── UrbanAVSim v2 (semantic zoom + calibrated traffic + AV economics)
         ├── RoadRisk Atlas (exposure-normalized crash hotspots & geometry audit)
         ├── Actuarial & Insurance Gap Lab (physical risk vs. public tariff residuals)
         └── [Locked until G4] Freight / Multimodal / Port-Rail-Warehouse
                      ▲
Layer 2: Deterministic Solvers & Models
         ├── Micro/Meso IDM Traffic Engine (plus optional SUMO cross-check)
         ├── Exposure & Crash-Risk Models (GLM / Negative Binomial / GBDT + Conformal UQ)
         └── Rate Decomposition & Boundary-Cliff Auditor (Tweedie GLM / spatial residuals)
                      ▲
Layer 1: Empirical Reality Ledger       (${MARGADATA_DIR}/reality/)
         ├── Unified Crash Ledger (US FARS, US CRSS, UK STATS19, city feeds)
         ├── Traffic Exposure & Speed Truth (AADT, loops, CMP, TLC/TNP)
         ├── Vehicle Fleet Mix & Energy/Tariff Baselines
         └── Public Insurance Rate & Regulatory Filings
                      ▲
Layer 0: Open Geospatial Spine          (${MARGADATA_DIR}/spine/)
         └── OSM multimodal ways + signals + H3 r8 + admin boundaries + GTFS/DEM context
```

## 3. Three-Tier Storage Architecture
- **Tier 0 — Local Hot Silo (`${MARGADATA_DIR}/`, cap `25.0 GB`):** ZSTD-compressed GeoParquet/Parquet (`spine/`, `reality/`, `metros/`) + read-only symlinks (`links/`) + ephemeral `_scratch/` (cap `6.0 GB`, purged post-build).
- **Tier 1 — Cloud Data Lake (`gdrive:margagrid-lake/`, ~18.9 TiB free):** Immutable raw `.osm.pbf`, NHTSA ZIPs, DfT CSVs, Overture snapshots, and heavy simulation runs (`runs/`).
- **Tier 2 — On-Demand Upstream:** DuckDB `httpfs` bbox range queries (Overture buildings/places), high-res LiDAR/DEM tiles per metro, and streaming monthly trip aggregations.

## 4. Gate Cadence
- **Gate G0 (Current — Kickstart):** Project scaffold, `CONSTITUTION.md`, `margactl` harness + policy guards, bare-essentials ingestion (`Singapore`, `San Francisco`, `Greater London` OSM spines + `US FARS 2024`, `US CRSS 2024`, `UK STATS19 2024` crash datasets + read-only India OSM link), Drive archival, DuckDB spatial-join validation, and Meta registration.
- **Gate G1 — Layer 0 Spine Pilot:** 4-geography `PBF -> GeoParquet -> Drive -> purge` pipeline (Singapore, India from `india-261115.osm.pbf`, 2 NA states/provinces, UK) + Metro Packs + `data_audit/*.yaml`.
- **Gate G2 — Layer 1 Reality Ledger:** Multi-year crash snapping to `edge_id`/`h3_r8`, traffic exposure integration, vehicle-mix tables, and empirical Data-Scarcity Tax report.
- **Gate G3 — First 2 Intelligence Lenses:** Unify `UrbanAVSim v2` and launch `Actuarial & Insurance Gap Lab` under WIP cap = 2.
- **Gate G4 — Continental Scale-Out & First GitHub Releases:** Batch compile US, Canada, Western Europe, India; stage clean public GitHub repos.
- **Gate G5+ — Multimodal & Freight Expansion:** Rail, ports, air cargo, intermodal corridors (locked until G4 passes).
