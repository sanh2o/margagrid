"""Layer-1 Empirical Reality Ledger crash compilers (FARS, CRSS, STATS19) via DuckDB."""

from __future__ import annotations

import csv
import datetime
import json
import math
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import h3
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.osm_compiler import sha256_file
from margagrid.schemas import CrashSummary


def _find_zip_member(zf: zipfile.ZipFile, target_name: str) -> str:
    low_target = target_name.lower()
    for name in zf.namelist():
        if Path(name).name.lower() == low_target and not name.endswith("/"):
            return name
    raise FileNotFoundError(f"{target_name} not found inside {zf.filename}")


def _extract_to_utf8(zf: zipfile.ZipFile, member: str, dst_dir: Path) -> Path:
    raw_bytes = zf.read(member)
    out_path = dst_dir / Path(member).name.lower()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1")
    out_path.write_text(text, encoding="utf-8")
    return out_path


def _register_h3_udf(con: duckdb.DuckDBPyConnection) -> None:
    def to_h3_r8(lat: float | None, lon: float | None) -> str | None:
        if lat is None or lon is None:
            return None
        return h3.latlng_to_cell(lat, lon, 8)

    con.create_function("to_h3_r8", to_h3_r8, ["DOUBLE", "DOUBLE"], "VARCHAR", null_handling="special")


def _read_csv_header(csv_path: Path, delimiter: str = ",") -> set[str]:
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        header = next(reader)
    return {col.strip() for col in header}


def _table_columns_lower(con: duckdb.DuckDBPyConnection, table_name: str) -> dict[str, str]:
    """Return {lower_stripped_name: exact_duckdb_column_name} for a loaded DuckDB table."""
    cols: dict[str, str] = {}
    for row in con.execute(f"DESCRIBE {table_name}").fetchall():
        raw_name = str(row[0])
        clean = raw_name.lstrip("\ufeff").strip().lower()
        cols[clean] = raw_name
    return cols


