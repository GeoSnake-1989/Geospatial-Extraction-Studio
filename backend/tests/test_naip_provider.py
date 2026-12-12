from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from app.config import MPC_NAIP_COLLECTION, MPC_NAIP_SEARCH, MPC_NAIP_SIGN
from app.data_notices import data_license_notice_markdown
from app.models import BoundingBox, NAIPBands, NAIPSelectionMode
from app.providers.naip import AGENCY_GUIDANCE, NAIPItem, NAIPProvider, NAIPProviderError


def make_item(
    item_id: str,
    year: int,
    bounds: tuple[float, float, float, float],
    acquisition_date: str,
    gsd: float = 1.0,
) -> NAIPItem:
    return NAIPItem(
        id=item_id,
        year=year,
        acquisition_datetime=f"{acquisition_date}T16:00:00Z",
        gsd_m=gsd,
        epsg=26917,
        href=f"https://example.test/{item_id}.tif",
        bbox=bounds,
        geometry=None,
    )


@pytest.fixture
def mpc():
    provider = NAIPProvider(MPC_NAIP_SEARCH, MPC_NAIP_COLLECTION, MPC_NAIP_SIGN)
    usda = {"name": "USDA Farm Service Agency", "roles": ["producer", "licensor"]}
    provider.collection_metadata = provider.collection_metadata_from_payload({
        "id": "naip", "license": "proprietary", "providers": [usda],
        "links": [{"rel": "self", "href": MPC_NAIP_COLLECTION}],
    })
    tile = "fl_m_2808260_sw_17_030_20250516"
    feature = {
        "id": tile, "collection": "naip", "bbox": [-82.62, 28, -82.60, 28.02],
        "properties": {
            "providers": [usda], "naip:state": "fl", "naip:year": "2025",
            "datetime": "2025-05-16T16:00:00Z", "proj:code": "EPSG:26917", "gsd": 0.3,
        },
        "links": [{"rel": "self", "href": f"{MPC_NAIP_COLLECTION}/items/{tile}"}],
        "assets": {"image": {"href": (
            "https://naipeuwest.blob.core.windows.net/naip/v002/fl/2025/"
            "fl_030cm_2025/28082/m_2808260_sw_17_030_20250516.tif"
        )}},
    }
    return provider, feature


def test_usda_guidance_supplements_unmodified_collection_and_download_notice(mpc):
    provider, feature = mpc
    item = NAIPItem.from_feature(feature)
    assert item.epsg == 26917 and item.gsd_m == 0.3
    assert item.stac_providers[0]["name"] == "USDA Farm Service Agency"
    evidence = provider.validate_selected_item_licenses([item])
    assert provider.effective_item_license(item) == ("proprietary", "collection", ())
    assert provider.collection_metadata["license_links"] == []
    assert "proprietary" in evidence["source_license_summary"]
    notice = data_license_notice_markdown({**evidence, "attribution": provider.attribution})
    assert "USDA Farm Service Agency" in notice and "public domain" in notice
    assert all(url in notice for url in AGENCY_GUIDANCE.values())
    assert provider.validate_selected_item_licenses([replace(item, stac_providers=())]) == evidence
    provider.collection_metadata["license_links"] = [{"href": "https://example.test/terms"}]
    with pytest.raises(NAIPProviderError, match="Unreviewed"):
        provider.validate_selected_item_licenses([item])
    provider.collection_metadata.update(license="CC-BY-4.0", license_links=[])
    assert "agency_guidance" not in provider.validate_selected_item_licenses([item])


def test_older_stac_tile_with_quadrangle_folder_and_processing_date(mpc):
    provider, feature = mpc
    feature["properties"].pop("proj:code")
    feature["properties"].pop("providers")
    feature["properties"]["proj:epsg"] = 26917
    feature["id"] += "_20260101"
    feature["links"][0]["href"] += "_20260101"
    asset = feature["assets"]["image"]
    asset["href"] = asset["href"].replace("/28082/", "/28082/60/")
    item = NAIPItem.from_feature(feature)
    assert provider.validate_selected_item_licenses([item])["agency_guidance"] == AGENCY_GUIDANCE
    with pytest.raises(NAIPProviderError):
        provider.validate_selected_item_licenses([replace(item, href=item.href.replace("_sw_", "_nw_"))])


@pytest.mark.parametrize("updates", [
    {"proj:epsg": 26918}, {"proj:code": "ESRI:26917"}, {"gsd": None}, {"gsd": -1},
])
def test_rejects_conflicting_or_incomplete_spatial_metadata(mpc, updates):
    _, feature = mpc
    feature["properties"].update(updates)
    with pytest.raises(NAIPProviderError):
        NAIPItem.from_feature(feature)


