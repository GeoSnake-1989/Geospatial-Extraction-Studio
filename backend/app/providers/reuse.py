"""Reviewed provider records. Never treat a link alone as a grant of rights."""
from __future__ import annotations

import re
from typing import Any

SWISS_COLLECTION = "https://data.geo.admin.ch/api/stac/v1/collections/ch.swisstopo.swissimage-dop10"
SENTINEL_COLLECTION = "https://planetarycomputer.microsoft.com/api/stac/v1/collections/sentinel-2-l2a"
SWISS_TERMS = "https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices"
SENTINEL_TERMS = "https://dataspace.copernicus.eu/terms-and-conditions"
SENTINEL_LINKS = {
    "https://sentinel.esa.int/documents/247904/690755/Sentinel_Data_Legal_Notice",
    "https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice",
    "https://scihub.copernicus.eu/twiki/pub/SciHubWebPortal/TermsConditions/Sentinel_Data_Terms_and_Conditions.pdf",
}
LINZ_TERMS = "https://www.linz.govt.nz/products-services/data/licensing-and-using-data/attributing-elevation-or-aerial-imagery-data"
CC_BY = "https://creativecommons.org/licenses/by/4.0/"
NLPL = "https://spdx.org/licenses/NLPL.html"
NOAA_CATALOG = "https://coast.noaa.gov/digitalcoast/data/"
REVIEW_DATE = "2026-12-12"


class ReuseError(ValueError):
    """A selection can be discovered but cannot be exported."""


def _links(record: dict) -> set[str]:
    result = set()
    for link in record.get("links") or []:
        if not isinstance(link, dict):
            raise ReuseError("Invalid metadata link.")
        if link.get("rel") == "license":
            href = link.get("href")
            if not isinstance(href, str) or not href:
                raise ReuseError("Incomplete license link.")
            result.add(href)
    return result


def _check_record(record: dict, declaration: str, allowed: set[str], level: str) -> set[str]:
    if "license" in record and record["license"] != declaration:
        raise ReuseError(f"Conflicting or unreviewed {level} license.")
    links = _links(record)
    if links - allowed:
        raise ReuseError(f"Unreviewed {level} license link.")
    return links


def _names(record: dict, role: str | None = None) -> list[str]:
    names = []
    for provider in record.get("providers") or []:
        if not isinstance(provider, dict) or not isinstance(provider.get("roles", []), list):
            raise ReuseError("Invalid provider record.")
        if role and role not in provider.get("roles", []):
            continue
        name = provider.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ReuseError("Missing provider name.")
        names.append(name.strip())
    return list(dict.fromkeys(names))


def _sentinel_product(feature: dict, assets: list[dict]) -> bool:
    """Some MPC records omit the ESA link. Require the canonical product and both files."""
    props = feature.get("properties") or {}
    item_id = feature.get("id", "")
    match = re.fullmatch(r"S2([ABC])_MSIL2A_([0-9]{8}T[0-9]{6})_(R[0-9]{3})_(T[0-9A-Z]{5})_([0-9]{8}T[0-9]{6})", item_id)
    if not match or len(assets) != 2:
        return False
    satellite, stamp, orbit, tile, processed = match.groups()
    if (feature.get("collection") != "sentinel-2-l2a" or props.get("s2:product_type") != "S2MSI2A"
            or props.get("platform") != f"Sentinel-2{satellite}"
            or str(props.get("datetime"))[:10].replace("-", "") != stamp[:8]
            or not any(link.get("rel") == "self" and link.get("href") == f"{SENTINEL_COLLECTION}/items/{item_id}"
                       for link in feature.get("links", []))):
        return False
    base = (rf"https://sentinel2l2a01\.blob\.core\.windows\.net/sentinel2-l2/[0-9A-Z/]+/"
            rf"S2{satellite}_MSIL2A_{stamp}_N[0-9]+_{orbit}_{tile}_{processed}\.SAFE/"
            rf"GRANULE/[0-9A-Z_]+/IMG_DATA/")
    return all(re.fullmatch(base + rf"R{res}m/{tile}_{stamp}_{band}_{res}m\.tif", asset.get("href", ""))
               for asset, (band, res) in zip(assets, (("TCI", 10), ("SCL", 20)), strict=True))


