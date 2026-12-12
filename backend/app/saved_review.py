"""Read-only local evidence checks. No changes to historical provider records."""
from datetime import date, timedelta
from zipfile import ZipFile

from .providers.reuse import REVIEW_DATE

INTERVAL = timedelta(days=90)


def check_evidence(evidence, today):
    issues = []
    if not evidence.get("attribution"):
        issues.append("Missing credit")
    if not evidence.get("source_license_summary") or not evidence.get("terms_urls"):
        issues.append("Incomplete terms")
    try:
        reviewed = date.fromisoformat(str(evidence.get("terms_reviewed")))
    except ValueError:
        issues.append("Undated record")
    else:
        if reviewed != date.fromisoformat(REVIEW_DATE) or reviewed > today or today >= reviewed + INTERVAL:
            issues.append("Review due")
    return issues


def check_osm(path):
    with ZipFile(path) as archive:
        for info in archive.infolist():
            if info.filename.endswith("_OSM_ATTRIBUTION.txt") and info.file_size <= 2_000_000:
                text = archive.read(info).decode("utf-8")
                if all(s in text for s in ("OpenStreetMap contributors", "ODbL", "openstreetmap.org/copyright")):
                    return []
    return ["Missing or unreadable OSM attribution"]
