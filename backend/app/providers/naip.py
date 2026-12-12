from __future__ import annotations
from ..job_control import checkpoint

import asyncio
import json
import math
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.merge import merge
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from shapely.geometry import box, shape
from shapely.ops import unary_union

from ..config import (
    MPC_NAIP_COLLECTION,
    MPC_NAIP_SEARCH,
    MPC_NAIP_SIGN,
    NAIP_MAX_OUTPUT_PIXELS,
    NAIP_SIGN_URL,
    NAIP_STAC_COLLECTION_URL,
    NAIP_STAC_SEARCH_URL,
)
from ..models import BoundingBox, NAIPBands, NAIPSelectionMode
from ..limits import ensure_disk_space
from .reuse import CC_BY, REVIEW_DATE


CONUS = frozenset(
    "al ar az ca co ct dc de fl ga ia id il in ks ky la ma md me mi mn mo ms mt "
    "nc nd ne nh nj nm nv ny oh ok or pa ri sc sd tn tx ut va vt wa wi wv wy".split()
)
AGENCY_GUIDANCE = {
    "USDA": "https://www.fpacbc.usda.gov/geospatial-services/customer-services",
    "USGS": "https://www.usgs.gov/national-map-supporting-themes",
}
AGENCY_NOTE = (
    "Microsoft lists the NAIP collection as 'proprietary' without linked terms. "
    "Export relies on USDA and USGS public-domain guidance for USDA NAIP imagery "
    "in the contiguous United States. This guidance applies only to the imagery."
)


def _usda_licensor(providers: list | tuple) -> bool:
    found = False
    for provider in providers:
        roles = provider.get("roles")
        if not isinstance(roles, list):
            return False
        if "licensor" in roles or "producer" in roles:
            if provider.get("name") != "USDA Farm Service Agency":
                return False
            found |= "licensor" in roles and "producer" in roles
    return found


class NAIPProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class NAIPItem:
    id: str
    year: int
    acquisition_datetime: str
    gsd_m: float
    epsg: int
    href: str
    bbox: tuple[float, float, float, float]
    geometry: dict[str, Any] | None
    stac_license: str | None = None
    stac_providers: tuple[dict[str, Any], ...] = ()
    asset_metadata: dict[str, Any] | None = None
    stac_item_url: str | None = None
    stac_license_links: tuple[dict[str, str], ...] = ()
    asset_license_links: tuple[dict[str, str], ...] = ()
    collection_id: str | None = None
    state: str | None = None
    property_license: str | None = None

    @classmethod
    def from_feature(cls, feature: dict[str, Any]) -> "NAIPItem":
        properties = feature.get("properties") or {}
        asset = (feature.get("assets") or {}).get("image") or {}
        raw_bbox = feature.get("bbox") or []
        raw_datetime = str(properties.get("datetime") or "")
        raw_year = properties.get("naip:year") or raw_datetime[:4]
        epsg = properties.get("proj:epsg")
        if properties.get("proj:code") is not None:
            code = re.fullmatch(r"EPSG:([1-9][0-9]*)", str(properties["proj:code"]))
            if not code or (epsg is not None and str(epsg) != code[1]):
                raise NAIPProviderError("Unsupported or conflicting NAIP projection metadata")
            epsg = int(code[1])
        gsd = float(properties.get("gsd") or 0)
        raw_providers = [*(feature.get("providers") or []), *(properties.get("providers") or [])]
        providers = tuple(
            dict(provider)
            for provider in raw_providers
            if isinstance(provider, dict)
        )
        raw_links = [*(feature.get("links") or []), *(properties.get("links") or [])]
        stac_item_url = next(
            (
                str(link["href"])
                for link in raw_links
                if isinstance(link, dict)
                and link.get("rel") == "self"
                and link.get("href")
            ),
            None,
        )
        stac_license_links = tuple(
            {
                key: str(link[key])
                for key in ("href", "title", "type")
                if link.get(key)
            }
            for link in raw_links
            if isinstance(link, dict)
            and link.get("rel") == "license"
            and link.get("href")
        )
        asset_license_links = tuple(
            {
                key: str(link[key])
                for key in ("href", "title", "type")
                if link.get(key)
            }
            for link in asset.get("links") or []
            if isinstance(link, dict)
            and link.get("rel") == "license"
            and link.get("href")
        )
        raw_license = feature.get("license") or properties.get("license")
        stac_license = str(raw_license) if raw_license else None
        asset_metadata = {
            key: asset[key]
            for key in ("title", "description", "type", "roles", "license", "attribution")
            if key in asset
        }
        if (len(raw_bbox) < 4 or not asset.get("href") or not epsg or not raw_year
                or not math.isfinite(gsd) or gsd <= 0):
            raise NAIPProviderError("The NAIP catalog returned an item with incomplete spatial metadata")
        return cls(
            id=str(feature["id"]),
            year=int(raw_year),
            acquisition_datetime=raw_datetime,
            gsd_m=gsd,
            epsg=int(epsg),
            href=str(asset["href"]),
            bbox=tuple(float(value) for value in raw_bbox[:4]),
            geometry=feature.get("geometry"),
            stac_license=stac_license,
            stac_providers=providers,
            asset_metadata=asset_metadata,
            stac_item_url=stac_item_url,
            stac_license_links=stac_license_links,
            asset_license_links=asset_license_links,
            collection_id=feature.get("collection"),
            property_license=properties.get("license"),
            state=str(properties.get("naip:state") or "") or None,
        )

    def footprint(self):
        try:
            return shape(self.geometry) if self.geometry else box(*self.bbox)
        except Exception:
            return box(*self.bbox)


