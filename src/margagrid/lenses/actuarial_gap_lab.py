"""Gate G3 Intelligence Lens #2: Actuarial & Insurance Gap Lab.

Strictly enforces Constitution Art. 9 (Actuarial & Legal Safety Rail):
  - Public, open geospatial and government crash/exposure datasets ONLY.
  - Zero proprietary insurer data, zero quote-portal scraping, zero PII.
  - Research & open geospatial benchmarking only; NOT an insurance-underwriting
    or ratemaking advisory tool.

Deterministic Layer-2 statistical engine (pure numpy + DuckDB, zero LLM calls):
  1. Fits an L2-regularized log-linear Poisson IRLS GLM with MEASURED traffic
     exposure offset (`log(daily_vkt)` in Greater London via UK DfT AADF;
     `log(avg_seg_daily_vol)` in New York City via NYC DOT `7ym2-wayt`),
     predicting H3-r8 crash counts strictly from Layer-0 physical road geometry.
  2. Evaluates 5-fold deterministic out-of-sample Poisson deviance explained
     (both total D^2 vs. constant-mean null and incremental geometry D^2 above
     exposure-only offset) plus 90% split-conformal prediction interval coverage.
  3. Audits Territorial & Adjacent-Border Boundary Cliffs: aggregates physical-risk
     residuals (`observed / predicted`) by public administrative territory
     (NYC Boroughs / London Local Authorities) and runs a 1,000-iteration
     deterministic permutation test on adjacent H3-r8 cross-border hex pairs.
"""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
from typing import Any

import duckdb
import h3
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.policy import get_project_main_dir, load_policy

LENS_ID = "actuarial_gap_lab"
ELIGIBLE_METROS = ("greater_london", "new_york")

PHYSICAL_FEATURES: list[tuple[str, str]] = [
    ("arterial_length_share", "Arterial Road Share"),
    ("mean_maxspeed_kph", "Mean Speed Limit (km/h)"),
    ("mean_lanes", "Mean Lane Count"),
    ("signals_per_road_km", "Traffic Signals / Road km"),
    ("crossings_per_road_km", "Pedestrian Crossings / Road km"),
    ("calming_per_road_km", "Traffic Calming / Road km"),
    ("lit_yes_share", "Street-Lit Share"),
    ("bridge_tunnel_share", "Bridge & Tunnel Share"),
    ("drivable_road_km", "Drivable Road Density (km / H3 cell)"),
]


def _poisson_deviance(y: np.ndarray, mu: np.ndarray) -> float:
    mu_c = np.maximum(mu, 1e-9)
    term = np.where(y > 0, y * np.log(np.maximum(y, 1e-9) / mu_c) - (y - mu_c), -(y - mu_c))
    return float(2.0 * np.sum(term))


