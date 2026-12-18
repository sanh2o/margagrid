# MargaGrid Constitution

These 10 articles are non-negotiable engineering, scientific, and operational laws for **MargaGrid** and every downstream lens built on top of it.

## Article 1 — One Spine, Many Lenses
Never fork the road network, node topology, or spatial index for a single study. Every downstream lens (traffic simulation, crash risk, vehicle mix, insurance/actuarial residuals, and future multimodal freight) MUST attach strictly through canonical Layer-0 keys: `edge_id`, `node_id`, `h3_r8`, or `admin_id`.

## Article 2 — Mandatory Epistemic Triad (`HAVE / ESTIMATED / WOULD-LOVE-TO-HAVE`)
Every layer, column, calibration target, and UI metric must cleanly separate what is directly observed, what is estimated, and what ideal signal is missing:
- **Have (`MEASURED`):** Observed directly in an open source or explicit OSM tag (e.g., explicit `maxspeed`, explicit `lanes`, `lit`, `access=private`, mapped `stop`/`give_way`/`traffic_signals`/`crossing`/`speed_camera` controls, geocoded crash), backed by source URL, fetch date, and SHA-256 hash in `SOURCES.lock.yaml`.
- **Estimating (`ESTIMATED`):** Filled by documented rule, proxy, or jurisdictional default (e.g., road-class default `maxspeed` or `lanes` when OSM omits them; `events_per_road_km` proxy when AADT is missing). Every defaulted physical attribute MUST carry a sibling `*_truth` column (`MEASURED` vs `ESTIMATED`) so cross-city comparisons report the exact measured share.
- **Scenario Lever (`ASSUMED`):** Policy or future-fleet lever (e.g., AV headway, penetration rate), visually badged in every report and UI.
- **Would-Love-to-Have (`MISSING_IDEAL`):** Explicitly recorded per-region and per-lens ideal inputs that materially govern physics or risk (e.g., adaptive signal phase splits, link-level hourly AADT, 1m road slope/grade, curb double-parking telemetry, pedestrian crossing counts, point-level crash coordinates where absent).

## Article 3 — Exposure Before Hotspots
Raw crash counts may NEVER be presented as "risk" or "danger" without an explicit exposure denominator (VKT, AADT, lane-km, junction entries, or trip/population volume). When only a proxy denominator exists (e.g., road length or population), it must be tagged `ESTIMATED` and its bias documented.

## Article 4 — Data-Scarcity Ledger First
Before modeling any city, state, or country, generate `data_audit/<region>.yaml` scoring 8 dimensions (`available_high_res | available_coarse | proxy_only | missing | restricted`): OSM completeness, traffic counts, speed truth, crash geocoding, vehicle mix, transit GTFS, DEM/buildings, and insurance/tariff transparency.

## Article 5 — Strict WIP Cap & Idea Parking Lot
- Hard concurrency limits: **`MAX_ACTIVE_LENSES = 2`** and **`MAX_ACTIVE_REGIONS = 3`** in active development at any time.
- Any new idea must be logged first in `IDEAS_BACKLOG.md` as a structured 5-line hypothesis card (Question, Required Layer-0/1 data, Validation metric, Compute/Disk estimate, Target Gate). Zero code may be written for a parked idea until an active gate closes or an active slot is swapped out.

## Article 6 — Calibration-Before-Scaling Gate
Never batch-compile or simulate across 50 US states or Western Europe until a **1-city vertical slice** passes end-to-end ingestion, spatial snapping, calibration against observed truth, and honest residual reporting.

## Article 7 — Automated Compute & Storage Ceilings (Enforced by `margactl`)
- **Disk Floor Abort:** Every pipeline checks `/` free space before starting and aborts immediately if `< 115.0 GB` free (preserving a 15 GB buffer above `orch`'s 100 GB floor).
- **Local Silo Cap:** `margactl preflight` fails if `${MARGADATA_DIR}/` exceeds `25.0 GB` (expandable via `config/silo_policy.yaml` only after archiving legacy projects).
- **Scratch Cap:** Ephemeral `${MARGADATA_DIR}/_scratch/` is capped at `6.0 GB` and purged after every validated build.
- **CPU / RAM Etiquette:** Heavy batch jobs run under `nice -n 15 ionice -c 3`, capped at `<= 6` workers and `<= 32 GB` RAM; batches exceeding 10 minutes MUST emit resumable JSONL checkpoints.
- **Zero-LLM Core:** Zero LLM API calls inside data pipelines or physics/statistical simulations. Any optional regulatory-PDF extraction must follow `~/projects/Meta/LLM_DELEGATION.md`.

## Article 8 — Drive-First, Zero-Re-Scrape Hygiene
Every raw upstream file is SHA-256 hashed, logged in `SOURCES.lock.yaml`, and archived to `gdrive:margagrid-lake/raw/...`. Once the derived Tier-0 ZSTD Parquet validates and Drive archive byte-counts match, delete the local raw file immediately.

## Article 9 — Actuarial & Legal Safety Rail
Insurance and actuarial analyses use **strictly public, open regulatory and empirical data** (official crash records, public statutory/regulatory rate filings, census/geographic covariates). Zero proprietary insurer data, zero quote-portal scraping behind ToS/CAPTCHAs, zero PII, and every output carries a clear research-only, non-advisory disclaimer.

## Article 10 — GitHub-First Hygiene & Meta Alignment
Follow `~/projects/Meta/HANDSHAKE.md` and `~/projects/Meta/PUBLISHING_HANDSHAKE.md`. Every public GitHub export must pass `~/projects/Meta/scripts/github_check.py`, carry full OpenStreetMap ODbL and open-government attributions, keep Git repositories `< 15 MB` (code + schemas + tiny demo packs only), and require explicit owner approval in chat at every Gate.