class NAIPProvider:
    provider_name = "USDA NAIP via Microsoft Planetary Computer"
    product_name = "NAIP AOI GeoTIFF mosaic"
    attribution = "NAIP imagery provided by USDA Farm Service Agency"
    non_spdx_license_values = {"other", "proprietary", "various"}
    recognized_license_declarations = {
        "cc0-1.0",
        "cc-by-4.0",
        "pddl-1.0",
        "public-domain",
        "us-pd",
    }
    license_note = "Keep the USDA source credit and license record. Identify any changes when sharing."
    standard_terms = {
        "cc-by-4.0": CC_BY,
        "cc0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
        "pddl-1.0": "https://opendatacommons.org/licenses/pddl/1-0/",
    }

    def __init__(
        self,
        search_url: str = NAIP_STAC_SEARCH_URL,
        collection_url: str = NAIP_STAC_COLLECTION_URL,
        sign_url: str = NAIP_SIGN_URL,
        max_output_pixels: int = NAIP_MAX_OUTPUT_PIXELS,
    ) -> None:
        self.search_url = search_url
        self.collection_url = collection_url
        self.sign_url = sign_url
        self.max_output_pixels = max_output_pixels
        self.collection_metadata: dict[str, Any] = {}

    @staticmethod
    def collection_metadata_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
        license_links = [
            {
                key: link[key]
                for key in ("href", "title", "type")
                if link.get(key)
            }
            for link in payload.get("links") or []
            if isinstance(link, dict) and link.get("rel") == "license" and link.get("href")
        ]
        providers = [
            dict(provider)
            for provider in payload.get("providers") or []
            if isinstance(provider, dict)
        ]
        return {
            "id": payload.get("id"),
            "title": payload.get("title"),
            "license": payload.get("license"),
            "license_links": license_links,
            "providers": providers,
            "source_url": next(
                (
                    str(link["href"])
                    for link in payload.get("links") or []
                    if isinstance(link, dict)
                    and link.get("rel") == "self"
                    and link.get("href")
                ),
                None,
            ),
        }

    @classmethod
    def validate_collection_license_metadata(cls, metadata: dict[str, Any]) -> None:
        declaration = str(metadata.get("license") or "").strip()
        license_links = metadata.get("license_links") or []
        if not declaration and not license_links:
            raise ValueError("collection response does not declare or link a license")
        normalized = declaration.casefold()
        if normalized in cls.non_spdx_license_values and not license_links:
            raise ValueError(
                f"collection license '{declaration}' requires a linked license text"
            )
        if declaration and normalized not in cls.recognized_license_declarations and not license_links:
            raise ValueError(
                f"collection license '{declaration}' is not recognized and has no linked license text"
            )

    def effective_item_license(
        self,
        item: NAIPItem,
    ) -> tuple[str, str, tuple[dict[str, str], ...]]:
        asset_license = str((item.asset_metadata or {}).get("license") or "").strip()
        item_license = str(item.stac_license or "").strip()
        if asset_license and item_license and asset_license.casefold() != item_license.casefold():
            raise NAIPProviderError(
                f"NAIP item {item.id} has conflicting asset and item license declarations "
                f"('{asset_license}' and '{item_license}'); extraction is disabled until "
                "the source record is reviewed"
            )
        if asset_license:
            return asset_license, "asset", item.asset_license_links
        if item_license:
            return item_license, "item", item.stac_license_links
        collection_license = str(self.collection_metadata.get("license") or "").strip()
        collection_links = tuple(self.collection_metadata.get("license_links") or ())
        return collection_license, "collection", collection_links

    def _uses_agency_guidance(self, items: list[NAIPItem]) -> bool:
        # Supplemental evidence applies solely to the known unlinked MPC record.
        metadata = self.collection_metadata
        if not (
            items
            and self.collection_url == MPC_NAIP_COLLECTION
            and self.search_url == MPC_NAIP_SEARCH
            and self.sign_url == MPC_NAIP_SIGN
            and metadata.get("id") == "naip"
            and metadata.get("source_url") == MPC_NAIP_COLLECTION
            and metadata.get("license") == "proprietary"
            and not metadata.get("license_links")
            and _usda_licensor(metadata.get("providers") or [])
        ):
            return False
        for item in items:
            if (
                item.collection_id != "naip"
                or item.state not in CONUS
                or not item.id.startswith(f"{item.state}_")
                or item.stac_item_url != f"{MPC_NAIP_COLLECTION}/items/{item.id}"
                or (item.stac_providers and not _usda_licensor(item.stac_providers))
                or item.stac_license or item.stac_license_links
                or (item.asset_metadata or {}).get("license") or item.asset_license_links
            ):
                return False
            prefix = f"https://naipeuwest.blob.core.windows.net/naip/v002/{item.state}/{item.year}/"
            if not item.href.startswith(prefix):
                return False
            path = re.fullmatch(
                rf"{item.state}_[0-9]+cm_{item.year}/[0-9]+/(?:[0-9]+/)?([A-Za-z0-9_-]+)\.tif",
                item.href[len(prefix):],
            )
            # Older item IDs may append a processing date absent from the blob name.
            if not path or not re.fullmatch(rf"{item.state}_{path[1]}(?:_[0-9]{{8}})?", item.id):
                return False
        return True

    def validate_selected_item_licenses(self, items: list[NAIPItem]) -> dict[str, Any]:
        """Return the evidence shared by discovery, the GeoTIFF and the export manifest."""
        if self._uses_agency_guidance(items):
            return {
                "license_note": AGENCY_NOTE,
                "source_license_summary": self.source_license_summary(items),
                "agency_guidance": AGENCY_GUIDANCE,
                "terms_reviewed": REVIEW_DATE,
                "terms_urls": list(AGENCY_GUIDANCE.values()),
                "source_urls": list(AGENCY_GUIDANCE.values()),
            }
        try:
            self.validate_collection_license_metadata(self.collection_metadata)
        except ValueError as exc:
            raise NAIPProviderError(
                "The NAIP collection license metadata is not valid for redistribution: "
                f"{exc}"
            ) from exc
        for item in items:
            declaration, level, license_links = self.effective_item_license(item)
            if not declaration and not license_links:
                raise NAIPProviderError(
                    f"NAIP item {item.id} has no effective license declaration or link; "
                    "extraction is disabled until its redistribution terms can be verified"
                )
            normalized = declaration.casefold()
            if declaration and normalized not in self.recognized_license_declarations and not license_links:
                raise NAIPProviderError(
                    f"NAIP item {item.id} has unrecognized {level}-level license '{declaration}' "
                    "without a same-record linked license text; extraction is disabled until its "
                    "redistribution terms can be verified"
                )
        # A link by itself documents a claim but does not establish reuse rights.
        declared = str(self.collection_metadata.get("license") or "").strip().casefold()
        if declared not in self.recognized_license_declarations:
            raise NAIPProviderError("Unreviewed NAIP collection terms. Choose a different acquisition.")
        terms = self.standard_terms.get(declared)
        links = list(self.collection_metadata.get("license_links") or [])
        for item in items:
            for value in (item.stac_license, item.property_license, (item.asset_metadata or {}).get("license")):
                if value and str(value).strip().casefold() != declared:
                    raise NAIPProviderError("Unreviewed or conflicting NAIP tile terms.")
            links.extend((*item.stac_license_links, *item.asset_license_links))
        if any(not terms or link.get("href") not in (terms, terms.rstrip("/")) for link in links):
            raise NAIPProviderError("Unreviewed NAIP license link.")
        return {
            "license_note": self.license_note,
            "terms_urls": [terms] if terms else [],
            "source_urls": [terms] if terms else [],
            "terms_reviewed": REVIEW_DATE,
            "source_license_summary": self.source_license_summary(items),
        }

    def _license_status(self, items: list[NAIPItem]) -> dict[str, Any]:
        try:
            return {"export_blocked": None, "attribution": self.attribution, **self.validate_selected_item_licenses(items)}
        except NAIPProviderError as exc:
            return {
                "export_blocked": f"Coverage only. {exc}",
                "source_license_summary": self.collection_metadata.get("license") or "Unverified",
                "license_note": self.license_note,
            }

    async def _load_collection_metadata(self, client: httpx.AsyncClient) -> None:
        try:
            response = await client.get(self.collection_url)
            response.raise_for_status()
            if self.collection_url == MPC_NAIP_COLLECTION and str(response.url) != MPC_NAIP_COLLECTION:
                raise ValueError("unexpected NAIP collection endpoint")
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("collection response is not an object")
            metadata = self.collection_metadata_from_payload(payload)
            # Discovery is read-only. Export independently validates the live
            # collection and selected items before signing or reading any pixels.
            self.collection_metadata = metadata
        except (httpx.HTTPError, ValueError) as exc:
            raise NAIPProviderError(
                "The NAIP collection license metadata is unavailable; extraction is disabled "
                f"until its redistribution terms can be verified: {exc}"
            ) from exc

    async def search(self, bounds: BoundingBox) -> list[NAIPItem]:
        params: dict[str, str | int] | None = {
            "collections": "naip",
            "bbox": bounds.as_arcgis_bbox(),
            "limit": 500,
        }
        url: str | None = self.search_url
        features: list[dict[str, Any]] = []
        headers = {"User-Agent": "GeospatialExtractionStudio/0.5.0 (local NAIP extractor)"}
        async with httpx.AsyncClient(timeout=45, headers=headers, follow_redirects=True) as client:
            await self._load_collection_metadata(client)
            while url and len(features) < 5_000:
                checkpoint()
                try:
                    response = await client.get(url, params=params)
                    response.raise_for_status()
                    if self.search_url == MPC_NAIP_SEARCH and str(response.url).partition("?")[0] != MPC_NAIP_SEARCH:
                        raise ValueError("unexpected NAIP search endpoint")
                    payload = response.json()
                except (httpx.HTTPError, ValueError) as exc:
                    raise NAIPProviderError(f"The NAIP catalog is unavailable: {exc}") from exc
                features.extend(payload.get("features") or [])
                next_link = next(
                    (link for link in payload.get("links") or [] if link.get("rel") == "next"),
                    None,
                )
                url = str(next_link["href"]) if next_link and next_link.get("href") else None
                params = None
            if url:
                raise NAIPProviderError("NAIP catalog results exceed the local search budget; select a smaller area or a narrower survey")
        items: list[NAIPItem] = []
        for feature in features:
            try:
                items.append(NAIPItem.from_feature(feature))
            except (KeyError, TypeError, ValueError, NAIPProviderError):
                continue
        if not items:
            raise NAIPProviderError("No published NAIP imagery intersects the selected location")
        return sorted(items, key=lambda item: (item.acquisition_datetime, item.id), reverse=True)

    @staticmethod
    def coverage(bounds: BoundingBox, items: list[NAIPItem]) -> float:
        aoi = box(bounds.west, bounds.south, bounds.east, bounds.north)
        intersections = [item.footprint().intersection(aoi) for item in items]
        intersections = [geometry for geometry in intersections if not geometry.is_empty]
        if not intersections or aoi.area <= 0:
            return 0.0
        return min(1.0, unary_union(intersections).area / aoi.area)

    def summarize(self, bounds: BoundingBox, items: list[NAIPItem]) -> dict[str, Any]:
        by_year: dict[int, list[NAIPItem]] = {}
        aoi = box(bounds.west, bounds.south, bounds.east, bounds.north)
        for item in items:
            if item.footprint().intersects(aoi):
                by_year.setdefault(item.year, []).append(item)
        years: list[dict[str, Any]] = []
        latest_complete_year: int | None = None
        for year in sorted(by_year, reverse=True):
            year_items = by_year[year]
            coverage = self.coverage(bounds, year_items)
            if latest_complete_year is None and coverage >= 0.995:
                latest_complete_year = year
            dates = sorted(item.acquisition_datetime for item in year_items if item.acquisition_datetime)
            gsd = min(item.gsd_m for item in year_items)
            years.append(
                {
                    "year": year,
                    **self._license_status(year_items),
                    "coverage_percent": round(coverage * 100, 1),
                    "fully_covered": coverage >= 0.995,
                    "tile_count": len(year_items),
                    "gsd_m": gsd,
                    "acquisition_start": dates[0] if dates else None,
                    "acquisition_end": dates[-1] if dates else None,
                    "estimated_pixels": round(bounds.area_km2() * 1_000_000 / (gsd * gsd)),
                }
            )
        latest_items = self.select_items(bounds, items, NAIPSelectionMode.latest_per_tile, None)
        latest_dates = sorted(item.acquisition_datetime for item in latest_items if item.acquisition_datetime)
        latest_gsd = min(item.gsd_m for item in latest_items)
        return {
            "provider": self.provider_name,
            "catalog": "Microsoft Planetary Computer STAC collection naip",
            **self._license_status(latest_items),
            "collection": self.collection_metadata,
            "attribution": self.attribution,
            "latest_complete_year": latest_complete_year,
            "latest_acquisition_date": latest_dates[-1] if latest_dates else None,
            "latest_per_tile_years": sorted({item.year for item in latest_items}, reverse=True),
            "latest_per_tile_coverage_percent": round(self.coverage(bounds, latest_items) * 100, 1),
            "latest_per_tile_gsd_m": latest_gsd,
            "latest_per_tile_estimated_pixels": round(
                bounds.area_km2() * 1_000_000 / (latest_gsd * latest_gsd)
            ),
            "max_output_pixels": self.max_output_pixels,
            "years": years,
        }

    def select_items(
        self,
        bounds: BoundingBox,
        items: list[NAIPItem],
        mode: NAIPSelectionMode,
        year: int | None,
    ) -> list[NAIPItem]:
        aoi = box(bounds.west, bounds.south, bounds.east, bounds.north)
        if mode == NAIPSelectionMode.year:
            selected = [item for item in items if item.year == year and item.footprint().intersects(aoi)]
            if not selected:
                raise NAIPProviderError(f"NAIP imagery for {year} does not intersect the selected location")
            if self.coverage(bounds, selected) < 0.995:
                raise NAIPProviderError(f"NAIP {year} does not completely cover the selected location")
            return selected

        if mode == NAIPSelectionMode.latest_complete:
            for candidate_year in sorted({item.year for item in items}, reverse=True):
                selected = [item for item in items if item.year == candidate_year and item.footprint().intersects(aoi)]
                if self.coverage(bounds, selected) >= 0.995:
                    return selected
            raise NAIPProviderError("No single NAIP acquisition year completely covers the selected location")

        remaining = aoi
        selected = []
        for item in sorted(items, key=lambda value: (value.acquisition_datetime, value.id), reverse=True):
            contribution = item.footprint().intersection(remaining)
            if contribution.is_empty or contribution.area <= aoi.area * 1e-10:
                continue
            selected.append(item)
            remaining = remaining.difference(item.footprint())
            if remaining.is_empty or remaining.area / aoi.area <= 0.005:
                break
        if self.coverage(bounds, selected) < 0.995:
            raise NAIPProviderError("Published NAIP imagery does not completely cover the selected location")
        return selected

    async def _sign_items(self, items: list[NAIPItem]) -> list[str]:
        headers = {"User-Agent": "GeospatialExtractionStudio/0.5.0 (local NAIP extractor)"}
        async with httpx.AsyncClient(timeout=30, headers=headers, follow_redirects=True) as client:
            limiter = asyncio.Semaphore(4)
            async def sign_item(item: NAIPItem) -> str:
                try:
                    async with limiter:
                        response = await client.get(self.sign_url, params={"href": item.href})
                    response.raise_for_status()
                    return str(response.json()["href"])
                except (httpx.HTTPError, KeyError, ValueError) as exc:
                    raise NAIPProviderError(f"Could not authorize access to NAIP tile {item.id}: {exc}") from exc

            return list(await asyncio.gather(*(sign_item(item) for item in items)))

    def _write_mosaic(
        self,
        bounds: BoundingBox,
        items: list[NAIPItem],
        signed_urls: list[str],
        bands: NAIPBands,
        selection_mode: NAIPSelectionMode,
        output_path: Path,
        evidence: dict[str, Any],
    ) -> dict[str, Any]:
        target_epsg = items[0].epsg
        target_crs = f"EPSG:{target_epsg}"
        resolution = min(item.gsd_m for item in items)
        target_bounds = transform_bounds(
            "EPSG:4326",
            target_crs,
            bounds.west,
            bounds.south,
            bounds.east,
            bounds.north,
            densify_pts=21,
        )
        width = math.ceil(target_bounds[2] / resolution) - math.floor(target_bounds[0] / resolution)
        height = math.ceil(target_bounds[3] / resolution) - math.floor(target_bounds[1] / resolution)
        pixel_count = width * height
        if pixel_count > self.max_output_pixels:
            raise NAIPProviderError(
                f"The requested native-resolution mosaic is approximately {pixel_count:,} pixels; "
                f"reduce the area below the {self.max_output_pixels:,}-pixel safety limit"
            )
        indexes = [1, 2, 3] if bands == NAIPBands.rgb else [1, 2, 3, 4]
        ensure_disk_space(output_path, pixel_count * len(indexes) * 3)
        datasets: list[Any] = []
        sources: list[Any] = []
        output_path.parent.mkdir(parents=True, exist_ok=True)
        env_options = {
            "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
            "GDAL_HTTP_MULTIRANGE": "YES",
            "VSI_CACHE": "TRUE",
            "VSI_CACHE_SIZE": 16_777_216,
        }
        try:
            with rasterio.Env(**env_options):
                for item, url in zip(items, signed_urls, strict=True):
                    checkpoint()
                    dataset = rasterio.open(url)
                    datasets.append(dataset)
                    if dataset.count < len(indexes):
                        raise NAIPProviderError(f"NAIP tile {item.id} does not contain the requested bands")
                    if dataset.crs and dataset.crs.to_epsg() != target_epsg:
                        vrt = WarpedVRT(dataset, crs=target_crs, resampling=Resampling.bilinear)
                        sources.append(vrt)
                    else:
                        sources.append(dataset)
                merge(
                    sources,
                    bounds=target_bounds,
                    res=resolution,
                    nodata=0,
                    dtype="uint8",
                    indexes=indexes,
                    output_count=len(indexes),
                    resampling=Resampling.bilinear,
                    method="first",
                    target_aligned_pixels=True,
                    mem_limit=96,
                    dst_path=output_path,
                    dst_kwds={
                        "driver": "GTiff",
                        "compress": "DEFLATE",
                        "predictor": 2,
                        "ALPHA": "NO",
                        "tiled": True,
                        "blockxsize": 512,
                        "blockysize": 512,
                        "BIGTIFF": "IF_SAFER",
                    },
                )
        except NAIPProviderError:
            raise
        except Exception as exc:
            raise NAIPProviderError(f"Could not build the NAIP GeoTIFF mosaic: {exc}") from exc
        finally:
            for source in reversed(sources):
                if isinstance(source, WarpedVRT):
                    source.close()
            for dataset in reversed(datasets):
                dataset.close()

        with rasterio.open(output_path, "r+") as dataset:
            descriptions = ["Red", "Green", "Blue"] + (["Near infrared"] if len(indexes) == 4 else [])
            dataset.descriptions = tuple(descriptions)
            dataset.update_tags(
                provider=self.provider_name,
                product=self.product_name,
                attribution=self.attribution,
                source_license_summary=evidence["source_license_summary"],
                collection_license=str(self.collection_metadata.get("license") or "Not declared"),
                collection_license_url=str(
                    (self.collection_metadata.get("license_links") or [{}])[0].get("href")
                    or "Not declared"
                ),
                license_note=evidence["license_note"],
                terms_reviewed=evidence["terms_reviewed"],
                terms_urls=" ".join(evidence["terms_urls"]),
                selection_mode=selection_mode.value,
                acquisition_years=",".join(str(value) for value in sorted({item.year for item in items})),
            )
            if "agency_guidance" in evidence:
                dataset.update_tags(agency_guidance=json.dumps(evidence["agency_guidance"]))
            factors = [factor for factor in (2, 4, 8, 16, 32) if min(dataset.width, dataset.height) // factor >= 64]
            if factors:
                dataset.build_overviews(factors, Resampling.average)
                dataset.update_tags(ns="rio_overview", resampling="average")
            return {
                "crs": dataset.crs.to_string() if dataset.crs else "Not declared",
                "width": dataset.width,
                "height": dataset.height,
                "pixel_count": dataset.width * dataset.height,
                "band_count": dataset.count,
                "resolution_m": resolution,
                "nodata": dataset.nodata,
            }

    @staticmethod
    def _png_chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    def _write_preview(self, imagery_path: Path, preview_path: Path) -> dict[str, int]:
        with rasterio.open(imagery_path) as dataset:
            scale = min(1.0, 1024 / max(dataset.width, dataset.height))
            width = max(1, round(dataset.width * scale))
            height = max(1, round(dataset.height * scale))
            rgb = dataset.read(
                [1, 2, 3],
                out_shape=(3, height, width),
                resampling=Resampling.bilinear,
            )
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
        rows = b"".join(b"\x00" + np.moveaxis(rgb, 0, 2)[row].tobytes() for row in range(height))
        png = b"\x89PNG\r\n\x1a\n"
        png += self._png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        png += self._png_chunk(b"IDAT", zlib.compress(rows, 6))
        png += self._png_chunk(b"IEND", b"")
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        preview_path.write_bytes(png)
        return {"width": width, "height": height}

    async def availability(self, bounds: BoundingBox) -> dict[str, Any]:
        return self.summarize(bounds, await self.search(bounds))

    async def extract(
        self,
        bounds: BoundingBox,
        selection_mode: NAIPSelectionMode,
        year: int | None,
        bands: NAIPBands,
        manifest_path: Path,
        output_path: Path,
        preview_path: Path,
    ) -> dict[str, Any]:
        items = await self.search(bounds)
        selected = self.select_items(bounds, items, selection_mode, year)
        evidence = self.validate_selected_item_licenses(selected)
        checkpoint(45, "Preparing NAIP source tiles and mosaic")
        signed_urls = await self._sign_items(selected)
        if "agency_guidance" in evidence and any(
            url.partition("?")[0] != item.href for url, item in zip(signed_urls, selected, strict=True)
        ):
            raise NAIPProviderError("Signed NAIP asset does not match the verified source")
        spatial = await asyncio.to_thread(
            self._write_mosaic,
            bounds,
            selected,
            signed_urls,
            bands,
            selection_mode,
            output_path,
            evidence,
        )
        preview = await asyncio.to_thread(self._write_preview, output_path, preview_path)
        dates = sorted(item.acquisition_datetime for item in selected if item.acquisition_datetime)
        years = sorted({item.year for item in selected}, reverse=True)
        manifest = {
            "provider": self.provider_name,
            "catalog": "Microsoft Planetary Computer STAC collection naip",
            "collection": self.collection_metadata,
            "attribution": self.attribution,
            **evidence,
            "selection_mode": selection_mode.value,
            "requested_year": year,
            "bounds_wgs84": bounds.model_dump(),
            "items": [
                {
                    "id": item.id,
                    "collection_id": item.collection_id,
                    "state": item.state,
                    "year": item.year,
                    "acquisition_datetime": item.acquisition_datetime,
                    "gsd_m": item.gsd_m,
                    "epsg": item.epsg,
                    "source_href": item.href,
                    "stac_item_url": item.stac_item_url,
                    "license": item.stac_license,
                    "property_license": item.property_license,
                    "license_links": list(item.stac_license_links),
                    "asset_license_links": list(item.asset_license_links),
                    "effective_license": dict(
                        zip(("declaration", "level", "links"), self.effective_item_license(item))
                    ),
                    "providers": list(item.stac_providers),
                    "asset_metadata": item.asset_metadata or {},
                }
                for item in selected
            ],
        }
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {
            "provider": self.provider_name,
            "product": self.product_name,
            "attribution": self.attribution,
            "license_note": manifest["license_note"],
            "source_license_summary": manifest["source_license_summary"],
            "years": years,
            "acquisition_start": dates[0] if dates else None,
            "acquisition_end": dates[-1] if dates else None,
            "tile_count": len(selected),
            "coverage_percent": round(self.coverage(bounds, selected) * 100, 1),
            "spatial": spatial,
            "preview": preview,
        }

    def source_license_summary(self, items: list[NAIPItem]) -> str:
        if self._uses_agency_guidance(items):
            return "USDA and USGS identify NAIP imagery as public domain. Microsoft STAC lists 'proprietary' without linked terms."
        source_licenses: set[str] = set()
        for item in items:
            declaration, level, effective_links = self.effective_item_license(item)
            if level == "collection":
                continue
            if not declaration:
                continue
            if effective_links:
                links = "; ".join(
                    f"{str(link.get('title') or 'linked license')}: {link['href']}"
                    for link in effective_links
                )
                source_licenses.add(f"{declaration} (linked terms: {links})")
            else:
                source_licenses.add(declaration)
        if source_licenses:
            return "Source asset/item declarations: " + "; ".join(sorted(source_licenses))

        collection_license = self.collection_metadata.get("license")
        license_links = self.collection_metadata.get("license_links") or []
        if (
            collection_license
            and str(collection_license).lower() in self.non_spdx_license_values
            and license_links
        ):
            linked_terms = "; ".join(
                f"{str(link.get('title') or 'linked license')}: {link['href']}"
                for link in license_links
            )
            return (
                f"Linked license terms: {linked_terms} "
                f"(catalog uses legacy STAC '{collection_license}' for non-SPDX terms)"
            )
        parts = []
        if collection_license:
            parts.append(f"collection declaration: {collection_license}")
        for link in license_links:
            label = str(link.get("title") or "linked license")
            parts.append(f"{label}: {link['href']}")
        return "; ".join(parts) if parts else "Not declared by source STAC assets, items, or collection"
