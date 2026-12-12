"""Public imagery catalogs. Client selections never supply remote asset URLs."""
from __future__ import annotations
from ..job_control import checkpoint

import asyncio
import hashlib
import json
import time
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from shapely.geometry import box, shape
from shapely.ops import unary_union

from ..config import CACHE_DIR, NAIP_SIGN_URL
from ..limits import IMAGERY_MAX_AREA_KM2, NOAA_MAX_OUTPUT_PIXELS, NOAA_MAX_TILES
from ..models import BoundingBox, ImagerySource, NAIPExtractionRequest
from .imagery_raster import write_imagery, write_preview
from .reuse import SENTINEL_COLLECTION, SWISS_COLLECTION, discovery_review, mosaic_tags, review_selection

LINZ_CATALOG = "https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json"
SENTINEL_SEARCH = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
LINZ_REGIONS = (
    "auckland", "bay-of-plenty", "canterbury", "chatham-islands", "gisborne", "hawkes-bay",
    "manawatu-whanganui", "marlborough", "nelson", "northland", "otago", "southland",
    "taranaki", "tasman", "waikato", "wellington", "west-coast",
)
NAMES = {"linz": "LINZ aerial imagery", "swissimage": "swisstopo SWISSIMAGE", "sentinel2": "Copernicus Sentinel-2 via Microsoft Planetary Computer"}
MAX_PAGES = 20
MAX_LINZ_ITEMS = 20_000


class ImageryProviderError(ValueError):
    pass


def public_url(url: str, source: str, *, asset: bool = False) -> str:
    parsed = urlsplit(url)
    hosts = {
        "linz": {"nz-imagery.s3.ap-southeast-2.amazonaws.com", "nz-imagery.s3-ap-southeast-2.amazonaws.com"},
        "swissimage": {"data.geo.admin.ch"},
        "sentinel2": {"planetarycomputer.microsoft.com"},
    }[source]
    host = parsed.hostname or ""
    if source == "sentinel2" and asset:
        allowed = host.startswith("sentinel2l2a") and host.endswith(".blob.core.windows.net")
    else:
        allowed = host in hosts
    if not allowed or parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username or parsed.password:
        raise ImageryProviderError("The imagery catalog returned an unsupported URL")
    return url


def intersects(bounds: BoundingBox, feature: dict) -> bool:
    aoi = box(bounds.west, bounds.south, bounds.east, bounds.north)
    geometry = feature.get("geometry")
    footprint = shape(geometry) if geometry else box(*feature["bbox"])
    return footprint.intersection(aoi).area > 0


def coverage(bounds: BoundingBox, features: list[dict]) -> float:
    aoi = box(bounds.west, bounds.south, bounds.east, bounds.north)
    geometries = [(shape(f["geometry"]) if f.get("geometry") else box(*f["bbox"])).intersection(aoi) for f in features]
    return round(100 * unary_union(geometries).area / aoi.area, 1) if geometries else 0.0


def collection_record(collection: dict, url: str) -> dict:
    return {**{key: value for key, value in collection.items() if key != "links"},
            "source_url": url,
            "license_links": [link for link in collection.get("links", []) if link.get("rel") == "license"]}


