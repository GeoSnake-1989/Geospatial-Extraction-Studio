from __future__ import annotations

import asyncio
import json
from zipfile import ZipFile
from pathlib import Path

import httpx
import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_bounds
from shapely.geometry import box

from app.models import BoundingBox, ExtractionRequest, NAIPBands, NAIPExtractionRequest
from app.providers import noaa
from app.providers.noaa import NOAAProvider, NOAAProviderError
from app.raster import build_preview


BOUNDS = BoundingBox(west=-158, south=21, east=-157.9996, north=21.0004)
STORAGE = "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/dem/Test_10335/stac/collection.json"


def feature(href="https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/dem/Test_10335/tile.tif", **kwargs):
    return {"type": "Feature", "id": "tile-1", "bbox": [-158, 21, -157.9996, 21.0004],
            "properties": {"datetime": "2023-01-08T00:00:00Z"},
            "assets": {"data": {"href": href, "raster:bands": [{"unit": "metre"}], **kwargs}}}


def catalog_transport(*, overflow=False, missing=False):
    def handler(request):
        url = str(request.url).split("?")[0]
        if url == noaa.FOOTPRINT_URL:
            assert request.url.params["geometry"] == BOUNDS.as_arcgis_bbox()
            return httpx.Response(200, json={"features": [{"attributes": {"id": 10335, "title": "2023 Test DEM", "metadata": "https://www.fisheries.noaa.gov/inport/item/75971"}}], "exceededTransferLimit": overflow})
        if url == noaa.CATALOG_URLS["dem"]:
            return httpx.Response(200, json={"links": [] if missing else [{"rel": "child", "href": STORAGE}]})
        if url == STORAGE:
            return httpx.Response(200, json={"id": "test", "license": "NLPL", "providers": [{"name": "NOAA", "roles": ["host"]}]})
        if url.endswith("noaa_item_collection_m10335.json"):
            return httpx.Response(200, json={"features": [feature(), {**feature(), "id": "outside", "bbox": [0, 0, 1, 1]}]})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_noaa_spatial_discovery_matches_download_catalog_and_filters_tiles():
    provider = NOAAProvider(transport=catalog_transport())
    availability = asyncio.run(provider.availability(BOUNDS, "dem"))
    assert availability["datasets"][0]["id"] == 10335
    dataset, collection, selected = asyncio.run(provider._selection(BOUNDS, "dem", 10335))
    assert dataset["collection_url"] == STORAGE
    assert collection["license"] == "NLPL"
    assert [item["id"] for item in selected] == ["tile-1"]


def test_noaa_rejects_truncated_footprints_stale_surveys_and_oversized_areas():
    with pytest.raises(NOAAProviderError, match="Too many"):
        asyncio.run(NOAAProvider(catalog_transport(overflow=True)).availability(BOUNDS, "dem"))
    with pytest.raises(NOAAProviderError, match="not available"):
        asyncio.run(NOAAProvider(catalog_transport(missing=True))._selection(BOUNDS, "dem", 10335))
    with pytest.raises(NOAAProviderError, match="smaller"):
        asyncio.run(NOAAProvider().availability(BoundingBox(west=-160, south=19, east=-155, north=22), "imagery"))


@pytest.mark.parametrize("url", ["http://coast.noaa.gov/tile.tif", "https://example.com/tile.tif", "https://127.0.0.1/tile.tif", "https://coast.noaa.gov:8000/tile.tif"])
def test_noaa_rejects_unrecognized_asset_hosts(url):
    with pytest.raises(NOAAProviderError, match="unsupported"):
        NOAAProvider._asset(feature(url))


def write_raster(path: Path, values, *, nodata=-9999, units="metre", datum=None, colors=None):
    if values.ndim == 2:
        values = values[None]
    with rasterio.open(path, "w", driver="GTiff", count=len(values), width=values.shape[2], height=values.shape[1],
                       dtype=values.dtype, crs="EPSG:4326", nodata=nodata, ALPHA="NO",
                       transform=from_bounds(-158, 21, -157.9996, 21.0004, values.shape[2], values.shape[1])) as source:
        source.write(values)
        if units:
            source.update_tags(vertical_units=units)
        if datum:
            source.update_tags(vertical_datum=datum)
        if colors:
            source.colorinterp = colors


