"""Bounded natural-color raster processing shared by international providers."""
from __future__ import annotations
from ..job_control import checkpoint

import math
import struct
import zlib
from contextlib import ExitStack
from pathlib import Path

import numpy as np
import rasterio
from pyproj import CRS
from rasterio.enums import ColorInterp, Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds, bounds as window_bounds

from ..limits import NOAA_MAX_OUTPUT_PIXELS as MAX_OUTPUT_PIXELS, NOAA_MAX_SOURCE_PIXELS as MAX_SOURCE_PIXELS
from ..provenance import file_integrity
from ..limits import ensure_disk_space
from .naip import NAIPProvider


def crop_window(source, bounds):
    if source.crs is None:
        raise ValueError("Source imagery CRS is not declared; cannot locate a geographic window")
    if source.transform.b or source.transform.d or source.transform.a <= 0 or source.transform.e >= 0:
        raise ValueError("Source imagery must have a north-up raster grid")
    bbox = transform_bounds("EPSG:4326", source.crs, bounds.west, bounds.south, bounds.east, bounds.north, densify_pts=21)
    raw = from_bounds(*bbox, transform=source.transform)
    left, top = max(0, math.floor(raw.col_off) - 2), max(0, math.floor(raw.row_off) - 2)
    right, bottom = min(source.width, math.ceil(raw.col_off + raw.width) + 2), min(source.height, math.ceil(raw.row_off + raw.height) + 2)
    if right <= left or bottom <= top:
        return None
    return Window(left, top, right - left, bottom - top)


def preserve_window(source, window, path):
    profile = source.profile.copy()
    # GDAL decodes JPEG/YCbCr source samples to RGB. DEFLATE copies must not retain
    # the JPEG-only YCbCr creation option.
    profile.pop("photometric", None)
    profile.update(driver="GTiff", width=int(window.width), height=int(window.height), transform=source.window_transform(window),
                   tiled=True, blockxsize=512, blockysize=512, compress="deflate", BIGTIFF="IF_SAFER")
    with rasterio.open(path, "w", **profile) as target:
        for _, block in target.block_windows(1):
            checkpoint()
            read = Window(window.col_off + block.col_off, window.row_off + block.row_off, block.width, block.height)
            target.write(source.read(window=read), window=block)
            target.write_mask(source.dataset_mask(window=read), window=block)
        target.update_tags(**source.tags())
        target.colorinterp = source.colorinterp
        target.descriptions = source.descriptions
        target.scales, target.offsets = source.scales, source.offsets


def target_grid(bounds, source):
    if source.crs is None:
        raise ValueError("Source imagery CRS is not declared; cannot locate a geographic window")
    crs = CRS.from_wkt(source.crs.to_wkt())
    if not crs.is_projected or not crs.axis_info:
        raise ValueError("Imagery requires a declared projected CRS and horizontal units")
    bbox = transform_bounds("EPSG:4326", source.crs, bounds.west, bounds.south, bounds.east, bounds.north, densify_pts=21)
    xres, yres = source.res
    left, top = math.floor(bbox[0] / xres) * xres, math.ceil(bbox[3] / yres) * yres
    width, height = math.ceil((bbox[2] - left) / xres), math.ceil((top - bbox[1]) / yres)
    if width * height > MAX_OUTPUT_PIXELS:
        raise ValueError(f"Native imagery exceeds the {MAX_OUTPUT_PIXELS:,}-pixel output limit; draw a smaller rectangle")
    return crs, from_origin(left, top, xres, yres), width, height


def write_imagery(bounds, records, access_urls, original_directory: Path, output_path: Path, provider: str,
                  *, cloud_mask: bool = True, tags: dict[str, str] | None = None):
    original_directory.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    total_pixels, preserved = 0, []
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT="60", GDAL_HTTP_MAX_RETRY="2",
                      GDAL_HTTP_MULTIRANGE="YES", GDAL_TIFF_INTERNAL_MASK=True, VSI_CACHE=True, VSI_CACHE_SIZE=16777216):
        # Plan every remote window before any pixel reads. Pixel budgets include quality assets.
        with ExitStack() as stack:
            plans = []
            for index, (record, urls) in enumerate(zip(records, access_urls, strict=True)):
                checkpoint()
                sources = [stack.enter_context(rasterio.open(url)) for url in urls]
                rgb = sources[0]
                if rgb.count < 3 or any(dtype != "uint8" for dtype in rgb.dtypes[:3]):
                    raise ValueError("This imagery product requires an 8-bit natural-color RGB source")
                if not plans:
                    target_grid(bounds, rgb)
                windows = [crop_window(source, bounds) for source in sources]
                if any(window is None for window in windows):
                    continue
                for window in windows:
                    total_pixels += int(window.width * window.height)
                    if total_pixels > MAX_SOURCE_PIXELS:
                        raise ValueError("Native source windows exceed the source-pixel limit; draw a smaller rectangle")
                plans.append((index, record, sources, windows))
            if not plans:
                raise ValueError("No raster coverage in the selected rectangle")
            # Disk budget includes preserved source windows, masks, mosaic and packaging.
            _, _, width, height = target_grid(bounds, plans[0][2][0])
            estimated = sum(int(w.width * w.height) * s.count * np.dtype(s.dtypes[0]).itemsize for _, _, ss, ww in plans for s, w in zip(ss, ww, strict=True))
            ensure_disk_space(output_path, estimated + width * height * 8)
            for index, record, sources, windows in plans:
                paths = []
                for asset_index, (source, window) in enumerate(zip(sources, windows, strict=True)):
                    path = original_directory / f"source_{index:03d}{'_scl' if asset_index else ''}.tif"
                    preserve_window(source, window, path)
                    paths.append(path)
                    details = {"source_window": [int(window.col_off), int(window.row_off), int(window.width), int(window.height)],
                               "preserved_window": path.name, "integrity": file_integrity(path),
                               "crs": source.crs.to_string(), "resolution": list(source.res),
                               "nodata": source.nodata, "scales": list(source.scales), "offsets": list(source.offsets)}
                    record["quality_window" if asset_index else "native_window"] = details
                preserved.append(paths)
        return merge_imagery(bounds, preserved, output_path, provider, cloud_mask=cloud_mask, tags=tags)