@pytest.mark.parametrize("field", ["collection_url", "search_url", "sign_url"])
def test_custom_endpoints_cannot_inherit_usda_guidance(mpc, field):
    provider, feature = mpc
    setattr(provider, field, "https://example.test/naip")
    with pytest.raises(NAIPProviderError):
        provider.validate_selected_item_licenses([NAIPItem.from_feature(feature)])


@pytest.mark.parametrize("changes", [
    {"id": None}, {"source_url": "https://example.test/naip"}, {"providers": []},
    {"license": None}, {"license": "other"}, {"license": "unknown"},
])
def test_usda_guidance_requires_specific_collection_record(mpc, changes):
    provider, feature = mpc
    provider.collection_metadata.update(changes)
    with pytest.raises(NAIPProviderError):
        provider.validate_selected_item_licenses([NAIPItem.from_feature(feature)])


@pytest.mark.parametrize("changes", [
    {"state": "hi"}, {"collection_id": None}, {"stac_item_url": None},
    {"href": "https://example.test/naip/v002/fl/2025/fl_030cm_2025/28082/a.tif"},
    {"stac_license": "proprietary"}, {"asset_metadata": {"license": "restricted"}},
    {"stac_license_links": ({"href": "https://example.test/terms"},)},
    {"asset_license_links": ({"href": "https://example.test/terms"},)},
    {"stac_providers": ({"name": "Other", "roles": ["licensor"]},)},
])
def test_every_tile_must_qualify_for_usda_guidance(mpc, changes):
    provider, feature = mpc
    item = NAIPItem.from_feature(feature)
    with pytest.raises(NAIPProviderError):
        provider.validate_selected_item_licenses([item, replace(item, **changes)])


def test_discovery_checks_each_selection_and_revalidates_before_signing(mpc, tmp_path):
    provider, feature = mpc
    bounds = BoundingBox(west=-82.61, south=28.009, east=-82.609, north=28.01)
    item = NAIPItem.from_feature(feature)
    restricted = replace(item, year=2023, acquisition_datetime="2023-01-01", stac_license="other")
    status = provider.summarize(bounds, [item, restricted])
    assert not status["export_blocked"] and not status["years"][0]["export_blocked"]
    assert status["years"][1]["export_blocked"]
    provider.search = AsyncMock(return_value=[replace(item, stac_license="restricted")])
    provider._sign_items = AsyncMock(return_value=["https://example.test/other.tif"])
    args = (bounds, NAIPSelectionMode.latest_complete, None, NAIPBands.rgb,
            tmp_path / "manifest.json", tmp_path / "out.tif", tmp_path / "preview.png")
    with pytest.raises(NAIPProviderError, match="collection license"):
        asyncio.run(provider.extract(*args))
    provider._sign_items.assert_not_awaited()
    provider.search = AsyncMock(return_value=[item])
    with pytest.raises(NAIPProviderError, match="Signed NAIP asset"):
        asyncio.run(provider.extract(*args))
    assert not list(tmp_path.iterdir())


def test_latest_complete_uses_newest_single_year_with_full_coverage():
    bounds = BoundingBox(west=0, south=0, east=2, north=1)
    items = [
        make_item("new-left", 2023, (0, 0, 1, 1), "2023-06-01", 0.3),
        make_item("old-left", 2021, (0, 0, 1, 1), "2021-05-01", 0.6),
        make_item("old-right", 2021, (1, 0, 2, 1), "2021-05-02", 0.6),
    ]

    selected = NAIPProvider().select_items(
        bounds,
        items,
        NAIPSelectionMode.latest_complete,
        None,
    )

    assert {item.id for item in selected} == {"old-left", "old-right"}


def test_stac_item_preserves_license_provider_and_asset_provenance():
    feature = {
        "id": "tile-2023",
        "bbox": [0, 0, 1, 1],
        "geometry": None,
        "license": "PDDL-1.0",
        "providers": [{"name": "USDA Farm Service Agency", "roles": ["producer"]}],
        "links": [
            {"rel": "self", "href": "https://example.test/items/tile-2023"},
            {
                "rel": "license",
                "href": "https://example.test/licenses/pddl",
                "title": "PDDL terms",
            },
        ],
        "properties": {
            "datetime": "2023-06-01T16:00:00Z",
            "naip:year": 2023,
            "gsd": 1.0,
            "proj:epsg": 26917,
        },
        "assets": {
            "image": {
                "href": "https://example.test/tile-2023.tif",
                "title": "NAIP RGB image",
                "type": "image/tiff; application=geotiff",
                "roles": ["data"],
                "license": "PDDL-1.0",
                "links": [{"rel": "license", "href": "https://example.test/licenses/asset-pddl"}],
            }
        },
    }

    item = NAIPItem.from_feature(feature)

    assert item.stac_license == "PDDL-1.0"
    assert item.stac_providers == ({"name": "USDA Farm Service Agency", "roles": ["producer"]},)
    assert item.asset_metadata == {
        "title": "NAIP RGB image",
        "type": "image/tiff; application=geotiff",
        "roles": ["data"],
        "license": "PDDL-1.0",
    }
    assert item.stac_item_url == "https://example.test/items/tile-2023"
    assert item.stac_license_links == (
        {
            "href": "https://example.test/licenses/pddl",
            "title": "PDDL terms",
        },
    )
    assert item.asset_license_links == (
        {"href": "https://example.test/licenses/asset-pddl"},
    )


