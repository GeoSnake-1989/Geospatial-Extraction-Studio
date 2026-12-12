from __future__ import annotations
from ..job_control import checkpoint

import asyncio
import io
import json
import math
import re
import struct
import time
import zlib
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin, urlparse
from zipfile import BadZipFile, ZipFile

import httpx
import geopandas as gpd
import numpy as np
import rasterio
from pyproj import CRS
from rasterio.enums import ColorInterp, Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds, bounds as window_bounds
from shapely.geometry import box, shape

from ..models import BoundingBox, NAIPBands
from ..provenance import file_integrity
from ..limits import (
    IMAGERY_MAX_AREA_KM2, NOAA_DEM_MAX_AREA_KM2, NOAA_MAX_OUTPUT_PIXELS,
    NOAA_MAX_SOURCE_PIXELS, NOAA_MAX_TILES, ensure_disk_space,
)
from .base import DownloadedAsset
from .naip import NAIPProvider
from .reuse import discovery_review, mosaic_tags, review_selection


class NOAAProviderError(RuntimeError):
    pass


class _IndexNotFound(NOAAProviderError):
    pass


Kind = Literal["dem", "imagery"]
FOOTPRINT_URL = "https://coast.noaa.gov/arcgis/rest/services/DAV/DAV_footprints/MapServer/0/query"
CATALOG_URLS = {
    "dem": "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/dem/stac/catalog.json",
    "imagery": "https://coastalimagery.blob.core.windows.net/digitalcoast/stac/catalog.json",
}
MAX_OUTPUT_PIXELS = NOAA_MAX_OUTPUT_PIXELS
MAX_SOURCE_PIXELS = NOAA_MAX_SOURCE_PIXELS
MAX_TILES = NOAA_MAX_TILES
MAX_JSON_BYTES = 128 * 1024 * 1024
MAX_INDEX_BYTES = 512 * 1024 * 1024
_catalog_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def public_data_url(url: str) -> str:
    """Only follow NOAA's catalog and its documented public storage hosts."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {
        "coast.noaa.gov", "chs.coast.noaa.gov", "www.coast.noaa.gov",
        "noaa-nos-coastal-lidar-pds.s3.amazonaws.com",
        "coastalimagery.blob.core.windows.net",
    } or parsed.username or parsed.password or parsed.port not in {None, 443}:
        raise NOAAProviderError("NOAA returned an unsupported raster catalog or asset URL")
    return url


def dataset_id_from_link(link: dict[str, Any]) -> int | None:
    match = re.search(r"_(\d+)/stac/", str(link.get("href", "")))
    return int(match[1]) if match else None


def intersects(bounds: BoundingBox, feature: dict[str, Any]) -> bool:
    try:
        footprint = shape(feature["geometry"]) if feature.get("geometry") else box(*feature["bbox"][:4])
        return footprint.intersection(box(bounds.west, bounds.south, bounds.east, bounds.north)).area > 0
    except (KeyError, ValueError, TypeError):
        raise NOAAProviderError("A NOAA tile is missing a valid geographic footprint") from None


class NOAAProvider:
    provider_name = "NOAA Digital Coast"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def _json(self, client: httpx.AsyncClient, url: str, params: dict | None = None) -> dict:
        public_data_url(url)
        try:
            async with client.stream("GET", url, params=params) as response:
                response.raise_for_status()
                chunks = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_JSON_BYTES:
                        raise NOAAProviderError("NOAA's tile index exceeds the catalog size limit")
                    chunks.append(chunk)
                payload = json.loads(b"".join(chunks))
            if not isinstance(payload, dict):
                raise NOAAProviderError("NOAA returned an invalid catalog response")
            if "error" in payload:
                raise NOAAProviderError(f"NOAA catalog query failed: {payload.get('error', 'invalid response')}")
            return payload
        except (httpx.HTTPError, ValueError) as exc:
            raise NOAAProviderError(f"Could not read NOAA's raster catalog: {exc}") from exc

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(120, connect=20), transport=self.transport,
            headers={"User-Agent": "GeospatialExtractionStudio (local NOAA raster extractor)"},
        )

    async def _catalog(self, client: httpx.AsyncClient, kind: Kind) -> dict:
        url = CATALOG_URLS[kind]
        cached = _catalog_cache.get(url) if self.transport is None else None
        if cached and time.monotonic() - cached[0] < 3600:
            return cached[1]
        payload = await self._json(client, url)
        if self.transport is None:
            _catalog_cache[url] = (time.monotonic(), payload)
        return payload

    async def _features(self, client: httpx.AsyncClient, url: str, bounds: BoundingBox) -> list[dict]:
        """Filter static NOAA FeatureCollections without retaining the whole index."""
        public_data_url(url)
        decoder = json.JSONDecoder()
        buffer = ""
        started = False
        finished = False
        size = 0
        selected = []
        try:
            async with client.stream("GET", url) as response:
                if response.status_code == 404:
                    raise _IndexNotFound("NOAA tile index was not found")
                response.raise_for_status()
                async for chunk in response.aiter_text(chunk_size=65536):
                    checkpoint()
                    size += len(chunk.encode("utf-8"))
                    if size > MAX_INDEX_BYTES:
                        raise NOAAProviderError("NOAA's tile index exceeds the streaming size limit")
                    buffer += chunk
                    if not started:
                        match = re.search(r'"features"\s*:\s*\[', buffer)
                        if not match:
                            if len(buffer) > 1_048_576:
                                raise NOAAProviderError("NOAA did not return a usable raster tile index")
                            continue
                        buffer = buffer[match.end():]
                        started = True
                    while True:
                        buffer = buffer.lstrip(" \r\n\t,")
                        if buffer.startswith("]"):
                            finished = True
                            break
                        if not buffer:
                            break
                        try:
                            item, end = decoder.raw_decode(buffer)
                        except json.JSONDecodeError:
                            if len(buffer) > 2_097_152:
                                raise NOAAProviderError("A NOAA tile record exceeds the streaming buffer limit") from None
                            break
                        if not isinstance(item, dict) or item.get("type") != "Feature":
                            raise NOAAProviderError("NOAA returned an invalid tile record")
                        if intersects(bounds, item):
                            selected.append(item)
                            if len(selected) > MAX_TILES:
                                raise NOAAProviderError(f"This area intersects more than {MAX_TILES} NOAA tiles; draw a smaller rectangle")
                        buffer = buffer[end:]
                    if finished:
                        break
            if not finished:
                raise NOAAProviderError("NOAA returned an incomplete tile index; try again")
            return selected
        except httpx.HTTPError as exc:
            raise NOAAProviderError(f"Could not read NOAA's raster tile index: {exc}") from exc

    @staticmethod
    def _tile_names(data: bytes, bounds: BoundingBox) -> set[str] | None:
        # Read the archive in memory without extracting provider paths onto disk.
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                if sum(item.file_size for item in archive.infolist()) > MAX_JSON_BYTES:
                    return None
            frame = gpd.read_file(io.BytesIO(data))
            if frame.crs is None:
                return None
            columns = {column.lower(): column for column in frame.columns}
            column = columns.get("url") or columns.get("location")
            if column is None:
                return None
            frame = frame.to_crs("EPSG:4326")
            selected = frame[frame.intersects(box(bounds.west, bounds.south, bounds.east, bounds.north))]
            return {Path(urlparse(str(value)).path).stem for value in selected[column]}
        except (BadZipFile, ValueError, RuntimeError):
            return None

    async def _indexed_features(self, client: httpx.AsyncClient, dataset: dict, collection: dict, bounds: BoundingBox) -> list[dict] | None:
        folder = urlparse(dataset["collection_url"]).path.split("/")[-3]
        filename = f"tileindex_{re.sub(r'_\d+$', '', folder)}.zip"
        url = public_data_url(urljoin(dataset["collection_url"], "../" + filename))
        try:
            async with client.stream("GET", url) as response:
                if response.status_code == 404:
                    return None
                response.raise_for_status()
                chunks = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > 16 * 1024 * 1024:
                        return None
                    chunks.append(chunk)
            names = await asyncio.to_thread(self._tile_names, b"".join(chunks), bounds)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429 or exc.response.headers.get("Retry-After"):
                raise NOAAProviderError("NOAA has asked this client to wait; extraction stopped. Try again later.") from exc
            return None
        except httpx.HTTPError:
            return None  # The streaming STAC index is the supported fallback.
        if names is None:
            return None
        if len(names) > MAX_TILES:
            raise NOAAProviderError(f"This area intersects more than {MAX_TILES} NOAA tiles; draw a smaller rectangle")
        links = [link for link in collection.get("links", []) if link.get("rel") == "item"
                 and Path(urlparse(str(link.get("href", ""))).path).stem in names]
        if len(links) != len(names):
            return None
        limiter = asyncio.Semaphore(4)
        async def fetch(link):
            async with limiter:
                try:
                    return await self._json(client, urljoin(dataset["collection_url"], link["href"]))
                except NOAAProviderError as exc:
                    cause = exc.__cause__
                    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code == 404:
                        return None
                    raise
        # Some surveys publish a valid combined index but dead individual item
        # links. Never return a partial set or retry throttling via the fallback.
        features = await asyncio.gather(*(fetch(link) for link in links), return_exceptions=True)
        for feature in features:
            if isinstance(feature, BaseException):
                raise feature
        if None in features:
            return None
        return [item for item in features if intersects(bounds, item)]

    async def availability(self, bounds: BoundingBox, kind: Kind) -> dict[str, Any]:
        limit = IMAGERY_MAX_AREA_KM2 if kind == "imagery" else NOAA_DEM_MAX_AREA_KM2
        if bounds.area_km2() > limit:
            raise NOAAProviderError(f"Select an area smaller than {limit:,} km² to search NOAA")
        async with self._client() as client:
            footprints = await self._json(client, FOOTPRINT_URL, {
                "f": "json", "where": f"data_type = '{'DEM' if kind == 'dem' else 'Imagery'}'",
                "geometry": bounds.as_arcgis_bbox(), "geometryType": "esriGeometryEnvelope",
                "inSR": "4326", "spatialRel": "esriSpatialRelIntersects",
                "outFields": "id,title,metadata", "returnGeometry": "false",
                "resultRecordCount": "1000",
            })
            if footprints.get("exceededTransferLimit"):
                raise NOAAProviderError("Too many NOAA surveys intersect this area; choose a smaller rectangle")
            catalog = await self._catalog(client, kind)
        links = {dataset_id_from_link(link): link for link in catalog.get("links", []) if link.get("rel") == "child"}
        datasets = []
        for feature in footprints.get("features", []):
            attributes = feature.get("attributes") or {}
            dataset_id = int(attributes["id"])
            link = links.get(dataset_id)
            if link is None:
                continue
            title = str(attributes.get("title") or link.get("title") or dataset_id)
            # This workflow exports natural-color imagery, not sonar or color-infrared products.
            if kind == "imagery" and not any(word in title.casefold() for word in ("natural color", "4-band", "4 band", "naip")):
                continue
            datasets.append({
                "id": dataset_id, "title": title,
                "metadata_url": attributes.get("metadata"),
                "collection_url": public_data_url(urljoin(CATALOG_URLS[kind], link["href"])),
            })
        return {
            "provider": self.provider_name, "kind": kind,
            "datasets": sorted(datasets, key=lambda item: item["title"], reverse=True),
            "max_output_pixels": MAX_OUTPUT_PIXELS,
            "max_tiles": MAX_TILES,
            "note": "Survey footprints intersect this rectangle. Actual raster coverage and NoData are checked during extraction.",
        }

    async def _dataset(self, bounds: BoundingBox, kind: Kind, dataset_id: int) -> tuple[dict, dict]:
        availability = await self.availability(bounds, kind)
        dataset = next((item for item in availability["datasets"] if item["id"] == dataset_id), None)
        if dataset is None:
            raise NOAAProviderError("The selected NOAA survey is not available for this rectangle; check coverage again")
        async with self._client() as client:
            collection = await self._json(client, dataset["collection_url"])
        return dataset, collection

    async def reuse_status(self, bounds: BoundingBox, kind: Kind, dataset_id: int) -> dict:
        dataset, collection = await self._dataset(bounds, kind, dataset_id)
        return discovery_review("noaa", collection, dataset["collection_url"])

    async def _selection(self, bounds: BoundingBox, kind: Kind, dataset_id: int) -> tuple[dict, dict, list[dict]]:
        dataset, collection = await self._dataset(bounds, kind, dataset_id)
        review_selection("noaa", collection, dataset["collection_url"])
        async with self._client() as client:
            # NOAA publishes static FeatureCollections alongside each STAC collection.
            filenames = (
                [f"noaa_imagery_item_collection_m{dataset_id}.json", f"noaa_item_collection_m{dataset_id}.json"]
                if kind == "imagery" else
                [f"noaa_item_collection_m{dataset_id}.json", f"noaa_dem_item_collection_m{dataset_id}.json"]
            )
            features = await self._indexed_features(client, dataset, collection, bounds)
            if features is None:
                for filename in filenames:
                    try:
                        features = await self._features(client, urljoin(dataset["collection_url"], filename), bounds)
                        break
                    except _IndexNotFound:
                        if filename == filenames[-1]:
                            raise
            if features is None:
                raise NOAAProviderError("NOAA did not return a usable raster tile index")
        if not features:
            raise NOAAProviderError("No NOAA raster tiles intersect this rectangle")
        if len(features) > MAX_TILES:
            raise NOAAProviderError(f"This area intersects more than {MAX_TILES} NOAA tiles; draw a smaller rectangle")
        # A single selected survey is used; no mosaicking across different vertical datums.
        return dataset, collection, sorted(features, key=lambda feature: (str(feature.get("properties", {}).get("datetime", "")), str(feature.get("id", ""))), reverse=True)

    @staticmethod
    def _asset(feature: dict) -> dict:
        assets = [asset for asset in feature.get("assets", {}).values()
                  if ".tif" in urlparse(str(asset.get("href", ""))).path.lower()]
        if len(assets) != 1:
            raise NOAAProviderError("NOAA tile does not identify exactly one GeoTIFF asset")
        public_data_url(assets[0]["href"])
        return assets[0]

    @staticmethod
    def _vertical_metadata(source, asset: dict) -> tuple[str, str]:
        tags = {key.lower(): value for key, value in source.tags().items()}
        band = (asset.get("raster:bands") or [{}])[0]
        units = tags.get("vertical_units") or source.units[0] or band.get("unit")
        datum = tags.get("vertical_datum") or tags.get("vdatum")
        if source.crs:
            parsed = CRS.from_wkt(source.crs.to_wkt())
            for component in parsed.sub_crs_list:
                if component.is_vertical:
                    datum = datum or component.name
                    units = units or component.axis_info[0].unit_name
        return str(units or "Not declared"), str(datum or "Not declared")

    def _write_raster(self, bounds: BoundingBox, kind: Kind, features: list[dict],
                      bands: NAIPBands, original_directory: Path, output_path: Path,
                      tags: dict[str, str] | None = None) -> tuple[dict, list[dict]]:
        """Preserve native source windows, then merge using bounded 512-cell reads."""
        original_directory.mkdir(parents=True, exist_ok=True)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        records = []
        source_paths = []
        total_source_pixels = 0
        if len(features) > MAX_TILES:
            raise NOAAProviderError(f"This area intersects more than {MAX_TILES} NOAA tiles; draw a smaller rectangle")
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_MULTIRANGE="YES", GDAL_HTTP_TIMEOUT="60", GDAL_CACHEMAX=64 * 1024 * 1024):
            for number, feature in enumerate(features):
                checkpoint(30 + 25 * number // len(features), f"Reading NOAA tile {number + 1} of {len(features)}")
                asset = self._asset(feature)
                source_path = original_directory / f"source_{number:03d}.tif"
                with rasterio.open(asset["href"]) as source:
                    if source.crs is None:
                        raise NOAAProviderError("A NOAA raster has no declared CRS")
                    local_bounds = transform_bounds("EPSG:4326", source.crs, bounds.west, bounds.south, bounds.east, bounds.north, densify_pts=21)
                    raw = from_bounds(*local_bounds, source.transform)
                    left, top = max(0, math.floor(raw.col_off)), max(0, math.floor(raw.row_off))
                    right, bottom = min(source.width, math.ceil(raw.col_off + raw.width)), min(source.height, math.ceil(raw.row_off + raw.height))
                    if right <= left or bottom <= top:
                        continue
                    window = Window(left, top, right - left, bottom - top)
                    total_source_pixels += int(window.width * window.height)
                    if window.width * window.height > MAX_OUTPUT_PIXELS or total_source_pixels > MAX_SOURCE_PIXELS:
                        raise NOAAProviderError("NOAA native-resolution source windows exceed the pixel limit; draw a smaller rectangle")
                    indexes = [1] if kind == "dem" else self._band_indexes(source, asset, bands)
                    if not source_paths:
                        _, _, _, output_width, output_height = self._target_grid(bounds, source)
                        ensure_disk_space(output_path, output_width * output_height * len(indexes) * (4 if kind == "dem" else 1) * 2)
                    ensure_disk_space(source_path, int(window.width * window.height) * sum(np.dtype(dtype).itemsize for dtype in source.dtypes))
                    units, datum = self._vertical_metadata(source, asset) if kind == "dem" else ("Not applicable", "Not applicable")
                    profile = source.profile.copy()
                    # GDAL returns decoded RGB. YCbCr is a JPEG-only creation option.
                    profile.pop("photometric", None)
                    profile.update(driver="GTiff", width=int(window.width), height=int(window.height),
                                   transform=source.window_transform(window), tiled=True, blockxsize=512, blockysize=512, compress="deflate")
                    colorinterp = list(source.colorinterp)
                    for band_index, band_info in enumerate(asset.get("eo:bands", [])):
                        if str(band_info.get("common_name") or band_info.get("description") or "").lower() == "nir":
                            colorinterp[band_index] = ColorInterp.undefined
                            profile["ALPHA"] = "NO"
                    with rasterio.open(source_path, "w", **profile) as target:
                        for _, block in target.block_windows(1):
                            checkpoint()
                            read_window = Window(window.col_off + block.col_off, window.row_off + block.row_off, block.width, block.height)
                            target.write(source.read(window=read_window), window=block)
                            target.write_mask(source.dataset_mask(window=read_window), window=block)
                        target.update_tags(**source.tags())
                        target.colorinterp = tuple(colorinterp)
                        target.descriptions = source.descriptions
                        target.scales = source.scales
                        target.offsets = source.offsets
                        target.update_tags(vertical_units=units, vertical_datum=datum)
                    records.append({"id": str(feature.get("id")), "source_href": asset["href"],
                                    "properties": feature.get("properties", {}), "asset": asset,
                                    "item_license": feature.get("license"), "links": feature.get("links", []),
                                    "source_window": [left, top, right - left, bottom - top],
                                    "preserved_window": source_path.name,
                                    "crs": source.crs.to_string(), "nodata": "NaN" if source.nodata is not None and math.isnan(source.nodata) else source.nodata,
                                    "vertical_units": units, "vertical_datum": datum, "band_indexes": indexes})
                    if kind == "dem":
                        records[-1].update(scale=source.scales[0], offset=source.offsets[0])
                    records[-1]["preserved_window_integrity"] = file_integrity(source_path)
                    source_paths.append(source_path)
            if not source_paths:
                raise NOAAProviderError("The selected NOAA tiles contain no raster coverage in this rectangle")
            return self._merge(bounds, kind, bands, source_paths, records, output_path, tags), records

    @staticmethod
    def _band_indexes(source, asset: dict, bands: NAIPBands) -> list[int]:
        names = [str(band.get("common_name") or band.get("description") or "").lower() for band in asset.get("eo:bands", [])]
        colors = list(source.colorinterp)
        wanted = [("red", ColorInterp.red), ("green", ColorInterp.green), ("blue", ColorInterp.blue)]
        if bands == NAIPBands.rgbnir:
            wanted.append(("nir", ColorInterp.undefined))
        indexes = []
        for name, color in wanted:
            if name in names:
                indexes.append(names.index(name) + 1)
            elif color != ColorInterp.undefined and color in colors:
                indexes.append(colors.index(color) + 1)
            else:
                raise NOAAProviderError(f"The NOAA survey does not declare a {name} band; select a compatible survey or RGB output")
        if any(source.dtypes[index - 1] != "uint8" for index in indexes):
            raise NOAAProviderError("NOAA imagery extraction currently supports 8-bit natural-color surveys")
        return indexes

    @staticmethod
    def _target_grid(bounds: BoundingBox, source) -> tuple:
        horizontal = CRS.from_wkt(source.crs.to_wkt())
        if horizontal.is_compound:
            horizontal = horizontal.sub_crs_list[0]
        target_crs = rasterio.crs.CRS.from_wkt(horizontal.to_wkt())
        xres, yres = source.res
        left, bottom, right, top = transform_bounds("EPSG:4326", target_crs, bounds.west, bounds.south, bounds.east, bounds.north, densify_pts=21)
        width, height = max(1, math.ceil((right - left) / xres)), max(1, math.ceil((top - bottom) / yres))
        if width * height > MAX_OUTPUT_PIXELS:
            raise NOAAProviderError(f"NOAA output exceeds {MAX_OUTPUT_PIXELS:,} pixels at native spacing; draw a smaller rectangle")
        return horizontal, target_crs, from_origin(left, top, xres, yres), width, height

    @staticmethod
    def _merge(bounds: BoundingBox, kind: Kind, bands: NAIPBands, paths: list[Path], records: list[dict],
               output_path: Path, tags: dict[str, str] | None = None) -> dict:
        with ExitStack() as stack:
            sources = [stack.enter_context(rasterio.open(path)) for path in paths]
            horizontal, target_crs, transform, width, height = NOAAProvider._target_grid(bounds, sources[0])
            xres, yres = sources[0].res
            source_extents = [transform_bounds(source.crs, target_crs, *source.bounds, densify_pts=21) for source in sources]
            count = 1 if kind == "dem" else 4 if bands == NAIPBands.rgbnir else 3
            ensure_disk_space(output_path, width * height * count * (4 if kind == "dem" else 1) * 2)
            dtype = "float32" if kind == "dem" else "uint8"
            nodata = float("nan") if kind == "dem" else None
            factors = []
            if kind == "dem":
                datums = {record["vertical_datum"] for record in records}
                if len(datums) != 1:
                    raise NOAAProviderError("NOAA tiles have different vertical datums; choose a smaller rectangle")
                for record in records:
                    unit = record["vertical_units"].lower()
                    conversion = {"metre": 1, "meter": 1, "meters": 1, "metres": 1, "m": 1,
                                  "foot": 0.3048, "feet": 0.3048, "ft": 0.3048,
                                  "us survey foot": 1200 / 3937}.get(unit)
                    if conversion is None:
                        raise NOAAProviderError("NOAA elevation units are not declared or supported; a meter-scaled terrain preview cannot be built")
                    factors.append(conversion)
            vrts = [stack.enter_context(WarpedVRT(source, crs=target_crs, transform=transform, width=width, height=height,
                                                  dtype=dtype, nodata=nodata,
                                                  warp_mem_limit=32,
                                                  add_alpha=kind == "imagery" and ColorInterp.alpha not in source.colorinterp,
                                                  resampling=Resampling.bilinear)) for source in sources]
            valid_pixels = 0
            with rasterio.open(output_path, "w", driver="GTiff", width=width, height=height, count=count,
                               dtype=dtype, crs=target_crs, transform=transform, nodata=nodata, ALPHA="NO",
                               tiled=True, blockxsize=512, blockysize=512, compress="deflate", BIGTIFF="IF_SAFER") as target:
                checkpoint(62, "Building NOAA mosaic")
                for _, window in target.block_windows(1):
                    checkpoint()
                    block_left, block_bottom, block_right, block_top = window_bounds(window, transform)
                    data = np.full((count, int(window.height), int(window.width)), np.nan if kind == "dem" else 0, dtype=dtype)
                    valid = np.zeros(data.shape[1:], dtype=bool)
                    for index, vrt in enumerate(vrts):
                        source_left, source_bottom, source_right, source_top = source_extents[index]
                        if (source_right + xres <= block_left or source_left - xres >= block_right
                                or source_top + yres <= block_bottom or source_bottom - yres >= block_top):
                            continue
                        sample = vrt.read(records[index]["band_indexes"], window=window, masked=True)
                        mask = ~np.any(np.ma.getmaskarray(sample), axis=0)
                        if kind == "imagery":
                            alpha_index = list(vrt.colorinterp).index(ColorInterp.alpha) + 1
                            mask &= vrt.read(alpha_index, window=window) > 0
                        else:
                            mask &= np.all(np.isfinite(sample.data), axis=0)
                        use = mask & ~valid
                        if kind == "dem":
                            data[:, use] = (sample.data[:, use] * records[index].get("scale", 1) + records[index].get("offset", 0)) * factors[index]
                        else:
                            data[:, use] = sample.data[:, use]
                        valid |= mask
                    valid_pixels += int(np.count_nonzero(valid))
                    target.write(data, window=window)
                    target.write_mask(valid.astype("uint8") * 255, window=window)
                target.update_tags(provider="NOAA Digital Coast", derivative="AOI mosaic from native source windows",
                                   vertical_units="meters" if kind == "dem" else "Not applicable",
                                   vertical_datum=records[0]["vertical_datum"], **(tags or {}))
                if kind == "imagery":
                    target.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue) + ((ColorInterp.undefined,) if count == 4 else ())
            if not valid_pixels:
                raise NOAAProviderError("The selected NOAA survey contains only NoData in this rectangle")
        unit_factor = horizontal.axis_info[0].unit_conversion_factor if horizontal.is_projected else None
        return {"crs": target_crs.to_string(), "horizontal_units": horizontal.axis_info[0].unit_name,
                "width": width, "height": height, "pixel_count": width * height, "band_count": count,
                "resolution_m": xres * unit_factor if unit_factor is not None else None,
                "resolution": [xres, yres], "nodata": "NaN" if kind == "dem" else None,
                "coverage_percent": round(valid_pixels * 100 / (width * height), 2),
                "vertical_units": "meters" if kind == "dem" else "Not applicable",
                "vertical_datum": records[0]["vertical_datum"]}

    @staticmethod
    def _preview(imagery_path: Path, preview_path: Path) -> dict:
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

    async def acquire(self, bounds: BoundingBox, kind: Kind, dataset_id: int, bands: NAIPBands,
                      original_directory: Path, output_path: Path) -> tuple[dict, dict]:
        dataset, collection, features = await self._selection(bounds, kind, dataset_id)
        tiles = [(feature, [self._asset(feature)]) for feature in features]
        reuse = review_selection("noaa", collection, dataset["collection_url"], tiles)
        spatial, records = await asyncio.to_thread(self._write_raster, bounds, kind, features, bands,
                                                   original_directory, output_path, mosaic_tags(reuse))
        metadata_links = [link for link in collection.get("links", []) if link.get("rel") != "item"]
        evidence = {"provider": self.provider_name, "product": dataset["title"], "dataset_id": dataset_id,
                    "catalog": CATALOG_URLS[kind], "collection": {**{key: value for key, value in collection.items() if key != "links"},
                                                                  "links": metadata_links, "license_links": [link for link in metadata_links if link.get("rel") == "license"],
                                                                  "source_url": dataset["collection_url"]},
                    "source_urls": [*reuse["terms_urls"], CATALOG_URLS[kind], dataset["collection_url"], *([dataset["metadata_url"]] if dataset.get("metadata_url") else []), *[record["source_href"] for record in records]],
                    **reuse,
                    "bounds_wgs84": bounds.model_dump(), "items": records, "spatial": spatial,
                    "processing": "Native source windows preserved under data/original; bounded bilinear AOI mosaic." +
                                  (" Declared elevation units converted to meters; no vertical datum conversion." if kind == "dem" else " Original RGB/NIR sample units preserved.")}
        return spatial, evidence

    async def extract_dem(self, bounds: BoundingBox, dataset_id: int, output_path: Path, original_directory: Path) -> DownloadedAsset:
        _, evidence = await self.acquire(bounds, "dem", dataset_id, NAIPBands.rgb, original_directory / "sources", output_path)
        return DownloadedAsset(path=output_path, source_url=evidence["collection"]["source_url"],
                               provider_name=self.provider_name, product_name=evidence["product"],
                               acquisition_note=evidence["processing"], provider_metadata={
                                   "source_id": "noaa", "service": CATALOG_URLS["dem"],
                                   "license": evidence["source_license_summary"], "attribution": evidence["attribution"],
                                   "redistribution": evidence["license_note"], "noaa_evidence": json.dumps(evidence),
                                   "vertical_units": "meters", "vertical_datum": evidence["spatial"]["vertical_datum"],
                               })

    async def extract_imagery(self, bounds: BoundingBox, dataset_id: int, bands: NAIPBands,
                              original_directory: Path, manifest_path: Path, output_path: Path, preview_path: Path) -> dict:
        spatial, evidence = await self.acquire(bounds, "imagery", dataset_id, bands, original_directory / "sources", output_path)
        manifest_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        preview = await asyncio.to_thread(self._preview, output_path, preview_path)
        dates = sorted(str(record["properties"].get("datetime")) for record in evidence["items"] if record["properties"].get("datetime"))
        return {"source": "noaa", "noaa_dataset_id": dataset_id, "provider": self.provider_name,
                "product": evidence["product"], "attribution": evidence["attribution"],
                "license_note": evidence["license_note"], "source_license_summary": evidence["source_license_summary"],
                "years": sorted({int(date[:4]) for date in dates}, reverse=True),
                "acquisition_start": dates[0] if dates else None, "acquisition_end": dates[-1] if dates else None,
                "tile_count": len(evidence["items"]), "coverage_percent": spatial.pop("coverage_percent"),
                "spatial": spatial, "preview": preview}
