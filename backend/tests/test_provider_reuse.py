"""Offline checks for eligibility, attribution, and the release notice gate."""
import asyncio
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from app.providers.reuse import (
    CC_BY, REVIEW_DATE, SENTINEL_COLLECTION, SWISS_COLLECTION, ReuseError,
    discovery_review, review_selection,
)
from app.providers.international import InternationalImageryProvider
from app.providers.noaa import NOAAProvider
from app.models import NAIPBands
from test_international_imagery import feature, request, transport
from test_noaa_provider import BOUNDS, catalog_transport, feature as noaa_feature


@pytest.mark.parametrize("source", ["noaa", "linz", "swissimage", "sentinel2"])
@pytest.mark.parametrize("declaration", [None, "", "other", "restricted", "CC-BY-NC-4.0"])
def test_missing_or_unreviewed_terms_do_not_authorize_export(source, declaration):
    collection = {"license": declaration, "links": [{"rel": "license", "href": CC_BY}]}
    assert discovery_review(source, collection, SWISS_COLLECTION)["export_blocked"]
    with pytest.raises(ReuseError):
        review_selection(source, collection, SWISS_COLLECTION)


def test_provider_identity_and_required_credit():
    c = {"license": "CC-BY-4.0"}
    assert discovery_review("linz", c, "survey")["export_blocked"]
    c["providers"] = [{"name": "Test Council", "roles": ["licensor"]}]
    approved = review_selection("linz", c, "survey")
    assert "Test Council" in approved["attribution"] and CC_BY in approved["terms_urls"]
    assert approved["terms_reviewed"] == REVIEW_DATE
    swiss = {"id": "ch.swisstopo.swissimage-dop10", "license": "proprietary"}
    assert discovery_review("swissimage", swiss, SWISS_COLLECTION + "/other")["export_blocked"]
    assert discovery_review("swissimage", {**swiss, "id": "other"}, SWISS_COLLECTION)["export_blocked"]


@pytest.mark.parametrize("level", ["item", "properties", "visual", "SCL", "link", "collection"])
def test_conflicts_prevent_signing_and_raster_access(level, tmp_path, monkeypatch):
    tile = feature("sentinel2")
    if level == "link":
        tile["links"].append({"rel": "license", "href": "https://example.org/unreviewed"})
    elif level == "collection":
        tile["collection"] = "different"
    else:
        record = {"item": tile, "properties": tile["properties"], **tile["assets"]}[level]
        record["license"] = "restricted"
    p = InternationalImageryProvider("sentinel2", transport=transport("sentinel2", items=[tile]), cache_dir=None)
    req = request("sentinel2")
    result = asyncio.run(p.availability(req.bounds, start=req.date_start, end=req.date_end))
    assert result["datasets"][0]["export_blocked"]
    monkeypatch.setattr("httpx.AsyncClient.get", AsyncMock(side_effect=AssertionError("signed a blocked tile")))
    with pytest.raises(ReuseError):
        asyncio.run(p.extract(req, tmp_path, tmp_path / "manifest", tmp_path / "out", tmp_path / "png"))
    assert not list(tmp_path.iterdir())


def test_unlinked_sentinel_requires_matching_product_and_mask():
    collection = {"id": "sentinel-2-l2a", "license": "proprietary",
                  "providers": [{"name": "ESA", "roles": ["producer", "licensor"]}]}
    tile = feature("sentinel2", identifier="S2C_MSIL2A_20261029T160401_R097_T17RLM_20261029T193550",
                   timestamp="2026-10-29T16:04:01Z")
    tile["properties"].update({"s2:product_type": "S2MSI2A", "platform": "Sentinel-2C"})
    tile["collection"] = collection["id"]
    tile["links"] = [{"rel": "self", "href": f"{SENTINEL_COLLECTION}/items/{tile['id']}"}]
    path = ("https://sentinel2l2a01.blob.core.windows.net/sentinel2-l2/17/R/LM/2026/10/29/"
            "S2C_MSIL2A_20261029T160401_N0513_R097_T17RLM_20261029T193550.SAFE/"
            "GRANULE/L2A_T17RLM_A011221_20261029T160420/IMG_DATA/")
    assets = [{"href": path + "R10m/T17RLM_20261029T160401_TCI_10m.tif"},
              {"href": path + "R20m/T17RLM_20261029T160401_SCL_20m.tif"}]
    args = ("sentinel2", collection, SENTINEL_COLLECTION, [(tile, assets)])
    assert review_selection(*args)["attribution"].endswith("2026")
    assets[1]["href"] = assets[1]["href"].replace("T17RLM", "T17RLL")
    with pytest.raises(ReuseError):
        review_selection(*args)


@pytest.mark.parametrize("kind", ["imagery", "dem"])
def test_noaa_checks_assets_before_opening_rasters(kind, tmp_path):
    p = NOAAProvider(transport=catalog_transport())
    status = asyncio.run(p.reuse_status(BOUNDS, "dem", 10335))
    assert status["export_blocked"] is None and "NLPL" in status["source_license_summary"]
    p._selection = AsyncMock(return_value=(
        {"collection_url": "survey"}, {"license": "NLPL", "providers": [{"name": "NOAA"}]},
        [noaa_feature(), noaa_feature(license="other")],
    ))
    p._write_raster = Mock(side_effect=AssertionError("read blocked pixels"))
    with pytest.raises(ReuseError, match="asset"):
        asyncio.run(p.acquire(BOUNDS, kind, 10335, NAIPBands.rgb, tmp_path, tmp_path / "out"))
    p._write_raster.assert_not_called()


POWERSHELL = shutil.which("pwsh.exe") or shutil.which("powershell.exe")


@pytest.mark.skipif(not POWERSHELL, reason="Windows packaging gate")
def test_release_audit_checks_required_text_and_exact_staged_documents(tmp_path):
    root = Path(__file__).resolve().parents[2]
    policy = Path("backend/app/providers/reuse.py")
    (tmp_path / policy.parent).mkdir(parents=True)
    shutil.copyfile(root / policy, tmp_path / policy)
    for name in ("NOTICE", "LICENSE", "CONTENT_PROVENANCE.md", "ASSET_LICENSES.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(root / name, tmp_path / name)
    command = [POWERSHELL, "-NoProfile", "-File", str(root / "packaging/check-provider-notices.ps1")]
    def run(*args):
        return subprocess.run([*command, *map(str, args)], capture_output=True, text=True, timeout=20)
    result = run("-Copies", tmp_path)
    assert result.returncode == 0, result.stderr
    notice = tmp_path / "THIRD_PARTY_NOTICES.md"
    notice.write_text(notice.read_text(encoding="utf-8").replace(CC_BY, "missing"), encoding="utf-8")
    assert run("-Copies", tmp_path).returncode != 0
    assert run("-ProjectRoot", tmp_path).returncode != 0
