#!/usr/bin/env python3
"""MargaGrid Gate G2 Vertical-Slice Pipeline (Layer 1 Reality Ledger).

Executes Gate G2 for our 2-city vertical slice (Greater London + New York City):
  1. Downloads, SHA-256 locks, Drive-archives, compiles to ZSTD Parquet, and purges scratch for:
     - UK DfT STATS19 Vehicles (2021, 2022, 2023) -> completes 2021-2024 UK fleet ledger
     - UK DfT STATS19 Casualties (2023, 2024) -> VRU lethality breakdown (Pedestrian/Cyclist/Moto/Car)
     - NYC DOT Automated Traffic Volume Counts (7ym2-wayt, 2023-2026) -> measured NA traffic exposure
  2. Runs GEOS C++ STRtree point-to-edge & traffic-control snapping for:
     - Greater London (STATS19 2021-2024 + UK DfT AADF exposure)
     - New York City (NYPD 2023-2025 + NYC DOT measured volume exposure)
  3. Recomputes ${MARGADATA_DIR}/analytics/benchmarks.json including the empirical
     Data-Scarcity Tax report, edge-snapped road-class risk, NYC measured exposure risk,
     and US/UK vehicle-mix + VRU lethality tables.
"""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from margagrid.analytics import compute_and_save_benchmarks
from margagrid.crash_ingest import (
    compile_nyc_dot_traffic_counts_csv,
    compile_stats19_casualties_csv,
    compile_stats19_vehicles_csv,
)
from margagrid.osm_compiler import sha256_file
from margagrid.policy import (
    SiloPolicy,
    check_disk_floor,
    check_drive_remote,
    check_scratch_cap,
    check_silo_cap,
    dir_size_bytes_no_symlinks,
    get_project_main_dir,
    load_policy,
)
from margagrid.snapping import snap_crashes_to_spine, snap_exposure_to_spine


def _download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "curl", "-fL", "--retry", "3", "--retry-delay", "3",
            "--connect-timeout", "20", "--max-time", "300",
            "-A", "MargaGrid/0.2 (owner-local open-data research)",
            "-o", str(dst), url,
        ],
        check=True,
    )


def _archive_to_drive(local_file: Path, remote_dir: str) -> str:
    remote_path = f"{remote_dir.rstrip('/')}/{local_file.name}"
    subprocess.run(["rclone", "copyto", str(local_file), remote_path], check=True)
    res = subprocess.run(
        ["rclone", "lsjson", remote_path],
        check=True, capture_output=True, text=True,
    )
    items = json.loads(res.stdout)
    if not items or int(items[0].get("Size", -1)) != local_file.stat().st_size:
        raise RuntimeError(f"Drive size mismatch for {remote_path}")
    return remote_path


