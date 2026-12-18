"""Gate G2 Layer-1 point-to-edge & traffic-control snapping engine.

Snaps geocoded Layer-1 crash points and traffic exposure count points onto
canonical Layer-0 OSM spine `edge_id` and `controls.parquet` / `signals.parquet`
nodes using vectorized GEOS C++ STRtree indexing in a local tangent-plane
metric projection (sub-decimeter accuracy within metro bounding boxes).

Strictly adheres to Constitution Articles 1, 2, 3, and 7:
  - One Spine, Many Lenses: every output attaches via canonical `edge_id`,
    `node_id`, and `h3_r8`.
  - Epistemic Triad: propagates `maxspeed_truth` and `lanes_truth` alongside
    explicit `snap_dist_m` and `snap_quality` QC tiers.
"""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from shapely import STRtree, linestrings, points

from margagrid.policy import load_policy


def _project_local_m(
    lat: np.ndarray, lon: np.ndarray, lat0: float, lon0: float
) -> tuple[np.ndarray, np.ndarray]:
    """Local tangent-plane projection in meters around metro centroid (lat0, lon0)."""
    cos_lat0 = math.cos(math.radians(lat0))
    x = (lon - lon0) * 111320.0 * cos_lat0
    y = (lat - lat0) * 111320.0
    return x, y