class InternationalImageryProvider:
    def __init__(self, source: str | ImagerySource, *, transport=None, cache_dir: Path | None = CACHE_DIR / "imagery-catalogs"):
        self.source = source.value if isinstance(source, ImagerySource) else source
        if self.source not in NAMES:
            raise ImageryProviderError("Unsupported international imagery source")
        self.transport, self.cache_dir = transport, cache_dir
        self.semaphore = asyncio.Semaphore(8)

    async def _json(self, client, url: str, *, params=None, cached=False) -> dict:
        public_url(url, self.source)
        cache = None
        if cached and self.cache_dir:
            cache = self.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".json")
            if cache.is_file() and time.time() - cache.stat().st_mtime < 86400:
                try:
                    return json.loads(await asyncio.to_thread(cache.read_text, encoding="utf-8"))
                except (ValueError, OSError):
                    pass
        try:
            async with self.semaphore:
                async with client.stream("GET", url, params=params) as response:
                    response.raise_for_status()
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 16 * 1024 * 1024:
                            raise ImageryProviderError("Catalog document exceeds the 16 MiB metadata budget")
                        chunks.append(chunk)
                payload = json.loads(b"".join(chunks))
            if not isinstance(payload, dict):
                raise ImageryProviderError("The provider returned an invalid catalog document")
            if cache:
                await asyncio.to_thread(self._cache, cache, payload)
            return payload
        except (httpx.HTTPError, ValueError) as exc:
            if isinstance(exc, ImageryProviderError):
                raise
            raise ImageryProviderError(f"{NAMES[self.source]} catalog is unavailable: {exc}") from exc

    @staticmethod
    def _cache(path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic replacement keeps concurrent coverage checks from reading partial JSON.
        temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    async def _features(self, client, url, params):
        features = []
        for _ in range(MAX_PAGES):
            payload = await self._json(client, url, params=params)
            features.extend(payload.get("features") or [])
            next_link = next((link for link in payload.get("links", []) if link.get("rel") == "next"), None)
            if not next_link:
                return features
            if next_link.get("method", "GET") != "GET":
                raise ImageryProviderError("Catalog pagination requires an unsupported method")
            url, params = urljoin(url, next_link["href"]), None
        raise ImageryProviderError("Catalog search exceeds the local metadata budget; reduce the area or date range")

    async def _linz_collections(self, client, bounds, region):
        if region not in LINZ_REGIONS:
            raise ImageryProviderError("Choose a supported LINZ region")
        root = await self._json(client, LINZ_CATALOG, cached=True)
        links = [link for link in root.get("links", []) if link.get("rel") == "child"
                 and f"/{region}/" in urljoin(LINZ_CATALOG, link.get("href", ""))
                 and "/rgb/2193/" in link.get("href", "")]
        if len(links) > 200:
            raise ImageryProviderError("LINZ region exceeds the local survey-search budget")
        documents = await asyncio.gather(*(self._json(client, urljoin(LINZ_CATALOG, link["href"]), cached=True) for link in links))
        result = []
        for link, collection in zip(links, documents, strict=True):
            if collection.get("linz:lifecycle") not in (None, "completed"):
                continue
            if any(intersects(bounds, {"bbox": bbox}) for bbox in collection.get("extent", {}).get("spatial", {}).get("bbox", [])):
                result.append((urljoin(LINZ_CATALOG, link["href"]), collection))
        return result

    async def _linz_tiles(self, client, url, collection, bounds):
        links = [link for link in collection.get("links", []) if link.get("rel") == "item"]
        if len(links) > MAX_LINZ_ITEMS:
            raise ImageryProviderError("This LINZ survey exceeds the 20,000-tile metadata budget; choose a smaller survey")
        selected = []
        # A static STAC catalog has no bbox query. Scan/cache metadata in bounded batches.
        for offset in range(0, len(links), 64):
            checkpoint(20 + 20 * offset // len(links), f"Indexing LINZ tiles ({offset:,} of {len(links):,})")
            batch = links[offset:offset + 64]
            documents = await asyncio.gather(*(self._json(client, urljoin(url, link["href"]), cached=True) for link in batch))
            for link, feature in zip(batch, documents, strict=True):
                if intersects(bounds, feature):
                    feature = {**feature, "_url": urljoin(url, link["href"])}
                    selected.append(feature)
                    if len(selected) > NOAA_MAX_TILES:
                        raise ImageryProviderError("Too many imagery tiles; draw a smaller rectangle")
        return selected

    @staticmethod
    def _dates(feature):
        props = feature.get("properties", {})
        return (props.get("start_datetime") or props.get("datetime"), props.get("end_datetime") or props.get("datetime"))

    def _asset(self, feature):
        assets = feature.get("assets", {})
        if self.source in {"linz", "sentinel2"}:
            asset = assets.get("visual")
        else:
            candidates = [a for a in assets.values() if "tif" in a.get("type", "") and a.get("gsd") is not None and a.get("proj:epsg") == 2056]
            asset = min(candidates, key=lambda a: a["gsd"]) if candidates else None
        if not asset or not asset.get("href"):
            raise ImageryProviderError("The selected tile has no supported natural-color GeoTIFF")
        return {**asset, "href": public_url(urljoin(feature.get("_url", ""), asset["href"]), self.source, asset=True)}

    async def _search(self, client, bounds, start, end, cloud):
        url = SWISS_COLLECTION + "/items" if self.source == "swissimage" else SENTINEL_SEARCH
        params = {"bbox": bounds.as_arcgis_bbox(), "limit": 100}
        if self.source == "sentinel2":
            if not start or not end or start > end or (end - start).days > 366:
                raise ImageryProviderError("Choose an ordered Sentinel-2 date range of at most 366 days")
            if not 0 <= cloud <= 100:
                raise ImageryProviderError("Cloud cover must be between 0 and 100 percent")
            params.update(collections="sentinel-2-l2a", datetime=f"{start}T00:00:00Z/{end}T23:59:59Z",
                          query=json.dumps({"eo:cloud_cover": {"lte": cloud}}))
        features = await self._features(client, url, params)
        return [f for f in features if intersects(bounds, f) and (self.source != "sentinel2" or
                (isinstance(f.get("properties", {}).get("eo:cloud_cover"), (int, float)) and f["properties"]["eo:cloud_cover"] <= cloud))]

    async def availability(self, bounds: BoundingBox, *, region=None, start=None, end=None, cloud=20):
        self._validate_bounds(bounds)
        async with httpx.AsyncClient(timeout=60, transport=self.transport) as client:
            datasets = []
            if self.source == "linz":
                for url, collection in await self._linz_collections(client, bounds, region):
                    interval = collection.get("extent", {}).get("temporal", {}).get("interval", [[None, None]])[0]
                    datasets.append({"id": collection["id"], "title": collection.get("title", collection["id"]),
                                     "acquisition_start": interval[0], "acquisition_end": interval[1],
                                     "resolution_m": collection.get("gsd"), "coverage_percent": None,
                                     **discovery_review(self.source, collection, url)})
            else:
                features = await self._search(client, bounds, start, end, cloud)
                url = SWISS_COLLECTION if self.source == "swissimage" else SENTINEL_COLLECTION
                collection = await self._json(client, url)
                groups = self._groups(features)
                for key, items in groups.items():
                    assets = [self._asset(f) for f in items]
                    tiles = [(f, self._selected_assets(f, asset)) for f, asset in zip(items, assets, strict=True)]
                    gsds = [a["gsd"] for a in assets if a.get("gsd") is not None]
                    datasets.append({"id": key, "title": key, **discovery_review(self.source, collection, url, tiles), "acquisition_start": min(self._dates(f)[0] for f in items),
                                     "acquisition_end": max(self._dates(f)[1] for f in items),
                                     "resolution_m": min(gsds) if gsds else None, "coverage_percent": coverage(bounds, items),
                                     "tile_count": len(items), "cloud_cover": max(f["properties"]["eo:cloud_cover"] for f in items) if self.source == "sentinel2" else None})
        datasets.sort(key=lambda d: (d.get("acquisition_end") or "", d["title"]), reverse=True)
        return {"source": self.source, "provider": NAMES[self.source], "datasets": datasets,
                "max_output_pixels": NOAA_MAX_OUTPUT_PIXELS, "max_tiles": NOAA_MAX_TILES,
                "note": ("Survey extents may include gaps. The first extraction indexes tile metadata and can take several minutes; later requests reuse the cache." if self.source == "linz" else
                         "Coverage describes tile footprints. Scene cloud percentages do not guarantee clear pixels in this rectangle. Cloud masking is optional; invalid pixels remain masked." if self.source == "sentinel2" else
                         "Years are provider acquisition-year labels, not exact flight dates. Coverage describes footprints; raster gaps remain masked.")}

    def _selected_assets(self, feature, asset):
        if self.source != "sentinel2":
            return [asset]
        mask = feature.get("assets", {}).get("SCL")
        if not mask:
            raise ImageryProviderError("The Sentinel-2 acquisition has no scene-classification mask")
        return [asset, mask]

    def _groups(self, features):
        groups = {}
        for feature in features:
            timestamp = self._dates(feature)[0]
            if timestamp:
                groups.setdefault(timestamp[:4] if self.source == "swissimage" else timestamp[:10], []).append(feature)
        return groups

    @staticmethod
    def _validate_bounds(bounds):
        if bounds.area_km2() > IMAGERY_MAX_AREA_KM2:
            raise ImageryProviderError(f"Choose an imagery rectangle no larger than {IMAGERY_MAX_AREA_KM2:,} km²")

    async def extract(self, request: NAIPExtractionRequest, original_directory: Path, manifest_path: Path, output_path: Path, preview_path: Path):
        bounds = request.bounds
        self._validate_bounds(bounds)
        async with httpx.AsyncClient(timeout=60, transport=self.transport) as client:
            if self.source == "linz":
                choices = await self._linz_collections(client, bounds, request.linz_region)
                choice = next(((url, c) for url, c in choices if c["id"] == request.imagery_selection_id), None)
                if choice is None:
                    raise ImageryProviderError("This LINZ survey is not available for the current rectangle and region")
                collection_url, _ = choice
                collection = await self._json(client, collection_url)
                if collection.get("id") != request.imagery_selection_id or collection.get("linz:lifecycle") not in (None, "completed"):
                    raise ImageryProviderError("The LINZ survey has changed. Check coverage again.")
                review_selection(self.source, collection, collection_url)
                indexed = await self._linz_tiles(client, collection_url, collection, bounds)
                # The cached index locates tiles. Re-read selected records for current terms.
                refreshed = await asyncio.gather(*(self._json(client, f["_url"]) for f in indexed))
                features = []
                for old, fresh in zip(indexed, refreshed, strict=True):
                    if fresh.get("id") != old["id"] or not intersects(bounds, fresh):
                        raise ImageryProviderError("The LINZ tile index changed. Check coverage again.")
                    features.append({**fresh, "_url": old["_url"]})
            else:
                collection_url = SWISS_COLLECTION if self.source == "swissimage" else SENTINEL_COLLECTION
                collection = await self._json(client, collection_url)
                features = self._groups(await self._search(client, bounds, request.date_start, request.date_end, request.max_cloud_cover)).get(request.imagery_selection_id, [])
            if not features:
                raise ImageryProviderError("The selected acquisition has no tiles for the current rectangle and filters")
            # Stable newest-first priority for overlapping processing versions.
            features.sort(key=lambda f: (self._dates(f)[0] or "", f["id"]), reverse=True)
            if len(features) > NOAA_MAX_TILES:
                raise ImageryProviderError("Too many imagery tiles; draw a smaller rectangle")
            tiles = [(f, self._selected_assets(f, self._asset(f))) for f in features]
            reuse = review_selection(self.source, collection, collection_url, tiles)
            records = []
            for feature, assets in tiles:
                asset = assets[0]
                props = feature.get("properties", {})
                url = feature.get("_url") or next((l["href"] for l in feature.get("links", []) if l.get("rel") == "self"), None)
                record = {"id": feature["id"], "source_href": asset["href"], "stac_item_url": url,
                          "properties": props, "asset": asset, "links": feature.get("links", []),
                          "item_license": feature.get("license"), "license": collection["license"]}
                if self.source == "sentinel2":
                    scl = assets[1]
                    record["quality_asset"] = {**scl, "href": public_url(scl["href"], self.source, asset=True)}
                records.append(record)
            access_urls = []
            for record in records:
                checkpoint()
                urls = [record["source_href"]] + ([record["quality_asset"]["href"]] if "quality_asset" in record else [])
                if self.source == "sentinel2":
                    signed = []
                    for href in urls:
                        response = await client.get(NAIP_SIGN_URL, params={"href": href})
                        response.raise_for_status()
                        signed_href = public_url(response.json()["href"], self.source, asset=True)
                        if signed_href.partition("?")[0] != href:
                            raise ImageryProviderError("Signed Sentinel asset differs from the reviewed tile")
                        signed.append(signed_href)
                    urls = signed
                access_urls.append(urls)
        checkpoint(45, "Reading imagery windows and quality masks")
        spatial = await asyncio.to_thread(write_imagery, bounds, records, access_urls, original_directory / "sources",
                                          output_path, NAMES[self.source], cloud_mask=request.cloud_mask, tags=mosaic_tags(reuse))
        preview = await asyncio.to_thread(write_preview, output_path, preview_path)
        c_record = collection_record(collection, collection_url)
        dates_start = sorted(filter(None, (self._dates(f)[0] for f in features)))
        dates_end = sorted(filter(None, (self._dates(f)[1] for f in features)))
        evidence = {"source": self.source, "provider": NAMES[self.source], "product": collection.get("title", NAMES[self.source]),
                    "imagery_selection_id": request.imagery_selection_id, "collection": c_record,
                    **reuse,
                    "bounds_wgs84": bounds.model_dump(), "items": records,
                    "source_urls": [collection_url, *reuse["terms_urls"], *[r["source_href"] for r in records], *[r["quality_asset"]["href"] for r in records if "quality_asset" in r]],
                    "filters": {"linz_region": request.linz_region, "date_start": str(request.date_start) if request.date_start else None,
                                "date_end": str(request.date_end) if request.date_end else None, "max_cloud_cover": request.max_cloud_cover if self.source == "sentinel2" else None,
                                "cloud_mask": request.cloud_mask if self.source == "sentinel2" else None},
                    "processing": "Clipped and mosaicked RGB source windows with a validity mask. No vertical datum conversion.",
                    "date_precision": "year" if self.source == "swissimage" else "provider declared interval",
                    "quality_mask": {"cloud_mask_enabled": request.cloud_mask,
                                     "excluded_scl_classes": [0, 1, 3, 8, 9, 10] if request.cloud_mask else [0, 1],
                                     "resampling": "nearest"} if self.source == "sentinel2" else None}
        manifest_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        return {**{key: evidence[key] for key in ("source", "provider", "product", "attribution", "license_note", "source_license_summary", "date_precision")},
                "years": sorted({int(d[:4]) for d in dates_start + dates_end}, reverse=True),
                "acquisition_start": dates_start[0] if dates_start else None, "acquisition_end": dates_end[-1] if dates_end else None,
                "tile_count": len(records), "coverage_percent": spatial.pop("coverage_percent"), "spatial": spatial, "preview": preview,
                "cloud_mask": request.cloud_mask if self.source == "sentinel2" else None}
