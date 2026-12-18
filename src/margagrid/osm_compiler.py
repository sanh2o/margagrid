"""Streaming OpenStreetMap PBF -> ZSTD GeoParquet Layer-0 Spine compiler with epistemic tagging."""

from __future__ import annotations

import collections
import datetime
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import h3
import osmium
import pyarrow as pa
import pyarrow.parquet as pq

from margagrid.schemas import SpineManifest

HIGHWAY_EXPRESSWAY = {"motorway", "motorway_link", "trunk", "trunk_link"}
HIGHWAY_DRIVABLE = HIGHWAY_EXPRESSWAY | {
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "residential",
    "unclassified",
    "living_street",
    "service",
    "busway",
}
HIGHWAY_ACTIVE_OR_NONMOTOR = {"pedestrian", "cycleway"}
ALL_SPINE_HIGHWAYS = HIGHWAY_DRIVABLE | HIGHWAY_ACTIVE_OR_NONMOTOR

PRIVATE_ACCESS_VALUES = {"private", "no", "customers", "permit", "delivery", "agricultural", "forestry"}

DEFAULT_SPEED_KPH = {
    "motorway": 80,
    "motorway_link": 50,
    "trunk": 70,
    "trunk_link": 45,
    "primary": 50,
    "primary_link": 35,
    "secondary": 45,
    "secondary_link": 35,
    "tertiary": 40,
    "tertiary_link": 30,
    "residential": 30,
    "unclassified": 30,
    "living_street": 20,
    "service": 20,
    "busway": 40,
    "pedestrian": 10,
    "cycleway": 20,
}

DEFAULT_LANES = {
    "motorway": 3,
    "motorway_link": 1,
    "trunk": 2,
    "trunk_link": 1,
    "primary": 2,
    "primary_link": 1,
    "secondary": 2,
    "secondary_link": 1,
    "tertiary": 2,
    "tertiary_link": 1,
    "residential": 2,
    "unclassified": 2,
    "living_street": 1,
    "service": 1,
    "busway": 1,
    "pedestrian": 1,
    "cycleway": 1,
}

EDGES_SCHEMA = pa.schema(
    [
        ("edge_id", pa.string()),
        ("region_id", pa.string()),
        ("way_id", pa.int64()),
        ("from_node", pa.int64()),
        ("to_node", pa.int64()),
        ("highway_class", pa.string()),
        ("is_drivable", pa.bool_()),
        ("is_highway", pa.bool_()),
        ("length_m", pa.float64()),
        ("mid_lat", pa.float64()),
        ("mid_lon", pa.float64()),
        ("start_lat", pa.float64()),
        ("start_lon", pa.float64()),
        ("end_lat", pa.float64()),
        ("end_lon", pa.float64()),
        ("h3_r8", pa.string()),
        ("lanes", pa.int32()),
        ("lanes_truth", pa.string()),
        ("maxspeed_kph", pa.int32()),
        ("maxspeed_truth", pa.string()),
        ("maxspeed_raw", pa.string()),
        ("oneway", pa.bool_()),
        ("access", pa.string()),
        ("motor_vehicle", pa.string()),
        ("is_private", pa.bool_()),
        ("service_type", pa.string()),
        ("toll", pa.bool_()),
        ("turn_lanes", pa.string()),
        ("width_m", pa.float64()),
        ("maxheight_m", pa.float64()),
        ("maxweight_t", pa.float64()),
        ("lit", pa.string()),
        ("smoothness", pa.string()),
        ("sidewalk", pa.string()),
        ("cycleway", pa.string()),
        ("bus_lanes", pa.string()),
        ("incline", pa.string()),
        ("junction", pa.string()),
        ("layer", pa.int32()),
        ("bridge", pa.bool_()),
        ("tunnel", pa.bool_()),
        ("surface", pa.string()),
        ("name", pa.string()),
        ("ref", pa.string()),
        ("truth_tag", pa.string()),
    ]
)

CONTROLS_SCHEMA = pa.schema(
    [
        ("region_id", pa.string()),
        ("node_id", pa.int64()),
        ("control_type", pa.string()),
        ("subtag", pa.string()),
        ("traffic_sign", pa.string()),
        ("lat", pa.float64()),
        ("lon", pa.float64()),
        ("h3_r8", pa.string()),
        ("truth_tag", pa.string()),
    ]
)

