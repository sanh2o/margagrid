"""Automated compute, disk-floor, local-silo, and Drive-lake policy guards."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class PolicyViolationError(RuntimeError):
    """Raised when an operation violates MargaGrid Constitution limits."""


@dataclass(frozen=True)
class SiloPolicy:
    """Machine-readable resource ceilings loaded from config/silo_policy.yaml."""

    disk_root: str
    disk_floor_gb: float
    local_silo_dir: Path
    local_silo_cap_gb: float
    scratch_cap_gb: float
    max_workers: int
    ram_cap_gb: float
    drive_remote: str
    max_active_lenses: int
    max_active_regions: int


def get_project_main_dir() -> Path:
    """Return the MargaGrid/main root directory."""
    return Path(__file__).resolve().parents[2]


def load_policy(policy_path: Path | None = None) -> SiloPolicy:
    """Load SiloPolicy from YAML configuration."""
    path = policy_path or (get_project_main_dir() / "config" / "silo_policy.yaml")
    with path.open("r", encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh)
    wip = raw.get("wip_caps", {})
    return SiloPolicy(
        disk_root=str(raw["disk_root"]),
        disk_floor_gb=float(raw["disk_floor_gb"]),
        local_silo_dir=Path(raw["local_silo_dir"]),
        local_silo_cap_gb=float(raw["local_silo_cap_gb"]),
        scratch_cap_gb=float(raw["scratch_cap_gb"]),
        max_workers=int(raw["max_workers"]),
        ram_cap_gb=float(raw["ram_cap_gb"]),
        drive_remote=str(raw["drive_remote"]),
        max_active_lenses=int(wip.get("max_active_lenses", 2)),
        max_active_regions=int(wip.get("max_active_regions", 3)),
    )


def dir_size_bytes_no_symlinks(root: Path) -> int:
    """Sum regular file sizes under root without following symlinks."""
    if not root.exists():
        return 0
    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def check_disk_floor(policy: SiloPolicy) -> float:
    """Return free GB on disk_root; raise PolicyViolationError if below floor."""
    usage = shutil.disk_usage(policy.disk_root)
    free_gb = usage.free / (1024**3)
    if free_gb < policy.disk_floor_gb:
        raise PolicyViolationError(
            f"Disk free on {policy.disk_root} is {free_gb:.2f} GB, "
            f"below floor {policy.disk_floor_gb:.2f} GB."
        )
    return free_gb


def check_silo_cap(policy: SiloPolicy) -> float:
    """Return local silo size in GB (excluding symlinks); raise if over cap."""
    used_gb = dir_size_bytes_no_symlinks(policy.local_silo_dir) / (1024**3)
    if used_gb > policy.local_silo_cap_gb:
        raise PolicyViolationError(
            f"Local silo {policy.local_silo_dir} is {used_gb:.2f} GB, "
            f"exceeding cap {policy.local_silo_cap_gb:.2f} GB."
        )
    return used_gb


def check_scratch_cap(policy: SiloPolicy) -> float:
    """Return scratch directory size in GB; raise if over scratch cap."""
    scratch_dir = policy.local_silo_dir / "_scratch"
    scratch_gb = dir_size_bytes_no_symlinks(scratch_dir) / (1024**3)
    if scratch_gb > policy.scratch_cap_gb:
        raise PolicyViolationError(
            f"Scratch dir {scratch_dir} is {scratch_gb:.2f} GB, "
            f"exceeding cap {policy.scratch_cap_gb:.2f} GB."
        )
    return scratch_gb


def check_drive_remote(policy: SiloPolicy) -> bool:
    """Verify rclone can reach the configured Google Drive lake remote."""
    rclone_bin = shutil.which("rclone") or "~/.local/bin/rclone"
    res = subprocess.run(
        [rclone_bin, "lsd", policy.drive_remote],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if res.returncode != 0:
        raise PolicyViolationError(
            f"rclone failed to reach {policy.drive_remote}: {res.stderr.strip()}"
        )
    return True