def map_remote(monkeypatch, local):
    real_open = rasterio.open
    def open_source(path, *args, **kwargs):
        return real_open(local if str(path).startswith("https://") else path, *args, **kwargs)
    monkeypatch.setattr(noaa.rasterio, "open", open_source)


def test_noaa_dem_retains_nodata_and_metadata_and_builds_bounded_preview(tmp_path, monkeypatch):
    values = np.arange(40000, dtype="float32").reshape(200, 200)
    values[:, :80] = -9999
    local = tmp_path / "remote.tif"
    write_raster(local, values, datum="Test vertical datum")
    map_remote(monkeypatch, local)
    output = tmp_path / "processed" / "dem.tif"
    original = tmp_path / "original"
    spatial, records = NOAAProvider()._write_raster(BOUNDS, "dem", [feature()], NAIPBands.rgb, original, output)
    assert records[0]["source_href"].startswith("https://")
    assert records[0]["vertical_datum"] == "Test vertical datum"
    assert (original / "source_000.tif").exists()
    assert 50 < spatial["coverage_percent"] < 70
    preview = build_preview(output, tmp_path / "preview.tif", max_size=64)
    assert max(preview["grid"]["rows"], preview["grid"]["columns"]) <= 64
    assert preview["grid"]["nodata_cells"] > 0
    assert preview["spatial"]["vertical_units"] == "meters"
    assert preview["spatial"]["vertical_datum"] == "Test vertical datum"
    assert preview["spatial"]["nodata"] == "NaN"
    json.dumps(preview, allow_nan=False)


def test_noaa_source_windows_crop_before_reads_and_respect_pixel_limit(tmp_path, monkeypatch):
    local = tmp_path / "remote.tif"
    write_raster(local, np.full((200, 200), 10, dtype="float32"))
    map_remote(monkeypatch, local)
    crop = BoundingBox(west=-157.9999, south=21.0001, east=-157.9998, north=21.0002)
    original = tmp_path / "original"
    NOAAProvider()._write_raster(crop, "dem", [feature()], NAIPBands.rgb, original, tmp_path / "dem.tif")
    with rasterio.open(original / "source_000.tif") as source:
        assert 49 <= source.width <= 52
        assert 49 <= source.height <= 52
    monkeypatch.setattr(noaa, "MAX_OUTPUT_PIXELS", 10)
    with pytest.raises(NOAAProviderError, match="pixel limit"):
        NOAAProvider()._write_raster(BOUNDS, "dem", [feature()], NAIPBands.rgb, tmp_path / "too-large", tmp_path / "large.tif")
    assert not (tmp_path / "too-large" / "source_000.tif").exists()


def test_noaa_dem_unknown_datum_stays_unknown_and_declared_feet_are_converted(tmp_path, monkeypatch):
    local = tmp_path / "remote.tif"
    write_raster(local, np.full((20, 20), 100, dtype="float32"), units="feet")
    map_remote(monkeypatch, local)
    output = tmp_path / "dem.tif"
    spatial, _ = NOAAProvider()._write_raster(BOUNDS, "dem", [feature()], NAIPBands.rgb, tmp_path / "original", output)
    assert spatial["vertical_datum"] == "Not declared"
    with rasterio.open(output) as source:
        assert source.read(1, masked=True).mean() == pytest.approx(30.48)


def test_noaa_dem_all_nodata_and_unknown_units_fail_clearly(tmp_path, monkeypatch):
    local = tmp_path / "remote.tif"
    write_raster(local, np.full((20, 20), -9999, dtype="float32"))
    map_remote(monkeypatch, local)
    with pytest.raises(NOAAProviderError, match="only NoData"):
        NOAAProvider()._write_raster(BOUNDS, "dem", [feature()], NAIPBands.rgb, tmp_path / "original", tmp_path / "dem.tif")
    write_raster(local, np.full((20, 20), 1, dtype="float32"), units=None)
    with pytest.raises(NOAAProviderError, match="units"):
        NOAAProvider()._write_raster(BOUNDS, "dem", [feature(**{"raster:bands": [{}]})], NAIPBands.rgb, tmp_path / "original2", tmp_path / "dem2.tif")


