import asyncio
import json
from zipfile import ZipFile

import httpx
import numpy as np
import pytest
import rasterio
from pydantic import ValidationError
from rasterio.transform import from_origin
from shapely.geometry import Polygon, mapping

from app import database, main
from app.job_control import checkpoint
from app.models import BoundingBox, ExtractionRequest, JobResponse, JobState, NAIPBands, Project, RasterExport
from app.providers.noaa import NOAAProvider, NOAAProviderError
from app.providers.naip import NAIPProvider, NAIPProviderError
from app.raster import build_preview
from app.raster_tools import display_layer, export_grid
from test_naip_provider import make_item
from test_noaa_provider import BOUNDS, STORAGE, catalog_transport, feature, map_remote


@pytest.mark.parametrize("code", [404, 429])
def test_broken_noaa_item_falls_back_only_on_missing(monkeypatch, code):
    original = catalog_transport()
    def handle(request):
        url = str(request.url)
        if url == STORAGE:
            return httpx.Response(200, json={
                "license": "NLPL", "providers": [{"name": "NOAA"}],
                "links": [{"rel": "item", "href": "./tile.json"}],
            })
        if url.endswith(".zip"):
            return httpx.Response(200, content=b"test")
        if url.endswith("tile.json"):
            return httpx.Response(code)
        return original.handle_request(request)
    provider = NOAAProvider(httpx.MockTransport(handle))
    monkeypatch.setattr(provider, "_tile_names", lambda *_: {"tile"})
    if code == 429:
        with pytest.raises(NOAAProviderError, match="429"):
            asyncio.run(provider._selection(BOUNDS, "dem", 10335))
    else:
        assert asyncio.run(provider._selection(BOUNDS, "dem", 10335))[2] == [feature()]


def test_noaa_decodes_ycbcr_windows(tmp_path, monkeypatch):
    src = tmp_path / "aerial.tif"
    with rasterio.open(src, "w", driver="GTiff", width=40, height=40, count=3, dtype="uint8",
                       transform=from_origin(-158, 21.0004, .00001, .00001), crs="EPSG:4326",
                       compress="jpeg", photometric="ycbcr") as target:
        target.write(np.full((3, 40, 40), 120, dtype="uint8"))
    map_remote(monkeypatch, src)
    NOAAProvider()._write_raster(BOUNDS, "imagery", [feature()], NAIPBands.rgb,
                                 tmp_path / "original", tmp_path / "mosaic.tif")
    with rasterio.open(tmp_path / "original/source_000.tif") as data:
        assert data.compression.name == "deflate"
        assert data.read(1).mean() == pytest.approx(120, abs=1)


def test_naip_discovery_does_not_authorize_unlinked_license():
    p = NAIPProvider()
    p.collection_metadata = {"license": "proprietary"}
    items = [make_item("tile", 2023, (0, 0, 1, 1), "2023-08-08")]
    result = p.summarize(BoundingBox(west=0, south=0, east=1, north=1), items)
    assert result["latest_complete_year"] == 2023 and result["export_blocked"]
    with pytest.raises(NAIPProviderError):
        p.validate_selected_item_licenses(items)


def make_raster(path, bands=1, crs="EPSG:4326"):
    dtype = "float32" if bands == 1 else "uint8"
    values = np.zeros((bands, 16, 16), dtype=dtype)
    values[:, :, :4] = 10
    with rasterio.open(path, "w", driver="GTiff", width=16, height=16, count=bands, dtype=dtype, ALPHA="NO",
                       transform=from_origin(-82.6, 28, .001, .001), crs=crs,
                       nodata=float("nan") if bands == 1 else None) as dst:
        dst.write(values)
        mask = np.full((16, 16), 255, dtype="uint8")
        mask[:3, :] = 0
        dst.write_mask(mask)
        dst.update_tags(vertical_datum="Test datum")


@pytest.mark.parametrize("bands", [1, 3, 4])
@pytest.mark.parametrize("epsg", [None, 32617])
def test_export_preserves_zero_mask_and_grid(tmp_path, bands, epsg):
    source, result = tmp_path / "a.tif", tmp_path / "b.tif"
    make_raster(source, bands)
    before = source.read_bytes()
    metadata = export_grid(source, result, epsg, None)
    assert source.read_bytes() == before
    with rasterio.open(result) as dst:
        assert dst.count == bands and dst.crs.to_epsg() == (epsg or 4326)
        assert dst.dataset_mask()[0, 8] == 0
        assert dst.dataset_mask()[9, 9] == 255 and dst.read(1)[9, 9] == 0
        assert dst.tags()["vertical_datum"] == "Test datum"
        assert metadata["valid_pixels"] < dst.width * dst.height