def _fit_poisson_ridge_irls(
    X: np.ndarray,
    y: np.ndarray,
    log_offset: np.ndarray,
    ridge_lambda: float = 2.0,
    max_iter: int = 40,
    tol: float = 1e-7,
) -> np.ndarray:
    """Exact Newton-Raphson / IRLS solver for Poisson log-linear GLM with L2 ridge on slopes."""
    n, p = X.shape
    X_design = np.column_stack([np.ones(n, dtype=np.float64), X])
    beta = np.zeros(p + 1, dtype=np.float64)
    rate0 = max(float(np.sum(y)) / max(float(np.sum(np.exp(log_offset))), 1e-9), 1e-6)
    beta[0] = math.log(rate0)

    pen = np.eye(p + 1, dtype=np.float64) * ridge_lambda
    pen[0, 0] = 0.0  # Do not shrink intercept

    for _ in range(max_iter):
        eta = np.clip(log_offset + X_design @ beta, -18.0, 18.0)
        mu = np.exp(eta)
        # Gradient & Hessian of negative penalized log-likelihood
        grad = X_design.T @ (mu - y) + pen @ beta
        hess = (X_design.T * mu) @ X_design + pen
        try:
            step = np.linalg.solve(hess, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(hess, grad, rcond=None)[0]
        # Damped step for numerical safety
        step_norm = float(np.linalg.norm(step))
        if step_norm > 2.0:
            step = step * (2.0 / step_norm)
        beta_new = beta - step
        if float(np.max(np.abs(beta_new - beta))) < tol:
            beta = beta_new
            break
        beta = beta_new
    return beta


def _predict_poisson(X: np.ndarray, log_offset: np.ndarray, beta: np.ndarray) -> np.ndarray:
    X_design = np.column_stack([np.ones(X.shape[0], dtype=np.float64), X])
    eta = np.clip(log_offset + X_design @ beta, -18.0, 18.0)
    return np.exp(eta)


def _evaluate_metro(
    metro_id: str,
    silo_dir: Path,
    target_col: str = "total_crashes",
    min_exposure: float = 500.0,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fit physical-risk GLM, 5-fold CV, 90% conformal UQ, and boundary-cliff audit for one metro."""
    cells_pq = silo_dir / "metros" / metro_id / "cells_h3.parquet"
    if not cells_pq.exists():
        raise FileNotFoundError(f"Metro Pack cells_h3.parquet missing for '{metro_id}'")

    feat_cols = [c for c, _ in PHYSICAL_FEATURES]
    feat_sql = ", ".join(feat_cols)

    con = duckdb.connect(database=":memory:")
    try:
        tbl = con.sql(
            f"""
            SELECT h3_r8, sample_road, territory_name, exposure_unit, exposure_truth,
                   measured_exposure_value, {target_col} AS y_count, ksi_or_severe_crashes,
                   {feat_sql}
            FROM '{cells_pq.as_posix()}'
            WHERE exposure_truth = 'MEASURED'
              AND measured_exposure_value >= {min_exposure}
              AND {target_col} >= 1
            ORDER BY h3_r8
            """
        ).to_arrow_table()
    finally:
        con.close()

    n = tbl.num_rows
    if n < 30:
        raise ValueError(f"Insufficient measured-exposure cells ({n}) for '{metro_id}'")

    cells = tbl["h3_r8"].to_pylist()
    roads = tbl["sample_road"].to_pylist()
    territories = tbl["territory_name"].to_pylist()
    exp_unit = str(tbl["exposure_unit"].to_pylist()[0])
    exposure = tbl["measured_exposure_value"].to_numpy(zero_copy_only=False).astype(np.float64)
    y = tbl["y_count"].to_numpy(zero_copy_only=False).astype(np.float64)
    log_off = np.log(np.maximum(exposure, 1.0))

    X_raw = np.column_stack(
        [np.nan_to_num(tbl[c].to_numpy(zero_copy_only=False).astype(np.float64), nan=0.0) for c in feat_cols]
    )
    # Standard Hauer / AASHTO Highway Safety Manual Safety Performance Function (SPF):
    # fit exposure power-law elasticity gamma on log(exposure) alongside Layer-0 physical road features
    # instead of forcing rigid linear offset gamma=1.0 (which overpredicts high-VKT motorways).
    X_exp_only = log_off.reshape(-1, 1)
    X_all_raw = np.column_stack([log_off, X_raw])
    zero_off = np.zeros(n, dtype=np.float64)

    mu_x = X_all_raw.mean(axis=0)
    sd_x = np.where(X_all_raw.std(axis=0) > 1e-8, X_all_raw.std(axis=0), 1.0)
    X_std = (X_all_raw - mu_x) / sd_x

    # 1. Full-sample SPF fit for interpretable physical elasticities & exposure power-law gamma
    beta_full = _fit_poisson_ridge_irls(X_std, y, zero_off, ridge_lambda=2.0)
    mu_full = _predict_poisson(X_std, zero_off, beta_full)
    exposure_gamma = round(float(beta_full[1] / sd_x[0]), 3)

    # 2. Deterministic 5-fold cross-validation + 90% split-conformal calibration
    rng = np.random.default_rng(42)
    perm = rng.permutation(n)
    k_folds = 5
    folds = np.array_split(perm, k_folds)

    oof_mu = np.zeros(n, dtype=np.float64)
    oof_null_exp_mu = np.zeros(n, dtype=np.float64)
    oof_null_const_mu = np.zeros(n, dtype=np.float64)
    conformal_covered: list[bool] = []
    conformal_widths: list[float] = []

    for f_idx in range(k_folds):
        test_idx = folds[f_idx]
        train_all = np.concatenate([folds[j] for j in range(k_folds) if j != f_idx])
        split_pt = max(int(len(train_all) * 0.75), 10)
        prop_tr = train_all[:split_pt]
        cal_idx = train_all[split_pt:]

        # Standardize strictly on training fold to prevent leakage
        tr_mean = X_all_raw[train_all].mean(axis=0)
        tr_sd = np.where(X_all_raw[train_all].std(axis=0) > 1e-8, X_all_raw[train_all].std(axis=0), 1.0)
        X_tr_all = (X_all_raw[train_all] - tr_mean) / tr_sd
        X_te = (X_all_raw[test_idx] - tr_mean) / tr_sd

        beta_cv = _fit_poisson_ridge_irls(X_tr_all, y[train_all], np.zeros(len(train_all)), ridge_lambda=2.0)
        oof_mu[test_idx] = _predict_poisson(X_te, np.zeros(len(test_idx)), beta_cv)

        # Exposure-only power-law SPF baseline (log(exposure) only)
        beta_exp = _fit_poisson_ridge_irls(
            X_tr_all[:, :1], y[train_all], np.zeros(len(train_all)), ridge_lambda=0.5
        )
        oof_null_exp_mu[test_idx] = _predict_poisson(X_te[:, :1], np.zeros(len(test_idx)), beta_exp)
        oof_null_const_mu[test_idx] = max(float(np.mean(y[train_all])), 1e-6)

        # Split-conformal 90% prediction interval using Pearson-scaled nonconformity score
        p_mean = X_all_raw[prop_tr].mean(axis=0)
        p_sd = np.where(X_all_raw[prop_tr].std(axis=0) > 1e-8, X_all_raw[prop_tr].std(axis=0), 1.0)
        beta_prop = _fit_poisson_ridge_irls(
            (X_all_raw[prop_tr] - p_mean) / p_sd, y[prop_tr], np.zeros(len(prop_tr)), ridge_lambda=2.0
        )
        mu_cal = _predict_poisson((X_all_raw[cal_idx] - p_mean) / p_sd, np.zeros(len(cal_idx)), beta_prop)
        cal_scores = np.abs(y[cal_idx] - mu_cal) / np.sqrt(np.maximum(mu_cal, 1.0))
        q_level = min(math.ceil((len(cal_scores) + 1) * 0.90) / max(len(cal_scores), 1), 1.0)
        q90 = float(np.quantile(cal_scores, q_level))

        mu_te_prop = _predict_poisson((X_all_raw[test_idx] - p_mean) / p_sd, np.zeros(len(test_idx)), beta_prop)
        half_w = q90 * np.sqrt(np.maximum(mu_te_prop, 1.0))
        lo = np.maximum(0.0, mu_te_prop - half_w)
        hi = mu_te_prop + half_w
        covered = (y[test_idx] >= lo) & (y[test_idx] <= hi)
        conformal_covered.extend(covered.tolist())
        conformal_widths.extend((hi - lo).tolist())

    dev_oof = _poisson_deviance(y, oof_mu)
    dev_null_exp = _poisson_deviance(y, oof_null_exp_mu)
    dev_null_const = _poisson_deviance(y, oof_null_const_mu)
    dev_in = _poisson_deviance(y, mu_full)
    dev_in_const = _poisson_deviance(y, np.full(n, float(np.mean(y))))

    d2_oos_vs_exposure = round(1.0 - (dev_oof / max(dev_null_exp, 1e-9)), 4)
    d2_oos_total = round(1.0 - (dev_oof / max(dev_null_const, 1e-9)), 4)
    d2_in_total = round(1.0 - (dev_in / max(dev_in_const, 1e-9)), 4)
    dispersion_phi = round(float(np.mean(((y - oof_mu) ** 2) / np.maximum(oof_mu, 1.0))), 2)
    conformal_cov_pct = round(100.0 * (sum(conformal_covered) / max(len(conformal_covered), 1)), 1)

    # Feature elasticities (IRR per +1 SD) — beta_full[1] is log(exposure), [2:] are physical features
    elasticities: list[dict[str, Any]] = [
        {
            "feature": "log_measured_exposure",
            "label": f"Measured Exposure Power-Law (γ = {exposure_gamma})",
            "beta_std": round(float(beta_full[1]), 4),
            "irr_per_1sd": round(math.exp(float(beta_full[1])), 3),
            "effect_pct_per_1sd": round((math.exp(float(beta_full[1])) - 1.0) * 100.0, 1),
        }
    ]
    for idx_f, (col_name, label) in enumerate(PHYSICAL_FEATURES):
        coef = float(beta_full[idx_f + 2])
        irr = math.exp(coef)
        elasticities.append(
            {
                "feature": col_name,
                "label": label,
                "beta_std": round(coef, 4),
                "irr_per_1sd": round(irr, 3),
                "effect_pct_per_1sd": round((irr - 1.0) * 100.0, 1),
            }
        )
    elasticities.sort(key=lambda r: abs(r["beta_std"]), reverse=True)

    # 3. Physical-Risk Residuals & Territorial Decomposition
    res_ratio = y / np.maximum(oof_mu, 0.5)
    log_res = np.log((y + 0.5) / (oof_mu + 0.5))

    terr_buckets: dict[str, list[int]] = {}
    for i, tname in enumerate(territories):
        if tname and not tname.startswith("NYC_UNASSIGNED"):
            terr_buckets.setdefault(str(tname), []).append(i)

    territory_table: list[dict[str, Any]] = []
    for tname, idxs in terr_buckets.items():
        if len(idxs) < 5:
            continue
        obs_sum = float(np.sum(y[idxs]))
        pred_sum = float(np.sum(oof_mu[idxs]))
        ratio = obs_sum / max(pred_sum, 1.0)
        med_lr = float(np.median(log_res[idxs]))
        territory_table.append(
            {
                "territory": tname,
                "cells": len(idxs),
                "observed_crashes": int(round(obs_sum)),
                "predicted_from_physical_glm": round(pred_sum, 1),
                "observed_to_predicted_ratio": round(ratio, 3),
                "residual_gap_pct": round((ratio - 1.0) * 100.0, 1),
                "median_log_residual": round(med_lr, 3),
                "truth_tag": "MEASURED_RESIDUAL",
            }
        )
    territory_table.sort(key=lambda r: r["observed_to_predicted_ratio"], reverse=True)

    # 4. Adjacent H3-r8 Cross-Border Boundary-Cliff Permutation Test
    cell_to_idx = {c: i for i, c in enumerate(cells)}
    cross_diffs: list[float] = []
    same_diffs: list[float] = []
    cliff_examples: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()

    for i, c in enumerate(cells):
        ti = territories[i]
        if not ti or ti.startswith("NYC_UNASSIGNED"):
            continue
        for nb in h3.grid_disk(c, 1):
            if nb == c or nb not in cell_to_idx:
                continue
            j = cell_to_idx[nb]
            pair = (min(i, j), max(i, j))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            tj = territories[j]
            if not tj or tj.startswith("NYC_UNASSIGNED"):
                continue
            diff = abs(float(log_res[i] - log_res[j]))
            if ti != tj:
                cross_diffs.append(diff)
                cliff_examples.append(
                    {
                        "cell_a": cells[i],
                        "territory_a": ti,
                        "road_a": roads[i],
                        "ratio_a": round(float(res_ratio[i]), 2),
                        "cell_b": cells[j],
                        "territory_b": tj,
                        "road_b": roads[j],
                        "ratio_b": round(float(res_ratio[j]), 2),
                        "abs_log_residual_jump": round(diff, 3),
                    }
                )
            else:
                same_diffs.append(diff)

    mean_cross = float(np.mean(cross_diffs)) if cross_diffs else 0.0
    mean_same = float(np.mean(same_diffs)) if same_diffs else 0.0
    obs_gap = mean_cross - mean_same

    # Deterministic 1,000-iteration permutation p-value (two-sided/upper excess cross-border jump)
    perm_p: float | None = None
    if len(cross_diffs) >= 5 and len(same_diffs) >= 10:
        combined = np.array(cross_diffs + same_diffs, dtype=np.float64)
        n_cross = len(cross_diffs)
        n_perm = 1000
        rng_p = np.random.default_rng(12345)
        ge_count = 0
        for _ in range(n_perm):
            shuf = rng_p.permutation(combined)
            gap_p = float(np.mean(shuf[:n_cross]) - np.mean(shuf[n_cross:]))
            if gap_p >= obs_gap:
                ge_count += 1
        perm_p = round((ge_count + 1) / (n_perm + 1), 4)

    cliff_examples.sort(key=lambda r: r["abs_log_residual_jump"], reverse=True)

    # Row-level Parquet export records
    parquet_rows: list[dict[str, Any]] = []
    for i in range(n):
        parquet_rows.append(
            {
                "metro_id": metro_id,
                "h3_r8": cells[i],
                "sample_road": roads[i],
                "territory_name": territories[i],
                "measured_exposure": round(float(exposure[i]), 2),
                "exposure_unit": exp_unit,
                "observed_crashes": int(y[i]),
                "predicted_crashes_oof": round(float(oof_mu[i]), 3),
                "residual_ratio_oof": round(float(res_ratio[i]), 3),
                "log_residual_oof": round(float(log_res[i]), 4),
                "truth_tag": "MEASURED_RESIDUAL",
            }
        )

    summary = {
        "metro_id": metro_id,
        "exposure_unit": exp_unit,
        "exposure_truth": "MEASURED",
        "cells_modeled": int(n),
        "target_metric": target_col,
        "exposure_power_law_gamma": exposure_gamma,
        "d2_oos_vs_exposure_only": d2_oos_vs_exposure,
        "d2_oos_total_vs_const": d2_oos_total,
        "d2_in_sample_total": d2_in_total,
        "overdispersion_phi": dispersion_phi,
        "conformal_90_target_pct": 90.0,
        "conformal_90_empirical_coverage_pct": conformal_cov_pct,
        "conformal_median_width_crashes": round(float(np.median(conformal_widths)), 1) if conformal_widths else None,
        "top_physical_elasticities": elasticities,
        "territories_evaluated": len(territory_table),
        "territory_residuals": territory_table[:15],
        "boundary_cliff_audit": {
            "adjacent_cross_border_pairs": len(cross_diffs),
            "adjacent_same_territory_pairs": len(same_diffs),
            "mean_abs_log_jump_cross_border": round(mean_cross, 4),
            "mean_abs_log_jump_same_territory": round(mean_same, 4),
            "excess_border_jump": round(obs_gap, 4),
            "permutation_p_value": perm_p,
            "top_cliffs": cliff_examples[:8],
        },
    }
    return summary, parquet_rows


def _compute_uk_ras4001_valuation(silo_dir: Path) -> dict[str, Any]:
    """Price Greater London snapped STATS19 collisions in official UK DfT RAS4001 GBP."""
    ins_dir = silo_dir / "reality" / "insurance"
    val_pq = ins_dir / "uk_dft_ras4001_valuation.parquet"
    elem_pq = ins_dir / "uk_dft_ras4001_elements.parquet"
    lon_snap = silo_dir / "reality" / "snapped" / "greater_london_snapped_crashes.parquet"
    lon_cells = silo_dir / "metros" / "greater_london" / "cells_h3.parquet"
    if not (val_pq.exists() and elem_pq.exists() and lon_snap.exists() and lon_cells.exists()):
        return {"status": "pending"}

    con = duckdb.connect(database=":memory:")
    try:
        latest_yr = int(con.execute(f"SELECT MAX(year) FROM '{val_pq.as_posix()}'").fetchone()[0])
        unit_costs: dict[str, float] = {}
        for sev, gbp in con.execute(
            f"""
            SELECT LOWER(severity), COALESCE(built_up_gbp, all_roads_gbp)
            FROM '{val_pq.as_posix()}'
            WHERE year = {latest_yr} AND LOWER(severity) IN ('fatal', 'serious', 'slight', 'damage only')
            """
        ).fetchall():
            unit_costs[str(sev)] = float(gbp or 0.0)

        direct_shares: dict[str, float] = {}
        gb_elements: list[dict[str, Any]] = []
        for sev, lost_m, med_m, hum_m, pol_m, ins_m, dmg_m, dir_m, tot_m, dir_pct in con.execute(
            f"""
            SELECT severity, lost_output_gbp_m, medical_ambulance_gbp_m, human_wtp_gbp_m,
                   police_gbp_m, insurance_admin_gbp_m, property_damage_gbp_m,
                   direct_economic_gbp_m, total_gbp_m, direct_economic_share_pct
            FROM '{elem_pq.as_posix()}'
            WHERE year = {latest_yr}
            ORDER BY total_gbp_m DESC
            """
        ).fetchall():
            direct_shares[str(sev).lower()] = float(dir_pct or 0.0) / 100.0
            gb_elements.append(
                {
                    "severity": sev,
                    "lost_output_gbp_m": float(lost_m),
                    "medical_gbp_m": float(med_m),
                    "human_wtp_gbp_m": float(hum_m),
                    "police_gbp_m": float(pol_m),
                    "insurance_admin_gbp_m": float(ins_m),
                    "property_damage_gbp_m": float(dmg_m),
                    "direct_economic_gbp_m": float(dir_m),
                    "total_gbp_m": float(tot_m),
                    "direct_economic_share_pct": float(dir_pct),
                }
            )

        c_fat = unit_costs.get("fatal", 2816025.0)
        c_ser = unit_costs.get("serious", 325642.0)
        c_sli = unit_costs.get("slight", 31641.0)
        d_fat = c_fat * direct_shares.get("fatal", 0.35)
        d_ser = c_ser * direct_shares.get("serious", 0.22)
        d_sli = c_sli * direct_shares.get("slight", 0.36)

        n_years = max(
            int(con.execute(f"SELECT COUNT(DISTINCT year) FROM '{lon_snap.as_posix()}'").fetchone()[0] or 1),
            1,
        )
        lon_totals = con.execute(
            f"""
            SELECT COUNT(*) AS n_all,
                   SUM(CASE WHEN severity = 'fatal' THEN 1 ELSE 0 END) AS n_fat,
                   SUM(CASE WHEN severity = 'serious' THEN 1 ELSE 0 END) AS n_ser,
                   SUM(CASE WHEN severity = 'slight' THEN 1 ELSE 0 END) AS n_sli
            FROM '{lon_snap.as_posix()}'
            WHERE edge_id IS NOT NULL
            """
        ).fetchone()
        n_fat, n_ser, n_sli = int(lon_totals[1] or 0), int(lon_totals[2] or 0), int(lon_totals[3] or 0)
        ann_total_gbp_m = round(((n_fat * c_fat + n_ser * c_ser + n_sli * c_sli) / n_years) / 1e6, 2)
        ann_direct_gbp_m = round(((n_fat * d_fat + n_ser * d_ser + n_sli * d_sli) / n_years) / 1e6, 2)

        borough_rows = con.execute(
            f"""
            WITH cell_loss AS (
                SELECT h3_r8,
                       COUNT(*) AS collisions,
                       SUM(CASE
                           WHEN severity = 'fatal' THEN {c_fat}
                           WHEN severity = 'serious' THEN {c_ser}
                           WHEN severity = 'slight' THEN {c_sli}
                           ELSE 0.0
                       END) / {float(n_years)} AS annual_total_gbp,
                       SUM(CASE
                           WHEN severity = 'fatal' THEN {d_fat}
                           WHEN severity = 'serious' THEN {d_ser}
                           WHEN severity = 'slight' THEN {d_sli}
                           ELSE 0.0
                       END) / {float(n_years)} AS annual_direct_gbp
                FROM '{lon_snap.as_posix()}'
                WHERE edge_id IS NOT NULL
                GROUP BY h3_r8
            )
            SELECT m.territory_name,
                   COUNT(*) AS cells,
                   SUM(cl.collisions) AS collisions_total,
                   ROUND(SUM(cl.annual_total_gbp) / 1e6, 2) AS annual_total_gbp_m,
                   ROUND(SUM(cl.annual_direct_gbp) / 1e6, 2) AS annual_direct_gbp_m,
                   ROUND(SUM(m.measured_exposure_value) * 365.0 / 1e6, 2) AS annual_m_vkt,
                   ROUND(SUM(cl.annual_total_gbp) / GREATEST(SUM(m.measured_exposure_value) * 365.0 / 1e6, 0.1), 0) AS total_gbp_per_m_vkt,
                   ROUND(SUM(cl.annual_direct_gbp) / GREATEST(SUM(m.measured_exposure_value) * 365.0 / 1e6, 0.1), 0) AS direct_gbp_per_m_vkt
            FROM '{lon_cells.as_posix()}' m
            JOIN cell_loss cl ON m.h3_r8 = cl.h3_r8
            WHERE m.exposure_truth = 'MEASURED' AND m.measured_exposure_value >= 500.0
              AND m.territory_name <> 'London Local Authority (DfT AADF)'
            GROUP BY m.territory_name
            HAVING COUNT(*) >= 10
            ORDER BY total_gbp_per_m_vkt DESC
            LIMIT 12
            """
        ).fetchall()
    finally:
        con.close()

    return {
        "price_year": latest_yr,
        "unit_built_up_collision_gbp": {
            "fatal": round(c_fat, 0),
            "serious": round(c_ser, 0),
            "slight": round(c_sli, 0),
            "damage_only": round(unit_costs.get("damage only", 3125.0), 0),
        },
        "london_snapped_years": n_years,
        "london_annualized_total_loss_gbp_m": ann_total_gbp_m,
        "london_annualized_direct_economic_loss_gbp_m": ann_direct_gbp_m,
        "gb_cost_elements": gb_elements,
        "london_borough_loss_per_mvkt": [
            {
                "borough": r[0],
                "cells": int(r[1]),
                "collisions_4yr": int(r[2]),
                "annual_total_gbp_m": float(r[3]),
                "annual_direct_gbp_m": float(r[4]),
                "annual_m_vkt": float(r[5]),
                "total_gbp_per_m_vkt": int(r[6]),
                "direct_gbp_per_m_vkt": int(r[7]),
                "truth_tag": "MEASURED",
            }
            for r in borough_rows
        ],
    }


def _compute_france_mtpl_benchmark(silo_dir: Path) -> dict[str, Any]:
    """Fit open French MTPL (freMTPL2, 678k policies / 26.6k claims) frequency x severity benchmark."""
    ins_dir = silo_dir / "reality" / "insurance"
    freq_pq = ins_dir / "eu_fremtpl2_freq.parquet"
    sev_pq = ins_dir / "eu_fremtpl2_sev.parquet"
    if not (freq_pq.exists() and sev_pq.exists()):
        return {"status": "pending"}

    con = duckdb.connect(database=":memory:")
    try:
        overall = con.execute(
            f"""
            WITH sev_pol AS (
                SELECT policy_id, SUM(claim_amount_eur) AS total_eur, COUNT(*) AS sev_claims
                FROM '{sev_pq.as_posix()}'
                GROUP BY policy_id
            )
            SELECT COUNT(*) AS policies,
                   ROUND(SUM(f.exposure_yr), 1) AS exposure_yrs,
                   SUM(f.claim_nb) AS claims,
                   ROUND(SUM(COALESCE(s.total_eur, 0.0)), 2) AS total_eur,
                   SUM(COALESCE(s.sev_claims, 0)) AS paid_claims
            FROM '{freq_pq.as_posix()}' f
            LEFT JOIN sev_pol s ON f.policy_id = s.policy_id
            """
        ).fetchone()

        area_rows = con.execute(
            f"""
            WITH sev_pol AS (
                SELECT policy_id, SUM(claim_amount_eur) AS total_eur, COUNT(*) AS sev_claims
                FROM '{sev_pq.as_posix()}'
                GROUP BY policy_id
            )
            SELECT f.area_code,
                   COUNT(*) AS policies,
                   ROUND(SUM(f.exposure_yr), 1) AS exp_yrs,
                   ROUND(AVG(f.pop_density_km2), 0) AS avg_density,
                   ROUND(SUM(f.claim_nb) * 100.0 / GREATEST(SUM(f.exposure_yr), 1.0), 2) AS freq_per_100_yr,
                   ROUND(SUM(COALESCE(s.total_eur, 0.0)) / GREATEST(SUM(COALESCE(s.sev_claims, 0)), 1), 0) AS mean_sev_eur,
                   ROUND(SUM(COALESCE(s.total_eur, 0.0)) / GREATEST(SUM(f.exposure_yr), 1.0), 2) AS pure_premium_eur
            FROM '{freq_pq.as_posix()}' f
            LEFT JOIN sev_pol s ON f.policy_id = s.policy_id
            GROUP BY f.area_code
            ORDER BY f.area_code
            """
        ).fetchall()

        reg_rows = con.execute(
            f"""
            WITH sev_pol AS (
                SELECT policy_id, SUM(claim_amount_eur) AS total_eur, COUNT(*) AS sev_claims
                FROM '{sev_pq.as_posix()}'
                GROUP BY policy_id
            )
            SELECT f.region_code,
                   COUNT(*) AS policies,
                   ROUND(SUM(f.exposure_yr), 1) AS exp_yrs,
                   ROUND(SUM(f.claim_nb) * 100.0 / GREATEST(SUM(f.exposure_yr), 1.0), 2) AS freq_per_100_yr,
                   ROUND(SUM(COALESCE(s.total_eur, 0.0)) / GREATEST(SUM(COALESCE(s.sev_claims, 0)), 1), 0) AS mean_sev_eur,
                   ROUND(SUM(COALESCE(s.total_eur, 0.0)) / GREATEST(SUM(f.exposure_yr), 1.0), 2) AS pure_premium_eur
            FROM '{freq_pq.as_posix()}' f
            LEFT JOIN sev_pol s ON f.policy_id = s.policy_id
            GROUP BY f.region_code
            HAVING SUM(f.exposure_yr) >= 5000
            ORDER BY pure_premium_eur DESC
            LIMIT 12
            """
        ).fetchall()

        # Fit deterministic Poisson Frequency GLM on 678k policies (subsample 100k deterministically for <0.5s IRLS)
        glm_tbl = con.sql(
            f"""
            SELECT claim_nb, exposure_yr, bonus_malus,
                   LN(GREATEST(pop_density_km2, 1.0)) AS log_density,
                   veh_power, veh_age, driv_age
            FROM '{freq_pq.as_posix()}'
            WHERE (policy_id % 7) = 0
            """
        ).to_arrow_table()
    finally:
        con.close()

    glm_feats = [
        ("bonus_malus", "Bonus-Malus Rating Score"),
        ("log_density", "Log Urban Population Density"),
        ("veh_power", "Vehicle Power Class"),
        ("veh_age", "Vehicle Age (years)"),
        ("driv_age", "Driver Age (years)"),
    ]
    y_fr = glm_tbl["claim_nb"].to_numpy(zero_copy_only=False).astype(np.float64)
    off_fr = np.log(glm_tbl["exposure_yr"].to_numpy(zero_copy_only=False).astype(np.float64))
    X_fr = np.column_stack(
        [glm_tbl[c].to_numpy(zero_copy_only=False).astype(np.float64) for c, _ in glm_feats]
    )
    mu_fr = X_fr.mean(axis=0)
    sd_fr = np.where(X_fr.std(axis=0) > 1e-8, X_fr.std(axis=0), 1.0)
    X_fr_std = (X_fr - mu_fr) / sd_fr
    beta_fr = _fit_poisson_ridge_irls(X_fr_std, y_fr, off_fr, ridge_lambda=5.0)
    pred_fr = _predict_poisson(X_fr_std, off_fr, beta_fr)
    null_rate = float(np.sum(y_fr)) / max(float(np.sum(np.exp(off_fr))), 1.0)
    d2_fr = round(1.0 - _poisson_deviance(y_fr, pred_fr) / max(_poisson_deviance(y_fr, np.exp(off_fr) * null_rate), 1e-9), 4)

    relativities = []
    for idx_f, (cname, lbl) in enumerate(glm_feats):
        b = float(beta_fr[idx_f + 1])
        irr = math.exp(b)
        relativities.append(
            {
                "feature": cname,
                "label": lbl,
                "irr_per_1sd": round(irr, 3),
                "effect_pct_per_1sd": round((irr - 1.0) * 100.0, 1),
            }
        )
    relativities.sort(key=lambda r: abs(r["effect_pct_per_1sd"]), reverse=True)

    pol_n, exp_yrs, clm_n, tot_eur, paid_n = overall
    return {
        "license": "CC0 Public Domain (OpenML 41214/41215 freMTPL2)",
        "policies": int(pol_n),
        "exposure_years": float(exp_yrs),
        "claims": int(clm_n),
        "paid_claims": int(paid_n),
        "total_claim_amount_eur": float(tot_eur),
        "overall_freq_per_100_yr": round((int(clm_n) * 100.0) / max(float(exp_yrs), 1.0), 2),
        "overall_mean_severity_eur": round(float(tot_eur) / max(int(paid_n), 1), 0),
        "overall_pure_premium_eur": round(float(tot_eur) / max(float(exp_yrs), 1.0), 2),
        "frequency_glm_d2": d2_fr,
        "frequency_glm_relativities": relativities,
        "by_urban_area_band": [
            {
                "area_code": r[0],
                "policies": int(r[1]),
                "exposure_years": float(r[2]),
                "avg_density_km2": int(r[3]),
                "freq_per_100_yr": float(r[4]),
                "mean_severity_eur": int(r[5]),
                "pure_premium_eur": float(r[6]),
            }
            for r in area_rows
        ],
        "by_french_region": [
            {
                "region_code": r[0],
                "policies": int(r[1]),
                "exposure_years": float(r[2]),
                "freq_per_100_yr": float(r[3]),
                "mean_severity_eur": int(r[4]),
                "pure_premium_eur": float(r[5]),
            }
            for r in reg_rows
        ],
    }


def _compute_macro_insurance_inflation(silo_dir: Path) -> list[dict[str, Any]]:
    """Compute YoY, 3-year, and 5-year cumulative inflation across US BLS/FRED & UK ONS insurance indices."""
    pq_p = silo_dir / "reality" / "insurance" / "macro_insurance_inflation.parquet"
    if not pq_p.exists():
        return []
    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(
            f"""
            SELECT series_id, country, label, obs_month, index_value
            FROM '{pq_p.as_posix()}'
            ORDER BY series_id, obs_month
            """
        ).fetchall()
    finally:
        con.close()

    by_series: dict[str, list[tuple[str, str, str, float]]] = {}
    for sid, cty, lbl, ym, val in rows:
        by_series.setdefault(str(sid), []).append((str(cty), str(lbl), str(ym), float(val)))

    summary: list[dict[str, Any]] = []
    for sid, pts in sorted(by_series.items()):
        cty, lbl, latest_ym, latest_val = pts[-1]
        by_ym = {ym: v for _, _, ym, v in pts}
        ly, lm = int(latest_ym[:4]), int(latest_ym[5:7])

        def _pct_change(years_back: int) -> float | None:
            target = f"{ly - years_back:04d}-{lm:02d}"
            base = by_ym.get(target)
            if base is None or base <= 0:
                return None
            return round(((latest_val / base) - 1.0) * 100.0, 2)

        summary.append(
            {
                "series_id": sid,
                "country": cty,
                "label": lbl,
                "latest_month": latest_ym,
                "latest_index": round(latest_val, 2),
                "yoy_pct": _pct_change(1),
                "cum_3yr_pct": _pct_change(3),
                "cum_5yr_pct": _pct_change(5),
                "observations": len(pts),
                "truth_tag": "MEASURED",
            }
        )
    return summary


def run_actuarial_gap_lab(
    metros: tuple[str, ...] = ELIGIBLE_METROS,
    silo_dir: Path | None = None,
    main_dir: Path | None = None,
) -> dict[str, Any]:
    """Run Gate G3/G4 Intelligence Lens #2 (Actuarial & Insurance Gap Lab) on measured-exposure metros + public actuarial datasets."""
    if silo_dir is None:
        silo_dir = load_policy().local_silo_dir
    if main_dir is None:
        main_dir = get_project_main_dir()

    metro_reports: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    for mid in metros:
        report, rows = _evaluate_metro(mid, silo_dir=silo_dir, target_col="total_crashes")
        metro_reports.append(report)
        all_rows.extend(rows)

    uk_valuation = _compute_uk_ras4001_valuation(silo_dir)
    france_mtpl = _compute_france_mtpl_benchmark(silo_dir)
    macro_inflation = _compute_macro_insurance_inflation(silo_dir)

    out_data_dir = silo_dir / "lenses" / LENS_ID
    out_data_dir.mkdir(parents=True, exist_ok=True)
    res_pq = out_data_dir / "residuals.parquet"
    tmp_pq = out_data_dir / ".residuals.tmp.parquet"
    pq.write_table(pa.Table.from_pylist(all_rows), tmp_pq, compression="zstd", compression_level=6)
    tmp_pq.replace(res_pq)

    results = {
        "lens_id": LENS_ID,
        "title": "Actuarial & Insurance Gap Lab — Physical-Risk GLM, Official Loss Valuation & Open MTPL Pricing",
        "gate": "G4",
        "wip_slot": "2 / 2",
        "disclaimer": (
            "CONSTITUTION ART. 9 RESEARCH-ONLY DISCLAIMER: Built strictly on open public geospatial "
            "(OSM), government crash/traffic/valuation datasets (UK DfT STATS19 + AADF + RAS4001, "
            "NYC Open Data NYPD + NYC DOT, US BLS/FRED, UK ONS MM23), and CC0 open actuarial benchmark "
            "(OpenML freMTPL2). Zero proprietary insurer data, zero quote scraping, zero PII. Not an "
            "insurance underwriting, pricing, or actuarial advisory tool."
        ),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "metros_evaluated": list(metros),
        "total_cells_modeled": len(all_rows),
        "metro_reports": metro_reports,
        "uk_ras4001_london_valuation": uk_valuation,
        "france_mtpl_benchmark": france_mtpl,
        "macro_insurance_inflation": macro_inflation,
    }
    results_p = out_data_dir / "results.json"
    results_p.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    lens_repo_dir = main_dir / "lenses" / LENS_ID
    lens_repo_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "lens_id": LENS_ID,
        "title": "Actuarial & Insurance Gap Lab — Physical-Risk GLM, RAS4001 Loss Valuation & Open MTPL",
        "gate": "G4",
        "status": "active",
        "wip_slot": 2,
        "metros": list(metros),
        "cells_modeled": len(all_rows),
        "public_insurance_datasets": ["uk_dft_ras4001_valuation", "eu_fremtpl2_freq", "macro_insurance_inflation"],
        "truth_tags": [
            "MEASURED (Layer-0 geometry + Layer-1 exposure + RAS4001 + BLS/ONS + CC0 freMTPL2)",
            "MEASURED_RESIDUAL (5-fold OOF GLM)",
        ],
        "art9_public_data_only": True,
        "results_path": str(results_p),
        "residuals_parquet": str(res_pq),
        "built_at": results["generated_at"],
    }
    (lens_repo_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return results