def test_noaa_imagery_keeps_valid_black_pixels_and_transparent_gaps(tmp_path, monkeypatch):
    local = tmp_path / "rgb.tif"
    values = np.full((4, 40, 40), 100, dtype="uint8")
    values[:, :, :10] = 0
    write_raster(local, values, nodata=None, units=None,
                 colors=(ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.undefined))
    with rasterio.open(local, "r+") as source:
        mask = np.full((40, 40), 255, dtype="uint8")
        mask[:, -10:] = 0
        source.write_mask(mask)
    map_remote(monkeypatch, local)
    output = tmp_path / "imagery.tif"
    item = feature(**{"eo:bands": [{"description": name} for name in ["red", "green", "blue", "nir"]]})
    spatial, _ = NOAAProvider()._write_raster(BOUNDS, "imagery", [item], NAIPBands.rgbnir, tmp_path / "original", output)
    assert spatial["band_count"] == 4
    assert 70 < spatial["coverage_percent"] < 80
    with rasterio.open(output) as source:
        assert source.read(1)[10, 2] == 0
        assert source.dataset_mask()[10, 2] == 255
        assert source.dataset_mask()[10, -2] == 0
    preview = tmp_path / "preview.png"
    result = NOAAProvider._preview(output, preview)
    assert max(result.values()) <= 1024
    assert preview.read_bytes()[25] == 6  # PNG RGBA; masked gaps stay transparent.


def test_noaa_rgb_survey_does_not_invent_infrared_band(tmp_path):
    path = tmp_path / "rgb.tif"
    write_raster(path, np.ones((3, 20, 20), dtype="uint8"), nodata=None,
                 colors=(ColorInterp.red, ColorInterp.green, ColorInterp.blue))
    with rasterio.open(path) as source:
        with pytest.raises(NOAAProviderError, match="nir band"):
            NOAAProvider._band_indexes(source, {}, NAIPBands.rgbnir)


def test_noaa_requests_require_dataset_and_disallow_naip_date_modes():
    assert ExtractionRequest(bounds=BOUNDS, source="noaa", noaa_dataset_id=10335).source.value == "noaa"
    assert NAIPExtractionRequest(bounds=BOUNDS, source="noaa", noaa_dataset_id=9668).source.value == "noaa"
    for request_type in [ExtractionRequest, NAIPExtractionRequest]:
        with pytest.raises(ValueError, match="Choose a NOAA dataset"):
            request_type(bounds=BOUNDS, source="noaa")
        with pytest.raises(ValueError, match="Choose a NOAA dataset"):
            request_type(bounds=BOUNDS, noaa_dataset_id=9668)
    with pytest.raises(ValueError, match="date modes"):
        NAIPExtractionRequest(bounds=BOUNDS, source="noaa", noaa_dataset_id=9668, selection_mode="year", year=2023)


def test_compact_spatial_index_selects_only_intersecting_tiles(tmp_path):
    directory = tmp_path / "index"
    directory.mkdir()
    frame = gpd.GeoDataFrame(
        {"URL": ["https://coast.noaa.gov/tile-1.tif", "https://coast.noaa.gov/outside.tif"]},
        geometry=[box(-158, 21, -157.9996, 21.0004), box(0, 0, 1, 1)], crs="EPSG:4326",
    )
    frame.to_file(directory / "tiles.shp")
    archive_path = tmp_path / "index.zip"
    with ZipFile(archive_path, "w") as archive:
        for path in directory.iterdir():
            archive.write(path, path.name)
    assert NOAAProvider._tile_names(archive_path.read_bytes(), BOUNDS) == {"tile-1"}


def test_streaming_index_handles_records_across_chunks_and_rejects_truncation():
    item = feature()
    item["properties"]["description"] = "x" * 70000
    payload = json.dumps({"features": [item, {**feature(), "bbox": [0, 0, 1, 1]}]})
    async def select(text):
        provider = NOAAProvider(httpx.MockTransport(lambda _: httpx.Response(200, text=text)))
        async with provider._client() as client:
            return await provider._features(client, STORAGE, BOUNDS)
    assert len(asyncio.run(select(payload))) == 1
    with pytest.raises(NOAAProviderError, match="incomplete"):
        asyncio.run(select(payload[:-4]))