def test_collection_metadata_preserves_declaration_links_and_providers():
    metadata = NAIPProvider.collection_metadata_from_payload(
        {
            "id": "naip",
            "title": "NAIP imagery",
            "license": "proprietary",
            "providers": [{"name": "USDA Farm Service Agency", "roles": ["producer"]}],
            "links": [
                {"rel": "self", "href": "https://example.test/collections/naip"},
                {
                    "rel": "license",
                    "href": "https://example.test/public-domain-policy",
                    "title": "Public Domain",
                },
            ],
        }
    )

    assert metadata == {
        "id": "naip",
        "title": "NAIP imagery",
        "license": "proprietary",
        "license_links": [
            {
                "href": "https://example.test/public-domain-policy",
                "title": "Public Domain",
            }
        ],
        "providers": [{"name": "USDA Farm Service Agency", "roles": ["producer"]}],
        "source_url": "https://example.test/collections/naip",
    }


def test_license_summary_explains_legacy_non_spdx_collection_value():
    provider = NAIPProvider()
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [
            {
                "href": "https://example.test/public-domain-policy",
                "title": "Public Domain",
            }
        ],
    }

    summary = provider.source_license_summary(
        [make_item("tile-2023", 2023, (0, 0, 1, 1), "2023-06-01")]
    )

    assert summary == (
        "Linked license terms: Public Domain: https://example.test/public-domain-policy "
        "(catalog uses legacy STAC 'proprietary' for non-SPDX terms)"
    )


def test_legacy_non_spdx_collection_value_requires_linked_terms():
    with pytest.raises(ValueError, match="requires a linked license text"):
        NAIPProvider.validate_collection_license_metadata(
            {"license": "proprietary", "license_links": []}
        )


def test_matching_asset_license_takes_precedence_over_collection_license():
    item = NAIPItem(
        id="tile-2023",
        year=2023,
        acquisition_datetime="2023-06-01T16:00:00Z",
        gsd_m=1.0,
        epsg=26917,
        href="https://example.test/tile-2023.tif",
        bbox=(0, 0, 1, 1),
        geometry=None,
        stac_license="PDDL-1.0",
        asset_metadata={"license": "PDDL-1.0"},
    )
    provider = NAIPProvider()
    provider.collection_metadata = {"license": "proprietary"}

    assert provider.source_license_summary([item]) == "Source asset/item declarations: PDDL-1.0"


def test_selected_item_legacy_license_requires_item_level_link():
    provider = NAIPProvider()
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [{"href": "https://example.test/collection-terms"}],
    }
    item = make_item("tile-2023", 2023, (0, 0, 1, 1), "2023-06-01")
    item = NAIPItem(**{**item.__dict__, "stac_license": "proprietary"})

    with pytest.raises(NAIPProviderError, match="same-record linked license text"):
        provider.validate_selected_item_licenses([item])


def test_selected_item_legacy_license_preserves_but_does_not_trust_arbitrary_link():
    provider = NAIPProvider()
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [{"href": "https://example.test/collection-terms"}],
    }
    item = make_item("tile-2023", 2023, (0, 0, 1, 1), "2023-06-01")
    item = NAIPItem(
        **{
            **item.__dict__,
            "stac_license": "proprietary",
            "stac_license_links": (
                {"href": "https://example.test/item-terms", "title": "Item terms"},
            ),
        }
    )

    with pytest.raises(NAIPProviderError, match="Unreviewed"):
        provider.validate_selected_item_licenses([item])
    assert provider.source_license_summary([item]) == (
        "Source asset/item declarations: proprietary "
        "(linked terms: Item terms: https://example.test/item-terms)"
    )


