#!/usr/bin/env python3
"""MargaGrid resumable overnight autonomous orchestrator (100% local / owner-only)."""

from __future__ import annotations

import datetime
import json
import shutil
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

import yaml

from margagrid.analytics import compute_and_save_benchmarks
from margagrid.crash_ingest import (
    compile_crss_zip,
    compile_fars_zip,
    compile_socrata_city_crashes,
    compile_stats19_csv,
    compile_stats19_vehicles_csv,
    compile_uk_aadf_zip,
)
from margagrid.osm_compiler import (
    MultiBboxSpec,
    compile_multi_bbox_from_pbf,
    compile_pbf_to_spine,
    sha256_file,
)
from margagrid.policy import (
    check_disk_floor,
    check_drive_remote,
    check_scratch_cap,
    check_silo_cap,
    get_project_main_dir,
    load_policy,
)

INDIA_BACKBONE_HW = frozenset(
    {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"}
)

INDIA_SPECS = [
    MultiBboxSpec(region_id="india_mumbai", bbox=(18.88, 72.77, 19.35, 73.12)),
    MultiBboxSpec(region_id="india_bengaluru", bbox=(12.80, 77.45, 13.18, 77.80)),
    MultiBboxSpec(region_id="india_delhi_ncr", bbox=(28.40, 76.95, 28.88, 77.45)),
    MultiBboxSpec(
        region_id="india_nh_backbone",
        bbox=(6.0, 68.0, 37.5, 97.5),
        allowed_highways=INDIA_BACKBONE_HW,
    ),
]

METRO_OSM_JOBS = [
    ("new_york", "osm_new_york", "NewYork.osm.pbf", "https://download.bbbike.org/osm/bbbike/NewYork/NewYork.osm.pbf"),
    ("chicago", "osm_chicago", "Chicago.osm.pbf", "https://download.bbbike.org/osm/bbbike/Chicago/Chicago.osm.pbf"),
    ("toronto", "osm_toronto", "Toronto.osm.pbf", "https://download.bbbike.org/osm/bbbike/Toronto/Toronto.osm.pbf"),
    ("vancouver", "osm_vancouver", "Vancouver.osm.pbf", "https://download.bbbike.org/osm/bbbike/Vancouver/Vancouver.osm.pbf"),
    ("barcelona", "osm_barcelona", "Barcelona.osm.pbf", "https://download.bbbike.org/osm/bbbike/Barcelona/Barcelona.osm.pbf"),
    ("paris", "osm_paris", "Paris.osm.pbf", "https://download.bbbike.org/osm/bbbike/Paris/Paris.osm.pbf"),
    ("berlin", "osm_berlin", "Berlin.osm.pbf", "https://download.bbbike.org/osm/bbbike/Berlin/Berlin.osm.pbf"),
]


def _rclone_bin() -> str:
    return shutil.which("rclone") or "~/.local/bin/rclone"


def _load_lock(main_dir: Path) -> dict[str, Any]:
    return yaml.safe_load((main_dir / "SOURCES.lock.yaml").read_text(encoding="utf-8")) or {"schema_version": 1, "sources": {}}


def _save_lock(main_dir: Path, data: dict[str, Any]) -> None:
    (main_dir / "SOURCES.lock.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _log_event(log_path: Path, event: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    event.setdefault("ts", datetime.datetime.now(datetime.timezone.utc).isoformat())
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")


def _archive_verify_and_purge(
    local_file: Path,
    remote_dir: str,
    derived_paths: list[Path],
    source_id: str,
    url: str,
    category: str,
    region: str,
    license_str: str,
    main_dir: Path,
) -> None:
    if not all(p.exists() and p.stat().st_size > 0 for p in derived_paths):
        raise RuntimeError(f"Derived outputs missing for {source_id}")

    digest = sha256_file(local_file)
    size_bytes = local_file.stat().st_size
    rclone = _rclone_bin()
    subprocess.run(
        [rclone, "copy", str(local_file), remote_dir, "--transfers", "2", "--tpslimit", "4"],
        check=True,
    )
    lsjson = subprocess.run(
        [rclone, "lsjson", f"{remote_dir}/{local_file.name}"],
        capture_output=True,
        text=True,
        check=True,
    )
    items = json.loads(lsjson.stdout)
    if not items or int(items[0]["Size"]) != size_bytes:
        raise RuntimeError(f"Drive size verification failed for {local_file.name}")

    lock_data = _load_lock(main_dir)
    lock_data.setdefault("sources", {})[source_id] = {
        "source_id": source_id,
        "url": url,
        "category": category,
        "region": region,
        "sha256": digest,
        "size_bytes": size_bytes,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "license": license_str,
        "truth_tag": "MEASURED",
        "drive_raw_path": f"{remote_dir}/{local_file.name}",
        "local_derived_paths": [str(p) for p in derived_paths],
    }
    _save_lock(main_dir, lock_data)
    local_file.unlink()


def _download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["curl", "-fSL", "--retry", "3", "--retry-delay", "5", "-A", "MargaGrid/0.1", "-o", str(dst), url],
        check=True,
    )


def run_job(
    job_id: str,
    done_check: Path,
    fn,
    log_path: Path,
    policy,
) -> bool:
    if done_check.exists() and done_check.stat().st_size > 0:
        _log_event(log_path, {"job_id": job_id, "status": "skipped_existing", "target": str(done_check)})
        print(f"[SKIP] {job_id} already built ({done_check})", flush=True)
        return True

    check_disk_floor(policy)
    check_silo_cap(policy)
    print(f"[RUN]  {job_id} ...", flush=True)
    try:
        details = fn()
        check_scratch_cap(policy)
        _log_event(log_path, {"job_id": job_id, "status": "ok", **(details or {})})
        print(f"[OK]   {job_id}: {details}", flush=True)
        return True
    except Exception as exc:
        _log_event(
            log_path,
            {
                "job_id": job_id,
                "status": "error",
                "error": str(exc),
                "trace": traceback.format_exc(limit=4),
            },
        )
        print(f"[ERR]  {job_id}: {exc}", file=sys.stderr, flush=True)
        return False


def main() -> int:
    main_dir = get_project_main_dir()
    policy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir
    scratch = silo / "_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    log_path = silo / "_run_logs" / "overnight_20261217.jsonl"

    check_disk_floor(policy)
    check_silo_cap(policy)
    check_drive_remote(policy)

    rclone = _rclone_bin()
    subprocess.run([rclone, "mkdir", f"{policy.drive_remote}/raw/exposure/2026-12"], check=True)

    results: list[bool] = []

    # Phase A: India single-pass extraction from read-only linked india-261115.osm.pbf
    india_pbf = silo / "links" / "india-261115.osm.pbf"
    missing_india = [s for s in INDIA_SPECS if not (silo / "spine" / s.region_id / "manifest.json").exists()]
    if missing_india:
        def _do_india() -> dict[str, Any]:
            manifests = compile_multi_bbox_from_pbf(india_pbf, missing_india, silo / "spine")
            return {"regions": {k: {"edges": v.edge_count, "km": v.total_road_km} for k, v in manifests.items()}}
        results.append(run_job("phase_a_india_single_pass", silo / "spine" / "india_nh_backbone" / "manifest.json", _do_india, log_path, policy))
    else:
        _log_event(log_path, {"job_id": "phase_a_india_single_pass", "status": "skipped_existing"})
        results.append(True)

    # Phase B: 7 global metro OSM spines
    for region_id, source_id, fname, url in METRO_OSM_JOBS:
        out_dir = silo / "spine" / region_id
        def _do_metro(r=region_id, sid=source_id, fn=fname, u=url, od=out_dir) -> dict[str, Any]:
            raw_p = scratch / fn
            _download(u, raw_p)
            m = compile_pbf_to_spine(raw_p, od, r)
            derived = [od / "edges.parquet", od / "controls.parquet", od / "signals.parquet", od / "manifest.json"]
            _archive_verify_and_purge(
                raw_p, f"{policy.drive_remote}/raw/osm/2026-12", derived,
                sid, u, "osm_pbf", r, "OpenStreetMap ODbL 1.0 (BBBike extract)", main_dir,
            )
            return {"edges": m.edge_count, "controls": m.control_count, "km": m.total_road_km}
        results.append(run_job(f"phase_b_osm_{region_id}", out_dir / "manifest.json", _do_metro, log_path, policy))

    # Phase C: Multi-year FARS (2019-2023), CRSS (2021-2023), STATS19 (2021-2023), STATS19 Vehicles 2024, UK DfT AADF
    crashes_dir = silo / "reality" / "crashes"
    exposure_dir = silo / "reality" / "exposure"

    for yr in (2023, 2022, 2021, 2020, 2019):
        sid = f"us_fars_{yr}"
        fn = f"FARS{yr}NationalCSV.zip"
        url = f"https://static.nhtsa.gov/nhtsa/downloads/FARS/{yr}/National/{fn}"
        def _do_fars(y=yr, s=sid, f=fn, u=url) -> dict[str, Any]:
            raw_p = scratch / f
            _download(u, raw_p)
            summary = compile_fars_zip(raw_p, crashes_dir, year=y)
            derived = [crashes_dir / f"{s}_crashes.parquet", crashes_dir / f"{s}_vehicles.parquet", crashes_dir / f"{s}_manifest.json"]
            _archive_verify_and_purge(
                raw_p, f"{policy.drive_remote}/raw/crashes/2026-12", derived,
                s, u, "crash_zip", "us_national", "US Government Public Domain (NHTSA FARS)", main_dir,
            )
            return {"rows": summary.row_count, "vehicles": summary.vehicle_row_count}
        results.append(run_job(f"phase_c_{sid}", crashes_dir / f"{sid}_manifest.json", _do_fars, log_path, policy))

    for yr in (2023, 2022, 2021):
        sid = f"us_crss_{yr}"
        fn = f"CRSS{yr}CSV.zip"
        url = f"https://static.nhtsa.gov/nhtsa/downloads/CRSS/{yr}/{fn}"
        def _do_crss(y=yr, s=sid, f=fn, u=url) -> dict[str, Any]:
            raw_p = scratch / f
            _download(u, raw_p)
            summary = compile_crss_zip(raw_p, crashes_dir, year=y)
            derived = [crashes_dir / f"{s}_crashes.parquet", crashes_dir / f"{s}_vehicles.parquet", crashes_dir / f"{s}_manifest.json"]
            _archive_verify_and_purge(
                raw_p, f"{policy.drive_remote}/raw/crashes/2026-12", derived,
                s, u, "crash_zip", "us_national", "US Government Public Domain (NHTSA CRSS)", main_dir,
            )
            return {"rows": summary.row_count, "vehicles": summary.vehicle_row_count}
        results.append(run_job(f"phase_c_{sid}", crashes_dir / f"{sid}_manifest.json", _do_crss, log_path, policy))

    for yr in (2023, 2022, 2021):
        sid = f"uk_stats19_{yr}"
        fn = f"dft-road-casualty-statistics-collision-{yr}.csv"
        url = f"https://data.dft.gov.uk/road-accidents-safety-data/{fn}"
        def _do_s19(y=yr, s=sid, f=fn, u=url) -> dict[str, Any]:
            raw_p = scratch / f
            _download(u, raw_p)
            summary = compile_stats19_csv(raw_p, crashes_dir, year=y)
            derived = [crashes_dir / f"{s}_crashes.parquet", crashes_dir / f"{s}_manifest.json"]
            _archive_verify_and_purge(
                raw_p, f"{policy.drive_remote}/raw/crashes/2026-12", derived,
                s, u, "crash_csv", "uk_national", "UK Open Government Licence v3.0 (DfT STATS19)", main_dir,
            )
            return {"rows": summary.row_count, "valid_coords": summary.valid_coord_count}
        results.append(run_job(f"phase_c_{sid}", crashes_dir / f"{sid}_manifest.json", _do_s19, log_path, policy))

    # UK STATS19 Vehicles 2024
    def _do_s19_veh() -> dict[str, Any]:
        fn = "dft-road-casualty-statistics-vehicle-2024.csv"
        url = f"https://data.dft.gov.uk/road-accidents-safety-data/{fn}"
        raw_p = scratch / fn
        _download(url, raw_p)
        vcnt = compile_stats19_vehicles_csv(raw_p, crashes_dir, year=2024)
        derived = [crashes_dir / "uk_stats19_2024_vehicles.parquet"]
        _archive_verify_and_purge(
            raw_p, f"{policy.drive_remote}/raw/crashes/2026-12", derived,
            "uk_stats19_vehicles_2024", url, "crash_vehicle_csv", "uk_national",
            "UK Open Government Licence v3.0 (DfT STATS19)", main_dir,
        )
        return {"vehicles": vcnt}
    results.append(run_job("phase_c_uk_stats19_vehicles_2024", crashes_dir / "uk_stats19_2024_vehicles.parquet", _do_s19_veh, log_path, policy))

    # UK DfT AADF Traffic Exposure
    def _do_aadf() -> dict[str, Any]:
        fn = "dft_traffic_counts_aadf.zip"
        url = f"https://storage.googleapis.com/dft-statistics/road-traffic/downloads/data-gov-uk/{fn}"
        raw_p = scratch / fn
        _download(url, raw_p)
        summary = compile_uk_aadf_zip(raw_p, exposure_dir, min_year=2019)
        derived = [exposure_dir / "uk_dft_aadf_exposure.parquet", exposure_dir / "uk_dft_aadf_manifest.json"]
        _archive_verify_and_purge(
            raw_p, f"{policy.drive_remote}/raw/exposure/2026-12", derived,
            "uk_dft_aadf_exposure", url, "traffic_exposure_zip", "uk_national",
            "UK Open Government Licence v3.0 (DfT Road Traffic Counts)", main_dir,
        )
        return {"rows": summary.row_count}
    results.append(run_job("phase_c_uk_dft_aadf_exposure", exposure_dir / "uk_dft_aadf_manifest.json", _do_aadf, log_path, policy))

    # Phase D: US Municipal Injury Crash Feeds (SF & NYC)
    def _do_sf_city() -> dict[str, Any]:
        sid = "us_sf_injury_2020_2025"
        fn = "datasf_ubvf_ztfx_2020_2025.csv"
        url = "https://data.sfgov.org/resource/ubvf-ztfx.csv?%24limit=50000&%24where=collision_datetime%3E%3D'2020-01-01T00:00:00'"
        raw_p = scratch / fn
        _download(url, raw_p)
        summary = compile_socrata_city_crashes(raw_p, crashes_dir, sid, "US", "san_francisco")
        derived = [crashes_dir / f"{sid}_crashes.parquet", crashes_dir / f"{sid}_manifest.json"]
        _archive_verify_and_purge(
            raw_p, f"{policy.drive_remote}/raw/crashes/2026-12", derived,
            sid, url, "municipal_crash_csv", "san_francisco", "DataSF Open Data (SFPD/SFMTA)", main_dir,
        )
        return {"rows": summary.row_count, "valid_coords": summary.valid_coord_count}
    results.append(run_job("phase_d_us_sf_injury_2020_2025", crashes_dir / "us_sf_injury_2020_2025_manifest.json", _do_sf_city, log_path, policy))

    def _do_nyc_city() -> dict[str, Any]:
        sid = "us_nyc_collisions_2023_2025"
        fn = "nyc_h9gi_nx95_2023_2025.csv"
        url = "https://data.cityofnewyork.us/resource/h9gi-nx95.csv?$limit=150000&$where=crash_date>='2023-01-01T00:00:00'"
        raw_p = scratch / fn
        _download(url, raw_p)
        summary = compile_socrata_city_crashes(raw_p, crashes_dir, sid, "US", "new_york")
        derived = [crashes_dir / f"{sid}_crashes.parquet", crashes_dir / f"{sid}_manifest.json"]
        _archive_verify_and_purge(
            raw_p, f"{policy.drive_remote}/raw/crashes/2026-12", derived,
            sid, url, "municipal_crash_csv", "new_york", "NYC Open Data (NYPD Motor Vehicle Collisions)", main_dir,
        )
        return {"rows": summary.row_count, "valid_coords": summary.valid_coord_count}
    results.append(run_job("phase_d_us_nyc_collisions_2023_2025", crashes_dir / "us_nyc_collisions_2023_2025_manifest.json", _do_nyc_city, log_path, policy))

    # Step 3: Compute cross-city quantitative empirical benchmarks
    def _do_bench() -> dict[str, Any]:
        b = compute_and_save_benchmarks(silo)
        return {
            "regions": len(b["regional_scarcity"]),
            "fars_years": len(b["us_fars_annual"]),
            "london_risk_cells": len(b["london_exposure_risk"]),
            "h3_overlaps": len(b["h3_overlaps"]),
        }
    bench_out = silo / "analytics" / "benchmarks.json"
    # Always recompute benchmarks at end of run
    if bench_out.exists():
        bench_out.unlink()
    results.append(run_job("compute_benchmarks", bench_out, _do_bench, log_path, policy))

    ok_cnt = sum(1 for r in results if r)
    print(f"\nOVERNIGHT RUN SUMMARY: {ok_cnt}/{len(results)} jobs succeeded.", flush=True)
    return 0 if ok_cnt == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
