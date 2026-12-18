#!/usr/bin/env python3
"""MargaGrid Gate G-C / G1 recurring Layer-0 & Layer-1 trickle pipeline.

Idempotent, resumable, resource-guarded orchestrator:
  1. Single-pass extraction of 5 additional Indian metro OSM spines from read-only
     ${MARGADATA_DIR}/links/india-261115.osm.pbf (skips any already compiled).
  2. Bounded (--max-jobs N) polite ingestion/refresh of verified open municipal and
     national crash feeds (Chicago, Toronto KSI, Barcelona, France BAAC, Germany
     Unfallatlas, plus weekly incremental SF & NYC refreshes when >7d stale),
     archiving raw payloads to gdrive:margagrid-lake/, registering SHA-256 in
     SOURCES.lock.yaml, and immediately purging ${MARGADATA_DIR}/_scratch/.
  3. Recomputing ${MARGADATA_DIR}/analytics/benchmarks.json so owner-only
     Tailnet /margagrid/#insights auto-discovers every new spine & reality dataset.

Strictly enforces Constitution hard limits (>=115 GB disk free, <=25 GB local silo,
zero raw files retained in _scratch/, zero data files inside ~/projects/MargaGrid/).
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import fcntl
import json
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

import yaml

from margagrid.analytics import compute_and_save_benchmarks
from margagrid.crash_ingest import (
    compile_barcelona_csv,
    compile_france_baac_csv,
    compile_germany_unfallatlas_zip,
    compile_socrata_city_crashes,
    compile_toronto_ksi_csv,
)
from margagrid.osm_compiler import (
    MultiBboxSpec,
    compile_multi_bbox_from_pbf,
    sha256_file,
)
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

USER_AGENT = "MargaGrid/0.1 (owner-local open-data research)"

# 5 additional Indian metro OSM spines extracted in a single pass from read-only india-261115.osm.pbf
INDIA_TIER2_METRO_SPECS: list[MultiBboxSpec] = [
    MultiBboxSpec(region_id="india_chennai", bbox=(12.80, 80.02, 13.26, 80.35)),
    MultiBboxSpec(region_id="india_hyderabad", bbox=(17.20, 78.22, 17.60, 78.68)),
    MultiBboxSpec(region_id="india_pune", bbox=(18.38, 73.68, 18.68, 74.02)),
    MultiBboxSpec(region_id="india_kolkata", bbox=(22.40, 88.20, 22.74, 88.52)),
    MultiBboxSpec(region_id="india_ahmedabad", bbox=(22.90, 72.44, 23.16, 72.70)),
]


@dataclasses.dataclass(frozen=True)
class CrashFeedJob:
    job_id: str
    dataset_id: str
    region: str
    category: str
    filename: str
    url: str
    license_str: str
    refresh_days: int | None
    compiler: Callable[[Path, Path], Any]


def _build_feed_queue(stale_days: int) -> list[CrashFeedJob]:
    return [
        CrashFeedJob(
            job_id="us_chicago_crashes_recent",
            dataset_id="us_chicago_crashes_recent",
            region="chicago",
            category="municipal_crash_csv",
            filename="chicago_85ca_t3if_2024_recent.csv",
            url="https://data.cityofchicago.org/resource/85ca-t3if.csv?%24limit=150000&%24order=crash_date%20DESC&%24where=crash_date%3E%3D'2024-01-01T00:00:00'",
            license_str="City of Chicago Data Portal Open Data (CDOT/CPD Traffic Crashes)",
            refresh_days=stale_days,
            compiler=lambda raw, out: compile_socrata_city_crashes(
                raw, out, "us_chicago_crashes_recent", "US", "chicago"
            ),
        ),
        CrashFeedJob(
            job_id="ca_toronto_ksi",
            dataset_id="ca_toronto_ksi",
            region="toronto",
            category="municipal_crash_csv",
            filename="toronto_police_ksi_4326.csv",
            url="https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/73a8e475-9683-42e1-ac06-b8690dcba062/resource/b95f5270-4eb0-40c2-917d-37fb494328a1/download/motor-vehicle-collisions-with-ksi-data-4326.csv",
            license_str="Open Government Licence - Toronto (Toronto Police Service KSI)",
            refresh_days=30,
            compiler=lambda raw, out: compile_toronto_ksi_csv(raw, out, "ca_toronto_ksi"),
        ),
        CrashFeedJob(
            job_id="es_barcelona_2025",
            dataset_id="es_barcelona_2025",
            region="barcelona",
            category="municipal_crash_csv",
            filename="barcelona_2025_accidents_gu_bcn.csv",
            url="https://opendata-ajuntament.barcelona.cat/data/dataset/e769eb9d-d778-4cd7-9e3a-5858bba49b20/resource/066d46b1-25be-4f08-b0e0-5a233714bda2/download/2025_accidents_gu_bcn.csv",
            license_str="Open Data BCN CC-BY 4.0 (Guàrdia Urbana Barcelona)",
            refresh_days=14,
            compiler=lambda raw, out: compile_barcelona_csv(raw, out, 2025, "es_barcelona_2025"),
        ),
        CrashFeedJob(
            job_id="es_barcelona_2024",
            dataset_id="es_barcelona_2024",
            region="barcelona",
            category="municipal_crash_csv",
            filename="barcelona_2024_accidents_gu_bcn.csv",
            url="https://opendata-ajuntament.barcelona.cat/data/dataset/e769eb9d-d778-4cd7-9e3a-5858bba49b20/resource/66f5e7e3-045b-4d19-b649-2eaea622ae93/download/2024_accidents_gu_bcn.csv",
            license_str="Open Data BCN CC-BY 4.0 (Guàrdia Urbana Barcelona)",
            refresh_days=None,
            compiler=lambda raw, out: compile_barcelona_csv(raw, out, 2024, "es_barcelona_2024"),
        ),
        CrashFeedJob(
            job_id="fr_baac_2024",
            dataset_id="fr_baac_2024",
            region="fr_national",
            category="crash_csv",
            filename="fr_onisr_baac_caract_2024.csv",
            url="https://static.data.gouv.fr/resources/bases-de-donnees-annuelles-des-accidents-corporels-de-la-circulation-routiere-annees-de-2005-a-2024/20251021-115900/caract-2024.csv",
            license_str="Licence Ouverte / Open Licence v2.0 (France ONISR BAAC / data.gouv.fr)",
            refresh_days=None,
            compiler=lambda raw, out: compile_france_baac_csv(raw, out, 2024, "fr_baac_2024"),
        ),
        CrashFeedJob(
            job_id="fr_baac_2023",
            dataset_id="fr_baac_2023",
            region="fr_national",
            category="crash_csv",
            filename="fr_onisr_baac_caract_2023.csv",
            url="https://static.data.gouv.fr/resources/bases-de-donnees-annuelles-des-accidents-corporels-de-la-circulation-routiere-annees-de-2005-a-2023/20241028-103125/caract-2023.csv",
            license_str="Licence Ouverte / Open Licence v2.0 (France ONISR BAAC / data.gouv.fr)",
            refresh_days=None,
            compiler=lambda raw, out: compile_france_baac_csv(raw, out, 2023, "fr_baac_2023"),
        ),
        CrashFeedJob(
            job_id="de_unfallatlas_2024",
            dataset_id="de_unfallatlas_2024",
            region="de_national",
            category="crash_zip",
            filename="Unfallorte2024_EPSG25832_CSV.zip",
            url="https://www.opengeodata.nrw.de/produkte/transport_verkehr/unfallatlas/Unfallorte2024_EPSG25832_CSV.zip",
            license_str="Datenlizenz Deutschland - Namensnennung 2.0 (Statistische Ämter / Unfallatlas)",
            refresh_days=None,
            compiler=lambda raw, out: compile_germany_unfallatlas_zip(raw, out, 2024, "de_unfallatlas_2024"),
        ),
        CrashFeedJob(
            job_id="de_unfallatlas_2023",
            dataset_id="de_unfallatlas_2023",
            region="de_national",
            category="crash_zip",
            filename="Unfallorte2023_EPSG25832_CSV.zip",
            url="https://www.opengeodata.nrw.de/produkte/transport_verkehr/unfallatlas/Unfallorte2023_EPSG25832_CSV.zip",
            license_str="Datenlizenz Deutschland - Namensnennung 2.0 (Statistische Ämter / Unfallatlas)",
            refresh_days=None,
            compiler=lambda raw, out: compile_germany_unfallatlas_zip(raw, out, 2023, "de_unfallatlas_2023"),
        ),
        CrashFeedJob(
            job_id="us_sf_injury_2020_2025",
            dataset_id="us_sf_injury_2020_2025",
            region="san_francisco",
            category="municipal_crash_csv",
            filename="datasf_ubvf_ztfx_2020_2025.csv",
            url="https://data.sfgov.org/resource/ubvf-ztfx.csv?%24limit=50000&%24where=collision_datetime%3E%3D'2020-01-01T00:00:00'",
            license_str="DataSF Open Data (SFPD/SFMTA)",
            refresh_days=stale_days,
            compiler=lambda raw, out: compile_socrata_city_crashes(
                raw, out, "us_sf_injury_2020_2025", "US", "san_francisco"
            ),
        ),
        CrashFeedJob(
            job_id="us_nyc_collisions_2023_2025",
            dataset_id="us_nyc_collisions_2023_2025",
            region="new_york",
            category="municipal_crash_csv",
            filename="nyc_h9gi_nx95_2023_2025.csv",
            url="https://data.cityofnewyork.us/resource/h9gi-nx95.csv?%24limit=150000&%24where=crash_date%3E%3D'2023-01-01T00:00:00'",
            license_str="NYC Open Data (NYPD Motor Vehicle Collisions)",
            refresh_days=stale_days,
            compiler=lambda raw, out: compile_socrata_city_crashes(
                raw, out, "us_nyc_collisions_2023_2025", "US", "new_york"
            ),
        ),
    ]


def _rclone_bin() -> str:
    return shutil.which("rclone") or "~/.local/bin/rclone"


def _load_lock(main_dir: Path) -> dict[str, Any]:
    lock_p = main_dir / "SOURCES.lock.yaml"
    if not lock_p.exists():
        return {"schema_version": 1, "generated_by": "margactl", "sources": {}}
    return yaml.safe_load(lock_p.read_text(encoding="utf-8")) or {
        "schema_version": 1,
        "generated_by": "margactl",
        "sources": {},
    }


def _save_lock(main_dir: Path, data: dict[str, Any]) -> None:
    lock_p = main_dir / "SOURCES.lock.yaml"
    tmp_p = main_dir / ".SOURCES.lock.yaml.tmp"
    tmp_p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    tmp_p.replace(lock_p)


def _log_event(log_path: Path, event: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    event.setdefault("ts", datetime.datetime.now(datetime.timezone.utc).isoformat())
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")


def _parse_iso_dt(val: str | None) -> datetime.datetime | None:
    if not val:
        return None
    try:
        dt = datetime.datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except ValueError:
        return None


def _feed_needs_run(job: CrashFeedJob, crashes_dir: Path, now: datetime.datetime) -> tuple[bool, str]:
    manifest_p = crashes_dir / f"{job.dataset_id}_manifest.json"
    parquet_p = crashes_dir / f"{job.dataset_id}_crashes.parquet"
    if not manifest_p.exists() or not parquet_p.exists() or parquet_p.stat().st_size == 0:
        return True, "missing"
    if job.refresh_days is None:
        return False, "exists_static"
    try:
        meta = json.loads(manifest_p.read_text(encoding="utf-8"))
        built_at = _parse_iso_dt(meta.get("built_at"))
    except (OSError, json.JSONDecodeError):
        return True, "corrupt_manifest"
    if built_at is None:
        return True, "missing_timestamp"
    age_days = (now - built_at).total_seconds() / 86400.0
    if age_days >= float(job.refresh_days):
        return True, f"stale_{age_days:.1f}d"
    return False, f"fresh_{age_days:.1f}d"


def _probe_url_open(url: str) -> tuple[bool, int | None, str]:
    """Polite preflight probe verifying HTTP 200/206 and non-HTML payload."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Range": "bytes=0-127"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            status = getattr(resp, "status", 200)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            sample = resp.read(128)
            if status not in (200, 206):
                return False, status, f"unexpected HTTP {status}"
            if "text/html" in ctype or sample.lstrip().lower().startswith((b"<!doctype html", b"<html")):
                return False, status, f"html_or_redirect_wall ({ctype})"
            return True, status, ctype or "ok"
    except urllib.error.HTTPError as exc:
        return False, exc.code, f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return False, None, f"network_error: {exc}"


