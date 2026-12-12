from __future__ import annotations

import asyncio
import json
import struct
import zlib
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import httpx
import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

from app import main
from app.models import BoundingBox, JobResponse, JobState, NAIPExtractionRequest
from app.providers import imagery_raster as raster
from app.providers import international as catalog
from app.providers.international import InternationalImageryProvider, ImageryProviderError


PROJECTED = (2682000, 1246000, 2682400, 1246400)
BBOX = transform_bounds('EPSG:2056', 'EPSG:4326', *PROJECTED, densify_pts=21)
BOUNDS = BoundingBox(west=BBOX[0], south=BBOX[1], east=BBOX[2], north=BBOX[3])
LINZ_COLLECTION = catalog.LINZ_CATALOG.replace('catalog.json', 'auckland/test/rgb/2193/collection.json')
URLS = {
    'linz': LINZ_COLLECTION.replace('collection.json', 'tile.tif'),
    'swissimage': 'https://data.geo.admin.ch/test/tile.tif',
    'sentinel2': 'https://sentinel2l2a01.blob.core.windows.net/test/tile.tif',
}


def feature(source, *, identifier='tile', timestamp='2024-06-12T10:15:00Z', cloud=5):
    asset = {'href': URLS[source], 'type': 'image/tiff; application=geotiff', 'gsd': 10, 'proj:epsg': 2056}
    assets = {'native' if source == 'swissimage' else 'visual': asset}
    if source == 'swissimage':
        assets['coarse'] = {**asset, 'href': URLS[source].replace('.tif', '_2m.tif'), 'gsd': 20}
    if source == 'sentinel2':
        assets['SCL'] = {'href': URLS[source].replace('tile.tif', 'scl.tif'), 'type': 'image/tiff', 'gsd': 20}
    return {'type': 'Feature', 'id': identifier, 'bbox': list(BBOX),
            'properties': {'datetime': timestamp, 'eo:cloud_cover': cloud}, 'assets': assets,
            'links': ([{'rel': 'license', 'href': 'https://sentinel.esa.int/documents/247904/690755/Sentinel_Data_Legal_Notice'}]
                      if source == 'sentinel2' else [])}


def transport(source, *, items=None, loop=False, outside=False):
    items = [feature(source)] if items is None else items
    collection = {'id': 'test-survey', 'title': 'Test survey', 'license': 'CC-BY-4.0',
                  'providers': [{'name': 'Test Council', 'roles': ['licensor']}], 'gsd': 10,
                  'extent': {'spatial': {'bbox': [list(BBOX) if not outside else [1, 1, 2, 2]]},
                             'temporal': {'interval': [['2024-06-12T10:15:00Z', '2024-06-12T10:15:00Z']]}},
                  'links': [{'rel': 'item', 'href': './tile.json'}]}
    if source != 'linz':
        collection['id'] = 'sentinel-2-l2a' if source == 'sentinel2' else 'ch.swisstopo.swissimage-dop10'
        collection['license'] = 'proprietary'
        collection['providers'] = [{'name': 'ESA', 'roles': ['producer', 'licensor']}] if source == 'sentinel2' else []
    def handler(request):
        url = str(request.url).split('?')[0]
        if url == catalog.LINZ_CATALOG:
            return httpx.Response(200, json={'links': [{'rel': 'child', 'href': LINZ_COLLECTION}]})
        if url in [LINZ_COLLECTION, catalog.SWISS_COLLECTION, catalog.SENTINEL_COLLECTION]:
            return httpx.Response(200, json=collection)
        if url == LINZ_COLLECTION.replace('collection.json', 'tile.json'):
            return httpx.Response(200, json=items[0])
        if url in [catalog.SWISS_COLLECTION + '/items', catalog.SENTINEL_SEARCH]:
            return httpx.Response(200, json={'features': items, 'links': [{'rel': 'next', 'href': url}] if loop else []})
        if url == catalog.NAIP_SIGN_URL:
            return httpx.Response(200, json={'href': str(request.url.params['href']) + '?sig=secret'})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def request(source, **kwargs):
    return NAIPExtractionRequest(bounds=BOUNDS, source=source,
        imagery_selection_id='test-survey' if source == 'linz' else '2024' if source == 'swissimage' else '2024-06-12',
        **({'linz_region': 'auckland'} if source == 'linz' else {}),
        **({'date_start': '2024-06-01', 'date_end': '2024-06-30'} if source == 'sentinel2' else {}), **kwargs)


