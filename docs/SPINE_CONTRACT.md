# MargaGrid Layer-0 OSM Spine — Read-Only Consumer Contract

**Contract Version:** `1.1` (`2026-12-18`)  
**Owner:** `MargaGrid` (`./main`)  
**Data Roots:** `${MARGADATA_DIR}/spine/<region_id>/` (road spines) and `${MARGADATA_DIR}/multimodal/<region_id>/` (Gate G5 rail/port/air/logistics spines) — strictly read-only to external consumers

## Purpose

Provide a minimal, zero-coupling file contract so sibling projects (such as `GlobalFloodBench` for flood-exposure road vulnerability or `IndiaGeoHarness` for corridor overlays) can optionally read compiled OSM road spines directly via DuckDB/Parquet **without** importing `margagrid` packages, adding cross-repo dependencies, or modifying `MargaGrid` or consumer architectures.

## Layout & Files

Each compiled `<region_id>` directory under `${MARGADATA_DIR}/spine/` contains four atomically written ZSTD-compressed Parquet / JSON files:

| File | Granularity | CRS | Key Columns |
|---|---|---|---|
| `edges.parquet` | Directed/segmented OSM way edges | `EPSG:4326` (WGS84 `lat`/`lon`) | `edge_id` (`VARCHAR`), `region_id`, `way_id` (`BIGINT`), `from_node`, `to_node`, `highway_class`, `is_drivable` (`BOOLEAN`), `is_highway` (`BOOLEAN`), `is_private` (`BOOLEAN`), `length_m` (`DOUBLE`), `mid_lat`, `mid_lon`, `start_lat`, `start_lon`, `end_lat`, `end_lon`, `h3_r8` (`VARCHAR`), `lanes` (`INTEGER`), `lanes_truth` (`MEASURED`/`ESTIMATED`), `maxspeed_kph` (`INTEGER`), `maxspeed_truth`, `bridge` (`BOOLEAN`), `tunnel` (`BOOLEAN`), `surface`, `name`, `ref`, `truth_tag` |
| `controls.parquet` | OSM traffic-control nodes | `EPSG:4326` | `region_id`, `node_id` (`BIGINT`), `control_type` (`traffic_signals`, `crossing`, `level_crossing`, `traffic_calming`, `speed_camera`, `traffic_sign`), `lat`, `lon`, `h3_r8`, `truth_tag` |
| `signals.parquet` | Traffic-signal subset | `EPSG:4326` | `region_id`, `node_id`, `lat`, `lon`, `h3_r8`, `crossing`, `truth_tag` |
| `manifest.json` | Provenance & coverage | `EPSG:4326` `[min_lat, min_lon, max_lat, max_lon]` | `region_id`, `source_pbf`, `source_sha256`, `edge_count`, `drivable_edge_count`, `total_road_km`, `bbox`, `epistemic_coverage`, `built_at` |

## Currently Available Regions (`19` Spines as of `2026-12-17`)

- **India (9):** `india_mumbai`, `india_bengaluru`, `india_delhi_ncr`, `india_chennai`, `india_hyderabad`, `india_pune`, `india_kolkata`, `india_ahmedabad`, `india_nh_backbone`
- **North America (5):** `san_francisco`, `new_york`, `chicago`, `toronto`, `vancouver`
- **Europe (4):** `greater_london`, `barcelona`, `paris`, `berlin`
- **Asia-Pacific (1):** `singapore`

## Consumer Rules (Zero Coupling)

1. **Read-only only:** Never write, rename, or lock files under `${MARGADATA_DIR}/`.
2. **Epistemic discipline:** Respect `lanes_truth` and `maxspeed_truth` (`MEASURED` vs `ESTIMATED`) — never present inferred road-class defaults as measured attributes.
3. **Graceful fallback:** Treat `${MARGADATA_DIR}/spine/<region_id>/edges.parquet` as an optional local acceleration layer; check `Path.is_file()` before querying so consumer repos remain standalone on any machine.
4. **Minimal DuckDB example:**
   ```sql
   SELECT edge_id, highway_class, length_m, mid_lat, mid_lon, h3_r8, bridge, tunnel
   FROM read_parquet('${MARGADATA_DIR}/spine/india_mumbai/edges.parquet')
   WHERE is_drivable = TRUE AND is_private = FALSE;
   ```

## Gate G5 Multimodal Layer (`${MARGADATA_DIR}/multimodal/<region_id>/`)

Optional read-only rail, port, aeroway, and intermodal hub Parquets for `india_national`, `singapore`, `greater_london`, `new_york`, `chicago`, `toronto`, and `vancouver`:

| File | Granularity | Key Columns |
|---|---|---|
| `rail_edges.parquet` | OSM railway ways (`rail`, `freight`, `subway`, `light_rail`, `tram`, `narrow_gauge`) | `rail_edge_id`, `region_id`, `way_id`, `railway_class`, `usage`, `service`, `is_freight_candidate`, `electrified`, `gauge_mm`, `maxspeed_kph`, `bridge`, `tunnel`, `length_m`, `mid_lat`, `mid_lon`, `h3_r8`, `name`, `operator`, `truth_tag` |
| `hubs.parquet` | Intermodal transfer & freight hubs | `hub_id`, `region_id`, `hub_type` (`rail_station`, `rail_freight_yard`, `port_terminal`, `ferry_terminal`, `airport_aerodrome`, `air_cargo_terminal`, `logistics_warehouse`), `mode`, `name`, `iata`, `operator`, `cargo`, `lat`, `lon`, `h3_r8`, `truth_tag` |
| `manifest.json` | Provenance & coverage | `region_id`, `total_rail_km`, `freight_candidate_rail_km`, `electrified_rail_pct`, `hub_count`, `hub_type_counts`, `built_at` |
