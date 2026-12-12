param(
    [string]$ProjectRoot = (Split-Path -Parent $PSScriptRoot),
    [string[]]$Copies = @()
)

$ErrorActionPreference = 'Stop'
$documents = @('LICENSE','NOTICE','ASSET_LICENSES.md','CONTENT_PROVENANCE.md','THIRD_PARTY_NOTICES.md')
foreach ($name in $documents) {
    $original = Join-Path $ProjectRoot $name
    if ((Get-Item -LiteralPath $original).Length -eq 0) { throw "Empty release document $name" }
    $expected = (Get-FileHash -LiteralPath $original -Algorithm SHA256).Hash
    foreach ($copy in $Copies) {
        $path = Join-Path $copy $name
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $expected) {
            throw "Release document differs from project copy at $path"
        }
    }
}
$notices = Get-Content -LiteralPath (Join-Path $ProjectRoot 'THIRD_PARTY_NOTICES.md') -Raw -Encoding UTF8
$sections = @{
    'Map data and services' = @('Open Database License 1.0', 'https://www.openstreetmap.org/copyright', 'https://operations.osmfoundation.org/policies/tiles/', 'https://operations.osmfoundation.org/policies/nominatim/')
    'NAIP imagery data and hosted access' = @('without a linked license', 'https://www.fpacbc.usda.gov/geospatial-services/customer-services', 'https://www.usgs.gov/national-map-supporting-themes', 'https://planetarycomputer.microsoft.com/terms')
    'NOAA Digital Coast imagery and elevation' = @('https://coast.noaa.gov/digitalcoast/data/', 'https://spdx.org/licenses/NLPL.html')
    'LINZ aerial imagery' = @('licensor','https://creativecommons.org/licenses/by/4.0/', 'https://www.linz.govt.nz/products-services/data/licensing-and-using-data/attributing-elevation-or-aerial-imagery-data')
    'swisstopo SWISSIMAGE' = @('Federal Office of Topography swisstopo','https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices')
    'Copernicus Sentinel-2' = @('Contains modified Copernicus Sentinel data','https://dataspace.copernicus.eu/terms-and-conditions')
    'Elevation data' = @('3DEP', 'https://www.usgs.gov/faqs/what-are-terms-uselicensing-map-services-and-data-national-map')
}
foreach ($title in $sections.Keys) {
    $pattern = '(?ms)^## ' + [regex]::Escape($title) + '\r?\n(.*?)(?=^## |\z)'
    $body = [regex]::Match($notices, $pattern).Groups[1].Value -replace '\s+', ' '
    foreach ($term in $sections[$title]) {
        if (-not $body.Contains($term)) { throw "Missing provider notice in $title - $term" }
    }
}
$policy = Get-Content -LiteralPath (Join-Path $ProjectRoot 'backend\app\providers\reuse.py') -Raw -Encoding UTF8
if ($policy -notmatch 'REVIEW_DATE = "(\d{4}-\d{2}-\d{2})"' -or
    -not $notices.Contains("Provider terms reviewed $($Matches[1])")) {
    throw 'Provider review dates are missing or differ.'
}
Write-Output "Verified $($sections.Count) provider notices and $($documents.Count) legal documents across $($Copies.Count) staged copies."