def compile_fars_zip(zip_path: Path, out_dir: Path, year: int = 2024) -> CrashSummary:
    """Compile US NHTSA FARS national CSV ZIP into ZSTD crash + vehicle Parquet tables."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(zip_path)

    with tempfile.TemporaryDirectory(prefix="fars_extract_") as tmp_str:
        tmp_dir = Path(tmp_str)
        with zipfile.ZipFile(zip_path, "r") as zf:
            acc_csv = _extract_to_utf8(zf, _find_zip_member(zf, "accident.csv"), tmp_dir)
            veh_csv = _extract_to_utf8(zf, _find_zip_member(zf, "vehicle.csv"), tmp_dir)

        acc_cols = {c.upper(): c for c in _read_csv_header(acc_csv)}
        veh_cols = {c.upper(): c for c in _read_csv_header(veh_csv)}

        def acol(name: str, default_sql: str = "NULL") -> str:
            return f'"{acc_cols[name]}"' if name in acc_cols else default_sql

        def vcol(name: str, default_sql: str = "NULL") -> str:
            return f'"{veh_cols[name]}"' if name in veh_cols else default_sql

        con = duckdb.connect(database=":memory:")
        _register_h3_udf(con)

        crashes_out = out_dir / f"us_fars_{year}_crashes.parquet"
        vehicles_out = out_dir / f"us_fars_{year}_vehicles.parquet"

        con.execute(
            f"""
            CREATE TABLE fars_raw AS
            SELECT * FROM read_csv('{acc_csv.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
            """
        )

        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'FARS_' || {year} || '_' || TRIM({acol('ST_CASE')}) AS event_id,
                        'us_fars' AS source,
                        'US' AS country,
                        COALESCE(TRY_CAST({acol('YEAR')} AS INTEGER), {year}) AS year,
                        TRY_CAST({acol('MONTH')} AS INTEGER) AS month,
                        TRY_CAST({acol('DAY')} AS INTEGER) AS day,
                        CASE
                            WHEN TRY_CAST({acol('HOUR')} AS INTEGER) BETWEEN 0 AND 23
                            THEN TRY_CAST({acol('HOUR')} AS INTEGER)
                            ELSE NULL
                        END AS hour,
                        TRY_CAST({acol('STATE')} AS INTEGER) AS state_code,
                        TRY_CAST({acol('COUNTY')} AS INTEGER) AS county_code,
                        TRY_CAST({acol('LATITUDE')} AS DOUBLE) AS raw_lat,
                        TRY_CAST({acol('LONGITUD')} AS DOUBLE) AS raw_lon,
                        TRY_CAST({acol('FATALS')} AS INTEGER) AS fatalities,
                        TRY_CAST({acol('VE_TOTAL')} AS INTEGER) AS vehicles_involved,
                        TRY_CAST({acol('PERSONS')} AS INTEGER) AS persons_involved,
                        TRY_CAST({acol('ROUTE')} AS INTEGER) AS route_type,
                        TRY_CAST({acol('RUR_URB')} AS INTEGER) AS urban_rural,
                        TRY_CAST({acol('LGT_COND')} AS INTEGER) AS light_cond,
                        TRY_CAST({acol('WEATHER')} AS INTEGER) AS weather_cond
                    FROM fars_raw
                ),
                cleaned AS (
                    SELECT
                        event_id,
                        source,
                        country,
                        year,
                        month,
                        day,
                        hour,
                        state_code,
                        county_code,
                        CASE
                            WHEN raw_lat IS NULL OR raw_lat IN (77.7777, 88.8888, 99.9999)
                                 OR raw_lat < -90.0 OR raw_lat > 90.0
                                 OR raw_lon IS NULL OR raw_lon IN (777.7777, 888.8888, 999.9999)
                                 OR raw_lon < -180.0 OR raw_lon > 180.0
                            THEN NULL
                            ELSE raw_lat
                        END AS lat,
                        CASE
                            WHEN raw_lat IS NULL OR raw_lat IN (77.7777, 88.8888, 99.9999)
                                 OR raw_lat < -90.0 OR raw_lat > 90.0
                                 OR raw_lon IS NULL OR raw_lon IN (777.7777, 888.8888, 999.9999)
                                 OR raw_lon < -180.0 OR raw_lon > 180.0
                            THEN NULL
                            ELSE raw_lon
                        END AS lon
                        ,fatalities,vehicles_involved,persons_involved,route_type,urban_rural,light_cond,weather_cond
                    FROM parsed
                )
                SELECT
                    event_id,
                    source,
                    country,
                    year,
                    month,
                    day,
                    hour,
                    state_code,
                    county_code,
                    lat,
                    lon,
                    (lat IS NOT NULL AND lon IS NOT NULL) AS has_valid_coords,
                    to_h3_r8(lat, lon) AS h3_r8,
                    'fatal' AS severity,
                    fatalities,
                    vehicles_involved,
                    persons_involved,
                    route_type,
                    urban_rural,
                    light_cond,
                    weather_cond,
                    'MEASURED' AS truth_tag
                FROM cleaned
            ) TO '{crashes_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        con.execute(
            f"""
            CREATE TABLE fars_veh_raw AS
            SELECT * FROM read_csv('{veh_csv.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT
                    'FARS_' || {year} || '_' || TRIM({vcol('ST_CASE')}) AS event_id,
                    TRY_CAST({vcol('VEH_NO')} AS INTEGER) AS veh_no,
                    TRY_CAST({vcol('STATE')} AS INTEGER) AS state_code,
                    TRY_CAST({vcol('BODY_TYP')} AS INTEGER) AS body_typ,
                    COALESCE(NULLIF(TRIM({vcol('VPICMAKE', "NULL")}), ''), NULLIF(TRIM({vcol('MAKE', "NULL")}), '')) AS vpic_make,
                    COALESCE(NULLIF(TRIM({vcol('VPICMODEL', "NULL")}), ''), NULLIF(TRIM({vcol('MODEL', "NULL")}), '')) AS vpic_model,
                    TRY_CAST({vcol('MOD_YEAR')} AS INTEGER) AS mod_year,
                    TRY_CAST({vcol('HIT_RUN')} AS INTEGER) AS hit_run,
                    TRY_CAST({vcol('TRAV_SP')} AS INTEGER) AS trav_sp,
                    TRY_CAST({vcol('SPEEDREL')} AS INTEGER) AS speed_rel,
                    TRY_CAST({vcol('DR_DRINK')} AS INTEGER) AS dr_drink,
                    TRY_CAST({vcol('DEATHS')} AS INTEGER) AS deaths,
                    'MEASURED' AS truth_tag
                FROM fars_veh_raw
            ) TO '{vehicles_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        row_count, valid_coords = con.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM '{crashes_out.as_posix()}'"
        ).fetchone()
        veh_count = con.execute(f"SELECT COUNT(*) FROM '{vehicles_out.as_posix()}'").fetchone()[0]
        con.close()

    summary = CrashSummary(
        dataset_id=f"us_fars_{year}",
        country="US",
        year=year,
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=int(veh_count),
        geocoding_level="point_lat_lon_with_sentinels_nulled",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"us_fars_{year}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_crss_zip(zip_path: Path, out_dir: Path, year: int = 2024) -> CrashSummary:
    """Compile US NHTSA CRSS probability-sample CSV ZIP into ZSTD crash + vehicle Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(zip_path)

    with tempfile.TemporaryDirectory(prefix="crss_extract_") as tmp_str:
        tmp_dir = Path(tmp_str)
        with zipfile.ZipFile(zip_path, "r") as zf:
            acc_csv = _extract_to_utf8(zf, _find_zip_member(zf, "accident.csv"), tmp_dir)
            veh_csv = _extract_to_utf8(zf, _find_zip_member(zf, "vehicle.csv"), tmp_dir)

        acc_cols = {c.upper(): c for c in _read_csv_header(acc_csv)}
        veh_cols = {c.upper(): c for c in _read_csv_header(veh_csv)}

        def acol(name: str, default_sql: str = "NULL") -> str:
            return f'"{acc_cols[name]}"' if name in acc_cols else default_sql

        def vcol(name: str, default_sql: str = "NULL") -> str:
            return f'"{veh_cols[name]}"' if name in veh_cols else default_sql

        con = duckdb.connect(database=":memory:")
        crashes_out = out_dir / f"us_crss_{year}_crashes.parquet"
        vehicles_out = out_dir / f"us_crss_{year}_vehicles.parquet"

        con.execute(
            f"""
            CREATE TABLE crss_raw AS
            SELECT * FROM read_csv('{acc_csv.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT
                    'CRSS_' || {year} || '_' || TRIM({acol('CASENUM')}) AS event_id,
                    'us_crss' AS source,
                    'US' AS country,
                    COALESCE(TRY_CAST({acol('YEAR')} AS INTEGER), {year}) AS year,
                    TRY_CAST({acol('MONTH')} AS INTEGER) AS month,
                    CASE
                        WHEN TRY_CAST({acol('HOUR')} AS INTEGER) BETWEEN 0 AND 23
                        THEN TRY_CAST({acol('HOUR')} AS INTEGER)
                        ELSE NULL
                    END AS hour,
                    TRY_CAST({acol('WEIGHT')} AS DOUBLE) AS sample_weight,
                    TRY_CAST({acol('PSU')} AS INTEGER) AS psu,
                    TRY_CAST({acol('PSUSTRAT')} AS INTEGER) AS psu_strat,
                    TRY_CAST({acol('REGION')} AS INTEGER) AS census_region,
                    TRY_CAST({acol('URBANICITY')} AS INTEGER) AS urbanicity,
                    TRY_CAST({acol('MAX_SEV')} AS INTEGER) AS max_sev,
                    TRY_CAST({acol('NUM_INJ')} AS INTEGER) AS num_inj,
                    TRY_CAST({acol('VE_TOTAL')} AS INTEGER) AS vehicles_involved,
                    TRY_CAST({acol('WEATHER')} AS INTEGER) AS weather_cond,
                    TRY_CAST({acol('LGT_COND')} AS INTEGER) AS light_cond,
                    'MEASURED' AS truth_tag
                FROM crss_raw
            ) TO '{crashes_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        con.execute(
            f"""
            CREATE TABLE crss_veh_raw AS
            SELECT * FROM read_csv('{veh_csv.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT
                    'CRSS_' || {year} || '_' || TRIM({vcol('CASENUM')}) AS event_id,
                    TRY_CAST({vcol('VEH_NO')} AS INTEGER) AS veh_no,
                    TRY_CAST({vcol('WEIGHT')} AS DOUBLE) AS sample_weight,
                    TRY_CAST({vcol('BODY_TYP')} AS INTEGER) AS body_typ,
                    TRY_CAST({vcol('MOD_YEAR')} AS INTEGER) AS mod_year,
                    COALESCE(NULLIF(TRIM({vcol('VPICMAKE', "NULL")}), ''), NULLIF(TRIM({vcol('MAKE', "NULL")}), '')) AS vpic_make,
                    COALESCE(NULLIF(TRIM({vcol('VPICMODEL', "NULL")}), ''), NULLIF(TRIM({vcol('MODEL', "NULL")}), '')) AS vpic_model,
                    TRY_CAST({vcol('TOWED')} AS INTEGER) AS towed,
                    TRY_CAST({vcol('MAX_VSEV')} AS INTEGER) AS max_vsev,
                    'MEASURED' AS truth_tag
                FROM crss_veh_raw
            ) TO '{vehicles_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        row_count = con.execute(f"SELECT COUNT(*) FROM '{crashes_out.as_posix()}'").fetchone()[0]
        veh_count = con.execute(f"SELECT COUNT(*) FROM '{vehicles_out.as_posix()}'").fetchone()[0]
        con.close()

    summary = CrashSummary(
        dataset_id=f"us_crss_{year}",
        country="US",
        year=year,
        row_count=int(row_count),
        valid_coord_count=0,
        vehicle_row_count=int(veh_count),
        geocoding_level="region_urbanicity_sample",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"us_crss_{year}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_stats19_csv(csv_path: Path, out_dir: Path, year: int = 2024) -> CrashSummary:
    """Compile UK DfT STATS19 collision CSV into ZSTD Parquet with H3-r8 cells."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(csv_path)

    cols = {c.lower(): c for c in _read_csv_header(csv_path)}

    def col(candidates: list[str], default_sql: str = "NULL") -> str:
        for cand in candidates:
            if cand in cols:
                return f'"{cols[cand]}"'
        return default_sql

    con = duckdb.connect(database=":memory:")
    _register_h3_udf(con)
    crashes_out = out_dir / f"uk_stats19_{year}_crashes.parquet"

    con.execute(
        f"""
        CREATE TABLE stats19_raw AS
        SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
        """
    )

    idx_col = col(["collision_index", "accident_index"])
    sev_col = col(["collision_severity", "accident_severity"])
    yr_col = col(["collision_year", "accident_year"])

    con.execute(
        f"""
        COPY (
            WITH parsed AS (
                SELECT
                    'UK_' || TRIM({idx_col}) AS event_id,
                    'uk_stats19' AS source,
                    'UK' AS country,
                    COALESCE(TRY_CAST({yr_col} AS INTEGER), {year}) AS year,
                    {col(['date'])} AS date_str,
                    TRY_CAST(SPLIT_PART({col(['time'])}, ':', 1) AS INTEGER) AS hour,
                    TRY_CAST({col(['latitude'])} AS DOUBLE) AS raw_lat,
                    TRY_CAST({col(['longitude'])} AS DOUBLE) AS raw_lon,
                    CASE TRY_CAST({sev_col} AS INTEGER)
                        WHEN 1 THEN 'fatal'
                        WHEN 2 THEN 'serious'
                        WHEN 3 THEN 'slight'
                        ELSE 'unknown'
                    END AS severity,
                    TRY_CAST({col(['number_of_vehicles'])} AS INTEGER) AS vehicles_involved,
                    TRY_CAST({col(['number_of_casualties'])} AS INTEGER) AS casualties,
                    TRY_CAST({col(['first_road_class'])} AS INTEGER) AS road_class,
                    TRY_CAST({col(['speed_limit'])} AS INTEGER) AS speed_limit_mph,
                    TRY_CAST({col(['junction_detail'])} AS INTEGER) AS junction_detail,
                    TRY_CAST({col(['light_conditions'])} AS INTEGER) AS light_cond,
                    TRY_CAST({col(['weather_conditions'])} AS INTEGER) AS weather_cond,
                    TRY_CAST({col(['road_surface_conditions'])} AS INTEGER) AS road_surface,
                    TRY_CAST({col(['urban_or_rural_area'])} AS INTEGER) AS urban_rural
                FROM stats19_raw
            ),
            cleaned AS (
                SELECT
                    event_id,
                    source,
                    country,
                    year,
                    date_str,
                    CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                    CASE
                        WHEN raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0
                        THEN raw_lat ELSE NULL
                    END AS lat,
                    CASE
                        WHEN raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0
                        THEN raw_lon ELSE NULL
                    END AS lon,
                    severity,
                    vehicles_involved,
                    casualties,
                    road_class,
                    speed_limit_mph,
                    junction_detail,
                    light_cond,
                    weather_cond,
                    road_surface,
                    urban_rural
                FROM parsed
            )
            SELECT
                event_id,
                source,
                country,
                year,
                date_str,
                hour,
                lat,
                lon,
                (lat IS NOT NULL AND lon IS NOT NULL) AS has_valid_coords,
                to_h3_r8(lat, lon) AS h3_r8,
                severity,
                vehicles_involved,
                casualties,
                road_class,
                speed_limit_mph,
                junction_detail,
                light_cond,
                weather_cond,
                road_surface,
                urban_rural,
                'MEASURED' AS truth_tag
            FROM cleaned
        ) TO '{crashes_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
    )

    row_count, valid_coords = con.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM '{crashes_out.as_posix()}'"
    ).fetchone()
    con.close()

    summary = CrashSummary(
        dataset_id=f"uk_stats19_{year}",
        country="UK",
        year=year,
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="point_lat_lon_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"uk_stats19_{year}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_stats19_vehicles_csv(csv_path: Path, out_dir: Path, year: int = 2024) -> int:
    """Compile UK DfT STATS19 vehicle CSV into ZSTD Parquet and update parent manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cols = {c.lower(): c for c in _read_csv_header(csv_path)}

    def col(candidates: list[str], default_sql: str = "NULL") -> str:
        for cand in candidates:
            if cand in cols:
                return f'"{cols[cand]}"'
        return default_sql

    con = duckdb.connect(database=":memory:")
    veh_out = out_dir / f"uk_stats19_{year}_vehicles.parquet"
    idx_col = col(["collision_index", "accident_index"])
    con.execute(
        f"""
        CREATE TABLE s19_veh_raw AS
        SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
        """
    )
    con.execute(
        f"""
        COPY (
            SELECT
                'UK_' || TRIM({idx_col}) AS event_id,
                TRY_CAST({col(['vehicle_reference'])} AS INTEGER) AS veh_no,
                TRY_CAST({col(['vehicle_type'])} AS INTEGER) AS vehicle_type,
                TRY_CAST({col(['age_of_vehicle'])} AS INTEGER) AS age_of_vehicle,
                TRY_CAST({col(['engine_capacity_cc'])} AS INTEGER) AS engine_capacity_cc,
                TRY_CAST({col(['propulsion_code'])} AS INTEGER) AS propulsion_code,
                TRY_CAST({col(['sex_of_driver'])} AS INTEGER) AS sex_of_driver,
                TRY_CAST({col(['age_band_of_driver'])} AS INTEGER) AS age_band_of_driver,
                NULLIF(TRIM({col(['generic_make_model'])}), '') AS vpic_make,
                TRY_CAST({col(['escooter_flag'])} AS INTEGER) AS escooter_flag,
                'MEASURED' AS truth_tag
            FROM s19_veh_raw
        ) TO '{veh_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
    )
    veh_count = int(con.execute(f"SELECT COUNT(*) FROM '{veh_out.as_posix()}'").fetchone()[0])
    con.close()

    manifest_p = out_dir / f"uk_stats19_{year}_manifest.json"
    if manifest_p.exists():
        m = json.loads(manifest_p.read_text(encoding="utf-8"))
        m["vehicle_row_count"] = veh_count
        manifest_p.write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
    return veh_count


def compile_uk_aadf_zip(zip_path: Path, out_dir: Path, min_year: int = 2019) -> CrashSummary:
    """Compile UK DfT AADF traffic count ZIP into measured Layer-1 exposure Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(zip_path)
    with tempfile.TemporaryDirectory(prefix="uk_aadf_") as tmp_str:
        tmp_dir = Path(tmp_str)
        with zipfile.ZipFile(zip_path, "r") as zf:
            csv_members = [n for n in zf.namelist() if n.lower().endswith(".csv") and not n.endswith("/")]
            if not csv_members:
                raise FileNotFoundError(f"No CSV found inside {zip_path}")
            csv_path = _extract_to_utf8(zf, csv_members[0], tmp_dir)

        cols = {c.lower(): c for c in _read_csv_header(csv_path)}

        def col(candidates: list[str], default_sql: str = "NULL") -> str:
            for cand in candidates:
                if cand in cols:
                    return f'"{cols[cand]}"'
            return default_sql

        con = duckdb.connect(database=":memory:")
        _register_h3_udf(con)
        out_pq = out_dir / "uk_dft_aadf_exposure.parquet"
        con.execute(
            f"""
            CREATE TABLE aadf_raw AS
            SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
            """
        )
        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        TRY_CAST({col(['count_point_id', 'cp'])} AS BIGINT) AS count_point_id,
                        TRY_CAST({col(['year', 'count_year'])} AS INTEGER) AS year,
                        TRIM({col(['region_name'])}) AS region_name,
                        TRIM({col(['local_authority_name'])}) AS local_authority_name,
                        TRIM({col(['road_name'])}) AS road_name,
                        TRIM({col(['road_type'])}) AS road_type,
                        TRY_CAST({col(['latitude'])} AS DOUBLE) AS raw_lat,
                        TRY_CAST({col(['longitude'])} AS DOUBLE) AS raw_lon,
                        COALESCE(TRY_CAST({col(['link_length_km'])} AS DOUBLE), 0.0) AS link_length_km,
                        COALESCE(TRY_CAST({col(['pedal_cycles'])} AS DOUBLE), 0.0) AS pedal_cycles,
                        COALESCE(TRY_CAST({col(['two_wheeled_motor_vehicles'])} AS DOUBLE), 0.0) AS two_wheeled_motor_vehicles,
                        COALESCE(TRY_CAST({col(['cars_and_taxis'])} AS DOUBLE), 0.0) AS cars_and_taxis,
                        COALESCE(TRY_CAST({col(['buses_and_coaches'])} AS DOUBLE), 0.0) AS buses_and_coaches,
                        COALESCE(TRY_CAST({col(['lgvs'])} AS DOUBLE), 0.0) AS lgvs,
                        COALESCE(TRY_CAST({col(['all_hgvs'])} AS DOUBLE), 0.0) AS all_hgvs,
                        COALESCE(TRY_CAST({col(['all_motor_vehicles'])} AS DOUBLE), 0.0) AS all_motor_vehicles
                    FROM aadf_raw
                    WHERE TRY_CAST({col(['year', 'count_year'])} AS INTEGER) >= {min_year}
                )
                SELECT
                    'UK_AADF_' || COALESCE(CAST(count_point_id AS VARCHAR), '0') || '_' || CAST(year AS VARCHAR) AS event_id,
                    count_point_id,
                    year,
                    region_name,
                    local_authority_name,
                    road_name,
                    road_type,
                    CASE WHEN raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0 THEN raw_lat ELSE NULL END AS lat,
                    CASE WHEN raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0 THEN raw_lon ELSE NULL END AS lon,
                    (raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0) AS has_valid_coords,
                    to_h3_r8(
                        CASE WHEN raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0 THEN raw_lat ELSE NULL END,
                        CASE WHEN raw_lat BETWEEN -90.0 AND 90.0 AND raw_lon BETWEEN -180.0 AND 180.0 THEN raw_lon ELSE NULL END
                    ) AS h3_r8,
                    link_length_km,
                    pedal_cycles,
                    two_wheeled_motor_vehicles,
                    cars_and_taxis,
                    buses_and_coaches,
                    lgvs,
                    all_hgvs,
                    all_motor_vehicles,
                    ROUND(all_motor_vehicles * link_length_km, 2) AS daily_vkt,
                    'MEASURED' AS truth_tag
                FROM parsed
            ) TO '{out_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        row_count, valid_coords = con.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM '{out_pq.as_posix()}'"
        ).fetchone()
        max_year = con.execute(f"SELECT MAX(year) FROM '{out_pq.as_posix()}'").fetchone()[0]
        con.close()

    summary = CrashSummary(
        dataset_id="uk_dft_aadf_exposure",
        country="UK",
        year=int(max_year or 2024),
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="count_point_lat_lon_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / "uk_dft_aadf_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_socrata_city_crashes(
    csv_path: Path,
    out_dir: Path,
    dataset_id: str,
    country: str,
    city: str,
) -> CrashSummary:
    """Compile DataSF or NYC Open Data municipal collision CSV into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(csv_path)
    cols = {c.lower(): c for c in _read_csv_header(csv_path)}

    def col(candidates: list[str], default_sql: str = "NULL") -> str:
        for cand in candidates:
            if cand in cols:
                return f'"{cols[cand]}"'
        return default_sql

    con = duckdb.connect(database=":memory:")
    _register_h3_udf(con)
    out_pq = out_dir / f"{dataset_id}_crashes.parquet"

    con.execute(
        f"""
        CREATE TABLE city_raw AS
        SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true, parallel=false);
        """
    )

    if city == "san_francisco":
        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'SF_' || TRIM({col(['unique_id', 'case_id_pkey'])}) AS event_id,
                        'us_sf_datasf' AS source,
                        '{country}' AS country,
                        TRY_CAST({col(['accident_year'])} AS INTEGER) AS year,
                        TRY_CAST(SPLIT_PART({col(['collision_date'])}, '-', 2) AS INTEGER) AS month,
                        TRY_CAST(SPLIT_PART({col(['collision_time'])}, ':', 1) AS INTEGER) AS hour,
                        TRY_CAST({col(['tb_latitude'])} AS DOUBLE) AS raw_lat,
                        TRY_CAST({col(['tb_longitude'])} AS DOUBLE) AS raw_lon,
                        COALESCE(TRY_CAST({col(['number_killed'])} AS INTEGER), 0) AS fatalities,
                        COALESCE(TRY_CAST({col(['number_injured'])} AS INTEGER), 0) AS injuries,
                        TRIM({col(['collision_severity'])}) AS raw_severity,
                        TRIM({col(['primary_rd'])}) AS primary_rd,
                        TRIM({col(['secondary_rd'])}) AS secondary_rd,
                        TRIM({col(['weather_1'])}) AS weather,
                        TRIM({col(['lighting'])}) AS lighting
                    FROM city_raw
                )
                SELECT
                    event_id, source, country, year, month,
                    CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                    CASE WHEN raw_lat BETWEEN 36.0 AND 39.0 AND raw_lon BETWEEN -124.0 AND -121.0 THEN raw_lat ELSE NULL END AS lat,
                    CASE WHEN raw_lat BETWEEN 36.0 AND 39.0 AND raw_lon BETWEEN -124.0 AND -121.0 THEN raw_lon ELSE NULL END AS lon,
                    (raw_lat BETWEEN 36.0 AND 39.0 AND raw_lon BETWEEN -124.0 AND -121.0) AS has_valid_coords,
                    to_h3_r8(
                        CASE WHEN raw_lat BETWEEN 36.0 AND 39.0 AND raw_lon BETWEEN -124.0 AND -121.0 THEN raw_lat ELSE NULL END,
                        CASE WHEN raw_lat BETWEEN 36.0 AND 39.0 AND raw_lon BETWEEN -124.0 AND -121.0 THEN raw_lon ELSE NULL END
                    ) AS h3_r8,
                    CASE
                        WHEN fatalities > 0 THEN 'fatal'
                        WHEN LOWER(COALESCE(raw_severity, '')) LIKE '%severe%' THEN 'serious'
                        WHEN injuries > 0 THEN 'injury'
                        ELSE 'pdo_or_other'
                    END AS severity,
                    injuries, fatalities, primary_rd, secondary_rd, weather, lighting,
                    'MEASURED' AS truth_tag
                FROM parsed
            ) TO '{out_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
    elif city == "new_york":
        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'NYC_' || TRIM({col(['collision_id'])}) AS event_id,
                        'us_nyc_opendata' AS source,
                        '{country}' AS country,
                        TRY_CAST(SUBSTR({col(['crash_date'])}, 1, 4) AS INTEGER) AS year,
                        TRY_CAST(SUBSTR({col(['crash_date'])}, 6, 2) AS INTEGER) AS month,
                        TRY_CAST(SPLIT_PART({col(['crash_time'])}, ':', 1) AS INTEGER) AS hour,
                        TRY_CAST({col(['latitude'])} AS DOUBLE) AS raw_lat,
                        TRY_CAST({col(['longitude'])} AS DOUBLE) AS raw_lon,
                        COALESCE(TRY_CAST({col(['number_of_persons_killed'])} AS INTEGER), 0) AS fatalities,
                        COALESCE(TRY_CAST({col(['number_of_persons_injured'])} AS INTEGER), 0) AS injuries,
                        TRIM({col(['borough'])}) AS borough,
                        TRIM({col(['on_street_name'])}) AS on_street_name,
                        TRIM({col(['vehicle_type_code1'])}) AS vehicle_type_code1,
                        TRIM({col(['contributing_factor_vehicle_1'])}) AS contributing_factor_vehicle_1
                    FROM city_raw
                )
                SELECT
                    event_id, source, country, year, month,
                    CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                    CASE WHEN raw_lat BETWEEN 40.3 AND 41.2 AND raw_lon BETWEEN -74.5 AND -73.4 THEN raw_lat ELSE NULL END AS lat,
                    CASE WHEN raw_lat BETWEEN 40.3 AND 41.2 AND raw_lon BETWEEN -74.5 AND -73.4 THEN raw_lon ELSE NULL END AS lon,
                    (raw_lat BETWEEN 40.3 AND 41.2 AND raw_lon BETWEEN -74.5 AND -73.4) AS has_valid_coords,
                    to_h3_r8(
                        CASE WHEN raw_lat BETWEEN 40.3 AND 41.2 AND raw_lon BETWEEN -74.5 AND -73.4 THEN raw_lat ELSE NULL END,
                        CASE WHEN raw_lat BETWEEN 40.3 AND 41.2 AND raw_lon BETWEEN -74.5 AND -73.4 THEN raw_lon ELSE NULL END
                    ) AS h3_r8,
                    CASE
                        WHEN fatalities > 0 THEN 'fatal'
                        WHEN injuries > 0 THEN 'injury'
                        ELSE 'pdo_or_other'
                    END AS severity,
                    injuries, fatalities, borough, on_street_name,
                    vehicle_type_code1, contributing_factor_vehicle_1,
                    'MEASURED' AS truth_tag
                FROM parsed
            ) TO '{out_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
    elif city == "chicago":
        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'CHI_' || TRIM({col(['crash_record_id'])}) AS event_id,
                        'us_chicago_socrata' AS source,
                        '{country}' AS country,
                        TRY_CAST(SUBSTR({col(['crash_date'])}, 1, 4) AS INTEGER) AS year,
                        COALESCE(
                            TRY_CAST({col(['crash_month'])} AS INTEGER),
                            TRY_CAST(SUBSTR({col(['crash_date'])}, 6, 2) AS INTEGER)
                        ) AS month,
                        TRY_CAST({col(['crash_hour'])} AS INTEGER) AS hour,
                        TRY_CAST({col(['latitude'])} AS DOUBLE) AS raw_lat,
                        TRY_CAST({col(['longitude'])} AS DOUBLE) AS raw_lon,
                        COALESCE(TRY_CAST({col(['injuries_fatal'])} AS INTEGER), 0) AS fatalities,
                        COALESCE(TRY_CAST({col(['injuries_total'])} AS INTEGER), 0) AS injuries,
                        COALESCE(TRY_CAST({col(['injuries_incapacitating'])} AS INTEGER), 0) AS serious_injuries,
                        TRIM({col(['street_name'])}) AS street_name,
                        TRIM({col(['weather_condition'])}) AS weather,
                        TRIM({col(['lighting_condition'])}) AS lighting,
                        TRIM({col(['prim_contributory_cause'])}) AS primary_cause,
                        TRY_CAST({col(['posted_speed_limit'])} AS INTEGER) AS speed_limit_mph,
                        TRIM({col(['traffic_control_device'])}) AS traffic_control_device
                    FROM city_raw
                )
                SELECT
                    event_id, source, country, year, month,
                    CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                    CASE WHEN raw_lat BETWEEN 41.5 AND 42.3 AND raw_lon BETWEEN -88.3 AND -87.3 THEN raw_lat ELSE NULL END AS lat,
                    CASE WHEN raw_lat BETWEEN 41.5 AND 42.3 AND raw_lon BETWEEN -88.3 AND -87.3 THEN raw_lon ELSE NULL END AS lon,
                    (raw_lat BETWEEN 41.5 AND 42.3 AND raw_lon BETWEEN -88.3 AND -87.3) AS has_valid_coords,
                    to_h3_r8(
                        CASE WHEN raw_lat BETWEEN 41.5 AND 42.3 AND raw_lon BETWEEN -88.3 AND -87.3 THEN raw_lat ELSE NULL END,
                        CASE WHEN raw_lat BETWEEN 41.5 AND 42.3 AND raw_lon BETWEEN -88.3 AND -87.3 THEN raw_lon ELSE NULL END
                    ) AS h3_r8,
                    CASE
                        WHEN fatalities > 0 THEN 'fatal'
                        WHEN serious_injuries > 0 THEN 'serious'
                        WHEN injuries > 0 THEN 'injury'
                        ELSE 'pdo_or_other'
                    END AS severity,
                    injuries, fatalities, street_name, weather, lighting,
                    primary_cause, speed_limit_mph, traffic_control_device,
                    'MEASURED' AS truth_tag
                FROM parsed
            ) TO '{out_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
    else:
        con.close()
        raise ValueError(f"Unsupported city feed '{city}'")

    row_count, valid_coords = con.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM '{out_pq.as_posix()}'"
    ).fetchone()
    max_year = con.execute(f"SELECT MAX(year) FROM '{out_pq.as_posix()}'").fetchone()[0]
    con.close()

    summary = CrashSummary(
        dataset_id=dataset_id,
        country=country,
        year=int(max_year or 2025),
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="municipal_point_lat_lon",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{dataset_id}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_toronto_ksi_csv(
    csv_path: Path,
    out_dir: Path,
    dataset_id: str = "ca_toronto_ksi",
) -> CrashSummary:
    """Compile Toronto Police Open Data KSI CSV (person-level -> unique collision events)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(csv_path)
    out_pq = out_dir / f"{dataset_id}_crashes.parquet"
    tmp_pq = out_dir / f".{dataset_id}_crashes.parquet.tmp"

    con = duckdb.connect(database=":memory:")
    _register_h3_udf(con)
    try:
        con.execute(
            f"""
            CREATE TABLE tor_raw AS
            SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true, parallel=false);
            """
        )
        cols = _table_columns_lower(con, "tor_raw")

        def col(candidates: list[str], default_sql: str = "NULL") -> str:
            for cand in candidates:
                if cand in cols:
                    return f'"{cols[cand]}"'
            return default_sql

        con.execute(
            f"""
            COPY (
                WITH grouped AS (
                    SELECT
                        TRIM({col(['collision_id', 'accnum'])}) AS cid,
                        MIN(TRIM({col(['accdate', 'date'])})) AS accdate,
                        ANY_VALUE(TRY_CAST({col(['latitude'])} AS DOUBLE)) AS raw_lat,
                        ANY_VALUE(TRY_CAST({col(['longitude'])} AS DOUBLE)) AS raw_lon,
                        SUM(CASE WHEN LOWER(COALESCE(TRIM({col(['injury'])}), '')) = 'fatal' THEN 1 ELSE 0 END) AS fatalities,
                        SUM(CASE WHEN LOWER(COALESCE(TRIM({col(['injury'])}), '')) IN ('fatal', 'major', 'minor', 'minimal') THEN 1 ELSE 0 END) AS injuries,
                        ANY_VALUE(TRIM({col(['acclass'])})) AS acclass,
                        ANY_VALUE(TRIM({col(['stname1', 'street1'])})) AS street_name,
                        ANY_VALUE(TRIM({col(['road_class'])})) AS road_class,
                        ANY_VALUE(TRIM({col(['light'])})) AS lighting,
                        ANY_VALUE(TRIM({col(['rdsfcond'])})) AS road_surface,
                        ANY_VALUE(TRIM({col(['neighbourhood'])})) AS neighbourhood
                    FROM tor_raw
                    WHERE NULLIF(TRIM({col(['collision_id', 'accnum'])}), '') IS NOT NULL
                    GROUP BY cid
                )
                SELECT
                    'TOR_' || cid AS event_id,
                    'ca_toronto_ksi' AS source,
                    'CA' AS country,
                    TRY_CAST(SUBSTR(accdate, 1, 4) AS INTEGER) AS year,
                    TRY_CAST(SUBSTR(accdate, 6, 2) AS INTEGER) AS month,
                    CASE
                        WHEN TRY_CAST(SUBSTR(accdate, 12, 2) AS INTEGER) BETWEEN 0 AND 23
                        THEN TRY_CAST(SUBSTR(accdate, 12, 2) AS INTEGER)
                        ELSE NULL
                    END AS hour,
                    CASE WHEN raw_lat BETWEEN 43.4 AND 44.0 AND raw_lon BETWEEN -79.9 AND -78.9 THEN raw_lat ELSE NULL END AS lat,
                    CASE WHEN raw_lat BETWEEN 43.4 AND 44.0 AND raw_lon BETWEEN -79.9 AND -78.9 THEN raw_lon ELSE NULL END AS lon,
                    (raw_lat BETWEEN 43.4 AND 44.0 AND raw_lon BETWEEN -79.9 AND -78.9) AS has_valid_coords,
                    to_h3_r8(
                        CASE WHEN raw_lat BETWEEN 43.4 AND 44.0 AND raw_lon BETWEEN -79.9 AND -78.9 THEN raw_lat ELSE NULL END,
                        CASE WHEN raw_lat BETWEEN 43.4 AND 44.0 AND raw_lon BETWEEN -79.9 AND -78.9 THEN raw_lon ELSE NULL END
                    ) AS h3_r8,
                    CASE
                        WHEN fatalities > 0 OR LOWER(COALESCE(acclass, '')) LIKE '%fatal%' THEN 'fatal'
                        ELSE 'serious'
                    END AS severity,
                    CAST(injuries AS INTEGER) AS injuries,
                    CAST(fatalities AS INTEGER) AS fatalities,
                    street_name,
                    road_class,
                    lighting,
                    road_surface,
                    neighbourhood,
                    'MEASURED' AS truth_tag
                FROM grouped
            ) TO '{tmp_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        row_count, valid_coords = con.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM read_parquet('{tmp_pq.as_posix()}')"
        ).fetchone()
        max_year = con.execute(f"SELECT MAX(year) FROM read_parquet('{tmp_pq.as_posix()}')").fetchone()[0]
    finally:
        con.close()

    tmp_pq.replace(out_pq)
    summary = CrashSummary(
        dataset_id=dataset_id,
        country="CA",
        year=int(max_year or 2024),
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="municipal_point_lat_lon_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{dataset_id}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_france_baac_csv(
    csv_path: Path,
    out_dir: Path,
    year: int,
    dataset_id: str | None = None,
) -> CrashSummary:
    """Compile France ONISR BAAC caract-YYYY.csv (semicolon-delimited, comma-decimal coords)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    did = dataset_id or f"fr_baac_{year}"
    source_sha = sha256_file(csv_path)
    out_pq = out_dir / f"{did}_crashes.parquet"
    tmp_pq = out_dir / f".{did}_crashes.parquet.tmp"

    con = duckdb.connect(database=":memory:")
    _register_h3_udf(con)
    try:
        con.execute(
            f"""
            CREATE TABLE baac_raw AS
            SELECT * FROM read_csv('{csv_path.as_posix()}', delim=';', quote='"', header=true, all_varchar=true, ignore_errors=false, null_padding=true, parallel=false);
            """
        )
        cols = _table_columns_lower(con, "baac_raw")

        def col(candidates: list[str], default_sql: str = "NULL") -> str:
            for cand in candidates:
                if cand in cols:
                    return f'"{cols[cand]}"'
            return default_sql

        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'FR_BAAC_' || TRIM({col(['num_acc', 'accident_id'])}) AS event_id,
                        'fr_onisr_baac' AS source,
                        'FR' AS country,
                        COALESCE(TRY_CAST({col(['an'])} AS INTEGER), {year}) AS year,
                        TRY_CAST({col(['mois'])} AS INTEGER) AS month,
                        TRY_CAST({col(['jour'])} AS INTEGER) AS day,
                        TRY_CAST(SPLIT_PART(TRIM({col(['hrmn'])}), ':', 1) AS INTEGER) AS hour,
                        TRY_CAST(REPLACE(TRIM({col(['lat'])}), ',', '.') AS DOUBLE) AS raw_lat,
                        TRY_CAST(REPLACE(TRIM({col(['long'])}), ',', '.') AS DOUBLE) AS raw_lon,
                        TRIM({col(['dep'])}) AS dep,
                        TRIM({col(['com'])}) AS com,
                        TRIM({col(['adr'])}) AS street_name,
                        TRY_CAST({col(['lum'])} AS INTEGER) AS light_cond,
                        TRY_CAST({col(['atm'])} AS INTEGER) AS weather_cond,
                        TRY_CAST({col(['agg'])} AS INTEGER) AS urban_rural,
                        TRY_CAST({col(['col'])} AS INTEGER) AS collision_type
                    FROM baac_raw
                ),
                cleaned AS (
                    SELECT *,
                        CASE
                            WHEN raw_lat BETWEEN -60.0 AND 60.0 AND raw_lon BETWEEN -180.0 AND 180.0
                                 AND NOT (raw_lat = 0.0 AND raw_lon = 0.0)
                            THEN raw_lat ELSE NULL
                        END AS lat,
                        CASE
                            WHEN raw_lat BETWEEN -60.0 AND 60.0 AND raw_lon BETWEEN -180.0 AND 180.0
                                 AND NOT (raw_lat = 0.0 AND raw_lon = 0.0)
                            THEN raw_lon ELSE NULL
                        END AS lon
                    FROM parsed
                )
                SELECT
                    event_id, source, country, year, month, day,
                    CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                    lat, lon,
                    (lat IS NOT NULL AND lon IS NOT NULL) AS has_valid_coords,
                    to_h3_r8(lat, lon) AS h3_r8,
                    'injury_or_fatal' AS severity,
                    dep, com, street_name, light_cond, weather_cond, urban_rural, collision_type,
                    'MEASURED' AS truth_tag
                FROM cleaned
            ) TO '{tmp_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        row_count, valid_coords = con.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM read_parquet('{tmp_pq.as_posix()}')"
        ).fetchone()
    finally:
        con.close()

    tmp_pq.replace(out_pq)
    summary = CrashSummary(
        dataset_id=did,
        country="FR",
        year=year,
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="national_point_lat_lon_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{did}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_barcelona_csv(
    csv_path: Path,
    out_dir: Path,
    year: int,
    dataset_id: str | None = None,
) -> CrashSummary:
    """Compile Barcelona Guàrdia Urbana traffic accident CSV into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    did = dataset_id or f"es_barcelona_{year}"
    source_sha = sha256_file(csv_path)
    out_pq = out_dir / f"{did}_crashes.parquet"
    tmp_pq = out_dir / f".{did}_crashes.parquet.tmp"

    con = duckdb.connect(database=":memory:")
    _register_h3_udf(con)
    try:
        con.execute(
            f"""
            CREATE TABLE bcn_raw AS
            SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true, parallel=false);
            """
        )
        cols = _table_columns_lower(con, "bcn_raw")

        def col(candidates: list[str], default_sql: str = "NULL") -> str:
            for cand in candidates:
                if cand in cols:
                    return f'"{cols[cand]}"'
            return default_sql

        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'BCN_' || TRIM({col(['numero_expedient'])}) AS event_id,
                        'es_barcelona_gu' AS source,
                        'ES' AS country,
                        COALESCE(TRY_CAST({col(['nk_any'])} AS INTEGER), {year}) AS year,
                        TRY_CAST({col(['mes_any'])} AS INTEGER) AS month,
                        TRY_CAST({col(['dia_mes'])} AS INTEGER) AS day,
                        TRY_CAST({col(['hora_dia'])} AS INTEGER) AS hour,
                        TRY_CAST(REPLACE(TRIM({col(['latitud_wgs84', 'latitud'])}), ',', '.') AS DOUBLE) AS raw_lat,
                        TRY_CAST(REPLACE(TRIM({col(['longitud_wgs84', 'longitud'])}), ',', '.') AS DOUBLE) AS raw_lon,
                        COALESCE(TRY_CAST({col(['numero_morts'])} AS INTEGER), 0) AS fatalities,
                        COALESCE(TRY_CAST({col(['numero_lesionats_greus'])} AS INTEGER), 0) AS serious_injuries,
                        COALESCE(TRY_CAST({col(['numero_lesionats_lleus'])} AS INTEGER), 0) AS slight_injuries,
                        COALESCE(TRY_CAST({col(['numero_victimes'])} AS INTEGER), 0) AS victims,
                        COALESCE(TRY_CAST({col(['numero_vehicles_implicats'])} AS INTEGER), 0) AS vehicles_involved,
                        TRIM({col(['nom_carrer'])}) AS street_name,
                        TRIM({col(['nom_districte'])}) AS district
                    FROM bcn_raw
                )
                SELECT
                    event_id, source, country, year, month, day,
                    CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                    CASE WHEN raw_lat BETWEEN 41.2 AND 41.6 AND raw_lon BETWEEN 1.9 AND 2.4 THEN raw_lat ELSE NULL END AS lat,
                    CASE WHEN raw_lat BETWEEN 41.2 AND 41.6 AND raw_lon BETWEEN 1.9 AND 2.4 THEN raw_lon ELSE NULL END AS lon,
                    (raw_lat BETWEEN 41.2 AND 41.6 AND raw_lon BETWEEN 1.9 AND 2.4) AS has_valid_coords,
                    to_h3_r8(
                        CASE WHEN raw_lat BETWEEN 41.2 AND 41.6 AND raw_lon BETWEEN 1.9 AND 2.4 THEN raw_lat ELSE NULL END,
                        CASE WHEN raw_lat BETWEEN 41.2 AND 41.6 AND raw_lon BETWEEN 1.9 AND 2.4 THEN raw_lon ELSE NULL END
                    ) AS h3_r8,
                    CASE
                        WHEN fatalities > 0 THEN 'fatal'
                        WHEN serious_injuries > 0 THEN 'serious'
                        WHEN (serious_injuries + slight_injuries) > 0 OR victims > 0 THEN 'injury'
                        ELSE 'pdo_or_other'
                    END AS severity,
                    GREATEST(serious_injuries + slight_injuries, victims - fatalities, 0) AS injuries,
                    fatalities,
                    vehicles_involved,
                    street_name,
                    district,
                    'MEASURED' AS truth_tag
                FROM parsed
            ) TO '{tmp_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        row_count, valid_coords = con.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM read_parquet('{tmp_pq.as_posix()}')"
        ).fetchone()
    finally:
        con.close()

    tmp_pq.replace(out_pq)
    summary = CrashSummary(
        dataset_id=did,
        country="ES",
        year=year,
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="municipal_point_lat_lon_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{did}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_germany_unfallatlas_zip(
    zip_path: Path,
    out_dir: Path,
    year: int,
    dataset_id: str | None = None,
) -> CrashSummary:
    """Compile Germany Destatis/NRW Unfallatlas CSV ZIP into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    did = dataset_id or f"de_unfallatlas_{year}"
    source_sha = sha256_file(zip_path)
    out_pq = out_dir / f"{did}_crashes.parquet"
    tmp_pq = out_dir / f".{did}_crashes.parquet.tmp"

    with tempfile.TemporaryDirectory(prefix="de_unfallatlas_") as tmp_str:
        tmp_dir = Path(tmp_str)
        with zipfile.ZipFile(zip_path, "r") as zf:
            csv_members = [n for n in zf.namelist() if n.lower().endswith(".csv") and not n.endswith("/")]
            if not csv_members:
                raise FileNotFoundError(f"No CSV found inside {zip_path}")
            csv_path = _extract_to_utf8(zf, csv_members[0], tmp_dir)

        con = duckdb.connect(database=":memory:")
        _register_h3_udf(con)
        try:
            con.execute(
                f"""
                CREATE TABLE de_raw AS
                SELECT * FROM read_csv('{csv_path.as_posix()}', delim=';', header=true, all_varchar=true, ignore_errors=false, null_padding=true, parallel=false);
                """
            )
            cols = _table_columns_lower(con, "de_raw")

            def col(candidates: list[str], default_sql: str = "NULL") -> str:
                for cand in candidates:
                    if cand in cols:
                        return f'"{cols[cand]}"'
                return default_sql

            con.execute(
                f"""
                COPY (
                    WITH parsed AS (
                        SELECT
                            'DE_UA_' || {year} || '_' || COALESCE(NULLIF(TRIM({col(['uidentstlae'])}), ''), TRIM({col(['oid_', 'objectid'])})) AS event_id,
                            'de_unfallatlas' AS source,
                            'DE' AS country,
                            COALESCE(TRY_CAST({col(['ujahr'])} AS INTEGER), {year}) AS year,
                            TRY_CAST({col(['umonat'])} AS INTEGER) AS month,
                            TRY_CAST({col(['ustunde'])} AS INTEGER) AS hour,
                            TRY_CAST({col(['uland'])} AS INTEGER) AS state_code,
                            TRY_CAST({col(['ukategorie'])} AS INTEGER) AS ukategorie,
                            TRY_CAST({col(['ulichtverh'])} AS INTEGER) AS light_cond,
                            TRY_CAST({col(['iststrassenzustand', 'strzustand'])} AS INTEGER) AS road_surface,
                            TRY_CAST({col(['istrad'])} AS INTEGER) AS has_bicycle,
                            TRY_CAST({col(['istpkw'])} AS INTEGER) AS has_car,
                            TRY_CAST({col(['istfuss'])} AS INTEGER) AS has_pedestrian,
                            TRY_CAST({col(['istkrad'])} AS INTEGER) AS has_motorcycle,
                            TRY_CAST({col(['istgkfz'])} AS INTEGER) AS has_hgv,
                            TRY_CAST(REPLACE(TRIM({col(['ygcswgs84'])}), ',', '.') AS DOUBLE) AS raw_lat,
                            TRY_CAST(REPLACE(TRIM({col(['xgcswgs84'])}), ',', '.') AS DOUBLE) AS raw_lon
                        FROM de_raw
                    )
                    SELECT
                        event_id, source, country, year, month,
                        CASE WHEN hour BETWEEN 0 AND 23 THEN hour ELSE NULL END AS hour,
                        state_code,
                        CASE WHEN raw_lat BETWEEN 47.0 AND 55.5 AND raw_lon BETWEEN 5.5 AND 15.5 THEN raw_lat ELSE NULL END AS lat,
                        CASE WHEN raw_lat BETWEEN 47.0 AND 55.5 AND raw_lon BETWEEN 5.5 AND 15.5 THEN raw_lon ELSE NULL END AS lon,
                        (raw_lat BETWEEN 47.0 AND 55.5 AND raw_lon BETWEEN 5.5 AND 15.5) AS has_valid_coords,
                        to_h3_r8(
                            CASE WHEN raw_lat BETWEEN 47.0 AND 55.5 AND raw_lon BETWEEN 5.5 AND 15.5 THEN raw_lat ELSE NULL END,
                            CASE WHEN raw_lat BETWEEN 47.0 AND 55.5 AND raw_lon BETWEEN 5.5 AND 15.5 THEN raw_lon ELSE NULL END
                        ) AS h3_r8,
                        CASE ukategorie
                            WHEN 1 THEN 'fatal'
                            WHEN 2 THEN 'serious'
                            WHEN 3 THEN 'slight'
                            ELSE 'unknown'
                        END AS severity,
                        CASE WHEN ukategorie = 1 THEN 1 ELSE 0 END AS fatalities,
                        CASE WHEN ukategorie IN (2, 3) THEN 1 ELSE 0 END AS injuries,
                        light_cond, road_surface,
                        has_bicycle, has_car, has_pedestrian, has_motorcycle, has_hgv,
                        'MEASURED' AS truth_tag
                    FROM parsed
                ) TO '{tmp_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
                """
            )
            row_count, valid_coords = con.execute(
                f"SELECT COUNT(*), SUM(CASE WHEN has_valid_coords THEN 1 ELSE 0 END) FROM read_parquet('{tmp_pq.as_posix()}')"
            ).fetchone()
        finally:
            con.close()

    tmp_pq.replace(out_pq)
    summary = CrashSummary(
        dataset_id=did,
        country="DE",
        year=year,
        row_count=int(row_count),
        valid_coord_count=int(valid_coords or 0),
        vehicle_row_count=0,
        geocoding_level="national_point_lat_lon_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{did}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


# Exact EPSG:2263 (NAD83 / New York Long Island ftUS) LCC 2SP inverse constants
_NYLI_A = 6378137.0
_NYLI_F = 1.0 / 298.257222101
_NYLI_E = math.sqrt(2.0 * _NYLI_F - _NYLI_F * _NYLI_F)
_NYLI_LAT1 = math.radians(40.0 + 40.0 / 60.0)
_NYLI_LAT2 = math.radians(41.0 + 2.0 / 60.0)
_NYLI_LAT0 = math.radians(40.0 + 10.0 / 60.0)
_NYLI_LON0 = math.radians(-74.0)
_NYLI_FE = 300000.0
_NYLI_FT_US = 1200.0 / 3937.0


def _lcc_m(phi: float) -> float:
    return math.cos(phi) / math.sqrt(1.0 - (_NYLI_E * math.sin(phi)) ** 2)


def _lcc_t(phi: float) -> float:
    s = _NYLI_E * math.sin(phi)
    return math.tan(math.pi / 4.0 - phi / 2.0) / (((1.0 - s) / (1.0 + s)) ** (_NYLI_E / 2.0))


_NYLI_M1 = _lcc_m(_NYLI_LAT1)
_NYLI_M2 = _lcc_m(_NYLI_LAT2)
_NYLI_T1 = _lcc_t(_NYLI_LAT1)
_NYLI_T2 = _lcc_t(_NYLI_LAT2)
_NYLI_T0 = _lcc_t(_NYLI_LAT0)
_NYLI_N = (math.log(_NYLI_M1) - math.log(_NYLI_M2)) / (math.log(_NYLI_T1) - math.log(_NYLI_T2))
_NYLI_FF = _NYLI_M1 / (_NYLI_N * (_NYLI_T1**_NYLI_N))
_NYLI_RHO0 = _NYLI_A * _NYLI_FF * (_NYLI_T0**_NYLI_N)
_WKT_PT_RE = re.compile(r"POINT\s*\(\s*([-0-9.]+)\s+([-0-9.]+)\s*\)", re.IGNORECASE)


def epsg2263_to_wgs84(x_ft: float, y_ft: float) -> tuple[float, float]:
    """Convert EPSG:2263 (NAD83 / New York Long Island ftUS) coordinates to WGS84 (lat, lon)."""
    east_m = x_ft * _NYLI_FT_US
    north_m = y_ft * _NYLI_FT_US
    dx = east_m - _NYLI_FE
    dy = _NYLI_RHO0 - north_m
    rho = math.copysign(math.hypot(dx, dy), _NYLI_N)
    t = (rho / (_NYLI_A * _NYLI_FF)) ** (1.0 / _NYLI_N)
    theta = math.atan2(dx, dy)
    lon = _NYLI_LON0 + theta / _NYLI_N
    phi = math.pi / 2.0 - 2.0 * math.atan(t)
    for _ in range(7):
        s = _NYLI_E * math.sin(phi)
        phi = math.pi / 2.0 - 2.0 * math.atan(t * (((1.0 - s) / (1.0 + s)) ** (_NYLI_E / 2.0)))
    return math.degrees(phi), math.degrees(lon)


def compile_stats19_casualties_csv(
    csv_path: Path, out_dir: Path, year: int = 2024
) -> int:
    """Compile UK DfT STATS19 casualty CSV into ZSTD Parquet with VRU grouping."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cols = {c.lower(): c for c in _read_csv_header(csv_path)}

    def col(candidates: list[str], default_sql: str = "NULL") -> str:
        for cand in candidates:
            if cand in cols:
                return f'"{cols[cand]}"'
        return default_sql

    out_pq = out_dir / f"uk_stats19_{year}_casualties.parquet"
    tmp_pq = out_dir / f".uk_stats19_{year}_casualties.tmp.parquet"
    con = duckdb.connect(database=":memory:")
    try:
        idx_col = col(["collision_index", "accident_index"])
        ct_col = col(["casualty_type"])
        sev_col = col(["casualty_severity"])
        con.execute(
            f"""
            CREATE TABLE s19_cas_raw AS
            SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true);
            """
        )
        con.execute(
            f"""
            COPY (
                WITH parsed AS (
                    SELECT
                        'UK_' || TRIM({idx_col}) AS event_id,
                        {year} AS year,
                        TRY_CAST({col(['vehicle_reference'])} AS INTEGER) AS veh_no,
                        TRY_CAST({col(['casualty_reference'])} AS INTEGER) AS casualty_ref,
                        TRY_CAST({col(['casualty_class'])} AS INTEGER) AS casualty_class,
                        TRY_CAST({ct_col} AS INTEGER) AS casualty_type,
                        TRY_CAST({sev_col} AS INTEGER) AS raw_sev,
                        TRY_CAST({col(['sex_of_casualty'])} AS INTEGER) AS sex_of_casualty,
                        TRY_CAST({col(['age_of_casualty'])} AS INTEGER) AS age_of_casualty
                    FROM s19_cas_raw
                )
                SELECT
                    event_id,
                    year,
                    veh_no,
                    casualty_ref,
                    casualty_class,
                    casualty_type,
                    CASE
                        WHEN casualty_type = 0 THEN 'Pedestrian'
                        WHEN casualty_type = 1 THEN 'Cyclist'
                        WHEN casualty_type IN (2, 3, 4, 5, 23, 97) THEN 'Motorcyclist'
                        WHEN casualty_type IN (8, 9) THEN 'Car / Taxi Occupant'
                        WHEN casualty_type IN (10, 11) THEN 'Bus / Coach Occupant'
                        WHEN casualty_type IN (19, 20, 21) THEN 'Goods Vehicle Occupant'
                        WHEN casualty_type = 22 THEN 'Mobility / E-Scooter'
                        ELSE 'Other / Unknown'
                    END AS vru_group,
                    (casualty_type IN (0, 1, 2, 3, 4, 5, 22, 23, 97)) AS is_vru,
                    CASE raw_sev
                        WHEN 1 THEN 'fatal'
                        WHEN 2 THEN 'serious'
                        WHEN 3 THEN 'slight'
                        ELSE 'unknown'
                    END AS casualty_severity,
                    sex_of_casualty,
                    age_of_casualty,
                    'MEASURED' AS truth_tag
                FROM parsed
            ) TO '{tmp_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        cas_count = int(con.execute(f"SELECT COUNT(*) FROM read_parquet('{tmp_pq.as_posix()}')").fetchone()[0])
    finally:
        con.close()
    tmp_pq.replace(out_pq)
    return cas_count


