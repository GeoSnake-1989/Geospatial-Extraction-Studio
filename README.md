# Geospatial Extraction Studio

## Download the portable Windows app

**[Download Geospatial Extraction Studio Portable 0.4.4](https://github.com/GeoSnake-1989/Geospatial-Extraction-Studio/releases/download/v0.4.4/Geospatial-Extraction-Studio-Portable-0.4.4.zip)** (approximately 125 MB)

Extract the entire ZIP, then run `GeospatialExtractionStudio.exe`. No installer,
Python, Node.js, administrator access, or OpenAI connection is required. The
executable is currently unsigned, so verify the accompanying SHA-256 checksum
if Windows displays an Unknown publisher or SmartScreen warning. See the
[latest release](https://github.com/GeoSnake-1989/Geospatial-Extraction-Studio/releases/latest)
for the checksum, provenance record, and matching source archive.

Geospatial Extraction Studio is the sole maintained application in this workspace. It provides elevation viewing, NAIP aerial-imagery extraction, and OpenStreetMap extraction in one local-first Windows application. A single place search and map define the area of interest, then the user chooses a workflow.

This `Geospatial Extraction Studio` directory is intended to be the root of the
GitHub repository. Do not publish its parent workspace as the repository
root; the parent can contain planning material outside this project's license
and release controls.

## Workspace tools in the development build

Run `start.bat` from this checkout. The portable release linked above predates
these changes. After moving a checkout, reinstall the locked frontend packages
from `frontend` if Windows directory links still point at the old location.

- **Projects & saved areas** stores a named snapshot in the local SQLite database.
  Set the dataset label before saving. Reopening restores the area, active
  dataset references, source choices, preview detail and OSM settings. Recheck
  survey, year and date choices against the current provider catalog. Removing
  a project leaves its datasets in place. Deleting a dataset removes its files
  even if a saved project references it.
- **Library** opens saved terrain, imagery and OSM exports. Open a result to
  restore its rectangle. Use **Load older datasets** to page through history.
- **Expand** fills the window with the shared map. Press Escape to restore the
  split view. On wide screens drag the divider, or focus it and use arrow keys.
  Double-click the divider to reset it.
- **Terrain layers** appears after opening a real DEM. Select saved imagery
  and/or OSM data to overlay the elevation preview. The app aligns a display
  image of up to 1,024 pixels on its longest side to the DEM grid. Vector
  outlines use the first 2,000 preview features. Overlays are for display and
  do not change downloaded rasters. If WebGL 2 is unavailable, use the 2D
  elevation colors and move the pointer to sample the decimated grid. Blank
  cells indicate NoData. The 3D viewer uses the actual raster dimensions for
  newly acquired terrain. Older projected previews without stored dimensions
  use an approximation based on their requested extent.
- **Reproject or clip raster** creates a separate ZIP from the active DEM or
  imagery. Enter a horizontal EPSG code, provide a single WGS84 GeoJSON Polygon
  or MultiPolygon geometry or Feature (up to 5 MB), or combine both. A place
  boundary selected in OSM can also be reused after switching workflows. Raster
  acquisition still uses the rectangle. Clipping masks cells outside the
  polygon. CRS changes use bilinear resampling with a 100 million pixel output
  limit. No vertical transformation is performed. Keep the package's source
  evidence and provider notice with the derived data.
- **Batch queue** snapshots current extraction settings for each added job.
  Configure each job before adding it. **Run queue** starts them in sequence.
  Keep the window open. Unstarted jobs are held only in the tab and pause on
  failure or cancellation. The retry button submits the current form settings.
  **Cancel extraction** stops at the next safe checkpoint, which may be after
  a provider request finishes. Saving a completed dataset cannot be interrupted.
  Interrupted progress checks reconnect automatically.
- NAIP checks export eligibility for the selected year or combination of tiles.
  **Coverage only** means the app could not verify the terms for that selection.
  Choose another year or source, or use **Recheck** to refresh the catalog.

## Combined workflows

### Elevation

- Search U.S. places covered by the USGS 3DEP seamless service.
- Draw rectangles with mouse, pen, or touch; accidental near-zero drags are ignored.
- Choose USGS 3DEP seamless or a NOAA Digital Coast raster DEM survey.
- With NOAA, check survey footprints for the selected rectangle, choose one dataset, and extract at that survey's raster spacing. NOAA coverage is survey-specific and may contain NoData gaps.
- Request bounded float32 GeoTIFF extracts from the USGS 3DEP seamless dynamic service on an adaptive approximately 10-meter grid, capped to the service and local-processing limits.
- Build a bounded derivative for the interactive Three.js terrain viewer.
- Adjust ArcGIS-style vertical exaggeration continuously from a flat `0×` surface through `4×`; `1×` preserves real-world vertical-to-horizontal scale.
- Toggle a translucent sea-level (`0 m`) reference plane and compare it with the terrain-floor elevation; the source vertical datum remains visible so the reference is not mistaken for a datum conversion.
- Inspect CRS, NoData, horizontal units, vertical units, and vertical datum without inventing missing metadata.
- Download one ZIP that expands into a folder containing the DEM GeoTIFF, JSON source evidence, human-readable source documentation, and a dedicated data-license and attribution notice. Individual GeoTIFF downloads are deliberately unavailable so the notice stays with the data.
- Store every DEM in its own acquisition folder with JSON and Markdown source-evidence records, including provider license and attribution fields, and a SHA-256 checksum.

### NAIP aerial imagery

- Search U.S. locations or draw the same rectangle used by the other workflows.
- Query the Microsoft Planetary Computer STAC catalog for USDA National Agriculture Imagery Program (NAIP) acquisitions intersecting the area.
- Default to the newest single acquisition year that completely covers the area, choose a historical complete year, or fill each part from its newest published tile.
- Choose natural-color RGB or four-band RGB plus near-infrared output.
- Enforce a native-resolution pixel limit before reading remote imagery, then write a tiled, compressed AOI GeoTIFF with overviews and a bounded PNG preview.
- Preserve a JSON source-item manifest containing acquisition dates, source asset URLs, resolution, CRS, and selected tile identifiers.
- Store each aerial GeoTIFF, preview, source manifest, and human-readable source-evidence record in its own extraction folder, including provider license and attribution fields and a SHA-256 checksum.
- Download one ZIP that expands into a folder containing the aerial GeoTIFF, JSON source manifest, human-readable source documentation, and a dedicated data-license and attribution notice; reopen or delete completed imagery from local history.

### NOAA aerial imagery and DEMs

- In **Elevation** or **Aerial imagery**, choose **NOAA Digital Coast**, then select a survey that intersects the current rectangle. Changing the rectangle requires choosing a survey again.
- Discover surveys through NOAA's DAV footprints and public STAC catalogs, including Hawaii NAIP imagery and Hawaii lidar DEMs. A footprint intersection does not guarantee complete raster coverage.
- Support 8-bit natural-color RGB and declared RGB plus near-infrared imagery. Other imagery types and lidar point clouds are outside this workflow.
- Preserve native raster windows retrieved with bounded reads under `data/original/`; write AOI mosaics and previews under `data/processed/`. Source windows are geographic subsets of provider files, not full-tile downloads.
- Limit each extract to 100 million output pixels, 256 intersecting tiles, and 400 million total source-window pixels. DEM searches allow up to 10,000 km²; imagery searches allow up to 2,500 km². Native pixel and tile budgets can restrict the actual area further.
- Keep NoData gaps and imagery masks. Convert supported, explicitly declared elevation units to meters for the terrain viewer; reject missing or unsupported elevation units. Preserve declared vertical datums and label missing datums explicitly. No vertical datum conversion is performed.
- Save catalog metadata, original asset URLs, source-window coordinates, licenses, attribution, and processing details with each extract. Use the existing history, preview, ZIP download, and storage controls for NOAA results.
- NOAA acquisition requires internet access but no OpenAI connection or NOAA account.

### International imagery: LINZ, SWISSIMAGE, and Sentinel-2

- In **Imagery**, choose **LINZ**, **SWISSIMAGE**, or **Sentinel-2**. Place search switches to worldwide coverage. Draw a small rectangle around the study area; country-wide searches and native-resolution pixel counts are bounded.
- **LINZ (New Zealand):** choose the region containing the rectangle, then a completed RGB aerial survey whose published extent intersects it. Survey extents can contain gaps. LINZ's public static STAC catalog requires an initial tile-metadata scan, which can take several minutes for a large survey. Metadata is cached for 24 hours under `data/cache/imagery-catalogs/`. Clear request cache to refresh sooner. Each region search supports up to 200 collections; a selected survey supports up to 20,000 tile metadata records.
- **SWISSIMAGE (Switzerland):** choose an acquisition year. Select the finest published EPSG:2056 GeoTIFF variant for each tile. Provider year labels are displayed as years, rather than implying exact January 1 flight dates. Native spacing may vary by tile; the AOI mosaic uses the first selected tile's grid spacing and CRS, with bilinear resampling for other tiles.
- **Sentinel-2 (broad international land coverage):** choose a date range of at most 366 days, a maximum scene cloud percentage, then an acquisition date. Data comes from the public Microsoft Planetary Computer `sentinel-2-l2a` collection. The initial integration exports the provider's 10 m, 8-bit true-color visual product; it does **not** export analytical surface reflectance or NIR bands. **Apply cloud mask** is enabled by default: the scene-classification layer is sampled with nearest-neighbor resampling and masks classes 0, 1, 3, 8, 9, and 10 (invalid pixels, cloud shadows, and clouds/cirrus). Turn it off to retain cloud/shadow imagery while still masking invalid classes 0 and 1 and source NoData. Snow and water remain eligible. This setting applies to the next extraction; saved imagery keeps its original setting, shown beside its preview and recorded in the source manifest, ZIP, and GeoTIFF tags. Changing the mask does not reset the selected date. Scene cloud percentages and tile footprints do not guarantee clear/full coverage inside the rectangle.
- All three initially support **natural-color RGB**. Existing NAIP/NOAA band options remain available for those sources. Acquisition requires internet access, but no provider account, API key, or OpenAI connection.
- Enforce 2,500 km², 100 million output pixels, 400 million source-window pixels (including quality assets), and 256 intersecting source tiles. Paginated catalog searches fail explicitly if the local metadata budget is exceeded; results are never silently truncated.
- Preserve native source windows and quality windows under `data/original/naip/<id>/sources/`; these are subsets of provider tiles, with decoded samples stored losslessly. AOI mosaics, internal validity masks, bounded RGBA previews, and source documentation live under `data/processed/naip/<id>/`. The shared history/storage/API paths retain their legacy `naip` names for compatibility.
- Download a ZIP with the GeoTIFF, source evidence, and attribution/license notice. Records retain unsigned asset URLs, source windows and checksums, acquisition metadata, actual CRS/units/NoData, quality-mask processing, and provider license declarations. swisstopo and Sentinel catalogs may use a `proprietary` label; the accompanying linked provider terms are retained, rather than replacing that declaration with an invented SPDX license.
- Public source documentation: [LINZ imagery archive](https://github.com/linz/imagery), [SWISSIMAGE](https://www.swisstopo.admin.ch/en/orthoimage-swissimage-10), [swisstopo use terms](https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices), [Planetary Computer](https://planetarycomputer.microsoft.com/docs/).

### OpenStreetMap features

- Search worldwide and retain named Polygon/MultiPolygon boundaries, or draw the same rectangle selection used by elevation.
- Choose an OSM tag key and an optional tag value, such as `building` or `amenity=school`.
- Query OSM through OSMnx/Overpass, split mixed geometries into separate feature classes, and write either an OpenFileGDB (`.gdb`) or GeoPackage (`.gpkg`) dataset.
- Create a new OSM dataset or add later tag extractions to any recent dataset in its original format.
- Download one ZIP containing the selected dataset and a required OSM attribution/ODbL notice.
- Reopen completed OSM exports from local history. Expanded datasets retain cumulative layer and extraction history.
- Open the Storage panel to clear reusable request cache or permanently delete individual saved outputs.

## Architecture

```text
React + TypeScript + Leaflet + Three.js
                    |
            one local FastAPI service
          /             |              \
 USGS 3DEP       USDA NAIP / STAC    OSMnx / Overpass
     |                  |              |
 source + preview   AOI GeoTIFF      GDB/GPKG + notice
          \             |             /
                SQLite local history
```

The three processing pipelines remain separate behind the API because their formats, licensing, and metadata rules differ. They share the user-facing search, map, bounding box, job progress, history, and launcher.

## First-time setup on Windows 11

Python 3.12 and Node.js are required.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt

cd ..\frontend
pnpm install
```

This project includes `frontend/.npmrc` for drives that do not support symbolic links.

## Run

Double-click `start.bat`. It starts the one backend and one browser UI, then opens <http://127.0.0.1:5173>. Double-click `stop.bat` when finished.

The development UI reads the launcher's `.ges-backend-port` record and reconnects when that port changes. Startup checks the API through the browser-facing URL, including extraction settings, so an unrelated service on port 8000 cannot be mistaken for a working Studio connection. The frontend stays on port 5173 and fails explicitly if that port cannot be used.

PowerShell users can run:

```powershell
.\start.ps1
.\stop.ps1
```

## Verify

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q

cd ..\frontend
pnpm run build
```

## Storage and metadata rules

- Each bounded USGS 3DEP seamless extract and its JSON/Markdown source evidence are grouped under `data/original/terrain/<dataset-id>/`; source dimensions are independent of the interactive preview setting.
- Elevation derivatives remain under `data/processed/` and are bounded to 128 × 128 cells for display.
- Each NAIP source-item manifest, clipped mosaic, bounded PNG preview, and Markdown source-evidence record is grouped under `data/processed/naip/<imagery-id>/`.
- OSM datasets, notices, and ZIP packages are written under `data/exports/`.
- OSMnx cache files are written under `data/cache/osmnx/`.
- Runtime logs are kept separately under `data/logs/`, so clearing cache is safe while Geospatial Extraction Studio is running.
- SQLite history is stored at `data/app.db`.
- Missing CRS/unit/datum metadata stays explicitly labeled as not declared.
- Do not commit downloaded elevation files, generated NAIP imagery, generated OSM exports, caches, the SQLite database, or build output.

Use the **Storage** button in the top bar to see disk usage. **Clear cache** removes only reusable OSM request responses; it does not remove completed terrain, NAIP, or OSM datasets. Saved terrain, NAIP, and OSM outputs can be deleted individually from the same panel, which also removes their local history entries.

## Service configuration

The defaults are acceptable for modest, directly user-triggered local use. Public OSM services are not reliable or suitable for scaled or commercial deployment. Before that use, configure an appropriate contracted or self-hosted provider. Public OSM and Planetary Computer services have usage policies and no SLA.

Environment variables:

- `NOMINATIM_SEARCH_URL`
- `NOMINATIM_USER_AGENT`
- `NOMINATIM_MIN_INTERVAL_SECONDS` (do not reduce below `1.0` for public Nominatim)
- `OSM_EXTRACTOR_USER_AGENT`
- `OSM_EXTRACTOR_OVERPASS_URLS` (comma-separated)
- `OSM_EXTRACTOR_CACHE_DIR`
- `NAIP_STAC_SEARCH_URL` (optional STAC search endpoint; defaults to the Microsoft Planetary Computer `naip` collection)
- `NAIP_STAC_COLLECTION_URL` (collection metadata endpoint paired with the configured STAC search endpoint; required for license provenance)
- `NAIP_SIGN_URL` (optional asset-signing endpoint paired with the configured STAC catalog)
- `NAIP_MAX_OUTPUT_PIXELS` (default `500000000`; bounds native-resolution output size)
- `GES_BACKEND_PORT` (optional backend port; otherwise the launcher selects an available port from 8000 through 8020)
- `GES_LEGACY_DATA_DIRS` (optional semicolon-separated former application data folders)
- `VITE_OSM_TILE_URL` (optional custom tile template)
- `VITE_OSM_TILE_ATTRIBUTION` (visible provider credit; may contain Leaflet-compatible HTML)
- `VITE_OSM_TILE_LICENSE_URL` (direct HTTPS or HTTP link to the provider's controlling terms)
- `ELEVATION_DATA_DIR`

Custom map tiles are activated only when all three tile variables are set.
Incomplete configuration or a non-HTTP(S) tile/license URL stops application
startup instead of silently displaying unlicensed tiles. The configured credit
and a visible link to the provider's terms are displayed alongside a permanent
OpenStreetMap credit because place search and OSM extraction continue to use
OpenStreetMap data regardless of the tile provider. Confirm the provider's
current logo, token, caching, and usage-policy requirements before configuring
it.

NAIP catalog searches and imagery reads are user-triggered; availability,
throttling, and publication lag are controlled by the configured catalog
provider. The application records asset-, item-, and collection-level license
metadata and refuses extraction when terms are missing, when asset and item
declarations conflict, or when a legacy non-SPDX asset/item value such as
`proprietary` has no same-record license link. “Latest” means the newest
usable acquisition published in that catalog. Both `proj:epsg` and EPSG
identifiers in `proj:code` are supported.

The default Microsoft Planetary Computer NAIP collection declares
`proprietary` without linked terms. For this specific record the app uses
[USDA](https://www.fpacbc.usda.gov/geospatial-services/customer-services) and
[USGS](https://www.usgs.gov/national-map-supporting-themes) public-domain
guidance for USDA NAIP imagery in the contiguous United States and DC.
Every selected tile must match the official collection, state, acquisition
year and Microsoft storage path. The USDA Farm Service Agency must be the
producer and licensor. Older tiles may inherit this from the collection.
Custom endpoints, other regions and separate tile or asset terms are
ineligible for this fallback. The GeoTIFF and ZIP record the original
Microsoft declaration, USDA credit and agency guidance separately.

The public Nominatim implementation is user-triggered, cached, rate-limited to at most one request per second, and provider-switchable without a code change. The map keeps visible provider attribution. Every OSM data export includes a separate attribution notice. The top-bar **Legal notices** link serves the notices bundled with this release.

## Maintenance status

The application source directory is named `Geospatial Extraction Studio`. Published source archives use the filesystem-friendly `Geospatial-Extraction-Studio` form as their top-level directory. This is the only maintained application. The earlier standalone elevation and OSM applications have been consolidated and removed; do not recreate or maintain separate copies of those implementations.

## Deliberate limits

- USGS elevation allows selections up to 6,400 km² and 64 million pixels. Each export remains within the USGS service's 8,000 × 8,000 image limit. Long, narrow selections may use coarser spacing to fit that limit; preview detail remains independent of the source grid.
- NOAA DEM selections allow up to 10,000 km². NOAA imagery and NAIP availability searches allow up to 2,500 km². NOAA outputs are capped at 100 million pixels; NAIP outputs default to 500 million pixels. Pixel budgets apply at the source raster spacing, so a high-resolution survey can reach the pixel cap well before the area cap.
- Manually drawn OSM rectangles retain a 2,500 km² maximum. Named OSM place boundaries retain a 10,000 km² maximum. Larger bulk OSM work needs a regional data extract or an appropriately provisioned provider; the public query limits are not raised.
- The UI loads its extraction budgets from `/api/limits`; validation and provider adapters share the same backend limits. Raster jobs run one at a time, with bounded reads and free-disk checks. The viewer remains limited to 128 × 128 cells.
- USGS 429 responses and 503 responses with `Retry-After` stop the job without immediate retries or fallback requests. NOAA spatial-index rate-limit responses also stop acquisition rather than falling back to another download. NAIP asset authorization uses at most four concurrent requests; an incomplete catalog search fails explicitly rather than producing a partial selection.
- These are local processing budgets, not permission to exceed provider quotas or dataset reuse terms. The published [USGS export limits](https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer) and [Overpass usage guidance](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html) still apply. Dataset license declarations, attribution, CRS, NoData, and vertical metadata continue to accompany outputs.
- “Latest complete” uses one acquisition year covering at least 99.5% of the rectangle. “Newest per tile” can mix acquisition dates and show seams.
- Elevation place search and extraction are U.S.-focused because USGS 3DEP seamless is the only elevation source.
- Public Overpass queries can time out for dense or relation-heavy selections; narrow the area or tag value when this occurs.
- Adding a feature class whose generated layer name already exists is rejected; choose another subtype or create a new OSM dataset.
- In-memory job progress resets on restart; completed elevation, NAIP, and OSM history persists in SQLite.
- Raw LAS/LAZ/COPC point-cloud viewing, user-supplied LiDAR import, polygon clipping, general vertical-datum transformation, and multi-user deployment remain future work. Geospatial Extraction Studio currently consumes the USGS 3DEP seamless DEM rather than storing full raw point clouds.

### Reuse and attribution

Review the source credit and terms displayed with your selection. For NOAA
and LINZ the initial check covers the survey. The app verifies individual
tiles before reading pixels. Missing or conflicting terms keep unverified
data out of new exports. The checks apply to queued jobs as well. A
successful check covers known catalog fields. Read the survey metadata for
additional restrictions, especially before redistributing data.

Studio recognizes NOAA surveys declaring NLPL, LINZ imagery under CC BY
4.0 with a named licensor, official SWISSIMAGE DOP10 and ESA Sentinel-2
L2A products with matching provider evidence. It preserves the raw catalog
values and records supporting terms separately. Keep the ZIP notice and
source evidence with your results. Existing saved data retains its original
records. Check older exports independently before sharing.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for provider terms,
credits, dependency licenses and service policies.

## Saved data credits

Open **Library → License records** to check saved terrain and imagery for
credits, terms and review dates, and OSM archives for attribution notices.
The offline check flags raster records after 90 days or when their review
date differs from the bundled provider review. Rechecking leaves originals
and historical evidence unchanged. Confirm reuse rights before sharing.

For previously reviewed legacy datasets, the checker verifies a separate
`REUSE_REVIEW.json` in the processed dataset folder against the raster
checksum, original source metadata and current provider policy. The Library
labels these reviews as completed after download. ZIP exports include the
supplemental review separately in their provenance and license notice.
Missing or mismatched records require a new review.

Clipped packages identify the boundary separately from the raster. For an
uploaded GeoJSON, enter the credit supplied by its creator. Older boundaries
without a recorded source remain unknown. Active terrain overlays display
their credits even when the layer controls are closed.

## License and source releases

Geospatial Extraction Studio's original source code and documentation are
available under the Apache License 2.0. Downloaded data and generated datasets
retain their respective provider licenses; they are not relicensed under
Apache License 2.0 merely because this application downloaded, processed, or
exported them.

| Material | Governing terms |
| --- | --- |
| Original application source and documentation | Apache License 2.0 |
| Project name and logo files | Project branding, with no copyright claim or copyright license; replace them in public distributions of modified versions. See `ASSET_LICENSES.md`. |
| OpenStreetMap data and derived databases | Open Database License 1.0 and required attribution |
| USGS and USDA source data | Applicable source record, embedded metadata, and provider terms; generally public domain in the United States when authored solely by the U.S. government |
| Hosted APIs, tiles, and catalog services | Provider access and usage policies |
| Software dependencies and native libraries | Their respective package licenses |

See `THIRD_PARTY_NOTICES.md` and the source metadata saved with each dataset for
the controlling terms. Do not describe all application output as Apache-2.0 or
unrestricted.

Publish source releases from a clean checkout. Do not include `.venv`,
`node_modules`, `.pnpm-store`, package caches, `frontend/dist`, generated elevation, NAIP, or OSM
data, `data/app.db`, runtime logs, temporary files, or PDFs. Retain `LICENSE`,
`NOTICE`, `THIRD_PARTY_NOTICES.md`, `CONTENT_PROVENANCE.md`,
`ASSET_LICENSES.md`, `backend/requirements.lock.txt`, and
`frontend/pnpm-lock.yaml`. This repository is owner-maintained and does not
accept external contributions, issues, or pull requests.

Before the first GitHub publication, initialize the repository locally and
review both the proposed source files and ignored files:

```powershell
git init -b main
git status --short
git status --short --ignored
```

Only stage reviewed source files. Do not use GitHub's browser upload to copy the
working folder wholesale. Before distributing a bundled executable or
installer, perform a separate dependency-license review and preserve the
license directories and notices for every included binary and native library.

## Windows binary installer

The installer build is intentionally separate from the source-archive build. It creates a PyInstaller **onedir** application in which native libraries remain separate files, then wraps that directory in a per-user NSIS installer. The installed FastAPI process serves the production frontend itself; end users do not need Python, Node.js, Vite, or an OpenAI connection.

### Portable Windows ZIP

The portable release contains the same audited PyInstaller **onedir** application without an installer. Extract the entire ZIP, keep the executable beside its `_internal` folder, and run `GeospatialExtractionStudio.exe`. No administrator access, Python, Node.js, or OpenAI connection is required. Writable datasets remain under `%LOCALAPPDATA%\Geospatial Extraction Studio\data`, so replacing the extracted application folder does not delete saved work.

Build a clean, tagged portable release with:

```powershell
.\packaging\build-portable.ps1
```

The script reuses the installer pipeline's dependency, license, native-library, frozen-binary, and health checks; creates a matching source archive; verifies the ZIP after extraction; and writes adjacent SHA-256 and provenance files. It refuses a dirty tree, a missing release tag, stale output files, or an unapproved native redistribution host. Portable releases are unsigned unless a separate Authenticode signing process is supplied, so Windows may display an Unknown publisher or SmartScreen warning.

```powershell
.\packaging\build-installer.ps1
```

A publication build is fail-closed. It will not write an installer to `release/` while any bundled native library is unmatched in `packaging/native-components.json` or lacks an `approved` status backed by hash-pinned evidence for the exact wheel build. The generated license bundle records every DLL's SHA-256 digest and wheel origin and includes `NATIVE_REVIEW_SUMMARY.md`. The engineering override exists only for smoke testing and writes under `build/installer/`, never the release directory:

```powershell
.\packaging\build-installer.ps1 -EngineeringBuild -SkipNsis
```

The current pinned build passes this native evidence gate for all 73 DLLs.
Publication no longer uses whichever Python happens to be installed. It
downloads the immutable Astral `python-build-standalone` 20260303 archive for
CPython 3.12.13, verifies the archive and combined-license SHA-256 values in
`packaging/runtime-components.json`, freshly extracts it, and builds from a
virtual environment tied to that exact runtime. After PyInstaller completes,
`packaging/audit_frozen_binary.py` inventories every `.exe`, `.dll`, and `.pyd`
and every pure-Python module in the finished application. It independently
matches the executable's code sections to a hash-pinned PyInstaller bootloader,
compares its embedded archives with the controlled build artifacts, and maps
each PYZ module to the verified runtime archive, application source, or an
approved distribution whose source hash matches its installed `RECORD`.
Setuptools is excluded because it is not a runtime dependency. An unrecognized
native file or Python module, a missing pinned runtime DLL, or changed executable
or archive content blocks smoke testing and publication. The installed legal
bundle includes the native, pure-Python, and executable-provenance inventories,
runtime policy and notices, and exact PyInstaller licenses.

The frontend legal step derives the complete production dependency graph from
the pnpm lock/install state and compares it with
`packaging/frontend-components.json`. Package versions, declared licenses, and
license-file hashes must match. The final frozen-app audit verifies those copied
files and ships `FRONTEND_BUNDLE_INVENTORY.json` with the installed legal bundle.
All 38 pinned Python runtime packages must also match approved canonical license
classifications and exact license-file hashes in `packaging/python-components.json`.
Certifi's exact MPL-2.0 source distribution is retained, hash-verified, and
included with recipient-facing source-availability instructions.
Corresponding source and pinned build recipes for the LGPL/MPL components are
included in the generated license bundle. Microsoft webpages are linked rather
than redistributed. Microsoft runtime approval is accepted only on the exact
Visual Studio 2022 release host recorded by policy, with its installed REDIST
pointer digest verified and its open-source-project entitlement record present.

Installed program files live under `%LOCALAPPDATA%\Programs\Geospatial Extraction Studio`. Writable datasets, the SQLite database, caches, logs, and exports live under `%LOCALAPPDATA%\Geospatial Extraction Studio\data` and remain after uninstall. See `packaging/README.md` for the release gates and signing requirement.
On Windows, create the filtered source archive with:

```powershell
.\package-source.ps1 -Destination ..\Geospatial-Extraction-Studio-source-0.5.0.zip
```

The script refuses to overwrite an existing archive, verifies every native
notice and corresponding-source artifact referenced by the evidence registry,
and writes a `.sha256` checksum beside the archive.