def _download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "curl",
            "-fSL",
            "--connect-timeout",
            "20",
            "--max-time",
            "300",
            "--retry",
            "2",
            "--retry-delay",
            "5",
            "-A",
            USER_AGENT,
            "-o",
            str(dst),
            url,
        ],
        check=True,
    )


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
) -> dict[str, Any]:
    if not all(p.exists() and p.stat().st_size > 0 for p in derived_paths):
        raise RuntimeError(f"Derived outputs missing for {source_id}")

    digest = sha256_file(local_file)
    size_bytes = local_file.stat().st_size
    lock_data = _load_lock(main_dir)
    existing = (lock_data.get("sources") or {}).get(source_id) or {}
    unchanged = existing.get("sha256") == digest and bool(existing.get("drive_raw_path"))

    if not unchanged:
        rclone = _rclone_bin()
        subprocess.run([rclone, "mkdir", remote_dir], check=True)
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
        drive_path = f"{remote_dir}/{local_file.name}"
    else:
        drive_path = str(existing["drive_raw_path"])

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
        "drive_raw_path": drive_path,
        "local_derived_paths": [str(p) for p in derived_paths],
    }
    _save_lock(main_dir, lock_data)
    return {"sha256": digest, "size_bytes": size_bytes, "drive_uploaded": not unchanged}