@pytest.mark.parametrize('source', ['linz', 'swissimage', 'sentinel2'])
def test_public_catalog_discovery_and_date_grouping(source):
    provider = InternationalImageryProvider(source, transport=transport(source), cache_dir=None)
    result = asyncio.run(provider.availability(BOUNDS, region='auckland', start=date(2024, 6, 1), end=date(2024, 6, 30)))
    assert len(result['datasets']) == 1
    assert result['datasets'][0]['id'] == request(source).imagery_selection_id
    if source != 'linz':
        assert result['datasets'][0]['coverage_percent'] == 100
    assert result['max_output_pixels'] == 100_000_000


def test_linz_bbox_filter_and_invalid_region():
    provider = InternationalImageryProvider('linz', transport=transport('linz', outside=True), cache_dir=None)
    assert asyncio.run(provider.availability(BOUNDS, region='auckland'))['datasets'] == []
    with pytest.raises(ImageryProviderError, match='region'):
        asyncio.run(provider.availability(BOUNDS, region='../elsewhere'))


def test_cloud_filter_excludes_high_and_missing_scene_values():
    items = [feature('sentinel2', cloud=90), feature('sentinel2', identifier='unknown', cloud=None)]
    provider = InternationalImageryProvider('sentinel2', transport=transport('sentinel2', items=items), cache_dir=None)
    result = asyncio.run(provider.availability(BOUNDS, start=date(2024, 6, 1), end=date(2024, 6, 30)))
    assert result['datasets'] == []


def test_catalog_overflow_fails_instead_of_claiming_complete_coverage(monkeypatch):
    monkeypatch.setattr(catalog, 'MAX_PAGES', 2)
    provider = InternationalImageryProvider('swissimage', transport=transport('swissimage', loop=True), cache_dir=None)
    with pytest.raises(ImageryProviderError, match='metadata budget'):
        asyncio.run(provider.availability(BOUNDS))


@pytest.mark.parametrize('source', ['linz', 'swissimage', 'sentinel2'])
def test_requests_require_current_selection_and_reject_naip_date_modes(source):
    good = request(source).model_dump()
    for override in [{'imagery_selection_id': None}, {'bands': 'rgbnir'}, {'selection_mode': 'latest_per_tile'},
                     {'noaa_dataset_id': 1}, {'bounds': {'west': 9, 'east': 8, 'south': 46, 'north': 47}},
                     {'bounds': {'west': 5, 'east': 10, 'south': 45, 'north': 48}}]:
        with pytest.raises(ValueError):
            NAIPExtractionRequest(**{**good, **override})


@pytest.mark.parametrize('dates', [('2024-06-30', '2024-06-01'), ('2020-01-01', '2024-01-01'), (None, None)])
def test_sentinel_date_ranges_are_ordered_and_bounded(dates):
    with pytest.raises(ValueError, match='date range|366 days'):
        NAIPExtractionRequest(**{**request('sentinel2').model_dump(), 'date_start': dates[0], 'date_end': dates[1]})


@pytest.mark.parametrize('url', ['http://data.geo.admin.ch/tile.tif', 'https://127.0.0.1/tile.tif', 'https://data.geo.admin.ch:8000/tile.tif', 'https://data.geo.admin.ch.evil.example/tile.tif'])
def test_catalog_rejects_non_provider_asset_urls(url):
    item = feature('swissimage')
    item['assets'] = {'bad': {'href': url, 'type': 'image/tiff', 'gsd': 0.1, 'proj:epsg': 2056}}
    with pytest.raises(ImageryProviderError, match='unsupported URL'):
        InternationalImageryProvider('swissimage')._asset(item)


