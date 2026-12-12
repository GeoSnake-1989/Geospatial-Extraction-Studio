from datetime import date, timedelta
from zipfile import ZipFile

import pytest

from app import package_api
from app.saved_review import REVIEW_DATE, check_evidence, check_osm


def test_review_window_and_legacy_records():
    today = date.fromisoformat(REVIEW_DATE)
    record = dict(attribution="Provider", source_license_summary="Terms",
                  terms_urls=["https://example.org/terms"], terms_reviewed=REVIEW_DATE)
    assert not check_evidence(record, today + timedelta(days=89))
    assert check_evidence(record, today + timedelta(days=90)) == ["Review due"]
    assert check_evidence({}, today) == ["Missing credit", "Incomplete terms", "Undated record"]
    assert check_evidence(dict(record, terms_reviewed="unknown"), today) == ["Undated record"]


def test_archive_credit(tmp_path):
    path = tmp_path / "roads.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("roads_OSM_ATTRIBUTION.txt", "OpenStreetMap contributors")
    assert check_osm(path)
    with ZipFile(path, "w") as archive:
        archive.writestr("roads_OSM_ATTRIBUTION.txt",
                         "OpenStreetMap contributors ODbL https://www.openstreetmap.org/copyright")
    assert not check_osm(path)


@pytest.mark.parametrize("origin", ["osm", "upload", "unknown", None])
def test_clip_credit_is_separate_from_raster_credit(tmp_path, monkeypatch, origin):
    monkeypatch.setattr(package_api, "_package_response", lambda item, **kw: kw["evidence"])
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"attribution": "Imagery provider"}')
    raster = tmp_path / "image.tif"
    raster.write_bytes(b"test")
    item = dict(spatial={}, provider="Provider", product="Product", label="Image", bounds={})
    result = package_api.derived_package_response(
        item, raster, manifest, raster, {}, {"type": "Polygon"} if origin else None, tmp_path,
        origin or "unknown", "Survey team" if origin == "upload" else None)
    assert result["attribution"] == "Imagery provider"
    if origin is None:
        assert "clip_boundary" not in result
    elif origin == "osm":
        assert result["clip_boundary"]["license"] == "ODbL 1.0"
        assert "OpenStreetMap contributors" in result["clip_boundary"]["credit"]
    else:
        assert "Unverified" in result["clip_boundary"]["license"]
        assert result["clip_boundary"]["credit"] == ("Survey team" if origin == "upload" else "No credit supplied")