def merge_imagery(bounds, paths, output_path, provider, *, cloud_mask: bool = True, tags: dict[str, str] | None = None):
    with ExitStack() as stack:
        sources = [[stack.enter_context(rasterio.open(path)) for path in pair] for pair in paths]
        source = sources[0][0]
        horizontal, transform, width, height = target_grid(bounds, source)
        vrts = []
        for pair in sources:
            rgb = pair[0]
            vrt = stack.enter_context(WarpedVRT(rgb, crs=source.crs, transform=transform, width=width, height=height,
                                              add_alpha=ColorInterp.alpha not in rgb.colorinterp,
                                              resampling=Resampling.bilinear, warp_mem_limit=32))
            quality = stack.enter_context(WarpedVRT(pair[1], crs=source.crs, transform=transform, width=width, height=height,
                                                  resampling=Resampling.nearest, warp_mem_limit=16)) if len(pair) == 2 else None
            vrts.append((vrt, quality, transform_bounds(rgb.crs, source.crs, *rgb.bounds, densify_pts=21)))
        valid_pixels = 0
        with rasterio.open(output_path, "w", driver="GTiff", width=width, height=height, count=3, dtype="uint8",
                           crs=source.crs, transform=transform, nodata=None, tiled=True, blockxsize=512, blockysize=512,
                           compress="deflate", BIGTIFF="IF_SAFER") as target:
            checkpoint(66, "Building imagery mosaic")
            for _, window in target.block_windows(1):
                checkpoint()
                data = np.zeros((3, int(window.height), int(window.width)), dtype="uint8")
                valid = np.zeros(data.shape[1:], dtype=bool)
                left, bottom, right, top = window_bounds(window, transform)
                for vrt, quality, extent in vrts:
                    if extent[2] <= left or extent[0] >= right or extent[3] <= bottom or extent[1] >= top:
                        continue
                    sample = vrt.read([1, 2, 3], window=window, masked=True)
                    mask = ~np.any(np.ma.getmaskarray(sample), axis=0)
                    alpha_index = list(vrt.colorinterp).index(ColorInterp.alpha) + 1
                    mask &= vrt.read(alpha_index, window=window) > 0
                    if quality:
                        classification = quality.read(1, window=window, masked=True)
                        excluded = [0, 1, 3, 8, 9, 10] if cloud_mask else [0, 1]
                        mask &= ~np.ma.getmaskarray(classification) & ~np.isin(classification.data, excluded)
                    use = mask & ~valid
                    data[:, use] = sample.data[:, use]
                    valid |= mask
                valid_pixels += int(valid.sum())
                target.write(data, window=window)
                target.write_mask(valid.astype("uint8") * 255, window=window)
            target.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue)
            target.descriptions = ("Red", "Green", "Blue")
            target.update_tags(provider=provider, derivative="AOI mosaic from native source windows",
                               vertical_units="Not applicable", vertical_datum="Not applicable", **(tags or {}))
            if any(len(pair) == 2 for pair in sources):
                target.update_tags(cloud_mask="enabled" if cloud_mask else "disabled")
            factors = [factor for factor in (2, 4, 8, 16, 32) if min(width, height) // factor >= 64]
            if factors:
                target.build_overviews(factors, Resampling.average)
        if not valid_pixels:
            raise ValueError("The selected acquisition contains only NoData or excluded cloud/shadow pixels in this rectangle")
        return {"crs": source.crs.to_string(), "horizontal_units": horizontal.axis_info[0].unit_name,
                "vertical_units": "Not applicable", "vertical_datum": "Not applicable",
                "width": width, "height": height, "pixel_count": width * height, "band_count": 3,
                "resolution": list(source.res), "resolution_m": source.res[0] * horizontal.axis_info[0].unit_conversion_factor,
                "nodata": None, "mask": "internal validity mask; zero-valued RGB pixels may be valid",
                "coverage_percent": round(100 * valid_pixels / (width * height), 2)}


def write_preview(imagery_path: Path, preview_path: Path):
    with rasterio.open(imagery_path) as source:
        scale = min(1, 1024 / max(source.width, source.height))
        width, height = max(1, round(source.width * scale)), max(1, round(source.height * scale))
        rgb = source.read([1, 2, 3], out_shape=(3, height, width), resampling=Resampling.bilinear)
        alpha = source.dataset_mask(out_shape=(height, width), resampling=Resampling.nearest)
    rgba = np.moveaxis(np.concatenate([rgb, alpha[None]], axis=0), 0, 2).astype("uint8")
    rows = b"".join(b"\0" + row.tobytes() for row in rgba)
    chunk = NAIPProvider._png_chunk
    preview_path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return {"width": width, "height": height}