def snap_crashes_to_spine(
    spine_id: str,
    crash_parquets: list[Path],
    silo_dir: Path | None = None,
    max_snap_m: float = 50.0,
    signal_radius_m: float = 30.0,
) -> dict[str, Any]:
    """Snap one or more Layer-1 crash Parquets onto a compiled Layer-0 OSM spine.

    Writes:
      ${MARGADATA_DIR}/reality/snapped/<spine_id>_snapped_crashes.parquet
      ${MARGADATA_DIR}/reality/snapped/<spine_id>_snapped_manifest.json
    """
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir

    spine_dir = silo_dir / "spine" / spine_id
    edges_p = spine_dir / "edges.parquet"
    controls_p = spine_dir / "controls.parquet"
    signals_p = spine_dir / "signals.parquet"
    manifest_p = spine_dir / "manifest.json"
    if not edges_p.exists() or not manifest_p.exists():
        raise FileNotFoundError(f"Spine '{spine_id}' missing edges.parquet or manifest.json")

    spine_manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    bbox = spine_manifest["bbox"]  # [min_lat, min_lon, max_lat, max_lon]
    min_lat, min_lon, max_lat, max_lon = (
        float(bbox[0]),
        float(bbox[1]),
        float(bbox[2]),
        float(bbox[3]),
    )
    lat0 = 0.5 * (min_lat + max_lat)
    lon0 = 0.5 * (min_lon + max_lon)

    con = duckdb.connect(database=":memory:")
    try:
        # 1. Load Layer-0 edges (prefer drivable non-private roads for primary snap)
        edges_tbl = con.sql(
            f"""
            SELECT edge_id, way_id, highway_class, is_drivable, is_private,
                   lanes, lanes_truth, maxspeed_kph, maxspeed_truth,
                   bridge, tunnel, lit, surface, length_m, name,
                   start_lat, start_lon, end_lat, end_lon
            FROM '{edges_p.as_posix()}'
            WHERE start_lat IS NOT NULL AND end_lat IS NOT NULL
            """
        ).to_arrow_table()

        n_edges = edges_tbl.num_rows
        if n_edges == 0:
            raise ValueError(f"Spine '{spine_id}' has 0 edges with coordinates")

        e_slat = edges_tbl["start_lat"].to_numpy(zero_copy_only=False).astype(np.float64)
        e_slon = edges_tbl["start_lon"].to_numpy(zero_copy_only=False).astype(np.float64)
        e_elat = edges_tbl["end_lat"].to_numpy(zero_copy_only=False).astype(np.float64)
        e_elon = edges_tbl["end_lon"].to_numpy(zero_copy_only=False).astype(np.float64)
        e_driv = edges_tbl["is_drivable"].to_numpy(zero_copy_only=False).astype(bool)
        e_priv = edges_tbl["is_private"].to_numpy(zero_copy_only=False).astype(bool)

        sx, sy = _project_local_m(e_slat, e_slon, lat0, lon0)
        ex, ey = _project_local_m(e_elat, e_elon, lat0, lon0)
        # Degenerate zero-length edges get a tiny 0.01m offset so GEOS LineString is valid
        same_mask = (sx == ex) & (sy == ey)
        if np.any(same_mask):
            ex = np.where(same_mask, ex + 0.01, ex)

        coords_3d = np.stack([np.stack([sx, sy], axis=1), np.stack([ex, ey], axis=1)], axis=1)
        all_lines = linestrings(coords_3d)

        driv_pub_idx = np.flatnonzero(e_driv & (~e_priv))
        driv_tree = STRtree(all_lines[driv_pub_idx]) if len(driv_pub_idx) > 0 else None
        all_tree = STRtree(all_lines)

        # 2. Load controls & signals
        ctrl_tree = None
        ctrl_node_ids = np.empty(0, dtype=np.int64)
        ctrl_types: list[str] = []
        if controls_p.exists():
            ctbl = con.sql(
                f"SELECT node_id, control_type, lat, lon FROM '{controls_p.as_posix()}' WHERE lat IS NOT NULL AND lon IS NOT NULL"
            ).to_arrow_table()
            if ctbl.num_rows > 0:
                ctrl_node_ids = ctbl["node_id"].to_numpy(zero_copy_only=False).astype(np.int64)
                ctrl_types = ctbl["control_type"].to_pylist()
                cx, cy = _project_local_m(
                    ctbl["lat"].to_numpy(zero_copy_only=False).astype(np.float64),
                    ctbl["lon"].to_numpy(zero_copy_only=False).astype(np.float64),
                    lat0,
                    lon0,
                )
                ctrl_tree = STRtree(points(np.stack([cx, cy], axis=1)))

        sig_tree = None
        sig_node_ids = np.empty(0, dtype=np.int64)
        if signals_p.exists():
            stbl = con.sql(
                f"SELECT node_id, lat, lon FROM '{signals_p.as_posix()}' WHERE lat IS NOT NULL AND lon IS NOT NULL"
            ).to_arrow_table()
            if stbl.num_rows > 0:
                sig_node_ids = stbl["node_id"].to_numpy(zero_copy_only=False).astype(np.int64)
                gx, gy = _project_local_m(
                    stbl["lat"].to_numpy(zero_copy_only=False).astype(np.float64),
                    stbl["lon"].to_numpy(zero_copy_only=False).astype(np.float64),
                    lat0,
                    lon0,
                )
                sig_tree = STRtree(points(np.stack([gx, gy], axis=1)))

        # 3. Load geocoded crashes inside spine bbox
        valid_pqs = [p for p in crash_parquets if p.exists()]
        if not valid_pqs:
            raise FileNotFoundError(f"No existing crash parquets provided for '{spine_id}'")

        buf = 0.002
        crash_frames: list[pa.Table] = []
        source_datasets: list[str] = []
        for cp in valid_pqs:
            did = cp.stem.removesuffix("_crashes")
            cols = {
                r[0]
                for r in con.execute(f"DESCRIBE SELECT * FROM '{cp.as_posix()}'").fetchall()
            }
            sev_expr = "COALESCE(CAST(severity AS VARCHAR), 'unknown')" if "severity" in cols else "'unknown'"
            hr_expr = "CAST(hour AS INTEGER)" if "hour" in cols else "CAST(NULL AS INTEGER)"
            yr_expr = "CAST(year AS INTEGER)" if "year" in cols else "CAST(NULL AS INTEGER)"
            inj_expr = "CAST(COALESCE(injuries, 0) AS INTEGER)" if "injuries" in cols else (
                "CAST(COALESCE(casualties, 0) AS INTEGER)" if "casualties" in cols else "0"
            )
            fat_expr = (
                "CAST(COALESCE(fatalities, 0) AS INTEGER)"
                if "fatalities" in cols
                else ("CASE WHEN severity = 'fatal' THEN 1 ELSE 0 END" if "severity" in cols else "0")
            )
            tbl = con.sql(
                f"""
                SELECT CAST(event_id AS VARCHAR) AS event_id,
                       '{did}' AS dataset_id,
                       {yr_expr} AS year,
                       {hr_expr} AS hour,
                       {sev_expr} AS severity,
                       {inj_expr} AS casualties_or_injuries,
                       {fat_expr} AS fatalities,
                       CAST(lat AS DOUBLE) AS lat,
                       CAST(lon AS DOUBLE) AS lon,
                       CAST(h3_r8 AS VARCHAR) AS h3_r8
                FROM '{cp.as_posix()}'
                WHERE has_valid_coords
                  AND lat BETWEEN {min_lat - buf} AND {max_lat + buf}
                  AND lon BETWEEN {min_lon - buf} AND {max_lon + buf}
                """
            ).to_arrow_table()
            if tbl.num_rows > 0:
                crash_frames.append(tbl)
                source_datasets.append(did)

        if not crash_frames:
            raise ValueError(f"0 crashes found inside bbox for spine '{spine_id}'")

        crashes = pa.concat_tables(crash_frames)
        n_crashes = crashes.num_rows
        clat = crashes["lat"].to_numpy(zero_copy_only=False).astype(np.float64)
        clon = crashes["lon"].to_numpy(zero_copy_only=False).astype(np.float64)
        px, py = _project_local_m(clat, clon, lat0, lon0)
        crash_pts = points(np.stack([px, py], axis=1))

        # 4. Two-stage snapping: drivable public road first, fallback to any OSM edge
        matched_edge_idx = np.full(n_crashes, -1, dtype=np.int64)
        matched_dist = np.full(n_crashes, np.nan, dtype=np.float64)
        snap_stage = np.full(n_crashes, 0, dtype=np.int8)  # 0=unmatched, 1=drivable, 2=fallback

        if driv_tree is not None:
            idx_d, dist_d = driv_tree.query_nearest(
                crash_pts, max_distance=max_snap_m, return_distance=True, all_matches=False
            )
            if idx_d.shape[1] > 0:
                c_pos = idx_d[0]
                e_pos = driv_pub_idx[idx_d[1]]
                matched_edge_idx[c_pos] = e_pos
                matched_dist[c_pos] = dist_d
                snap_stage[c_pos] = 1

        unmatched_pos = np.flatnonzero(matched_edge_idx < 0)
        if len(unmatched_pos) > 0:
            idx_a, dist_a = all_tree.query_nearest(
                crash_pts[unmatched_pos],
                max_distance=max_snap_m,
                return_distance=True,
                all_matches=False,
            )
            if idx_a.shape[1] > 0:
                c_pos = unmatched_pos[idx_a[0]]
                matched_edge_idx[c_pos] = idx_a[1]
                matched_dist[c_pos] = dist_a
                snap_stage[c_pos] = 2

        # 5. Nearest traffic control & nearest traffic signal
        ctrl_nid_out: list[int | None] = [None] * n_crashes
        ctrl_type_out: list[str | None] = [None] * n_crashes
        ctrl_dist_out = np.full(n_crashes, np.nan, dtype=np.float64)
        if ctrl_tree is not None:
            c_idx, c_dist = ctrl_tree.query_nearest(
                crash_pts, max_distance=100.0, return_distance=True, all_matches=False
            )
            for q_i, t_i, d_m in zip(c_idx[0], c_idx[1], c_dist):
                qi = int(q_i)
                ti = int(t_i)
                ctrl_nid_out[qi] = int(ctrl_node_ids[ti])
                ctrl_type_out[qi] = ctrl_types[ti]
                ctrl_dist_out[qi] = round(float(d_m), 2)

        sig_nid_out: list[int | None] = [None] * n_crashes
        sig_dist_out = np.full(n_crashes, np.nan, dtype=np.float64)
        within_sig_out = np.zeros(n_crashes, dtype=bool)
        if sig_tree is not None:
            s_idx, s_dist = sig_tree.query_nearest(
                crash_pts, max_distance=100.0, return_distance=True, all_matches=False
            )
            for q_i, t_i, d_m in zip(s_idx[0], s_idx[1], s_dist):
                qi = int(q_i)
                ti = int(t_i)
                dm = round(float(d_m), 2)
                sig_nid_out[qi] = int(sig_node_ids[ti])
                sig_dist_out[qi] = dm
                if dm <= signal_radius_m:
                    within_sig_out[qi] = True

        # 6. Materialize edge attributes cleanly
        e_cols = {name: edges_tbl[name].to_pylist() for name in (
            "edge_id", "way_id", "highway_class", "is_drivable", "lanes", "lanes_truth",
            "maxspeed_kph", "maxspeed_truth", "bridge", "tunnel", "lit", "name"
        )}

        def _gather(col_name: str) -> list[Any]:
            src = e_cols[col_name]
            return [src[i] if i >= 0 else None for i in matched_edge_idx.tolist()]

        snap_quality: list[str] = []
        snap_dist_clean: list[float | None] = []
        for stg, dm in zip(snap_stage.tolist(), matched_dist.tolist()):
            if stg == 0 or math.isnan(dm):
                snap_quality.append("unmatched_gt50m")
                snap_dist_clean.append(None)
            else:
                dm_r = round(float(dm), 2)
                snap_dist_clean.append(dm_r)
                if stg == 2:
                    snap_quality.append("matched_non_drivable")
                elif dm_r <= 15.0:
                    snap_quality.append("matched_lt15m")
                else:
                    snap_quality.append("matched_15_50m")

        out_table = pa.table(
            {
                "event_id": crashes["event_id"],
                "dataset_id": crashes["dataset_id"],
                "spine_id": pa.array([spine_id] * n_crashes, type=pa.string()),
                "year": crashes["year"],
                "hour": crashes["hour"],
                "severity": crashes["severity"],
                "casualties_or_injuries": crashes["casualties_or_injuries"],
                "fatalities": crashes["fatalities"],
                "lat": crashes["lat"],
                "lon": crashes["lon"],
                "h3_r8": crashes["h3_r8"],
                "edge_id": pa.array(_gather("edge_id"), type=pa.string()),
                "way_id": pa.array(_gather("way_id"), type=pa.int64()),
                "highway_class": pa.array(_gather("highway_class"), type=pa.string()),
                "is_drivable": pa.array(_gather("is_drivable"), type=pa.bool_()),
                "lanes": pa.array(_gather("lanes"), type=pa.int32()),
                "lanes_truth": pa.array(_gather("lanes_truth"), type=pa.string()),
                "maxspeed_kph": pa.array(_gather("maxspeed_kph"), type=pa.int32()),
                "maxspeed_truth": pa.array(_gather("maxspeed_truth"), type=pa.string()),
                "bridge": pa.array(_gather("bridge"), type=pa.bool_()),
                "tunnel": pa.array(_gather("tunnel"), type=pa.bool_()),
                "lit": pa.array(_gather("lit"), type=pa.string()),
                "road_name": pa.array(_gather("name"), type=pa.string()),
                "snap_dist_m": pa.array(snap_dist_clean, type=pa.float64()),
                "snap_quality": pa.array(snap_quality, type=pa.string()),
                "nearest_control_node_id": pa.array(ctrl_nid_out, type=pa.int64()),
                "nearest_control_type": pa.array(ctrl_type_out, type=pa.string()),
                "nearest_control_dist_m": pa.array(
                    [None if math.isnan(v) else float(v) for v in ctrl_dist_out.tolist()],
                    type=pa.float64(),
                ),
                "nearest_signal_node_id": pa.array(sig_nid_out, type=pa.int64()),
                "nearest_signal_dist_m": pa.array(
                    [None if math.isnan(v) else float(v) for v in sig_dist_out.tolist()],
                    type=pa.float64(),
                ),
                "within_30m_signal": pa.array(within_sig_out.tolist(), type=pa.bool_()),
                "truth_tag": pa.array(["MEASURED"] * n_crashes, type=pa.string()),
            }
        )

        out_dir = silo_dir / "reality" / "snapped"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_pq = out_dir / f"{spine_id}_snapped_crashes.parquet"
        tmp_pq = out_dir / f".{spine_id}_snapped_crashes.tmp.parquet"
        pq.write_table(out_table, tmp_pq, compression="zstd", compression_level=6)
        tmp_pq.replace(out_pq)

        # 7. Compute snapping QC & road-geometry breakdown
        valid_dists = matched_dist[~np.isnan(matched_dist)]
        n_matched = int(len(valid_dists))
        n_lt15 = int(np.sum(valid_dists <= 15.0)) if n_matched else 0
        n_sig30 = int(np.sum(within_sig_out))
        n_driv_match = int(np.sum(snap_stage == 1))

        hc_rows = con.execute(
            f"""
            SELECT COALESCE(highway_class, 'unmatched') AS hc,
                   COUNT(*) AS crashes,
                   SUM(CASE WHEN severity IN ('fatal', 'serious') OR fatalities > 0 THEN 1 ELSE 0 END) AS ksi_or_fatal,
                   ROUND(AVG(snap_dist_m), 2) AS avg_snap_m,
                   ROUND(100.0 * AVG(CASE WHEN maxspeed_truth = 'MEASURED' THEN 1.0 ELSE 0.0 END), 1) AS maxspeed_measured_pct,
                   ROUND(100.0 * AVG(CASE WHEN within_30m_signal THEN 1.0 ELSE 0.0 END), 1) AS signal_30m_pct
            FROM '{out_pq.as_posix()}'
            GROUP BY hc
            ORDER BY crashes DESC
            LIMIT 12
            """
        ).fetchall()

        manifest = {
            "dataset_id": f"{spine_id}_snapped",
            "spine_id": spine_id,
            "country": "UK" if spine_id == "greater_london" else "US",
            "year": "multi",
            "source_datasets": source_datasets,
            "row_count": int(n_crashes),
            "valid_coord_count": int(n_crashes),
            "vehicle_row_count": 0,
            "geocoding_level": "snapped_to_layer0_edge_id_and_control_node_id",
            "max_snap_m": float(max_snap_m),
            "matched_count": n_matched,
            "matched_pct": round((n_matched / max(n_crashes, 1)) * 100.0, 2),
            "matched_drivable_pct": round((n_driv_match / max(n_crashes, 1)) * 100.0, 2),
            "matched_lt15m_pct": round((n_lt15 / max(n_crashes, 1)) * 100.0, 2),
            "unmatched_pct": round(((n_crashes - n_matched) / max(n_crashes, 1)) * 100.0, 2),
            "median_snap_dist_m": round(float(np.median(valid_dists)), 2) if n_matched else None,
            "p90_snap_dist_m": round(float(np.percentile(valid_dists, 90)), 2) if n_matched else None,
            "p95_snap_dist_m": round(float(np.percentile(valid_dists, 95)), 2) if n_matched else None,
            "within_30m_signal_pct": round((n_sig30 / max(n_crashes, 1)) * 100.0, 2),
            "highway_class_breakdown": [
                {
                    "highway_class": r[0],
                    "crashes": int(r[1]),
                    "ksi_or_fatal": int(r[2]),
                    "avg_snap_m": float(r[3]) if r[3] is not None else None,
                    "maxspeed_measured_pct": float(r[4] or 0.0),
                    "signal_30m_pct": float(r[5] or 0.0),
                }
                for r in hc_rows
            ],
            "truth_tag": "MEASURED",
            "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        (out_dir / f"{spine_id}_snapped_manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        return manifest
    finally:
        con.close()


def snap_exposure_to_spine(
    spine_id: str,
    exposure_parquet: Path,
    dataset_id: str,
    silo_dir: Path | None = None,
    max_snap_m: float = 75.0,
) -> dict[str, Any]:
    """Attach canonical Layer-0 `edge_id` to a Layer-1 exposure Parquet (e.g., DfT AADF or NYC DOT counts)."""
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir
    spine_dir = silo_dir / "spine" / spine_id
    edges_p = spine_dir / "edges.parquet"
    manifest_p = spine_dir / "manifest.json"
    spine_manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    min_lat, min_lon, max_lat, max_lon = [float(v) for v in spine_manifest["bbox"]]
    lat0 = 0.5 * (min_lat + max_lat)
    lon0 = 0.5 * (min_lon + max_lon)

    con = duckdb.connect(database=":memory:")
    try:
        edges_tbl = con.sql(
            f"""
            SELECT edge_id, highway_class, is_drivable, is_private,
                   start_lat, start_lon, end_lat, end_lon
            FROM '{edges_p.as_posix()}'
            WHERE is_drivable AND NOT is_private AND start_lat IS NOT NULL AND end_lat IS NOT NULL
            """
        ).to_arrow_table()
        sx, sy = _project_local_m(
            edges_tbl["start_lat"].to_numpy(zero_copy_only=False).astype(np.float64),
            edges_tbl["start_lon"].to_numpy(zero_copy_only=False).astype(np.float64),
            lat0,
            lon0,
        )
        ex, ey = _project_local_m(
            edges_tbl["end_lat"].to_numpy(zero_copy_only=False).astype(np.float64),
            edges_tbl["end_lon"].to_numpy(zero_copy_only=False).astype(np.float64),
            lat0,
            lon0,
        )
        same = (sx == ex) & (sy == ey)
        if np.any(same):
            ex = np.where(same, ex + 0.01, ex)
        edge_tree = STRtree(
            linestrings(np.stack([np.stack([sx, sy], axis=1), np.stack([ex, ey], axis=1)], axis=1))
        )
        edge_ids = edges_tbl["edge_id"].to_pylist()
        edge_hc = edges_tbl["highway_class"].to_pylist()

        exp_tbl = con.sql(
            f"""
            SELECT *
            FROM '{exposure_parquet.as_posix()}'
            WHERE has_valid_coords
              AND lat BETWEEN {min_lat - 0.002} AND {max_lat + 0.002}
              AND lon BETWEEN {min_lon - 0.002} AND {max_lon + 0.002}
            """
        ).to_arrow_table()
        n = exp_tbl.num_rows
        if n == 0:
            raise ValueError(f"0 exposure points inside bbox for '{spine_id}'")
        px, py = _project_local_m(
            exp_tbl["lat"].to_numpy(zero_copy_only=False).astype(np.float64),
            exp_tbl["lon"].to_numpy(zero_copy_only=False).astype(np.float64),
            lat0,
            lon0,
        )
        idx, dist = edge_tree.query_nearest(
            points(np.stack([px, py], axis=1)),
            max_distance=max_snap_m,
            return_distance=True,
            all_matches=False,
        )
        m_edge: list[str | None] = [None] * n
        m_hc: list[str | None] = [None] * n
        m_dist: list[float | None] = [None] * n
        for qi, ti, dm in zip(idx[0], idx[1], dist):
            m_edge[int(qi)] = edge_ids[int(ti)]
            m_hc[int(qi)] = edge_hc[int(ti)]
            m_dist[int(qi)] = round(float(dm), 2)

        # Strip existing edge_id/snap_dist_m if re-running
        keep_cols = [c for c in exp_tbl.column_names if c not in {"edge_id", "snapped_highway_class", "snap_dist_m"}]
        out_tbl = exp_tbl.select(keep_cols)
        out_tbl = out_tbl.append_column("edge_id", pa.array(m_edge, type=pa.string()))
        out_tbl = out_tbl.append_column("snapped_highway_class", pa.array(m_hc, type=pa.string()))
        out_tbl = out_tbl.append_column("snap_dist_m", pa.array(m_dist, type=pa.float64()))

        out_dir = silo_dir / "reality" / "snapped"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_pq = out_dir / f"{spine_id}_{dataset_id}_snapped_exposure.parquet"
        tmp_pq = out_dir / f".{spine_id}_{dataset_id}_snapped_exposure.tmp.parquet"
        pq.write_table(out_tbl, tmp_pq, compression="zstd", compression_level=6)
        tmp_pq.replace(out_pq)

        matched = sum(1 for v in m_edge if v is not None)
        return {
            "spine_id": spine_id,
            "dataset_id": dataset_id,
            "rows_in_bbox": int(n),
            "matched_count": int(matched),
            "matched_pct": round((matched / max(n, 1)) * 100.0, 2),
            "out_parquet": str(out_pq),
        }
    finally:
        con.close()
