"""Gate G5 Layer-1 Open Freight & Intermodal Flow Reality Compilers.

Compiles verified open government & multilateral freight datasets into ZSTD Parquet
under `${MARGADATA_DIR}/reality/freight/` (Constitution Art. 7, 8):
  1. US BTS / FRED Monthly Intermodal Freight Macro Ledger (`us_bts_fred_freight_indices.parquet`):
     - `TSIFRGHT` (US BTS Freight Transportation Services Index)
     - `RAILFRTCARLOADS` (US Rail Freight Carloads)
     - `RAILFRTINTERMODAL` (US Rail Freight Intermodal Units)
     - `TRUCKD11` (US Truck Tonnage Index)
     - `AIRRTMFMD11` (US Air Revenue Ton-Miles of Freight)
     - `PCU483111483111` (Deep Sea Freight Transportation PPI)
  2. US BTS Land Port-of-Entry Border Freight (`us_bts_border_freight.parquet`):
     - Geocoded US-Canada & US-Mexico port-of-entry monthly Trucks, Truck Containers
       (Loaded/Empty), Trains, and Rail Containers (Loaded/Empty) with `lat`, `lon`, `h3_r8`.
  3. World Bank 8-Country Freight & Port Throughput (`global_worldbank_freight.parquet`):
     - Container Port Throughput (`IS.SHP.GOOD.TU`, TEU), Rail Goods (`IS.RRS.GOOD.MT.K6`, M ton-km),
       Air Freight (`IS.AIR.GOOD.MT.K1`, M ton-km) across USA, CAN, GBR, FRA, DEU, ESP, IND, SGP.
"""

from __future__ import annotations

import csv
import datetime
import json
from pathlib import Path
from typing import Any

import duckdb
import h3
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.insurance_ingest import _parse_num
from margagrid.osm_compiler import sha256_file