def _register_source(
    main_dir: Path,
    source_id: str,
    region: str,
    category: str,
    url: str,
    sha256: str,
    size_bytes: int,
    drive_raw_path: str,
    license_str: str,
) -> None:
    lock_path = main_dir / "SOURCES.lock.yaml"
    data = yaml.safe_load(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {}
    sources: dict[str, Any] = data.get("sources") or {}
    sources[source_id] = {
        "source_id": source_id,
        "region": region,
        "category": category,
        "url": url,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "sha256": sha256,
        "size_bytes": size_bytes,
        "drive_raw_path": drive_raw_path,
        "license": license_str,
        "truth_tag": "MEASURED",
    }
    data["sources"] = sources
    lock_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _purge_scratch(scratch_dir: Path) -> None:
    if not scratch_dir.exists():
        return
    for item in scratch_dir.iterdir():
        if item.is_file() or item.is_symlink():
            item.unlink()


def main() -> int:
    main_dir = get_project_main_dir()
    policy: SiloPolicy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir
    scratch = silo / "_scratch"
    crashes_dir = silo / "reality" / "crashes"
    exposure_dir = silo / "reality" / "exposure"
    month_tag = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m")

    # Preflight Constitution Art. 7 checks (raise PolicyViolation on abort)
    free_gb = check_disk_floor(policy)
    silo_gb = check_silo_cap(policy)
    scratch_gb = check_scratch_cap(policy)
    check_drive_remote(policy)
    print(f"[PREFLIGHT] disk_free={free_gb:.2f} GB | silo={silo_gb*1024:.2f} MB | scratch={scratch_gb*1024:.2f} MB")

    log_path = silo / "_run_logs" / "g2_pipeline.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def log_ev(payload: dict[str, Any]) -> None:
        payload["ts"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload) + "\n")

    # 1. UK STATS19 Vehicles 2021-2023
    for yr in (2021, 2022, 2023):
        out_pq = crashes_dir / f"uk_stats19_{yr}_vehicles.parquet"
        if out_pq.exists():
            print(f"[SKIP] uk_stats19_{yr}_vehicles already compiled")
            continue
        url = f"https://data.dft.gov.uk/road-accidents-safety-data/dft-road-casualty-statistics-vehicle-{yr}.csv"
        raw = scratch / f"dft-road-casualty-statistics-vehicle-{yr}.csv"
        print(f"[RUN]  uk_stats19_{yr}_vehicles ...")
        try:
            _download(url, raw)
            sha = sha256_file(raw)
            sz = raw.stat().st_size
            drive_p = _archive_to_drive(raw, f"{policy.drive_remote}/raw/crashes/{month_tag}")
            cnt = compile_stats19_vehicles_csv(raw, crashes_dir, year=yr)
            _register_source(
                main_dir, f"uk_stats19_{yr}_vehicles", "uk_national", "crash_vehicles_csv",
                url, sha, sz, drive_p, "UK Open Government Licence v3.0 (DfT STATS19 Vehicles)",
            )
            print(f"[OK]   uk_stats19_{yr}_vehicles: {cnt:,} rows (archived to Drive)")
            log_ev({"job": f"uk_stats19_{yr}_vehicles", "status": "ok", "rows": cnt, "sha256": sha})
        finally:
            if raw.exists():
                raw.unlink()

    # 2. UK STATS19 Casualties 2023-2024 (VRU lethality)
    for yr in (2023, 2024):
        out_pq = crashes_dir / f"uk_stats19_{yr}_casualties.parquet"
        if out_pq.exists():
            print(f"[SKIP] uk_stats19_{yr}_casualties already compiled")
            continue
        url = f"https://data.dft.gov.uk/road-accidents-safety-data/dft-road-casualty-statistics-casualty-{yr}.csv"
        raw = scratch / f"dft-road-casualty-statistics-casualty-{yr}.csv"
        print(f"[RUN]  uk_stats19_{yr}_casualties ...")
        try:
            _download(url, raw)
            sha = sha256_file(raw)
            sz = raw.stat().st_size
            drive_p = _archive_to_drive(raw, f"{policy.drive_remote}/raw/crashes/{month_tag}")
            cnt = compile_stats19_casualties_csv(raw, crashes_dir, year=yr)
            _register_source(
                main_dir, f"uk_stats19_{yr}_casualties", "uk_national", "crash_casualties_csv",
                url, sha, sz, drive_p, "UK Open Government Licence v3.0 (DfT STATS19 Casualties)",
            )
            print(f"[OK]   uk_stats19_{yr}_casualties: {cnt:,} rows (archived to Drive)")
            log_ev({"job": f"uk_stats19_{yr}_casualties", "status": "ok", "rows": cnt, "sha256": sha})
        finally:
            if raw.exists():
                raw.unlink()

    # 3. NYC DOT Automated Traffic Volume Counts (7ym2-wayt, 2023-2026)
    nyc_exp_pq = exposure_dir / "us_nyc_dot_traffic_exposure.parquet"
    if not nyc_exp_pq.exists():
        # Fetch recent 2023-2026 15-min count observations (300,000 rows covers ~3,000+ segment-days across all 5 boroughs)
        url = (
            "https://data.cityofnewyork.us/resource/7ym2-wayt.csv"
            "?%24limit=300000&%24where=yr%3E%3D2023&%24order=yr%20DESC,m%20DESC,d%20DESC"
        )
        raw = scratch / "nyc_dot_7ym2_wayt_2023_2026.csv"
        print("[RUN]  us_nyc_dot_traffic_exposure ...")
        try:
            _download(url, raw)
            sha = sha256_file(raw)
            sz = raw.stat().st_size
            drive_p = _archive_to_drive(raw, f"{policy.drive_remote}/raw/exposure/{month_tag}")
            summ = compile_nyc_dot_traffic_counts_csv(raw, exposure_dir, "us_nyc_dot_traffic_exposure")
            _register_source(
                main_dir, "us_nyc_dot_traffic_exposure", "new_york", "traffic_exposure_csv",
                url, sha, sz, drive_p, "NYC Open Data (NYC DOT Automated Traffic Volume Counts 7ym2-wayt)",
            )
            print(f"[OK]   us_nyc_dot_traffic_exposure: {summ.row_count:,} segment-years ({summ.valid_coord_count:,} geocoded)")
            log_ev({"job": "us_nyc_dot_traffic_exposure", "status": "ok", "rows": summ.row_count, "valid_coords": summ.valid_coord_count, "sha256": sha})
        finally:
            if raw.exists():
                raw.unlink()
    else:
        print("[SKIP] us_nyc_dot_traffic_exposure already compiled")

    _purge_scratch(scratch)

    # 4. Edge & Junction Snapping (2-city vertical slice: Greater London + NYC)
    print("[RUN]  Snapping Greater London crashes & UK DfT AADF exposure ...")
    lon_s = snap_crashes_to_spine("greater_london", sorted(crashes_dir.glob("uk_stats19_*_crashes.parquet")), silo)
    lon_e = snap_exposure_to_spine("greater_london", exposure_dir / "uk_dft_aadf_exposure.parquet", "uk_dft_aadf", silo)
    print(f"[OK]   London crashes snapped: {lon_s['row_count']:,} ({lon_s['matched_pct']}% matched, median {lon_s['median_snap_dist_m']}m)")
    print(f"[OK]   London AADF snapped:    {lon_e['matched_count']:,}/{lon_e['rows_in_bbox']:,} ({lon_e['matched_pct']}%)")

    print("[RUN]  Snapping NYC crashes & NYC DOT traffic exposure ...")
    nyc_s = snap_crashes_to_spine("new_york", [crashes_dir / "us_nyc_collisions_2023_2025_crashes.parquet"], silo)
    nyc_e = snap_exposure_to_spine("new_york", nyc_exp_pq, "us_nyc_dot_traffic", silo)
    print(f"[OK]   NYC crashes snapped:    {nyc_s['row_count']:,} ({nyc_s['matched_pct']}% matched, median {nyc_s['median_snap_dist_m']}m)")
    print(f"[OK]   NYC DOT vol snapped:    {nyc_e['matched_count']:,}/{nyc_e['rows_in_bbox']:,} ({nyc_e['matched_pct']}%)")

    # 5. Recompute benchmarks
    print("[RUN]  Recomputing analytics/benchmarks.json ...")
    b = compute_and_save_benchmarks(silo)
    silo_mb = dir_size_bytes_no_symlinks(silo) / (1024**2)
    scratch_mb = dir_size_bytes_no_symlinks(scratch) / (1024**2)
    print(f"[DONE] silo={silo_mb:.2f} MB | scratch={scratch_mb:.2f} MB | keys={list(b.keys())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
