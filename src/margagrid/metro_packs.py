"""Gate G3 canonical Layer-0/1 Metro Pack builder.

Compiles unified, read-only Metro Packs under `${MARGADATA_DIR}/metros/<metro_id>/`
joining Layer-0 OSM spines (`edges.parquet`, `controls.parquet`, `signals.parquet`)
with Layer-1 snapped crashes and measured traffic exposure strictly on canonical
`edge_id` and `h3_r8` keys (Constitution Art. 1, 2, 3, 5).

Outputs per metro:
  - cells_h3.parquet   (H3-r8 analytical lattice: road geometry + controls + crashes + exposure + territory)
  - corridors.parquet  (named drivable arterial/collector corridors for Layer-2 solvers)
  - manifest.json      (provenance, epistemic coverage, and WIP metadata auto-discovered by dashboard)
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import shutil
from typing import Any

import duckdb

from margagrid.policy import load_policy
from margagrid.snapping import snap_crashes_to_spine

METRO_CONFIGS: dict[str, dict[str, Any]] = {
    "greater_london": {
        "title": "Greater London — Gold-Standard VKT & STATS19 Metro Pack",
        "country": "UK",
        "geography": "Western Europe",
        "crash_globs": ["uk_stats19_*_crashes.parquet"],
        "exposure_parquet": "uk_dft_aadf_exposure.parquet",
        "exposure_kind": "uk_dft_aadf",
        "territory_label": "London Local Authority (DfT AADF)",
        "default_speed_kph": 32.0,
    },
    "new_york": {
        "title": "New York City — Dense Grid, NYPD & NYC DOT Volume Metro Pack",
        "country": "US",
        "geography": "North America",
        "crash_globs": ["us_nyc_collisions_2023_2025_crashes.parquet"],
        "exposure_parquet": "us_nyc_dot_traffic_exposure.parquet",
        "exposure_kind": "nyc_dot_vol",
        "territory_label": "NYC Borough (NY DFS Rating Territory Proxy)",
        "default_speed_kph": 40.0,
    },
    "san_francisco": {
        "title": "San Francisco — UrbanAVSim Alignment & DataSF Injury Metro Pack",
        "country": "US",
        "geography": "North America",
        "crash_globs": ["us_sf_injury_2020_2025_crashes.parquet"],
        "exposure_parquet": None,
        "exposure_kind": "none",
        "territory_label": "San Francisco Core",
        "default_speed_kph": 40.0,
    },
    "singapore": {
        "title": "Singapore — High-Lane-Coverage City-State & ERP Metro Pack",
        "country": "SG",
        "geography": "Asia-Pacific",
        "crash_globs": [],
        "exposure_parquet": None,
        "exposure_kind": "none",
        "territory_label": "Singapore (City-State)",
        "default_speed_kph": 50.0,
    },
}

ACTIVE_G3_METROS: tuple[str, ...] = ("greater_london", "new_york", "singapore")


def build_metro_pack(
    metro_id: str,
    silo_dir: Path | None = None,
    force_resnap: bool = False,
) -> dict[str, Any]:
    """Build canonical H3-r8 lattice and named corridor tables for one Metro Pack."""
    if metro_id not in METRO_CONFIGS:
        raise ValueError(f"Unsupported metro_id '{metro_id}'; expected one of {sorted(METRO_CONFIGS)}")
    cfg = METRO_CONFIGS[metro_id]
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir

    spine_dir = silo_dir / "spine" / metro_id
    edges_p = spine_dir / "edges.parquet"
    controls_p = spine_dir / "controls.parquet"
    spine_manifest_p = spine_dir / "manifest.json"
    if not edges_p.exists() or not spine_manifest_p.exists():
        raise FileNotFoundError(f"Layer-0 spine missing for '{metro_id}'")
    spine_manifest = json.loads(spine_manifest_p.read_text(encoding="utf-8"))

    # Ensure Layer-1 snapped crashes exist for this metro
    crashes_dir = silo_dir / "reality" / "crashes"
    snapped_dir = silo_dir / "reality" / "snapped"
    snapped_pq = snapped_dir / f"{metro_id}_snapped_crashes.parquet"
    snapped_manifest_p = snapped_dir / f"{metro_id}_snapped_manifest.json"
    if force_resnap or not snapped_pq.exists():
        crash_files: list[Path] = []
        for pat in cfg["crash_globs"]:
            crash_files.extend(sorted(crashes_dir.glob(pat)))
        if crash_files:
            snap_crashes_to_spine(metro_id, crash_files, silo_dir=silo_dir)

    snapped_manifest = (
        json.loads(snapped_manifest_p.read_text(encoding="utf-8"))
        if snapped_manifest_p.exists()
        else {}
    )

    out_dir = silo_dir / "metros" / metro_id
    out_dir.mkdir(parents=True, exist_ok=True)
    cells_pq = out_dir / "cells_h3.parquet"
    corridors_pq = out_dir / "corridors.parquet"
    cells_tmp = out_dir / ".cells_h3.tmp.parquet"
    corridors_tmp = out_dir / ".corridors.tmp.parquet"

    con = duckdb.connect(database=":memory:")
    try:
        # Build exposure + territory CTE SQL per metro kind
        exp_file = (
            silo_dir / "reality" / "exposure" / cfg["exposure_parquet"]
            if cfg["exposure_parquet"]
            else None
        )
        has_exp = exp_file is not None and exp_file.exists()

        if cfg["exposure_kind"] == "uk_dft_aadf" and has_exp:
            exp_cte = f"""
            latest_aadf AS (
                SELECT a.*,
                       ROW_NUMBER() OVER (PARTITION BY a.count_point_id ORDER BY a.year DESC) AS rn
                FROM '{exp_file.as_posix()}' a
                WHERE a.has_valid_coords AND a.daily_vkt > 0
            ),
            cell_exp AS (
                SELECT h3_r8,
                       ROUND(SUM(daily_vkt), 2) AS measured_exposure_value,
                       ROUND(AVG(all_motor_vehicles), 1) AS measured_aadt,
                       COUNT(*) AS count_points,
                       ANY_VALUE(local_authority_name) AS territory_name,
                       'daily_vkt' AS exposure_unit,
                       'MEASURED' AS exposure_truth
                FROM latest_aadf
                WHERE rn = 1
                GROUP BY h3_r8
            )
            """
        elif cfg["exposure_kind"] == "nyc_dot_vol" and has_exp:
            nyc_raw_crash = crashes_dir / "us_nyc_collisions_2023_2025_crashes.parquet"
            boro_cte = (
                f"""
                nyc_boro AS (
                    SELECT h3_r8,
                           UPPER(MODE(NULLIF(TRIM(borough), ''))) AS crash_borough
                    FROM '{nyc_raw_crash.as_posix()}'
                    WHERE has_valid_coords
                    GROUP BY h3_r8
                ),
                """
                if nyc_raw_crash.exists()
                else "nyc_boro AS (SELECT CAST(NULL AS VARCHAR) AS h3_r8, CAST(NULL AS VARCHAR) AS crash_borough WHERE FALSE),"
            )
            exp_cte = f"""
            {boro_cte}
            raw_vol AS (
                SELECT h3_r8,
                       ROUND(AVG(daily_vol_measured), 2) AS measured_exposure_value,
                       ROUND(AVG(daily_vol_measured), 1) AS measured_aadt,
                       COUNT(DISTINCT segment_id) AS count_points,
                       UPPER(MODE(NULLIF(TRIM(borough), ''))) AS vol_borough
                FROM '{exp_file.as_posix()}'
                WHERE has_valid_coords AND daily_vol_measured >= 500.0
                GROUP BY h3_r8
            ),
            cell_exp AS (
                SELECT COALESCE(v.h3_r8, b.h3_r8) AS h3_r8,
                       v.measured_exposure_value,
                       v.measured_aadt,
                       COALESCE(v.count_points, 0) AS count_points,
                       COALESCE(NULLIF(v.vol_borough, ''), NULLIF(b.crash_borough, ''), 'NYC_UNASSIGNED') AS territory_name,
                       CASE WHEN v.measured_exposure_value IS NOT NULL THEN 'avg_seg_daily_vol' ELSE 'road_km_proxy' END AS exposure_unit,
                       CASE WHEN v.measured_exposure_value IS NOT NULL THEN 'MEASURED' ELSE 'ESTIMATED_PROXY' END AS exposure_truth
                FROM raw_vol v
                FULL OUTER JOIN nyc_boro b ON v.h3_r8 = b.h3_r8
            )
            """
        else:
            terr_sql = cfg["territory_label"].replace("'", "''")
            exp_cte = f"""
            cell_exp AS (
                SELECT CAST(NULL AS VARCHAR) AS h3_r8,
                       CAST(NULL AS DOUBLE) AS measured_exposure_value,
                       CAST(NULL AS DOUBLE) AS measured_aadt,
                       0 AS count_points,
                       '{terr_sql}' AS territory_name,
                       'road_km_proxy' AS exposure_unit,
                       'ESTIMATED_PROXY' AS exposure_truth
                WHERE FALSE
            )
            """

        ctrl_cte = (
            f"""
            cell_ctrl AS (
                SELECT h3_r8,
                       COUNT(*) AS control_count,
                       SUM(CASE WHEN control_type = 'traffic_signals' THEN 1 ELSE 0 END) AS signal_count,
                       SUM(CASE WHEN control_type = 'crossing' THEN 1 ELSE 0 END) AS crossing_count,
                       SUM(CASE WHEN control_type IN ('stop', 'give_way') THEN 1 ELSE 0 END) AS stop_yield_count,
                       SUM(CASE WHEN control_type = 'traffic_calming' THEN 1 ELSE 0 END) AS calming_count,
                       SUM(CASE WHEN control_type = 'speed_camera' THEN 1 ELSE 0 END) AS camera_count
                FROM '{controls_p.as_posix()}'
                GROUP BY h3_r8
            )
            """
            if controls_p.exists()
            else """
            cell_ctrl AS (
                SELECT CAST(NULL AS VARCHAR) AS h3_r8, 0 AS control_count, 0 AS signal_count,
                       0 AS crossing_count, 0 AS stop_yield_count, 0 AS calming_count, 0 AS camera_count
                WHERE FALSE
            )
            """
        )

        crash_cte = (
            f"""
            cell_crash AS (
                SELECT h3_r8,
                       COUNT(*) AS total_crashes,
                       COUNT(DISTINCT year) AS crash_years,
                       SUM(CASE WHEN severity = 'fatal' OR fatalities > 0 THEN 1 ELSE 0 END) AS fatal_crashes,
                       SUM(CASE WHEN severity IN ('fatal', 'serious') OR fatalities > 0 THEN 1 ELSE 0 END) AS ksi_or_severe_crashes,
                       SUM(COALESCE(casualties_or_injuries, 0)) AS casualties_or_injuries,
                       SUM(CASE WHEN within_30m_signal THEN 1 ELSE 0 END) AS crashes_within_30m_signal,
                       ROUND(AVG(snap_dist_m), 2) AS avg_snap_dist_m
                FROM '{snapped_pq.as_posix()}'
                WHERE edge_id IS NOT NULL
                GROUP BY h3_r8
            )
            """
            if snapped_pq.exists()
            else """
            cell_crash AS (
                SELECT CAST(NULL AS VARCHAR) AS h3_r8, 0 AS total_crashes, 0 AS crash_years,
                       0 AS fatal_crashes, 0 AS ksi_or_severe_crashes, 0 AS casualties_or_injuries,
                       0 AS crashes_within_30m_signal, CAST(NULL AS DOUBLE) AS avg_snap_dist_m
                WHERE FALSE
            )
            """
        )

        # 1. Compile canonical H3-r8 analytical lattice
        con.execute(
            f"""
            COPY (
                WITH cell_edges AS (
                    SELECT h3_r8,
                           COUNT(*) AS edge_count,
                           SUM(CASE WHEN is_drivable AND NOT is_private THEN 1 ELSE 0 END) AS drivable_edges,
                           ROUND(SUM(CASE WHEN is_drivable AND NOT is_private THEN length_m ELSE 0.0 END) / 1000.0, 3) AS drivable_road_km,
                           ROUND(SUM(length_m) / 1000.0, 3) AS total_road_km,
                           ROUND(AVG(mid_lat), 6) AS centroid_lat,
                           ROUND(AVG(mid_lon), 6) AS centroid_lon,
                           ROUND(SUM(CASE WHEN highway_class IN ('motorway', 'trunk', 'primary', 'secondary') AND is_drivable THEN length_m ELSE 0.0 END) / GREATEST(SUM(CASE WHEN is_drivable THEN length_m ELSE 0.0 END), 1.0), 4) AS arterial_length_share,
                           ROUND(AVG(CASE WHEN is_drivable THEN maxspeed_kph END), 2) AS mean_maxspeed_kph,
                           ROUND(AVG(CASE WHEN is_drivable THEN lanes END), 2) AS mean_lanes,
                           ROUND(AVG(CASE WHEN is_drivable AND maxspeed_truth = 'MEASURED' THEN 1.0 WHEN is_drivable THEN 0.0 END), 4) AS maxspeed_measured_share,
                           ROUND(AVG(CASE WHEN is_drivable AND lanes_truth = 'MEASURED' THEN 1.0 WHEN is_drivable THEN 0.0 END), 4) AS lanes_measured_share,
                           ROUND(AVG(CASE WHEN is_drivable AND lit = 'yes' THEN 1.0 WHEN is_drivable THEN 0.0 END), 4) AS lit_yes_share,
                           ROUND(AVG(CASE WHEN is_drivable AND (bridge OR tunnel) THEN 1.0 WHEN is_drivable THEN 0.0 END), 4) AS bridge_tunnel_share,
                           ROUND(AVG(CASE WHEN is_drivable AND oneway THEN 1.0 WHEN is_drivable THEN 0.0 END), 4) AS oneway_share,
                           ANY_VALUE(NULLIF(TRIM(name), '')) AS sample_road
                    FROM '{edges_p.as_posix()}'
                    GROUP BY h3_r8
                    HAVING SUM(CASE WHEN is_drivable AND NOT is_private THEN length_m ELSE 0.0 END) >= 100.0
                ),
                {ctrl_cte},
                {crash_cte},
                {exp_cte}
                SELECT
                    '{metro_id}' AS metro_id,
                    e.h3_r8,
                    e.centroid_lat,
                    e.centroid_lon,
                    COALESCE(e.sample_road, '(unnamed)') AS sample_road,
                    COALESCE(ex.territory_name, '{cfg["territory_label"]}') AS territory_name,
                    e.edge_count,
                    e.drivable_edges,
                    e.drivable_road_km,
                    e.total_road_km,
                    e.arterial_length_share,
                    COALESCE(e.mean_maxspeed_kph, {cfg["default_speed_kph"]}) AS mean_maxspeed_kph,
                    COALESCE(e.mean_lanes, 2.0) AS mean_lanes,
                    COALESCE(e.maxspeed_measured_share, 0.0) AS maxspeed_measured_share,
                    COALESCE(e.lanes_measured_share, 0.0) AS lanes_measured_share,
                    COALESCE(e.lit_yes_share, 0.0) AS lit_yes_share,
                    COALESCE(e.bridge_tunnel_share, 0.0) AS bridge_tunnel_share,
                    COALESCE(e.oneway_share, 0.0) AS oneway_share,
                    COALESCE(ct.control_count, 0) AS control_count,
                    COALESCE(ct.signal_count, 0) AS signal_count,
                    COALESCE(ct.crossing_count, 0) AS crossing_count,
                    COALESCE(ct.stop_yield_count, 0) AS stop_yield_count,
                    COALESCE(ct.calming_count, 0) AS calming_count,
                    ROUND(COALESCE(ct.signal_count, 0) / GREATEST(e.drivable_road_km, 0.1), 3) AS signals_per_road_km,
                    ROUND(COALESCE(ct.crossing_count, 0) / GREATEST(e.drivable_road_km, 0.1), 3) AS crossings_per_road_km,
                    ROUND(COALESCE(ct.calming_count, 0) / GREATEST(e.drivable_road_km, 0.1), 3) AS calming_per_road_km,
                    COALESCE(cr.total_crashes, 0) AS total_crashes,
                    COALESCE(cr.crash_years, 0) AS crash_years,
                    COALESCE(cr.fatal_crashes, 0) AS fatal_crashes,
                    COALESCE(cr.ksi_or_severe_crashes, 0) AS ksi_or_severe_crashes,
                    COALESCE(cr.casualties_or_injuries, 0) AS casualties_or_injuries,
                    COALESCE(cr.crashes_within_30m_signal, 0) AS crashes_within_30m_signal,
                    cr.avg_snap_dist_m,
                    ex.measured_exposure_value,
                    ex.measured_aadt,
                    COALESCE(ex.count_points, 0) AS exposure_count_points,
                    COALESCE(ex.exposure_unit, 'road_km_proxy') AS exposure_unit,
                    COALESCE(ex.exposure_truth, 'ESTIMATED_PROXY') AS exposure_truth,
                    ROUND(COALESCE(cr.total_crashes, 0) / GREATEST(e.drivable_road_km, 0.1), 3) AS crashes_per_road_km_proxy,
                    'MEASURED' AS geometry_truth
                FROM cell_edges e
                LEFT JOIN cell_ctrl ct ON e.h3_r8 = ct.h3_r8
                LEFT JOIN cell_crash cr ON e.h3_r8 = cr.h3_r8
                LEFT JOIN cell_exp ex ON e.h3_r8 = ex.h3_r8
            ) TO '{cells_tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        cells_tmp.replace(cells_pq)

        # 2. Compile canonical named corridors (arterials & collectors >= 0.8 km) for UrbanAVSim v2
        snapped_edge_cte = (
            f"""
            edge_cr AS (
                SELECT edge_id,
                       COUNT(*) AS crashes,
                       SUM(CASE WHEN severity IN ('fatal', 'serious') OR fatalities > 0 THEN 1 ELSE 0 END) AS ksi_or_fatal,
                       SUM(CASE WHEN within_30m_signal THEN 1 ELSE 0 END) AS signal_crashes
                FROM '{snapped_pq.as_posix()}'
                WHERE edge_id IS NOT NULL
                GROUP BY edge_id
            )
            """
            if snapped_pq.exists()
            else "edge_cr AS (SELECT CAST(NULL AS VARCHAR) AS edge_id, 0 AS crashes, 0 AS ksi_or_fatal, 0 AS signal_crashes WHERE FALSE)"
        )

        con.execute(
            f"""
            COPY (
                WITH {snapped_edge_cte},
                cell_sig AS (
                    SELECT h3_r8,
                           signals_per_road_km,
                           measured_aadt,
                           exposure_truth
                    FROM '{cells_pq.as_posix()}'
                ),
                named_edges AS (
                    SELECT
                        e.edge_id,
                        TRIM(e.name) AS corridor_name,
                        e.highway_class,
                        e.length_m / 1000.0 AS km,
                        e.lanes,
                        e.lanes_truth,
                        e.maxspeed_kph,
                        e.maxspeed_truth,
                        e.oneway,
                        e.bus_lanes,
                        e.cycleway,
                        e.h3_r8,
                        COALESCE(ec.crashes, 0) AS crashes,
                        COALESCE(ec.ksi_or_fatal, 0) AS ksi_or_fatal,
                        COALESCE(ec.signal_crashes, 0) AS signal_crashes,
                        COALESCE(cs.signals_per_road_km, 0.0) AS cell_signals_per_km,
                        cs.measured_aadt
                    FROM '{edges_p.as_posix()}' e
                    LEFT JOIN edge_cr ec ON e.edge_id = ec.edge_id
                    LEFT JOIN cell_sig cs ON e.h3_r8 = cs.h3_r8
                    WHERE e.is_drivable AND NOT e.is_private
                      AND e.name IS NOT NULL AND TRIM(e.name) <> ''
                      AND e.highway_class IN ('motorway', 'trunk', 'primary', 'secondary', 'tertiary')
                )
                SELECT
                    '{metro_id}' AS metro_id,
                    corridor_name,
                    MODE(highway_class) AS primary_class,
                    COUNT(*) AS edge_count,
                    COUNT(DISTINCT h3_r8) AS h3_cells,
                    ROUND(SUM(km), 3) AS total_km,
                    ROUND(AVG(lanes), 2) AS avg_lanes,
                    ROUND(AVG(maxspeed_kph), 1) AS free_flow_kph,
                    ROUND(100.0 * AVG(CASE WHEN maxspeed_truth = 'MEASURED' THEN 1.0 ELSE 0.0 END), 1) AS maxspeed_measured_pct,
                    ROUND(100.0 * AVG(CASE WHEN lanes_truth = 'MEASURED' THEN 1.0 ELSE 0.0 END), 1) AS lanes_measured_pct,
                    ROUND(AVG(cell_signals_per_km), 2) AS est_signals_per_km,
                    ROUND(100.0 * AVG(CASE WHEN bus_lanes IS NOT NULL AND bus_lanes <> '' THEN 1.0 ELSE 0.0 END), 1) AS bus_lane_pct,
                    ROUND(100.0 * AVG(CASE WHEN cycleway IS NOT NULL AND cycleway <> '' THEN 1.0 ELSE 0.0 END), 1) AS cycleway_pct,
                    SUM(crashes) AS snapped_crashes,
                    SUM(ksi_or_fatal) AS snapped_ksi_or_fatal,
                    SUM(signal_crashes) AS signal_crashes,
                    ROUND(SUM(crashes) / GREATEST(SUM(km), 0.2), 2) AS crashes_per_km,
                    ROUND(AVG(measured_aadt), 1) AS avg_measured_aadt,
                    CASE WHEN AVG(measured_aadt) IS NOT NULL THEN 'MEASURED' ELSE 'ESTIMATED_PROXY' END AS exposure_truth
                FROM named_edges
                GROUP BY corridor_name
                HAVING SUM(km) >= 0.8
                ORDER BY snapped_crashes DESC, total_km DESC
            ) TO '{corridors_tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        corridors_tmp.replace(corridors_pq)

        # Summary telemetry for manifest.json
        cell_stats = con.execute(
            f"""
            SELECT COUNT(*),
                   SUM(CASE WHEN exposure_truth = 'MEASURED' THEN 1 ELSE 0 END),
                   SUM(total_crashes),
                   ROUND(SUM(drivable_road_km), 2),
                   COUNT(DISTINCT territory_name),
                   ROUND(100.0 * AVG(maxspeed_measured_share), 1),
                   ROUND(100.0 * AVG(lanes_measured_share), 1)
            FROM '{cells_pq.as_posix()}'
            """
        ).fetchone()
        corr_stats = con.execute(
            f"""
            SELECT COUNT(*),
                   ROUND(SUM(total_km), 2),
                   SUM(CASE WHEN exposure_truth = 'MEASURED' THEN 1 ELSE 0 END)
            FROM '{corridors_pq.as_posix()}'
            """
        ).fetchone()
    finally:
        con.close()

    manifest = {
        "metro_id": metro_id,
        "title": cfg["title"],
        "country": cfg["country"],
        "geography": cfg["geography"],
        "gate": "G3",
        "spine_source_sha256": spine_manifest.get("source_sha256"),
        "h3_cell_count": int(cell_stats[0] or 0),
        "measured_exposure_cells": int(cell_stats[1] or 0),
        "snapped_crash_count": int(cell_stats[2] or 0),
        "drivable_road_km": float(cell_stats[3] or 0.0),
        "distinct_territories": int(cell_stats[4] or 0),
        "maxspeed_measured_pct": float(cell_stats[5] or 0.0),
        "lanes_measured_pct": float(cell_stats[6] or 0.0),
        "corridor_count": int(corr_stats[0] or 0),
        "corridor_total_km": float(corr_stats[1] or 0.0),
        "corridors_with_measured_aadt": int(corr_stats[2] or 0),
        "snapping_matched_pct": snapped_manifest.get("matched_pct"),
        "snapping_median_m": snapped_manifest.get("median_snap_dist_m"),
        "exposure_truth": "MEASURED" if int(cell_stats[1] or 0) > 0 else "ESTIMATED_PROXY",
        "files": {
            "cells_h3": str(cells_pq),
            "corridors": str(corridors_pq),
        },
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def build_all_g3_metro_packs(silo_dir: Path | None = None) -> list[dict[str, Any]]:
    """Build the 3 active Gate G3 Metro Packs (<= MAX_ACTIVE_REGIONS = 3)."""
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir
    metros_root = silo_dir / "metros"
    if metros_root.exists():
        for child in metros_root.iterdir():
            if child.is_dir() and child.name not in ACTIVE_G3_METROS:
                shutil.rmtree(child)
    return [build_metro_pack(mid, silo_dir=silo_dir) for mid in ACTIVE_G3_METROS]
