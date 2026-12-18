"""Gate G3 Intelligence Lens #1: UrbanAVSim v2 (Corridor & AV Counterfactual Solver).

Consumes canonical Layer-0/1 Metro Packs (`${MARGADATA_DIR}/metros/<id>/corridors.parquet`)
without forking OSM spines (Constitution Art. 1).

Deterministic physics & counterfactual structure (zero LLM calls, Art. 7):
  - Baseline road geometry & conflict intensity (`MEASURED` from Layer-0/1 Metro Pack):
      * corridor length `total_km`, `avg_lanes`, `free_flow_kph`, `est_signals_per_km`,
        `snapped_crashes`, `snapped_ksi_or_fatal`, `signal_crashes`, `avg_measured_aadt`
  - Peak-hour link impedance & signalized intersection delay:
      * BPR volume-delay function: `t_link = t_free * (1 + alpha * (V / C)^beta)`
      * Signal delay per km: `d_sig = signals_per_km * base_sig_delay_s * (1 - v2i_cut)`
  - Explicitly badged `ASSUMED` policy levers (Art. 2):
      * `av_penetration` p in {0.00, 0.25, 0.50, 0.75, 1.00}
      * `av_headway_profile` in {cautious: 1.00, balanced: 0.80, platooned: 0.65}
        with nonlinear p^2 AV-behind-AV platooning capacity factor:
        `cap_mult = 1 / (1 - p^2 * (1 - h_av))`
      * `curb_bay_policy` in {unmanaged_double_park, dedicated_curb_bays}
        recovering effective arterial lane friction on multi-lane urban corridors
      * `induced_demand_elasticity = -0.20` (rebound VKT from generalized travel-time reduction)
      * `av_conflict_elasticity` (sensitivity envelope applied to MEASURED Layer-1 baseline crashes)

Outputs:
  - `${MARGADATA_DIR}/lenses/urban_av_sim_v2/scenarios.parquet` (90 calibrated scenarios)
  - `${MARGADATA_DIR}/lenses/urban_av_sim_v2/results.json` (dashboard summary & top corridors)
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
DEFAULT_METROS = ("greater_london", "new_york", "san_francisco")

# Explicitly tagged ASSUMED scenario parameters (Constitution Art. 2)
AV_PENETRATIONS = (0.0, 0.25, 0.50, 0.75, 1.00)
HEADWAY_PROFILES: dict[str, float] = {
    "cautious_1.00": 1.00,
    "balanced_0.80": 0.80,
    "platooned_0.65": 0.65,
}
CURB_POLICIES: dict[str, float] = {
    "unmanaged_double_park": 0.00,
    "dedicated_curb_bays": 0.14,  # +14% effective urban arterial lane capacity from eliminating double-parking friction
}

# Highway-class peak-hour baseline saturation and per-lane capacity (veh/h/lane)
CLASS_BASE_CAP_PER_LANE = {
    "motorway": 1900.0,
    "trunk": 1500.0,
    "primary": 950.0,
    "secondary": 800.0,
    "tertiary": 650.0,
}
CLASS_DEFAULT_VC = {
    "motorway": 0.84,
    "trunk": 0.86,
    "primary": 0.88,
    "secondary": 0.78,
    "tertiary": 0.66,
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

    con = duckdb.connect(database=":memory:")
    scenario_rows: list[dict[str, Any]] = []
    metro_summaries: list[dict[str, Any]] = []
    top_corridor_impacts: dict[str, list[dict[str, Any]]] = {}

    try:
        for metro_id in metros:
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

            # Compute per-corridor baseline capacity & peak-hour V/C ratio
            # Where measured AADT exists, derive peak-hour directional volume (k_peak = 0.085, dir = 0.55)
            # Otherwise fall back to road-class urban peak saturation (explicitly tagged ESTIMATED)
            base_cap = np.array(
                [CLASS_BASE_CAP_PER_LANE.get(c, 800.0) for c in classes], dtype=np.float64
            ) * lanes
            default_vc = np.array(
                [CLASS_DEFAULT_VC.get(c, 0.75) for c in classes], dtype=np.float64
            )
            is_arterial = np.array(
                [c in ("primary", "secondary", "tertiary") for c in classes], dtype=bool
            )
            has_meas_aadt = np.array([v is not None and float(v) > 0 for v in aadt_raw], dtype=bool)
            aadt_arr = np.array([float(v) if (v is not None and float(v) > 0) else 0.0 for v in aadt_raw], dtype=np.float64)
            meas_peak_vol = aadt_arr * 0.085 * 0.55
            base_vol = np.where(has_meas_aadt, np.clip(meas_peak_vol, base_cap * 0.25, base_cap * 1.18), base_cap * default_vc)
            base_vc = base_vol / np.maximum(base_cap, 100.0)

            # Baseline travel time per km (seconds/km): free-flow BPR + signal delay
            t_free_s_km = 3600.0 / v_free
            alpha_bpr, beta_bpr = 0.35, 3.0
            # Average signal delay ~16s per signalized intersection under human baseline
            base_sig_delay_s_km = np.where(is_arterial, sig_per_km * 16.0, sig_per_km * 4.0)
            base_t_s_km = t_free_s_km * (1.0 + alpha_bpr * (base_vc**beta_bpr)) + base_sig_delay_s_km
            base_speed_kph = 3600.0 / base_t_s_km

            # Length-weighted citywide baseline KPIs
            tot_km = float(np.sum(km))
            w = km / max(tot_km, 1e-6)
            base_mean_speed = float(np.sum(w * base_speed_kph))
            base_mean_sig_delay = float(np.sum(w * base_sig_delay_s_km))
            base_tot_crashes = int(np.sum(crashes))
            base_tot_ksi = int(np.sum(ksi))
            base_sig_crash_share = float(np.sum(sig_crashes) / max(np.sum(crashes), 1.0))

            # Store flagship 50% balanced + curb-bay corridor comparison for top-10 crash corridors
            flagship_speed_after: np.ndarray | None = None
            flagship_conflict_cut: np.ndarray | None = None

            for p in AV_PENETRATIONS:
                for hw_name, h_av in HEADWAY_PROFILES.items():
                    for curb_name, curb_boost in CURB_POLICIES.items():
                        # 1. Nonlinear p^2 AV platooning capacity multiplier (aligned with UrbanAVSim v1)
                        platoon_cap_mult = 1.0 / (1.0 - (p**2) * (1.0 - h_av))
                        # 2. Curb-bay lane-friction recovery applies to urban arterials (not motorways)
                        curb_mult = np.where(is_arterial, 1.0 + curb_boost, 1.0)
                        eff_cap = base_cap * platoon_cap_mult * curb_mult

                        # 3. V2I signal coordination cuts intersection delay nonlinearly with p^2
                        v2i_delay_cut = 0.35 * (p**2) + (0.06 if curb_boost > 0 else 0.0)
                        scen_sig_delay = base_sig_delay_s_km * (1.0 - v2i_delay_cut)

                        # 4. First-pass travel time (before induced demand rebound)
                        vc_1 = base_vol / np.maximum(eff_cap, 100.0)
                        t_1 = t_free_s_km * (1.0 + alpha_bpr * (vc_1**beta_bpr)) + scen_sig_delay

                        # 5. Generalized-cost induced demand rebound (ASSUMED elasticity = -0.20)
                        time_ratio = np.clip(t_1 / np.maximum(base_t_s_km, 1.0), 0.4, 1.5)
                        rebound_mult = np.where(time_ratio < 1.0, time_ratio ** (-0.20), 1.0)
                        scen_vol = base_vol * rebound_mult
                        vc_final = scen_vol / np.maximum(eff_cap, 100.0)
                        scen_t_s_km = t_free_s_km * (1.0 + alpha_bpr * (vc_final**beta_bpr)) + scen_sig_delay
                        scen_speed_kph = 3600.0 / scen_t_s_km

                        # 6. Anchored conflict sensitivity (ASSUMED lever applied to MEASURED Layer-1 baseline):
                        # Assumes compliant AV speed/headway reduces speed-variance & signal-jump conflicts
                        # by up to 45% at p=1.0 on signalized conflicts and 25% on midblock conflicts,
                        # offset proportionally by induced VKT rebound.
                        sig_share_c = np.where(crashes > 0, sig_crashes / np.maximum(crashes, 1.0), 0.25)
                        av_compliance_cut = p * (0.45 * sig_share_c + 0.25 * (1.0 - sig_share_c))
                        curb_conflict_cut = np.where(is_arterial & (curb_boost > 0), 0.08, 0.0)
                        net_conflict_factor = (1.0 - av_compliance_cut) * (1.0 - curb_conflict_cut) * rebound_mult
                        expected_crashes_scen = crashes * net_conflict_factor

                        mean_spd = float(np.sum(w * scen_speed_kph))
                        speed_gain_pct = ((mean_spd - base_mean_speed) / max(base_mean_speed, 0.1)) * 100.0
                        cap_gain_pct = (float(np.sum(w * (eff_cap / base_cap))) - 1.0) * 100.0
                        sig_delay_cut_pct = (
                            (base_mean_sig_delay - float(np.sum(w * scen_sig_delay)))
                            / max(base_mean_sig_delay, 0.01)
                        ) * 100.0
                        vkt_rebound_pct = (float(np.sum(w * rebound_mult)) - 1.0) * 100.0
                        conflict_delta_pct = (
                            (float(np.sum(expected_crashes_scen)) - base_tot_crashes)
                            / max(base_tot_crashes, 1.0)
                        ) * 100.0

                        if p == 0.50 and hw_name == "balanced_0.80" and curb_name == "dedicated_curb_bays":
                            flagship_speed_after = scen_speed_kph
                            flagship_conflict_cut = (1.0 - net_conflict_factor) * 100.0

                        scenario_rows.append(
                            {
                                "metro_id": metro_id,
                                "av_penetration_pct": int(round(p * 100)),
                                "headway_profile": hw_name,
                                "av_headway_factor": h_av,
                                "curb_bay_policy": curb_name,
                                "baseline_speed_kph": round(base_mean_speed, 2),
                                "scenario_speed_kph": round(mean_spd, 2),
                                "speed_gain_pct": round(speed_gain_pct, 2),
                                "capacity_gain_pct": round(cap_gain_pct, 2),
                                "signal_delay_cut_pct": round(sig_delay_cut_pct, 2),
                                "induced_vkt_rebound_pct": round(vkt_rebound_pct, 2),
                                "anchored_conflict_delta_pct": round(conflict_delta_pct, 2),
                                "baseline_truth": "MEASURED_GEOMETRY_AND_CRASHES",
                                "scenario_lever_truth": "ASSUMED",
                            }
                        )

            # Top 10 highest-crash corridors with flagship (50% balanced AV + curb bays) comparison
            top_idx = np.argsort(-crashes)[:10]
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
                        "flagship_50pct_av_curb_speed_kph": (
                            round(float(flagship_speed_after[idx]), 2)
                            if flagship_speed_after is not None
                            else None
                        ),
                        "flagship_conflict_cut_pct_assumed": (
                            round(float(flagship_conflict_cut[idx]), 1)
                            if flagship_conflict_cut is not None
                            else None
                        ),
                        "exposure_truth": "MEASURED" if has_meas_aadt[idx] else "ESTIMATED_PROXY",
                    }
                )
            top_corridor_impacts[metro_id] = corr_list

            # Pull flagship 50% balanced + curb and 100% platooned + curb headlines
            def _find_scen(pen: int, hw: str, curb: str) -> dict[str, Any] | None:
                for sr in scenario_rows:
                    if (
                        sr["metro_id"] == metro_id
                        and sr["av_penetration_pct"] == pen
                        and sr["headway_profile"] == hw
                        and sr["curb_bay_policy"] == curb
                    ):
                        return sr
                return None

            s50 = _find_scen(50, "balanced_0.80", "dedicated_curb_bays")
            s100 = _find_scen(100, "platooned_0.65", "dedicated_curb_bays")
            metro_summaries.append(
                {
                    "metro_id": metro_id,
                    "corridor_count": int(n_corr),
                    "corridor_total_km": round(tot_km, 1),
                    "corridors_with_measured_aadt": int(np.sum(has_meas_aadt)),
                    "exposure_truth": m_man.get("exposure_truth", "ESTIMATED_PROXY"),
                    "corridor_maxspeed_measured_pct": round(float(np.sum(w * ms_meas_pct)), 1),
                    "corridor_lanes_measured_pct": round(float(np.sum(w * ln_meas_pct)), 1),
                    "baseline_snapped_crashes": base_tot_crashes,
                    "baseline_snapped_ksi": base_tot_ksi,
                    "signal_crash_share_pct": round(base_sig_crash_share * 100.0, 1),
                    "baseline_peak_speed_kph": round(base_mean_speed, 2),
                    "scen_50pct_balanced_curb": s50,
                    "scen_100pct_platooned_curb": s100,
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
        "title": "UrbanAVSim v2 — Calibrated Corridor & AV Counterfactual Solver",
        "gate": "G3",
        "wip_slot": "1 / 2",
        "disclaimer": (
            "Research & open geospatial benchmarking only. Corridor geometry and baseline crash counts "
            "are MEASURED from Layer-0/1 Metro Packs; AV platooning, V2I signal coordination, curb-bay "
            "capacity recovery, and conflict elasticities are explicitly tagged ASSUMED scenario levers."
        ),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "metros_evaluated": list(metros),
        "scenario_count": len(scenario_rows),
        "metro_summaries": metro_summaries,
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
        "title": "UrbanAVSim v2 — Corridor & AV Counterfactual Solver",
        "gate": "G3",
        "status": "active",
        "wip_slot": 1,
        "metros": list(metros),
        "scenario_count": len(scenario_rows),
        "truth_tags": ["MEASURED (Layer-0/1 baseline)", "ASSUMED (AV/curb policy levers)"],
        "results_path": str(results_p),
        "scenarios_parquet": str(scen_pq),
        "built_at": results["generated_at"],
    }
    (lens_repo_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return results