def test_asset_license_uses_only_asset_level_linked_terms():
    provider = NAIPProvider()
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [{"href": "https://example.test/collection-terms"}],
    }
    item = make_item("tile-2023", 2023, (0, 0, 1, 1), "2023-06-01")
    item = NAIPItem(
        **{
            **item.__dict__,
            "asset_metadata": {"license": "proprietary"},
            "asset_license_links": (
                {"href": "https://example.test/asset-terms", "title": "Asset terms"},
            ),
        }
    )

    with pytest.raises(NAIPProviderError, match="Unreviewed"):
        provider.validate_selected_item_licenses([item])
    assert provider.source_license_summary([item]) == (
        "Source asset/item declarations: proprietary "
        "(linked terms: Asset terms: https://example.test/asset-terms)"
    )


def test_unknown_unlinked_license_declaration_is_rejected():
    provider = NAIPProvider()
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [{"href": "https://example.test/collection-terms"}],
    }
    item = make_item("tile-2023", 2023, (0, 0, 1, 1), "2023-06-01")
    item = NAIPItem(**{**item.__dict__, "stac_license": "made-up-license"})

    with pytest.raises(NAIPProviderError, match="unrecognized item-level license"):
        provider.validate_selected_item_licenses([item])

def test_conflicting_asset_and_item_licenses_block_selected_item():
    provider = NAIPProvider()
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [{"href": "https://example.test/collection-terms"}],
    }
    item = make_item("tile-2023", 2023, (0, 0, 1, 1), "2023-06-01")
    item = NAIPItem(
        **{
            **item.__dict__,
            "stac_license": "PDDL-1.0",
            "asset_metadata": {"license": "CC-BY-4.0"},
        }
    )

    with pytest.raises(NAIPProviderError, match="conflicting asset and item"):
        provider.validate_selected_item_licenses([item])


def test_latest_per_tile_fills_each_part_from_newest_available_item():
    bounds = BoundingBox(west=0, south=0, east=2, north=1)
    items = [
        make_item("new-left", 2023, (0, 0, 1, 1), "2023-06-01", 0.3),
        make_item("old-left", 2021, (0, 0, 1, 1), "2021-05-01", 0.6),
        make_item("old-right", 2021, (1, 0, 2, 1), "2021-05-02", 0.6),
    ]

    selected = NAIPProvider().select_items(
        bounds,
        items,
        NAIPSelectionMode.latest_per_tile,
        None,
    )

    assert [item.id for item in selected] == ["new-left", "old-right"]
    assert NAIPProvider.coverage(bounds, selected) == 1.0


def test_availability_summary_reports_complete_years_and_pixel_guardrail():
    bounds = BoundingBox(west=-82.51, south=27.99, east=-82.50, north=28.0)
    items = [
        make_item("tile-2023", 2023, (-82.52, 27.98, -82.49, 28.01), "2023-01-11", 0.3),
        make_item("tile-2021", 2021, (-82.52, 27.98, -82.49, 28.01), "2021-02-10", 0.6),
    ]
    provider = NAIPProvider(max_output_pixels=123_456)
    provider.collection_metadata = {
        "license": "proprietary",
        "license_links": [{"href": "https://example.test/public-domain-policy"}],
    }

    summary = provider.summarize(bounds, items)

    assert summary["latest_complete_year"] == 2023
    assert summary["years"][0]["coverage_percent"] == 100.0
    assert summary["years"][0]["gsd_m"] == 0.3
    assert summary["max_output_pixels"] == 123_456


def test_specific_year_rejects_partial_coverage():
    bounds = BoundingBox(west=0, south=0, east=2, north=1)
    items = [make_item("partial", 2023, (0, 0, 1, 1), "2023-06-01", 0.3)]

    with pytest.raises(NAIPProviderError, match="does not completely cover"):
        NAIPProvider().select_items(bounds, items, NAIPSelectionMode.year, 2023)


def test_rgb_preview_is_bounded_and_preserves_nodata_as_black(tmp_path):
    imagery_path = tmp_path / "imagery.tif"
    preview_path = tmp_path / "preview.png"
    data = np.zeros((4, 600, 1200), dtype=np.uint8)
    data[0, :, 50:] = 180
    data[1, :, 50:] = 120
    data[2, :, 50:] = 60
    data[3, :, 50:] = 220
    with rasterio.open(
        imagery_path,
        "w",
        driver="GTiff",
        width=1200,
        height=600,
        count=4,
        dtype="uint8",
        crs="EPSG:26917",
        transform=from_origin(350000, 3100000, 0.3, 0.3),
        nodata=0,
    ) as dataset:
        dataset.write(data)

    result = NAIPProvider()._write_preview(imagery_path, preview_path)

    assert result == {"width": 1024, "height": 512}
    assert preview_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
