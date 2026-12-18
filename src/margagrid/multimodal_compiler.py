"""Gate G5 Layer-0 Multimodal Spine Compiler (Rail, Ports, Aeroways & Logistics Hubs).

Streams `.osm.pbf` extracts via `pyosmium` C++ `KeyFilter` in a single pass to extract
non-road freight and intermodal infrastructure onto canonical `h3_r8` keys without
forking road spines (Constitution Art. 1, 2, 7):

  - `rail_edges.parquet`: `railway` ways (`rail`, `freight`, `spur`, `siding`, `yard`,
    `subway`, `light_rail`, `tram`, `narrow_gauge`), with `usage` (`main`/`branch`/`freight`/
    `industrial`), `electrified`, `gauge`, `maxspeed_kph`, `bridge`, `tunnel`, `length_m`, `h3_r8`.
  - `hubs.parquet`: multimodal transfer & freight nodes/centroids (`rail_station`, `rail_yard`,
    `port_terminal`, `ferry_terminal`, `airport_aerodrome`, `air_cargo_terminal`, `logistics_warehouse`)
    with `lat`, `lon`, `h3_r8`, `name`, `iata`, `operator`, `truth_tag = 'MEASURED'`.
  - `manifest.json`: summary telemetry & provenance auto-discovered by MargaGrid Observatory.
"""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
from typing import Any

import h3
import osmium
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.osm_compiler import haversine_m, sha256_file


def _parse_rail_speed_kph(raw: str | None) -> int | None:
    if not raw:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    is_mph = "mph" in s
    num_tok = ""
    for ch in s:
        if ch.isdigit() or ch == ".":
            num_tok += ch
        elif num_tok:
            break
    if not num_tok:
        return None
    try:
        v = float(num_tok)
    except ValueError:
        return None
    if is_mph:
        v *= 1.60934
    iv = int(round(v))
    return iv if 5 <= iv <= 400 else None

RAIL_CLASSES = {
    "rail",
    "light_rail",
    "subway",
    "tram",
    "narrow_gauge",
    "monorail",
    "preserved",
    "construction",
}
FREIGHT_RAIL_USAGES = {"freight", "industrial", "military", "yard", "siding", "spur"}
AEROWAY_HUB_TAGS = {"aerodrome", "terminal", "helipad", "cargo_terminal"}


def _classify_hub(tags: dict[str, str]) -> tuple[str, str] | None:
    """Return (hub_type, mode) for multimodal freight/intermodal nodes or areas."""
    rw = tags.get("railway", "")
    aw = tags.get("aeroway", "")
    am = tags.get("amenity", "")
    lu = tags.get("landuse", "")
    ind = tags.get("industrial", "")
    bld = tags.get("building", "")
    sm = tags.get("seamark:type", "")

    if aw in AEROWAY_HUB_TAGS or tags.get("iata"):
        if "cargo" in (tags.get("name", "").lower() + " " + aw):
            return ("air_cargo_terminal", "air")
        return ("airport_aerodrome" if aw == "aerodrome" or tags.get("iata") else "air_terminal", "air")
    if (
        ind == "port"
        or lu == "port"
        or am == "ferry_terminal"
        or sm in {"harbour", "berth", "port"}
        or tags.get("harbour") == "yes"
        or tags.get("cargo") in {"container", "containers", "bulk", "freight"}
    ):
        if am == "ferry_terminal":
            return ("ferry_terminal", "maritime")
        return ("port_terminal", "maritime")
    if rw in {"yard", "freight_station", "container_terminal", "marshalling_yard"} or (
        rw == "station" and tags.get("station") == "freight"
    ):
        return ("rail_freight_yard", "rail")
    if rw in {"station", "halt"}:
        return ("rail_station", "rail")
    if bld == "warehouse" or ind in {"logistics", "warehouse", "depot"} or lu == "depot":
        return ("logistics_warehouse", "freight_road")
    return None


