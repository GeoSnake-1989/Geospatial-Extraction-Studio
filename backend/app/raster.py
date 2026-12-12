from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from pyproj import CRS
from rasterio.enums import Resampling


def _first_tag(tags: dict[str, str], names: tuple[str, ...]) -> str | None:
    lowered = {key.lower(): value for key, value in tags.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def build_preview(source_path: Path, processed_path: Path, max_size: int = 128) -> dict[str, Any]:
    with rasterio.open(source_path) as source:
        scale = min(1.0, max_size / max(source.width, source.height))
        width = max(2, int(round(source.width * scale)))
        height = max(2, int(round(source.height * scale)))
        values = source.read(
            1,
            out_shape=(height, width),
            masked=True,
            resampling=Resampling.bilinear,
        ).astype("float32")
        values = np.ma.masked_invalid(values)
        valid = values.compressed()
        if valid.size == 0:
            raise ValueError("The selected area contains no valid elevation cells")

        minimum = float(np.min(valid))
        maximum = float(np.max(valid))
        mean = float(np.mean(valid))
        valid_mask = ~np.ma.getmaskarray(values)
        filled = values.filled(mean).astype("float32")
        transform = source.transform * source.transform.scale(
            source.width / width, source.height / height
        )

        profile = source.profile.copy()
        profile.update(
            driver="GTiff",
            width=width,
            height=height,
            count=1,
            dtype="float32",
            transform=transform,
            compress="deflate",
            nodata=-9999.0,
        )
        with rasterio.open(processed_path, "w", **profile) as target:
            target.write(np.where(values.mask, -9999.0, filled), 1)
            target.update_tags(DERIVATIVE="Decimated interactive preview", SOURCE=str(source_path.name))

        tags = source.tags()
        bounds = source.bounds
        crs = source.crs.to_string() if source.crs else "Not declared"
        horizontal_units = "Not declared"
        dimensions = None
        if source.crs:
            horizontal = CRS.from_wkt(source.crs.to_wkt())
            if horizontal.is_compound:
                horizontal = horizontal.sub_crs_list[0]
            if horizontal.axis_info:
                horizontal_units = horizontal.axis_info[0].unit_name or horizontal_units
            if horizontal.is_geographic and horizontal_units in ("degree", "degrees"):
                geod = horizontal.get_geod()
                x, y = (bounds.left + bounds.right) / 2, (bounds.bottom + bounds.top) / 2
                dimensions = [geod.inv(bounds.left, y, bounds.right, y)[2],
                              geod.inv(x, bounds.bottom, x, bounds.top)[2]]
            elif horizontal.is_projected and len(horizontal.axis_info) >= 2:
                dimensions = [source.res[i] * size * horizontal.axis_info[i].unit_conversion_factor
                              for i, size in enumerate((source.width, source.height))]
            if dimensions and not all(np.isfinite(v) and v > 0 for v in dimensions):
                dimensions = None

    return {
        "grid": {
            "rows": height,
            "columns": width,
            "values": np.round(filled, 3).tolist(),
            "valid_mask": valid_mask.tolist(),
            "nodata_cells": int(np.count_nonzero(~valid_mask)),
        },
        "statistics": {
            "minimum": round(minimum, 3),
            "maximum": round(maximum, 3),
            "mean": round(mean, 3),
            "relief": round(maximum - minimum, 3),
        },
        "spatial": {
            "crs": crs,
            "horizontal_units": horizontal_units,
            "dimensions_m": dimensions,
            "bounds": [bounds.left, bounds.bottom, bounds.right, bounds.top],
            "source_width": source.width,
            "source_height": source.height,
            "preview_width": width,
            "preview_height": height,
            "nodata": "NaN" if source.nodata is not None and np.isnan(source.nodata) else source.nodata,
            "vertical_units": _first_tag(tags, ("vertical_units", "z_unit", "unit")) or "Not declared in GeoTIFF",
            "vertical_datum": _first_tag(tags, ("vertical_datum", "vdatum", "vertical_crs")) or "Not declared in GeoTIFF",
        },
    }