def compile_fred_freight_indices(
    fred_csvs: dict[str, tuple[Path, str, str]],
    out_dir: Path,
) -> dict[str, Any]:
    """Compile US BTS/FRED monthly freight & intermodal series into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    for sid, (csv_p, mode, label) in fred_csvs.items():
        if not csv_p.exists():
            continue
        hashes[sid] = sha256_file(csv_p)
        with csv_p.open("r", encoding="utf-8", errors="replace") as fh:
            reader = csv.reader(fh)
            _header = next(reader, None)
            for r in reader:
                if len(r) < 2:
                    continue
                dt = r[0].strip()
                val = _parse_num(r[1])
                if val is None or len(dt) < 7:
                    continue
                rows.append(
                    {
                        "series_id": sid,
                        "mode": mode,
                        "label": label,
                        "obs_month": dt[:7],
                        "year": int(dt[:4]),
                        "month": int(dt[5:7]),
                        "value": val,
                        "source_agency": "US_BTS_FRED",
                        "truth_tag": "MEASURED",
                    }
                )
    rows.sort(key=lambda r: (r["series_id"], r["obs_month"]))
    out_pq = out_dir / "us_bts_fred_freight_indices.parquet"
    tmp_pq = out_dir / ".us_bts_fred_freight_indices.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    manifest = {
        "dataset_id": "us_bts_fred_freight_indices",
        "country": "US",
        "year": max((r["year"] for r in rows), default=2026),
        "row_count": len(rows),
        "series_count": len({r["series_id"] for r in rows}),
        "valid_coord_count": 0,
        "vehicle_row_count": 0,
        "geocoding_level": "national_monthly_freight_index",
        "truth_tag": "MEASURED",
        "source_hashes": hashes,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "us_bts_fred_freight_indices_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def compile_bts_border_freight_csv(csv_path: Path, out_dir: Path) -> dict[str, Any]:
    """Compile US BTS Land Port-of-Entry freight crossings (keg4-3bc2) into geocoded ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(csv_path)
    out_pq = out_dir / "us_bts_border_freight.parquet"
    tmp_pq = out_dir / ".us_bts_border_freight.tmp.parquet"

    rows: list[dict[str, Any]] = []
    valid_coords = 0
    max_yr = 2024
    freight_measures = {
        "Trucks",
        "Truck Containers Loaded",
        "Truck Containers Empty",
        "Trains",
        "Rail Containers Loaded",
        "Rail Containers Empty",
    }

    with csv_path.open("r", encoding="utf-8", errors="replace") as fh:
        reader = csv.DictReader(fh)
        for idx, r in enumerate(reader):
            meas = (r.get("measure") or "").strip()
            if meas not in freight_measures:
                continue
            val = _parse_num(r.get("value"))
            if val is None or val <= 0:
                continue
            dt_str = (r.get("date") or "").strip()
            # Format like "Sep 2026" or "2026-09-01"
            yr = 0
            for tok in dt_str.replace("-", " ").split():
                if tok.isdigit() and len(tok) == 4:
                    yr = int(tok)
                    break
            if yr > max_yr:
                max_yr = yr
            la = _parse_num(r.get("latitude"))
            lo = _parse_num(r.get("longitude"))
            h3_v: str | None = None
            has_c = False
            if la is not None and lo is not None and 24.0 <= la <= 72.0 and -170.0 <= lo <= -60.0:
                has_c = True
                h3_v = h3.latlng_to_cell(la, lo, 8)
                valid_coords += 1
            else:
                la, lo = None, None
            pcode = (r.get("port_code") or "").strip()
            rows.append(
                {
                    "event_id": f"BTS_POE_{pcode}_{idx}",
                    "port_name": (r.get("port_name") or "").strip(),
                    "state": (r.get("state") or "").strip(),
                    "port_code": pcode,
                    "border": (r.get("border") or "").strip(),
                    "date_str": dt_str,
                    "year": yr,
                    "measure": meas,
                    "mode": "rail" if ("Rail" in meas or "Train" in meas) else "truck",
                    "value": int(round(val)),
                    "lat": la,
                    "lon": lo,
                    "has_valid_coords": has_c,
                    "h3_r8": h3_v,
                    "truth_tag": "MEASURED",
                }
            )

    pq.write_table(pa.Table.from_pylist(rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    manifest = {
        "dataset_id": "us_bts_border_freight",
        "country": "US_CA_MX",
        "year": max_yr,
        "row_count": len(rows),
        "valid_coord_count": valid_coords,
        "vehicle_row_count": 0,
        "geocoding_level": "land_port_of_entry_lat_lon_wgs84",
        "truth_tag": "MEASURED",
        "source_sha256": source_sha,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "us_bts_border_freight_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def compile_worldbank_freight_jsons(
    wb_files: dict[str, tuple[Path, str, str]],
    out_dir: Path,
) -> dict[str, Any]:
    """Compile World Bank multi-country port TEU, rail ton-km, and air ton-km benchmarks into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    for ind_id, (json_p, mode, unit) in wb_files.items():
        if not json_p.exists():
            continue
        hashes[ind_id] = sha256_file(json_p)
        payload = json.loads(json_p.read_text(encoding="utf-8"))
        entries = payload[1] if isinstance(payload, list) and len(payload) >= 2 and isinstance(payload[1], list) else []
        for item in entries:
            val = item.get("value")
            yr_s = str(item.get("date") or "")
            if val is None or not yr_s.isdigit():
                continue
            rows.append(
                {
                    "indicator_id": ind_id,
                    "indicator_name": (item.get("indicator") or {}).get("value", ind_id),
                    "mode": mode,
                    "unit": unit,
                    "country_iso3": str(item.get("countryiso3code") or ""),
                    "country_name": (item.get("country") or {}).get("value", ""),
                    "year": int(yr_s),
                    "value": round(float(val), 2),
                    "source_agency": "WORLD_BANK_WDI",
                    "truth_tag": "MEASURED",
                }
            )
    rows.sort(key=lambda r: (r["indicator_id"], r["country_iso3"], r["year"]))
    out_pq = out_dir / "global_worldbank_freight.parquet"
    tmp_pq = out_dir / ".global_worldbank_freight.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    countries = sorted({r["country_iso3"] for r in rows})
    manifest = {
        "dataset_id": "global_worldbank_freight",
        "country": f"GLOBAL_{len(countries)}",
        "year": max((r["year"] for r in rows), default=2024),
        "row_count": len(rows),
        "countries": countries,
        "indicators": sorted({r["indicator_id"] for r in rows}),
        "valid_coord_count": 0,
        "vehicle_row_count": 0,
        "geocoding_level": "country_annual_freight_benchmark",
        "truth_tag": "MEASURED",
        "source_hashes": hashes,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "global_worldbank_freight_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def compile_worldbank_road_safety_json(
    json_p: Path,
    out_dir: Path,
) -> dict[str, Any]:
    """Compile World Bank / WHO road traffic mortality rate (SH.STA.TRAF.P5) into ZSTD Parquet.

    Tagged `ESTIMATED` per Constitution Art. 2 because WHO Global Health Observatory
    harmonizes civil registration and modeled estimates across countries with uneven
    vital-registration completeness.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(json_p)
    payload = json.loads(json_p.read_text(encoding="utf-8"))
    entries = payload[1] if isinstance(payload, list) and len(payload) >= 2 and isinstance(payload[1], list) else []
    rows: list[dict[str, Any]] = []
    for item in entries:
        val = item.get("value")
        yr_s = str(item.get("date") or "")
        if val is None or not yr_s.isdigit():
            continue
        rows.append(
            {
                "indicator_id": "SH.STA.TRAF.P5",
                "indicator_name": (item.get("indicator") or {}).get(
                    "value", "Mortality caused by road traffic injury (per 100,000 population)"
                ),
                "unit": "deaths_per_100k_pop",
                "country_iso3": str(item.get("countryiso3code") or ""),
                "country_name": (item.get("country") or {}).get("value", ""),
                "year": int(yr_s),
                "mortality_per_100k": round(float(val), 2),
                "source_agency": "WHO_WORLD_BANK_WDI",
                "truth_tag": "ESTIMATED",
            }
        )
    rows.sort(key=lambda r: (r["country_iso3"], r["year"]))
    out_pq = out_dir / "global_worldbank_road_safety.parquet"
    tmp_pq = out_dir / ".global_worldbank_road_safety.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    countries = sorted({r["country_iso3"] for r in rows})
    manifest = {
        "dataset_id": "global_worldbank_road_safety",
        "country": f"GLOBAL_{len(countries)}",
        "year": max((r["year"] for r in rows), default=2019),
        "row_count": len(rows),
        "countries": countries,
        "indicators": ["SH.STA.TRAF.P5"],
        "valid_coord_count": 0,
        "vehicle_row_count": 0,
        "geocoding_level": "country_annual_road_safety_benchmark",
        "truth_tag": "ESTIMATED",
        "source_sha256": source_sha,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "global_worldbank_road_safety_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest
