"""margactl CLI — automated MargaGrid Constitution, ingestion, compilation, and validation harness."""

from __future__ import annotations

import argparse
import datetime
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import duckdb
import yaml

from margagrid.crash_ingest import compile_crss_zip, compile_fars_zip, compile_stats19_csv
from margagrid.osm_compiler import compile_pbf_to_spine, sha256_file
from margagrid.policy import (
    PolicyViolationError,
    SiloPolicy,
    check_disk_floor,
    check_drive_remote,
    check_scratch_cap,
    check_silo_cap,
    dir_size_bytes_no_symlinks,
    get_project_main_dir,
    load_policy,
)

BARE_ESSENTIALS: dict[str, dict[str, str]] = {
    "osm_singapore": {
        "url": "https://download.bbbike.org/osm/bbbike/Singapore/Singapore.osm.pbf",
        "filename": "Singapore.osm.pbf",
        "category": "osm_pbf",
        "region": "singapore",
        "drive_subdir": "raw/osm/2026-12",
        "license": "OpenStreetMap ODbL 1.0 (BBBike extract)",
    },
    "osm_san_francisco": {
        "url": "https://download.bbbike.org/osm/bbbike/SanFrancisco/SanFrancisco.osm.pbf",
        "filename": "SanFrancisco.osm.pbf",
        "category": "osm_pbf",
        "region": "san_francisco",
        "drive_subdir": "raw/osm/2026-12",
        "license": "OpenStreetMap ODbL 1.0 (BBBike extract)",
    },
    "osm_greater_london": {
        "url": "https://download.geofabrik.de/europe/united-kingdom/england/greater-london-latest.osm.pbf",
        "filename": "greater-london-latest.osm.pbf",
        "category": "osm_pbf",
        "region": "greater_london",
        "drive_subdir": "raw/osm/2026-12",
        "license": "OpenStreetMap ODbL 1.0 (Geofabrik extract)",
    },
    "us_fars_2024": {
        "url": "https://static.nhtsa.gov/nhtsa/downloads/FARS/2024/National/FARS2024NationalCSV.zip",
        "filename": "FARS2024NationalCSV.zip",
        "category": "crash_zip",
        "region": "us_national",
        "drive_subdir": "raw/crashes/2026-12",
        "license": "US Government Public Domain (NHTSA FARS)",
    },
    "us_crss_2024": {
        "url": "https://static.nhtsa.gov/nhtsa/downloads/CRSS/2024/CRSS2024CSV.zip",
        "filename": "CRSS2024CSV.zip",
        "category": "crash_zip",
        "region": "us_national",
        "drive_subdir": "raw/crashes/2026-12",
        "license": "US Government Public Domain (NHTSA CRSS)",
    },
    "uk_stats19_2024": {
        "url": "https://data.dft.gov.uk/road-accidents-safety-data/dft-road-casualty-statistics-collision-2024.csv",
        "filename": "dft-road-casualty-statistics-collision-2024.csv",
        "category": "crash_csv",
        "region": "uk_national",
        "drive_subdir": "raw/crashes/2026-12",
        "license": "UK Open Government Licence v3.0 (DfT STATS19)",
    },
}

SPINE_MAP = {
    "singapore": ("osm_singapore", "Singapore.osm.pbf"),
    "san_francisco": ("osm_san_francisco", "SanFrancisco.osm.pbf"),
    "greater_london": ("osm_greater_london", "greater-london-latest.osm.pbf"),
}


def _load_lock() -> dict[str, Any]:
    lock_path = get_project_main_dir() / "SOURCES.lock.yaml"
    with lock_path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {"schema_version": 1, "sources": {}}


def _save_lock(lock_data: dict[str, Any]) -> None:
    lock_path = get_project_main_dir() / "SOURCES.lock.yaml"
    with lock_path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(lock_data, fh, sort_keys=False)


def _rclone_bin() -> str:
    return shutil.which("rclone") or "~/.local/bin/rclone"


def _archive_to_drive(local_file: Path, remote_dir: str) -> int:
    rclone = _rclone_bin()
    subprocess.run(
        [
            rclone,
            "copy",
            str(local_file),
            remote_dir,
            "--transfers",
            "2",
            "--tpslimit",
            "4",
        ],
        check=True,
    )
    lsjson = subprocess.run(
        [rclone, "lsjson", f"{remote_dir}/{local_file.name}"],
        capture_output=True,
        text=True,
        check=True,
    )
    items = json.loads(lsjson.stdout)
    if not items:
        raise RuntimeError(f"Drive verification failed: {remote_dir}/{local_file.name} not found")
    remote_size = int(items[0]["Size"])
    local_size = local_file.stat().st_size
    if remote_size != local_size:
        raise RuntimeError(
            f"Size mismatch for {local_file.name}: local={local_size} remote={remote_size}"
        )
    return remote_size


