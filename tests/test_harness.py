"""Unit and live-data integration tests for MargaGrid Gate G0."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
from pydantic import ValidationError

from margagrid.policy import PolicyViolationError, SiloPolicy, check_disk_floor, check_silo_cap, load_policy
from margagrid.schemas import RoadEdgeSample


def test_policy_disk_floor_violation(tmp_path: Path) -> None:
    policy = SiloPolicy(
        disk_root="/",
        disk_floor_gb=999999.0,
        local_silo_dir=tmp_path,
        local_silo_cap_gb=25.0,
        scratch_cap_gb=6.0,
        max_workers=6,
        ram_cap_gb=32.0,
        drive_remote="gdrive:margagrid-lake",
        max_active_lenses=2,
        max_active_regions=3,
    )
    with pytest.raises(PolicyViolationError, match="below floor"):
        check_disk_floor(policy)


def test_policy_silo_cap_violation(tmp_path: Path) -> None:
    sample_file = tmp_path / "blob.bin"
    sample_file.write_bytes(b"x" * 1024 * 1024)
    policy = SiloPolicy(
        disk_root="/",
        disk_floor_gb=1.0,
        local_silo_dir=tmp_path,
        local_silo_cap_gb=0.0001,
        scratch_cap_gb=6.0,
        max_workers=6,
        ram_cap_gb=32.0,
        drive_remote="gdrive:margagrid-lake",
        max_active_lenses=2,
        max_active_regions=3,
    )
    with pytest.raises(PolicyViolationError, match="exceeding cap"):
        check_silo_cap(policy)


def test_schema_truth_tag_enforcement() -> None:
    with pytest.raises(ValidationError):
        RoadEdgeSample(
            edge_id="sg:w1",
            way_id=1,
            highway_class="primary",
            is_drivable=True,
            is_highway=False,
            length_m=120.0,
            mid_lat=1.28,
            mid_lon=103.85,
            h3_r8="886520db3bfffff",
            lanes=2,
            maxspeed_kph=50,
            oneway=True,
            truth_tag="MADE_UP",  # type: ignore[arg-type]
        )


def test_live_compiled_spines_and_crashes() -> None:
    policy = load_policy()
    silo = policy.local_silo_dir

    con = duckdb.connect(database=":memory:")
    for region in ("singapore", "san_francisco", "greater_london"):
        edges = silo / "spine" / region / "edges.parquet"
        controls = silo / "spine" / region / "controls.parquet"
        signals = silo / "spine" / region / "signals.parquet"
        manifest = silo / "spine" / region / "manifest.json"
        assert edges.exists(), f"Missing {edges}"
        assert controls.exists(), f"Missing {controls}"
        assert signals.exists(), f"Missing {signals}"
        assert manifest.exists(), f"Missing {manifest}"
        m = json.loads(manifest.read_text(encoding="utf-8"))
        assert m["edge_count"] > 1000
        assert m["total_road_km"] > 50
        assert m["control_count"] > 1000
        assert "maxspeed_measured_pct" in m["epistemic_coverage"]
        assert set(m["epistemic_profile"]) >= {"have_measured", "estimated_inferred", "would_love_to_have"}
        edge_cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM '{edges.as_posix()}'").fetchall()}
        assert {"maxspeed_truth", "lanes_truth", "is_private", "lit", "turn_lanes", "maxheight_m", "maxweight_t"}.issubset(edge_cols)

    crashes_dir = silo / "reality" / "crashes"
    fars = crashes_dir / "us_fars_2024_crashes.parquet"
    crss = crashes_dir / "us_crss_2024_crashes.parquet"
    uk = crashes_dir / "uk_stats19_2024_crashes.parquet"
    assert fars.exists()
    assert crss.exists()
    assert uk.exists()

    fars_cnt = con.execute(f"SELECT COUNT(*) FROM '{fars.as_posix()}'").fetchone()[0]
    crss_cnt = con.execute(f"SELECT COUNT(*) FROM '{crss.as_posix()}'").fetchone()[0]
    uk_cnt = con.execute(f"SELECT COUNT(*) FROM '{uk.as_posix()}'").fetchone()[0]
    assert fars_cnt > 25000
    assert crss_cnt > 30000
    assert uk_cnt > 50000

    # Real H3-r8 spatial join: UK STATS19 onto Greater London road spine
    lon_edges = silo / "spine" / "greater_london" / "edges.parquet"
    lon_join_cnt = con.execute(
        f"""
        SELECT COUNT(DISTINCT c.event_id)
        FROM '{uk.as_posix()}' c
        JOIN (SELECT DISTINCT h3_r8 FROM '{lon_edges.as_posix()}') e
          ON c.h3_r8 = e.h3_r8
        WHERE c.has_valid_coords
        """
    ).fetchone()[0]
    assert lon_join_cnt > 5000

    # Real H3-r8 spatial join: US FARS 2024 onto San Francisco road spine
    sf_edges = silo / "spine" / "san_francisco" / "edges.parquet"
    sf_join_cnt = con.execute(
        f"""
        SELECT COUNT(DISTINCT c.event_id)
        FROM '{fars.as_posix()}' c
        JOIN (SELECT DISTINCT h3_r8 FROM '{sf_edges.as_posix()}') e
          ON c.h3_r8 = e.h3_r8
        WHERE c.has_valid_coords
        """
    ).fetchone()[0]
    assert sf_join_cnt >= 5

    # Overnight + Gate G-C + Global Tier-1 multi-continent spines (25 spines across 6 regions)
    expected_spines = {
        "singapore", "san_francisco", "greater_london",
        "india_mumbai", "india_bengaluru", "india_delhi_ncr", "india_nh_backbone",
        "india_chennai", "india_hyderabad", "india_pune", "india_kolkata", "india_ahmedabad",
        "new_york", "chicago", "toronto", "vancouver", "barcelona", "paris", "berlin",
        "sao_paulo", "bogota", "jakarta", "bangkok", "johannesburg", "nairobi",
    }
    present_spines = {p.parent.name for p in (silo / "spine").glob("*/manifest.json")}
    assert expected_spines.issubset(present_spines)

    for y in range(2019, 2025):
        assert (crashes_dir / f"us_fars_{y}_crashes.parquet").exists()
    for y in range(2021, 2025):
        assert (crashes_dir / f"us_crss_{y}_crashes.parquet").exists()
        assert (crashes_dir / f"uk_stats19_{y}_crashes.parquet").exists()
        assert (crashes_dir / f"uk_stats19_{y}_vehicles.parquet").exists()
    for y in (2023, 2024):
        assert (crashes_dir / f"uk_stats19_{y}_casualties.parquet").exists()
    assert (crashes_dir / "us_sf_injury_2020_2025_crashes.parquet").exists()
    assert (crashes_dir / "us_nyc_collisions_2023_2025_crashes.parquet").exists()
    assert (crashes_dir / "us_chicago_crashes_recent_crashes.parquet").exists()
    assert (crashes_dir / "ca_toronto_ksi_crashes.parquet").exists()
    assert (crashes_dir / "es_barcelona_2025_crashes.parquet").exists()
    assert (crashes_dir / "fr_baac_2024_crashes.parquet").exists()
    assert (crashes_dir / "de_unfallatlas_2024_crashes.parquet").exists()
    assert (crashes_dir / "br_prf_2024_crashes.parquet").exists()
    assert (crashes_dir / "br_prf_2025_crashes.parquet").exists()

    aadf_pq = silo / "reality" / "exposure" / "uk_dft_aadf_exposure.parquet"
    nyc_exp_pq = silo / "reality" / "exposure" / "us_nyc_dot_traffic_exposure.parquet"
    assert aadf_pq.exists()
    assert nyc_exp_pq.exists()
    assert con.execute(f"SELECT COUNT(*) FROM '{aadf_pq.as_posix()}'").fetchone()[0] > 100000
    assert con.execute(f"SELECT COUNT(*) FROM '{nyc_exp_pq.as_posix()}'").fetchone()[0] >= 100

    # Gate G2/G4 snapped crash & exposure tables (8 multi-continent cities)
    snapped_dir = silo / "reality" / "snapped"
    for city in ("greater_london", "new_york", "san_francisco", "chicago", "toronto", "barcelona", "paris", "berlin"):
        spq = snapped_dir / f"{city}_snapped_crashes.parquet"
        assert spq.exists(), f"Missing snapped crashes for {city}"
        snapped_cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM '{spq.as_posix()}'").fetchall()}
        assert {"edge_id", "snap_dist_m", "snap_quality", "nearest_signal_node_id", "within_30m_signal"}.issubset(snapped_cols)

    # Gate G4 public actuarial & insurance risk tables (Constitution Art. 9)
    ins_dir = silo / "reality" / "insurance"
    assert (ins_dir / "eu_fremtpl2_freq.parquet").exists()
    assert (ins_dir / "eu_fremtpl2_sev.parquet").exists()
    assert (ins_dir / "uk_dft_ras4001_valuation.parquet").exists()
    assert (ins_dir / "macro_insurance_inflation.parquet").exists()

    # Gate G5 + Global Tier-1 multimodal rail/port/air spines & open freight/safety reality ledger
    mm_dir = silo / "multimodal"
    for gw in (
        "india_national", "singapore", "greater_london", "new_york", "chicago", "toronto", "vancouver",
        "sao_paulo", "bogota", "jakarta", "bangkok", "johannesburg", "nairobi",
    ):
        assert (mm_dir / gw / "rail_edges.parquet").exists(), f"Missing multimodal rail for {gw}"
        assert (mm_dir / gw / "hubs.parquet").exists(), f"Missing multimodal hubs for {gw}"
        assert (mm_dir / gw / "manifest.json").exists(), f"Missing multimodal manifest for {gw}"
    fr_dir = silo / "reality" / "freight"
    assert (fr_dir / "us_bts_fred_freight_indices.parquet").exists()
    assert (fr_dir / "us_bts_border_freight.parquet").exists()
    assert (fr_dir / "global_worldbank_freight.parquet").exists()
    assert (silo / "reality" / "safety" / "global_worldbank_road_safety.parquet").exists()

    bench_p = silo / "analytics" / "benchmarks.json"
    assert bench_p.exists()
    bench = json.loads(bench_p.read_text(encoding="utf-8"))
    assert len(bench["regional_scarcity"]) == 6
    assert {r["geography"] for r in bench["regional_scarcity"]} == {
        "North America", "Western Europe", "India", "SE Asia", "South America", "Africa",
    }
    assert len(bench["us_fars_annual"]) == 6
    assert len(bench["us_vehicle_mix_comparison"]) >= 10
    assert len(bench["us_body_type_lethality"]) >= 6
    assert len(bench["uk_vru_lethality"]) >= 5
    assert len(bench["london_exposure_risk"]) >= 10
    assert len(bench["nyc_exposure_risk"]) >= 10
    assert len(bench["snapped_city_profiles"]) >= 2
    assert len(bench["data_scarcity_tax"]["exposure_rank_distortion"]) >= 2
    assert set(bench["municipal_hotspots"]) >= {"san_francisco", "new_york", "chicago", "toronto", "barcelona", "paris", "berlin"}

    # Gate G3 Metro Packs (<= 3 active regions: NA/Europe/Singapore) & WIP-capped Intelligence Lenses (<= 2)
    for metro_id in ("greater_london", "new_york", "singapore"):
        mp = silo / "metros" / metro_id
        assert (mp / "cells_h3.parquet").exists()
        assert (mp / "corridors.parquet").exists()
        assert (mp / "manifest.json").exists()
    active_metros = sorted(p.parent.name for p in (silo / "metros").glob("*/manifest.json"))
    assert active_metros == ["greater_london", "new_york", "singapore"]
    assert (silo / "lenses" / "urban_av_sim_v2" / "scenarios.parquet").exists()
    assert (silo / "lenses" / "actuarial_gap_lab" / "residuals.parquet").exists()

    av_results = json.loads((silo / "lenses" / "urban_av_sim_v2" / "results.json").read_text(encoding="utf-8"))
    assert av_results["scenario_count"] == 168
    assert av_results["metros_evaluated"] == ["new_york", "greater_london", "singapore"]
    assert av_results["practical_full_av_penetration_pct"] == 90
    for ms in av_results["metro_summaries"]:
        s90_leg = ms["scen_90_legacy_solo_current_ev"]
        s90_curr = ms["scen_90_new_rules_current_ev"]
        s90_long = ms["scen_90_new_rules_long_life_ev"]
        s100_long = ms["scen_100_new_rules_long_life_ev"]
        assert s90_long["person_capacity_multiplier"] < s100_long["person_capacity_multiplier"]
        assert s90_long["person_capacity_multiplier"] > s90_leg["person_capacity_multiplier"]
        assert s90_long["vehicles_needed_for_baseline_demand_ratio"] < 0.70
        assert s90_long["scenario_cost_per_pax_km_usd"] < s90_curr["scenario_cost_per_pax_km_usd"]
        assert s90_long["scenario_cost_per_pax_km_usd"] < s90_long["baseline_cost_per_pax_km_usd"]
        assert s90_long["same_dollar_person_km_multiplier"] > 2.5
        assert s90_long["median_person_km_gain_pct"] > 25.0
        assert s90_long["fleet_active_hours_per_day"] >= 14.0
    con.close()