def test_clip_preview_and_overlay(tmp_path):
    source, image = tmp_path / "a.tif", tmp_path / "image.tif"
    make_raster(source)
    make_raster(image, 3)
    result = build_preview(source, tmp_path / "preview.tif", 8)
    assert result["spatial"]["horizontal_units"] == "degree"
    w, h = result["spatial"]["dimensions_m"]
    assert 1500 < w < 1600 and 1700 < h < 1800
    polygon = mapping(Polygon([(-82.599, 27.997), (-82.59, 27.997), (-82.59, 27.986)]))
    info = export_grid(source, tmp_path / "clip.tif", None, polygon)
    assert 0 < info["valid_pixels"] < info["width"] * info["height"] < 256
    assert display_layer(source, image, [{"geometry": polygon}]).startswith(b"\x89PNG")
    with pytest.raises(ValueError, match="overlap"):
        export_grid(source, tmp_path / "outside.tif", None, mapping(Polygon([(0, 0), (1, 0), (0, 1)])))
    with pytest.raises(ValueError, match="visible"):
        display_layer(source, None, [])


def test_project_and_request_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.initialize_database()
    data = dict(label="Sample", workflow="elevation", bounds=BOUNDS, elevation_source="noaa",
                imagery_source="naip", feature_type="building", feature_subtype="", output_format="geopackage",
                preview_size=96)
    row = main.save_project(Project(**data))
    assert main.projects() == [row]
    main.remove_project(row["id"])
    assert not main.projects()
    with pytest.raises(ValidationError):
        Project(**{**data, "bounds": {"west": 1, "south": 1, "east": 0, "north": 2}})
    with pytest.raises(ValidationError):
        RasterExport(epsg=-1)


def test_cancel_before_io_and_prevent_late_cancel(monkeypatch, tmp_path):
    job = JobResponse(id="cancel", state=JobState.queued, progress=2, message="Queued")
    monkeypatch.setattr(main, "jobs", {job.id: job})
    monkeypatch.setattr(main, "ORIGINAL_DIR", tmp_path / "inputs")
    monkeypatch.setattr(main, "PROCESSED_DIR", tmp_path / "outputs")
    monkeypatch.setattr(main, "raster_job_lock", asyncio.Lock())
    assert main.cancel_job(job.id).cancel_requested
    asyncio.run(main.run_extraction(job.id, ExtractionRequest(bounds=BOUNDS)))
    assert main.jobs[job.id].state == JobState.cancelled and not list(tmp_path.iterdir())

    @main.controlled_job
    async def commit(job_id, request):
        await asyncio.to_thread(checkpoint, 95, "Saving", committing=True)
        assert not main.cancel_job(job_id).cancel_requested
    main.jobs[job.id] = job
    asyncio.run(commit(job.id, None))


def test_derived_zip_includes_original_evidence_and_notice(tmp_path, monkeypatch):
    src = tmp_path / "a.tif"
    make_raster(src)
    item = {"id": "abcdef123456", "label": "Example", "provider": "Test", "product": "Elevation",
            "preview": {"spatial": {"vertical_units": "m", "vertical_datum": "Test datum"}},
            "bounds": BOUNDS.model_dump(), "provenance": {"license": "test terms"}}
    monkeypatch.setattr(main, "PROCESSED_DIR", tmp_path)
    monkeypatch.setattr(main, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(main, "raster_source", lambda *_: (item, src, None))
    response = main.raster_export("terrain", item["id"], RasterExport(epsg=32617))
    with ZipFile(response.path) as archive:
        assert archive.testzip() is None
        assert any(n.endswith("DATA_LICENSE_NOTICE.md") for n in archive.namelist())
        data = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith(".json"))))
        assert data["spatial"]["crs"] == "EPSG:32617"
        assert data["spatial"]["vertical_datum"] == "Test datum"
        assert data["source"]["license"] == "test terms"
    asyncio.run(response.background())
    assert not response.path.exists()
