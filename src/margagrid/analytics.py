"""Cross-continental empirical benchmarks & exposure-normalized analytics (read-only DuckDB)."""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from margagrid.policy import SiloPolicy, get_project_main_dir, load_policy

REGION_GEOGRAPHY = {
    "san_francisco": "North America",
    "new_york": "North America",
    "chicago": "North America",
    "toronto": "North America",
    "vancouver": "North America",
    "greater_london": "Western Europe",
    "barcelona": "Western Europe",
    "paris": "Western Europe",
    "berlin": "Western Europe",
    "india_mumbai": "India",
    "india_bengaluru": "India",
    "india_delhi_ncr": "India",
    "india_nh_backbone": "India",
    "india_chennai": "India",
    "india_hyderabad": "India",
    "india_pune": "India",
    "india_kolkata": "India",
    "india_ahmedabad": "India",
    "singapore": "SE Asia",
    "jakarta": "SE Asia",
    "bangkok": "SE Asia",
    "sao_paulo": "South America",
    "bogota": "South America",
    "johannesburg": "Africa",
    "nairobi": "Africa",
}

COUNTRY_REGION_MAP: dict[str, str] = {
    "USA": "North America",
    "CAN": "North America",
    "GBR": "Western Europe",
    "FRA": "Western Europe",
    "DEU": "Western Europe",
    "ESP": "Western Europe",
    "IND": "India",
    "SGP": "SE Asia",
    "IDN": "SE Asia",
    "THA": "SE Asia",
    "VNM": "SE Asia",
    "MYS": "SE Asia",
    "PHL": "SE Asia",
    "BRA": "South America",
    "COL": "South America",
    "CHL": "South America",
    "PER": "South America",
    "ARG": "South America",
    "ZAF": "Africa",
    "KEN": "Africa",
    "NGA": "Africa",
    "EGY": "Africa",
    "MAR": "Africa",
}

# Verified against NHTSA official vPIC GetAllMakes API + legacy FARS 2019 MAKE code table
NHTSA_VPIC_MAKE_NAMES: dict[str, str] = {
    "441": "TESLA",
    "448": "TOYOTA",
    "449": "MERCEDES-BENZ",
    "450": "FREIGHTLINER",
    "452": "BMW",
    "460": "FORD",
    "467": "CHEVROLET",
    "468": "BUICK",
    "469": "CADILLAC",
    "472": "GMC",
    "473": "MAZDA",
    "474": "HONDA",
    "476": "DODGE",
    "477": "CHRYSLER",
    "478": "NISSAN",
    "481": "MITSUBISHI",
    "482": "VOLKSWAGEN",
    "483": "JEEP",
    "485": "VOLVO",
    "493": "ALFA ROMEO",
    "496": "RAM",
    "498": "HYUNDAI",
    "499": "KIA",
    "509": "SUZUKI",
    "515": "LEXUS",
    "523": "SUBARU",
    "532": "KENWORTH",
    "536": "PONTIAC",
    "564": "YAMAHA",
    "3888": "HARLEY-DAVIDSON",
}

NHTSA_LEGACY_MAKE_NAMES: dict[str, str] = {
    "2": "JEEP",
    "7": "DODGE",
    "12": "FORD",
    "18": "BUICK",
    "19": "CADILLAC",
    "20": "CHEVROLET",
    "23": "GMC",
    "30": "VOLKSWAGEN",
    "34": "BMW",
    "35": "NISSAN",
    "37": "HONDA",
    "41": "MAZDA",
    "42": "MERCEDES-BENZ",
    "48": "SUBARU",
    "49": "TOYOTA",
    "51": "VOLVO",
    "52": "MITSUBISHI",
    "53": "SUZUKI",
    "55": "HYUNDAI",
    "59": "LEXUS",
    "63": "KIA",
    "72": "HARLEY-DAVIDSON",
    "76": "YAMAHA",
    "82": "FREIGHTLINER",
}


def decode_nhtsa_make(raw: str | None) -> str:
    """Decode numeric NHTSA vPIC or legacy FARS make code into canonical make name."""
    if raw is None:
        return "UNKNOWN"
    s = str(raw).strip().upper()
    if not s or s in {"99999", "99998", "99", "98", "UNKNOWN", "UNSPECIFIED", "NOT REPORTED"}:
        return "UNKNOWN"
    if s in NHTSA_VPIC_MAKE_NAMES:
        return NHTSA_VPIC_MAKE_NAMES[s]
    if s in NHTSA_LEGACY_MAKE_NAMES:
        return NHTSA_LEGACY_MAKE_NAMES[s]
    if s.isdigit():
        return f"OTHER_CODE_{s}"
    return s


