"""Gate G3 Intelligence Lens #1: UrbanAVSim v2 (Multi-City Traffic, 90% Practical AV & EV Lifecycle Solver).

Consumes canonical Layer-0/1 Metro Packs (`${MARGADATA_DIR}/metros/<id>/corridors.parquet`)
without forking OSM spines (Constitution Art. 1).

Evaluates 3 contrasting global cities (North America, Europe, Asia-Pacific):
  - new_york       (North America — dense grid, high taxi/SUV share, NYC DOT measured counts)
  - greater_london (Europe        — UK DfT AADF measured vehicle mix & VKT, arterial/signal network)
  - singapore      (Asia-Pacific  — high OSM lane coverage, ERP-regulated, high private-car CapEx/COE)

Deterministic physics, traffic-rule & lifecycle-TCO model (zero LLM calls, Art. 7):
  1. Multi-class Baseline Traffic & Capacity (`MEASURED` geometry/counts + `ESTIMATED` occupancy):
     - Models 6 motorized road classes (`private_car`, `taxi_fhv`, `bus`, `lgv`, `hgv`, `motorcycle`)
       with Passenger Car Equivalents (PCE), seat capacity, and realized occupancy.
     - Computes per-corridor road capacity (PCU/h, veh/h, pax/h) and peak network person-km capacity.
  2. Progressive AV Penetration with Explicit 90% Practical Real-World Ceiling (`ASSUMED` levers):
     - Sweeps `p in {0%, 20%, 40%, 60%, 75%, 90% (practical full AV), 100% (theoretical ceiling)}`.
     - Models the 10% residual human/emergency/2-wheeler friction penalty via `p^2` platoon pairing
       and mixed-traffic safety-buffer turbulence `1 - 0.16 * (1 - p)`.
  3. Four Traffic & Operating-Rule Regimes (`legacy_rules_solo_av` -> `max_capacity_shared_av_transit`):
     - Tests how new rules (CACC close following, AIM signal reservation, curb bays, narrow-pod
       lane efficiency, dynamic pooling into 2-seat pods / pooled sedans / 10-seat micro-shuttles,
       and off-peak freight shifting) allow FEWER vehicles to carry MORE people.
  4. Dynamic-Priced Continuous Fleet Utilization & Median Person-km Expansion:
     - Dynamic pricing spreads demand across the day (`diurnal_spread_mult`) and keeps AVs moving
       up to 16-17.5 h/day while maintaining stable V/C and computing median daily person-km expansion.
  5. Two-Tier EV Lifecycle Economics (`current_ev_av` vs `long_life_cheap_ev_av`):
     - Compares baseline ICE/mixed TCO against 450k-km current EVs and 850k-km / $28k long-life
       cheap EVs to measure per-veh-km cost, per-person-km cost, and same-dollar mobility extraction.

Outputs:
  - `${MARGADATA_DIR}/lenses/urban_av_sim_v2/scenarios.parquet` (168 deterministic scenarios)
  - `${MARGADATA_DIR}/lenses/urban_av_sim_v2/results.json` (dashboard summary, mixes, TCO, corridors)
  - `main/lenses/urban_av_sim_v2/manifest.json` (auto-discovered by Tailnet Observatory)
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.policy import get_project_main_dir, load_policy

LENS_ID = "urban_av_sim_v2"
DEFAULT_METROS: tuple[str, ...] = ("new_york", "greater_london", "singapore")

# Explicitly tagged ASSUMED scenario parameters (Constitution Art. 2)
AV_PENETRATIONS: tuple[float, ...] = (0.00, 0.20, 0.40, 0.60, 0.75, 0.90, 1.00)
PRACTICAL_FULL_AV_PEN = 0.90

PASSENGER_CLASSES: tuple[str, ...] = ("private_car", "taxi_fhv", "bus", "motorcycle")

CLASS_BASE_CAP_PER_LANE: dict[str, float] = {
    "motorway": 1900.0,
    "trunk": 1500.0,
    "primary": 950.0,
    "secondary": 800.0,
    "tertiary": 650.0,
}
CLASS_DEFAULT_VC: dict[str, float] = {
    "motorway": 0.84,
    "trunk": 0.86,
    "primary": 0.88,
    "secondary": 0.78,
    "tertiary": 0.66,
}

TRAFFIC_REGIMES: dict[str, dict[str, Any]] = {
    "legacy_rules_solo_av": {
        "label": "Legacy Rules · Solo AV (1:1 Replacement)",
        "short_label": "Legacy Solo AV",
        "description": "Human-era signal/headway rules, unmanaged curb, zero dynamic pricing, 1:1 solo AV replacement with 28% empty deadheading.",
        "uses_new_rules": False,
        "h_art_base": 0.95,
        "h_exp_base": 0.90,
        "h_art_new": 0.95,
        "h_exp_new": 0.90,
        "curb_boost": 0.00,
        "narrow_lane_boost": 0.00,
        "v2i_sig_cut_base": 0.15,
        "v2i_rule_bonus": 0.00,
        "freight_offpeak_shift": 0.00,
        "deadhead_pct": 0.28,
        "av_active_hours_day": 5.5,
        "diurnal_spread_mult": 1.05,
        "bus_av_occ_boost": 0.00,
        "bus_av_pce_cut": 0.00,
        "av_mix": {
            "av_pod": {"share": 0.20, "pce": 0.75, "seat_cap": 2.0, "occ_occupied": 1.05, "cost_scale": 0.78},
            "av_sedan": {"share": 0.80, "pce": 1.00, "seat_cap": 4.0, "occ_occupied": 1.15, "cost_scale": 1.00},
            "av_shuttle": {"share": 0.00, "pce": 1.35, "seat_cap": 10.0, "occ_occupied": 6.80, "cost_scale": 1.35},
        },
    },
    "adaptive_v2i_curb_pricing": {
        "label": "Adaptive V2I + Curb Bays + Dynamic Pricing",
        "short_label": "Adaptive V2I + Pricing",
        "description": "Transitional V2I signal coordination, dedicated curb bays (+14% arterial capacity), cooperative headway, and dynamic pricing pooling.",
        "uses_new_rules": False,
        "h_art_base": 0.72,
        "h_exp_base": 0.65,
        "h_art_new": 0.72,
        "h_exp_new": 0.65,
        "curb_boost": 0.14,
        "narrow_lane_boost": 0.00,
        "v2i_sig_cut_base": 0.38,
        "v2i_rule_bonus": 0.00,
        "freight_offpeak_shift": 0.00,
        "deadhead_pct": 0.18,
        "av_active_hours_day": 13.5,
        "diurnal_spread_mult": 1.22,
        "bus_av_occ_boost": 0.08,
        "bus_av_pce_cut": 0.05,
        "av_mix": {
            "av_pod": {"share": 0.35, "pce": 0.75, "seat_cap": 2.0, "occ_occupied": 1.50, "cost_scale": 0.78},
            "av_sedan": {"share": 0.50, "pce": 0.95, "seat_cap": 4.0, "occ_occupied": 2.20, "cost_scale": 1.00},
            "av_shuttle": {"share": 0.15, "pce": 1.35, "seat_cap": 8.0, "occ_occupied": 5.50, "cost_scale": 1.28},
        },
    },
    "new_av_rules_close_platoon": {
        "label": "New AV Rules · Close Platoon + Dynamic Pooling",
        "short_label": "New Rules · Close Platoon",
        "description": "CACC close-following platoons, AIM signal-slot reservation, narrow-pod lane gain, and dynamic pricing keeping fleet moving 16 h/day with pooled pods/shuttles.",
        "uses_new_rules": True,
        "h_art_base": 0.75,
        "h_exp_base": 0.68,
        "h_art_new": 0.45,
        "h_exp_new": 0.40,
        "curb_boost": 0.14,
        "narrow_lane_boost": 0.10,
        "v2i_sig_cut_base": 0.62,
        "v2i_rule_bonus": 0.08,
        "freight_offpeak_shift": 0.00,
        "deadhead_pct": 0.13,
        "av_active_hours_day": 16.0,
        "diurnal_spread_mult": 1.35,
        "bus_av_occ_boost": 0.15,
        "bus_av_pce_cut": 0.10,
        "av_mix": {
            "av_pod": {"share": 0.25, "pce": 0.70, "seat_cap": 2.0, "occ_occupied": 1.55, "cost_scale": 0.78},
            "av_sedan": {"share": 0.45, "pce": 0.92, "seat_cap": 4.0, "occ_occupied": 2.55, "cost_scale": 1.00},
            "av_shuttle": {"share": 0.30, "pce": 1.35, "seat_cap": 10.0, "occ_occupied": 6.80, "cost_scale": 1.35},
        },
    },
    "max_capacity_shared_av_transit": {
        "label": "Max Capacity · Shared AV + Autonomous Transit + Off-Peak Freight",
        "short_label": "Max Shared + Off-Peak Freight",
        "description": "Full close-platoon + narrow-lane AV rules, 50% dynamic micro-shuttle pooling, autonomous rapid buses, 45% peak-to-night freight shifting, 17.5 h/day continuous fleet utilization.",
        "uses_new_rules": True,
        "h_art_base": 0.72,
        "h_exp_base": 0.65,
        "h_art_new": 0.40,
        "h_exp_new": 0.36,
        "curb_boost": 0.14,
        "narrow_lane_boost": 0.12,
        "v2i_sig_cut_base": 0.68,
        "v2i_rule_bonus": 0.10,
        "freight_offpeak_shift": 0.45,
        "deadhead_pct": 0.11,
        "av_active_hours_day": 17.5,
        "diurnal_spread_mult": 1.45,
        "bus_av_occ_boost": 0.25,
        "bus_av_pce_cut": 0.12,
        "av_mix": {
            "av_pod": {"share": 0.15, "pce": 0.70, "seat_cap": 2.0, "occ_occupied": 1.60, "cost_scale": 0.78},
            "av_sedan": {"share": 0.35, "pce": 0.90, "seat_cap": 4.0, "occ_occupied": 2.80, "cost_scale": 1.00},
            "av_shuttle": {"share": 0.50, "pce": 1.35, "seat_cap": 10.0, "occ_occupied": 7.80, "cost_scale": 1.35},
        },
    },
}

EV_TECH_PROFILES: dict[str, dict[str, Any]] = {
    "current_ev_av": {
        "label": "Current-Gen EV + AV Sensor Stack (450k km life, $52k)",
        "short_label": "Current EV",
        "capex_usd": {"new_york": 52000.0, "greater_london": 52000.0, "singapore": 68000.0},
        "life_km": 450000.0,
        "battery_swap_usd": 6500.0,
        "kwh_per_100km": 17.0,
        "maint_per_km": 0.055,
        "ops_per_km": 0.095,
        "base_ins_per_km": {"new_york": 0.14, "greater_london": 0.11, "singapore": 0.09},
        "ins_fixed_share": 0.60,
        "ins_crash_share": 0.40,
        "depot_tolls_per_km": {"new_york": 0.025, "greater_london": 0.025, "singapore": 0.040},
        "bus_cost_mult": 0.85,
    },
    "long_life_cheap_ev_av": {
        "label": "Long-Life Cheap EV Platform (850k km LFP/solid-state, $28k)",
        "short_label": "Long-Life Cheap EV",
        "capex_usd": {"new_york": 28000.0, "greater_london": 28000.0, "singapore": 40000.0},
        "life_km": 850000.0,
        "battery_swap_usd": 0.0,
        "kwh_per_100km": 13.5,
        "maint_per_km": 0.035,
        "ops_per_km": 0.060,
        "base_ins_per_km": {"new_york": 0.11, "greater_london": 0.09, "singapore": 0.075},
        "ins_fixed_share": 0.45,
        "ins_crash_share": 0.55,
        "depot_tolls_per_km": {"new_york": 0.018, "greater_london": 0.018, "singapore": 0.030},
        "bus_cost_mult": 0.68,
    },
}


def _compute_private_car_tco(cfg: dict[str, Any]) -> dict[str, float]:
    capex_dep = cfg["capex_usd"] / cfg["life_km"]
    finance = (0.5 * cfg["capex_usd"] * 0.05) / cfg["annual_km"]
    energy = cfg["fuel_per_km"]
    maint = cfg["maint_per_km"]
    insurance = cfg["ins_per_km"]
    parking_tolls = cfg["parking_tolls_per_km"]
    total = capex_dep + finance + energy + maint + insurance + parking_tolls
    return {
        "capex_dep": capex_dep,
        "finance": finance,
        "energy": energy,
        "maint": maint,
        "insurance": insurance,
        "parking_tolls": parking_tolls,
        "labor_ops": 0.0,
        "total": total,
    }


def _load_city_profiles(silo_dir: Path) -> dict[str, dict[str, Any]]:
    """Build baseline traffic, vehicle-mix, occupancy, and TCO profiles for the 3 cities."""
    # Query measured Greater London motorized vehicle mix from UK DfT AADF when present
    aadf_pq = silo_dir / "reality" / "exposure" / "uk_dft_aadf_exposure.parquet"
    lon_shares_measured = False
    lon_ct, lon_bus, lon_lgv, lon_hgv, lon_moto = 0.7298, 0.0275, 0.1711, 0.0326, 0.0390
    if aadf_pq.exists():
        con = duckdb.connect(database=":memory:")
        try:
            row = con.execute(
                f"""
                WITH latest AS (
                    SELECT cars_and_taxis, buses_and_coaches, lgvs, all_hgvs,
                           two_wheeled_motor_vehicles, all_motor_vehicles,
                           ROW_NUMBER() OVER (PARTITION BY count_point_id ORDER BY year DESC) AS rn
                    FROM '{aadf_pq.as_posix()}'
                    WHERE region_name = 'London' AND all_motor_vehicles > 0
                )
                SELECT
                    SUM(cars_and_taxis),
                    SUM(buses_and_coaches),
                    SUM(lgvs),
                    SUM(all_hgvs),
                    SUM(two_wheeled_motor_vehicles)
                FROM latest
                WHERE rn = 1
                """
            ).fetchone()
            if row and row[0] and sum(float(v or 0.0) for v in row) > 0:
                vals = [float(v or 0.0) for v in row]
                tot = sum(vals)
                lon_ct, lon_bus, lon_lgv, lon_hgv, lon_moto = [v / tot for v in vals]
                lon_shares_measured = True
        finally:
            con.close()

    return {
        "new_york": {
            "metro_id": "new_york",
            "display_name": "New York City",
            "region_label": "North America",
            "vehicle_mix_truth": "ESTIMATED_NYC_DOT_CRSS",
            "city_vc_scale": 1.02,
            "elec_usd_per_kwh": 0.14,
            "baseline_median_daily_pax_km": 24.0,
            "baseline_fleet_active_hours_day": 1.65,
            "private_car_annual_km": 15000.0,
            "private_car_tco": _compute_private_car_tco(
                {
                    "capex_usd": 42000.0,
                    "life_km": 240000.0,
                    "annual_km": 15000.0,
                    "fuel_per_km": 0.11,
                    "maint_per_km": 0.10,
                    "ins_per_km": 0.16,
                    "parking_tolls_per_km": 0.14,
                }
            ),
            "taxi_cost_per_veh_km": 2.40,
            "bus_cost_per_veh_km": 7.50,
            "moto_cost_per_veh_km": 0.28,
            "classes": {
                "private_car": {"share": 0.610, "pce": 1.05, "seat_cap": 4.5, "occ": 1.32, "is_pax": True},
                "taxi_fhv": {"share": 0.170, "pce": 1.00, "seat_cap": 4.0, "occ": 0.95, "is_pax": True},
                "bus": {"share": 0.032, "pce": 2.40, "seat_cap": 70.0, "occ": 28.0, "is_pax": True},
                "lgv": {"share": 0.118, "pce": 1.25, "seat_cap": 2.0, "occ": 1.20, "is_pax": False},
                "hgv": {"share": 0.045, "pce": 2.60, "seat_cap": 2.0, "occ": 1.05, "is_pax": False},
                "motorcycle": {"share": 0.025, "pce": 0.50, "seat_cap": 2.0, "occ": 1.08, "is_pax": True},
            },
        },
        "greater_london": {
            "metro_id": "greater_london",
            "display_name": "Greater London",
            "region_label": "Europe",
            "vehicle_mix_truth": "MEASURED_DFT_AADF" if lon_shares_measured else "ESTIMATED_DFT_FALLBACK",
            "city_vc_scale": 1.00,
            "elec_usd_per_kwh": 0.20,
            "baseline_median_daily_pax_km": 21.0,
            "baseline_fleet_active_hours_day": 1.45,
            "private_car_annual_km": 13000.0,
            "private_car_tco": _compute_private_car_tco(
                {
                    "capex_usd": 40000.0,
                    "life_km": 240000.0,
                    "annual_km": 13000.0,
                    "fuel_per_km": 0.16,
                    "maint_per_km": 0.10,
                    "ins_per_km": 0.12,
                    "parking_tolls_per_km": 0.15,
                }
            ),
            "taxi_cost_per_veh_km": 2.10,
            "bus_cost_per_veh_km": 6.20,
            "moto_cost_per_veh_km": 0.26,
            "classes": {
                "private_car": {"share": round(lon_ct * 0.86, 5), "pce": 1.00, "seat_cap": 4.2, "occ": 1.38, "is_pax": True},
                "taxi_fhv": {"share": round(lon_ct * 0.14, 5), "pce": 1.00, "seat_cap": 4.0, "occ": 1.00, "is_pax": True},
                "bus": {"share": round(lon_bus, 5), "pce": 2.50, "seat_cap": 80.0, "occ": 32.0, "is_pax": True},
                "lgv": {"share": round(lon_lgv, 5), "pce": 1.25, "seat_cap": 2.0, "occ": 1.20, "is_pax": False},
                "hgv": {"share": round(lon_hgv, 5), "pce": 2.50, "seat_cap": 2.0, "occ": 1.05, "is_pax": False},
                "motorcycle": {"share": round(lon_moto, 5), "pce": 0.50, "seat_cap": 2.0, "occ": 1.08, "is_pax": True},
            },
        },
        "singapore": {
            "metro_id": "singapore",
            "display_name": "Singapore",
            "region_label": "Asia-Pacific",
            "vehicle_mix_truth": "ESTIMATED_LTA_STATS",
            "city_vc_scale": 0.93,
            "elec_usd_per_kwh": 0.18,
            "baseline_median_daily_pax_km": 22.5,
            "baseline_fleet_active_hours_day": 1.55,
            "private_car_annual_km": 16000.0,
            "private_car_tco": _compute_private_car_tco(
                {
                    "capex_usd": 115000.0,  # Incl. COE + ARF ownership overhead
                    "life_km": 200000.0,
                    "annual_km": 16000.0,
                    "fuel_per_km": 0.18,
                    "maint_per_km": 0.09,
                    "ins_per_km": 0.10,
                    "parking_tolls_per_km": 0.22,
                }
            ),
            "taxi_cost_per_veh_km": 1.05,
            "bus_cost_per_veh_km": 4.20,
            "moto_cost_per_veh_km": 0.22,
            "classes": {
                "private_car": {"share": 0.560, "pce": 1.00, "seat_cap": 4.5, "occ": 1.45, "is_pax": True},
                "taxi_fhv": {"share": 0.140, "pce": 1.00, "seat_cap": 4.0, "occ": 1.10, "is_pax": True},
                "bus": {"share": 0.045, "pce": 2.50, "seat_cap": 85.0, "occ": 38.0, "is_pax": True},
                "lgv": {"share": 0.125, "pce": 1.25, "seat_cap": 2.0, "occ": 1.20, "is_pax": False},
                "hgv": {"share": 0.040, "pce": 2.50, "seat_cap": 2.0, "occ": 1.05, "is_pax": False},
                "motorcycle": {"share": 0.090, "pce": 0.50, "seat_cap": 2.0, "occ": 1.08, "is_pax": True},
            },
        },
    }


def _baseline_mix_metrics(profile: dict[str, Any]) -> dict[str, float]:
    cls = profile["classes"]
    tot_share = sum(v["share"] for v in cls.values())
    avg_pce = sum((v["share"] / tot_share) * v["pce"] for v in cls.values())
    avg_seat_cap = sum((v["share"] / tot_share) * v["seat_cap"] for v in cls.values())
    avg_occ_all = sum((v["share"] / tot_share) * v["occ"] for v in cls.values())

    pax_share = sum(v["share"] / tot_share for v in cls.values() if v["is_pax"])
    avg_occ_pax = sum((v["share"] / tot_share) * v["occ"] for v in cls.values() if v["is_pax"]) / max(pax_share, 1e-6)
    seat_load_pct = (avg_occ_all / max(avg_seat_cap, 1e-6)) * 100.0

    # Passenger cost per veh-km and per pax-km
    priv_tco = profile["private_car_tco"]["total"]
    pax_cost_num = (
        (cls["private_car"]["share"] / tot_share) * priv_tco
        + (cls["taxi_fhv"]["share"] / tot_share) * profile["taxi_cost_per_veh_km"]
        + (cls["bus"]["share"] / tot_share) * profile["bus_cost_per_veh_km"]
        + (cls["motorcycle"]["share"] / tot_share) * profile["moto_cost_per_veh_km"]
    )
    pax_occ_den = sum((v["share"] / tot_share) * v["occ"] for v in cls.values() if v["is_pax"])
    cost_per_pax_veh_km = pax_cost_num / max(pax_share, 1e-6)
    cost_per_pax_km = pax_cost_num / max(pax_occ_den, 1e-6)

    return {
        "avg_pce": avg_pce,
        "avg_seat_cap": avg_seat_cap,
        "avg_occ_all": avg_occ_all,
        "avg_occ_pax": avg_occ_pax,
        "pax_share": pax_share,
        "seat_load_pct": seat_load_pct,
        "cost_per_pax_veh_km": cost_per_pax_veh_km,
        "cost_per_pax_km": cost_per_pax_km,
    }


def _compute_scenario_mix(
    profile: dict[str, Any],
    p: float,
    regime: dict[str, Any],
) -> dict[str, Any]:
    """Compute blended traffic vehicle mix, PCE, seat capacity, and occupancy at penetration p."""
    cls = profile["classes"]
    tot_base = sum(v["share"] for v in cls.values())
    norm = {k: v["share"] / tot_base for k, v in cls.items()}

    light_pax = norm["private_car"] + norm["taxi_fhv"]
    human_priv = norm["private_car"] * (1.0 - p)
    human_taxi = norm["taxi_fhv"] * (1.0 - p)

    dh = regime["deadhead_pct"]
    av_mix_cfg = regime["av_mix"]
    av_pod_share = light_pax * p * av_mix_cfg["av_pod"]["share"]
    av_sedan_share = light_pax * p * av_mix_cfg["av_sedan"]["share"]
    av_shuttle_share = light_pax * p * av_mix_cfg["av_shuttle"]["share"]

    human_bus = norm["bus"] * (1.0 - p)
    av_bus = norm["bus"] * p
    av_bus_occ = cls["bus"]["occ"] * (1.0 + regime["bus_av_occ_boost"])
    av_bus_pce = cls["bus"]["pce"] * (1.0 - regime["bus_av_pce_cut"])

    freight_shift = regime["freight_offpeak_shift"] * p
    lgv_peak = norm["lgv"] * (1.0 - freight_shift)
    hgv_peak = norm["hgv"] * (1.0 - freight_shift)
    moto_peak = norm["motorcycle"]

    raw_components: dict[str, dict[str, Any]] = {
        "private_car": {
            "label": "Human Private Car",
            "share_raw": human_priv,
            "pce": cls["private_car"]["pce"],
            "seat_cap": cls["private_car"]["seat_cap"],
            "occ": cls["private_car"]["occ"],
            "is_pax": True,
            "is_av": False,
        },
        "taxi_fhv": {
            "label": "Human Taxi / FHV",
            "share_raw": human_taxi,
            "pce": cls["taxi_fhv"]["pce"],
            "seat_cap": cls["taxi_fhv"]["seat_cap"],
            "occ": cls["taxi_fhv"]["occ"],
            "is_pax": True,
            "is_av": False,
        },
        "av_pod": {
            "label": "AV Micro-Pod (2-seat)",
            "share_raw": av_pod_share,
            "pce": av_mix_cfg["av_pod"]["pce"],
            "seat_cap": av_mix_cfg["av_pod"]["seat_cap"],
            "occ": av_mix_cfg["av_pod"]["occ_occupied"] * (1.0 - dh),
            "occ_occupied": av_mix_cfg["av_pod"]["occ_occupied"],
            "cost_scale": av_mix_cfg["av_pod"]["cost_scale"],
            "is_pax": True,
            "is_av": True,
        },
        "av_sedan": {
            "label": "AV Sedan / Robo-Cab (4-seat)",
            "share_raw": av_sedan_share,
            "pce": av_mix_cfg["av_sedan"]["pce"],
            "seat_cap": av_mix_cfg["av_sedan"]["seat_cap"],
            "occ": av_mix_cfg["av_sedan"]["occ_occupied"] * (1.0 - dh),
            "occ_occupied": av_mix_cfg["av_sedan"]["occ_occupied"],
            "cost_scale": av_mix_cfg["av_sedan"]["cost_scale"],
            "is_pax": True,
            "is_av": True,
        },
        "av_shuttle": {
            "label": "AV Pooled Micro-Shuttle (8–10 seat)",
            "share_raw": av_shuttle_share,
            "pce": av_mix_cfg["av_shuttle"]["pce"],
            "seat_cap": av_mix_cfg["av_shuttle"]["seat_cap"],
            "occ": av_mix_cfg["av_shuttle"]["occ_occupied"] * (1.0 - dh),
            "occ_occupied": av_mix_cfg["av_shuttle"]["occ_occupied"],
            "cost_scale": av_mix_cfg["av_shuttle"]["cost_scale"],
            "is_pax": True,
            "is_av": True,
        },
        "bus": {
            "label": "Human Transit Bus",
            "share_raw": human_bus,
            "pce": cls["bus"]["pce"],
            "seat_cap": cls["bus"]["seat_cap"],
            "occ": cls["bus"]["occ"],
            "is_pax": True,
            "is_av": False,
        },
        "av_bus": {
            "label": "Autonomous Transit Bus",
            "share_raw": av_bus,
            "pce": av_bus_pce,
            "seat_cap": cls["bus"]["seat_cap"],
            "occ": av_bus_occ,
            "is_pax": True,
            "is_av": True,
        },
        "lgv": {
            "label": "Light Goods Van (LGV)",
            "share_raw": lgv_peak,
            "pce": cls["lgv"]["pce"],
            "seat_cap": cls["lgv"]["seat_cap"],
            "occ": cls["lgv"]["occ"],
            "is_pax": False,
            "is_av": False,
        },
        "hgv": {
            "label": "Heavy Goods Truck (HGV)",
            "share_raw": hgv_peak,
            "pce": cls["hgv"]["pce"],
            "seat_cap": cls["hgv"]["seat_cap"],
            "occ": cls["hgv"]["occ"],
            "is_pax": False,
            "is_av": False,
        },
        "motorcycle": {
            "label": "Motorcycle / 2-Wheeler",
            "share_raw": moto_peak,
            "pce": cls["motorcycle"]["pce"],
            "seat_cap": cls["motorcycle"]["seat_cap"],
            "occ": cls["motorcycle"]["occ"],
            "is_pax": True,
            "is_av": False,
        },
    }

    total_peak_rel = sum(c["share_raw"] for c in raw_components.values())
    for c in raw_components.values():
        c["share"] = c["share_raw"] / max(total_peak_rel, 1e-9)

    avg_pce = sum(c["share"] * c["pce"] for c in raw_components.values())
    avg_seat_cap = sum(c["share"] * c["seat_cap"] for c in raw_components.values())
    avg_occ_all = sum(c["share"] * c["occ"] for c in raw_components.values())
    pax_share = sum(c["share"] for c in raw_components.values() if c["is_pax"])
    avg_occ_pax = sum(c["share"] * c["occ"] for c in raw_components.values() if c["is_pax"]) / max(pax_share, 1e-9)

    light_av_sum = av_pod_share + av_sedan_share + av_shuttle_share
    light_av_occ_eff = (
        sum(
            raw_components[k]["share_raw"] * raw_components[k]["occ"]
            for k in ("av_pod", "av_sedan", "av_shuttle")
        )
        / max(light_av_sum, 1e-9)
        if light_av_sum > 0
        else 0.0
    )

    return {
        "components": raw_components,
        "total_peak_rel_vol": total_peak_rel,
        "freight_shifted_pct": round(freight_shift * 100.0, 1),
        "avg_pce": avg_pce,
        "avg_seat_cap": avg_seat_cap,
        "avg_occ_all": avg_occ_all,
        "avg_occ_pax": avg_occ_pax,
        "pax_share": pax_share,
        "seat_load_pct": (avg_occ_all / max(avg_seat_cap, 1e-6)) * 100.0,
        "light_av_occ_eff": light_av_occ_eff,
    }


def _compute_ev_sedan_tco(
    profile: dict[str, Any],
    ev_prof: dict[str, Any],
    av_annual_km: float,
    conflict_factor: float,
) -> dict[str, float]:
    """Itemized lifecycle TCO ($/veh-km) for a base 4-seat EV AV."""
    mid = profile["metro_id"]
    capex = ev_prof["capex_usd"][mid]
    life = ev_prof["life_km"]
    capex_dep = (capex + ev_prof["battery_swap_usd"]) / life
    finance = (0.5 * capex * 0.05) / max(av_annual_km, 1000.0)
    energy = (ev_prof["kwh_per_100km"] / 100.0) * profile["elec_usd_per_kwh"]
    maint = ev_prof["maint_per_km"]
    ins_mult = ev_prof["ins_fixed_share"] + ev_prof["ins_crash_share"] * conflict_factor
    insurance = ev_prof["base_ins_per_km"][mid] * ins_mult
    parking_tolls = ev_prof["depot_tolls_per_km"][mid]
    labor_ops = ev_prof["ops_per_km"]
    total = capex_dep + finance + energy + maint + insurance + parking_tolls + labor_ops
    return {
        "capex_dep": capex_dep,
        "finance": finance,
        "energy": energy,
        "maint": maint,
        "insurance": insurance,
        "parking_tolls": parking_tolls,
        "labor_ops": labor_ops,
        "total": total,
    }


def _compute_scenario_economics(
    profile: dict[str, Any],
    base_mix: dict[str, float],
    scen_mix: dict[str, Any],
    p: float,
    regime: dict[str, Any],
    ev_prof: dict[str, Any],
    scen_speed_kph: float,
    conflict_factor: float,
) -> dict[str, Any]:
    """Compute fleet active hours, EV TCO $/veh-km, $/pax-km, and same-dollar extraction."""
    if p == 0.0:
        base_tco = profile["private_car_tco"]
        return {
            "fleet_active_hours_day": profile["baseline_fleet_active_hours_day"],
            "av_annual_km": profile["private_car_annual_km"],
            "private_cars_replaced_per_av": 1.0,
            "pax_km_per_active_veh_day": round(
                profile["baseline_fleet_active_hours_day"] * scen_speed_kph * base_mix["avg_occ_pax"], 1
            ),
            "cost_per_pax_veh_km": base_mix["cost_per_pax_veh_km"],
            "cost_per_pax_km": base_mix["cost_per_pax_km"],
            "ev_sedan_tco": base_tco,
        }

    # Continuous movement under dynamic pricing vs legacy solo AV
    base_h = profile["baseline_fleet_active_hours_day"]
    av_h = regime["av_active_hours_day"]
    fleet_active_hours = base_h * (1.0 - p) + av_h * p

    # All-day average speed (off-peak speeds ~18% faster than peak corridor speed)
    av_daily_avg_speed = min(60.0, scen_speed_kph * 1.18)
    av_annual_km = float(np.clip(av_h * 365.0 * av_daily_avg_speed, 30000.0, 160000.0))

    sedan_tco = _compute_ev_sedan_tco(profile, ev_prof, av_annual_km, conflict_factor)
    comps = scen_mix["components"]
    priv_total = profile["private_car_tco"]["total"]
    av_bus_cost = profile["bus_cost_per_veh_km"] * ev_prof["bus_cost_mult"]

    pax_cost_num = (
        comps["private_car"]["share"] * priv_total
        + comps["taxi_fhv"]["share"] * profile["taxi_cost_per_veh_km"]
        + comps["av_pod"]["share"] * sedan_tco["total"] * comps["av_pod"]["cost_scale"]
        + comps["av_sedan"]["share"] * sedan_tco["total"] * comps["av_sedan"]["cost_scale"]
        + comps["av_shuttle"]["share"] * sedan_tco["total"] * comps["av_shuttle"]["cost_scale"]
        + comps["bus"]["share"] * profile["bus_cost_per_veh_km"]
        + comps["av_bus"]["share"] * av_bus_cost
        + comps["motorcycle"]["share"] * profile["moto_cost_per_veh_km"]
    )
    pax_occ_den = sum(c["share"] * c["occ"] for c in comps.values() if c["is_pax"])
    cost_per_pax_veh_km = pax_cost_num / max(scen_mix["pax_share"], 1e-9)
    cost_per_pax_km = pax_cost_num / max(pax_occ_den, 1e-9)

    base_car_occ = profile["classes"]["private_car"]["occ"]
    base_car_km = profile["private_car_annual_km"]
    light_av_occ = max(scen_mix["light_av_occ_eff"], 0.1)
    cars_replaced = (av_annual_km * light_av_occ) / max(base_car_km * base_car_occ, 1.0)
    pax_km_day = av_h * av_daily_avg_speed * light_av_occ

    return {
        "fleet_active_hours_day": fleet_active_hours,
        "av_annual_km": av_annual_km,
        "private_cars_replaced_per_av": cars_replaced,
        "pax_km_per_active_veh_day": pax_km_day,
        "cost_per_pax_veh_km": cost_per_pax_veh_km,
        "cost_per_pax_km": cost_per_pax_km,
        "ev_sedan_tco": sedan_tco,
    }


def _format_tco_breakdown(
    profile: dict[str, Any],
    ev_prof_label: str,
    tco_dict: dict[str, float],
    cost_per_pax_km: float,
    occ_eff: float,
) -> dict[str, Any]:
    return {
        "label": ev_prof_label,
        "capex_dep_usd_km": round(tco_dict["capex_dep"], 4),
        "finance_usd_km": round(tco_dict["finance"], 4),
        "energy_usd_km": round(tco_dict["energy"], 4),
        "maint_usd_km": round(tco_dict["maint"], 4),
        "insurance_usd_km": round(tco_dict["insurance"], 4),
        "parking_tolls_usd_km": round(tco_dict["parking_tolls"], 4),
        "labor_ops_usd_km": round(tco_dict["labor_ops"], 4),
        "total_veh_km_usd": round(tco_dict["total"], 4),
        "effective_occ_pax": round(occ_eff, 2),
        "blended_fleet_cost_per_pax_km_usd": round(cost_per_pax_km, 4),
        "pax_km_per_100_usd": round(100.0 / max(cost_per_pax_km, 1e-4), 1),
    }


def run_urban_av_sim_v2(
    metros: tuple[str, ...] = DEFAULT_METROS,
    silo_dir: Path | None = None,
    main_dir: Path | None = None,
) -> dict[str, Any]:
    """Run deterministic UrbanAVSim v2 scenario sweep across canonical Gate G3 Metro Packs."""
    if len(metros) > 3:
        raise ValueError("Constitution Art. 5 WIP cap violated: MAX_ACTIVE_REGIONS = 3")
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir
    if main_dir is None:
        main_dir = get_project_main_dir()

    city_profiles = _load_city_profiles(silo_dir)
    con = duckdb.connect(database=":memory:")
    scenario_rows: list[dict[str, Any]] = []
    metro_summaries: list[dict[str, Any]] = []
    top_corridor_impacts: dict[str, list[dict[str, Any]]] = {}
    vehicle_mix_comparisons: dict[str, dict[str, Any]] = {}
    tco_breakdowns: dict[str, list[dict[str, Any]]] = {}

    try:
        for metro_id in metros:
            if metro_id not in city_profiles:
                raise ValueError(f"No vehicle-mix profile defined for '{metro_id}'")
            profile = city_profiles[metro_id]
            base_mix = _baseline_mix_metrics(profile)

            m_dir = silo_dir / "metros" / metro_id
            corr_pq = m_dir / "corridors.parquet"
            man_p = m_dir / "manifest.json"
            if not corr_pq.exists() or not man_p.exists():
                raise FileNotFoundError(f"Metro Pack missing for '{metro_id}' (run metro_packs.py first)")
            m_man = json.loads(man_p.read_text(encoding="utf-8"))

            tbl = con.sql(
                f"""
                SELECT corridor_name, primary_class, total_km, avg_lanes, free_flow_kph,
                       maxspeed_measured_pct, lanes_measured_pct, est_signals_per_km,
                       bus_lane_pct, cycleway_pct, snapped_crashes, snapped_ksi_or_fatal,
                       signal_crashes, crashes_per_km, avg_measured_aadt, exposure_truth
                FROM '{corr_pq.as_posix()}'
                WHERE total_km >= 0.8 AND free_flow_kph > 0
                """
            ).to_arrow_table()

            n_corr = tbl.num_rows
            if n_corr == 0:
                continue

            names = tbl["corridor_name"].to_pylist()
            classes = tbl["primary_class"].to_pylist()
            km = tbl["total_km"].to_numpy(zero_copy_only=False).astype(np.float64)
            lanes = np.clip(tbl["avg_lanes"].to_numpy(zero_copy_only=False).astype(np.float64), 1.0, 8.0)
            v_free = np.clip(tbl["free_flow_kph"].to_numpy(zero_copy_only=False).astype(np.float64), 15.0, 120.0)
            sig_per_km = np.clip(tbl["est_signals_per_km"].to_numpy(zero_copy_only=False).astype(np.float64), 0.0, 12.0)
            crashes = tbl["snapped_crashes"].to_numpy(zero_copy_only=False).astype(np.float64)
            ksi = tbl["snapped_ksi_or_fatal"].to_numpy(zero_copy_only=False).astype(np.float64)
            sig_crashes = tbl["signal_crashes"].to_numpy(zero_copy_only=False).astype(np.float64)
            ms_meas_pct = tbl["maxspeed_measured_pct"].to_numpy(zero_copy_only=False).astype(np.float64)
            ln_meas_pct = tbl["lanes_measured_pct"].to_numpy(zero_copy_only=False).astype(np.float64)
            aadt_raw = tbl["avg_measured_aadt"].to_pylist()

            # Baseline road capacity in PCU/h, veh/h, and pax/h
            base_pcu_cap = np.array(
                [CLASS_BASE_CAP_PER_LANE.get(c, 800.0) for c in classes], dtype=np.float64
            ) * lanes
            default_vc = np.clip(
                np.array([CLASS_DEFAULT_VC.get(c, 0.75) for c in classes], dtype=np.float64) * profile["city_vc_scale"],
                0.35,
                1.05,
            )
            is_arterial = np.array([c in ("primary", "secondary", "tertiary") for c in classes], dtype=bool)

            has_meas_aadt = np.array([v is not None and float(v) > 0 for v in aadt_raw], dtype=bool)
            aadt_arr = np.array(
                [float(v) if (v is not None and float(v) > 0) else 0.0 for v in aadt_raw], dtype=np.float64
            )
            meas_peak_pcu = aadt_arr * 0.085 * 0.55 * base_mix["avg_pce"]
            base_pcu_vol = np.where(
                has_meas_aadt,
                np.clip(meas_peak_pcu, base_pcu_cap * 0.25, base_pcu_cap * 1.18),
                base_pcu_cap * default_vc,
            )
            base_vc = base_pcu_vol / np.maximum(base_pcu_cap, 100.0)

            base_veh_cap = base_pcu_cap / base_mix["avg_pce"]
            base_pax_cap = base_veh_cap * base_mix["avg_occ_all"]
            base_peak_pax_km_cap_m = float(np.sum(base_pax_cap * km)) / 1e6
            base_peak_veh_km_cap_m = float(np.sum(base_veh_cap * km)) / 1e6
            base_pax_km_demand_m = float(np.sum((base_pcu_vol / base_mix["avg_pce"]) * base_mix["avg_occ_all"] * km)) / 1e6

            # Baseline travel time per km (seconds/km): BPR + signal delay
            t_free_s_km = 3600.0 / v_free
            alpha_bpr, beta_bpr = 0.35, 3.0
            base_sig_delay_s_km = np.where(is_arterial, sig_per_km * 16.0, sig_per_km * 4.0)
            base_t_s_km = t_free_s_km * (1.0 + alpha_bpr * (base_vc**beta_bpr)) + base_sig_delay_s_km
            base_speed_kph = 3600.0 / base_t_s_km

            tot_km = float(np.sum(km))
            w = km / max(tot_km, 1e-6)
            base_mean_speed = float(np.sum(w * base_speed_kph))
            base_mean_t = float(np.sum(w * base_t_s_km))
            base_mean_sig_delay = float(np.sum(w * base_sig_delay_s_km))
            base_tot_crashes = int(np.sum(crashes))
            base_tot_ksi = int(np.sum(ksi))
            base_sig_crash_share = float(np.sum(sig_crashes) / max(np.sum(crashes), 1.0)) if base_tot_crashes > 0 else 0.0

            corridor_50_adapt_speed: np.ndarray | None = None
            corridor_90_new_speed: np.ndarray | None = None
            corridor_90_pax_mult: np.ndarray | None = None
            corridor_90_conflict_cut: np.ndarray | None = None

            tco_90_current: dict[str, Any] | None = None
            tco_90_long_life: dict[str, Any] | None = None

            for regime_id, regime in TRAFFIC_REGIMES.items():
                for p in AV_PENETRATIONS:
                    scen_mix = _compute_scenario_mix(profile, p, regime)

                    if p == 0.0:
                        platoon_cap_mult = np.ones(n_corr, dtype=np.float64)
                        curb_mult = np.ones(n_corr, dtype=np.float64)
                        narrow_mult = np.ones(n_corr, dtype=np.float64)
                        v2i_delay_cut = 0.0
                        human_turbulence = 1.0
                        rule_act = 0.0
                    else:
                        rule_act = (
                            float(np.clip((p - 0.45) / 0.45, 0.0, 1.0))
                            if regime["uses_new_rules"]
                            else 0.0
                        )
                        # Explicit 10% residual human-mix friction penalty at p=0.90 vs p=1.00
                        human_turbulence = 1.0 - 0.16 * (1.0 - p) if regime["uses_new_rules"] else 1.0
                        h_art = (1.0 - rule_act) * regime["h_art_base"] + rule_act * regime["h_art_new"]
                        h_exp = (1.0 - rule_act) * regime["h_exp_base"] + rule_act * regime["h_exp_new"]
                        h_link = np.where(is_arterial, h_art, h_exp)
                        platoon_cap_mult = (1.0 / (1.0 - (p**2) * (1.0 - h_link))) * human_turbulence
                        curb_mult = np.where(is_arterial, 1.0 + regime["curb_boost"], 1.0)
                        narrow_mult = 1.0 + regime["narrow_lane_boost"] * rule_act * p
                        v2i_delay_cut = min(
                            0.80,
                            (regime["v2i_sig_cut_base"] * (p**2) + regime["v2i_rule_bonus"] * rule_act)
                            * human_turbulence,
                        )

                    eff_pcu_cap = base_pcu_cap * platoon_cap_mult * curb_mult * narrow_mult
                    scen_veh_cap = eff_pcu_cap / scen_mix["avg_pce"]
                    scen_pax_cap = scen_veh_cap * scen_mix["avg_occ_all"]

                    scen_peak_pax_km_cap_m = float(np.sum(scen_pax_cap * km)) / 1e6
                    scen_peak_veh_km_cap_m = float(np.sum(scen_veh_cap * km)) / 1e6
                    road_pcu_cap_gain_pct = (float(np.sum(w * (eff_pcu_cap / base_pcu_cap))) - 1.0) * 100.0
                    veh_cap_mult = scen_peak_veh_km_cap_m / max(base_peak_veh_km_cap_m, 1e-6)
                    pax_cap_mult = scen_peak_pax_km_cap_m / max(base_peak_pax_km_cap_m, 1e-6)

                    # Fewer vehicles needed to carry baseline passenger demand
                    vehicles_needed_ratio = (
                        (base_mix["avg_occ_pax"] / max(scen_mix["avg_occ_pax"], 1e-6))
                        * scen_mix["total_peak_rel_vol"]
                    )
                    vehicles_needed_delta_pct = (vehicles_needed_ratio - 1.0) * 100.0

                    # Peak PCU volume required for baseline demand under shifted mix & occupancy
                    scen_sig_delay = base_sig_delay_s_km * (1.0 - v2i_delay_cut)
                    vol_scale = (
                        (base_mix["avg_occ_pax"] / max(scen_mix["avg_occ_pax"], 1e-6))
                        * (scen_mix["avg_pce"] / base_mix["avg_pce"])
                        * scen_mix["total_peak_rel_vol"]
                    )
                    scen_pcu_vol_1 = base_pcu_vol * vol_scale
                    vc_1 = scen_pcu_vol_1 / np.maximum(eff_pcu_cap, 100.0)
                    t_1 = t_free_s_km * (1.0 + alpha_bpr * (vc_1**beta_bpr)) + scen_sig_delay

                    # Induced demand rebound (-0.20) when dynamic pricing is off;
                    # when dynamic pricing is active, pricing regulates peak V/C toward smooth flow
                    time_ratio_1 = np.clip(t_1 / np.maximum(base_t_s_km, 1.0), 0.35, 1.50)
                    rebound_mult = (
                        np.where(time_ratio_1 < 1.0, time_ratio_1 ** (-0.20), 1.0)
                        if not regime["uses_new_rules"]
                        else np.where(time_ratio_1 < 1.0, time_ratio_1 ** (-0.12), 1.0)
                    )
                    scen_pcu_vol = scen_pcu_vol_1 * rebound_mult
                    vc_final = scen_pcu_vol / np.maximum(eff_pcu_cap, 100.0)
                    scen_t_s_km = t_free_s_km * (1.0 + alpha_bpr * (vc_final**beta_bpr)) + scen_sig_delay
                    scen_speed_kph = 3600.0 / scen_t_s_km

                    mean_spd = float(np.sum(w * scen_speed_kph))
                    mean_t = float(np.sum(w * scen_t_s_km))
                    mean_vc = float(np.sum(w * vc_final))
                    speed_gain_pct = ((mean_spd - base_mean_speed) / max(base_mean_speed, 0.1)) * 100.0
                    sig_delay_cut_pct = (
                        (base_mean_sig_delay - float(np.sum(w * scen_sig_delay)))
                        / max(base_mean_sig_delay, 0.01)
                    ) * 100.0
                    vkt_rebound_pct = (float(np.sum(w * rebound_mult)) - 1.0) * 100.0

                    # Anchored conflict factor (applied to MEASURED Layer-1 crashes where available)
                    sig_share_c = (
                        np.where(crashes > 0, sig_crashes / np.maximum(crashes, 1.0), 0.25)
                        if base_tot_crashes > 0
                        else np.full(n_corr, 0.25)
                    )
                    av_compliance_cut = p * (0.48 * sig_share_c + 0.28 * (1.0 - sig_share_c))
                    curb_conflict_cut = np.where(is_arterial & (regime["curb_boost"] > 0) & (p > 0), 0.08, 0.0)
                    net_conflict_vec = (1.0 - av_compliance_cut) * (1.0 - curb_conflict_cut) * rebound_mult
                    if base_tot_crashes > 0:
                        conflict_factor_scalar = float(np.sum(crashes * net_conflict_vec) / max(base_tot_crashes, 1.0))
                    else:
                        conflict_factor_scalar = float(np.sum(w * net_conflict_vec))
                    conflict_delta_pct = (conflict_factor_scalar - 1.0) * 100.0

                    if p == 0.60 and regime_id == "adaptive_v2i_curb_pricing":
                        corridor_50_adapt_speed = scen_speed_kph
                    if p == PRACTICAL_FULL_AV_PEN and regime_id == "new_av_rules_close_platoon":
                        corridor_90_new_speed = scen_speed_kph
                        corridor_90_pax_mult = scen_pax_cap / np.maximum(base_pax_cap, 1e-6)
                        corridor_90_conflict_cut = (1.0 - net_conflict_vec) * 100.0

                    # Daily network capacity headroom including dynamic pricing diurnal spread
                    diurnal_mult = 1.0 if p == 0.0 else (1.0 + (regime["diurnal_spread_mult"] - 1.0) * p)
                    daily_network_headroom_mult = pax_cap_mult * diurnal_mult

                    for ev_id, ev_prof in EV_TECH_PROFILES.items():
                        econ = _compute_scenario_economics(
                            profile=profile,
                            base_mix=base_mix,
                            scen_mix=scen_mix,
                            p=p,
                            regime=regime,
                            ev_prof=ev_prof,
                            scen_speed_kph=mean_spd,
                            conflict_factor=conflict_factor_scalar,
                        )

                        cost_per_veh_km = econ["cost_per_pax_veh_km"]
                        cost_per_pax_km = econ["cost_per_pax_km"]
                        veh_km_cost_cut_pct = (1.0 - cost_per_veh_km / max(base_mix["cost_per_pax_veh_km"], 1e-6)) * 100.0
                        pax_km_cost_cut_pct = (1.0 - cost_per_pax_km / max(base_mix["cost_per_pax_km"], 1e-6)) * 100.0

                        same_dollar_mult = base_mix["cost_per_pax_km"] / max(cost_per_pax_km, 1e-6)
                        same_dollar_absorbable_mult = min(same_dollar_mult, daily_network_headroom_mult)
                        base_pax_km_per_100 = 100.0 / max(base_mix["cost_per_pax_km"], 1e-6)
                        scen_pax_km_per_100 = 100.0 / max(cost_per_pax_km, 1e-6)

                        # Median daily person-km increase under lower generalized cost + faster trips,
                        # constrained by physical daily road + dynamic-pricing network headroom
                        cost_ratio = max(cost_per_pax_km / max(base_mix["cost_per_pax_km"], 1e-6), 0.10)
                        time_ratio = max(mean_t / max(base_mean_t, 1.0), 0.35)
                        if p == 0.0:
                            median_pax_km_mult = 1.0
                        else:
                            unconstrained_mult = (cost_ratio ** (-0.45)) * (time_ratio ** (-0.20))
                            median_pax_km_mult = min(unconstrained_mult, daily_network_headroom_mult)
                        base_median_pax_km = profile["baseline_median_daily_pax_km"]
                        scen_median_pax_km = base_median_pax_km * median_pax_km_mult
                        median_pax_km_gain_pct = (median_pax_km_mult - 1.0) * 100.0

                        if p == PRACTICAL_FULL_AV_PEN and regime_id == "new_av_rules_close_platoon":
                            if ev_id == "current_ev_av":
                                tco_90_current = _format_tco_breakdown(
                                    profile,
                                    "Current-Gen EV AV (90% New Rules)",
                                    econ["ev_sedan_tco"],
                                    cost_per_pax_km,
                                    scen_mix["avg_occ_pax"],
                                )
                            elif ev_id == "long_life_cheap_ev_av":
                                tco_90_long_life = _format_tco_breakdown(
                                    profile,
                                    "Long-Life Cheap EV AV (90% New Rules)",
                                    econ["ev_sedan_tco"],
                                    cost_per_pax_km,
                                    scen_mix["avg_occ_pax"],
                                )

                        scenario_rows.append(
                            {
                                "metro_id": metro_id,
                                "city_name": profile["display_name"],
                                "region_label": profile["region_label"],
                                "av_penetration_pct": int(round(p * 100)),
                                "is_practical_full_av": p == PRACTICAL_FULL_AV_PEN,
                                "is_theoretical_ceiling": p == 1.00,
                                "traffic_regime": regime_id,
                                "traffic_regime_label": regime["short_label"],
                                "ev_tech_profile": ev_id,
                                "ev_tech_label": ev_prof["short_label"],
                                "avg_pce_per_veh": round(scen_mix["avg_pce"], 3),
                                "avg_seat_capacity": round(scen_mix["avg_seat_cap"], 2),
                                "avg_occupancy_all_veh": round(scen_mix["avg_occ_all"], 2),
                                "avg_occupancy_passenger_veh": round(scen_mix["avg_occ_pax"], 2),
                                "seat_load_factor_pct": round(scen_mix["seat_load_pct"], 1),
                                "freight_shifted_offpeak_pct": scen_mix["freight_shifted_pct"],
                                "road_pcu_capacity_gain_pct": round(road_pcu_cap_gain_pct, 2),
                                "vehicle_capacity_multiplier": round(veh_cap_mult, 3),
                                "person_capacity_multiplier": round(pax_cap_mult, 3),
                                "daily_network_headroom_multiplier": round(daily_network_headroom_mult, 3),
                                "baseline_peak_pax_km_cap_m": round(base_peak_pax_km_cap_m, 2),
                                "scenario_peak_pax_km_cap_m": round(scen_peak_pax_km_cap_m, 2),
                                "vehicles_needed_for_baseline_demand_ratio": round(vehicles_needed_ratio, 3),
                                "vehicles_needed_delta_pct": round(vehicles_needed_delta_pct, 1),
                                "baseline_speed_kph": round(base_mean_speed, 2),
                                "scenario_speed_kph": round(mean_spd, 2),
                                "speed_gain_pct": round(speed_gain_pct, 2),
                                "mean_vc_ratio": round(mean_vc, 3),
                                "signal_delay_cut_pct": round(sig_delay_cut_pct, 2),
                                "induced_vkt_rebound_pct": round(vkt_rebound_pct, 2),
                                "anchored_conflict_delta_pct": round(conflict_delta_pct, 2),
                                "fleet_active_hours_per_day": round(econ["fleet_active_hours_day"], 2),
                                "av_annual_km": round(econ["av_annual_km"], 0),
                                "private_cars_replaced_per_av": round(econ["private_cars_replaced_per_av"], 2),
                                "pax_km_per_active_veh_day": round(econ["pax_km_per_active_veh_day"], 1),
                                "baseline_cost_per_veh_km_usd": round(base_mix["cost_per_pax_veh_km"], 3),
                                "scenario_cost_per_veh_km_usd": round(cost_per_veh_km, 3),
                                "veh_km_cost_cut_pct": round(veh_km_cost_cut_pct, 1),
                                "baseline_cost_per_pax_km_usd": round(base_mix["cost_per_pax_km"], 4),
                                "scenario_cost_per_pax_km_usd": round(cost_per_pax_km, 4),
                                "pax_km_cost_cut_pct": round(pax_km_cost_cut_pct, 1),
                                "same_dollar_person_km_multiplier": round(same_dollar_mult, 2),
                                "same_dollar_physically_absorbable_multiplier": round(same_dollar_absorbable_mult, 2),
                                "baseline_pax_km_per_100_usd": round(base_pax_km_per_100, 1),
                                "scenario_pax_km_per_100_usd": round(scen_pax_km_per_100, 1),
                                "baseline_median_daily_pax_km": round(base_median_pax_km, 2),
                                "scenario_median_daily_pax_km": round(scen_median_pax_km, 2),
                                "median_person_km_gain_pct": round(median_pax_km_gain_pct, 1),
                                "baseline_truth": f"MEASURED_GEOMETRY + {profile['vehicle_mix_truth']}",
                                "scenario_lever_truth": "ASSUMED",
                            }
                        )

            # Vehicle mix comparison table (0% baseline vs 90% practical new-rules AV)
            mix0 = _compute_scenario_mix(profile, 0.0, TRAFFIC_REGIMES["new_av_rules_close_platoon"])
            mix90 = _compute_scenario_mix(
                profile, PRACTICAL_FULL_AV_PEN, TRAFFIC_REGIMES["new_av_rules_close_platoon"]
            )
            mix_rows = []
            for key, comp0 in mix0["components"].items():
                comp90 = mix90["components"][key]
                if comp0["share"] < 0.0005 and comp90["share"] < 0.0005:
                    continue
                mix_rows.append(
                    {
                        "vehicle_class": key,
                        "label": comp0["label"],
                        "baseline_share_pct": round(comp0["share"] * 100.0, 2),
                        "av90_share_pct": round(comp90["share"] * 100.0, 2),
                        "pce": round(comp90["pce"], 2),
                        "seat_capacity": round(comp90["seat_cap"], 1),
                        "baseline_occ": round(comp0["occ"], 2),
                        "av90_occ": round(comp90["occ"], 2),
                        "truth_tag": profile["vehicle_mix_truth"] if not comp0["is_av"] else "ASSUMED_AV_REGIME",
                    }
                )
            vehicle_mix_comparisons[metro_id] = {
                "city_name": profile["display_name"],
                "vehicle_mix_truth": profile["vehicle_mix_truth"],
                "baseline_avg_pce": round(mix0["avg_pce"], 3),
                "av90_avg_pce": round(mix90["avg_pce"], 3),
                "baseline_avg_occ_pax": round(mix0["avg_occ_pax"], 2),
                "av90_avg_occ_pax": round(mix90["avg_occ_pax"], 2),
                "classes": mix_rows,
            }

            # TCO comparison ledger for this city
            tco_list = [
                _format_tco_breakdown(
                    profile,
                    "Baseline Private Car / Mixed Fleet (0% AV)",
                    profile["private_car_tco"],
                    base_mix["cost_per_pax_km"],
                    base_mix["avg_occ_pax"],
                )
            ]
            if tco_90_current is not None:
                tco_list.append(tco_90_current)
            if tco_90_long_life is not None:
                tco_list.append(tco_90_long_life)
            tco_breakdowns[metro_id] = tco_list

            # Top 10 corridors (by crashes if measured, else by total_km * avg_lanes capacity importance)
            if base_tot_crashes > 0:
                top_idx = np.argsort(-crashes)[:10]
            else:
                top_idx = np.argsort(-(km * lanes))[:10]

            corr_list: list[dict[str, Any]] = []
            for idx in top_idx.tolist():
                corr_list.append(
                    {
                        "corridor_name": names[idx],
                        "primary_class": classes[idx],
                        "total_km": round(float(km[idx]), 2),
                        "avg_lanes": round(float(lanes[idx]), 1),
                        "free_flow_kph": round(float(v_free[idx]), 1),
                        "signals_per_km": round(float(sig_per_km[idx]), 2),
                        "snapped_crashes": int(crashes[idx]),
                        "snapped_ksi_or_fatal": int(ksi[idx]),
                        "baseline_peak_speed_kph": round(float(base_speed_kph[idx]), 2),
                        "scen_60pct_adaptive_speed_kph": (
                            round(float(corridor_50_adapt_speed[idx]), 2)
                            if corridor_50_adapt_speed is not None
                            else None
                        ),
                        "scen_90pct_new_rules_speed_kph": (
                            round(float(corridor_90_new_speed[idx]), 2)
                            if corridor_90_new_speed is not None
                            else None
                        ),
                        "scen_90pct_pax_capacity_mult": (
                            round(float(corridor_90_pax_mult[idx]), 2)
                            if corridor_90_pax_mult is not None
                            else None
                        ),
                        "scen_90pct_conflict_cut_pct": (
                            round(float(corridor_90_conflict_cut[idx]), 1)
                            if corridor_90_conflict_cut is not None
                            else None
                        ),
                        "exposure_truth": "MEASURED" if has_meas_aadt[idx] else "ESTIMATED_PROXY",
                    }
                )
            top_corridor_impacts[metro_id] = corr_list

            def _find_scen(pen_pct: int, reg: str, ev: str) -> dict[str, Any] | None:
                for sr in scenario_rows:
                    if (
                        sr["metro_id"] == metro_id
                        and sr["av_penetration_pct"] == pen_pct
                        and sr["traffic_regime"] == reg
                        and sr["ev_tech_profile"] == ev
                    ):
                        return sr
                return None

            s0 = _find_scen(0, "new_av_rules_close_platoon", "long_life_cheap_ev_av")
            s90_legacy = _find_scen(90, "legacy_rules_solo_av", "current_ev_av")
            s90_new_curr = _find_scen(90, "new_av_rules_close_platoon", "current_ev_av")
            s90_new_long = _find_scen(90, "new_av_rules_close_platoon", "long_life_cheap_ev_av")
            s90_max_long = _find_scen(90, "max_capacity_shared_av_transit", "long_life_cheap_ev_av")
            s100_new_long = _find_scen(100, "new_av_rules_close_platoon", "long_life_cheap_ev_av")

            human_friction_gap_pct = (
                round(
                    (
                        (s100_new_long["person_capacity_multiplier"] - s90_new_long["person_capacity_multiplier"])
                        / max(s100_new_long["person_capacity_multiplier"], 1e-6)
                    )
                    * 100.0,
                    1,
                )
                if s90_new_long and s100_new_long
                else None
            )

            metro_summaries.append(
                {
                    "metro_id": metro_id,
                    "city_name": profile["display_name"],
                    "region_label": profile["region_label"],
                    "corridor_count": int(n_corr),
                    "corridor_total_km": round(tot_km, 1),
                    "corridors_with_measured_aadt": int(np.sum(has_meas_aadt)),
                    "exposure_truth": m_man.get("exposure_truth", "ESTIMATED_PROXY"),
                    "vehicle_mix_truth": profile["vehicle_mix_truth"],
                    "corridor_maxspeed_measured_pct": round(float(np.sum(w * ms_meas_pct)), 1),
                    "corridor_lanes_measured_pct": round(float(np.sum(w * ln_meas_pct)), 1),
                    "baseline_snapped_crashes": base_tot_crashes,
                    "baseline_snapped_ksi": base_tot_ksi,
                    "signal_crash_share_pct": round(base_sig_crash_share * 100.0, 1),
                    "baseline_peak_speed_kph": round(base_mean_speed, 2),
                    "baseline_peak_pax_km_cap_m": round(base_peak_pax_km_cap_m, 2),
                    "baseline_peak_pax_km_demand_m": round(base_pax_km_demand_m, 2),
                    "human_friction_cap_gap_90_vs_100_pct": human_friction_gap_pct,
                    "scen_0_baseline": s0,
                    "scen_90_legacy_solo_current_ev": s90_legacy,
                    "scen_90_new_rules_current_ev": s90_new_curr,
                    "scen_90_new_rules_long_life_ev": s90_new_long,
                    "scen_90_max_shared_long_life_ev": s90_max_long,
                    "scen_100_new_rules_long_life_ev": s100_new_long,
                }
            )
    finally:
        con.close()

    # Write heavy Parquet & full results to Tier-0 silo (${MARGADATA_DIR}/lenses/urban_av_sim_v2/)
    out_data_dir = silo_dir / "lenses" / LENS_ID
    out_data_dir.mkdir(parents=True, exist_ok=True)
    scen_pq = out_data_dir / "scenarios.parquet"
    tmp_pq = out_data_dir / ".scenarios.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(scenario_rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(scen_pq)

    results = {
        "lens_id": LENS_ID,
        "title": "UrbanAVSim v2 — 3-City Traffic Mix, Practical 90% AV Capacity & EV Lifecycle Solver",
        "gate": "G3",
        "wip_slot": "1 / 2",
        "practical_full_av_penetration_pct": int(round(PRACTICAL_FULL_AV_PEN * 100)),
        "disclaimer": (
            "Research & open geospatial benchmarking only. Road geometry, lane counts, speed limits, and "
            "London DfT AADF vehicle mix / NYC DOT counts are MEASURED from Layer-0/1 Metro Packs; "
            "Singapore LTA / NYC fleet occupancies, AV close-following headways, 90% practical ceiling "
            "(10% residual human friction), dynamic pricing utilization, and EV TCO curves are tagged ASSUMED/ESTIMATED."
        ),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "metros_evaluated": list(metros),
        "scenario_count": len(scenario_rows),
        "regimes": [
            {"id": rid, "label": r["label"], "short_label": r["short_label"], "description": r["description"]}
            for rid, r in TRAFFIC_REGIMES.items()
        ],
        "ev_tech_profiles": [
            {"id": eid, "label": ep["label"], "short_label": ep["short_label"], "life_km": ep["life_km"]}
            for eid, ep in EV_TECH_PROFILES.items()
        ],
        "metro_summaries": metro_summaries,
        "vehicle_mix_comparisons": vehicle_mix_comparisons,
        "tco_breakdowns": tco_breakdowns,
        "scenarios": scenario_rows,
        "top_corridor_impacts": top_corridor_impacts,
    }
    results_p = out_data_dir / "results.json"
    results_p.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    # Write lightweight declarative manifest in main/lenses/urban_av_sim_v2/manifest.json (zero data in git)
    lens_repo_dir = main_dir / "lenses" / LENS_ID
    lens_repo_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "lens_id": LENS_ID,
        "title": "UrbanAVSim v2 — 3-City Traffic Mix, Practical 90% AV Capacity & EV Lifecycle Solver",
        "gate": "G3",
        "status": "active",
        "wip_slot": 1,
        "metros": list(metros),
        "scenario_count": len(scenario_rows),
        "practical_full_av_penetration_pct": int(round(PRACTICAL_FULL_AV_PEN * 100)),
        "truth_tags": [
            "MEASURED (Layer-0 OSM geometry & London DfT AADF / NYC DOT counts)",
            "ESTIMATED (baseline city occupancy & Singapore/NYC vehicle mix)",
            "ASSUMED (90% practical AV cap, close-platoon rules, dynamic pricing & EV TCO)",
        ],
        "results_path": str(results_p),
        "scenarios_parquet": str(scen_pq),
        "built_at": results["generated_at"],
    }
    (lens_repo_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return results
