"""Unit and integration tests for MargaGrid extensible dashboard server."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from margagrid.dashboard_server import (
    DashboardApp,
    build_overview,
    make_handler,
    query_reality_detail,
    query_spine_detail,
)
from margagrid.policy import SiloPolicy, load_policy


def test_dynamic_autodiscovery_expands_with_new_manifests(tmp_path: Path) -> None:
    main_dir = tmp_path / "main"
    silo_dir = tmp_path / "silo"
    (main_dir / "config").mkdir(parents=True)
    (main_dir / "data_audit").mkdir(parents=True)
    (main_dir / "lenses" / "custom_lens").mkdir(parents=True)
    (silo_dir / "spine" / "demo_city").mkdir(parents=True)
    (silo_dir / "reality" / "traffic").mkdir(parents=True)
    (silo_dir / "metros" / "demo_metro").mkdir(parents=True)

    (main_dir / "config" / "gate_approvals.yaml").write_text(
        "gates:\n  G0:\n    name: Kickstart\n    status: approved\n",
        encoding="utf-8",
    )
    (main_dir / "SOURCES.lock.yaml").write_text("schema_version: 1\nsources: {}\n", encoding="utf-8")
    (main_dir / "CONSTITUTION.md").write_text("## Article 1 — Test\nCanonical key.\n", encoding="utf-8")
    (main_dir / "IDEAS_BACKLOG.md").write_text("### 1. Demo Idea\n- **Question:** Works?\n", encoding="utf-8")
    (main_dir / "data_audit" / "demo.yaml").write_text(
        "region_id: demo\ngeography: Test\ndimensions:\n  osm_completeness: available_high_res\n",
        encoding="utf-8",
    )
    (main_dir / "lenses" / "custom_lens" / "manifest.json").write_text(
        json.dumps({"lens_id": "custom_lens", "title": "Custom Lens"}),
        encoding="utf-8",
    )
    (silo_dir / "metros" / "demo_metro" / "manifest.json").write_text(
        json.dumps({"metro_id": "demo_metro"}),
        encoding="utf-8",
    )
    (silo_dir / "spine" / "demo_city" / "manifest.json").write_text(
        json.dumps({"region_id": "demo_city", "edge_count": 10, "drivable_edge_count": 8, "signal_count": 1, "total_road_km": 1.5, "truth_tag": "MEASURED"}),
        encoding="utf-8",
    )
    pq.write_table(
        pa.table({"edge_id": ["e1"], "h3_r8": ["8828308281fffff"], "highway_class": ["primary"], "is_drivable": [True], "length_m": [1500.0], "maxspeed_kph": [50], "lanes": [2], "name": ["Main"]}),
        silo_dir / "spine" / "demo_city" / "edges.parquet",
    )
    (silo_dir / "reality" / "traffic" / "demo_counts_manifest.json").write_text(
        json.dumps({"dataset_id": "demo_counts", "country": "US", "year": 2025, "row_count": 5, "valid_coord_count": 0, "vehicle_row_count": 0, "geocoding_level": "corridor"}),
        encoding="utf-8",
    )

    policy = SiloPolicy(
        disk_root="/",
        disk_floor_gb=1.0,
        local_silo_dir=silo_dir,
        local_silo_cap_gb=25.0,
        scratch_cap_gb=6.0,
        max_workers=4,
        ram_cap_gb=8.0,
        drive_remote="gdrive:margagrid-lake",
        max_active_lenses=2,
        max_active_regions=3,
    )
    ov = build_overview(main_dir, policy)
    assert ov["counts"]["spines"] == 1
    assert ov["counts"]["reality_datasets"] == 1
    assert ov["counts"]["lenses"] == 1
    assert ov["counts"]["metros"] == 1
    assert ov["reality"][0]["category"] == "traffic"
    assert ov["spines"][0]["region_id"] == "demo_city"


def test_slug_validation_blocks_traversal() -> None:
    policy = load_policy()
    with pytest.raises(ValueError):
        query_spine_detail(policy.local_silo_dir, "../etc")
    with pytest.raises(ValueError):
        query_reality_detail(policy.local_silo_dir, "bad/slug")


def test_live_dashboard_http_endpoints() -> None:
    app = DashboardApp()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as r:
            health = json.loads(r.read().decode("utf-8"))
        assert health["ok"] is True
        assert health["spines"] >= 14
        assert health["reality_datasets"] >= 17

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview") as r:
            ov = json.loads(r.read().decode("utf-8"))
        assert len(ov["spines"]) >= 25
        assert len(ov["reality"]) >= 40
        assert len(ov["data_audits"]) >= 10

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/benchmarks") as r:
            bench = json.loads(r.read().decode("utf-8"))
        assert len(bench["regional_scarcity"]) == 6
        assert len(bench["us_fars_annual"]) == 6
        assert len(bench["us_vehicle_mix_comparison"]) >= 10
        assert len(bench["us_body_type_lethality"]) >= 6
        assert len(bench["uk_vru_lethality"]) >= 5
        assert len(bench["london_vehicle_mix"]) == 6
        assert len(bench["london_exposure_risk"]) >= 10
        assert len(bench["nyc_exposure_risk"]) >= 10
        assert len(bench["snapped_city_profiles"]) >= 2
        assert len(bench["data_scarcity_tax"]["exposure_rank_distortion"]) >= 2

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/spine/san_francisco") as r:
            sf = json.loads(r.read().decode("utf-8"))
        assert sf["manifest"]["region_id"] == "san_francisco"
        assert len(sf["highway_classes"]) > 0
        assert sf["manifest"]["control_type_counts"]["stop"] > 0
        assert sf["epistemic_breakdown"]["maxspeed_measured_km"] > 0
        assert len(sf["epistemic_breakdown"]["controls_per_100km"]) > 0

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/reality/us_fars_2024") as r:
            fars = json.loads(r.read().decode("utf-8"))
        assert fars["manifest"]["dataset_id"] == "us_fars_2024"
        assert len(fars["hourly"]) == 24

        # Gate G3-G5 WIP-capped Metro Packs, 2 Active Intelligence Lenses, Public Actuarial & Multimodal/Freight
        assert ov["active_gate"] == "G5"
        assert len(ov["metros"]) == 3
        assert len(ov["lenses"]) == 2
        assert len(ov["lenses"]) <= ov["policy"]["max_active_lenses"]
        mm_b = bench.get("multimodal_freight") or {}
        assert len(mm_b.get("multimodal_spines", [])) >= 13
        assert len(mm_b.get("us_freight_macro_trends", [])) >= 5
        assert len(mm_b.get("na_border_freight_gateways", [])) >= 5
        assert len(mm_b.get("global_8_country_freight", [])) >= 23
        assert len(mm_b.get("regional_freight_safety", [])) == 6

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lens/urban_av_sim_v2") as r:
            av = json.loads(r.read().decode("utf-8"))
        assert av["manifest"]["lens_id"] == "urban_av_sim_v2"
        assert av["results"]["scenario_count"] == 168
        assert av["results"]["metros_evaluated"] == ["new_york", "greater_london", "singapore"]
        assert len(av["results"]["metro_summaries"]) == 3
        assert len(av["results"]["vehicle_mix_comparisons"]) == 3
        assert len(av["results"]["tco_breakdowns"]) == 3

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
            index_html = r.read().decode("utf-8")
        assert "tab-simulator" in index_html
        assert "./static/simulator.js" in index_html

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/simulator.js") as r:
            sim_js = r.read().decode("utf-8")
        assert "MargaGridSimulator" in sim_js

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lens/actuarial_gap_lab") as r:
            act = json.loads(r.read().decode("utf-8"))
        assert act["manifest"]["lens_id"] == "actuarial_gap_lab"
        assert act["manifest"]["art9_public_data_only"] is True
        assert len(act["results"]["metro_reports"]) == 2
        assert all(rep["d2_oos_total_vs_const"] > 0.4 for rep in act["results"]["metro_reports"])
        assert act["results"]["uk_ras4001_london_valuation"]["london_annualized_total_loss_gbp_m"] > 500
        assert act["results"]["france_mtpl_benchmark"]["policies"] > 600000
        assert len(act["results"]["macro_insurance_inflation"]) >= 5

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/spine/..%2Fetc")
        assert exc_info.value.code == 400

        with pytest.raises(urllib.error.HTTPError) as exc_lens:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lens/..%2Fetc")
        assert exc_lens.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
