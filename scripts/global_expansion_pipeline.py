#!/usr/bin/env python3
"""MargaGrid Global Tier-1 Expansion Pipeline (Africa, South America, SE Asia).

Strictly obeys MargaGrid's 10-Article Constitution:
  - Art. 2: MEASURED vs. ESTIMATED truth tags on every derived table
  - Art. 4: Paired with regional data_audit/*.yaml scarcity ledgers
  - Art. 7: Pre-flight disk floor (>=50 GB), local silo cap (<=25 GB), scratch cap (<=6 GB),
            polite nice/ionice execution, immediate raw PBF purge after compilation
  - Art. 8: SHA-256 locked in SOURCES.lock.yaml and Drive-archived to gdrive:margagrid-lake/raw/

Targets:
  1. Layer-0 OSM Road Spines + Layer-0 Multimodal Rail/Port/Air Spines (6 flagship cities):
     - South America: sao_paulo (Geofabrik Brazil Sudeste bbox), bogota (BBBike extract)
     - SE Asia (joining singapore): jakarta (Geofabrik Indonesia Java bbox), bangkok (BBBike extract)
     - Africa: johannesburg (BBBike extract), nairobi (Geofabrik Kenya bbox)
  2. Layer-1 Global Freight & Road-Safety Mortality Ledger (23 flagship countries across 6 regions):
     - World Bank WDI IS.SHP.GOOD.TU, IS.RRS.GOOD.MT.K6, IS.AIR.GOOD.MT.K1 (MEASURED)
     - World Bank / WHO SH.STA.TRAF.P5 Road Traffic Mortality per 100k (ESTIMATED)
  3. Layer-1 Verified Open Geocoded Crash Feed — Brazil PRF Federal Highways (2024 & 2025):
     - Official gov.br/prf datatran2024 & datatran2025 ZIPs -> ZSTD Parquet + São Paulo edge snapping
"""

from __future__ import annotations

import datetime
import json
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from margagrid.analytics import compute_and_save_benchmarks
from margagrid.crash_ingest import compile_brazil_prf_zip
from margagrid.freight_ingest import (
    compile_worldbank_freight_jsons,
    compile_worldbank_road_safety_json,
)
from margagrid.multimodal_compiler import compile_multimodal_from_pbf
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
    dir_size_bytes_no_symlinks,
    get_project_main_dir,
    load_policy,
)
from margagrid.snapping import snap_crashes_to_spine

# (region_id, source_id, pbf_filename, url, bbox_or_None, license_str)
GLOBAL_OSM_TARGETS: list[tuple[str, str, str, str, tuple[float, float, float, float] | None, str]] = [
    (
        "bogota",
        "osm_bogota",
        "Bogota.osm.pbf",
        "https://download.bbbike.org/osm/bbbike/Bogota/Bogota.osm.pbf",
        None,
        "OpenStreetMap ODbL 1.0 (BBBike extract)",
    ),
    (
        "bangkok",
        "osm_bangkok",
        "Bangkok.osm.pbf",
        "https://download.bbbike.org/osm/bbbike/Bangkok/Bangkok.osm.pbf",
        None,
        "OpenStreetMap ODbL 1.0 (BBBike extract)",
    ),
    (
        "johannesburg",
        "osm_johannesburg",
        "Johannesburg.osm.pbf",
        "https://download.bbbike.org/osm/bbbike/Johannesburg/Johannesburg.osm.pbf",
        None,
        "OpenStreetMap ODbL 1.0 (BBBike extract)",
    ),
    (
        "nairobi",
        "osm_nairobi_kenya",
        "kenya-latest.osm.pbf",
        "https://download.geofabrik.de/africa/kenya-latest.osm.pbf",
        (-1.46, 36.65, -1.14, 37.05),
        "OpenStreetMap ODbL 1.0 (Geofabrik Kenya extract, Nairobi metro bbox)",
    ),
    (
        "sao_paulo",
        "osm_sao_paulo_sudeste",
        "sudeste-latest.osm.pbf",
        "https://download.geofabrik.de/south-america/brazil/sudeste-latest.osm.pbf",
        (-23.85, -46.95, -23.35, -46.30),
        "OpenStreetMap ODbL 1.0 (Geofabrik Brazil Sudeste extract, Greater Sao Paulo bbox)",
    ),
    (
        "jakarta",
        "osm_jakarta_java",
        "java-latest.osm.pbf",
        "https://download.geofabrik.de/asia/indonesia/java-latest.osm.pbf",
        (-6.45, 106.60, -6.05, 107.05),
        "OpenStreetMap ODbL 1.0 (Geofabrik Indonesia Java extract, Greater Jakarta bbox)",
    ),
]

