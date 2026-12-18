#!/usr/bin/env python3
"""MargaGrid Gate G5 Pipeline — Multimodal Spine (Rail/Port/Air/Logistics) & Freight Reality Ledger.

Enforces Constitution Art. 7 (disk floor >=115 GB, silo <=25 GB, scratch <=6 GB)
and Art. 8 (Drive-first, zero re-scrape of cached PBFs, SHA-256 lock, immediate scratch purge):

  1. Layer-0 Multimodal Spines (`${MARGADATA_DIR}/multimodal/<region_id>/`):
     - Pan-India national rail + ports + airports + freight yards directly from read-only
       `${MARGADATA_DIR}/links/india-261115.osm.pbf` (`india_national_multimodal`).
     - 6 Flagship Intermodal Gateways pulled from Drive cache (`gdrive:margagrid-lake/raw/osm/2026-12/`)
       into `_scratch/`, compiled in single pass, and immediately purged from `_scratch/`:
       `singapore`, `greater_london`, `new_york`, `chicago`, `toronto`, `vancouver`.
  2. Layer-1 Open Freight & Intermodal Flow Reality (`${MARGADATA_DIR}/reality/freight/`):
     - US BTS / FRED Monthly Intermodal Freight Indices (6 series: Freight TSI, Rail Carloads,
       Rail Intermodal, Truck Tonnage, Air Freight Ton-Miles, Deep Sea Freight PPI).
     - US BTS Land Port-of-Entry Border Freight (`keg4-3bc2`, US-Canada & US-Mexico trucks/trains).
     - World Bank 8-Country Port Container TEU, Rail Ton-km, and Air Freight Ton-km benchmarks.
  3. Recomputes `${MARGADATA_DIR}/analytics/benchmarks.json` with intermodal hub density,
     rail-road level-crossing conflict hotspots, and continental freight benchmarks.
"""

from __future__ import annotations

import datetime
import json
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from margagrid.analytics import compute_and_save_benchmarks
from margagrid.freight_ingest import (
    compile_bts_border_freight_csv,
    compile_fred_freight_indices,
    compile_worldbank_freight_jsons,
)
from margagrid.multimodal_compiler import compile_multimodal_from_pbf
from margagrid.osm_compiler import sha256_file
from margagrid.policy import (
    check_disk_floor,
    check_drive_remote,
    check_scratch_cap,
    check_silo_cap,
    dir_size_bytes_no_symlinks,
    get_project_main_dir,
    load_policy,
)

DRIVE_MULTIMODAL_HUBS: list[tuple[str, str]] = [
    ("singapore", "Singapore.osm.pbf"),
    ("greater_london", "greater-london-latest.osm.pbf"),
    ("new_york", "NewYork.osm.pbf"),
    ("chicago", "Chicago.osm.pbf"),
    ("toronto", "Toronto.osm.pbf"),
    ("vancouver", "Vancouver.osm.pbf"),
]


def _download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MargaGrid/0.5 (owner-local open-data research)"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp, dst.open("wb") as out:
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            out.write(chunk)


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


