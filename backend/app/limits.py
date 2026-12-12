"""Local job budgets; upstream request limits and usage policies still apply."""

from __future__ import annotations

import shutil
from pathlib import Path

from .config import NAIP_MAX_OUTPUT_PIXELS


USGS_MAX_AREA_KM2 = 6_400
USGS_MAX_EXPORT_DIMENSION = 8_000  # Published USGS ImageServer request limit.
USGS_MAX_EXPORT_PIXELS = USGS_MAX_EXPORT_DIMENSION ** 2
NOAA_DEM_MAX_AREA_KM2 = 10_000
IMAGERY_MAX_AREA_KM2 = 2_500
NOAA_MAX_OUTPUT_PIXELS = 100_000_000
NOAA_MAX_SOURCE_PIXELS = 400_000_000
NOAA_MAX_TILES = 256
OSM_MAX_RECTANGLE_AREA_KM2 = 2_500
OSM_MAX_BOUNDARY_AREA_KM2 = 10_000


def extraction_limits() -> dict:
    return {
        "elevation": {
            "usgs_seamless": {"max_area_km2": USGS_MAX_AREA_KM2,
                              "max_output_pixels": USGS_MAX_EXPORT_PIXELS,
                              "max_dimension": USGS_MAX_EXPORT_DIMENSION},
            "noaa": {"max_area_km2": NOAA_DEM_MAX_AREA_KM2,
                     "max_output_pixels": NOAA_MAX_OUTPUT_PIXELS, "max_tiles": NOAA_MAX_TILES},
        },
        "imagery": {
            **{source: {"max_area_km2": IMAGERY_MAX_AREA_KM2,
                        "max_output_pixels": NOAA_MAX_OUTPUT_PIXELS, "max_tiles": NOAA_MAX_TILES}
               for source in ("linz", "swissimage", "sentinel2")},
            "naip": {"max_area_km2": IMAGERY_MAX_AREA_KM2, "max_output_pixels": NAIP_MAX_OUTPUT_PIXELS},
            "noaa": {"max_area_km2": IMAGERY_MAX_AREA_KM2,
                     "max_output_pixels": NOAA_MAX_OUTPUT_PIXELS, "max_tiles": NOAA_MAX_TILES},
        },
        "osm": {"max_rectangle_area_km2": OSM_MAX_RECTANGLE_AREA_KM2,
                "max_boundary_area_km2": OSM_MAX_BOUNDARY_AREA_KM2},
    }


def ensure_disk_space(path: Path, estimated_bytes: int) -> None:
    """Budget uncompressed working data plus room to package the result."""
    directory = path.parent.resolve()
    while not directory.exists() and directory.parent != directory:
        directory = directory.parent
    required = estimated_bytes + 64 * 1024 * 1024
    if shutil.disk_usage(directory).free < required:
        raise ValueError(
            f"This extraction needs approximately {required / (1024 ** 3):.2f} GiB of free working space; "
            "free disk space or select a smaller area"
        )
