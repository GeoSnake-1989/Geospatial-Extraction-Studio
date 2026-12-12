"""Bounded display layers and derived raster exports. No source is opened for writing."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import rasterio
from pyproj import CRS
from rasterio.enums import ColorInterp, MaskFlags, Resampling
from rasterio.features import geometry_mask, geometry_window, rasterize
from rasterio.io import MemoryFile
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform, transform_geom
from rasterio.windows import transform as window_transform
from shapely.geometry import shape

from .limits import ensure_disk_space, NOAA_MAX_OUTPUT_PIXELS
from .osm import boundary_area_km2


def mask_options(src):
    # GDAL prioritizes nodata over explicit validity masks unless overridden.
    # Preserve the same mask precedence as a masked read of the source.
    if MaskFlags.per_dataset in src.mask_flag_enums[0]:
        return {"src_nodata": None}
    return {}


def display_layer(terrain: Path, imagery: Path | None, features: list[dict]) -> bytes:
    with rasterio.open(terrain) as dem:
        if not dem.crs:
            raise ValueError("The terrain has no declared CRS")
        scale = 1024 / max(dem.width, dem.height)
        w, h = max(1, round(dem.width * scale)), max(1, round(dem.height * scale))
        grid = dem.transform * dem.transform.scale(dem.width / w, dem.height / h)
        valid = dem.read_masks(1, out_shape=(h, w)) > 0
        crs = dem.crs
    pixels = np.zeros((4, h, w), dtype="uint8")
    if imagery:
        with rasterio.open(imagery) as src:
            if src.crs is None or src.count < 3:
                raise ValueError("Imagery must have a declared CRS and RGB bands")
            with WarpedVRT(src, **mask_options(src), crs=crs, transform=grid, width=w, height=h,
                           add_alpha=ColorInterp.alpha not in src.colorinterp,
                           resampling=Resampling.bilinear, warp_mem_limit=32) as vrt:
                alpha = list(vrt.colorinterp).index(ColorInterp.alpha) + 1
                pixels[:] = vrt.read([1, 2, 3, alpha], out_shape=(4, h, w))
                pixels[3] = np.minimum(pixels[3], 215)
    lines = []
    for feature in features:
        geom = shape(feature["geometry"])
        if geom.geom_type in {"Polygon", "MultiPolygon"}:
            geom = geom.boundary
        if not geom.is_empty:
            lines.append(transform_geom("EPSG:4326", crs, geom.__geo_interface__))
    if lines:
        ink = rasterize(lines, out_shape=(h, w), transform=grid, all_touched=True)
        pixels[:, ink > 0] = np.array([255, 211, 88, 255], dtype="uint8")[:, None]
    pixels[3, ~valid] = 0
    if not np.any(pixels[3]):
        raise ValueError("No visible overlay pixels intersect this terrain. Choose overlapping datasets.")
    with MemoryFile() as buffer:
        with buffer.open(driver="PNG", width=w, height=h, count=4, dtype="uint8", transform=grid) as png:
            png.write(pixels)
        return buffer.read()


def export_grid(source: Path, destination: Path, epsg: int | None, boundary: dict | None) -> dict:
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), rasterio.open(source) as src:
        if not src.crs:
            raise ValueError("The raster has no declared CRS")
        crs = rasterio.crs.CRS.from_epsg(epsg) if epsg else src.crs
        axes = CRS.from_wkt(crs.to_wkt())
        if not (axes.is_projected or axes.is_geographic) or len(axes.axis_info) != 2:
            raise ValueError("Choose a two-dimensional horizontal CRS")
        if crs == src.crs:
            grid, w, h = src.transform, src.width, src.height
        else:
            grid, w, h = calculate_default_transform(src.crs, crs, src.width, src.height, *src.bounds)
        polygon = None
        if boundary is not None:
            if boundary.get("type") not in ("Polygon", "MultiPolygon") or "crs" in boundary:
                raise ValueError("Use a WGS84 Polygon or MultiPolygon geometry")
            boundary_area_km2(boundary)
            polygon = transform_geom("EPSG:4326", crs, boundary)
            try:
                crop = geometry_window(SimpleNamespace(transform=grid, width=w, height=h), [polygon])
            except rasterio.errors.WindowError as exc:
                raise ValueError("The clip polygon does not overlap this raster") from exc
            grid = window_transform(crop, grid)
            w, h = int(crop.width), int(crop.height)
        if min(w, h) < 1 or max(w, h) > 1_000_000 or w * h > NOAA_MAX_OUTPUT_PIXELS:
            raise ValueError("Choose a smaller region or another projection (100 million pixel limit)")
        ensure_disk_space(destination, w * h * (1 + src.count * np.dtype(src.dtypes[0]).itemsize) * 3)
        nodata = src.nodata
        valid_count = 0
        # Explicit alpha preserves masked holes and valid zero values across CRS changes.
        with WarpedVRT(src, **mask_options(src), crs=crs, transform=grid, width=w, height=h,
                       add_alpha=ColorInterp.alpha not in src.colorinterp,
                       resampling=Resampling.bilinear, warp_mem_limit=32) as vrt, rasterio.open(
                destination, "w", driver="GTiff", crs=crs, transform=grid, width=w, height=h,
                count=src.count, dtype=src.dtypes[0], tiled=True, blockxsize=512, blockysize=512,
                nodata=nodata, ALPHA="NO", compress="deflate", BIGTIFF="IF_SAFER") as dst:
            alpha = list(vrt.colorinterp).index(ColorInterp.alpha) + 1
            for _, block in dst.block_windows(1):
                data = vrt.read(src.indexes, window=block)
                valid = vrt.read(alpha, window=block) > 0
                valid &= np.all(np.isfinite(data), axis=0)
                if polygon:
                    valid &= geometry_mask([polygon], out_shape=valid.shape,
                                           transform=dst.window_transform(block), invert=True)
                data[:, ~valid] = nodata if nodata is not None else 0
                valid_count += int(valid.sum())
                dst.write(data, window=block)
                dst.write_mask(valid.astype("uint8") * 255, window=block)
            dst.colorinterp = src.colorinterp
            dst.descriptions, dst.scales, dst.offsets = src.descriptions, src.scales, src.offsets
            dst.update_tags(**{**src.tags(), "derivative": "Studio raster export"})
            for band in src.indexes:
                if src.units[band - 1]:
                    dst.set_band_unit(band, src.units[band - 1])
        if not valid_count:
            raise ValueError("The exported area contains no valid pixels")
        return {"crs": crs.to_string(), "horizontal_units": axes.axis_info[0].unit_name,
                "bounds": list(rasterio.transform.array_bounds(h, w, grid)), "width": w, "height": h,
                "resolution": [abs(grid.a), abs(grid.e)], "band_count": src.count,
                "nodata": "NaN" if nodata is not None and np.isnan(nodata) else nodata,
                "mask": "Internal validity mask", "valid_pixels": valid_count,
                "resampling": "bilinear" if crs != src.crs else "native grid"}