def _register_india_spines_in_lock(
    main_dir: Path,
    india_pbf: Path,
    manifests: dict[str, Any],
    silo: Path,
) -> None:
    lock_data = _load_lock(main_dir)
    sources = lock_data.setdefault("sources", {})
    size_bytes = india_pbf.resolve().stat().st_size if india_pbf.exists() else 0
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for region_id, manifest in manifests.items():
        od = silo / "spine" / region_id
        sources[f"osm_{region_id}"] = {
            "source_id": f"osm_{region_id}",
            "url": f"local-readonly://{india_pbf.resolve()}",
            "symlink_path": str(india_pbf),
            "category": "osm_pbf_extract",
            "region": region_id,
            "sha256": manifest.source_sha256,
            "size_bytes": size_bytes,
            "fetched_at": now_iso,
            "license": "OpenStreetMap ODbL 1.0 (read-only IndiaGeoHarness PBF)",
            "truth_tag": "MEASURED",
            "local_derived_paths": [
                str(od / "edges.parquet"),
                str(od / "controls.parquet"),
                str(od / "signals.parquet"),
                str(od / "manifest.json"),
            ],
        }
    _save_lock(main_dir, lock_data)


def run_trickle(
    max_jobs: int = 2,
    stale_days: int = 7,
    skip_india_spines: bool = False,
    india_only: bool = False,
    only_jobs: set[str] | None = None,
    force_benchmarks: bool = False,
    dry_run: bool = False,
) -> int:
    main_dir = get_project_main_dir()
    policy: SiloPolicy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir
    scratch = silo / "_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    run_logs = silo / "_run_logs"
    run_logs.mkdir(parents=True, exist_ok=True)
    log_path = run_logs / "trickle_pipeline.jsonl"
    lockfile_path = run_logs / "trickle_pipeline.lock"

    lock_fh = lockfile_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("[SKIP] Another trickle_pipeline instance is already running.", flush=True)
        return 0

    try:
        free_gb = check_disk_floor(policy)
        silo_gb = check_silo_cap(policy)
        if not dry_run:
            check_drive_remote(policy)

        print(
            f"[PREFLIGHT] disk_free={free_gb:.2f} GB (floor {policy.disk_floor_gb} GB) | "
            f"silo={silo_gb * 1024:.2f} MB (cap {policy.local_silo_cap_gb} GB) | "
            f"max_jobs={max_jobs}",
            flush=True,
        )

        changed = False
        had_fatal_error = False

        # Phase 1: 5 additional Indian metro OSM spines (single-pass read-only PBF)
        india_pbf = silo / "links" / "india-261115.osm.pbf"
        if not skip_india_spines:
            missing_specs = [
                spec
                for spec in INDIA_TIER2_METRO_SPECS
                if not (
                    (silo / "spine" / spec.region_id / "manifest.json").exists()
                    and (silo / "spine" / spec.region_id / "edges.parquet").exists()
                )
            ]
            if missing_specs:
                region_names = [s.region_id for s in missing_specs]
                if dry_run:
                    print(f"[DRY-RUN] Would extract India spines: {region_names}", flush=True)
                else:
                    check_disk_floor(policy)
                    check_silo_cap(policy)
                    print(f"[RUN]  phase_1_india_5_metros: {region_names} ...", flush=True)
                    try:
                        manifests = compile_multi_bbox_from_pbf(india_pbf, missing_specs, silo / "spine")
                        _register_india_spines_in_lock(main_dir, india_pbf, manifests, silo)
                        details = {
                            k: {"edges": v.edge_count, "controls": v.control_count, "km": v.total_road_km}
                            for k, v in manifests.items()
                        }
                        _log_event(log_path, {"job_id": "phase_1_india_5_metros", "status": "ok", "regions": details})
                        print(f"[OK]   phase_1_india_5_metros: {details}", flush=True)
                        changed = True
                    except Exception as exc:
                        had_fatal_error = True
                        _log_event(
                            log_path,
                            {
                                "job_id": "phase_1_india_5_metros",
                                "status": "error",
                                "error": str(exc),
                                "trace": traceback.format_exc(limit=4),
                            },
                        )
                        print(f"[ERR]  phase_1_india_5_metros: {exc}", file=sys.stderr, flush=True)
            else:
                print("[SKIP] phase_1_india_5_metros: all 5 Indian metro spines already compiled.", flush=True)

        # Phase 2: Resumable open municipal/national crash feed queue
        crashes_dir = silo / "reality" / "crashes"
        crashes_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now(datetime.timezone.utc)
        month_bucket = now.strftime("%Y-%m")
        remote_crashes_dir = f"{policy.drive_remote}/raw/crashes/{month_bucket}"

        if not india_only:
            queue = _build_feed_queue(stale_days=stale_days)
            if only_jobs:
                queue = [j for j in queue if j.job_id in only_jobs]

            # Prioritize missing feeds before stale refreshes
            eligible: list[tuple[int, CrashFeedJob, str]] = []
            for job in queue:
                needs, reason = _feed_needs_run(job, crashes_dir, now)
                if needs:
                    prio = 0 if reason == "missing" else 1
                    eligible.append((prio, job, reason))
                else:
                    print(f"[SKIP] {job.job_id} ({reason})", flush=True)

            eligible.sort(key=lambda x: x[0])

            executed = 0
            for _, job, reason in eligible:
                if executed >= max_jobs:
                    print(f"[CAP]  Reached --max-jobs {max_jobs}; deferring remaining {len(eligible) - executed} feed(s) to next tick.", flush=True)
                    break

                if dry_run:
                    print(f"[DRY-RUN] Would run {job.job_id} ({reason}) <- {job.url}", flush=True)
                    executed += 1
                    continue

                check_disk_floor(policy)
                check_silo_cap(policy)

                ok_probe, http_status, probe_info = _probe_url_open(job.url)
                if not ok_probe:
                    _log_event(
                        log_path,
                        {
                            "job_id": job.job_id,
                            "status": "blocked_or_unavailable",
                            "http_status": http_status,
                            "reason": probe_info,
                            "url": job.url,
                        },
                    )
                    print(f"[WARN] {job.job_id} unavailable ({probe_info}); skipping cleanly.", flush=True)
                    continue

                raw_path = scratch / job.filename
                print(f"[RUN]  {job.job_id} ({reason}) ...", flush=True)
                try:
                    _download(job.url, raw_path)
                    check_scratch_cap(policy)
                    summary = job.compiler(raw_path, crashes_dir)
                    derived = [
                        crashes_dir / f"{job.dataset_id}_crashes.parquet",
                        crashes_dir / f"{job.dataset_id}_manifest.json",
                    ]
                    arch = _archive_verify_and_purge(
                        raw_path,
                        remote_crashes_dir,
                        derived,
                        job.dataset_id,
                        job.url,
                        job.category,
                        job.region,
                        job.license_str,
                        main_dir,
                    )
                    details = {
                        "reason": reason,
                        "rows": summary.row_count,
                        "valid_coords": summary.valid_coord_count,
                        "year": summary.year,
                        **arch,
                    }
                    _log_event(log_path, {"job_id": job.job_id, "status": "ok", **details})
                    print(f"[OK]   {job.job_id}: {details}", flush=True)
                    changed = True
                    executed += 1
                except Exception as exc:
                    _log_event(
                        log_path,
                        {
                            "job_id": job.job_id,
                            "status": "error",
                            "error": str(exc),
                            "trace": traceback.format_exc(limit=4),
                        },
                    )
                    print(f"[ERR]  {job.job_id}: {exc}", file=sys.stderr, flush=True)
                    had_fatal_error = True
                finally:
                    if raw_path.exists():
                        raw_path.unlink(missing_ok=True)
                    check_scratch_cap(policy)

        # Phase 2B: Monthly refresh of public US BLS/FRED & UK ONS motor insurance inflation indices
        ins_dir = silo / "reality" / "insurance"
        ins_man_p = ins_dir / "macro_insurance_inflation_manifest.json"
        ins_stale = True
        if ins_man_p.exists():
            age_d = (time.time() - ins_man_p.stat().st_mtime) / 86400.0
            ins_stale = age_d >= 30.0
        if not dry_run and not india_only and only_jobs is None and ins_stale:
            try:
                from margagrid.insurance_ingest import compile_macro_insurance_inflation
                fred_specs = {
                    "US_PPI_PRIVATE_AUTO_INS": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=PCU5241265241261", "US", "US PPI: Private Passenger Auto Insurance (PCU5241265241261)"),
                    "US_PPI_COMMERCIAL_AUTO_INS": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=PCU9241269241262", "US", "US PPI: Commercial Auto Insurance (PCU9241269241262)"),
                    "US_CPI_VEHICLE_MAINTENANCE": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=CUSR0000SETD", "US", "US CPI-U: Motor Vehicle Maintenance & Repair (CUSR0000SETD)"),
                    "US_CPI_MEDICAL_CARE": ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIMEDSL", "US", "US CPI-U: Medical Care (CPIMEDSL)"),
                }
                fred_local = {}
                tmp_ins: list[Path] = []
                try:
                    for sid, (u, cty, lbl) in fred_specs.items():
                        p_out = scratch / f"trickle_{sid.lower()}.csv"
                        req = urllib.request.Request(u, headers={"User-Agent": USER_AGENT})
                        with urllib.request.urlopen(req, timeout=45) as resp:
                            p_out.write_bytes(resp.read())
                        tmp_ins.append(p_out)
                        fred_local[sid] = (p_out, cty, lbl)
                    bls_p = scratch / "trickle_bls_cusr0000sete.json"
                    with urllib.request.urlopen(urllib.request.Request("https://api.bls.gov/publicAPI/v1/timeseries/data/CUSR0000SETE", headers={"User-Agent": USER_AGENT}), timeout=45) as resp:
                        bls_p.write_bytes(resp.read())
                    tmp_ins.append(bls_p)
                    ons_p = scratch / "trickle_ons_l7je.csv"
                    with urllib.request.urlopen(urllib.request.Request("https://www.ons.gov.uk/generator?format=csv&uri=/economy/inflationandpriceindices/timeseries/l7je/mm23", headers={"User-Agent": USER_AGENT}), timeout=45) as resp:
                        ons_p.write_bytes(resp.read())
                    tmp_ins.append(ons_p)
                    m_ins = compile_macro_insurance_inflation(fred_local, bls_p, ons_p, ins_dir)
                    _log_event(log_path, {"job_id": "macro_insurance_inflation", "status": "ok", "rows": m_ins["row_count"]})
                    changed = True
                finally:
                    for p in tmp_ins:
                        p.unlink(missing_ok=True)
            except Exception as exc:
                _log_event(log_path, {"job_id": "macro_insurance_inflation", "status": "error", "error": str(exc)})

        # Phase 3: Recompute cross-city analytics benchmarks whenever state changed
        bench_out = silo / "analytics" / "benchmarks.json"
        if not dry_run and (changed or force_benchmarks or not bench_out.exists()):
            print("[RUN]  recompute_benchmarks ...", flush=True)
            b = compute_and_save_benchmarks(silo, bench_out)
            b_summary = {
                "regions": len(b["regional_scarcity"]),
                "spines": len(b["per_spine_epistemic"]),
                "fars_years": len(b["us_fars_annual"]),
                "municipal_hotspot_cities": sorted(b["municipal_hotspots"].keys()),
                "h3_overlaps": len(b["h3_overlaps"]),
            }
            _log_event(log_path, {"job_id": "recompute_benchmarks", "status": "ok", **b_summary})
            print(f"[OK]   recompute_benchmarks: {b_summary}", flush=True)

        # Final hygiene check
        scratch_bytes = dir_size_bytes_no_symlinks(scratch)
        final_silo_mb = dir_size_bytes_no_symlinks(silo) / (1024**2)
        final_free_gb = check_disk_floor(policy)
        check_silo_cap(policy)
        print(
            f"[DONE] disk_free={final_free_gb:.2f} GB | silo={final_silo_mb:.2f} MB | "
            f"scratch={scratch_bytes / (1024**2):.2f} MB | changed={changed}",
            flush=True,
        )
        return 1 if had_fatal_error else 0
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        finally:
            lock_fh.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MargaGrid recurring Layer-0/1 trickle pipeline (Gate G-C)")
    parser.add_argument("--max-jobs", type=int, default=2, help="Max remote crash feeds to ingest/refresh per tick (default: 2)")
    parser.add_argument("--stale-days", type=int, default=7, help="Staleness threshold in days for weekly municipal Socrata refreshes (default: 7)")
    parser.add_argument("--skip-india-spines", action="store_true", help="Skip Phase 1 Indian metro OSM extraction")
    parser.add_argument("--india-only", action="store_true", help="Run only Phase 1 Indian metro OSM extraction (+ benchmarks)")
    parser.add_argument("--only", type=str, default="", help="Comma-separated feed job_ids to restrict Phase 2 queue")
    parser.add_argument("--force-benchmarks", action="store_true", help="Recompute benchmarks.json even if no feeds ran")
    parser.add_argument("--dry-run", action="store_true", help="Inspect queue & guardrails without downloading or writing")
    args = parser.parse_args(argv)

    only_set = {tok.strip() for tok in args.only.split(",") if tok.strip()} if args.only else None
    return run_trickle(
        max_jobs=max(0, args.max_jobs),
        stale_days=max(1, args.stale_days),
        skip_india_spines=args.skip_india_spines,
        india_only=args.india_only,
        only_jobs=only_set,
        force_benchmarks=args.force_benchmarks,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
