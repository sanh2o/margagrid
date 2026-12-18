"""Layer-1 Public Actuarial & Insurance Risk Data Ingestion Pipeline.

Strictly adheres to Constitution Art. 8 (Drive-first, SHA-256 locked, local raw purge)
and Art. 9 (Actuarial & Legal Safety Rail: 100% public, open government/regulatory/academic
actuarial datasets ONLY; zero proprietary insurer scraping, zero PII, research-only).

Supported open datasets compiled to ZSTD Parquet under `${MARGADATA_DIR}/reality/insurance/`:
  1. OpenML `freMTPL2freq` (ID 41214, CC0, ~678k French MTPL policy-years) &
     `freMTPL2sev` (ID 41215, CC0, ~26.6k EUR claim amounts) — open actuarial pricing benchmark.
  2. UK DfT `RAS4001` (UK OGL v3.0, ODS) — official Great Britain Value of Prevention
     per reported collision & casualty in GBP, including Insurance Admin & Property Damage.
  3. Transatlantic Motor Insurance & Claims-Severity Inflation Ledger:
     - US BLS/FRED `PCU5241265241261` (PPI Private Passenger Auto Insurance)
     - US BLS/FRED `PCU9241269241262` (PPI Commercial Auto Insurance)
     - US BLS API `CUSR0000SETE` (CPI-U Motor Vehicle Insurance)
     - US BLS/FRED `CUSR0000SETD` (CPI-U Motor Vehicle Maintenance & Repair)
     - US BLS/FRED `CPIMEDSL` (CPI-U Medical Care)
     - UK ONS `L7JE` / MM23 (CPI Motor Vehicle Insurance, 2015=100)
"""

from __future__ import annotations

import csv
import datetime
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.osm_compiler import sha256_file