def _ensure_raw_file(source_id: str, policy: SiloPolicy) -> Path:
    meta = BARE_ESSENTIALS[source_id]
    scratch = policy.local_silo_dir / "_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    local_file = scratch / meta["filename"]
    if local_file.exists() and local_file.stat().st_size > 0:
        return local_file

    remote_file = f"{policy.drive_remote}/{meta['drive_subdir']}/{meta['filename']}"
    rclone = _rclone_bin()
    probe = subprocess.run([rclone, "lsjson", remote_file], capture_output=True, text=True, check=False)
    if probe.returncode == 0 and probe.stdout.strip() not in ("", "[]"):
        print(f"  -> Restoring {meta['filename']} from {remote_file}...")
        subprocess.run([rclone, "copy", remote_file, str(scratch)], check=True)
        return local_file

    raise FileNotFoundError(
        f"Raw file missing locally and on Drive ({local_file}). Run `margactl fetch-bare-essentials` first."
    )


def cmd_preflight(policy: SiloPolicy) -> int:
    free_gb = check_disk_floor(policy)
    silo_gb = check_silo_cap(policy)
    scratch_gb = check_scratch_cap(policy)
    check_drive_remote(policy)
    print(
        f"PREFLIGHT OK | disk_free={free_gb:.2f} GB (floor {policy.disk_floor_gb:.1f}) | "
        f"silo={silo_gb:.3f} GB (cap {policy.local_silo_cap_gb:.1f}) | "
        f"scratch={scratch_gb:.3f} GB (cap {policy.scratch_cap_gb:.1f}) | "
        f"drive={policy.drive_remote} OK"
    )
    return 0


def cmd_fetch_bare_essentials(policy: SiloPolicy) -> int:
    cmd_preflight(policy)
    scratch = policy.local_silo_dir / "_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    lock_data = _load_lock()
    sources = lock_data.setdefault("sources", {})

    for source_id, meta in BARE_ESSENTIALS.items():
        check_disk_floor(policy)
        local_file = scratch / meta["filename"]
        print(f"[{source_id}] Downloading {meta['url']} ...")
        subprocess.run(
            [
                "curl",
                "-fSL",
                "--retry",
                "3",
                "-A",
                "MargaGrid/0.1",
                "-o",
                str(local_file),
                meta["url"],
            ],
            check=True,
        )
        check_scratch_cap(policy)
        digest = sha256_file(local_file)
        size_bytes = local_file.stat().st_size
        remote_dir = f"{policy.drive_remote}/{meta['drive_subdir']}"
        print(f"[{source_id}] Archiving to {remote_dir} ({size_bytes:,} bytes)...")
        _archive_to_drive(local_file, remote_dir)

        sources[source_id] = {
            "source_id": source_id,
            "url": meta["url"],
            "category": meta["category"],
            "region": meta["region"],
            "sha256": digest,
            "size_bytes": size_bytes,
            "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "license": meta["license"],
            "truth_tag": "MEASURED",
            "drive_raw_path": f"{remote_dir}/{meta['filename']}",
            "local_derived_paths": sources.get(source_id, {}).get("local_derived_paths", []),
        }
        _save_lock(lock_data)
        print(f"[{source_id}] Verified SHA-256={digest[:12]}... & Drive archive match.")

    return 0


def cmd_compile_spine(policy: SiloPolicy, region: str) -> int:
    check_disk_floor(policy)
    check_silo_cap(policy)
    if region not in SPINE_MAP:
        raise ValueError(f"Unknown spine region '{region}'. Choose from: {list(SPINE_MAP)}")
    source_id, _ = SPINE_MAP[region]
    pbf_path = _ensure_raw_file(source_id, policy)
    out_dir = policy.local_silo_dir / "spine" / region
    print(f"[spine:{region}] Compiling {pbf_path.name} -> {out_dir} ...")
    manifest = compile_pbf_to_spine(pbf_path, out_dir, region)

    lock_data = _load_lock()
    if source_id in lock_data.get("sources", {}):
        lock_data["sources"][source_id]["local_derived_paths"] = [
            str(out_dir / "edges.parquet"),
            str(out_dir / "controls.parquet"),
            str(out_dir / "signals.parquet"),
            str(out_dir / "manifest.json"),
        ]
        _save_lock(lock_data)

    print(
        f"[spine:{region}] OK edges={manifest.edge_count:,} "
        f"(drivable={manifest.drivable_edge_count:,}, private={manifest.private_edge_count:,}) "
        f"controls={manifest.control_count:,} road_km={manifest.total_road_km:,.2f} "
        f"maxspeed_meas={manifest.epistemic_coverage.get('maxspeed_measured_pct', 0):.1f}% "
        f"lanes_meas={manifest.epistemic_coverage.get('lanes_measured_pct', 0):.1f}%"
    )
    return 0