def review_selection(source: str, collection: dict, url: str,
                     tiles: list[tuple[dict, list[dict]]] | None = None) -> dict[str, Any]:
    """Check the collection and each selected item, image and quality asset before reads."""
    declaration = collection.get("license")
    if not declaration:
        raise ReuseError("Missing collection license.")
    licensors = _names(collection, "licensor")
    if source == "noaa" and declaration == "NLPL":
        names = _names(collection)
        if not names:
            raise ReuseError("Missing NOAA survey provider credit.")
        credit = " · ".join(names)
        summary = "NLPL (No Limit Public License)"
        note = "Keep the survey credit and check its metadata for use constraints before sharing."
        terms = [NLPL, NOAA_CATALOG]
        allowed = {NLPL}
    elif source == "linz" and declaration == "CC-BY-4.0":
        if not licensors:
            raise ReuseError("LINZ did not identify the imagery licensor.")
        credit = f"Sourced from the LINZ Data Service and licensed by {', '.join(licensors)} under CC BY 4.0."
        summary = "CC BY 4.0"
        note = "Credit the named licensor and LINZ, link the source and license, and identify changes."
        terms = [CC_BY, LINZ_TERMS]
        allowed = {CC_BY, CC_BY.rstrip("/"), CC_BY + "legalcode"}
    elif (source == "swissimage" and declaration == "proprietary"
          and url == SWISS_COLLECTION and collection.get("id") == "ch.swisstopo.swissimage-dop10"):
        credit = "Source: Federal Office of Topography swisstopo"
        summary = "swisstopo free geodata terms (catalog declares proprietary)"
        note = "Include the swisstopo source credit with every publication or distribution."
        terms = [SWISS_TERMS]
        allowed = {SWISS_TERMS}
    elif (source == "sentinel2" and declaration == "proprietary"
          and url == SENTINEL_COLLECTION and collection.get("id") == "sentinel-2-l2a"
          and licensors == ["ESA"]):
        years = set()
        for feature, _ in tiles or []:
            props = feature.get("properties") or {}
            year = str(props.get("start_datetime") or props.get("datetime") or "")[:4]
            if len(year) != 4 or not year.isdigit():
                raise ReuseError("Missing Sentinel acquisition year for attribution.")
            years.add(year)
        credit = "Contains modified Copernicus Sentinel data " + ", ".join(sorted(years))
        summary = "Copernicus Sentinel terms (catalog declares proprietary)"
        note = "Keep the modified-data credit and acquisition year. Do not imply EU endorsement."
        terms = [SENTINEL_TERMS]
        allowed = SENTINEL_LINKS
    else:
        raise ReuseError(f"Unreviewed {source} collection license or provider identity ({declaration}).")

    collection_links = _check_record(collection, declaration, allowed, "collection")
    for feature, assets in tiles or []:
        if feature.get("collection") and feature["collection"] != collection.get("id"):
            raise ReuseError("Tile belongs to a different collection.")
        props = feature.get("properties") or {}
        links = _check_record(feature, declaration, allowed, "item")
        links |= _check_record(props, declaration, allowed, "item")
        if source == "sentinel2" and not (links or collection_links):
            if not _sentinel_product(feature, assets):
                raise ReuseError("Missing ESA license link and unverified Sentinel product identity.")
            note = ("Some catalog records omit the license link. The official Copernicus terms "
                    "apply to the verified Sentinel-2 products. Keep the modified-data credit and year.")
        for record in (feature, props, *assets):
            other = _names(record, "licensor")
            if other and set(other) != set(licensors):
                raise ReuseError("Tile licensor differs from the collection.")
            if record.get("attribution") and record["attribution"] not in credit:
                raise ReuseError("Additional tile attribution requires review.")
        for asset in assets:
            _check_record(asset, declaration, allowed, "asset")
    for field in ("sci:citation", "attribution"):
        if collection.get(field) and collection[field] not in credit:
            credit += " " + collection[field]
    return {
        "source_license_summary": summary, "license_note": note, "attribution": credit,
        "terms_urls": terms, "terms_reviewed": REVIEW_DATE,
    }


def mosaic_tags(review: dict) -> dict[str, str]:
    """Keep credit with the GeoTIFF even if it is separated from the ZIP."""
    return {**{key: review[key] for key in ("attribution", "source_license_summary", "license_note", "terms_reviewed")},
            "terms_urls": " ".join(review["terms_urls"])}


def discovery_review(*args) -> dict[str, Any]:
    try:
        return {"export_blocked": None, **review_selection(*args)}
    except ReuseError as exc:
        return {"export_blocked": f"Coverage only. {exc} Choose another acquisition or survey."}
