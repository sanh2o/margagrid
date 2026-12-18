# MargaGrid — Ideas Backlog (Parking Lot)

> **Rule (Constitution Art. 5):** No code may be written for any item here until an active WIP slot opens and the owner approves promoting it. New ideas go here as a 5-line hypothesis card.

## Parked Ideas

### 1. Actuarial Table & Territorial ZIP-Cliff Reverse Audit
- **Question:** How much of regional auto insurance rate variation (e.g., US ZIP/territory filings, Ontario FSA territories, India IRDAI TP classes) is explained by Layer-1 physical road geometry, speed exposure, and crash severity vs. residual spatial boundary cliffs?
- **Required Layer-0/1 data:** Layer-0 OSM spine + H3-r8, Layer-1 FARS/CRSS + state crash feeds + AADT exposure + public state regulatory rate filings (CA/NY/TX/ON/UK/IRDAI).
- **Validation metric:** Out-of-sample Tweedie deviance explained ($D^2$), territory boundary residual discontinuity ($p < 0.01$), conformal prediction interval coverage (90%).
- **Compute / Disk estimate:** ~1.5 GB Parquet, CPU-only (`statsmodels`/`lightgbm`), < 15 min per state.
- **Target Gate:** Gate G3 (candidate for Intelligence Lens #2).

### 2. UrbanAVSim v2 — Semantic-Zoom Unification & Calibrated Crash Counterfactuals
- **Question:** When migrating `UrbanAVSim`, `midtown/`, and `birds-descent/` onto canonical Layer-0 MargaGrid Metro Packs, what speed, throughput, and crash-conflict shifts emerge under L4 penetration and curb-bay policies across SF, Midtown NYC, London, Singapore, and Bengaluru?
- **Required Layer-0/1 data:** Layer-0 Metro Packs (all ways including car-free streets + deduplicated signals), Layer-1 hourly demand profiles + observed CMP/LTA/TfL speeds + crash hotspots.
- **Validation metric:** Simulated vs. measured AM/PM arterial speed MAE (`< 15%`) and signalized queue discharge calibration.
- **Compute / Disk estimate:** ~2 GB Metro Packs + PMTiles; 6-worker `nice -n 15` response surface sweeps (~30–60 min/city).
- **Target Gate:** Gate G3 (candidate for Intelligence Lens #1).

### 3. Fleet Vehicle-Mix & Mass/Height Lethality Gradient
- **Question:** Using CRSS/FARS `BODY_TYP` + `MOD_YEAR` + `VPICMAKE` and UK/EU/India fleet registries, how does shifting vehicle mass/front-end mix (SUV/pickup share vs. compact/2-wheeler/bus/AV pod) shift pedestrian and vulnerable-road-user fatality risk per VKT?
- **Required Layer-0/1 data:** `us_fars_*_vehicles.parquet`, `us_crss_*_vehicles.parquet` (with survey weights), UK DfT vehicle tables, India VAHAN/MoRTH shares.
- **Validation metric:** Survey-weighted odds ratios with bootstrap/jackknife CIs; cross-year out-of-sample calibration (2019–2023 -> 2024).
- **Compute / Disk estimate:** < 500 MB Parquet, < 5 min CPU.
- **Target Gate:** Gate G2/G3.

### 4. Multimodal Logistics Spine (Freight Corridors, Rail Intermodal, Ports & Air Cargo)
- **Question:** Where do port/rail/highway bottlenecks interact with urban congestion and crash/insurance risk across North America, Western Europe, and India?
- **Required Layer-0/1 data:** OSM rail/port/aeroway layers, US FAF5 / BTS freight flows, Canada StatCan/NRCan (bridge to `CanadaLogisticsSim`), India rail/NH spine (`IndiaGeoHarness`).
- **Validation metric:** Intermodal corridor travel-time and drayage delay validation against BTS/port dwell benchmarks.
- **Compute / Disk estimate:** ~4–6 GB Parquet, Valhalla/OSRM Docker routing on demand.
- **Target Gate:** Gate G5+ (locked until G4 passes).

### 5. Weather-Crash Interaction & Surface Hazard Elasticity
- **Question:** How strongly do hourly precipitation, visibility, and freeze/thaw cycles amplify crash frequency per vehicle-hour across temperate (London/NYC) vs. monsoon (Mumbai/Singapore) networks?
- **Required Layer-0/1 data:** Layer-1 timestamped crashes + on-demand Open-Meteo / NOAA ISD hourly weather matched on `(h3_r8, hour)`.
- **Validation metric:** Case-crossover / Poisson fixed-effects incidence rate ratios (IRR) with weather-regime stratification.
- **Compute / Disk estimate:** ~1 GB weather cache, < 10 min CPU.
- **Target Gate:** Gate G4.