def cmd_compile_crashes(policy: SiloPolicy, dataset: str) -> int:
    check_disk_floor(policy)
    check_silo_cap(policy)
    out_dir = policy.local_silo_dir / "reality" / "crashes"
    if dataset == "us_fars_2024":
        raw_path = _ensure_raw_file("us_fars_2024", policy)
        summary = compile_fars_zip(raw_path, out_dir, year=2024)
        derived = [
            str(out_dir / "us_fars_2024_crashes.parquet"),
            str(out_dir / "us_fars_2024_vehicles.parquet"),
            str(out_dir / "us_fars_2024_manifest.json"),
        ]
    elif dataset == "us_crss_2024":
        raw_path = _ensure_raw_file("us_crss_2024", policy)
        summary = compile_crss_zip(raw_path, out_dir, year=2024)
        derived = [
            str(out_dir / "us_crss_2024_crashes.parquet"),
            str(out_dir / "us_crss_2024_vehicles.parquet"),
            str(out_dir / "us_crss_2024_manifest.json"),
        ]
    elif dataset == "uk_stats19_2024":
        raw_path = _ensure_raw_file("uk_stats19_2024", policy)
        summary = compile_stats19_csv(raw_path, out_dir, year=2024)
        derived = [
            str(out_dir / "uk_stats19_2024_crashes.parquet"),
            str(out_dir / "uk_stats19_2024_manifest.json"),
        ]
    else:
        raise ValueError(f"Unknown crash dataset '{dataset}'.")

    lock_data = _load_lock()
    if dataset in lock_data.get("sources", {}):
        lock_data["sources"][dataset]["local_derived_paths"] = derived
        _save_lock(lock_data)

    print(
        f"[crashes:{dataset}] OK rows={summary.row_count:,} "
        f"valid_coords={summary.valid_coord_count:,} vehicles={summary.vehicle_row_count:,}"
    )
    return 0


def cmd_purge_scratch(policy: SiloPolicy) -> int:
    """Purge raw files in _scratch ONLY after verifying Drive archive + derived Parquet exist."""
    lock_data = _load_lock()
    sources = lock_data.get("sources", {})
    scratch = policy.local_silo_dir / "_scratch"
    rclone = _rclone_bin()
    removed = 0

    for source_id, meta in BARE_ESSENTIALS.items():
        local_file = scratch / meta["filename"]
        if not local_file.exists():
            continue
        rec = sources.get(source_id)
        if not rec:
            raise PolicyViolationError(f"Refusing purge of {local_file}: missing from SOURCES.lock.yaml")
        derived = [Path(p) for p in rec.get("local_derived_paths", [])]
        if not derived or not all(p.exists() and p.stat().st_size > 0 for p in derived):
            raise PolicyViolationError(f"Refusing purge of {local_file}: derived Parquet missing")

        drive_path = rec["drive_raw_path"]
        lsjson = subprocess.run([rclone, "lsjson", drive_path], capture_output=True, text=True, check=True)
        items = json.loads(lsjson.stdout)
        if not items or int(items[0]["Size"]) != local_file.stat().st_size:
            raise PolicyViolationError(f"Refusing purge of {local_file}: Drive archive verification failed")

        local_file.unlink()
        removed += 1
        print(f"[purge-scratch] Verified Drive + Parquet, deleted raw {local_file.name}")

    print(f"[purge-scratch] Removed {removed} raw file(s). Scratch size now {dir_size_bytes_no_symlinks(scratch) / (1024**2):.2f} MB")
    return 0


