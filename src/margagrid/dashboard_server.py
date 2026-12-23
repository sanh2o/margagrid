"""Self-expanding owner-only Tailnet monitoring server for MargaGrid."""

from __future__ import annotations

import argparse
import datetime
import json
import mimetypes
import re
import shutil
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import duckdb
import yaml

from margagrid.analytics import decode_nhtsa_make
from margagrid.policy import (
    SiloPolicy,
    dir_size_bytes_no_symlinks,
    get_project_main_dir,
    load_policy,
)

SLUG_RE = re.compile(r"^[a-z0-9_-]+$")
AUDIT_DIMENSIONS = [
    "osm_completeness",
    "traffic_counts",
    "speed_truth",
    "crash_geocoding",
    "vehicle_mix",
    "transit_gtfs",
    "dem_buildings",
    "insurance_tariff_transparency",
]


def _mb(num_bytes: int) -> float:
    return round(num_bytes / (1024**2), 2)


def _gb(num_bytes: int) -> float:
    return round(num_bytes / (1024**3), 2)


def _parse_constitution_articles(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    articles: list[dict[str, str]] = []
    current_title: str | None = None
    summary_lines: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("## Article "):
            if current_title:
                articles.append({"title": current_title, "summary": " ".join(summary_lines)[:260]})
            current_title = line.removeprefix("## ").strip()
            summary_lines = []
        elif current_title and line and not line.startswith("#") and len(summary_lines) < 3:
            summary_lines.append(line.lstrip("- ").strip())
    if current_title:
        articles.append({"title": current_title, "summary": " ".join(summary_lines)[:260]})
    return articles


def _parse_ideas_backlog(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    cards: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("### "):
            if current:
                cards.append(current)
            current = {"title": line.removeprefix("### ").strip()}
        elif current and line.startswith("- **") and ":**" in line:
            key_part, val_part = line[4:].split(":**", 1)
            norm_key = key_part.strip().lower().replace(" ", "_").replace("/", "_")
            current[norm_key] = val_part.strip()
    if current:
        cards.append(current)
    return cards


def _discover_spines(silo_dir: Path) -> list[dict[str, Any]]:
    spine_root = silo_dir / "spine"
    if not spine_root.exists():
        return []
    items: list[dict[str, Any]] = []
    for mpath in sorted(spine_root.glob("*/manifest.json")):
        try:
            m = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        region_dir = mpath.parent
        edges_p = region_dir / "edges.parquet"
        controls_p = region_dir / "controls.parquet"
        signals_p = region_dir / "signals.parquet"
        size_bytes = sum(
            p.stat().st_size for p in (edges_p, controls_p, signals_p, mpath) if p.exists()
        )
        m["parquet_mb"] = _mb(size_bytes)
        m["edges_path"] = str(edges_p) if edges_p.exists() else None
        m["controls_path"] = str(controls_p) if controls_p.exists() else None
        m["signals_path"] = str(signals_p) if signals_p.exists() else None
        items.append(m)
    return items


def _discover_reality(silo_dir: Path) -> list[dict[str, Any]]:
    reality_root = silo_dir / "reality"
    if not reality_root.exists():
        return []
    items: list[dict[str, Any]] = []
    for mpath in sorted(reality_root.rglob("*_manifest.json")):
        try:
            m = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        dataset_id = m.get("dataset_id") or mpath.stem.removesuffix("_manifest")
        rel_category = mpath.parent.relative_to(reality_root).as_posix()
        crashes_p = mpath.parent / f"{dataset_id}_crashes.parquet"
        vehicles_p = mpath.parent / f"{dataset_id}_vehicles.parquet"
        # Fallback: include any parquet matching dataset_id prefix if non-crash reality layer is added
        matched_parquets = sorted(mpath.parent.glob(f"{dataset_id}*.parquet"))
        total_bytes = mpath.stat().st_size + sum(p.stat().st_size for p in matched_parquets)
        m["dataset_id"] = dataset_id
        m["category"] = "crashes" if rel_category == "." else rel_category
        m["parquet_mb"] = _mb(total_bytes)
        m["primary_parquet"] = str(crashes_p) if crashes_p.exists() else (
            str(matched_parquets[0]) if matched_parquets else None
        )
        m["vehicles_parquet"] = str(vehicles_p) if vehicles_p.exists() else None
        items.append(m)
    return items


def _discover_lenses_and_metros(main_dir: Path, silo_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    metros: list[dict[str, Any]] = []
    metros_root = silo_dir / "metros"
    if metros_root.exists():
        for mpath in sorted(metros_root.glob("*/manifest.json")):
            try:
                m = json.loads(mpath.read_text(encoding="utf-8"))
                m.setdefault("metro_id", mpath.parent.name)
                metros.append(m)
            except (OSError, json.JSONDecodeError):
                continue

    lenses: list[dict[str, Any]] = []
    lenses_root = main_dir / "lenses"
    if lenses_root.exists():
        for mpath in sorted(lenses_root.glob("*/manifest.json")):
            try:
                m = json.loads(mpath.read_text(encoding="utf-8"))
                m.setdefault("lens_id", mpath.parent.name)
                lenses.append(m)
            except (OSError, json.JSONDecodeError):
                continue
    return metros, lenses


def _discover_links(silo_dir: Path) -> list[dict[str, Any]]:
    links_root = silo_dir / "links"
    if not links_root.exists():
        return []
    links: list[dict[str, Any]] = []
    for entry in sorted(links_root.iterdir()):
        target = entry.resolve() if entry.is_symlink() else entry
        size_mb = _mb(target.stat().st_size) if target.exists() and target.is_file() else 0.0
        links.append(
            {
                "name": entry.name,
                "is_symlink": entry.is_symlink(),
                "target": str(target),
                "exists": target.exists(),
                "size_mb": size_mb,
            }
        )
    return links


def _discover_data_audits(main_dir: Path) -> list[dict[str, Any]]:
    audit_dir = main_dir / "data_audit"
    if not audit_dir.exists():
        return []
    audits: list[dict[str, Any]] = []
    for ypath in sorted(audit_dir.glob("*.yaml")):
        try:
            data = yaml.safe_load(ypath.read_text(encoding="utf-8")) or {}
            audits.append(data)
        except (OSError, yaml.YAMLError):
            continue
    return audits


def _compute_h3_overlap_matrix(
    spines: list[dict[str, Any]],
    reality: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    geocoded_reality = [
        r for r in reality if r.get("valid_coord_count", 0) > 0 and r.get("primary_parquet")
    ]
    if not spines or not geocoded_reality:
        return []
    con = duckdb.connect(database=":memory:")
    overlaps: list[dict[str, Any]] = []
    try:
        for sp in spines:
            ep = sp.get("edges_path")
            if not ep:
                continue
            for rel in geocoded_reality:
                rp = rel["primary_parquet"]
                try:
                    matched_events, matched_cells = con.execute(
                        f"""
                        SELECT COUNT(DISTINCT c.event_id), COUNT(DISTINCT c.h3_r8)
                        FROM '{Path(rp).as_posix()}' c
                        JOIN (SELECT DISTINCT h3_r8 FROM '{Path(ep).as_posix()}') e
                          ON c.h3_r8 = e.h3_r8
                        WHERE c.has_valid_coords
                        """
                    ).fetchone()
                    overlaps.append(
                        {
                            "spine_id": sp["region_id"],
                            "dataset_id": rel["dataset_id"],
                            "matched_events": int(matched_events or 0),
                            "matched_h3_cells": int(matched_cells or 0),
                        }
                    )
                except duckdb.Error:
                    continue
    finally:
        con.close()
    return overlaps


def build_overview(main_dir: Path, policy: SiloPolicy) -> dict[str, Any]:
    """Assemble full dynamic MargaGrid state from manifests, configs, and DuckDB joins."""
    disk = shutil.disk_usage(policy.disk_root)
    disk_free_gb = _gb(disk.free)
    disk_total_gb = _gb(disk.total)
    silo_bytes = dir_size_bytes_no_symlinks(policy.local_silo_dir)
    scratch_bytes = dir_size_bytes_no_symlinks(policy.local_silo_dir / "_scratch")

    gates_path = main_dir / "config" / "gate_approvals.yaml"
    gates_raw = yaml.safe_load(gates_path.read_text(encoding="utf-8")) if gates_path.exists() else {}
    gates = [
        {"gate_id": gid, **gdata}
        for gid, gdata in (gates_raw.get("gates") or {}).items()
    ]
    approved_gates = [g["gate_id"] for g in gates if g.get("status") == "approved"]
    active_gate = approved_gates[-1] if approved_gates else "G0"

    lock_path = main_dir / "SOURCES.lock.yaml"
    lock_raw = yaml.safe_load(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {}
    sources = list((lock_raw.get("sources") or {}).values())

    spines = _discover_spines(policy.local_silo_dir)
    reality = _discover_reality(policy.local_silo_dir)
    metros, lenses = _discover_lenses_and_metros(main_dir, policy.local_silo_dir)
    links = _discover_links(policy.local_silo_dir)
    audits = _discover_data_audits(main_dir)

    bench_path = policy.local_silo_dir / "analytics" / "benchmarks.json"
    benchmarks: dict[str, Any] = {}
    if bench_path.exists():
        try:
            benchmarks = json.loads(bench_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            benchmarks = {}

    if benchmarks.get("h3_overlaps"):
        overlaps = benchmarks["h3_overlaps"]
    else:
        overlaps = _compute_h3_overlap_matrix(spines, reality)

    run_log_path = policy.local_silo_dir / "_run_logs" / "overnight_20261217.jsonl"
    overnight_log: dict[str, Any] = {"exists": False, "jobs": []}
    if run_log_path.exists():
        entries: list[dict[str, Any]] = []
        for raw in run_log_path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                try:
                    entries.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue
        overnight_log = {
            "exists": True,
            "total_events": len(entries),
            "ok_count": sum(1 for e in entries if e.get("status") == "ok"),
            "skipped_count": sum(1 for e in entries if e.get("status") == "skipped_existing"),
            "error_count": sum(1 for e in entries if e.get("status") == "error"),
            "last_ts": entries[-1].get("ts") if entries else None,
            "jobs": entries[-30:],
        }

    ideas = _parse_ideas_backlog(main_dir / "IDEAS_BACKLOG.md")
    articles = _parse_constitution_articles(main_dir / "CONSTITUTION.md")

    return {
        "app": "margagrid",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "active_gate": active_gate,
        "policy": {
            "disk_free_gb": disk_free_gb,
            "disk_total_gb": disk_total_gb,
            "disk_floor_gb": policy.disk_floor_gb,
            "disk_ok": disk_free_gb >= policy.disk_floor_gb,
            "silo_dir": str(policy.local_silo_dir),
            "silo_used_mb": _mb(silo_bytes),
            "silo_cap_gb": policy.local_silo_cap_gb,
            "silo_ok": _gb(silo_bytes) <= policy.local_silo_cap_gb,
            "scratch_used_mb": _mb(scratch_bytes),
            "scratch_cap_gb": policy.scratch_cap_gb,
            "drive_remote": policy.drive_remote,
            "max_active_lenses": policy.max_active_lenses,
            "max_active_regions": policy.max_active_regions,
            "active_lens_count": len(lenses),
            "active_metro_count": len(metros),
        },
        "counts": {
            "spines": len(spines),
            "reality_datasets": len(reality),
            "metros": len(metros),
            "lenses": len(lenses),
            "sources": len(sources),
            "audits": len(audits),
            "ideas": len(ideas),
            "total_edges": sum(int(s.get("edge_count", 0)) for s in spines),
            "total_road_km": round(sum(float(s.get("total_road_km", 0.0)) for s in spines), 2),
            "total_crash_rows": sum(int(r.get("row_count", 0)) for r in reality),
        },
        "gates": gates,
        "spines": spines,
        "reality": reality,
        "h3_overlaps": overlaps,
        "metros": metros,
        "lenses": lenses,
        "links": links,
        "data_audits": audits,
        "audit_dimensions": AUDIT_DIMENSIONS,
        "sources": sources,
        "ideas_backlog": ideas,
        "constitution_articles": articles,
        "benchmarks": benchmarks,
        "overnight_run_log": overnight_log,
    }


def query_spine_detail(silo_dir: Path, region_id: str) -> dict[str, Any]:
    """Run live DuckDB analytics for a discovered Layer-0 OSM spine."""
    if not SLUG_RE.fullmatch(region_id):
        raise ValueError("Invalid spine region_id")
    spine_dir = silo_dir / "spine" / region_id
    manifest_p = spine_dir / "manifest.json"
    edges_p = spine_dir / "edges.parquet"
    if not manifest_p.exists() or not edges_p.exists():
        raise FileNotFoundError(f"Spine '{region_id}' not found")

    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    con = duckdb.connect(database=":memory:")
    try:
        class_rows = con.execute(
            f"""
            SELECT highway_class,
                   COUNT(*) AS edges,
                   SUM(CASE WHEN is_drivable THEN 1 ELSE 0 END) AS drivable_edges,
                   ROUND(SUM(length_m) / 1000.0, 2) AS road_km,
                   ROUND(AVG(maxspeed_kph), 1) AS avg_maxspeed_kph
            FROM '{edges_p.as_posix()}'
            GROUP BY highway_class
            ORDER BY road_km DESC
            """
        ).fetchall()

        speed_rows = con.execute(
            f"""
            SELECT
                CASE
                    WHEN maxspeed_kph <= 20 THEN '≤20 km/h'
                    WHEN maxspeed_kph <= 35 THEN '21–35 km/h'
                    WHEN maxspeed_kph <= 50 THEN '36–50 km/h'
                    WHEN maxspeed_kph <= 70 THEN '51–70 km/h'
                    ELSE '>70 km/h'
                END AS speed_band,
                COUNT(*) AS edges,
                ROUND(SUM(length_m) / 1000.0, 2) AS road_km
            FROM '{edges_p.as_posix()}'
            GROUP BY speed_band
            ORDER BY MIN(maxspeed_kph)
            """
        ).fetchall()

        lane_rows = con.execute(
            f"""
            SELECT lanes, COUNT(*) AS edges, ROUND(SUM(length_m) / 1000.0, 2) AS road_km
            FROM '{edges_p.as_posix()}'
            GROUP BY lanes
            ORDER BY lanes
            LIMIT 10
            """
        ).fetchall()

        edge_cols = {
            r[0]
            for r in con.execute(f"DESCRIBE SELECT * FROM '{edges_p.as_posix()}'").fetchall()
        }
        epistemic_breakdown: dict[str, Any] = {
            "maxspeed_measured_km": 0.0,
            "maxspeed_estimated_km": 0.0,
            "lanes_measured_km": 0.0,
            "lanes_estimated_km": 0.0,
            "private_road_km": 0.0,
            "public_road_km": float(manifest.get("total_road_km", 0.0)),
            "lit_yes_km": 0.0,
            "lit_no_km": 0.0,
            "lit_unknown_km": float(manifest.get("total_road_km", 0.0)),
            "controls_per_100km": [],
        }
        if {"maxspeed_truth", "lanes_truth", "is_private", "lit"}.issubset(edge_cols):
            eb = con.execute(
                f"""
                SELECT
                    ROUND(SUM(CASE WHEN maxspeed_truth = 'MEASURED' THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN maxspeed_truth <> 'MEASURED' THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN lanes_truth = 'MEASURED' THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN lanes_truth <> 'MEASURED' THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN is_private THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN NOT is_private THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN lit = 'yes' THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN lit = 'no' THEN length_m ELSE 0 END) / 1000.0, 2),
                    ROUND(SUM(CASE WHEN lit IS NULL THEN length_m ELSE 0 END) / 1000.0, 2)
                FROM '{edges_p.as_posix()}'
                """
            ).fetchone()
            epistemic_breakdown.update(
                {
                    "maxspeed_measured_km": float(eb[0] or 0.0),
                    "maxspeed_estimated_km": float(eb[1] or 0.0),
                    "lanes_measured_km": float(eb[2] or 0.0),
                    "lanes_estimated_km": float(eb[3] or 0.0),
                    "private_road_km": float(eb[4] or 0.0),
                    "public_road_km": float(eb[5] or 0.0),
                    "lit_yes_km": float(eb[6] or 0.0),
                    "lit_no_km": float(eb[7] or 0.0),
                    "lit_unknown_km": float(eb[8] or 0.0),
                }
            )

        controls_p = spine_dir / "controls.parquet"
        total_km = max(float(manifest.get("total_road_km", 0.0)), 0.1)
        if controls_p.exists():
            ctrl_rows = con.execute(
                f"""
                SELECT control_type, COUNT(*) AS cnt
                FROM '{controls_p.as_posix()}'
                GROUP BY control_type
                ORDER BY cnt DESC
                """
            ).fetchall()
            epistemic_breakdown["controls_per_100km"] = [
                {
                    "control_type": r[0],
                    "count": int(r[1]),
                    "per_100km": round((int(r[1]) / total_km) * 100.0, 1),
                }
                for r in ctrl_rows
            ]

        top_crash_cells: list[dict[str, Any]] = []
        for rel in _discover_reality(silo_dir):
            if rel.get("category") != "crashes":
                continue
            if rel.get("valid_coord_count", 0) <= 0 or not rel.get("primary_parquet"):
                continue
            rp = Path(rel["primary_parquet"])
            r_cols = {
                r[0]
                for r in con.execute(f"DESCRIBE SELECT * FROM '{rp.as_posix()}'").fetchall()
            }
            fatal_expr = "SUM(CASE WHEN c.severity = 'fatal' THEN 1 ELSE 0 END)" if "severity" in r_cols else "0"
            rows = con.execute(
                f"""
                WITH spine_cells AS (
                    SELECT h3_r8,
                           ROUND(SUM(length_m) / 1000.0, 2) AS road_km,
                           ANY_VALUE(name) AS sample_road
                    FROM '{edges_p.as_posix()}'
                    GROUP BY h3_r8
                )
                SELECT c.h3_r8,
                       COUNT(*) AS events,
                       {fatal_expr} AS fatal_events,
                       s.road_km,
                       s.sample_road
                FROM '{rp.as_posix()}' c
                JOIN spine_cells s ON c.h3_r8 = s.h3_r8
                WHERE c.has_valid_coords
                GROUP BY c.h3_r8, s.road_km, s.sample_road
                ORDER BY events DESC, fatal_events DESC
                LIMIT 10
                """
            ).fetchall()
            for r in rows:
                top_crash_cells.append(
                    {
                        "dataset_id": rel["dataset_id"],
                        "h3_r8": r[0],
                        "events": int(r[1]),
                        "fatal_events": int(r[2]),
                        "road_km": float(r[3]),
                        "events_per_road_km": round(int(r[1]) / max(float(r[3]), 0.05), 2),
                        "sample_road": r[4] or "(unnamed)",
                    }
                )
        top_crash_cells.sort(key=lambda x: (x["events"], x["fatal_events"]), reverse=True)
    finally:
        con.close()

    return {
        "manifest": manifest,
        "highway_classes": [
            {
                "highway_class": r[0],
                "edges": int(r[1]),
                "drivable_edges": int(r[2]),
                "road_km": float(r[3]),
                "avg_maxspeed_kph": float(r[4]),
            }
            for r in class_rows
        ],
        "speed_bands": [
            {"band": r[0], "edges": int(r[1]), "road_km": float(r[2])} for r in speed_rows
        ],
        "lanes": [
            {"lanes": int(r[0]), "edges": int(r[1]), "road_km": float(r[2])} for r in lane_rows
        ],
        "epistemic_breakdown": epistemic_breakdown,
        "top_crash_cells": top_crash_cells[:12],
    }


def query_reality_detail(silo_dir: Path, dataset_id: str) -> dict[str, Any]:
    """Run live DuckDB analytics for a discovered Layer-1 reality dataset."""
    if not SLUG_RE.fullmatch(dataset_id):
        raise ValueError("Invalid reality dataset_id")
    matches = [r for r in _discover_reality(silo_dir) if r["dataset_id"] == dataset_id]
    if not matches:
        raise FileNotFoundError(f"Reality dataset '{dataset_id}' not found")
    meta = matches[0]
    pq_path = meta.get("primary_parquet")
    if not pq_path:
        raise FileNotFoundError(f"Parquet missing for '{dataset_id}'")

    con = duckdb.connect(database=":memory:")
    try:
        cols = {
            r[0]
            for r in con.execute(f"DESCRIBE SELECT * FROM '{Path(pq_path).as_posix()}'").fetchall()
        }
        if "severity" in cols:
            sev_rows = con.execute(
                f"SELECT COALESCE(CAST(severity AS VARCHAR), 'unknown') AS sev, COUNT(*) AS n "
                f"FROM '{Path(pq_path).as_posix()}' GROUP BY sev ORDER BY n DESC"
            ).fetchall()
        elif "max_sev" in cols:
            sev_rows = con.execute(
                f"SELECT 'CRSS max_sev=' || COALESCE(CAST(max_sev AS VARCHAR), '?') AS sev, COUNT(*) AS n "
                f"FROM '{Path(pq_path).as_posix()}' GROUP BY sev ORDER BY n DESC"
            ).fetchall()
        else:
            sev_rows = []

        hour_rows = []
        if "hour" in cols:
            hour_rows = con.execute(
                f"SELECT hour, COUNT(*) AS n FROM '{Path(pq_path).as_posix()}' "
                f"WHERE hour BETWEEN 0 AND 23 GROUP BY hour ORDER BY hour"
            ).fetchall()

        top_makes: list[dict[str, Any]] = []
        veh_pq = meta.get("vehicles_parquet")
        if veh_pq and Path(veh_pq).exists():
            make_rows = con.execute(
                f"""
                SELECT COALESCE(NULLIF(TRIM(vpic_make), ''), 'UNSPECIFIED') AS make_name,
                       COUNT(*) AS n
                FROM '{Path(veh_pq).as_posix()}'
                GROUP BY make_name
                ORDER BY n DESC
                LIMIT 25
                """
            ).fetchall()
            agg_makes: dict[str, int] = {}
            for raw_m, cnt in make_rows:
                decoded = decode_nhtsa_make(raw_m) if dataset_id.startswith(("us_fars_", "us_crss_")) else str(raw_m)
                agg_makes[decoded] = agg_makes.get(decoded, 0) + int(cnt)
            top_makes = [
                {"make": k, "count": v}
                for k, v in sorted(agg_makes.items(), key=lambda kv: kv[1], reverse=True)[:12]
            ]
    finally:
        con.close()

    return {
        "manifest": meta,
        "severity": [{"label": r[0], "count": int(r[1])} for r in sev_rows],
        "hourly": [{"hour": int(r[0]), "count": int(r[1])} for r in hour_rows],
        "top_vehicle_makes": top_makes,
    }


def query_lens_detail(main_dir: Path, silo_dir: Path, lens_id: str) -> dict[str, Any]:
    """Load declarative manifest and Tier-0 analytical results for an active Layer-2/3 lens."""
    if not SLUG_RE.fullmatch(lens_id):
        raise ValueError("Invalid lens_id")
    manifest_p = main_dir / "lenses" / lens_id / "manifest.json"
    if not manifest_p.exists():
        raise FileNotFoundError(f"Lens '{lens_id}' not found")
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    results_p = silo_dir / "lenses" / lens_id / "results.json"
    results = (
        json.loads(results_p.read_text(encoding="utf-8"))
        if results_p.exists()
        else {"status": "pending"}
    )
    return {"manifest": manifest, "results": results}


# Allowlist for /film/singapore/<name>; everything else under the silo stays unreachable.
FILM_FILES: dict[str, str] = {
    "city.bin.gz": "application/octet-stream",
    "facts.json": "application/json; charset=utf-8",
    "sat.json": "application/json; charset=utf-8",
    "film.timing.json": "application/json; charset=utf-8",
    "short.timing.json": "application/json; charset=utf-8",
    "earth.jpg": "image/jpeg",
    "region.jpg": "image/jpeg",
    "sat.jpg": "image/jpeg",
    "sat_hi.jpg": "image/jpeg",
    "landuse.png": "image/png",
    "film.mp3": "audio/mpeg",
    "short.mp3": "audio/mpeg",
    "short.mp4": "video/mp4",
    "short_cover.jpg": "image/jpeg",
}


class DashboardApp:
    """Thread-safe cached state wrapper around MargaGrid auto-discovery."""

    def __init__(self, main_dir: Path | None = None, policy: SiloPolicy | None = None) -> None:
        self.main_dir = main_dir or get_project_main_dir()
        self.policy = policy or load_policy(self.main_dir / "config" / "silo_policy.yaml")
        self.web_dir = self.main_dir / "web"
        self._lock = threading.Lock()
        self._cached_overview: dict[str, Any] | None = None
        self._cached_at = 0.0

    def get_overview(self, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not force_refresh and self._cached_overview is not None and (now - self._cached_at) < 10.0:
                return self._cached_overview
            data = build_overview(self.main_dir, self.policy)
            self._cached_overview = data
            self._cached_at = now
            return data

    def get_health(self) -> dict[str, Any]:
        ov = self.get_overview()
        return {
            "ok": True,
            "app": "margagrid",
            "active_gate": ov["active_gate"],
            "spines": ov["counts"]["spines"],
            "reality_datasets": ov["counts"]["reality_datasets"],
            "active_lenses": ov["counts"]["lenses"],
            "disk_free_gb": ov["policy"]["disk_free_gb"],
            "silo_used_mb": ov["policy"]["silo_used_mb"],
        }


def make_handler(app: DashboardApp) -> type[BaseHTTPRequestHandler]:
    """Bind DashboardApp instance to a read-only HTTP request handler class."""

    class MargaGridHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_bytes(self, code: int, body: bytes, content_type: str, head_only: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _send_json(self, code: int, payload: dict[str, Any], head_only: bool = False) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self._send_bytes(code, raw, "application/json; charset=utf-8", head_only=head_only)

        def _handle_read(self, head_only: bool) -> None:
            parsed = urlparse(self.path)
            path = parsed.path or "/"
            if path == "/health":
                self._send_json(HTTPStatus.OK, app.get_health(), head_only=head_only)
                return
            if path == "/api/overview":
                force = "refresh=1" in (parsed.query or "")
                self._send_json(HTTPStatus.OK, app.get_overview(force_refresh=force), head_only=head_only)
                return
            if path == "/api/benchmarks":
                ov = app.get_overview()
                self._send_json(HTTPStatus.OK, ov.get("benchmarks") or {"status": "pending"}, head_only=head_only)
                return
            if path.startswith("/api/spine/"):
                region_id = path.removeprefix("/api/spine/").strip("/")
                try:
                    data = query_spine_detail(app.policy.local_silo_dir, region_id)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)}, head_only=head_only)
                    return
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)}, head_only=head_only)
                    return
                self._send_json(HTTPStatus.OK, data, head_only=head_only)
                return
            if path.startswith("/api/reality/"):
                dataset_id = path.removeprefix("/api/reality/").strip("/")
                try:
                    data = query_reality_detail(app.policy.local_silo_dir, dataset_id)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)}, head_only=head_only)
                    return
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)}, head_only=head_only)
                    return
                self._send_json(HTTPStatus.OK, data, head_only=head_only)
                return
            if path.startswith("/api/lens/"):
                lens_id = path.removeprefix("/api/lens/").strip("/")
                try:
                    data = query_lens_detail(app.main_dir, app.policy.local_silo_dir, lens_id)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)}, head_only=head_only)
                    return
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)}, head_only=head_only)
                    return
                self._send_json(HTTPStatus.OK, data, head_only=head_only)
                return

            if path.startswith("/film/singapore/"):
                # Scene pack of the "Peeling Singapore" film: derived data lives in the silo, never in the repo (Art. 8).
                name = path.removeprefix("/film/singapore/")
                ctype = FILM_FILES.get(name)
                target = app.policy.local_silo_dir / "lenses" / "urban_av_sim_v2" / "film_singapore" / name
                if ctype is None or not target.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Film asset not found"}, head_only=head_only)
                    return
                self._send_bytes(HTTPStatus.OK, target.read_bytes(), ctype, head_only=head_only)
                return

            if path in ("/", "/index.html"):
                target = (app.web_dir / "index.html").resolve()
            elif path.startswith("/static/"):
                rel = path.removeprefix("/static/")
                target = (app.web_dir / rel).resolve()
                if not target.is_relative_to(app.web_dir.resolve()):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid static path"}, head_only=head_only)
                    return
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"}, head_only=head_only)
                return

            if not target.exists() or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Asset not found"}, head_only=head_only)
                return
            ctype, _ = mimetypes.guess_type(target.name)
            self._send_bytes(
                HTTPStatus.OK,
                target.read_bytes(),
                f"{ctype or 'application/octet-stream'}; charset=utf-8",
                head_only=head_only,
            )

        def do_GET(self) -> None:
            self._handle_read(head_only=False)

        def do_HEAD(self) -> None:
            self._handle_read(head_only=True)

        def do_POST(self) -> None:
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Read-only dashboard"})

    return MargaGridHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MargaGrid owner-only Tailnet dashboard server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8789)
    args = parser.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("Refusing to bind outside loopback (127.0.0.1)")
    app = DashboardApp()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"MargaGrid dashboard listening on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