def main() -> int:
    t0 = time.monotonic()
    main_dir = get_project_main_dir()
    policy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir
    scratch = silo / "_scratch"
    mm_root = silo / "multimodal"
    freight_dir = silo / "reality" / "freight"
    month_tag = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m")

    free_gb = check_disk_floor(policy)
    silo_gb = check_silo_cap(policy)
    scratch_gb = check_scratch_cap(policy)
    check_drive_remote(policy)
    print(f"[PREFLIGHT] disk_free={free_gb:.2f} GB | silo={silo_gb*1024:.2f} MB | scratch={scratch_gb*1024:.2f} MB")

    # 1A. Pan-India Multimodal Rail/Port/Air/Logistics Spine from local read-only PBF
    india_mm = mm_root / "india_national"
    india_pbf = silo / "links" / "india-261115.osm.pbf"
    if not (india_mm / "manifest.json").exists() and india_pbf.exists():
        print("[RUN]  Compiling Pan-India Layer-0 Multimodal Spine from read-only local PBF ...")
        t1 = time.monotonic()
        man = compile_multimodal_from_pbf(
            india_pbf, "india_national", india_mm, source_sha="external-readonly-india-261115"
        )
        print(
            f"[OK]   india_national ({time.monotonic()-t1:.1f}s): rail={man['total_rail_km']:,.1f} km "
            f"(freight={man['freight_candidate_rail_km']:,.1f} km, elec={man['electrified_rail_pct']}%) "
            f"| hubs={man['hub_count']:,} {man['hub_type_counts']}"
        )
    else:
        print("[SKIP] india_national multimodal already compiled")

    # 1B. 6 Flagship Intermodal Gateways from Drive-cached OSM PBFs (zero upstream re-scrape)
    for region_id, pbf_name in DRIVE_MULTIMODAL_HUBS:
        out_dir = mm_root / region_id
        if (out_dir / "manifest.json").exists():
            print(f"[SKIP] {region_id} multimodal already compiled")
            continue
        local_pbf = scratch / pbf_name
        remote_pbf = f"{policy.drive_remote}/raw/osm/2026-12/{pbf_name}"
        print(f"[RUN]  {region_id} multimodal (Drive cache -> compile -> purge) ...")
        try:
            subprocess.run(["rclone", "copyto", remote_pbf, str(local_pbf)], check=True)
            man = compile_multimodal_from_pbf(local_pbf, region_id, out_dir)
            print(
                f"[OK]   {region_id:15s} rail={man['total_rail_km']:8.1f} km "
                f"(freight={man['freight_candidate_rail_km']:7.1f} km) | hubs={man['hub_count']:4d} {man['hub_type_counts']}"
            )
        finally:
            if local_pbf.exists():
                local_pbf.unlink()

    # 2A. US BTS / FRED Monthly Intermodal Freight Macro Ledger
    if not (freight_dir / "us_bts_fred_freight_indices.parquet").exists():
        print("[RUN]  US BTS / FRED Monthly Intermodal Freight Indices ...")
        fred_specs = {
            "TSIFRGHT": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=TSIFRGHT", "multimodal", "US BTS Freight Transportation Services Index (TSIFRGHT)"),
            "RAILFRTCARLOADS": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=RAILFRTCARLOADS", "rail", "US Rail Freight Carloads (RAILFRTCARLOADS)"),
            "RAILFRTINTERMODAL": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=RAILFRTINTERMODAL", "intermodal", "US Rail Freight Intermodal Traffic (RAILFRTINTERMODAL)"),
            "TRUCKD11": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=TRUCKD11", "truck", "US Truck Tonnage Index (TRUCKD11)"),
            "AIRRTMFMD11": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=AIRRTMFMD11", "air", "US Air Revenue Ton-Miles of Freight (AIRRTMFMD11)"),
            "PCU483111483111": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=PCU483111483111", "maritime", "US Deep Sea Freight Transportation PPI (PCU483111483111)"),
        }
        fred_local: dict[str, tuple[Path, str, str]] = {}
        tmp_f: list[Path] = []
        try:
            for sid, (url, mode, lbl) in fred_specs.items():
                dst = scratch / f"freight_{sid.lower()}.csv"
                _download(url, dst)
                tmp_f.append(dst)
                dp = _archive_to_drive(dst, f"{policy.drive_remote}/raw/freight/{month_tag}")
                _register_source(
                    main_dir, f"freight_{sid.lower()}", "us_national", "freight_macro_csv",
                    url, sha256_file(dst), dst.stat().st_size, dp,
                    "Public Domain (US BTS / BLS via FRED)",
                )
                fred_local[sid] = (dst, mode, lbl)
            man = compile_fred_freight_indices(fred_local, freight_dir)
            print(f"[OK]   us_bts_fred_freight_indices: {man['row_count']:,} monthly observations across {man['series_count']} series")
        finally:
            for p in tmp_f:
                p.unlink(missing_ok=True)
    else:
        print("[SKIP] us_bts_fred_freight_indices already compiled")

    # 2B. US BTS Land Port-of-Entry Border Freight (US-Canada & US-Mexico, 2023-2026)
    if not (freight_dir / "us_bts_border_freight.parquet").exists():
        print("[RUN]  US BTS Land Port-of-Entry Border Freight (keg4-3bc2) ...")
        u_bts = (
            "https://data.bts.gov/resource/keg4-3bc2.csv"
            "?%24limit=80000&%24order=date%20DESC"
            "&%24where=measure%20in('Trucks','Truck%20Containers%20Loaded','Truck%20Containers%20Empty','Trains','Rail%20Containers%20Loaded','Rail%20Containers%20Empty')"
        )
        raw_bts = scratch / "us_bts_keg4_3bc2_border_freight.csv"
        try:
            _download(u_bts, raw_bts)
            dp = _archive_to_drive(raw_bts, f"{policy.drive_remote}/raw/freight/{month_tag}")
            man = compile_bts_border_freight_csv(raw_bts, freight_dir)
            _register_source(
                main_dir, "us_bts_border_freight", "na_borders", "freight_border_csv",
                u_bts, sha256_file(raw_bts), raw_bts.stat().st_size, dp,
                "Public Domain (US Bureau of Transportation Statistics Border Crossing Data)",
            )
            print(f"[OK]   us_bts_border_freight: {man['row_count']:,} freight port-month records ({man['valid_coord_count']:,} geocoded)")
        finally:
            raw_bts.unlink(missing_ok=True)
    else:
        print("[SKIP] us_bts_border_freight already compiled")

    # 2C. World Bank 8-Country Freight & Port Container Benchmarks
    if not (freight_dir / "global_worldbank_freight.parquet").exists():
        print("[RUN]  World Bank 8-Country Port TEU / Rail Ton-km / Air Freight ...")
        wb_specs = {
            "IS.SHP.GOOD.TU": ("https://api.worldbank.org/v2/country/USA;CAN;GBR;FRA;DEU;ESP;IND;SGP/indicator/IS.SHP.GOOD.TU?format=json&per_page=1000", "maritime", "TEU"),
            "IS.RRS.GOOD.MT.K6": ("https://api.worldbank.org/v2/country/USA;CAN;GBR;FRA;DEU;ESP;IND;SGP/indicator/IS.RRS.GOOD.MT.K6?format=json&per_page=1000", "rail", "million_ton_km"),
            "IS.AIR.GOOD.MT.K1": ("https://api.worldbank.org/v2/country/USA;CAN;GBR;FRA;DEU;ESP;IND;SGP/indicator/IS.AIR.GOOD.MT.K1?format=json&per_page=1000", "air", "million_ton_km"),
        }
        wb_local: dict[str, tuple[Path, str, str]] = {}
        tmp_wb: list[Path] = []
        try:
            for ind, (url, mode, unit) in wb_specs.items():
                dst = scratch / f"wb_{ind.lower().replace('.', '_')}.json"
                _download(url, dst)
                tmp_wb.append(dst)
                dp = _archive_to_drive(dst, f"{policy.drive_remote}/raw/freight/{month_tag}")
                _register_source(
                    main_dir, f"wb_{ind.lower().replace('.', '_')}", "global_8", "freight_wdi_json",
                    url, sha256_file(dst), dst.stat().st_size, dp,
                    "CC-BY 4.0 (World Bank Open Data WDI)",
                )
                wb_local[ind] = (dst, mode, unit)
            man = compile_worldbank_freight_jsons(wb_local, freight_dir)
            print(f"[OK]   global_worldbank_freight: {man['row_count']:,} country-year rows ({len(man['countries'])} countries)")
        finally:
            for p in tmp_wb:
                p.unlink(missing_ok=True)
    else:
        print("[SKIP] global_worldbank_freight already compiled")

    # Purge any leftover scratch
    for item in scratch.iterdir():
        if item.is_file() or item.is_symlink():
            item.unlink()

    print("[RUN]  Recomputing analytics/benchmarks.json with Gate G5 multimodal & freight analytics ...")
    compute_and_save_benchmarks(silo)
    silo_mb = dir_size_bytes_no_symlinks(silo) / (1024**2)
    scratch_mb = dir_size_bytes_no_symlinks(scratch) / (1024**2)
    print(f"[DONE] Gate G5 completed in {time.monotonic()-t0:.2f}s | silo={silo_mb:.2f} MB | scratch={scratch_mb:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
