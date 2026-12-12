from __future__ import annotations

import asyncio
from math import cos, radians
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_bounds
from rasterio.windows import Window

from app import main
from app import limits
from app.models import BoundingBox, ExtractionRequest, JobResponse, JobState, NAIPExtractionRequest, OSMExtractionRequest
from app.providers.noaa import NOAAProvider
from app.providers.usgs import ProviderError, USGS3DEPProvider, source_grid_dimensions
from app.raster import build_preview


def bounds_for_area(area):
    return BoundingBox(west=-158, south=21, east=-158 + area / (0.5 * 110.574 * 111.320 * cos(radians(21.25))), north=21.5)


@pytest.mark.parametrize("request_type,source,area_limit", [
    (ExtractionRequest, "usgs_seamless", limits.USGS_MAX_AREA_KM2),
    (ExtractionRequest, "noaa", limits.NOAA_DEM_MAX_AREA_KM2),
    (NAIPExtractionRequest, "naip", limits.IMAGERY_MAX_AREA_KM2),
    (NAIPExtractionRequest, "noaa", limits.IMAGERY_MAX_AREA_KM2),
])
def test_new_area_budgets_accept_larger_selections_and_reject_excess(request_type, source, area_limit):
    kwargs = {"source": source, **({"noaa_dataset_id": 1} if source == "noaa" else {})}
    request_type(bounds=bounds_for_area(area_limit - 1), **kwargs)
    with pytest.raises(ValueError, match=f"{area_limit:,}"):
        request_type(bounds=bounds_for_area(area_limit + 1), **kwargs)
    with pytest.raises(ValueError, match="ordered"):
        request_type(bounds={"west": -157, "east": -158, "south": 21, "north": 22}, **kwargs)


def test_shared_limits_match_provider_budgets_and_keep_public_osm_guard():
    from app.providers import noaa, usgs
    from app.config import NAIP_MAX_OUTPUT_PIXELS
    response = main.get_extraction_limits()
    assert response["elevation"]["usgs_seamless"]["max_dimension"] == usgs.MAX_EXPORT_DIMENSION == 8000
    assert response["elevation"]["usgs_seamless"]["max_output_pixels"] == usgs.MAX_EXPORT_PIXELS == 64_000_000
    assert response["imagery"]["noaa"]["max_output_pixels"] == noaa.MAX_OUTPUT_PIXELS == 100_000_000
    assert response["imagery"]["noaa"]["max_tiles"] == noaa.MAX_TILES == 256
    assert response["imagery"]["naip"]["max_output_pixels"] == NAIP_MAX_OUTPUT_PIXELS
    assert response["osm"]["max_rectangle_area_km2"] == 2500
    assert response["osm"]["max_boundary_area_km2"] == 10000
    with pytest.raises(ValueError, match="2,500"):
        OSMExtractionRequest(bounds=bounds_for_area(3000), feature_type="building")


def test_limits_endpoint_is_available_before_static_frontend_routes():
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://studio.test") as client:
            response = await client.get("/api/limits")
            assert response.status_code == 200
            assert response.json() == limits.extraction_limits()
    asyncio.run(run())


def test_usgs_larger_grid_retains_resolution_without_exceeding_service_dimensions():
    bounds = BoundingBox(west=-108.9, south=38.8, east=-108.2, north=39.45)
    width, height = source_grid_dimensions(bounds)
    assert 25_000_000 < width * height <= 64_000_000
    assert max(width, height) <= 8000


@pytest.mark.parametrize("width,height", [(8001, 100), (100, 8001), (1, 100)])
def test_direct_usgs_requests_cannot_exceed_upstream_grid_limit(tmp_path, width, height):
    calls = []
    provider = USGS3DEPProvider(httpx.MockTransport(lambda request: calls.append(request)))
    with pytest.raises(ProviderError, match="export limit"):
        asyncio.run(provider.extract(bounds_for_area(100), tmp_path / "dem.tif", width, height))
    assert calls == []


@pytest.mark.parametrize("status", [429, 503])
def test_usgs_respects_retry_after_without_immediate_retries_or_fallback(tmp_path, status):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Retry-After": "120"})
    provider = USGS3DEPProvider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="Retry-After: 120"):
        asyncio.run(provider.extract(bounds_for_area(1), tmp_path / "dem.tif", 64, 64))
    assert len(calls) == 1


def test_noaa_spatial_index_rate_limit_does_not_fall_back_to_other_download(tmp_path):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})
    provider = NOAAProvider(httpx.MockTransport(handler))
    async def run():
        async with provider._client() as client:
            await provider._indexed_features(client, {"collection_url": "https://coast.noaa.gov/Test_1/stac/collection.json"}, {}, bounds_for_area(1))
    with pytest.raises(RuntimeError, match="asked this client to wait"):
        asyncio.run(run())
    assert len(calls) == 1


def test_disk_budget_is_checked_without_allocating_the_output(tmp_path, monkeypatch):
    monkeypatch.setattr(limits.shutil, "disk_usage", lambda _: SimpleNamespace(free=100))
    with pytest.raises(ValueError, match="free working space"):
        limits.ensure_disk_space(tmp_path / "dem.tif", 1_000_000_000)
    assert not (tmp_path / "dem.tif").exists()