def compile_nyc_dot_traffic_counts_csv(
    csv_path: Path, out_dir: Path, dataset_id: str = "us_nyc_dot_traffic_exposure"
) -> CrashSummary:
    """Aggregate NYC DOT 15-min Automated Traffic Volume Counts (7ym2-wayt) to measured daily segment volume."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(csv_path)

    con = duckdb.connect(database=":memory:")
    try:
        con.execute(
            f"""
            CREATE TABLE nyc_vol_raw AS
            SELECT * FROM read_csv('{csv_path.as_posix()}', header=true, all_varchar=true, ignore_errors=false, null_padding=true, parallel=false);
            """
        )
        agg_rows = con.execute(
            """
            WITH clean AS (
                SELECT
                    TRIM("segmentid") AS segment_id,
                    TRIM("boro") AS borough,
                    TRIM("street") AS street,
                    TRIM("fromst") AS from_street,
                    TRIM("tost") AS to_street,
                    TRIM("direction") AS direction,
                    TRIM("wktgeom") AS wktgeom,
                    TRY_CAST("yr" AS INTEGER) AS yr,
                    TRY_CAST("m" AS INTEGER) AS mo,
                    TRY_CAST("d" AS INTEGER) AS dy,
                    TRY_CAST("hh" AS INTEGER) AS hh,
                    TRY_CAST("vol" AS DOUBLE) AS vol
                FROM nyc_vol_raw
                WHERE TRY_CAST("vol" AS DOUBLE) IS NOT NULL AND TRY_CAST("vol" AS DOUBLE) >= 0
                  AND TRY_CAST("yr" AS INTEGER) IS NOT NULL
            ),
            daily AS (
                SELECT
                    segment_id, borough, street, from_street, to_street, direction, wktgeom,
                    yr, mo, dy,
                    COUNT(*) AS intervals_counted,
                    SUM(vol) AS raw_daily_vol,
                    MAX(vol) * 4.0 AS est_peak_hour_vol
                FROM clean
                GROUP BY segment_id, borough, street, from_street, to_street, direction, wktgeom, yr, mo, dy
                HAVING COUNT(*) >= 88
            )
            SELECT
                segment_id, borough, street, from_street, to_street, direction, wktgeom, yr,
                COUNT(*) AS complete_days_counted,
                ROUND(AVG(raw_daily_vol * (96.0 / intervals_counted)), 1) AS daily_vol_measured,
                ROUND(AVG(est_peak_hour_vol), 1) AS avg_peak_hour_vol
            FROM daily
            GROUP BY segment_id, borough, street, from_street, to_street, direction, wktgeom, yr
            """
        ).fetchall()
    finally:
        con.close()

    records: dict[str, list[Any]] = {
        "event_id": [],
        "segment_id": [],
        "year": [],
        "borough": [],
        "street": [],
        "from_street": [],
        "to_street": [],
        "direction": [],
        "lat": [],
        "lon": [],
        "has_valid_coords": [],
        "h3_r8": [],
        "complete_days_counted": [],
        "daily_vol_measured": [],
        "avg_peak_hour_vol": [],
        "truth_tag": [],
    }
    max_yr = 2024
    valid_coords = 0
    for row in agg_rows:
        seg, boro, st, fst, tst, direc, wkt, yr, days_cnt, dvol, pk = row
        lat_v: float | None = None
        lon_v: float | None = None
        h3_v: str | None = None
        m = _WKT_PT_RE.search(wkt or "")
        if m:
            la, lo = epsg2263_to_wgs84(float(m.group(1)), float(m.group(2)))
            if 40.3 <= la <= 41.2 and -74.5 <= lo <= -73.4:
                lat_v, lon_v = round(la, 6), round(lo, 6)
                h3_v = h3.latlng_to_cell(lat_v, lon_v, 8)
                valid_coords += 1
        yr_i = int(yr)
        if yr_i > max_yr:
            max_yr = yr_i
        records["event_id"].append(f"NYC_VOL_{seg}_{direc}_{yr_i}")
        records["segment_id"].append(str(seg))
        records["year"].append(yr_i)
        records["borough"].append(str(boro or ""))
        records["street"].append(str(st or ""))
        records["from_street"].append(str(fst or ""))
        records["to_street"].append(str(tst or ""))
        records["direction"].append(str(direc or ""))
        records["lat"].append(lat_v)
        records["lon"].append(lon_v)
        records["has_valid_coords"].append(lat_v is not None)
        records["h3_r8"].append(h3_v)
        records["complete_days_counted"].append(int(days_cnt))
        records["daily_vol_measured"].append(float(dvol))
        records["avg_peak_hour_vol"].append(float(pk))
        records["truth_tag"].append("MEASURED")

    out_pq = out_dir / f"{dataset_id}.parquet"
    tmp_pq = out_dir / f".{dataset_id}.tmp.parquet"
    tbl = pa.table(
        {
            "event_id": pa.array(records["event_id"], type=pa.string()),
            "segment_id": pa.array(records["segment_id"], type=pa.string()),
            "year": pa.array(records["year"], type=pa.int32()),
            "borough": pa.array(records["borough"], type=pa.string()),
            "street": pa.array(records["street"], type=pa.string()),
            "from_street": pa.array(records["from_street"], type=pa.string()),
            "to_street": pa.array(records["to_street"], type=pa.string()),
            "direction": pa.array(records["direction"], type=pa.string()),
            "lat": pa.array(records["lat"], type=pa.float64()),
            "lon": pa.array(records["lon"], type=pa.float64()),
            "has_valid_coords": pa.array(records["has_valid_coords"], type=pa.bool_()),
            "h3_r8": pa.array(records["h3_r8"], type=pa.string()),
            "complete_days_counted": pa.array(records["complete_days_counted"], type=pa.int32()),
            "daily_vol_measured": pa.array(records["daily_vol_measured"], type=pa.float64()),
            "avg_peak_hour_vol": pa.array(records["avg_peak_hour_vol"], type=pa.float64()),
            "truth_tag": pa.array(records["truth_tag"], type=pa.string()),
        }
    )
    pq.write_table(tbl, tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    summary = CrashSummary(
        dataset_id=dataset_id,
        country="US",
        year=max_yr,
        row_count=len(agg_rows),
        valid_coord_count=valid_coords,
        vehicle_row_count=0,
        geocoding_level="count_segment_epsg2263_to_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{dataset_id}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary


def compile_brazil_prf_zip(zip_path: Path, out_dir: Path, year: int = 2024) -> CrashSummary:
    """Compile Brazil PRF federal highway open crash ZIP (`datatran<year>.zip`) into ZSTD Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_sha = sha256_file(zip_path)
    dataset_id = f"br_prf_{year}"

    def _to_float_br(raw: str | None) -> float | None:
        if not raw:
            return None
        s = raw.strip().replace(",", ".")
        if not s or s.upper() in ("NA", "NULL", "NONE"):
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except ValueError:
            return None

    def _to_int(raw: str | None) -> int:
        if not raw:
            return 0
        try:
            return int(round(float(raw.strip().replace(",", "."))))
        except ValueError:
            return 0

    rows: list[dict[str, Any]] = []
    valid_coords = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        csv_members = [m for m in zf.namelist() if m.lower().endswith(".csv") and not m.endswith("/")]
        if not csv_members:
            raise FileNotFoundError(f"No CSV found inside {zip_path}")
        raw_bytes = zf.read(csv_members[0])
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_bytes.decode("latin-1", errors="replace")

    reader = csv.DictReader(text.splitlines(), delimiter=";")
    for idx, r in enumerate(reader):
        ev_raw = (r.get("id") or str(idx)).strip()
        dt = (r.get("data_inversa") or "").strip()
        yr_v = year
        mo_v: int | None = None
        dy_v: int | None = None
        if len(dt) >= 10 and dt[4] == "-" and dt[7] == "-":
            try:
                yr_v = int(dt[:4])
                mo_v = int(dt[5:7])
                dy_v = int(dt[8:10])
            except ValueError:
                pass
        hr_s = (r.get("horario") or "").strip()
        hr_v: int | None = None
        if len(hr_s) >= 2 and hr_s[:2].isdigit():
            hv = int(hr_s[:2])
            if 0 <= hv <= 23:
                hr_v = hv

        la = _to_float_br(r.get("latitude"))
        lo = _to_float_br(r.get("longitude"))
        has_c = False
        h3_v: str | None = None
        if la is not None and lo is not None and -34.5 <= la <= 6.0 and -74.5 <= lo <= -34.0:
            has_c = True
            la = round(la, 6)
            lo = round(lo, 6)
            h3_v = h3.latlng_to_cell(la, lo, 8)
            valid_coords += 1
        else:
            la, lo = None, None

        mortos = _to_int(r.get("mortos"))
        feridos_graves = _to_int(r.get("feridos_graves"))
        feridos_leves = _to_int(r.get("feridos_leves"))
        feridos = _to_int(r.get("feridos")) or (feridos_graves + feridos_leves)
        veiculos = _to_int(r.get("veiculos"))

        if mortos > 0:
            sev = "fatal"
        elif feridos_graves > 0:
            sev = "serious"
        elif feridos > 0:
            sev = "slight"
        else:
            sev = "property_damage_only"

        rows.append(
            {
                "event_id": f"BR_PRF_{year}_{ev_raw}",
                "source": "br_prf_datatran",
                "country": "BR",
                "year": yr_v,
                "month": mo_v,
                "day": dy_v,
                "hour": hr_v,
                "lat": la,
                "lon": lo,
                "has_valid_coords": has_c,
                "h3_r8": h3_v,
                "severity": sev,
                "fatalities": mortos,
                "injuries": feridos,
                "serious_injuries": feridos_graves,
                "vehicle_count": veiculos,
                "state_uf": (r.get("uf") or "").strip(),
                "highway_br": (r.get("br") or "").strip(),
                "municipality": (r.get("municipio") or "").strip(),
                "crash_cause": (r.get("causa_acidente") or "").strip(),
                "crash_type": (r.get("tipo_acidente") or "").strip(),
                "light_phase": (r.get("fase_dia") or "").strip(),
                "truth_tag": "MEASURED",
            }
        )

    out_pq = out_dir / f"{dataset_id}_crashes.parquet"
    tmp_pq = out_dir / f".{dataset_id}_crashes.tmp.parquet"
    tbl = pa.Table.from_pylist(rows)
    pq.write_table(tbl, tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(out_pq)

    summary = CrashSummary(
        dataset_id=dataset_id,
        country="BR",
        year=year,
        row_count=len(rows),
        valid_coord_count=valid_coords,
        vehicle_row_count=0,
        geocoding_level="federal_highway_point_wgs84",
        truth_tag="MEASURED",
        source_sha256=source_sha,
        built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    (out_dir / f"{dataset_id}_manifest.json").write_text(
        json.dumps(summary.model_dump(), indent=2) + "\n", encoding="utf-8"
    )
    return summary