WB_23_COUNTRIES = (
    "USA;CAN;GBR;FRA;DEU;ESP;IND;SGP;"
    "ZAF;KEN;NGA;EGY;MAR;"
    "BRA;COL;CHL;PER;ARG;"
    "IDN;THA;VNM;MYS;PHL"
)

# Official Brazil PRF federal highway crash ZIPs linked from:
# https://www.gov.br/prf/pt-br/acesso-a-informacao/dados-abertos/dados-abertos-da-prf
BRAZIL_PRF_FEEDS: list[tuple[int, str, str]] = [
    (
        2024,
        "br_prf_datatran2024.zip",
        "https://drive.usercontent.google.com/download?id=14lB0vqMFkaZj8HZ44b0njYgxs9nAN8KO&export=download&confirm=t",
    ),
    (
        2025,
        "br_prf_datatran2025.zip",
        "https://drive.usercontent.google.com/download?id=1-G3MdmHBt6CprDwcW99xxC4BZ2DU5ryR&export=download&confirm=t",
    ),
]


def _rclone_bin() -> str:
    return shutil.which("rclone") or "~/.local/bin/rclone"


def _download_curl(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "curl",
            "-fSL",
            "--retry",
            "3",
            "--retry-delay",
            "5",
            "-A",
            "MargaGrid/0.6 (owner-local open-data research)",
            "-o",
            str(dst),
            url,
        ],
        check=True,
    )


