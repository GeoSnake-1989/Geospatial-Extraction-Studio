from __future__ import annotations

from enum import Enum
from datetime import date
from math import cos, radians
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .limits import IMAGERY_MAX_AREA_KM2, NOAA_DEM_MAX_AREA_KM2, OSM_MAX_RECTANGLE_AREA_KM2, USGS_MAX_AREA_KM2


class BoundingBox(BaseModel):
    west: float = Field(ge=-180, le=180)
    south: float = Field(ge=-90, le=90)
    east: float = Field(ge=-180, le=180)
    north: float = Field(ge=-90, le=90)

    @model_validator(mode="after")
    def validate_order(self) -> "BoundingBox":
        if self.west >= self.east or self.south >= self.north:
            raise ValueError("Bounding box edges must be ordered west/south/east/north")
        return self

    def area_km2(self) -> float:
        center_lat = (self.south + self.north) / 2
        width = (self.east - self.west) * 111.320 * cos(radians(center_lat))
        height = (self.north - self.south) * 110.574
        return abs(width * height)

    def as_arcgis_bbox(self) -> str:
        return f"{self.west},{self.south},{self.east},{self.north}"


class PreviewSize(int, Enum):
    compact = 64
    balanced = 96
    detailed = 128


class ElevationSource(str, Enum):
    usgs_seamless = "usgs_seamless"
    noaa = "noaa"


class ImagerySource(str, Enum):
    naip = "naip"
    noaa = "noaa"
    linz = "linz"
    swissimage = "swissimage"
    sentinel2 = "sentinel2"


class OSMOutputFormat(str, Enum):
    openfilegdb = "openfilegdb"
    geopackage = "geopackage"


class NAIPSelectionMode(str, Enum):
    latest_complete = "latest_complete"
    latest_per_tile = "latest_per_tile"
    year = "year"


class NAIPBands(str, Enum):
    rgb = "rgb"
    rgbnir = "rgbnir"

class ExtractionRequest(BaseModel):
    bounds: BoundingBox
    preview_size: PreviewSize = PreviewSize.balanced
    source: ElevationSource = ElevationSource.usgs_seamless
    noaa_dataset_id: int | None = Field(default=None, ge=1)
    label: str = Field(default="Selected area", min_length=1, max_length=120)

    @model_validator(mode="after")
    def validate_elevation_area(self) -> "ExtractionRequest":
        if (self.source == ElevationSource.noaa) != (self.noaa_dataset_id is not None):
            raise ValueError("Choose a NOAA dataset when using the NOAA elevation source")
        limit = NOAA_DEM_MAX_AREA_KM2 if self.source == ElevationSource.noaa else USGS_MAX_AREA_KM2
        if self.bounds.area_km2() > limit:
            raise ValueError(f"Selected area is too large; choose an area no larger than {limit:,} km²")
        return self