def cmd_status(policy: SiloPolicy) -> int:
    free_gb = check_disk_floor(policy)
    silo_mb = dir_size_bytes_no_symlinks(policy.local_silo_dir) / (1024**2)
    scratch_mb = dir_size_bytes_no_symlinks(policy.local_silo_dir / "_scratch") / (1024**2)
    print(f"=== MargaGrid Status ===")
    print(f"Disk free (/):   {free_gb:.2f} GB (floor {policy.disk_floor_gb:.1f} GB)")
    print(f"Local silo:      {silo_mb:.2f} MB / {policy.local_silo_cap_gb * 1024:.0f} MB ({policy.local_silo_dir})")
    print(f"Scratch used:    {scratch_mb:.2f} MB / {policy.scratch_cap_gb * 1024:.0f} MB")

    spine_root = policy.local_silo_dir / "spine"
    if spine_root.exists():
        print("\n[Layer 0 — OSM Spines]")
        for mpath in sorted(spine_root.glob("*/manifest.json")):
            m = json.loads(mpath.read_text(encoding="utf-8"))
            print(
                f"  - {m['region_id']:15s} edges={m['edge_count']:7,d} (drivable={m['drivable_edge_count']:7,d}) "
                f"signals={m['signal_count']:5,d} road_km={m['total_road_km']:8.2f}"
            )

    crash_root = policy.local_silo_dir / "reality" / "crashes"
    if crash_root.exists():
        print("\n[Layer 1 — Crash Datasets]")
        for mpath in sorted(crash_root.glob("*_manifest.json")):
            m = json.loads(mpath.read_text(encoding="utf-8"))
            print(
                f"  - {m['dataset_id']:15s} rows={m['row_count']:7,d} "
                f"valid_coords={m['valid_coord_count']:7,d} vehicles={m['vehicle_row_count']:7,d} "
                f"({m['geocoding_level']})"
            )

    sf_edges = spine_root / "san_francisco" / "edges.parquet"
    fars_crashes = crash_root / "us_fars_2024_crashes.parquet"
    lon_edges = spine_root / "greater_london" / "edges.parquet"
    uk_crashes = crash_root / "uk_stats19_2024_crashes.parquet"
    if sf_edges.exists() and fars_crashes.exists() and lon_edges.exists() and uk_crashes.exists():
        con = duckdb.connect(database=":memory:")
        sf_matches = con.execute(
            f"""
            SELECT COUNT(DISTINCT c.event_id)
            FROM '{fars_crashes.as_posix()}' c
            JOIN (SELECT DISTINCT h3_r8 FROM '{sf_edges.as_posix()}') e ON c.h3_r8 = e.h3_r8
            WHERE c.has_valid_coords
            """
        ).fetchone()[0]
        lon_matches = con.execute(
            f"""
            SELECT COUNT(DISTINCT c.event_id)
            FROM '{uk_crashes.as_posix()}' c
            JOIN (SELECT DISTINCT h3_r8 FROM '{lon_edges.as_posix()}') e ON c.h3_r8 = e.h3_r8
            WHERE c.has_valid_coords
            """
        ).fetchone()[0]
        con.close()
        print("\n[Cross-Layer H3-r8 Spatial Joins]")
        print(f"  - US FARS 2024 fatal crashes in SF H3-r8 cells:       {sf_matches:,}")
        print(f"  - UK STATS19 2024 crashes in London H3-r8 cells:      {lon_matches:,}")
    return 0


def cmd_validate() -> int:
    main_dir = get_project_main_dir()
    pytest_bin = main_dir / ".venv" / "bin" / "pytest"
    res = subprocess.run([str(pytest_bin), "-v"], cwd=str(main_dir), check=False)
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="margactl", description="MargaGrid governance & pipeline harness")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preflight", help="Check disk floor, silo cap, scratch cap, and Drive remote")
    sub.add_parser("fetch-bare-essentials", help="Download bare-essential datasets and archive to Drive")
    p_spine = sub.add_parser("compile-spine", help="Compile an OSM PBF into Layer-0 ZSTD Parquet")
    p_spine.add_argument("region", choices=sorted(SPINE_MAP))
    p_crash = sub.add_parser("compile-crashes", help="Compile a crash dataset into Layer-1 ZSTD Parquet")
    p_crash.add_argument("dataset", choices=["us_fars_2024", "us_crss_2024", "uk_stats19_2024"])
    sub.add_parser("purge-scratch", help="Delete local raw files after verifying Drive + Parquet")
    sub.add_parser("status", help="Show Tier-0 silo metrics, manifests, and H3 joins")
    sub.add_parser("validate", help="Run pytest unit and integration suite")

    args = parser.parse_args(argv)
    policy = load_policy()
    try:
        if args.cmd == "preflight":
            return cmd_preflight(policy)
        if args.cmd == "fetch-bare-essentials":
            return cmd_fetch_bare_essentials(policy)
        if args.cmd == "compile-spine":
            return cmd_compile_spine(policy, args.region)
        if args.cmd == "compile-crashes":
            return cmd_compile_crashes(policy, args.dataset)
        if args.cmd == "purge-scratch":
            return cmd_purge_scratch(policy)
        if args.cmd == "status":
            return cmd_status(policy)
        if args.cmd == "validate":
            return cmd_validate()
    except PolicyViolationError as exc:
        print(f"POLICY VIOLATION: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
