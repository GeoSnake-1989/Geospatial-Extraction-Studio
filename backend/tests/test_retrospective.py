import json
from datetime import date, timedelta

import pytest

from app import main, retrospective as reviews
from app.provenance import file_integrity


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    monkeypatch.setattr(reviews, "PROCESSED_DIR", tmp_path)
    raster = tmp_path / "original.tif"
    raster.write_bytes(b"original")
    monkeypatch.setattr(main, "dataset_storage_paths", lambda *_: [raster])
    item = dict(id="0123456789ab", provider="USGS 3DEP", product="USGS 3DEP Bare Earth DEM dynamic extract",
                provenance=dict(source_id="usgs_seamless",
                                service="https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer",
                                source_url="https://elevation.nationalmap.gov/arcgis/rest/directories/elevation_output/3DEPElevation_ImageServer/test.tif",
                                license="U.S. Geological Survey data; public domain unless otherwise noted",
                                attribution="USGS National Map 3D Elevation Program (3DEP)"))
    path = reviews.review_path(item, False)
    path.parent.mkdir(parents=True)
    day = date.fromisoformat(reviews.REVIEW_DATE)
    assert "Undated record" in main._saved_issues("Terrain", item, day, {})
    review = reviews.build_review(item, None, file_integrity(raster), day.isoformat())
    path.write_text(json.dumps(review))
    return item, raster, path, day


def test_supplement_is_separate_and_expires(legacy):
    item, raster, path, day = legacy
    result = {}
    assert not main._saved_issues("Terrain", item, day, result)
    assert result["retrospective"] == day.isoformat()
    assert main._saved_issues("Terrain", item, day + timedelta(days=90), {}) == ["Review due"]
    assert "terms_reviewed" not in item["provenance"]
    assert raster.read_bytes() == b"original"


@pytest.mark.parametrize("change", ["metadata", "credit", "raster", "invalid"])
def test_changed_evidence_requires_review(legacy, change):
    item, raster, path, day = legacy
    if change == "metadata":
        item["provenance"]["extra"] = "changed"
    elif change == "credit":
        path.write_text(json.dumps(dict(json.loads(path.read_text()), attribution="changed")))
    elif change == "raster":
        raster.write_bytes(b"modified")
    else:
        path.write_text("{")
    assert main._saved_issues("Terrain", item, day, {})
    evidence = {}
    reviews.attach_review(evidence, item, None, file_integrity(raster))
    assert "review_warning" in evidence and "retrospective_review" not in evidence