def _parse_num(val: str | None) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("£", "").replace("%", "")
    if not s or s in {"-", "..", "[x]", "[z]", "x", "n/a", "N/A", "."}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _read_ods_sheets(ods_path: Path) -> dict[str, list[list[str]]]:
    """Read all non-empty sheets from an ODS workbook using Python stdlib only."""
    ns = {
        "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
        "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    }
    sheets: dict[str, list[list[str]]] = {}
    with zipfile.ZipFile(ods_path, "r") as zf:
        root = ET.fromstring(zf.read("content.xml"))
    for tbl in root.findall(".//table:table", ns):
        tname = tbl.attrib.get("{urn:oasis:names:tc:opendocument:xmlns:table:1.0}name", "")
        rows: list[list[str]] = []
        for tr in tbl.findall("table:table-row", ns):
            vals: list[str] = []
            for tc in tr.findall("table:table-cell", ns):
                rep = int(
                    tc.attrib.get(
                        "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}number-columns-repeated",
                        "1",
                    )
                )
                txt = " ".join("".join(p.itertext()) for p in tc.findall("text:p", ns)).strip()
                vals.extend([txt] * min(rep, 25))
            while vals and vals[-1] == "":
                vals.pop()
            if any(vals):
                rows.append(vals)
        if rows:
            sheets[tname] = rows
    return sheets


def compile_uk_dft_ras4001_ods(ods_path: Path, out_dir: Path) -> dict[str, Any]:
    """Compile UK DfT RAS4001 ODS workbook into ZSTD Parquet valuation & cost-element tables."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(ods_path)
    sheets = _read_ods_sheets(ods_path)

    # 1. Average_value_road_type: per-collision official GBP valuation by severity & road class
    avg_rows: list[dict[str, Any]] = []
    for r in sheets.get("Average_value_road_type", []):
        if len(r) < 7 or not r[0].isdigit():
            continue
        yr = int(r[0])
        price_yr = int(r[1]) if r[1].isdigit() else yr
        sev = r[2].strip()
        avg_rows.append(
            {
                "year": yr,
                "price_year": price_yr,
                "severity": sev,
                "severity_norm": sev.lower().replace(" ", "_"),
                "built_up_gbp": _parse_num(r[3]),
                "non_built_up_gbp": _parse_num(r[4]),
                "motorway_gbp": _parse_num(r[5]),
                "all_roads_gbp": _parse_num(r[6]),
                "currency": "GBP",
                "truth_tag": "MEASURED",
            }
        )

    # Also pull per-casualty average from Average_value sheet
    cas_lookup: dict[tuple[int, str], float | None] = {}
    for r in sheets.get("Average_value", []):
        if len(r) >= 5 and r[0].isdigit():
            cas_lookup[(int(r[0]), r[2].strip().lower())] = _parse_num(r[3])
    for row in avg_rows:
        row["per_casualty_gbp"] = cas_lookup.get((row["year"], row["severity"].lower()))

    # 2. Total_value: Great Britain total GBP millions broken down by economic & insurance cost element
    elem_rows: list[dict[str, Any]] = []
    for r in sheets.get("Total_value", []):
        if len(r) < 10 or not r[0].isdigit():
            continue
        yr = int(r[0])
        sev = r[2].strip()
        lost_out = _parse_num(r[3]) or 0.0
        med = _parse_num(r[4]) or 0.0
        human = _parse_num(r[5]) or 0.0
        police = _parse_num(r[6]) or 0.0
        ins_admin = _parse_num(r[7]) or 0.0
        prop_dmg = _parse_num(r[8]) or 0.0
        total_m = _parse_num(r[9]) or 0.0
        direct_econ_m = round(lost_out + med + police + ins_admin + prop_dmg, 2)
        elem_rows.append(
            {
                "year": yr,
                "severity": sev,
                "severity_norm": sev.lower().replace(" ", "_"),
                "lost_output_gbp_m": lost_out,
                "medical_ambulance_gbp_m": med,
                "human_wtp_gbp_m": human,
                "police_gbp_m": police,
                "insurance_admin_gbp_m": ins_admin,
                "property_damage_gbp_m": prop_dmg,
                "direct_economic_gbp_m": direct_econ_m,
                "total_gbp_m": total_m,
                "direct_economic_share_pct": round((direct_econ_m / max(total_m, 0.1)) * 100.0, 2),
                "currency": "GBP_MILLIONS",
                "truth_tag": "MEASURED",
            }
        )

    val_pq = out_dir / "uk_dft_ras4001_valuation.parquet"
    val_tmp = out_dir / ".uk_dft_ras4001_valuation.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(avg_rows), val_tmp, compression="zstd", compression_level=6)
    val_tmp.replace(val_pq)

    elem_pq = out_dir / "uk_dft_ras4001_elements.parquet"
    elem_tmp = out_dir / ".uk_dft_ras4001_elements.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(elem_rows), elem_tmp, compression="zstd", compression_level=6)
    elem_tmp.replace(elem_pq)

    latest_yr = max((r["year"] for r in avg_rows), default=2025)
    manifest = {
        "dataset_id": "uk_dft_ras4001_valuation",
        "country": "UK",
        "year": latest_yr,
        "row_count": len(avg_rows),
        "elements_row_count": len(elem_rows),
        "valid_coord_count": 0,
        "vehicle_row_count": 0,
        "geocoding_level": "national_severity_road_type_valuation",
        "truth_tag": "MEASURED",
        "source_sha256": source_sha,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "uk_dft_ras4001_valuation_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def compile_fremtpl2_parquets(freq_raw: Path, sev_raw: Path, out_dir: Path) -> dict[str, Any]:
    """Standardize OpenML CC0 freMTPL2freq (678k policies) + freMTPL2sev (26.6k claims) into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    freq_sha = sha256_file(freq_raw)
    sev_sha = sha256_file(sev_raw)

    freq_out = out_dir / "eu_fremtpl2_freq.parquet"
    sev_out = out_dir / "eu_fremtpl2_sev.parquet"
    freq_tmp = out_dir / ".eu_fremtpl2_freq.tmp.parquet"
    sev_tmp = out_dir / ".eu_fremtpl2_sev.tmp.parquet"

    con = duckdb.connect(database=":memory:")
    try:
        con.execute(
            f"""
            COPY (
                SELECT
                    CAST(IDpol AS BIGINT) AS policy_id,
                    CAST(ClaimNb AS INTEGER) AS claim_nb,
                    LEAST(GREATEST(CAST(Exposure AS DOUBLE), 0.001), 1.0) AS exposure_yr,
                    CAST(Area AS VARCHAR) AS area_code,
                    CAST(VehPower AS INTEGER) AS veh_power,
                    CAST(VehAge AS INTEGER) AS veh_age,
                    CAST(DrivAge AS INTEGER) AS driv_age,
                    CAST(BonusMalus AS INTEGER) AS bonus_malus,
                    CAST(VehBrand AS VARCHAR) AS veh_brand,
                    CAST(VehGas AS VARCHAR) AS veh_gas,
                    CAST(Density AS DOUBLE) AS pop_density_km2,
                    CAST(Region AS VARCHAR) AS region_code,
                    'MEASURED' AS truth_tag
                FROM read_parquet('{freq_raw.as_posix()}')
            ) TO '{freq_tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT
                    CAST(IDpol AS BIGINT) AS policy_id,
                    CAST(ClaimAmount AS DOUBLE) AS claim_amount_eur,
                    'EUR' AS currency,
                    'MEASURED' AS truth_tag
                FROM read_parquet('{sev_raw.as_posix()}')
                WHERE CAST(ClaimAmount AS DOUBLE) > 0
            ) TO '{sev_tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        n_pol, tot_exp, tot_claims = con.execute(
            f"SELECT COUNT(*), ROUND(SUM(exposure_yr), 1), SUM(claim_nb) FROM read_parquet('{freq_tmp.as_posix()}')"
        ).fetchone()
        n_sev, tot_eur = con.execute(
            f"SELECT COUNT(*), ROUND(SUM(claim_amount_eur), 2) FROM read_parquet('{sev_tmp.as_posix()}')"
        ).fetchone()
    finally:
        con.close()

    freq_tmp.replace(freq_out)
    sev_tmp.replace(sev_out)

    manifest = {
        "dataset_id": "eu_fremtpl2_freq",
        "country": "FR",
        "year": "benchmark",
        "row_count": int(n_pol),
        "total_exposure_years": float(tot_exp),
        "total_claim_count": int(tot_claims),
        "severity_row_count": int(n_sev),
        "total_claim_amount_eur": float(tot_eur),
        "valid_coord_count": 0,
        "vehicle_row_count": 0,
        "geocoding_level": "french_region_and_density_band",
        "truth_tag": "MEASURED",
        "source_sha256": freq_sha,
        "severity_sha256": sev_sha,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "eu_fremtpl2_freq_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


_ONS_MONTH_MAP = {
    "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04", "MAY": "05", "JUN": "06",
    "JUL": "07", "AUG": "08", "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
}
_ONS_YM_RE = re.compile(r"^(\d{4})\s+(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)$")


def compile_macro_insurance_inflation(
    fred_csvs: dict[str, tuple[Path, str, str]],
    bls_json_path: Path | None,
    ons_csv_path: Path | None,
    out_dir: Path,
) -> dict[str, Any]:
    """Unify US BLS/FRED & UK ONS official motor insurance and claims-severity inflation series."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    source_hashes: dict[str, str] = {}

    # 1. FRED monthly CSVs (observation_date,VALUE)
    for series_id, (csv_p, country, label) in fred_csvs.items():
        if not csv_p.exists():
            continue
        source_hashes[series_id] = sha256_file(csv_p)
        with csv_p.open("r", encoding="utf-8", errors="replace") as fh:
            reader = csv.reader(fh)
            _header = next(reader, None)
            for r in reader:
                if len(r) < 2:
                    continue
                dt_str = r[0].strip()
                val = _parse_num(r[1])
                if val is None or len(dt_str) < 7:
                    continue
                rows.append(
                    {
                        "series_id": series_id,
                        "country": country,
                        "label": label,
                        "obs_month": dt_str[:7],
                        "year": int(dt_str[:4]),
                        "month": int(dt_str[5:7]),
                        "index_value": val,
                        "source_agency": "US_BLS_FRED",
                        "truth_tag": "MEASURED",
                    }
                )

    # 2. US BLS Public API JSON (CUSR0000SETE — US CPI-U Motor Vehicle Insurance)
    if bls_json_path and bls_json_path.exists():
        source_hashes["US_CPI_MOTOR_VEHICLE_INS"] = sha256_file(bls_json_path)
        payload = json.loads(bls_json_path.read_text(encoding="utf-8"))
        for s in (payload.get("Results") or {}).get("series") or []:
            for pt in s.get("data") or []:
                period = str(pt.get("period", ""))
                if not period.startswith("M") or period == "M13":
                    continue
                yr = int(pt["year"])
                mo = int(period[1:])
                val = _parse_num(pt.get("value"))
                if val is None:
                    continue
                rows.append(
                    {
                        "series_id": "US_CPI_MOTOR_VEHICLE_INS",
                        "country": "US",
                        "label": "US CPI-U: Motor Vehicle Insurance (CUSR0000SETE)",
                        "obs_month": f"{yr:04d}-{mo:02d}",
                        "year": yr,
                        "month": mo,
                        "index_value": val,
                        "source_agency": "US_BLS_API",
                        "truth_tag": "MEASURED",
                    }
                )

    # 3. UK ONS MM23 CSV (L7JE — UK CPI Motor Vehicle Insurance 2015=100)
    if ons_csv_path and ons_csv_path.exists():
        source_hashes["UK_CPI_MOTOR_VEHICLE_INS"] = sha256_file(ons_csv_path)
        with ons_csv_path.open("r", encoding="utf-8", errors="replace") as fh:
            reader = csv.reader(fh)
            for r in reader:
                if len(r) < 2:
                    continue
                m = _ONS_YM_RE.match(r[0].strip().upper())
                if not m:
                    continue
                yr = int(m.group(1))
                mo_s = _ONS_MONTH_MAP[m.group(2)]
                val = _parse_num(r[1])
                if val is None:
                    continue
                rows.append(
                    {
                        "series_id": "UK_CPI_MOTOR_VEHICLE_INS",
                        "country": "UK",
                        "label": "UK ONS CPI: Motor Vehicle Insurance 2015=100 (L7JE)",
                        "obs_month": f"{yr:04d}-{mo_s}",
                        "year": yr,
                        "month": int(mo_s),
                        "index_value": val,
                        "source_agency": "UK_ONS_MM23",
                        "truth_tag": "MEASURED",
                    }
                )

    rows.sort(key=lambda r: (r["series_id"], r["obs_month"]))
    out_pq = out_dir / "macro_insurance_inflation.parquet"
    tmp_pq = out_dir / ".macro_insurance_inflation.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    latest_yr = max((r["year"] for r in rows), default=2026)
    manifest = {
        "dataset_id": "macro_insurance_inflation",
        "country": "US_UK",
        "year": latest_yr,
        "row_count": len(rows),
        "series_count": len({r["series_id"] for r in rows}),
        "valid_coord_count": 0,
        "vehicle_row_count": 0,
        "geocoding_level": "national_monthly_price_index",
        "truth_tag": "MEASURED",
        "source_hashes": source_hashes,
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "macro_insurance_inflation_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest
