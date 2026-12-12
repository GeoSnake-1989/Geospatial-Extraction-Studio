from __future__ import annotations

import asyncio
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from rasterio.enums import ColorInterp

from app import main
from app.models import ExtractionRequest, JobResponse, JobState, NAIPExtractionRequest
from app.providers.noaa import NOAAProvider
from test_noaa_provider import BOUNDS, feature, map_remote, write_raster


@pytest.mark.parametrize("kind", ["dem", "imagery"])
def test_noaa_jobs_package_reopen_and_clean_up_native_windows(tmp_path: Path, monkeypatch, kind):
    original_root = tmp_path / "original"
    processed_root = tmp_path / "processed"
    remote = tmp_path / "remote.tif"
    if kind == "dem":
        write_raster(remote, np.full((40, 40), 42, dtype="float32"))
    else:
        write_raster(remote, np.full((3, 40, 40), 42, dtype="uint8"), nodata=None,
                     colors=(ColorInterp.red, ColorInterp.green, ColorInterp.blue))
    map_remote(monkeypatch, remote)

    class LocalNOAA(NOAAProvider):
        async def _selection(self, bounds, requested_kind, dataset_id):
            assert requested_kind == kind
            return ({"id": dataset_id, "title": "Test NOAA survey", "collection_url": "https://coast.noaa.gov/collection.json", "metadata_url": "https://www.fisheries.noaa.gov/inport/item/123"},
                    {"license": "NLPL", "providers": [{"name": "Test producer"}]}, [feature()])

    saved = []
    monkeypatch.setattr(main, "NOAAProvider", LocalNOAA)
    monkeypatch.setattr(main, "ORIGINAL_DIR", original_root)
    monkeypatch.setattr(main, "PROCESSED_DIR", processed_root)
    monkeypatch.setattr(main, "NAIP_ORIGINAL_DIR", original_root / "naip")
    monkeypatch.setattr(main, "NAIP_PROCESSED_DIR", processed_root / "naip")
    monkeypatch.setattr(main, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(main, "LEGACY_DATA_ROOTS", ())
    monkeypatch.setattr(main, "save_dataset", saved.append)
    monkeypatch.setattr(main, "save_naip_imagery", saved.append)
    monkeypatch.setattr(main, "naip_job_lock", asyncio.Lock())
    job_id = "noaa-" + kind
    main.jobs[job_id] = JobResponse(id=job_id, state=JobState.queued, progress=0, message="queued")
    request = (ExtractionRequest if kind == "dem" else NAIPExtractionRequest)(bounds=BOUNDS, source="noaa", noaa_dataset_id=10335)
    asyncio.run((main.run_extraction if kind == "dem" else main.run_naip_extraction)(job_id, request))
    job = main.jobs[job_id]
    assert job.state == JobState.completed, job.error
    result = job.result
    assert result and saved == [result]
    assert result["provider"] == "NOAA Digital Coast"
    native = list(original_root.rglob("source_000.tif"))
    assert len(native) == 1
    raster_path = Path(result["files"]["original" if kind == "dem" else "imagery"])
    assert raster_path.is_relative_to(processed_root)
    evidence_path = Path(result["files"]["source_evidence" if kind == "dem" else "manifest"])
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["items"][0]["source_window"]
    assert evidence["source_urls"][-1].endswith("tile.tif")
    assert evidence["output"]["sha256"]
    with rasterio.open(raster_path) as dataset:
        assert dataset.tags()["attribution"] == "Test producer"
        assert "NLPL.html" in dataset.tags()["terms_urls"]
    json.dumps(result, allow_nan=False)
    if kind == "dem":
        monkeypatch.setattr(main, "get_dataset", lambda _: result)
        monkeypatch.setattr(main, "delete_dataset_record", lambda _: None)
        assert raster_path in main.dataset_storage_paths(result, "original")
        response = main.download_dataset(result["id"], "package")
    else:
        monkeypatch.setattr(main, "get_naip_imagery", lambda _: result)
        monkeypatch.setattr(main, "delete_naip_imagery_record", lambda _: None)
        assert raster_path in main.naip_imagery_storage_paths(result)
        response = main.download_naip_imagery(result["id"], "package")
    with ZipFile(response.path) as archive:
        record = next(name for name in archive.namelist() if name.endswith("SOURCE_PROVENANCE.json"))
        packaged = json.loads(archive.read(record))
        assert packaged["items"][0]["source_href"].endswith("tile.tif")
        assert packaged["collection"]["license"] == "NLPL"
        assert any(name.endswith("DATA_LICENSE_NOTICE.md") for name in archive.namelist())
    asyncio.run(response.background())
    if kind == "dem":
        main.delete_dataset(result["id"])
    else:
        asyncio.run(main.delete_naip_imagery(result["id"]))
    assert not native[0].exists()
    assert not raster_path.exists()
    main.jobs.pop(job_id)


def test_noaa_availability_rejects_reversed_and_oversized_bounds():
    for coordinates in [dict(west=-157, south=21, east=-158, north=22), dict(west=-160, south=19, east=-155, north=22)]:
        with pytest.raises(HTTPException) as caught:
            asyncio.run(main.noaa_availability(kind="imagery", **coordinates))
        assert caught.value.status_code == 400
