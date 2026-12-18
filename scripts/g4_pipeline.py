#!/usr/bin/env python3
"""MargaGrid Gate G4 Pipeline — Public Actuarial/Insurance Risk Ingestion & Continental Scale-Out.

Enforces Constitution Art. 7 (disk floor >=115 GB, silo <=25 GB, scratch <=6 GB),
Art. 8 (SHA-256 lock, Drive archival, local scratch purge), and Art. 9 (public-data only):

  1. Layer-1 Public Actuarial & Insurance Risk Ingestion (`${MARGADATA_DIR}/reality/insurance/`):
     - OpenML `freMTPL2freq` (ID 41214, CC0) & `freMTPL2sev` (ID 41215, CC0)
     - UK DfT `RAS4001` official GBP crash/casualty valuation & insurance/property cost elements
     - US BLS/FRED & UK ONS monthly motor insurance & claims-severity inflation series
  2. UK STATS19 Casualties 2021-2022 backfill (completing full 2021-2024 UK VRU ledger)
  3. Continental Point-to-Edge & Signal Snapping across 5 additional cities:
     - `chicago`, `toronto`, `barcelona`, `paris`, `berlin`
       (joining `greater_london`, `new_york`, `san_francisco` = 8 snapped cities across 6 countries)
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

from margagrid.crash_ingest import compile_stats19_casualties_csv
from margagrid.insurance_ingest import (
    compile_fremtpl2_parquets,
    compile_macro_insurance_inflation,
    compile_uk_dft_ras4001_ods,
)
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
from margagrid.snapping import snap_crashes_to_spine


def _download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MargaGrid/0.4 (owner-local open-data research)"},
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


def _purge_scratch(scratch_dir: Path) -> None:
    if not scratch_dir.exists():
        return
    for item in scratch_dir.iterdir():
        if item.is_file() or item.is_symlink():
            item.unlink()


def main() -> int:
    t0 = time.monotonic()
    main_dir = get_project_main_dir()
    policy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir
    scratch = silo / "_scratch"
    ins_dir = silo / "reality" / "insurance"
    crashes_dir = silo / "reality" / "crashes"
    month_tag = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m")

    free_gb = check_disk_floor(policy)
    silo_gb = check_silo_cap(policy)
    scratch_gb = check_scratch_cap(policy)
    check_drive_remote(policy)
    print(f"[PREFLIGHT] disk_free={free_gb:.2f} GB | silo={silo_gb*1024:.2f} MB | scratch={scratch_gb*1024:.2f} MB")

    # 1A. OpenML freMTPL2freq & freMTPL2sev (CC0, 678k policies + 26.6k EUR claims)
    if not (ins_dir / "eu_fremtpl2_freq.parquet").exists() or not (ins_dir / "eu_fremtpl2_sev.parquet").exists():
        print("[RUN]  OpenML freMTPL2freq (41214) + freMTPL2sev (41215) ...")
        u_freq = "https://data.openml.org/datasets/0004/41214/dataset_41214.pq"
        u_sev = "https://data.openml.org/datasets/0004/41215/dataset_41215.pq"
        raw_freq = scratch / "openml_41214_freMTPL2freq.parquet"
        raw_sev = scratch / "openml_41215_freMTPL2sev.parquet"
        try:
            _download(u_freq, raw_freq)
            _download(u_sev, raw_sev)
            d_freq = _archive_to_drive(raw_freq, f"{policy.drive_remote}/raw/insurance/{month_tag}")
            d_sev = _archive_to_drive(raw_sev, f"{policy.drive_remote}/raw/insurance/{month_tag}")
            man = compile_fremtpl2_parquets(raw_freq, raw_sev, ins_dir)
            _register_source(
                main_dir, "eu_fremtpl2_freq", "fr_national", "actuarial_claims_parquet",
                u_freq, sha256_file(raw_freq), raw_freq.stat().st_size, d_freq,
                "CC0 Public Domain (OpenML 41214 / CASdatasets freMTPL2freq)",
            )
            _register_source(
                main_dir, "eu_fremtpl2_sev", "fr_national", "actuarial_claims_parquet",
                u_sev, sha256_file(raw_sev), raw_sev.stat().st_size, d_sev,
                "CC0 Public Domain (OpenML 41215 / CASdatasets freMTPL2sev)",
            )
            print(
                f"[OK]   freMTPL2: {man['row_count']:,} policies ({man['total_exposure_years']:,.0f} policy-yrs), "
                f"{man['severity_row_count']:,} claims (€{man['total_claim_amount_eur']:,.0f})"
            )
        finally:
            for p in (raw_freq, raw_sev):
                if p.exists():
                    p.unlink()
    else:
        print("[SKIP] eu_fremtpl2 already compiled")

    # 1B. UK DfT RAS4001 (official GBP collision & casualty valuation + insurance/property breakdown)
    if not (ins_dir / "uk_dft_ras4001_valuation.parquet").exists():
        print("[RUN]  UK DfT RAS4001 crash valuation ODS ...")
        u_ras = "https://assets.publishing.service.gov.uk/media/6ab260708cb3c0580e500f9a/ras4001.ods"
        raw_ras = scratch / "uk_dft_ras4001.ods"
        try:
            _download(u_ras, raw_ras)
            d_ras = _archive_to_drive(raw_ras, f"{policy.drive_remote}/raw/insurance/{month_tag}")
            man = compile_uk_dft_ras4001_ods(raw_ras, ins_dir)
            _register_source(
                main_dir, "uk_dft_ras4001_valuation", "uk_national", "actuarial_valuation_ods",
                u_ras, sha256_file(raw_ras), raw_ras.stat().st_size, d_ras,
                "UK Open Government Licence v3.0 (DfT RAS4001 Value of Prevention)",
            )
            print(f"[OK]   UK DfT RAS4001: {man['row_count']} valuation rows + {man['elements_row_count']} cost-element rows (latest {man['year']})")
        finally:
            if raw_ras.exists():
                raw_ras.unlink()
    else:
        print("[SKIP] uk_dft_ras4001_valuation already compiled")

    # 1C. Transatlantic Motor Insurance & Claims-Severity Inflation Ledger (US BLS/FRED + UK ONS)
    if not (ins_dir / "macro_insurance_inflation.parquet").exists():
        print("[RUN]  US BLS/FRED + UK ONS motor insurance inflation ledger ...")
        fred_specs = {
            "US_PPI_PRIVATE_AUTO_INS": (
                "https://fred.stlouisfed.org/graph/fredgraph.csv?id=PCU5241265241261",
                "US",
                "US PPI: Private Passenger Auto Insurance (PCU5241265241261)",
            ),
            "US_PPI_COMMERCIAL_AUTO_INS": (
                "https://fred.stlouisfed.org/graph/fredgraph.csv?id=PCU9241269241262",
                "US",
                "US PPI: Commercial Auto Insurance (PCU9241269241262)",
            ),
            "US_CPI_VEHICLE_MAINTENANCE": (
                "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CUSR0000SETD",
                "US",
                "US CPI-U: Motor Vehicle Maintenance & Repair (CUSR0000SETD)",
            ),
            "US_CPI_MEDICAL_CARE": (
                "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIMEDSL",
                "US",
                "US CPI-U: Medical Care (CPIMEDSL)",
            ),
        }
        u_bls = "https://api.bls.gov/publicAPI/v1/timeseries/data/CUSR0000SETE"
        u_ons = "https://www.ons.gov.uk/generator?format=csv&uri=/economy/inflationandpriceindices/timeseries/l7je/mm23"
        fred_local: dict[str, tuple[Path, str, str]] = {}
        tmp_files: list[Path] = []
        try:
            for sid, (url, country, label) in fred_specs.items():
                dst = scratch / f"{sid.lower()}.csv"
                _download(url, dst)
                tmp_files.append(dst)
                d_path = _archive_to_drive(dst, f"{policy.drive_remote}/raw/insurance/{month_tag}")
                _register_source(
                    main_dir, f"ins_{sid.lower()}", country.lower(), "insurance_macro_csv",
                    url, sha256_file(dst), dst.stat().st_size, d_path,
                    "Public Domain (US Bureau of Labor Statistics via FRED)",
                )
                fred_local[sid] = (dst, country, label)

            bls_dst = scratch / "bls_cusr0000sete_motor_ins.json"
            _download(u_bls, bls_dst)
            tmp_files.append(bls_dst)
            d_bls = _archive_to_drive(bls_dst, f"{policy.drive_remote}/raw/insurance/{month_tag}")
            _register_source(
                main_dir, "ins_us_cpi_motor_vehicle_ins", "us", "insurance_macro_json",
                u_bls, sha256_file(bls_dst), bls_dst.stat().st_size, d_bls,
                "Public Domain (US Bureau of Labor Statistics Public API v1)",
            )

            ons_dst = scratch / "ons_l7je_uk_motor_ins.csv"
            _download(u_ons, ons_dst)
            tmp_files.append(ons_dst)
            d_ons = _archive_to_drive(ons_dst, f"{policy.drive_remote}/raw/insurance/{month_tag}")
            _register_source(
                main_dir, "ins_uk_cpi_motor_vehicle_ins", "uk", "insurance_macro_csv",
                u_ons, sha256_file(ons_dst), ons_dst.stat().st_size, d_ons,
                "UK Open Government Licence v3.0 (ONS MM23 L7JE Motor Vehicle Insurance CPI)",
            )

            man = compile_macro_insurance_inflation(fred_local, bls_dst, ons_dst, ins_dir)
            print(f"[OK]   macro_insurance_inflation: {man['row_count']:,} monthly observations across {man['series_count']} series")
        finally:
            for p in tmp_files:
                if p.exists():
                    p.unlink()
    else:
        print("[SKIP] macro_insurance_inflation already compiled")

    # 2. Complete UK STATS19 Casualties 2021-2022 (for full 2021-2024 UK VRU lethality)
    for yr in (2021, 2022):
        out_pq = crashes_dir / f"uk_stats19_{yr}_casualties.parquet"
        if out_pq.exists():
            print(f"[SKIP] uk_stats19_{yr}_casualties already compiled")
            continue
        url = f"https://data.dft.gov.uk/road-accidents-safety-data/dft-road-casualty-statistics-casualty-{yr}.csv"
        raw = scratch / f"dft-road-casualty-statistics-casualty-{yr}.csv"
        print(f"[RUN]  uk_stats19_{yr}_casualties ...")
        try:
            _download(url, raw)
            d_p = _archive_to_drive(raw, f"{policy.drive_remote}/raw/crashes/{month_tag}")
            cnt = compile_stats19_casualties_csv(raw, crashes_dir, year=yr)
            _register_source(
                main_dir, f"uk_stats19_{yr}_casualties", "uk_national", "crash_casualties_csv",
                url, sha256_file(raw), raw.stat().st_size, d_p,
                "UK Open Government Licence v3.0 (DfT STATS19 Casualties)",
            )
            print(f"[OK]   uk_stats19_{yr}_casualties: {cnt:,} rows")
        finally:
            if raw.exists():
                raw.unlink()

    _purge_scratch(scratch)

    # 3. Continental Scale-Out: Snap remaining 5 multi-continent cities onto Layer-0 OSM spines
    scaleout_specs: list[tuple[str, list[Path]]] = [
        ("chicago", [crashes_dir / "us_chicago_crashes_recent_crashes.parquet"]),
        ("toronto", [crashes_dir / "ca_toronto_ksi_crashes.parquet"]),
        ("barcelona", sorted(crashes_dir.glob("es_barcelona_*_crashes.parquet"))),
        ("paris", sorted(crashes_dir.glob("fr_baac_*_crashes.parquet"))),
        ("berlin", sorted(crashes_dir.glob("de_unfallatlas_*_crashes.parquet"))),
    ]
    print("[RUN]  Continental batch point-to-edge & signal snapping (5 additional cities) ...")
    for spine_id, cfiles in scaleout_specs:
        existing = [p for p in cfiles if p.exists()]
        if not existing:
            print(f"  [SKIP] {spine_id}: no crash parquet present")
            continue
        m = snap_crashes_to_spine(spine_id, existing, silo_dir=silo)
        print(
            f"  [OK] {spine_id:12s} n={m['row_count']:7,d} matched={m['matched_pct']:5.2f}% "
            f"med={m['median_snap_dist_m']}m p90={m['p90_snap_dist_m']}m sig30m={m['within_30m_signal_pct']}%"
        )

    silo_mb = dir_size_bytes_no_symlinks(silo) / (1024**2)
    scratch_mb = dir_size_bytes_no_symlinks(scratch) / (1024**2)
    print(f"[DONE] Gate G4 data ingestion & scale-out in {time.monotonic()-t0:.2f}s | silo={silo_mb:.2f} MB | scratch={scratch_mb:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
