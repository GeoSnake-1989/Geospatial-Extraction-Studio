from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .packages import build_raster_package, safe_package_component
from .provenance import file_integrity
from .retrospective import attach_review


def _package_response(
    item: dict[str, Any],
    *,
    cache_root: Path,
    raster_path: Path,
    suffix: str,
    data_type: str,
    evidence: dict[str, Any],
) -> FileResponse:
    item_id = str(item["id"])
    label = str(item.get("label") or item_id)
    label_component = safe_package_component(label, item_id)
    folder_name = safe_package_component(f"{label_component}_{suffix}", item_id)
    raster_filename = f"{folder_name}.tif"
    evidence = {
        **evidence,
        "output": {**evidence.get("output", {}), "filename": raster_filename},
    }
    archive_path = cache_root / "downloads" / f"{item_id}_{uuid.uuid4().hex}.zip"
    build_raster_package(
        archive_path,
        folder_name=folder_name,
        raster_path=raster_path,
        raster_filename=raster_filename,
        title=f"{data_type} source provenance - {label}",
        evidence=evidence,
    )
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=f"{folder_name}.zip",
        background=BackgroundTask(archive_path.unlink, missing_ok=True),
    )


def derived_package_response(item, source, manifest, output, spatial, boundary, cache_root,
                             boundary_source="unknown", boundary_credit=None):
    if manifest:
        evidence = json.loads(manifest.read_text(encoding="utf-8"))
        original = item["spatial"]
    else:
        provenance = item["provenance"]
        evidence = json.loads(provenance.get("noaa_evidence", "{}"))
        evidence.update(source=provenance, dataset_id=item["id"])
        evidence.setdefault("source_urls", [url for url in (provenance.get("service"), provenance.get("terms_url"), provenance.get("source_url")) if url])
        original = item["preview"]["spatial"]
    source_integrity = file_integrity(source)
    attach_review(evidence, item, evidence if manifest else None, source_integrity)
    for key in ("vertical_units", "vertical_datum"):
        if key in original:
            spatial[key] = original[key]
    evidence.update(provider=item["provider"], product=item["product"], label=item["label"],
                    original_spatial=original, original_output=source_integrity,
                    requested_bounds_wgs84=item["bounds"], clip_polygon_wgs84=boundary,
                    spatial=spatial, output=file_integrity(output),
                    export_note="Horizontal raster export. No vertical datum or elevation unit conversion.")
    if boundary:
        if boundary_source == "osm":
            record = {"source": "OpenStreetMap via Nominatim", "credit": "© OpenStreetMap contributors",
                      "license": "ODbL 1.0", "url": "https://www.openstreetmap.org/copyright"}
        else:
            record = {"source": "Uploaded GeoJSON" if boundary_source == "upload" else "Unknown boundary source",
                      "credit": boundary_credit or "No credit supplied", "license": "Unverified. Confirm rights before sharing."}
        evidence["clip_boundary"] = record
    for key in ("bounds_wgs84", "area_km2", "coverage_percent"):
        if key in evidence:
            evidence["original_" + key] = evidence.pop(key)
    return _package_response(item, cache_root=cache_root, raster_path=output, suffix="Derived",
                             data_type="Derived imagery" if manifest else "Derived DEM", evidence=evidence)


def terrain_package_response(
    item: dict[str, Any], raster_path: Path, cache_root: Path
) -> FileResponse:
    provenance = dict(item.get("provenance") or {})
    noaa_evidence = json.loads(provenance.get("noaa_evidence", "{}"))
    source_urls = [
        url
        for url in (provenance.get("service"), provenance.get("terms_url"), provenance.get("source_url"))
        if url
    ]
    evidence = {
        **noaa_evidence,
        "dataset_id": item["id"],
        "data_type": "Digital Elevation Model (DEM)",
        "label": item.get("label"),
        "provider": item.get("provider"),
        "product": item.get("product"),
        "bounds_wgs84": item.get("bounds"),
        "area_km2": item.get("area_km2"),
        "source_urls": list(dict.fromkeys(source_urls + noaa_evidence.get("source_urls", []))),
        "source": provenance,
        "spatial": item.get("preview", {}).get("spatial", {}),
        "output": file_integrity(raster_path),
    }
    attach_review(evidence, item, None, evidence["output"])
    return _package_response(
        item,
        cache_root=cache_root,
        raster_path=raster_path,
        suffix="DEM",
        data_type="DEM",
        evidence=evidence,
    )


def naip_package_response(
    item: dict[str, Any],
    manifest_path: Path,
    raster_path: Path,
    cache_root: Path,
) -> FileResponse:
    source_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    source_urls = source_manifest.get("source_urls") or [
        source_item["source_href"]
        for source_item in source_manifest.get("items", [])
        if source_item.get("source_href")
    ]
    evidence = {
        **source_manifest,
        "imagery_id": item["id"],
        "data_type": "Satellite imagery" if item.get("source") == "sentinel2" else "Aerial imagery",
        "label": item.get("label"),
        "provider": item.get("provider"),
        "product": item.get("product"),
        "source_urls": source_urls,
        "area_km2": item.get("area_km2"),
        "bands": item.get("bands"),
        "spatial": item.get("spatial", {}),
        "output": file_integrity(raster_path),
    }
    attach_review(evidence, item, source_manifest, evidence["output"])
    return _package_response(
        item,
        cache_root=cache_root,
        raster_path=raster_path,
        suffix="Satellite_Imagery" if item.get("source") == "sentinel2" else "Aerial_Imagery",
        data_type="Satellite imagery" if item.get("source") == "sentinel2" else "Aerial imagery",
        evidence=evidence,
    )