SIGNALS_SCHEMA = pa.schema(
    [
        ("region_id", pa.string()),
        ("node_id", pa.int64()),
        ("lat", pa.float64()),
        ("lon", pa.float64()),
        ("h3_r8", pa.string()),
        ("crossing", pa.string()),
        ("truth_tag", pa.string()),
    ]
)

FEET_INCHES_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*'\s*(?:(\d+(?:\.\d+)?)\s*\"?)?\s*$")
NUM_UNIT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$")


@dataclass(frozen=True)
class MultiBboxSpec:
    """Extraction specification for single-pass multi-region PBF streaming."""

    region_id: str
    bbox: tuple[float, float, float, float] | None = None  # (south, west, north, east)
    allowed_highways: frozenset[str] | None = None


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using 1 MiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute WGS84 great-circle distance in meters."""
    r = 6371008.8
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _parse_lanes(raw: str | None, hw: str) -> tuple[int, str]:
    if raw:
        tok = raw.split(";")[0].split("|")[0].strip()
        try:
            val = int(round(float(tok)))
            if 1 <= val <= 16:
                return val, "MEASURED"
        except ValueError:
            pass
    return DEFAULT_LANES.get(hw, 1), "ESTIMATED"


def _parse_maxspeed(raw: str | None, hw: str) -> tuple[int, str]:
    if raw:
        low = raw.strip().lower()
        parts = low.replace(";", " ").split()
        if parts:
            try:
                num = float(parts[0])
                if "mph" in low:
                    num *= 1.60934
                val = int(round(num))
                if 5 <= val <= 140:
                    return val, "MEASURED"
            except ValueError:
                pass
    return DEFAULT_SPEED_KPH.get(hw, 30), "ESTIMATED"


def _parse_oneway(tags: Any, hw: str) -> bool:
    ow = (tags.get("oneway") or "").strip().lower()
    if ow in ("yes", "true", "1", "-1", "reverse"):
        return True
    if ow in ("no", "false", "0"):
        return False
    return tags.get("junction") == "roundabout" or hw in ("motorway", "motorway_link")


def _parse_length_meters(raw: str | None) -> float | None:
    if not raw:
        return None
    txt = raw.strip().lower()
    if txt in ("none", "default", "below_default", "unsigned"):
        return None
    m_fi = FEET_INCHES_RE.match(txt)
    if m_fi:
        feet = float(m_fi.group(1))
        inches = float(m_fi.group(2) or 0.0)
        return round((feet * 12.0 + inches) * 0.0254, 2)
    m_nu = NUM_UNIT_RE.match(txt)
    if not m_nu:
        return None
    num = float(m_nu.group(1))
    unit = m_nu.group(2)
    if unit in ("", "m", "meter", "meters", "metre", "metres"):
        return round(num, 2) if 0.3 <= num <= 100.0 else None
    if unit in ("cm",):
        return round(num / 100.0, 2)
    if unit in ("ft", "feet", "foot"):
        return round(num * 0.3048, 2)
    return None


def _parse_weight_tonnes(raw: str | None) -> float | None:
    if not raw:
        return None
    txt = raw.strip().lower()
    m_nu = NUM_UNIT_RE.match(txt)
    if not m_nu:
        return None
    num = float(m_nu.group(1))
    unit = m_nu.group(2)
    if unit in ("", "t", "tonne", "tonnes"):
        return round(num, 2) if 0.1 <= num <= 200.0 else None
    if unit in ("kg",):
        return round(num / 1000.0, 2)
    if unit in ("lbs", "lb"):
        return round(num * 0.000453592, 2)
    if unit in ("st", "ton", "tons"):
        return round(num * 0.907185, 2)
    return None


def _parse_layer(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        val = int(raw.strip().split(";")[0])
        if -5 <= val <= 5:
            return val
    except ValueError:
        pass
    return 0


def _first_tag(tags: Any, keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = tags.get(k)
        if v:
            return str(v)
    return None


def _pct(part: int, whole: int) -> float:
    return round((part / whole) * 100.0, 1) if whole > 0 else 0.0


def _in_bbox(lat: float, lon: float, bbox: tuple[float, float, float, float] | None) -> bool:
    if bbox is None:
        return True
    s, w, n, e = bbox
    return s <= lat <= n and w <= lon <= e


class _RegionAccumulator:
    """Collects edges, controls, and epistemic counts for one target region."""

    def __init__(self, spec: MultiBboxSpec) -> None:
        self.spec = spec
        self.region_id = spec.region_id
        self.allowed_highways = spec.allowed_highways or ALL_SPINE_HIGHWAYS
        self.edge_rows: list[dict[str, Any]] = []
        self.control_rows: list[dict[str, Any]] = []
        self.signal_rows: list[dict[str, Any]] = []
        self.class_counts: dict[str, int] = collections.Counter()
        self.control_counts: dict[str, int] = collections.Counter()
        self.min_lat = 90.0
        self.max_lat = -90.0
        self.min_lon = 180.0
        self.max_lon = -180.0
        self.total_road_m = 0.0
        self.drivable_edges = 0
        self.private_edges = 0
        self.drivable_maxspeed_measured = 0
        self.drivable_lanes_measured = 0
        self.drivable_turn_lanes_measured = 0
        self.drivable_freight_limits_measured = 0
        self.all_surface_measured = 0
        self.all_lit_measured = 0
        self.all_width_measured = 0
        self.all_access_tagged = 0
        self.all_sidewalk_or_cycle = 0

    def _update_bbox(self, lat: float, lon: float) -> None:
        if lat < self.min_lat:
            self.min_lat = lat
        if lat > self.max_lat:
            self.max_lat = lat
        if lon < self.min_lon:
            self.min_lon = lon
        if lon > self.max_lon:
            self.max_lon = lon

    def add_control(
        self,
        node_id: int,
        control_type: str,
        subtag: str | None,
        traffic_sign: str | None,
        crossing: str | None,
        lat: float,
        lon: float,
    ) -> None:
        if not _in_bbox(lat, lon, self.spec.bbox):
            return
        cell = h3.latlng_to_cell(lat, lon, 8)
        self._update_bbox(lat, lon)
        self.control_counts[control_type] += 1
        self.control_rows.append(
            {
                "region_id": self.region_id,
                "node_id": node_id,
                "control_type": control_type,
                "subtag": subtag,
                "traffic_sign": traffic_sign,
                "lat": lat,
                "lon": lon,
                "h3_r8": cell,
                "truth_tag": "MEASURED",
            }
        )
        if control_type == "traffic_signals":
            self.signal_rows.append(
                {
                    "region_id": self.region_id,
                    "node_id": node_id,
                    "lat": lat,
                    "lon": lon,
                    "h3_r8": cell,
                    "crossing": crossing,
                    "truth_tag": "MEASURED",
                }
            )

    def add_way(self, way_id: int, hw: str, coords: list[tuple[int, float, float]], parsed: dict[str, Any]) -> None:
        if hw not in self.allowed_highways:
            return
        mid_idx = len(coords) // 2
        mid_lat = coords[mid_idx][1]
        mid_lon = coords[mid_idx][2]
        if not _in_bbox(mid_lat, mid_lon, self.spec.bbox):
            return

        length_m = parsed["length_m"]
        for _, lat, lon in coords:
            self._update_bbox(lat, lon)

        self.class_counts[hw] += 1
        self.total_road_m += length_m
        if parsed["is_private"]:
            self.private_edges += 1
        if parsed["is_drivable"]:
            self.drivable_edges += 1
            if parsed["maxspeed_truth"] == "MEASURED":
                self.drivable_maxspeed_measured += 1
            if parsed["lanes_truth"] == "MEASURED":
                self.drivable_lanes_measured += 1
            if parsed["turn_lanes"] is not None:
                self.drivable_turn_lanes_measured += 1
            if parsed["maxheight_m"] is not None or parsed["maxweight_t"] is not None:
                self.drivable_freight_limits_measured += 1
        if parsed["surface"] is not None:
            self.all_surface_measured += 1
        if parsed["lit"] is not None:
            self.all_lit_measured += 1
        if parsed["width_m"] is not None:
            self.all_width_measured += 1
        if parsed["access"] is not None or parsed["motor_vehicle"] is not None:
            self.all_access_tagged += 1
        if parsed["sidewalk"] is not None or parsed["cycleway"] is not None:
            self.all_sidewalk_or_cycle += 1

        row = dict(parsed)
        row["edge_id"] = f"{self.region_id}:w{way_id}"
        row["region_id"] = self.region_id
        self.edge_rows.append(row)

    def finalize(self, out_dir: Path, source_pbf_name: str, source_sha: str) -> SpineManifest:
        if not self.edge_rows:
            raise RuntimeError(f"No spine edges extracted for region '{self.region_id}'")
        out_dir.mkdir(parents=True, exist_ok=True)

        pq.write_table(pa.Table.from_pylist(self.edge_rows, schema=EDGES_SCHEMA), out_dir / "edges.parquet", compression="zstd")
        pq.write_table(pa.Table.from_pylist(self.control_rows, schema=CONTROLS_SCHEMA), out_dir / "controls.parquet", compression="zstd")
        pq.write_table(pa.Table.from_pylist(self.signal_rows, schema=SIGNALS_SCHEMA), out_dir / "signals.parquet", compression="zstd")

        n_all = len(self.edge_rows)
        n_driv = max(self.drivable_edges, 1)
        coverage = {
            "maxspeed_measured_pct": _pct(self.drivable_maxspeed_measured, n_driv),
            "lanes_measured_pct": _pct(self.drivable_lanes_measured, n_driv),
            "surface_measured_pct": _pct(self.all_surface_measured, n_all),
            "lit_measured_pct": _pct(self.all_lit_measured, n_all),
            "turn_lanes_measured_pct": _pct(self.drivable_turn_lanes_measured, n_driv),
            "width_measured_pct": _pct(self.all_width_measured, n_all),
            "freight_limits_measured_pct": _pct(self.drivable_freight_limits_measured, n_driv),
            "access_tagged_pct": _pct(self.all_access_tagged, n_all),
            "sidewalk_or_cycle_pct": _pct(self.all_sidewalk_or_cycle, n_all),
        }

        sparse_tags = [
            lbl
            for lbl, key in (
                ("street lighting (lit)", "lit_measured_pct"),
                ("turn-lane geometry (turn:lanes)", "turn_lanes_measured_pct"),
                ("freight height/weight limits", "freight_limits_measured_pct"),
                ("roadway width (width)", "width_measured_pct"),
            )
            if coverage[key] < 25.0
        ]
        would_love = [
            "Link-level hourly traffic volume (AADT / loop detectors)",
            "Observed traffic signal phase timings & offsets (SCOOT/SCATS/ATCS)",
            "3D DEM road slope/grade per edge & curb double-parking telemetry",
        ]
        if sparse_tags:
            would_love.append(f"Higher-coverage OSM/municipal GIS for sparse tags: {', '.join(sparse_tags)}")

        epistemic_profile = {
            "have_measured": [
                f"OSM road topology ({n_all:,} edges; {self.drivable_edges:,} drivable, {self.private_edges:,} private/restricted)",
                f"Explicit OSM speed limits on {coverage['maxspeed_measured_pct']}% of drivable edges",
                f"Explicit OSM lane counts on {coverage['lanes_measured_pct']}% of drivable edges",
                f"Mapped control/sign nodes: {len(self.control_rows):,} across {len(self.control_counts)} control types",
            ],
            "estimated_inferred": [
                f"Road-class default speed limits on {round(100.0 - coverage['maxspeed_measured_pct'], 1)}% of drivable edges (maxspeed_truth=ESTIMATED)",
                f"Road-class default lane counts on {round(100.0 - coverage['lanes_measured_pct'], 1)}% of drivable edges (lanes_truth=ESTIMATED)",
                "Signal phase green splits & saturation flow defaults (until city timing plans ingest)",
            ],
            "would_love_to_have": would_love,
        }

        manifest = SpineManifest(
            region_id=self.region_id,
            source_pbf=source_pbf_name,
            source_sha256=source_sha,
            edge_count=n_all,
            drivable_edge_count=self.drivable_edges,
            signal_count=len(self.signal_rows),
            control_count=len(self.control_rows),
            control_type_counts=dict(sorted(self.control_counts.items())),
            private_edge_count=self.private_edges,
            total_road_km=round(self.total_road_m / 1000.0, 2),
            bbox=[
                round(self.min_lat, 6),
                round(self.min_lon, 6),
                round(self.max_lat, 6),
                round(self.max_lon, 6),
            ],
            highway_class_counts=dict(sorted(self.class_counts.items())),
            epistemic_coverage=coverage,
            epistemic_profile=epistemic_profile,
            truth_tag="MEASURED",
            built_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest.model_dump(), indent=2) + "\n", encoding="utf-8"
        )
        return manifest


class _MultiSpineHandler(osmium.SimpleHandler):
    """Single-pass pyosmium extractor feeding one or more _RegionAccumulator targets."""

    def __init__(self, accumulators: list[_RegionAccumulator]) -> None:
        super().__init__()
        self.accumulators = accumulators
        self.allowed_union: set[str] = set()
        for acc in accumulators:
            self.allowed_union.update(acc.allowed_highways)

    def node(self, n: Any) -> None:
        tags = n.tags
        hw = tags.get("highway")
        rw = tags.get("railway")
        tc = tags.get("traffic_calming")
        ts = tags.get("traffic_sign")

        control_type: str | None = None
        subtag: str | None = None
        if hw == "traffic_signals":
            control_type = "traffic_signals"
            subtag = tags.get("traffic_signals") or tags.get("crossing")
        elif hw == "stop":
            control_type = "stop"
            subtag = tags.get("stop")
        elif hw == "give_way":
            control_type = "give_way"
            subtag = tags.get("direction")
        elif hw == "crossing":
            control_type = "crossing"
            subtag = tags.get("crossing")
        elif hw == "speed_camera":
            control_type = "speed_camera"
            subtag = tags.get("maxspeed")
        elif tc and tc != "no":
            control_type = "traffic_calming"
            subtag = str(tc)
        elif rw == "level_crossing":
            control_type = "level_crossing"
            subtag = tags.get("crossing:barrier")
        elif ts:
            control_type = "traffic_sign"
            subtag = str(ts)

        if not control_type or not n.location.valid():
            return

        lat = float(n.location.lat)
        lon = float(n.location.lon)
        crossing = tags.get("crossing") or None
        sub_s = str(subtag) if subtag else None
        ts_s = str(ts) if ts else None
        nid = int(n.id)

        for acc in self.accumulators:
            acc.add_control(nid, control_type, sub_s, ts_s, crossing, lat, lon)

    def way(self, w: Any) -> None:
        tags = w.tags
        hw = tags.get("highway")
        if hw not in self.allowed_union:
            return
        if tags.get("area") == "yes":
            return

        coords: list[tuple[int, float, float]] = []
        for nd in w.nodes:
            if nd.location.valid():
                coords.append((int(nd.ref), float(nd.location.lat), float(nd.location.lon)))
        if len(coords) < 2:
            return

        mid_idx = len(coords) // 2
        mid_lat = coords[mid_idx][1]
        mid_lon = coords[mid_idx][2]
        # Fast pre-filter before expensive attribute parsing when streaming large PBFs
        interested = [
            acc for acc in self.accumulators
            if hw in acc.allowed_highways and _in_bbox(mid_lat, mid_lon, acc.spec.bbox)
        ]
        if not interested:
            return

        length_m = 0.0
        for i in range(1, len(coords)):
            length_m += haversine_m(coords[i - 1][1], coords[i - 1][2], coords[i][1], coords[i][2])
        if length_m < 1.0:
            return

        raw_access = tags.get("access")
        raw_mv = tags.get("motor_vehicle")
        access_low = (raw_access or "").strip().lower()
        mv_low = (raw_mv or "").strip().lower()
        is_private = (access_low in PRIVATE_ACCESS_VALUES) or (mv_low in PRIVATE_ACCESS_VALUES)
        is_drivable = (
            hw in HIGHWAY_DRIVABLE
            and access_low not in ("private", "no")
            and mv_low != "no"
        )
        lanes, lanes_truth = _parse_lanes(tags.get("lanes"), hw)
        raw_maxspeed = tags.get("maxspeed")
        maxspeed_kph, maxspeed_truth = _parse_maxspeed(raw_maxspeed, hw)

        parsed = {
            "way_id": int(w.id),
            "from_node": coords[0][0],
            "to_node": coords[-1][0],
            "highway_class": hw,
            "is_drivable": is_drivable,
            "is_highway": hw in HIGHWAY_EXPRESSWAY,
            "length_m": round(length_m, 2),
            "mid_lat": round(mid_lat, 7),
            "mid_lon": round(mid_lon, 7),
            "start_lat": round(coords[0][1], 7),
            "start_lon": round(coords[0][2], 7),
            "end_lat": round(coords[-1][1], 7),
            "end_lon": round(coords[-1][2], 7),
            "h3_r8": h3.latlng_to_cell(mid_lat, mid_lon, 8),
            "lanes": lanes,
            "lanes_truth": lanes_truth,
            "maxspeed_kph": maxspeed_kph,
            "maxspeed_truth": maxspeed_truth,
            "maxspeed_raw": str(raw_maxspeed) if raw_maxspeed else None,
            "oneway": _parse_oneway(tags, hw),
            "access": str(raw_access) if raw_access else None,
            "motor_vehicle": str(raw_mv) if raw_mv else None,
            "is_private": is_private,
            "service_type": tags.get("service") or None,
            "toll": (tags.get("toll") or "").strip().lower() in ("yes", "true", "1"),
            "turn_lanes": _first_tag(tags, ("turn:lanes", "turn:lanes:forward", "turn:lanes:backward")),
            "width_m": _parse_length_meters(tags.get("width")),
            "maxheight_m": _parse_length_meters(tags.get("maxheight")),
            "maxweight_t": _parse_weight_tonnes(tags.get("maxweight")),
            "lit": str(tags.get("lit")) if tags.get("lit") else None,
            "smoothness": str(tags.get("smoothness")) if tags.get("smoothness") else None,
            "sidewalk": _first_tag(tags, ("sidewalk", "sidewalk:both", "sidewalk:left", "sidewalk:right")),
            "cycleway": _first_tag(tags, ("cycleway", "cycleway:both", "cycleway:left", "cycleway:right")),
            "bus_lanes": _first_tag(tags, ("bus:lanes", "lanes:bus", "psv")),
            "incline": tags.get("incline") or None,
            "junction": tags.get("junction") or None,
            "layer": _parse_layer(tags.get("layer")),
            "bridge": (tags.get("bridge") or "no") not in ("no", "false", "0"),
            "tunnel": (tags.get("tunnel") or "no") not in ("no", "false", "0"),
            "surface": str(tags.get("surface")) if tags.get("surface") else None,
            "name": tags.get("name") or None,
            "ref": tags.get("ref") or None,
            "truth_tag": "MEASURED",
        }
        for acc in interested:
            acc.add_way(int(w.id), hw, coords, parsed)


def _stream_pbf(pbf_path: Path, handler: _MultiSpineHandler) -> None:
    fp = (
        osmium.FileProcessor(str(pbf_path))
        .with_locations("flex_mem")
        .with_filter(osmium.filter.KeyFilter("highway", "railway", "traffic_calming", "traffic_sign"))
    )
    for obj in fp:
        if obj.is_node():
            handler.node(obj)
        elif obj.is_way():
            handler.way(obj)


def compile_pbf_to_spine(pbf_path: Path, out_dir: Path, region_id: str) -> SpineManifest:
    """Stream an OSM PBF into ZSTD GeoParquet edges/controls/signals and epistemic manifest.json."""
    if not pbf_path.exists():
        raise FileNotFoundError(f"OSM PBF not found: {pbf_path}")
    source_sha = sha256_file(pbf_path)
    acc = _RegionAccumulator(MultiBboxSpec(region_id=region_id))
    _stream_pbf(pbf_path, _MultiSpineHandler([acc]))
    return acc.finalize(out_dir, pbf_path.name, source_sha)


def compile_multi_bbox_from_pbf(
    pbf_path: Path,
    specs: list[MultiBboxSpec],
    out_root: Path,
) -> dict[str, SpineManifest]:
    """Stream a large regional PBF once and emit independent spines for each spec."""
    if not pbf_path.exists():
        raise FileNotFoundError(f"OSM PBF not found: {pbf_path}")
    source_sha = sha256_file(pbf_path)
    accumulators = [_RegionAccumulator(s) for s in specs]
    _stream_pbf(pbf_path, _MultiSpineHandler(accumulators))
    manifests: dict[str, SpineManifest] = {}
    for acc in accumulators:
        manifests[acc.region_id] = acc.finalize(out_root / acc.region_id, pbf_path.name, source_sha)
    return manifests
