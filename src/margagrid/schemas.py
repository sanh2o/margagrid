"""Pydantic v2 contracts enforcing M/E/A truth tagging and schema discipline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TruthTag = Literal["MEASURED", "ESTIMATED", "ASSUMED"]


class SourceRecord(BaseModel):
    """Provenance record stored in SOURCES.lock.yaml."""

    source_id: str
    url: str
    category: str
    region: str
    sha256: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(ge=0)
    fetched_at: str
    license: str
    truth_tag: TruthTag
    drive_raw_path: str
    local_derived_paths: list[str] = Field(default_factory=list)


class SpineManifest(BaseModel):
    """Summary manifest emitted alongside each Layer-0 OSM spine."""

    region_id: str
    source_pbf: str
    source_sha256: str = Field(min_length=64, max_length=64)
    edge_count: int = Field(ge=1)
    drivable_edge_count: int = Field(ge=1)
    signal_count: int = Field(ge=0)
    control_count: int = Field(default=0, ge=0)
    control_type_counts: dict[str, int] = Field(default_factory=dict)
    private_edge_count: int = Field(default=0, ge=0)
    total_road_km: float = Field(gt=0)
    bbox: list[float] = Field(min_length=4, max_length=4)
    highway_class_counts: dict[str, int]
    epistemic_coverage: dict[str, float] = Field(default_factory=dict)
    epistemic_profile: dict[str, list[str]] = Field(default_factory=dict)
    truth_tag: TruthTag = "MEASURED"
    built_at: str


class CrashSummary(BaseModel):
    """Summary manifest emitted alongside each Layer-1 crash dataset."""

    dataset_id: str
    country: str
    year: int
    row_count: int = Field(ge=1)
    valid_coord_count: int = Field(ge=0)
    vehicle_row_count: int = Field(ge=0)
    geocoding_level: str
    truth_tag: TruthTag = "MEASURED"
    source_sha256: str = Field(min_length=64, max_length=64)
    built_at: str


class RoadEdgeSample(BaseModel):
    """Canonical Layer-0 edge record schema check."""

    edge_id: str
    way_id: int
    highway_class: str
    is_drivable: bool
    is_highway: bool
    length_m: float = Field(gt=0)
    mid_lat: float = Field(ge=-90.0, le=90.0)
    mid_lon: float = Field(ge=-180.0, le=180.0)
    h3_r8: str = Field(min_length=15, max_length=15)
    lanes: int = Field(ge=1)
    lanes_truth: TruthTag = "MEASURED"
    maxspeed_kph: int = Field(ge=5)
    maxspeed_truth: TruthTag = "MEASURED"
    oneway: bool
    truth_tag: TruthTag
