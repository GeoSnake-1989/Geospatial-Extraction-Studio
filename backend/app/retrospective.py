"""Validate separate, retrospective reviews without rewriting download evidence."""
import hashlib
import json
import re

from .config import PROCESSED_DIR
from .providers.reuse import REVIEW_DATE, SENTINEL_COLLECTION, _sentinel_product, review_selection
from .storage import managed_path


def review_path(item, imagery):
    key = item["id"]
    if not re.fullmatch("[a-f0-9]{12}", key):
        raise ValueError("Invalid record identifier")
    folder = "naip" if imagery else "terrain"
    return managed_path(str(PROCESSED_DIR / folder / key / "REUSE_REVIEW.json"), PROCESSED_DIR)


def build_review(item, manifest, integrity, reviewed_on):
    source = manifest if manifest is not None else item["provenance"]
    if source.get("terms_reviewed") or reviewed_on != REVIEW_DATE:
        raise ValueError("Expected an undated source and current provider review")
    if manifest is not None:
        if not (item.get("source") == source["source"] == "sentinel2"
                and item["provider"] == source["provider"] == "Copernicus Sentinel-2 via Microsoft Planetary Computer"
                and item["product"] == source["product"] == "Sentinel-2 Level-2A"
                and item["id"] == source["imagery_id"] and source["items"]
                and source["output"] == integrity):
            raise ValueError("Unverified Sentinel-2 mosaic")
        tiles = []
        for record in source["items"]:
            feature = {"collection": source["collection"]["id"], **record}
            assets = [feature["asset"], feature["quality_asset"]]
            if feature["source_href"] != assets[0]["href"] or not _sentinel_product(feature, assets):
                raise ValueError("Unverified Sentinel-2 source tile")
            tiles.append((feature, assets))
        terms = review_selection("sentinel2", source["collection"], source["source_urls"][0], tiles)
        if terms["attribution"] != source["attribution"]:
            raise ValueError("Conflicting imagery credit")
        origin = SENTINEL_COLLECTION
    else:
        origin = "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer"
        if not (item["provider"] == "USGS 3DEP" and item["product"] == "USGS 3DEP Bare Earth DEM dynamic extract"
                and source["source_id"] == "usgs_seamless" and source["service"] == origin
                and source["source_url"].startswith("https://elevation.nationalmap.gov/arcgis/rest/directories/elevation_output/3DEPElevation_ImageServer/")
                and source["license"] == "U.S. Geological Survey data; public domain unless otherwise noted"
                and source["attribution"] == "USGS National Map 3D Elevation Program (3DEP)"):
            raise ValueError("Unverified terrain source")
        terms = {
            "attribution": "Data available from U.S. Geological Survey, National Geospatial Program. The National Map, 3DEP.",
            "source_license_summary": "USGS National Map 3DEP public domain data",
            "license_note": "USGS requests acknowledgment when reusing the data.",
            "terms_urls": ["https://www.usgs.gov/faqs/what-are-terms-uselicensing-map-services-and-data-national-map"],
            "terms_reviewed": reviewed_on,
        }
    encoded = json.dumps(source, sort_keys=True, separators=(",", ":")).encode()
    return {"review_type": "retrospective", "dataset_id": item["id"], "provider": item["provider"],
            "product": item["product"], "origin": origin, "raster": integrity,
            "source_metadata_sha256": hashlib.sha256(encoded).hexdigest(), **terms}


def verified_review(item, manifest, integrity):
    path = review_path(item, manifest is not None)
    if path.stat().st_size > 16384:
        raise ValueError("Oversized review")
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved != build_review(item, manifest, integrity, REVIEW_DATE):
        raise ValueError("Review no longer matches this dataset or provider policy")
    return saved


def attach_review(evidence, item, manifest, integrity):
    evidence.pop("retrospective_review", None)
    evidence.pop("review_warning", None)
    if not re.fullmatch("[a-f0-9]{12}", str(item.get("id", ""))):
        return
    try:
        review = verified_review(item, manifest, integrity)
    except FileNotFoundError:
        return
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError):
        evidence["review_warning"] = "Retrospective review could not be validated. Check terms before sharing."
    else:
        evidence["retrospective_review"] = review