def compute_and_save_benchmarks(
    silo_dir: Path | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Compute cross-city epistemic, multi-year FARS/CRSS, and London VKT-normalized benchmarks."""
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir
    if out_path is None:
        out_path = silo_dir / "analytics" / "benchmarks.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Cross-continental OSM epistemic benchmark
    spine_manifests: list[dict[str, Any]] = []
    for mpath in sorted((silo_dir / "spine").glob("*/manifest.json")):
        spine_manifests.append(json.loads(mpath.read_text(encoding="utf-8")))

    geo_buckets: dict[str, list[dict[str, Any]]] = {}
    per_spine_epistemic: list[dict[str, Any]] = []
    for m in spine_manifests:
        rid = m["region_id"]
        geo = REGION_GEOGRAPHY.get(rid, "India" if rid.startswith("india_") else "Other")
        cov = m.get("epistemic_coverage") or {}
        km = max(float(m.get("total_road_km", 0.0)), 0.1)
        ctrl_per_100 = round((float(m.get("control_count", 0)) / km) * 100.0, 1)
        priv_pct = round((float(m.get("private_edge_count", 0)) / max(int(m.get("edge_count", 1)), 1)) * 100.0, 1)
        row = {
            "region_id": rid,
            "geography": geo,
            "road_km": float(m.get("total_road_km", 0.0)),
            "edge_count": int(m.get("edge_count", 0)),
            "control_count": int(m.get("control_count", 0)),
            "controls_per_100km": ctrl_per_100,
            "private_edge_pct": priv_pct,
            "maxspeed_measured_pct": float(cov.get("maxspeed_measured_pct", 0.0)),
            "lanes_measured_pct": float(cov.get("lanes_measured_pct", 0.0)),
            "lit_measured_pct": float(cov.get("lit_measured_pct", 0.0)),
            "surface_measured_pct": float(cov.get("surface_measured_pct", 0.0)),
            "turn_lanes_measured_pct": float(cov.get("turn_lanes_measured_pct", 0.0)),
            "freight_limits_measured_pct": float(cov.get("freight_limits_measured_pct", 0.0)),
        }
        per_spine_epistemic.append(row)
        geo_buckets.setdefault(geo, []).append(row)

    regional_scarcity: list[dict[str, Any]] = []
    for geo, rows in sorted(geo_buckets.items()):
        n = len(rows)
        regional_scarcity.append(
            {
                "geography": geo,
                "spines": n,
                "total_edges": sum(r["edge_count"] for r in rows),
                "total_road_km": round(sum(r["road_km"] for r in rows), 1),
                "avg_maxspeed_measured_pct": round(sum(r["maxspeed_measured_pct"] for r in rows) / n, 1),
                "avg_lanes_measured_pct": round(sum(r["lanes_measured_pct"] for r in rows) / n, 1),
                "avg_lit_measured_pct": round(sum(r["lit_measured_pct"] for r in rows) / n, 1),
                "avg_surface_measured_pct": round(sum(r["surface_measured_pct"] for r in rows) / n, 1),
                "avg_turn_lanes_measured_pct": round(sum(r["turn_lanes_measured_pct"] for r in rows) / n, 1),
                "avg_controls_per_100km": round(sum(r["controls_per_100km"] for r in rows) / n, 1),
            }
        )

    con = duckdb.connect(database=":memory:")
    try:
        # 2. US FARS multi-year trend & CRSS vehicle mix
        crashes_dir = silo_dir / "reality" / "crashes"
        fars_files = sorted(str(p) for p in crashes_dir.glob("us_fars_*_crashes.parquet"))
        fars_veh_files = sorted(str(p) for p in crashes_dir.glob("us_fars_*_vehicles.parquet"))
        crss_veh_files = sorted(str(p) for p in crashes_dir.glob("us_crss_*_vehicles.parquet"))

        us_fars_annual: list[dict[str, Any]] = []
        us_fars_lighting: list[dict[str, Any]] = []
        if fars_files:
            fars_glob = "[" + ", ".join(f"'{p}'" for p in fars_files) + "]"
            for yr, cnt, fat in con.execute(
                f"""
                SELECT year, COUNT(*) AS crashes, COALESCE(SUM(fatalities), 0) AS fatalities
                FROM read_parquet({fars_glob})
                GROUP BY year ORDER BY year
                """
            ).fetchall():
                us_fars_annual.append({"year": int(yr), "crashes": int(cnt), "fatalities": int(fat)})

            for lgt, cnt in con.execute(
                f"""
                SELECT
                    CASE light_cond
                        WHEN 1 THEN 'Daylight'
                        WHEN 2 THEN 'Dark - Not Lit'
                        WHEN 3 THEN 'Dark - Lit'
                        WHEN 4 THEN 'Dawn'
                        WHEN 5 THEN 'Dusk'
                        ELSE 'Other / Unknown'
                    END AS light_label,
                    COUNT(*) AS crashes
                FROM read_parquet({fars_glob})
                GROUP BY light_label ORDER BY crashes DESC
                """
            ).fetchall():
                us_fars_lighting.append({"condition": lgt, "crashes": int(cnt)})

        us_vehicle_mix_comparison: list[dict[str, Any]] = []
        us_body_type_lethality: list[dict[str, Any]] = []
        if fars_veh_files and crss_veh_files:
            fv_glob = "[" + ", ".join(f"'{p}'" for p in fars_veh_files) + "]"
            cv_glob = "[" + ", ".join(f"'{p}'" for p in crss_veh_files) + "]"
            fars_raw_makes = con.execute(
                f"""
                SELECT COALESCE(NULLIF(TRIM(vpic_make), ''), 'UNKNOWN') AS raw_make,
                       COUNT(*) AS fatal_veh
                FROM read_parquet({fv_glob})
                GROUP BY raw_make
                """
            ).fetchall()
            crss_raw_makes = con.execute(
                f"""
                SELECT COALESCE(NULLIF(TRIM(vpic_make), ''), 'UNKNOWN') AS raw_make,
                       SUM(COALESCE(sample_weight, 0.0)) AS weighted_crss_veh
                FROM read_parquet({cv_glob})
                GROUP BY raw_make
                """
            ).fetchall()
            fars_by_make: dict[str, int] = {}
            for raw_m, cnt in fars_raw_makes:
                mk = decode_nhtsa_make(raw_m)
                if mk != "UNKNOWN" and not mk.startswith("OTHER_CODE_"):
                    fars_by_make[mk] = fars_by_make.get(mk, 0) + int(cnt)
            crss_by_make: dict[str, float] = {}
            for raw_m, wt in crss_raw_makes:
                mk = decode_nhtsa_make(raw_m)
                if mk != "UNKNOWN" and not mk.startswith("OTHER_CODE_"):
                    crss_by_make[mk] = crss_by_make.get(mk, 0.0) + float(wt or 0.0)

            tot_fars_m = max(sum(fars_by_make.values()), 1)
            tot_crss_m = max(sum(crss_by_make.values()), 1.0)
            for mk, fv in sorted(fars_by_make.items(), key=lambda kv: kv[1], reverse=True)[:15]:
                cw = crss_by_make.get(mk, 0.0)
                f_share = (fv / tot_fars_m) * 100.0
                c_share = (cw / tot_crss_m) * 100.0
                rel_idx = round(f_share / c_share, 2) if c_share >= 0.05 else None
                us_vehicle_mix_comparison.append(
                    {
                        "make": mk,
                        "fars_fatal_vehicles": int(fv),
                        "crss_weighted_vehicles": int(round(cw)),
                        "fars_share_pct": round(f_share, 2),
                        "crss_share_pct": round(c_share, 2),
                        "fatal_to_crss_ratio": rel_idx,
                    }
                )

            # Body-type lethality gradient (FARS 2019-24 fatal vs. CRSS 2021-24 survey-weighted)
            body_case_sql = """
                CASE
                    WHEN body_typ BETWEEN 1 AND 11 OR body_typ = 17 THEN 'Passenger Car'
                    WHEN body_typ IN (14, 15, 16, 19) THEN 'SUV / Utility'
                    WHEN body_typ BETWEEN 30 AND 39 THEN 'Pickup Truck'
                    WHEN body_typ BETWEEN 20 AND 29 THEN 'Van / Minivan'
                    WHEN body_typ BETWEEN 80 AND 89 THEN 'Motorcycle / 2-Wheeler'
                    WHEN body_typ BETWEEN 60 AND 79 THEN 'Medium / Heavy Truck'
                    WHEN body_typ BETWEEN 50 AND 59 THEN 'Bus'
                    ELSE 'Other / Unknown'
                END
            """
            bt_rows = con.execute(
                f"""
                WITH f AS (
                    SELECT {body_case_sql} AS body_class, COUNT(*) AS fatal_veh
                    FROM read_parquet({fv_glob})
                    GROUP BY body_class
                ),
                c AS (
                    SELECT {body_case_sql} AS body_class, ROUND(SUM(COALESCE(sample_weight, 0.0)), 0) AS crss_wt
                    FROM read_parquet({cv_glob})
                    GROUP BY body_class
                ),
                ft AS (SELECT SUM(fatal_veh) AS tf FROM f WHERE body_class <> 'Other / Unknown'),
                ct AS (SELECT SUM(crss_wt) AS tc FROM c WHERE body_class <> 'Other / Unknown')
                SELECT f.body_class,
                       f.fatal_veh,
                       COALESCE(c.crss_wt, 0) AS crss_weighted,
                       ROUND((f.fatal_veh * 100.0) / GREATEST(ft.tf, 1), 2) AS fars_share_pct,
                       ROUND((COALESCE(c.crss_wt, 0) * 100.0) / GREATEST(ct.tc, 1), 2) AS crss_share_pct
                FROM f
                LEFT JOIN c ON f.body_class = c.body_class
                CROSS JOIN ft CROSS JOIN ct
                WHERE f.body_class <> 'Other / Unknown'
                ORDER BY f.fatal_veh DESC
                """
            ).fetchall()
            for bc, fv, cw, fsh, csh in bt_rows:
                ratio = round(float(fsh) / float(csh), 2) if float(csh or 0.0) >= 0.05 else None
                us_body_type_lethality.append(
                    {
                        "body_class": bc,
                        "fars_fatal_vehicles": int(fv),
                        "crss_weighted_vehicles": int(cw),
                        "fars_share_pct": float(fsh),
                        "crss_share_pct": float(csh),
                        "fatal_to_crss_ratio": ratio,
                        "truth_tag": "MEASURED",
                    }
                )

        # 3. Greater London Measured Exposure (DfT AADF) x STATS19 Multi-Year Risk
        london_edges = silo_dir / "spine" / "greater_london" / "edges.parquet"
        aadf_pq = silo_dir / "reality" / "exposure" / "uk_dft_aadf_exposure.parquet"
        stats19_files = sorted(str(p) for p in crashes_dir.glob("uk_stats19_*_crashes.parquet"))
        london_vehicle_mix: list[dict[str, Any]] = []
        london_exposure_risk: list[dict[str, Any]] = []

        if london_edges.exists() and aadf_pq.exists() and stats19_files:
            s19_glob = "[" + ", ".join(f"'{p}'" for p in stats19_files) + "]"
            n_years = len(stats19_files)
            mix_row = con.execute(
                f"""
                WITH lon_cells AS (SELECT DISTINCT h3_r8 FROM '{london_edges.as_posix()}'),
                latest_cp AS (
                    SELECT a.*, ROW_NUMBER() OVER (PARTITION BY a.count_point_id ORDER BY a.year DESC) AS rn
                    FROM '{aadf_pq.as_posix()}' a
                    JOIN lon_cells l ON a.h3_r8 = l.h3_r8
                    WHERE a.has_valid_coords
                )
                SELECT
                    COUNT(*),
                    ROUND(SUM(cars_and_taxis), 0),
                    ROUND(SUM(lgvs), 0),
                    ROUND(SUM(all_hgvs), 0),
                    ROUND(SUM(buses_and_coaches), 0),
                    ROUND(SUM(two_wheeled_motor_vehicles), 0),
                    ROUND(SUM(pedal_cycles), 0)
                FROM latest_cp WHERE rn = 1
                """
            ).fetchone()
            if mix_row and mix_row[0]:
                labels = [
                    ("Cars & Taxis", mix_row[1] or 0),
                    ("Light Goods (LGVs)", mix_row[2] or 0),
                    ("Heavy Goods (HGVs)", mix_row[3] or 0),
                    ("Buses & Coaches", mix_row[4] or 0),
                    ("Motorcycles", mix_row[5] or 0),
                    ("Pedal Cycles", mix_row[6] or 0),
                ]
                tot = max(sum(v for _, v in labels), 1.0)
                for lbl, val in labels:
                    london_vehicle_mix.append(
                        {"mode": lbl, "daily_count": int(val), "share_pct": round((val / tot) * 100.0, 2)}
                    )

            risk_rows = con.execute(
                f"""
                WITH lon_cells AS (
                    SELECT h3_r8, ANY_VALUE(name) AS sample_road, ROUND(SUM(length_m)/1000.0, 2) AS road_km
                    FROM '{london_edges.as_posix()}'
                    GROUP BY h3_r8
                ),
                latest_cp AS (
                    SELECT a.*, ROW_NUMBER() OVER (PARTITION BY a.count_point_id ORDER BY a.year DESC) AS rn
                    FROM '{aadf_pq.as_posix()}' a
                    WHERE a.has_valid_coords AND a.daily_vkt > 0
                ),
                cell_vkt AS (
                    SELECT h3_r8, ROUND(SUM(daily_vkt), 1) AS daily_vkt, COUNT(*) AS count_points
                    FROM latest_cp WHERE rn = 1
                    GROUP BY h3_r8
                    HAVING SUM(daily_vkt) >= 1000.0
                ),
                cell_crashes AS (
                    SELECT h3_r8,
                           COUNT(*) AS collisions,
                           SUM(CASE WHEN severity IN ('fatal', 'serious') THEN 1 ELSE 0 END) AS ksi
                    FROM read_parquet({s19_glob})
                    WHERE has_valid_coords
                    GROUP BY h3_r8
                )
                SELECT c.h3_r8, l.sample_road, c.collisions, c.ksi, v.daily_vkt, v.count_points,
                       ROUND((c.collisions * 1000000.0) / (v.daily_vkt * 365.0 * {n_years}), 2) AS collisions_per_m_vkt
                FROM cell_crashes c
                JOIN cell_vkt v ON c.h3_r8 = v.h3_r8
                JOIN lon_cells l ON c.h3_r8 = l.h3_r8
                ORDER BY collisions_per_m_vkt DESC, c.collisions DESC
                LIMIT 15
                """
            ).fetchall()
            for r in risk_rows:
                london_exposure_risk.append(
                    {
                        "h3_r8": r[0],
                        "sample_road": r[1] or "(unnamed)",
                        "collisions": int(r[2]),
                        "ksi": int(r[3]),
                        "daily_vkt_measured": float(r[4]),
                        "count_points": int(r[5]),
                        "collisions_per_m_vkt": float(r[6]),
                        "exposure_truth": "MEASURED",
                    }
                )

        # 4. Municipal & Metro injury hotspots (auto-discovered across all paired city feeds)
        municipal_hotspots: dict[str, Any] = {}
        hotspot_specs: list[tuple[str, list[str], str]] = [
            ("san_francisco", ["us_sf_injury_2020_2025_crashes.parquet"], "san_francisco"),
            ("new_york", ["us_nyc_collisions_2023_2025_crashes.parquet"], "new_york"),
            ("chicago", ["us_chicago_crashes_recent_crashes.parquet"], "chicago"),
            ("toronto", ["ca_toronto_ksi_crashes.parquet"], "toronto"),
            ("barcelona", ["es_barcelona_2025_crashes.parquet", "es_barcelona_2024_crashes.parquet"], "barcelona"),
            ("paris", ["fr_baac_2024_crashes.parquet", "fr_baac_2023_crashes.parquet"], "paris"),
            ("berlin", ["de_unfallatlas_2024_crashes.parquet", "de_unfallatlas_2023_crashes.parquet"], "berlin"),
            ("sao_paulo", ["br_prf_2025_crashes.parquet", "br_prf_2024_crashes.parquet"], "sao_paulo"),
        ]
        for city_key, ds_candidates, spine_name in hotspot_specs:
            ds_p = next((crashes_dir / cand for cand in ds_candidates if (crashes_dir / cand).exists()), None)
            sp_p = silo_dir / "spine" / spine_name / "edges.parquet"
            if ds_p is not None and sp_p.exists():
                r_cols = {
                    r[0]
                    for r in con.execute(f"DESCRIBE SELECT * FROM '{ds_p.as_posix()}'").fetchall()
                }
                inj_expr = "SUM(COALESCE(c.injuries, 0))" if "injuries" in r_cols else "0"
                fat_expr = "SUM(COALESCE(c.fatalities, 0))" if "fatalities" in r_cols else "0"
                rows = con.execute(
                    f"""
                    WITH sp AS (
                        SELECT h3_r8, ROUND(SUM(length_m)/1000.0, 2) AS road_km, ANY_VALUE(name) AS sample_road
                        FROM '{sp_p.as_posix()}'
                        GROUP BY h3_r8
                    )
                    SELECT c.h3_r8, sp.sample_road, COUNT(*) AS crashes,
                           {inj_expr} AS injuries,
                           {fat_expr} AS fatalities,
                           sp.road_km,
                           ROUND(COUNT(*) / GREATEST(sp.road_km, 0.05), 1) AS crashes_per_road_km
                    FROM '{ds_p.as_posix()}' c
                    JOIN sp ON c.h3_r8 = sp.h3_r8
                    WHERE c.has_valid_coords
                    GROUP BY c.h3_r8, sp.sample_road, sp.road_km
                    ORDER BY crashes DESC
                    LIMIT 10
                    """
                ).fetchall()
                if rows:
                    municipal_hotspots[city_key] = [
                        {
                            "h3_r8": r[0],
                            "sample_road": r[1] or "(unnamed)",
                            "crashes": int(r[2]),
                            "injuries": int(r[3]),
                            "fatalities": int(r[4]),
                            "road_km": float(r[5]),
                            "crashes_per_road_km": float(r[6]),
                            "exposure_truth": "ESTIMATED_PROXY",
                        }
                        for r in rows
                    ]

        # 5. Precompute H3-r8 Spine x Geocoded Reality overlap matrix
        h3_overlaps: list[dict[str, Any]] = []
        reality_manifests = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((silo_dir / "reality").rglob("*_manifest.json"))]
        geocoded_rel = [r for r in reality_manifests if r.get("valid_coord_count", 0) > 0]
        for sp_m in spine_manifests:
            rid = sp_m["region_id"]
            ep = silo_dir / "spine" / rid / "edges.parquet"
            if not ep.exists():
                continue
            for rel_m in geocoded_rel:
                did = rel_m["dataset_id"]
                rp_c = silo_dir / "reality" / "crashes" / f"{did}_crashes.parquet"
                rp_e = silo_dir / "reality" / "exposure" / f"{did}.parquet"
                rp = rp_c if rp_c.exists() else rp_e
                if not rp.exists():
                    continue
                matched_ev, matched_cells = con.execute(
                    f"""
                    SELECT COUNT(DISTINCT c.event_id), COUNT(DISTINCT c.h3_r8)
                    FROM '{rp.as_posix()}' c
                    JOIN (SELECT DISTINCT h3_r8 FROM '{ep.as_posix()}') e ON c.h3_r8 = e.h3_r8
                    WHERE c.has_valid_coords
                    """
                ).fetchone()
                if matched_ev and int(matched_ev) > 0:
                    h3_overlaps.append(
                        {
                            "spine_id": rid,
                            "dataset_id": did,
                            "matched_events": int(matched_ev),
                            "matched_h3_cells": int(matched_cells or 0),
                        }
                    )

        # 6. Gate G2: Edge-Snapped City Profiles (crash -> edge_id & signal proximity)
        snapped_city_profiles: list[dict[str, Any]] = []
        snapped_dir = silo_dir / "reality" / "snapped"
        if snapped_dir.exists():
            for sm_path in sorted(snapped_dir.glob("*_snapped_manifest.json")):
                sm = json.loads(sm_path.read_text(encoding="utf-8"))
                sid = sm.get("spine_id")
                ep = silo_dir / "spine" / str(sid) / "edges.parquet"
                hc_km: dict[str, float] = {}
                if sid and ep.exists():
                    for hc_name, km_val in con.execute(
                        f"""
                        SELECT highway_class, ROUND(SUM(length_m)/1000.0, 2) AS km
                        FROM '{ep.as_posix()}'
                        WHERE is_drivable AND NOT is_private
                        GROUP BY highway_class
                        """
                    ).fetchall():
                        hc_km[str(hc_name)] = float(km_val or 0.0)
                enriched_hc: list[dict[str, Any]] = []
                for row in sm.get("highway_class_breakdown") or []:
                    hc = str(row["highway_class"])
                    km = hc_km.get(hc, 0.0)
                    enriched_hc.append(
                        {
                            **row,
                            "spine_drivable_km": km,
                            "crashes_per_drivable_km": round(row["crashes"] / km, 1) if km >= 0.5 else None,
                        }
                    )
                snapped_city_profiles.append(
                    {
                        "spine_id": sid,
                        "source_datasets": sm.get("source_datasets", []),
                        "row_count": sm.get("row_count", 0),
                        "matched_pct": sm.get("matched_pct", 0.0),
                        "matched_drivable_pct": sm.get("matched_drivable_pct", 0.0),
                        "matched_lt15m_pct": sm.get("matched_lt15m_pct", 0.0),
                        "median_snap_dist_m": sm.get("median_snap_dist_m"),
                        "p90_snap_dist_m": sm.get("p90_snap_dist_m"),
                        "within_30m_signal_pct": sm.get("within_30m_signal_pct", 0.0),
                        "highway_class_breakdown": enriched_hc[:10],
                        "truth_tag": "MEASURED",
                    }
                )

        # 7. Gate G2: NYC Measured Traffic Volume Exposure (NYC DOT 7ym2-wayt x NYPD Collisions)
        nyc_exposure_risk: list[dict[str, Any]] = []
        nyc_exp_pq = silo_dir / "reality" / "exposure" / "us_nyc_dot_traffic_exposure.parquet"
        nyc_crash_pq = crashes_dir / "us_nyc_collisions_2023_2025_crashes.parquet"
        nyc_edges_pq = silo_dir / "spine" / "new_york" / "edges.parquet"
        nyc_all_cells: list[tuple[Any, ...]] = []
        if nyc_exp_pq.exists() and nyc_crash_pq.exists() and nyc_edges_pq.exists():
            nyc_all_cells = con.execute(
                f"""
                WITH nyc_cells AS (
                    SELECT h3_r8,
                           ANY_VALUE(name) AS sample_road,
                           ROUND(SUM(length_m)/1000.0, 2) AS road_km
                    FROM '{nyc_edges_pq.as_posix()}'
                    WHERE is_drivable AND NOT is_private
                    GROUP BY h3_r8
                ),
                cell_vol AS (
                    SELECT h3_r8,
                           ROUND(AVG(daily_vol_measured), 1) AS avg_seg_daily_vol,
                           ROUND(SUM(daily_vol_measured), 1) AS sum_seg_daily_vol,
                           COUNT(DISTINCT segment_id) AS counted_segments,
                           ANY_VALUE(borough) AS borough,
                           ANY_VALUE(street) AS counted_street
                    FROM '{nyc_exp_pq.as_posix()}'
                    WHERE has_valid_coords AND daily_vol_measured >= 500.0
                    GROUP BY h3_r8
                ),
                cell_cr AS (
                    SELECT h3_r8,
                           COUNT(*) AS collisions,
                           SUM(COALESCE(injuries, 0)) AS injuries,
                           SUM(COALESCE(fatalities, 0)) AS fatalities,
                           COUNT(DISTINCT year) AS n_years
                    FROM '{nyc_crash_pq.as_posix()}'
                    WHERE has_valid_coords
                    GROUP BY h3_r8
                )
                SELECT c.h3_r8,
                       COALESCE(NULLIF(v.counted_street, ''), l.sample_road, '(unnamed)') AS sample_road,
                       v.borough,
                       c.collisions,
                       c.injuries,
                       c.fatalities,
                       v.avg_seg_daily_vol,
                       v.counted_segments,
                       l.road_km,
                       ROUND((c.collisions * 1000000.0) / (v.avg_seg_daily_vol * 365.0 * GREATEST(c.n_years, 1)), 2) AS collisions_per_m_veh_passes,
                       ROUND(c.collisions / GREATEST(l.road_km, 0.1), 2) AS collisions_per_road_km
                FROM cell_cr c
                JOIN cell_vol v ON c.h3_r8 = v.h3_r8
                JOIN nyc_cells l ON c.h3_r8 = l.h3_r8
                WHERE c.collisions >= 5
                ORDER BY collisions_per_m_veh_passes DESC, c.collisions DESC
                """
            ).fetchall()
            for r in nyc_all_cells[:15]:
                nyc_exposure_risk.append(
                    {
                        "h3_r8": r[0],
                        "sample_road": r[1],
                        "borough": r[2] or "",
                        "collisions": int(r[3]),
                        "injuries": int(r[4]),
                        "fatalities": int(r[5]),
                        "avg_seg_daily_vol_measured": float(r[6]),
                        "counted_segments": int(r[7]),
                        "road_km": float(r[8]),
                        "collisions_per_m_veh_passes": float(r[9]),
                        "collisions_per_road_km_proxy": float(r[10]),
                        "exposure_truth": "MEASURED",
                    }
                )

        # 8. Gate G2: UK Multi-Year VRU Lethality (STATS19 Casualties 2023-2024, National + London)
        uk_vru_lethality: list[dict[str, Any]] = []
        cas_files = sorted(str(p) for p in crashes_dir.glob("uk_stats19_*_casualties.parquet"))
        lon_snapped_pq = snapped_dir / "greater_london_snapped_crashes.parquet"
        if cas_files:
            cas_glob = "[" + ", ".join(f"'{p}'" for p in cas_files) + "]"
            lon_join_sql = (
                f"LEFT JOIN (SELECT DISTINCT event_id FROM '{lon_snapped_pq.as_posix()}') lon ON c.event_id = lon.event_id"
                if lon_snapped_pq.exists()
                else "LEFT JOIN (SELECT CAST(NULL AS VARCHAR) AS event_id WHERE FALSE) lon ON c.event_id = lon.event_id"
            )
            vru_rows = con.execute(
                f"""
                SELECT c.vru_group,
                       BOOL_OR(c.is_vru) AS is_vru,
                       COUNT(*) AS uk_casualties,
                       SUM(CASE WHEN c.casualty_severity = 'fatal' THEN 1 ELSE 0 END) AS uk_fatal,
                       SUM(CASE WHEN c.casualty_severity IN ('fatal', 'serious') THEN 1 ELSE 0 END) AS uk_ksi,
                       SUM(CASE WHEN lon.event_id IS NOT NULL THEN 1 ELSE 0 END) AS london_casualties,
                       SUM(CASE WHEN lon.event_id IS NOT NULL AND c.casualty_severity IN ('fatal', 'serious') THEN 1 ELSE 0 END) AS london_ksi
                FROM read_parquet({cas_glob}) c
                {lon_join_sql}
                GROUP BY c.vru_group
                ORDER BY uk_ksi DESC
                """
            ).fetchall()
            tot_uk_cas = max(sum(int(r[2]) for r in vru_rows), 1)
            tot_uk_ksi = max(sum(int(r[4]) for r in vru_rows), 1)
            for grp, is_vru, u_cas, u_fat, u_ksi, l_cas, l_ksi in vru_rows:
                u_cas_i, u_fat_i, u_ksi_i = int(u_cas), int(u_fat), int(u_ksi)
                l_cas_i, l_ksi_i = int(l_cas or 0), int(l_ksi or 0)
                uk_vru_lethality.append(
                    {
                        "vru_group": grp,
                        "is_vru": bool(is_vru),
                        "uk_casualties": u_cas_i,
                        "uk_fatal": u_fat_i,
                        "uk_ksi": u_ksi_i,
                        "uk_ksi_rate_pct": round((u_ksi_i / max(u_cas_i, 1)) * 100.0, 2),
                        "uk_fatality_rate_pct": round((u_fat_i / max(u_cas_i, 1)) * 100.0, 2),
                        "uk_casualty_share_pct": round((u_cas_i / tot_uk_cas) * 100.0, 2),
                        "uk_ksi_share_pct": round((u_ksi_i / tot_uk_ksi) * 100.0, 2),
                        "london_casualties": l_cas_i,
                        "london_ksi": l_ksi_i,
                        "london_ksi_rate_pct": round((l_ksi_i / max(l_cas_i, 1)) * 100.0, 2) if l_cas_i else None,
                        "truth_tag": "MEASURED",
                    }
                )

        # 9. Gate G2: Empirical Data-Scarcity Tax Report (Proxy Rank Distortion vs. Measured Exposure)
        def _rank_distortion(
            city_name: str,
            exposure_source: str,
            pairs: list[tuple[str, float, float]],
        ) -> dict[str, Any]:
            # pairs: [(cell_id, proxy_rate, measured_rate)]
            n_cells = len(pairs)
            if n_cells < 10:
                return {"city": city_name, "cells_evaluated": n_cells, "insufficient_data": True}
            proxy_vals = np.array([p[1] for p in pairs], dtype=np.float64)
            meas_vals = np.array([p[2] for p in pairs], dtype=np.float64)
            # Rank descending (1 = highest risk)
            proxy_order = np.argsort(-proxy_vals)
            meas_order = np.argsort(-meas_vals)
            proxy_ranks = np.empty(n_cells, dtype=np.float64)
            meas_ranks = np.empty(n_cells, dtype=np.float64)
            proxy_ranks[proxy_order] = np.arange(1, n_cells + 1)
            meas_ranks[meas_order] = np.arange(1, n_cells + 1)

            # Spearman rho
            pr_c = proxy_ranks - proxy_ranks.mean()
            mr_c = meas_ranks - meas_ranks.mean()
            denom = float(np.sqrt(np.sum(pr_c**2) * np.sum(mr_c**2)))
            spearman_rho = round(float(np.sum(pr_c * mr_c) / denom), 3) if denom > 0 else 0.0

            k_top = min(10, max(5, n_cells // 5))
            top_proxy = set(pairs[i][0] for i in proxy_order[:k_top])
            top_meas = set(pairs[i][0] for i in meas_order[:k_top])
            overlap_cnt = len(top_proxy & top_meas)
            overlap_pct = round((overlap_cnt / k_top) * 100.0, 1)

            top20_k = min(20, max(10, n_cells // 4))
            top20_overlap = len(
                set(pairs[i][0] for i in proxy_order[:top20_k])
                & set(pairs[i][0] for i in meas_order[:top20_k])
            )
            abs_shifts = np.abs(proxy_ranks - meas_ranks)
            return {
                "city": city_name,
                "exposure_source": exposure_source,
                "cells_evaluated": int(n_cells),
                "spearman_rho_proxy_vs_measured": spearman_rho,
                "top_k": int(k_top),
                "top_k_overlap_count": int(overlap_cnt),
                "top_k_overlap_pct": overlap_pct,
                "proxy_false_positive_pct": round(100.0 - overlap_pct, 1),
                "top20_overlap_pct": round((top20_overlap / top20_k) * 100.0, 1),
                "median_rank_shift": round(float(np.median(abs_shifts)), 1),
                "p90_rank_shift": round(float(np.percentile(abs_shifts, 90)), 1),
                "median_rank_shift_pct_of_cells": round((float(np.median(abs_shifts)) / n_cells) * 100.0, 1),
                "truth_tag": "MEASURED",
            }

        exposure_rank_tax: list[dict[str, Any]] = []
        # Greater London: all H3-r8 cells with both DfT AADF VKT and STATS19 collisions
        if london_edges.exists() and aadf_pq.exists() and stats19_files:
            s19_glob = "[" + ", ".join(f"'{p}'" for p in stats19_files) + "]"
            n_years = len(stats19_files)
            lon_tax_rows = con.execute(
                f"""
                WITH lon_cells AS (
                    SELECT h3_r8, ROUND(SUM(length_m)/1000.0, 2) AS road_km
                    FROM '{london_edges.as_posix()}'
                    WHERE is_drivable AND NOT is_private
                    GROUP BY h3_r8
                ),
                latest_cp AS (
                    SELECT a.*, ROW_NUMBER() OVER (PARTITION BY a.count_point_id ORDER BY a.year DESC) AS rn
                    FROM '{aadf_pq.as_posix()}' a
                    WHERE a.has_valid_coords AND a.daily_vkt > 0
                ),
                cell_vkt AS (
                    SELECT h3_r8, SUM(daily_vkt) AS daily_vkt
                    FROM latest_cp WHERE rn = 1
                    GROUP BY h3_r8
                    HAVING SUM(daily_vkt) >= 1000.0
                ),
                cell_crashes AS (
                    SELECT h3_r8, COUNT(*) AS collisions
                    FROM read_parquet({s19_glob})
                    WHERE has_valid_coords
                    GROUP BY h3_r8
                    HAVING COUNT(*) >= 5
                )
                SELECT c.h3_r8,
                       c.collisions / GREATEST(l.road_km, 0.1) AS proxy_rate,
                       (c.collisions * 1000000.0) / (v.daily_vkt * 365.0 * {n_years}) AS meas_rate
                FROM cell_crashes c
                JOIN cell_vkt v ON c.h3_r8 = v.h3_r8
                JOIN lon_cells l ON c.h3_r8 = l.h3_r8
                """
            ).fetchall()
            exposure_rank_tax.append(
                _rank_distortion(
                    "Greater London",
                    "UK DfT AADF (VKT)",
                    [(str(r[0]), float(r[1]), float(r[2])) for r in lon_tax_rows],
                )
            )
        if nyc_all_cells:
            exposure_rank_tax.append(
                _rank_distortion(
                    "New York City",
                    "NYC DOT Traffic Volume Counts (7ym2-wayt)",
                    [(str(r[0]), float(r[10]), float(r[9])) for r in nyc_all_cells],
                )
            )

        data_scarcity_tax = {
            "exposure_rank_distortion": exposure_rank_tax,
            "methodology_note": (
                "Measures Constitution Art. 3 ('Exposure Before Hotspots'): compares H3-r8 hotspot rankings "
                "using an ESTIMATED road-km denominator vs. MEASURED vehicle exposure (UK DfT AADF VKT in London, "
                "NYC DOT automated segment volume counts in NYC). High proxy false-positive rates demonstrate why "
                "raw or road-km-normalized crash counts cannot be treated as true crash risk."
            ),
        }

        # 10. Gate G5: Multimodal & Freight Expansion (Rail/Port/Air Spines + Intermodal Bottlenecks + Freight Reality)
        mm_spines: list[dict[str, Any]] = []
        mm_root = silo_dir / "multimodal"
        if mm_root.exists():
            spine_map = {m["region_id"]: m for m in spine_manifests}
            for mp in sorted(mm_root.glob("*/manifest.json")):
                mm = json.loads(mp.read_text(encoding="utf-8"))
                rid = mm["region_id"]
                sp_m = spine_map.get(rid) or {}
                cov = sp_m.get("epistemic_coverage") or {}
                ctrl_p = silo_dir / "spine" / rid / "controls.parquet"
                snap_p = snapped_dir / f"{rid}_snapped_crashes.parquet"
                hubs_p = mp.parent / "hubs.parquet"

                lvl_xings = 0
                crashes_in_lx_cells = 0
                crashes_in_freight_hub_cells = 0
                if ctrl_p.exists():
                    lvl_xings = int(
                        con.execute(
                            f"SELECT COUNT(*) FROM '{ctrl_p.as_posix()}' WHERE control_type = 'level_crossing'"
                        ).fetchone()[0]
                        or 0
                    )
                if snap_p.exists() and ctrl_p.exists() and lvl_xings > 0:
                    crashes_in_lx_cells = int(
                        con.execute(
                            f"""
                            SELECT COUNT(*)
                            FROM '{snap_p.as_posix()}' s
                            JOIN (SELECT DISTINCT h3_r8 FROM '{ctrl_p.as_posix()}' WHERE control_type = 'level_crossing') c
                              ON s.h3_r8 = c.h3_r8
                            """
                        ).fetchone()[0]
                        or 0
                    )
                if snap_p.exists() and hubs_p.exists():
                    crashes_in_freight_hub_cells = int(
                        con.execute(
                            f"""
                            SELECT COUNT(*)
                            FROM '{snap_p.as_posix()}' s
                            JOIN (
                                SELECT DISTINCT h3_r8 FROM '{hubs_p.as_posix()}'
                                WHERE hub_type IN ('port_terminal', 'rail_freight_yard', 'logistics_warehouse', 'air_cargo_terminal')
                            ) h ON s.h3_r8 = h.h3_r8
                            """
                        ).fetchone()[0]
                        or 0
                    )

                mm_spines.append(
                    {
                        "region_id": rid,
                        "total_rail_km": mm.get("total_rail_km", 0.0),
                        "freight_candidate_rail_km": mm.get("freight_candidate_rail_km", 0.0),
                        "electrified_rail_pct": mm.get("electrified_rail_pct", 0.0),
                        "hub_count": mm.get("hub_count", 0),
                        "hub_type_counts": mm.get("hub_type_counts", {}),
                        "level_crossing_count": lvl_xings,
                        "crashes_in_level_crossing_cells": crashes_in_lx_cells,
                        "crashes_in_freight_hub_cells": crashes_in_freight_hub_cells,
                        "freight_limit_coverage_pct": float(cov.get("freight_limits_measured_pct", 0.0)),
                        "truth_tag": "MEASURED",
                    }
                )

        freight_dir = silo_dir / "reality" / "freight"
        us_freight_macro: list[dict[str, Any]] = []
        ff_pq = freight_dir / "us_bts_fred_freight_indices.parquet"
        if ff_pq.exists():
            f_rows = con.execute(
                f"SELECT series_id, mode, label, obs_month, value FROM '{ff_pq.as_posix()}' ORDER BY series_id, obs_month"
            ).fetchall()
            f_by_s: dict[str, list[tuple[str, str, str, float]]] = {}
            for sid, md, lbl, ym, val in f_rows:
                f_by_s.setdefault(str(sid), []).append((str(md), str(lbl), str(ym), float(val)))
            for sid, pts in sorted(f_by_s.items()):
                md, lbl, latest_ym, latest_v = pts[-1]
                by_ym = {ym: v for _, _, ym, v in pts}
                ly, lm = int(latest_ym[:4]), int(latest_ym[5:7])
                def _chg(yrs: int) -> float | None:
                    b = by_ym.get(f"{ly - yrs:04d}-{lm:02d}")
                    return round(((latest_v / b) - 1.0) * 100.0, 2) if b and b > 0 else None
                us_freight_macro.append(
                    {
                        "series_id": sid,
                        "mode": md,
                        "label": lbl,
                        "latest_month": latest_ym,
                        "latest_value": round(latest_v, 2),
                        "yoy_pct": _chg(1),
                        "cum_5yr_pct": _chg(5),
                        "truth_tag": "MEASURED",
                    }
                )

        na_border_gateways: list[dict[str, Any]] = []
        bf_pq = freight_dir / "us_bts_border_freight.parquet"
        if bf_pq.exists():
            max_byr = int(con.execute(f"SELECT MAX(year) FROM '{bf_pq.as_posix()}' WHERE year > 0").fetchone()[0] or 2025)
            # Pick most recent complete/substantial year
            yr_cnts = con.execute(
                f"SELECT year, COUNT(*) n FROM '{bf_pq.as_posix()}' WHERE year > 0 GROUP BY year ORDER BY year DESC LIMIT 3"
            ).fetchall()
            target_yr = max_byr
            if len(yr_cnts) >= 2 and int(yr_cnts[0][1]) < int(yr_cnts[1][1]) * 0.5:
                target_yr = int(yr_cnts[1][0])
            for r in con.execute(
                f"""
                SELECT port_name, state, border,
                       SUM(CASE WHEN measure = 'Trucks' THEN value ELSE 0 END) AS trucks,
                       SUM(CASE WHEN measure = 'Truck Containers Loaded' THEN value ELSE 0 END) AS truck_loaded,
                       SUM(CASE WHEN measure = 'Rail Containers Loaded' THEN value ELSE 0 END) AS rail_loaded,
                       SUM(CASE WHEN measure = 'Trains' THEN value ELSE 0 END) AS trains
                FROM '{bf_pq.as_posix()}'
                WHERE year = {target_yr}
                GROUP BY port_name, state, border
                ORDER BY trucks + rail_loaded DESC
                LIMIT 12
                """
            ).fetchall():
                na_border_gateways.append(
                    {
                        "year": target_yr,
                        "port_name": r[0],
                        "state": r[1],
                        "border": r[2],
                        "trucks": int(r[3] or 0),
                        "truck_containers_loaded": int(r[4] or 0),
                        "rail_containers_loaded": int(r[5] or 0),
                        "trains": int(r[6] or 0),
                        "truth_tag": "MEASURED",
                    }
                )

        global_8_freight: list[dict[str, Any]] = []
        wb_pq = freight_dir / "global_worldbank_freight.parquet"
        wb_safety_pq = silo_dir / "reality" / "safety" / "global_worldbank_road_safety.parquet"
        c_map: dict[str, dict[str, Any]] = {}
        if wb_pq.exists():
            wb_rows = con.execute(
                f"""
                WITH ranked AS (
                    SELECT country_iso3, country_name, indicator_id, year, value,
                           ROW_NUMBER() OVER (PARTITION BY country_iso3, indicator_id ORDER BY year DESC) AS rn
                    FROM '{wb_pq.as_posix()}'
                )
                SELECT country_iso3, country_name, indicator_id, year, value
                FROM ranked WHERE rn = 1
                ORDER BY country_iso3, indicator_id
                """
            ).fetchall()
            for iso, cname, ind, yr, val in wb_rows:
                rec = c_map.setdefault(
                    iso,
                    {
                        "country_iso3": iso,
                        "country_name": cname,
                        "region": COUNTRY_REGION_MAP.get(iso, "Other"),
                        "truth_tag": "MEASURED",
                    },
                )
                if ind == "IS.SHP.GOOD.TU":
                    rec["port_teu"] = int(round(float(val)))
                    rec["port_teu_year"] = int(yr)
                elif ind == "IS.RRS.GOOD.MT.K6":
                    rec["rail_m_ton_km"] = round(float(val), 1)
                    rec["rail_year"] = int(yr)
                elif ind == "IS.AIR.GOOD.MT.K1":
                    rec["air_m_ton_km"] = round(float(val), 1)
                    rec["air_year"] = int(yr)
        if wb_safety_pq.exists():
            s_rows = con.execute(
                f"""
                WITH ranked AS (
                    SELECT country_iso3, country_name, year, mortality_per_100k,
                           ROW_NUMBER() OVER (PARTITION BY country_iso3 ORDER BY year DESC) AS rn
                    FROM '{wb_safety_pq.as_posix()}'
                )
                SELECT country_iso3, country_name, year, mortality_per_100k
                FROM ranked WHERE rn = 1
                """
            ).fetchall()
            for iso, cname, yr, mort in s_rows:
                rec = c_map.setdefault(
                    iso,
                    {
                        "country_iso3": iso,
                        "country_name": cname,
                        "region": COUNTRY_REGION_MAP.get(iso, "Other"),
                        "truth_tag": "MEASURED",
                    },
                )
                rec["road_mortality_per_100k"] = round(float(mort), 1)
                rec["road_mortality_year"] = int(yr)
                rec["road_mortality_truth"] = "ESTIMATED"

        global_8_freight = sorted(
            c_map.values(),
            key=lambda x: (x.get("port_teu") or 0, x.get("air_m_ton_km") or 0),
            reverse=True,
        )

        # Continental roll-up of World Bank freight + WHO road-safety mortality
        reg_wb_buckets: dict[str, list[dict[str, Any]]] = {}
        for rec in global_8_freight:
            reg_wb_buckets.setdefault(rec.get("region", "Other"), []).append(rec)
        regional_freight_safety: list[dict[str, Any]] = []
        for reg_name, items in sorted(reg_wb_buckets.items()):
            morts = [x["road_mortality_per_100k"] for x in items if x.get("road_mortality_per_100k") is not None]
            regional_freight_safety.append(
                {
                    "region": reg_name,
                    "countries": len(items),
                    "total_port_teu": sum(int(x.get("port_teu") or 0) for x in items),
                    "total_rail_m_ton_km": round(sum(float(x.get("rail_m_ton_km") or 0.0) for x in items), 1),
                    "total_air_m_ton_km": round(sum(float(x.get("air_m_ton_km") or 0.0) for x in items), 1),
                    "avg_road_mortality_per_100k": round(sum(morts) / len(morts), 1) if morts else None,
                    "mortality_truth_tag": "ESTIMATED",
                }
            )

        multimodal_freight = {
            "multimodal_spines": mm_spines,
            "us_freight_macro_trends": us_freight_macro,
            "na_border_freight_gateways": na_border_gateways,
            "global_8_country_freight": global_8_freight,
            "global_country_freight_safety": global_8_freight,
            "regional_freight_safety": regional_freight_safety,
        }
    finally:
        con.close()

    payload = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "regional_scarcity": regional_scarcity,
        "per_spine_epistemic": per_spine_epistemic,
        "us_fars_annual": us_fars_annual,
        "us_fars_lighting": us_fars_lighting,
        "us_vehicle_mix_comparison": us_vehicle_mix_comparison,
        "us_body_type_lethality": us_body_type_lethality,
        "london_vehicle_mix": london_vehicle_mix,
        "london_exposure_risk": london_exposure_risk,
        "nyc_exposure_risk": nyc_exposure_risk,
        "snapped_city_profiles": snapped_city_profiles,
        "uk_vru_lethality": uk_vru_lethality,
        "data_scarcity_tax": data_scarcity_tax,
        "multimodal_freight": multimodal_freight,
        "municipal_hotspots": municipal_hotspots,
        "h3_overlaps": h3_overlaps,
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload
