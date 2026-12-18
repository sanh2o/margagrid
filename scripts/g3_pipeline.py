#!/usr/bin/env python3
"""MargaGrid Gate G3 Pipeline — Canonical Metro Packs + WIP-Capped 2 Intelligence Lenses.

Enforces Constitution Art. 1, 2, 5 (MAX_ACTIVE_LENSES=2, MAX_ACTIVE_REGIONS=3), 7, and 9:
  1. Preflight disk floor (>=115 GB), local silo cap (<=25 GB), scratch cap (<=6 GB).
  2. Compiles canonical Layer-0/1 Metro Packs for greater_london, new_york, singapore.
  3. Executes Intelligence Lens #1: urban_av_sim_v2 (168 deterministic 3-city traffic, 90% AV & EV TCO scenarios).
  4. Executes Intelligence Lens #2: actuarial_gap_lab (Poisson IRLS GLM + 90% conformal UQ +
     territorial/adjacent-border boundary-cliff residual audit on London & NYC).
  5. Recomputes analytics/benchmarks.json and verifies zero stray scratch/repo data files.
"""

from __future__ import annotations

import time

from margagrid.analytics import compute_and_save_benchmarks
from margagrid.lenses.actuarial_gap_lab import run_actuarial_gap_lab
from margagrid.lenses.urban_av_sim_v2 import run_urban_av_sim_v2
from margagrid.metro_packs import build_all_g3_metro_packs
from margagrid.policy import (
    check_disk_floor,
    check_scratch_cap,
    check_silo_cap,
    dir_size_bytes_no_symlinks,
    get_project_main_dir,
    load_policy,
)


def main() -> int:
    t0 = time.monotonic()
    main_dir = get_project_main_dir()
    policy = load_policy(main_dir / "config" / "silo_policy.yaml")
    silo = policy.local_silo_dir

    free_gb = check_disk_floor(policy)
    silo_gb = check_silo_cap(policy)
    scratch_gb = check_scratch_cap(policy)
    print(f"[PREFLIGHT] disk_free={free_gb:.2f} GB | silo={silo_gb*1024:.2f} MB | scratch={scratch_gb*1024:.2f} MB")

    print("[STEP 1/4] Building canonical Layer-0/1 Metro Packs (<= 3 active regions) ...")
    metros = build_all_g3_metro_packs(silo_dir=silo)
    for m in metros:
        print(
            f"  [OK] {m['metro_id']:15s} cells={m['h3_cell_count']:4d} "
            f"measured_exp_cells={m['measured_exposure_cells']:4d} corridors={m['corridor_count']:4d} "
            f"snapped_crashes={m['snapped_crash_count']:7,d} territories={m['distinct_territories']:2d}"
        )

    print("[STEP 2/4] Running Intelligence Lens #1 (urban_av_sim_v2) ...")
    av_res = run_urban_av_sim_v2(silo_dir=silo, main_dir=main_dir)
    for ms in av_res["metro_summaries"]:
        s90 = ms["scen_90_new_rules_long_life_ev"]
        print(
            f"  [OK] {ms['metro_id']:15s} base_spd={ms['baseline_peak_speed_kph']:5.2f} kph "
            f"-> 90%AV+NewRules+LongEV: {s90['scenario_speed_kph']:5.2f} kph | "
            f"pax_cap={s90['person_capacity_multiplier']:.2f}x | veh_needed={s90['vehicles_needed_delta_pct']:+.1f}% | "
            f"med_pax_km={s90['median_person_km_gain_pct']:+.1f}% | "
            f"$/pax-km=${s90['scenario_cost_per_pax_km_usd']:.3f} ({s90['same_dollar_person_km_multiplier']:.2f}x/$)"
        )

    print("[STEP 3/4] Running Intelligence Lens #2 (actuarial_gap_lab) ...")
    act_res = run_actuarial_gap_lab(silo_dir=silo, main_dir=main_dir)
    for rep in act_res["metro_reports"]:
        bc = rep["boundary_cliff_audit"]
        print(
            f"  [OK] {rep['metro_id']:15s} cells={rep['cells_modeled']:4d} "
            f"OOS_D2_vs_exp={rep['d2_oos_vs_exposure_only']:+.4f} OOS_D2_total={rep['d2_oos_total_vs_const']:+.4f} "
            f"conformal90={rep['conformal_90_empirical_coverage_pct']}% "
            f"cliffs={bc['adjacent_cross_border_pairs']} excess_jump={bc['excess_border_jump']:+.4f} p={bc['permutation_p_value']}"
        )

    print("[STEP 4/4] Recomputing benchmarks.json ...")
    compute_and_save_benchmarks(silo_dir=silo)
    silo_mb = dir_size_bytes_no_symlinks(silo) / (1024**2)
    scratch_mb = dir_size_bytes_no_symlinks(silo / "_scratch") / (1024**2)
    print(f"[DONE] Gate G3 completed in {time.monotonic()-t0:.2f}s | silo={silo_mb:.2f} MB | scratch={scratch_mb:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