def make_raster(path, *, quality=False, size=40, crs='EPSG:2056'):
    values = np.full((1 if quality else 3, size, size), 4 if quality else 42, dtype='uint8')
    if quality:
        values[:, :, size // 2:] = 9
    else:
        values[:, :, :size // 4] = 0  # These black pixels are valid.
    with rasterio.open(path, 'w', driver='GTiff', width=size, height=size, count=len(values), dtype='uint8',
                       crs=crs, transform=from_origin(2682000, 1246400, 400 / size, 400 / size)) as source:
        source.write(values)
        if not quality:
            source.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue)
            mask = np.full((size, size), 255, dtype='uint8')
            mask[:size // 4] = 0
            source.write_mask(mask)


def map_rasters(monkeypatch, rgb, scl):
    original_open = rasterio.open
    def open_source(path, *args, **kwargs):
        if str(path).startswith('https://'):
            return original_open(scl if '/scl.tif' in str(path) else rgb, *args, **kwargs)
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(raster.rasterio, 'open', open_source)


@pytest.mark.parametrize('source', ['linz', 'swissimage', 'sentinel2'])
def test_extract_preserves_masks_windows_metadata_and_unsigned_source_urls(tmp_path, monkeypatch, source):
    rgb, scl = tmp_path / 'rgb.tif', tmp_path / 'scl.tif'
    make_raster(rgb); make_raster(scl, quality=True)
    map_rasters(monkeypatch, rgb, scl)
    output, manifest, preview = tmp_path / 'mosaic.tif', tmp_path / 'manifest.json', tmp_path / 'preview.png'
    provider = InternationalImageryProvider(source, transport=transport(source), cache_dir=None)
    result = asyncio.run(provider.extract(request(source), tmp_path / 'original', manifest, output, preview))
    assert 0 < result['coverage_percent'] < 100
    with rasterio.open(output) as dataset:
        assert dataset.nodata is None
        assert dataset.tags()['attribution'] == result['attribution']
        assert dataset.tags()['terms_urls'].startswith('https://')
        assert dataset.dataset_mask()[20, 4] == 255  # valid black
        assert dataset.read(1)[20, 4] == 0
        assert dataset.dataset_mask()[2, 4] == 0  # original NoData
        if source == 'sentinel2':
            assert dataset.dataset_mask()[20, 35] == 0  # cloud, nearest SCL
    evidence = json.loads(manifest.read_text())
    assert 'sig=secret' not in manifest.read_text()
    assert evidence['items'][0]['native_window']['integrity']['sha256']
    assert evidence['items'][0]['license'] == ('CC-BY-4.0' if source == 'linz' else 'proprietary')
    assert evidence['terms_urls'] and evidence['terms_reviewed']
    assert evidence['collection']['license_links'] == []
    assert {'linz': 'Test Council', 'swissimage': 'Federal Office of Topography swisstopo',
            'sentinel2': 'Contains modified Copernicus Sentinel data 2024'}[source] in evidence['attribution']
    assert result['spatial']['horizontal_units'] == 'metre'
    assert result['spatial']['vertical_datum'] == 'Not applicable'
    assert (tmp_path / 'original' / 'sources' / 'source_000.tif').is_file()
    if source == 'swissimage':
        assert result['date_precision'] == 'year'
    if source == 'sentinel2':
        assert evidence['items'][0]['quality_window']['integrity']['sha256']
    json.dumps(result, allow_nan=False)


def test_output_budget_and_unknown_crs_fail_before_pixel_reads(tmp_path, monkeypatch):
    rgb, scl = tmp_path / 'rgb.tif', tmp_path / 'scl.tif'
    make_raster(rgb); make_raster(scl, quality=True)
    map_rasters(monkeypatch, rgb, scl)
    monkeypatch.setattr(raster, 'MAX_OUTPUT_PIXELS', 10)
    with pytest.raises(ValueError, match='output limit'):
        raster.write_imagery(BOUNDS, [{}], [[URLS['swissimage']]], tmp_path / 'original', tmp_path / 'output.tif', 'Test')
    assert not list((tmp_path / 'original').glob('*.tif'))
    monkeypatch.setattr(raster, 'MAX_OUTPUT_PIXELS', 100_000_000)
    make_raster(rgb, crs=None)
    with pytest.raises(ValueError, match='CRS'):
        raster.write_imagery(BOUNDS, [{}], [[URLS['swissimage']]], tmp_path / 'original', tmp_path / 'output.tif', 'Test')


@pytest.mark.parametrize('enabled', [True, False])
def test_cloud_mask_toggle_keeps_invalid_pixels_masked_and_records_choice(tmp_path, monkeypatch, enabled):
    rgb, scl = tmp_path / 'rgb.tif', tmp_path / 'scl.tif'
    make_raster(rgb); make_raster(scl, quality=True)
    with rasterio.open(scl, 'r+') as dataset:
        classes = dataset.read(1)
        classes[20, 25:30] = [0, 1, 3, 8, 10]
        dataset.write(classes, 1)
    map_rasters(monkeypatch, rgb, scl)
    manifest, output, preview = tmp_path / 'manifest.json', tmp_path / 'imagery.tif', tmp_path / 'preview.png'
    provider = InternationalImageryProvider('sentinel2', transport=transport('sentinel2'), cache_dir=None)
    result = asyncio.run(provider.extract(request('sentinel2', cloud_mask=enabled), tmp_path / 'original', manifest, output, preview))
    with rasterio.open(output) as dataset:
        mask = dataset.dataset_mask()
        # Transform source pixel centers onto the aligned output grid.
        def output_pixel(column):
            return dataset.index(2682000 + (column + 0.5) * 10, 1246400 - 20.5 * 10)
        cloud_pixel, invalid_pixel = output_pixel(35), output_pixel(25)
        assert mask[cloud_pixel] == (0 if enabled else 255)  # class 9: cloud
        assert mask[invalid_pixel] == mask[output_pixel(26)] == 0  # invalid classes remain masked
        assert all(mask[output_pixel(column)] == (0 if enabled else 255) for column in [27, 28, 29])
        assert mask[2, 4] == 0  # original raster NoData remains masked
        assert mask[20, 4] == 255 and dataset.read(1)[20, 4] == 0  # valid black remains
        assert dataset.tags()['cloud_mask'] == ('enabled' if enabled else 'disabled')
    evidence = json.loads(manifest.read_text())
    assert evidence['quality_mask']['cloud_mask_enabled'] is enabled
    assert evidence['quality_mask']['excluded_scl_classes'] == ([0, 1, 3, 8, 9, 10] if enabled else [0, 1])
    assert evidence['filters']['cloud_mask'] is enabled
    assert result['cloud_mask'] is enabled
    assert evidence['items'][0]['quality_window']['integrity']['sha256']
    # The saved PNG uses the same validity mask as the downloadable raster.
    data, offset, idat = preview.read_bytes(), 8, b''
    width, height = struct.unpack('>II', data[16:24])
    while offset < len(data):
        length = struct.unpack('>I', data[offset:offset + 4])[0]
        if data[offset + 4:offset + 8] == b'IDAT':
            idat += data[offset + 8:offset + 8 + length]
        offset += length + 12
    rows = np.frombuffer(zlib.decompress(idat), dtype='uint8').reshape(height, 1 + width * 4)
    assert rows[cloud_pixel[0], 1 + cloud_pixel[1] * 4 + 3] == (0 if enabled else 255)
    assert rows[invalid_pixel[0], 1 + invalid_pixel[1] * 4 + 3] == 0


def test_sentinel_defaults_to_cloud_mask_enabled():
    assert request('sentinel2').cloud_mask is True


def test_jpeg_ycbcr_source_is_preserved_as_lossless_decoded_rgb(tmp_path):
    source_path, preserved = tmp_path / 'jpeg.tif', tmp_path / 'preserved.tif'
    data = np.full((3, 32, 32), 80, dtype='uint8')
    with rasterio.open(source_path, 'w', driver='GTiff', width=32, height=32, count=3, dtype='uint8',
                       crs='EPSG:2056', transform=from_origin(2682000, 1246400, 10, 10),
                       compress='JPEG', photometric='YCBCR') as source:
        source.write(data)
    with rasterio.open(source_path) as source:
        raster.preserve_window(source, raster.Window(0, 0, 32, 32), preserved)
        expected = source.read()
    with rasterio.open(preserved) as source:
        assert np.array_equal(source.read(), expected)
        assert source.profile['compress'] == 'deflate'


def test_stale_selection_cannot_start_raster_download(tmp_path):
    provider = InternationalImageryProvider('swissimage', transport=transport('swissimage'), cache_dir=None)
    stale = request('swissimage').model_copy(update={'imagery_selection_id': '2010'})
    with pytest.raises(ImageryProviderError, match='no tiles'):
        asyncio.run(provider.extract(stale, tmp_path / 'original', tmp_path / 'manifest.json', tmp_path / 'out.tif', tmp_path / 'preview.png'))
    assert not (tmp_path / 'original').exists()


def test_linz_relative_item_and_asset_links_are_resolved():
    item = feature('linz')
    item['_url'] = LINZ_COLLECTION.replace('collection.json', 'tile.json')
    item['assets']['visual']['href'] = './tile.tif'
    assert InternationalImageryProvider('linz')._asset(item)['href'] == URLS['linz']


def test_source_budget_checks_all_windows_before_copying(tmp_path, monkeypatch):
    rgb, scl = tmp_path / 'rgb.tif', tmp_path / 'scl.tif'
    make_raster(rgb); make_raster(scl, quality=True)
    map_rasters(monkeypatch, rgb, scl)
    monkeypatch.setattr(raster, 'MAX_SOURCE_PIXELS', 2000)
    with pytest.raises(ValueError, match='source-pixel limit'):
        raster.write_imagery(BOUNDS, [{}], [[URLS['sentinel2'], URLS['sentinel2'].replace('tile.tif', 'scl.tif')]], tmp_path / 'original', tmp_path / 'out.tif', 'Test')
    assert not list((tmp_path / 'original').glob('*.tif'))


def test_preview_decimates_to_1024_and_keeps_transparency(tmp_path):
    rgb, preview = tmp_path / 'large.tif', tmp_path / 'preview.png'
    make_raster(rgb, size=1500)
    result = raster.write_preview(rgb, preview)
    data = preview.read_bytes()
    assert struct.unpack('>II', data[16:24]) == (1024, 1024)
    assert result == {'width': 1024, 'height': 1024}
    assert data[25] == 6  # RGBA PNG
    offset, idat = 8, b''
    while offset < len(data):
        length = struct.unpack('>I', data[offset:offset + 4])[0]
        if data[offset + 4:offset + 8] == b'IDAT':
            idat += data[offset + 8:offset + 8 + length]
        offset += length + 12
    raw = np.frombuffer(zlib.decompress(idat), dtype='uint8').reshape(1024, 4097)
    assert raw[10, 4] == 0 and raw[600, 4] == 255


@pytest.mark.parametrize('source,cloud_mask', [('linz', True), ('swissimage', True), ('sentinel2', True), ('sentinel2', False)])
def test_jobs_package_reopen_delete_and_remove_native_windows(tmp_path, monkeypatch, source, cloud_mask):
    rgb, scl = tmp_path / 'rgb.tif', tmp_path / 'scl.tif'
    make_raster(rgb); make_raster(scl, quality=True)
    map_rasters(monkeypatch, rgb, scl)
    monkeypatch.setattr(main, 'InternationalImageryProvider', lambda selected: InternationalImageryProvider(selected, transport=transport(source), cache_dir=None))
    monkeypatch.setattr(main, 'NAIP_ORIGINAL_DIR', tmp_path / 'original')
    monkeypatch.setattr(main, 'NAIP_PROCESSED_DIR', tmp_path / 'processed')
    monkeypatch.setattr(main, 'CACHE_DIR', tmp_path / 'cache')
    monkeypatch.setattr(main, 'save_naip_imagery', lambda _: None)
    monkeypatch.setattr(main, 'delete_naip_imagery_record', lambda _: None)
    monkeypatch.setattr(main, 'naip_job_lock', asyncio.Lock())
    monkeypatch.setattr(main, 'raster_job_lock', asyncio.Lock())
    job_id = 'test-' + source
    main.jobs[job_id] = JobResponse(id=job_id, state=JobState.queued, progress=0, message='queued')
    asyncio.run(main.run_naip_extraction(job_id, request(source, cloud_mask=cloud_mask)))
    result = main.jobs[job_id]
    assert result.state == JobState.completed, result.error
    item = result.result
    monkeypatch.setattr(main, 'get_naip_imagery', lambda _: item)
    response = main.download_naip_imagery(item['id'], 'package')
    with ZipFile(response.path) as archive:
        record_name = next(n for n in archive.namelist() if n.endswith('SOURCE_PROVENANCE.json'))
        evidence = json.loads(archive.read(record_name))
        notice = archive.read(next(n for n in archive.namelist() if n.endswith('DATA_LICENSE_NOTICE.md'))).decode()
        assert ('CC-BY-4.0' if source == 'linz' else 'proprietary') in notice
        assert evidence['attribution'] in notice and all(url in notice for url in evidence['terms_urls'])
        assert 'Clipped and mosaicked' in notice and '- None' not in notice
        assert evidence['source'] == source
        assert evidence['items'][0]['native_window']['integrity']['sha256']
        if source == 'sentinel2':
            assert item['cloud_mask'] is cloud_mask
            assert evidence['quality_mask']['cloud_mask_enabled'] is cloud_mask
        assert evidence['data_type'] == ('Satellite imagery' if source == 'sentinel2' else 'Aerial imagery')
    asyncio.run(response.background())
    asyncio.run(main.delete_naip_imagery(item['id']))
    assert not (tmp_path / 'original' / item['id']).exists()
    assert not Path(item['files']['imagery']).exists()
    main.jobs.pop(job_id)


def test_availability_endpoint_rejects_reversed_and_oversized_bounds():
    for bounds in [{'west': 9, 'east': 8, 'south': 46, 'north': 47}, {'west': 5, 'east': 10, 'south': 45, 'north': 48}]:
        with pytest.raises(HTTPException) as caught:
            asyncio.run(main.international_imagery_availability(source='swissimage', **bounds, max_cloud_cover=20))
        assert caught.value.status_code == 400