def compile_multimodal_from_pbf(
    pbf_path: Path,
    region_id: str,
    out_dir: Path,
    bbox: tuple[float, float, float, float] | None = None,
    source_sha: str | None = None,
) -> dict[str, Any]:
    """Single-pass pyosmium extraction of rail edges + multimodal port/air/rail/logistics hubs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sha = source_sha or sha256_file(pbf_path)

    rail_cols: dict[str, list[Any]] = {
        "rail_edge_id": [],
        "region_id": [],
        "way_id": [],
        "railway_class": [],
        "usage": [],
        "service": [],
        "is_freight_candidate": [],
        "electrified": [],
        "gauge_mm": [],
        "maxspeed_kph": [],
        "bridge": [],
        "tunnel": [],
        "length_m": [],
        "mid_lat": [],
        "mid_lon": [],
        "h3_r8": [],
        "name": [],
        "operator": [],
        "truth_tag": [],
    }
    hub_cols: dict[str, list[Any]] = {
        "hub_id": [],
        "region_id": [],
        "osm_type": [],
        "osm_id": [],
        "hub_type": [],
        "mode": [],
        "name": [],
        "iata": [],
        "operator": [],
        "cargo": [],
        "lat": [],
        "lon": [],
        "h3_r8": [],
        "truth_tag": [],
    }

    min_lat, min_lon, max_lat, max_lon = bbox if bbox else (-90.0, -180.0, 90.0, 180.0)
    use_bbox = bbox is not None

    def _in_bbox(la: float, lo: float) -> bool:
        if not use_bbox:
            return True
        return min_lat <= la <= max_lat and min_lon <= lo <= max_lon

    key_filter = osmium.filter.KeyFilter(
        "railway",
        "aeroway",
        "iata",
        "industrial",
        "seamark:type",
        "harbour",
        "cargo",
        "ferry",
    )

    rail_class_km: dict[str, float] = {}
    hub_type_counts: dict[str, int] = {}
    total_rail_km = 0.0
    freight_rail_km = 0.0
    electrified_km = 0.0

    fp = osmium.FileProcessor(str(pbf_path)).with_locations().with_filter(key_filter)
    for obj in fp:
        if obj.is_node():
            if not obj.location.valid():
                continue
            la, lo = float(obj.location.lat), float(obj.location.lon)
            if not _in_bbox(la, lo):
                continue
            tags = {k: v for k, v in obj.tags}
            hub = _classify_hub(tags)
            if hub is not None:
                htype, mode = hub
                # Skip unnamed micro-warehouses to keep hub ledger high-signal
                if htype == "logistics_warehouse" and not tags.get("name") and not tags.get("operator"):
                    continue
                hub_cols["hub_id"].append(f"{region_id}:n{obj.id}")
                hub_cols["region_id"].append(region_id)
                hub_cols["osm_type"].append("node")
                hub_cols["osm_id"].append(int(obj.id))
                hub_cols["hub_type"].append(htype)
                hub_cols["mode"].append(mode)
                hub_cols["name"].append(tags.get("name") or tags.get("ref") or None)
                hub_cols["iata"].append(tags.get("iata") or None)
                hub_cols["operator"].append(tags.get("operator") or None)
                hub_cols["cargo"].append(tags.get("cargo") or None)
                hub_cols["lat"].append(round(la, 6))
                hub_cols["lon"].append(round(lo, 6))
                hub_cols["h3_r8"].append(h3.latlng_to_cell(la, lo, 8))
                hub_cols["truth_tag"].append("MEASURED")
                hub_type_counts[htype] = hub_type_counts.get(htype, 0) + 1
        elif obj.is_way():
            tags = {k: v for k, v in obj.tags}
            rw = tags.get("railway", "")
            pts = [(float(n.lat), float(n.lon)) for n in obj.nodes if n.location.valid()]
            if len(pts) < 2:
                continue

            # 1. Rail linear edge extraction
            if rw in RAIL_CLASSES:
                mid_i = len(pts) // 2
                m_lat, m_lon = pts[mid_i]
                if not _in_bbox(m_lat, m_lon):
                    continue
                seg_m = 0.0
                for (la1, lo1), (la2, lo2) in zip(pts[:-1], pts[1:]):
                    seg_m += haversine_m(la1, lo1, la2, lo2)
                if seg_m < 1.0:
                    continue
                usage = (tags.get("usage") or "").strip().lower()
                service = (tags.get("service") or "").strip().lower()
                is_freight = (
                    rw == "rail"
                    and (
                        usage in FREIGHT_RAIL_USAGES
                        or service in {"yard", "spur", "siding"}
                        or tags.get("freight") == "yes"
                        or usage in {"main", "branch", ""}
                    )
                )
                elec = (tags.get("electrified") or "").strip().lower()
                is_elec = elec not in {"", "no", "none"}
                ms_val = _parse_rail_speed_kph(tags.get("maxspeed"))
                gauge_raw = (tags.get("gauge") or "").strip().split(";")[0]
                gauge_mm = int(gauge_raw) if gauge_raw.isdigit() else None
                br = (tags.get("bridge") or "").lower() not in {"", "no", "false"}
                tu = (tags.get("tunnel") or "").lower() not in {"", "no", "false"}

                km = seg_m / 1000.0
                total_rail_km += km
                if is_freight:
                    freight_rail_km += km
                if is_elec:
                    electrified_km += km
                rail_class_km[rw] = rail_class_km.get(rw, 0.0) + km

                rail_cols["rail_edge_id"].append(f"{region_id}:rw{obj.id}")
                rail_cols["region_id"].append(region_id)
                rail_cols["way_id"].append(int(obj.id))
                rail_cols["railway_class"].append(rw)
                rail_cols["usage"].append(usage or None)
                rail_cols["service"].append(service or None)
                rail_cols["is_freight_candidate"].append(bool(is_freight))
                rail_cols["electrified"].append(elec or None)
                rail_cols["gauge_mm"].append(gauge_mm)
                rail_cols["maxspeed_kph"].append(ms_val)
                rail_cols["bridge"].append(br)
                rail_cols["tunnel"].append(tu)
                rail_cols["length_m"].append(round(seg_m, 2))
                rail_cols["mid_lat"].append(round(m_lat, 6))
                rail_cols["mid_lon"].append(round(m_lon, 6))
                rail_cols["h3_r8"].append(h3.latlng_to_cell(m_lat, m_lon, 8))
                rail_cols["name"].append(tags.get("name") or tags.get("ref") or None)
                rail_cols["operator"].append(tags.get("operator") or None)
                rail_cols["truth_tag"].append("MEASURED")
                continue

            # 2. Polygon / way multimodal hubs (airports, ports, terminals, major warehouses)
            hub = _classify_hub(tags)
            if hub is not None:
                htype, mode = hub
                c_lat = sum(p[0] for p in pts) / len(pts)
                c_lon = sum(p[1] for p in pts) / len(pts)
                if not _in_bbox(c_lat, c_lon):
                    continue
                if htype == "logistics_warehouse" and not tags.get("name") and not tags.get("operator"):
                    continue
                hub_cols["hub_id"].append(f"{region_id}:w{obj.id}")
                hub_cols["region_id"].append(region_id)
                hub_cols["osm_type"].append("way")
                hub_cols["osm_id"].append(int(obj.id))
                hub_cols["hub_type"].append(htype)
                hub_cols["mode"].append(mode)
                hub_cols["name"].append(tags.get("name") or tags.get("ref") or None)
                hub_cols["iata"].append(tags.get("iata") or None)
                hub_cols["operator"].append(tags.get("operator") or None)
                hub_cols["cargo"].append(tags.get("cargo") or None)
                hub_cols["lat"].append(round(c_lat, 6))
                hub_cols["lon"].append(round(c_lon, 6))
                hub_cols["h3_r8"].append(h3.latlng_to_cell(c_lat, c_lon, 8))
                hub_cols["truth_tag"].append("MEASURED")
                hub_type_counts[htype] = hub_type_counts.get(htype, 0) + 1

    rail_pq = out_dir / "rail_edges.parquet"
    rail_tmp = out_dir / ".rail_edges.tmp.parquet"
    rail_tbl = pa.table(
        {
            "rail_edge_id": pa.array(rail_cols["rail_edge_id"], type=pa.string()),
            "region_id": pa.array(rail_cols["region_id"], type=pa.string()),
            "way_id": pa.array(rail_cols["way_id"], type=pa.int64()),
            "railway_class": pa.array(rail_cols["railway_class"], type=pa.string()),
            "usage": pa.array(rail_cols["usage"], type=pa.string()),
            "service": pa.array(rail_cols["service"], type=pa.string()),
            "is_freight_candidate": pa.array(rail_cols["is_freight_candidate"], type=pa.bool_()),
            "electrified": pa.array(rail_cols["electrified"], type=pa.string()),
            "gauge_mm": pa.array(rail_cols["gauge_mm"], type=pa.int32()),
            "maxspeed_kph": pa.array(rail_cols["maxspeed_kph"], type=pa.int32()),
            "bridge": pa.array(rail_cols["bridge"], type=pa.bool_()),
            "tunnel": pa.array(rail_cols["tunnel"], type=pa.bool_()),
            "length_m": pa.array(rail_cols["length_m"], type=pa.float64()),
            "mid_lat": pa.array(rail_cols["mid_lat"], type=pa.float64()),
            "mid_lon": pa.array(rail_cols["mid_lon"], type=pa.float64()),
            "h3_r8": pa.array(rail_cols["h3_r8"], type=pa.string()),
            "name": pa.array(rail_cols["name"], type=pa.string()),
            "operator": pa.array(rail_cols["operator"], type=pa.string()),
            "truth_tag": pa.array(rail_cols["truth_tag"], type=pa.string()),
        }
    )
    pq.write_table(rail_tbl, rail_tmp, compression="zstd", compression_level=6)
    rail_tmp.replace(rail_pq)

    hubs_pq = out_dir / "hubs.parquet"
    hubs_tmp = out_dir / ".hubs.tmp.parquet"
    hubs_tbl = pa.table(
        {
            "hub_id": pa.array(hub_cols["hub_id"], type=pa.string()),
            "region_id": pa.array(hub_cols["region_id"], type=pa.string()),
            "osm_type": pa.array(hub_cols["osm_type"], type=pa.string()),
            "osm_id": pa.array(hub_cols["osm_id"], type=pa.int64()),
            "hub_type": pa.array(hub_cols["hub_type"], type=pa.string()),
            "mode": pa.array(hub_cols["mode"], type=pa.string()),
            "name": pa.array(hub_cols["name"], type=pa.string()),
            "iata": pa.array(hub_cols["iata"], type=pa.string()),
            "operator": pa.array(hub_cols["operator"], type=pa.string()),
            "cargo": pa.array(hub_cols["cargo"], type=pa.string()),
            "lat": pa.array(hub_cols["lat"], type=pa.float64()),
            "lon": pa.array(hub_cols["lon"], type=pa.float64()),
            "h3_r8": pa.array(hub_cols["h3_r8"], type=pa.string()),
            "truth_tag": pa.array(hub_cols["truth_tag"], type=pa.string()),
        }
    )
    pq.write_table(hubs_tbl, hubs_tmp, compression="zstd", compression_level=6)
    hubs_tmp.replace(hubs_pq)

    manifest = {
        "region_id": region_id,
        "layer": "Layer0_Multimodal",
        "gate": "G5",
        "source_pbf": pbf_path.name,
        "source_sha256": sha,
        "rail_edge_count": len(rail_cols["rail_edge_id"]),
        "total_rail_km": round(total_rail_km, 2),
        "freight_candidate_rail_km": round(freight_rail_km, 2),
        "electrified_rail_pct": round((electrified_km / max(total_rail_km, 0.1)) * 100.0, 1),
        "rail_class_km": {k: round(v, 2) for k, v in sorted(rail_class_km.items(), key=lambda kv: kv[1], reverse=True)},
        "hub_count": len(hub_cols["hub_id"]),
        "hub_type_counts": dict(sorted(hub_type_counts.items(), key=lambda kv: kv[1], reverse=True)),
        "truth_tag": "MEASURED",
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