def _download_url(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MargaGrid/0.6 (owner-local open-data research)"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp, dst.open("wb") as out:
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            out.write(chunk)


def _archive_to_drive(local_file: Path, remote_dir: str) -> str:
    rclone = _rclone_bin()
    remote_path = f"{remote_dir.rstrip('/')}/{local_file.name}"
    subprocess.run(
        [rclone, "copyto", str(local_file), remote_path, "--transfers", "2", "--tpslimit", "4"],
        check=True,
    )
    res = subprocess.run(
        [rclone, "lsjson", remote_path],
        check=True,
        capture_output=True,
        text=True,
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
    truth_tag: str = "MEASURED",
    local_derived_paths: list[str] | None = None,
) -> None:
    lock_path = main_dir / "SOURCES.lock.yaml"
    data = yaml.safe_load(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {"schema_version": 1, "sources": {}}
    sources: dict[str, Any] = data.setdefault("sources", {})
    entry: dict[str, Any] = {
        "source_id": source_id,
        "region": region,
        "category": category,
        "url": url,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "sha256": sha256,
        "size_bytes": size_bytes,
        "drive_raw_path": drive_raw_path,
        "license": license_str,
        "truth_tag": truth_tag,
    }
    if local_derived_paths:
        entry["local_derived_paths"] = local_derived_paths
    sources[source_id] = entry
    lock_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def main() -> int:
    t0 = time.monotonic()
    main_dir = get_project_main_dir()
    policy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir
    scratch = silo / "_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    month_tag = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m")

    free_gb = check_disk_floor(policy)
    silo_gb = check_silo_cap(policy)
    scratch_gb = check_scratch_cap(policy)
    check_drive_remote(policy)
    print(
        f"[PREFLIGHT] disk_free={free_gb:.2f} GB | silo={silo_gb*1024:.2f} MB | scratch={scratch_gb*1024:.2f} MB",
        flush=True,
    )

    # 1. Layer-0 OSM Road Spines + Multimodal Spines for all 6 global flagship cities
    for region_id, source_id, fname, url, bbox, lic in GLOBAL_OSM_TARGETS:
        road_dir = silo / "spine" / region_id
        mm_dir = silo / "multimodal" / region_id
        need_road = not (road_dir / "manifest.json").exists()
        need_mm = not (mm_dir / "manifest.json").exists()
        if not need_road and not need_mm:
            print(f"[SKIP] {region_id} road & multimodal spines already compiled", flush=True)
            continue

        check_disk_floor(policy)
        check_silo_cap(policy)
        raw_p = scratch / fname
        t1 = time.monotonic()
        print(f"[RUN]  {region_id}: downloading {fname} ...", flush=True)
        try:
            _download_curl(url, raw_p)
            raw_sha = sha256_file(raw_p)
            raw_size = raw_p.stat().st_size
            print(f"[INFO] {region_id}: downloaded {raw_size/1048576:.1f} MB (sha256={raw_sha[:12]})", flush=True)

            derived: list[str] = []
            if need_road:
                if bbox is None:
                    man = compile_pbf_to_spine(raw_p, road_dir, region_id)
                else:
                    mans = compile_multi_bbox_from_pbf(
                        raw_p, [MultiBboxSpec(region_id=region_id, bbox=bbox)], silo / "spine"
                    )
                    man = mans[region_id]
                print(
                    f"[OK]   {region_id} road spine: edges={man.edge_count:,} km={man.total_road_km:,.1f} "
                    f"controls={man.control_count:,} maxspeed_meas={man.epistemic_coverage['maxspeed_measured_pct']}%",
                    flush=True,
                )
            derived.extend(
                [
                    str(road_dir / "edges.parquet"),
                    str(road_dir / "controls.parquet"),
                    str(road_dir / "signals.parquet"),
                    str(road_dir / "manifest.json"),
                ]
            )

            if need_mm:
                mm = compile_multimodal_from_pbf(raw_p, region_id, mm_dir, bbox=bbox, source_sha=raw_sha)
                print(
                    f"[OK]   {region_id} multimodal: rail={mm['total_rail_km']:,.1f} km "
                    f"(freight={mm['freight_candidate_rail_km']:,.1f} km) | hubs={mm['hub_count']:,} {mm['hub_type_counts']}",
                    flush=True,
                )
            derived.extend(
                [
                    str(mm_dir / "rail_edges.parquet"),
                    str(mm_dir / "hubs.parquet"),
                    str(mm_dir / "manifest.json"),
                ]
            )

            drive_path = _archive_to_drive(raw_p, f"{policy.drive_remote}/raw/osm/{month_tag}")
            _register_source(
                main_dir,
                source_id,
                region_id,
                "osm_pbf",
                url,
                raw_sha,
                raw_size,
                drive_path,
                lic,
                truth_tag="MEASURED",
                local_derived_paths=derived,
            )
            print(f"[DONE] {region_id} archived & locked in {time.monotonic()-t1:.1f}s", flush=True)
        finally:
            if raw_p.exists():
                raw_p.unlink()

    # 2. Layer-1 Global 23-Country World Bank Freight + Road Safety Mortality Ledger
    freight_dir = silo / "reality" / "freight"
    safety_dir = silo / "reality" / "safety"
    print("[RUN]  World Bank 23-country Freight (IS.SHP/RRS/AIR) & Road Safety Mortality (SH.STA.TRAF.P5) ...", flush=True)
    wb_freight_specs = {
        "IS.SHP.GOOD.TU": (
            f"https://api.worldbank.org/v2/country/{WB_23_COUNTRIES}/indicator/IS.SHP.GOOD.TU?format=json&per_page=2000",
            "maritime",
            "TEU",
        ),
        "IS.RRS.GOOD.MT.K6": (
            f"https://api.worldbank.org/v2/country/{WB_23_COUNTRIES}/indicator/IS.RRS.GOOD.MT.K6?format=json&per_page=2000",
            "rail",
            "million_ton_km",
        ),
        "IS.AIR.GOOD.MT.K1": (
            f"https://api.worldbank.org/v2/country/{WB_23_COUNTRIES}/indicator/IS.AIR.GOOD.MT.K1?format=json&per_page=2000",
            "air",
            "million_ton_km",
        ),
    }
    wb_local: dict[str, tuple[Path, str, str]] = {}
    tmp_wb: list[Path] = []
    try:
        for ind, (url, mode, unit) in wb_freight_specs.items():
            dst = scratch / f"wb23_{ind.lower().replace('.', '_')}.json"
            _download_url(url, dst)
            tmp_wb.append(dst)
            dp = _archive_to_drive(dst, f"{policy.drive_remote}/raw/freight/{month_tag}")
            _register_source(
                main_dir,
                f"wb_{ind.lower().replace('.', '_')}",
                "global_23",
                "freight_wdi_json",
                url,
                sha256_file(dst),
                dst.stat().st_size,
                dp,
                "CC-BY 4.0 (World Bank Open Data WDI — 23 Global Countries)",
                truth_tag="MEASURED",
                local_derived_paths=[str(freight_dir / "global_worldbank_freight.parquet")],
            )
            wb_local[ind] = (dst, mode, unit)
        f_man = compile_worldbank_freight_jsons(wb_local, freight_dir)
        print(
            f"[OK]   global_worldbank_freight: {f_man['row_count']:,} rows across {len(f_man['countries'])} countries",
            flush=True,
        )

        # Road safety mortality (SH.STA.TRAF.P5)
        rs_url = f"https://api.worldbank.org/v2/country/{WB_23_COUNTRIES}/indicator/SH.STA.TRAF.P5?format=json&per_page=2000"
        rs_dst = scratch / "wb23_sh_sta_traf_p5.json"
        _download_url(rs_url, rs_dst)
        tmp_wb.append(rs_dst)
        rs_dp = _archive_to_drive(rs_dst, f"{policy.drive_remote}/raw/freight/{month_tag}")
        rs_man = compile_worldbank_road_safety_json(rs_dst, safety_dir)
        _register_source(
            main_dir,
            "wb_sh_sta_traf_p5",
            "global_23",
            "road_safety_wdi_json",
            rs_url,
            sha256_file(rs_dst),
            rs_dst.stat().st_size,
            rs_dp,
            "CC-BY 4.0 (WHO Global Health Observatory via World Bank WDI — modeled estimates)",
            truth_tag="ESTIMATED",
            local_derived_paths=[str(safety_dir / "global_worldbank_road_safety.parquet")],
        )
        print(
            f"[OK]   global_worldbank_road_safety: {rs_man['row_count']:,} rows across {len(rs_man['countries'])} countries",
            flush=True,
        )
    finally:
        for p in tmp_wb:
            p.unlink(missing_ok=True)

    # 3. Layer-1 Verified Open Geocoded Crash Feed — Brazil PRF Federal Highways (2024 & 2025)
    crashes_dir = silo / "reality" / "crashes"
    prf_parquets: list[Path] = []
    for yr, fname, url in BRAZIL_PRF_FEEDS:
        sid = f"br_prf_{yr}"
        out_pq = crashes_dir / f"{sid}_crashes.parquet"
        out_man = crashes_dir / f"{sid}_manifest.json"
        if out_pq.exists() and out_man.exists():
            print(f"[SKIP] {sid} already compiled", flush=True)
            prf_parquets.append(out_pq)
            continue
        raw_p = scratch / fname
        print(f"[RUN]  {sid}: downloading official Brazil PRF ZIP ...", flush=True)
        try:
            _download_curl(url, raw_p)
            summary = compile_brazil_prf_zip(raw_p, crashes_dir, year=yr)
            dp = _archive_to_drive(raw_p, f"{policy.drive_remote}/raw/crashes/{month_tag}")
            _register_source(
                main_dir,
                sid,
                "brazil_national",
                "crash_zip",
                url,
                sha256_file(raw_p),
                raw_p.stat().st_size,
                dp,
                "Brazil Open Government Data (Policia Rodoviaria Federal / dados.gov.br)",
                truth_tag="MEASURED",
                local_derived_paths=[str(out_pq), str(out_man)],
            )
            print(
                f"[OK]   {sid}: {summary.row_count:,} federal highway crashes ({summary.valid_coord_count:,} WGS84 geocoded)",
                flush=True,
            )
            prf_parquets.append(out_pq)
        finally:
            raw_p.unlink(missing_ok=True)

    # Snap Greater Sao Paulo federal-highway crashes onto sao_paulo Layer-0 spine
    sp_snapped = silo / "reality" / "snapped" / "sao_paulo_snapped_manifest.json"
    if prf_parquets and (silo / "spine" / "sao_paulo" / "edges.parquet").exists() and not sp_snapped.exists():
        print("[RUN]  Snapping Brazil PRF 2024-2025 crashes inside Greater Sao Paulo onto sao_paulo spine ...", flush=True)
        sm = snap_crashes_to_spine("sao_paulo", prf_parquets, silo_dir=silo)
        print(
            f"[OK]   sao_paulo snapped: {sm['row_count']:,} crashes | matched={sm['matched_pct']}% | "
            f"median={sm['median_snap_dist_m']}m | <=30m signal={sm['within_30m_signal_pct']}%",
            flush=True,
        )

    # 4. Purge ephemeral _scratch/ completely (including leftover scratch subdirectories)
    for item in scratch.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink(missing_ok=True)

    print("[RUN]  Recomputing analytics/benchmarks.json across all 6 continents ...", flush=True)
    bench = compute_and_save_benchmarks(silo)
    silo_mb = dir_size_bytes_no_symlinks(silo) / (1024**2)
    scratch_mb = dir_size_bytes_no_symlinks(scratch) / (1024**2)
    print(
        f"[DONE] Global Tier-1 Expansion completed in {time.monotonic()-t0:.1f}s | "
        f"regions={len(bench['regional_scarcity'])} | spines={len(bench['per_spine_epistemic'])} | "
        f"mm_spines={len(bench['multimodal_freight']['multimodal_spines'])} | "
        f"wb_countries={len(bench['multimodal_freight']['global_country_freight_safety'])} | "
        f"silo={silo_mb:.2f} MB | scratch={scratch_mb:.2f} MB",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