class OSMExtractionRequest(BaseModel):
    bounds: BoundingBox
    label: str = Field(default="Selected area", min_length=1, max_length=120)
    feature_type: str = Field(
        min_length=1,
        max_length=80,
        pattern=r"^[A-Za-z0-9_:.-]+$",
        description="OpenStreetMap tag key, such as building or amenity",
    )
    feature_subtype: str | None = Field(default=None, max_length=120)
    boundary: dict[str, Any] | None = None
    output_format: OSMOutputFormat = OSMOutputFormat.openfilegdb
    target_export_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
    )

    @field_validator("boundary")
    @classmethod
    def validate_boundary_geojson(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if value.get("type") not in {"Polygon", "MultiPolygon"}:
            raise ValueError("Boundary must be a GeoJSON Polygon or MultiPolygon")
        if not isinstance(value.get("coordinates"), list) or not value["coordinates"]:
            raise ValueError("Boundary coordinates are missing")
        return value

    @model_validator(mode="after")
    def validate_rectangle_area(self) -> "OSMExtractionRequest":
        if self.boundary is None and self.bounds.area_km2() > OSM_MAX_RECTANGLE_AREA_KM2:
            raise ValueError(
                "Rectangle selections must be smaller than 2,500 km²; select a named place boundary for a larger administrative area"
            )
        return self


class NAIPExtractionRequest(BaseModel):
    bounds: BoundingBox
    label: str = Field(default="Selected area", min_length=1, max_length=120)
    selection_mode: NAIPSelectionMode = NAIPSelectionMode.latest_complete
    year: int | None = Field(default=None, ge=2003, le=2100)
    bands: NAIPBands = NAIPBands.rgb
    source: ImagerySource = ImagerySource.naip
    noaa_dataset_id: int | None = Field(default=None, ge=1)
    imagery_selection_id: str | None = Field(default=None, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_.-]+$")
    linz_region: str | None = Field(default=None, max_length=40)
    date_start: date | None = None
    date_end: date | None = None
    max_cloud_cover: float = Field(default=20, ge=0, le=100)
    cloud_mask: bool = True

    @model_validator(mode="after")
    def validate_naip_request(self) -> "NAIPExtractionRequest":
        international = self.source in {ImagerySource.linz, ImagerySource.swissimage, ImagerySource.sentinel2}
        if international != (self.imagery_selection_id is not None):
            raise ValueError("Choose a survey, year, or acquisition date for the selected imagery source")
        if international and (self.bands != NAIPBands.rgb or self.year is not None or self.selection_mode != NAIPSelectionMode.latest_complete):
            raise ValueError("International imagery uses its selected survey/date and natural-color RGB output")
        if self.source == ImagerySource.linz and not self.linz_region:
            raise ValueError("Choose a LINZ region")
        if self.source != ImagerySource.linz and self.linz_region is not None:
            raise ValueError("LINZ regions only apply to LINZ imagery")
        if self.source == ImagerySource.sentinel2:
            if not self.date_start or not self.date_end or self.date_start > self.date_end:
                raise ValueError("Choose an ordered Sentinel-2 date range")
            if (self.date_end - self.date_start).days > 366:
                raise ValueError("Sentinel-2 searches must span no more than 366 days")
        elif self.date_start is not None or self.date_end is not None:
            raise ValueError("Date-range filters only apply to Sentinel-2")
        if (self.source == ImagerySource.noaa) != (self.noaa_dataset_id is not None):
            raise ValueError("Choose a NOAA dataset when using the NOAA imagery source")
        if self.source == ImagerySource.noaa and (self.year is not None or self.selection_mode != NAIPSelectionMode.latest_complete):
            raise ValueError("NOAA imagery uses the selected survey dataset; NAIP date modes do not apply")
        if self.bounds.area_km2() > IMAGERY_MAX_AREA_KM2:
            raise ValueError(f"Imagery catalog selections must be no larger than {IMAGERY_MAX_AREA_KM2:,} km²")
        if self.selection_mode == NAIPSelectionMode.year and self.year is None:
            raise ValueError("Choose an acquisition year for the selected NAIP date mode")
        if self.selection_mode != NAIPSelectionMode.year and self.year is not None:
            raise ValueError("An acquisition year can only be used with the year selection mode")
        return self


class BoundaryRecord(BaseModel):
    boundary_source: Literal["osm", "upload", "unknown"] = "unknown"
    boundary_credit: str | None = Field(default=None, max_length=500, pattern=r"^[^\r\n]+$")


class Project(BoundaryRecord):
    label: str = Field(min_length=1, max_length=120)
    bounds: BoundingBox
    boundary: dict[str, Any] | None = None
    workflow: str = Field(pattern="^(osm|elevation|naip)$")
    elevation_source: ElevationSource
    imagery_source: ImagerySource
    terrain_id: str | None = Field(default=None, pattern="^[a-f0-9]{12}$")
    imagery_id: str | None = Field(default=None, pattern="^[a-f0-9]{12}$")
    osm_id: str | None = Field(default=None, pattern="^[a-zA-Z0-9_-]{1,64}$")
    feature_type: str = Field(max_length=80)
    feature_subtype: str = Field(max_length=120)
    output_format: OSMOutputFormat
    preview_size: PreviewSize


class RasterExport(BoundaryRecord):
    epsg: int | None = Field(default=None, ge=1, le=999999)
    boundary: dict[str, Any] | None = None


class JobState(str, Enum):
    queued = "queued"
    downloading = "downloading"
    processing = "processing"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class JobResponse(BaseModel):
    cancel_requested: bool = False
    committing: bool = False
    id: str
    state: JobState
    progress: int = Field(ge=0, le=100)
    message: str
    result: dict[str, Any] | None = None
    error: str | None = None


class PlaceResult(BoundaryRecord):
    name: str
    latitude: float
    longitude: float
    bounds: BoundingBox
    kind: str | None = None
    boundary: dict[str, Any] | None = None
    boundary_area_km2: float | None = None