def test_large_sparse_dem_still_uses_bounded_preview_and_preserves_nodata(tmp_path: Path, monkeypatch):
    source_path = tmp_path / "large-dem.tif"
    bounds = BoundingBox(west=-158, south=21, east=-157.5, north=21.5)
    with rasterio.open(source_path, "w", driver="GTiff", width=6000, height=5000, count=1,
                       dtype="float32", nodata=float("nan"), crs="EPSG:4326",
                       transform=from_bounds(*[bounds.west, bounds.south, bounds.east, bounds.north], 6000, 5000),
                       tiled=True, blockxsize=512, blockysize=512, SPARSE_OK=True, compress="deflate") as source:
        source.write(np.full((512, 512), 42, dtype="float32"), 1, window=Window(0, 0, 512, 512))
        source.update_tags(vertical_units="meters", vertical_datum="Not declared")
    with rasterio.open(source_path) as source:
        _, _, _, width, height = NOAAProvider._target_grid(bounds, source)
        assert 25_000_000 < width * height <= 100_000_000
    real_open = rasterio.open
    reads = []
    class ReadGuard:
        def __init__(self, source): self.source = source
        def __enter__(self): return self
        def __exit__(self, *args): self.source.close()
        def __getattr__(self, name): return getattr(self.source, name)
        def read(self, *args, **kwargs):
            assert max(kwargs["out_shape"]) <= 128
            reads.append(kwargs["out_shape"])
            return self.source.read(*args, **kwargs)
    def guarded_open(path, *args, **kwargs):
        source = real_open(path, *args, **kwargs)
        return ReadGuard(source) if Path(path) == source_path else source
    monkeypatch.setattr(rasterio, "open", guarded_open)
    result = build_preview(source_path, tmp_path / "preview.tif", 128)
    assert reads
    assert result["spatial"]["source_width"] * result["spatial"]["source_height"] == 30_000_000
    assert result["grid"]["nodata_cells"] > 0
    assert result["statistics"]["mean"] == pytest.approx(42)
    assert result["spatial"]["vertical_datum"] == "Not declared"


def test_raster_jobs_are_serialized_across_elevation_and_imagery(monkeypatch):
    events = []
    async def operation(job_id, request):
        events.append((job_id, "start"))
        await asyncio.sleep(0)
        events.append((job_id, "end"))
    monkeypatch.setattr(main, "_run_extraction", operation)
    monkeypatch.setattr(main, "_run_naip_extraction", operation)
    monkeypatch.setattr(main, "raster_job_lock", asyncio.Lock())
    for identifier in ("limit-elevation", "limit-imagery"):
        main.jobs[identifier] = JobResponse(id=identifier, state=JobState.queued, progress=2, message="queued")
    async def run():
        await asyncio.gather(main.run_extraction("limit-elevation", None), main.run_naip_extraction("limit-imagery", None))
    try:
        asyncio.run(run())
        assert events == [("limit-elevation", "start"), ("limit-elevation", "end"), ("limit-imagery", "start"), ("limit-imagery", "end")]
    finally:
        main.jobs.pop("limit-elevation")
        main.jobs.pop("limit-imagery")


def test_noaa_mosaic_retains_separated_tiles_and_nodata_gaps(tmp_path):
    from app.models import NAIPBands
    from rasterio.transform import from_origin
    resolution = 0.00001
    paths, records = [], []
    for index, offset in enumerate([0, 2560]):
        path = tmp_path / f"tile-{index}.tif"
        with rasterio.open(path, "w", driver="GTiff", width=512, height=512, count=1, dtype="float32",
                           crs="EPSG:4326", nodata=-9999,
                           transform=from_origin(-158 + offset * resolution, 21.00512, resolution, resolution)) as source:
            source.write(np.full((512, 512), 10 + index * 10, dtype="float32"), 1)
        paths.append(path)
        records.append({"band_indexes": [1], "vertical_units": "metre", "vertical_datum": "Not declared"})
    output = tmp_path / "mosaic.tif"
    bounds = BoundingBox(west=-158, south=21, east=-158 + 3072 * resolution, north=21.00512)
    spatial = NOAAProvider._merge(bounds, "dem", NAIPBands.rgb, paths, records, output)
    assert spatial["coverage_percent"] == pytest.approx(33.33, abs=0.2)
    with rasterio.open(output) as source:
        row = source.read(1, window=Window(0, 100, 3072, 1), masked=True)[0]
        assert row[100] == pytest.approx(10)
        assert np.ma.is_masked(row[1000])
        assert row[3000] == pytest.approx(20)


def test_naip_authorization_is_bounded_to_four_requests(monkeypatch):
    from app.providers import naip
    from app.providers.naip import NAIPItem, NAIPProvider
    active = 0
    peak = 0
    async def handler(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0)
            return httpx.Response(200, json={"href": request.url.params["href"] + "?signed=test"})
        finally:
            active -= 1
    client_type = httpx.AsyncClient
    monkeypatch.setattr(naip.httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs))
    items = [NAIPItem(str(index), 2023, "2023-01-01T00:00:00Z", 0.6, 26904,
                      f"https://example.test/{index}.tif", (-158, 21, -157.9, 21.1), None) for index in range(20)]
    signed = asyncio.run(NAIPProvider()._sign_items(items))
    assert len(signed) == 20
    assert peak == 4
