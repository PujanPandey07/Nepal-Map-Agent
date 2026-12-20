# scripts/refresh_osm.ps1
# Automates monthly refresh of OpenStreetMap data for Nepal PostGIS.
#
# Steps executed:
#   a. Download new nepal-latest.osm.pbf into data/ (to a .part file first),
#      verify it against Geofabrik's .md5 checksum, keep the previous file as
#      nepal-latest.osm.pbf.prev; then check there is enough free disk space
#   b. Create temporary database nepal_osm_next with PostGIS & hstore
#   c. Run osm2pgsql import (--slim --latlong --hstore) into nepal_osm_next
#   d. Sanity check: row count within range of old database, Chhatradev sanity;
#      then build derived tables (trek_routes) in the NEW database and check them
#   e. Swap: stop geo-data, rename nepal_osm -> nepal_osm_old_<timestamp>,
#      nepal_osm_next -> nepal_osm (rolled back if the second rename fails),
#      then recreate geo-data.  geo-data is DOWN for the few seconds this takes.
#   f. Keep only the newest nepal_osm_old_* database for rollback
#
# Every native command (docker, psql, curl) has its exit code checked:
# $ErrorActionPreference = "Stop" does NOT cover failing native commands.
#
# For logging (and for the scheduled task) run it through run_refresh.ps1,
# which writes everything to logs\refresh_<date>.log.
# To undo a bad refresh: rollback_osm.ps1.

param(
    [string]$DownloadUrl = "https://download.geofabrik.de/asia/nepal-latest.osm.pbf",
    [switch]$SkipDownload = $false,
    [string]$TargetDb = "nepal_osm_next",
    [switch]$TestOnly = $false,
    # LiveDb parameter allows testing rename swap on scratch databases without touching live nepal_osm
    [string]$LiveDb = "",
    # osm2pgsql image pinned by digest: exactly the version that was tested.
    # Change this deliberately (pull, run -TestOnly, then update the digest).
    [string]$Osm2pgsqlImage = "iboates/osm2pgsql@sha256:6d15666f9a456b1d4d68832df568ef66c3f8511608bb2bbbc4371d4f9e78d655",
    # Extra free space (GB) to require on top of the estimate; 0 = estimate only
    [int]$ExtraFreeGB = 2
)

$ErrorActionPreference = "Stop"

if (-not $SkipDownload -and -not ($DownloadUrl -match "^https?://")) {
    throw "Security validation failed: Download URL must start with http:// or https://"
}
if ($TargetDb -notmatch "^[A-Za-z0-9_]+$") {
    throw "TargetDb must contain only letters, digits and underscores"
}

# Paths
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$DataDir = Join-Path $ProjectRoot "data"
$EnvFile = Join-Path $ProjectRoot ".env"

if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}

# Read DB credentials from .env
$DbUser = "map-osm"
$DbPassword = ""
$EnvDbName = "nepal_osm"

if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#")) {
            $parts = $line.Split("=", 2)
            if ($parts.Count -eq 2) {
                $key = $parts[0].Trim()
                $val = $parts[1].Trim()
                if ($key -eq "POSTGRES_USER" -or $key -eq "DB_USER") { $DbUser = $val }
                if ($key -eq "POSTGRES_PASSWORD" -or $key -eq "DB_PASSWORD") { $DbPassword = $val }
                if ($key -eq "POSTGRES_DB" -or $key -eq "DB_NAME") { $EnvDbName = $val }
            }
        }
    }
}

# LiveDb defaults to the database name from .env if not explicitly passed.
# This enables testing the sanity checks and swap logic against scratch databases
# (e.g. -LiveDb nepal_osm_refresh_test) while keeping the live database safe.
if ([string]::IsNullOrWhiteSpace($LiveDb)) {
    $LiveDb = $EnvDbName
}
$DbName = $LiveDb

if ($DbName -notmatch "^[A-Za-z0-9_]+$") {
    throw "LiveDb must contain only letters, digits and underscores"
}

# Step 2 runs DROP DATABASE on $TargetDb.  Make sure it can never be the live
# database, one of its backups, or one of PostgreSQL's own databases.
$ProtectedDbs = @($DbName, "postgres", "template0", "template1", "template_postgis")
if ($ProtectedDbs -contains $TargetDb -or $TargetDb -like "${DbName}_old_*" -or $TargetDb -like "${DbName}_failed_*") {
    throw "Refusing to run: TargetDb '$TargetDb' is a protected database (it would be dropped in step 2)."
}

# --- helpers --------------------------------------------------------------------

function Assert-LastExit([string]$What) {
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed (exit code $LASTEXITCODE)"
    }
}

# Run one SQL statement through psql inside the postgis container.
# Throws on a non-zero exit code; returns trimmed output (use -t -A: bare values).
function Invoke-Psql([string]$Db, [string]$Sql) {
    $out = docker exec nepal-postgis psql -U $DbUser -d $Db -v ON_ERROR_STOP=1 -t -A -c $Sql
    Assert-LastExit "psql on database '$Db'"
    return (($out | Out-String).Trim())
}

function Get-PsqlCount([string]$Db, [string]$Sql) {
    $raw = Invoke-Psql $Db $Sql
    $n = 0
    if (-not [int]::TryParse($raw, [ref]$n)) {
        throw "Expected a number from psql on '$Db' but got: '$raw'"
    }
    return $n
}

# Like Get-PsqlCount but for big numbers (database sizes in bytes overflow [int]).
function Get-PsqlInt64([string]$Db, [string]$Sql) {
    $raw = Invoke-Psql $Db $Sql
    $n = [int64]0
    if (-not [int64]::TryParse($raw, [ref]$n)) {
        throw "Expected a number from psql on '$Db' but got: '$raw'"
    }
    return $n
}

function Test-GeoDataContainer {
    $names = docker ps -a --filter "name=^nepal-geo-data$" --format "{{.Names}}"
    return [bool]$names
}

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  Nepal OSM Data Refresh: database swap (brief downtime)  " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# --- Step a: Download latest PBF ------------------------------------------------
$PbfFile = Join-Path $DataDir "nepal-latest.osm.pbf"
if (-not $SkipDownload) {
    Write-Host "`n[1/6] Downloading latest Nepal OSM PBF..." -ForegroundColor Yellow
    Write-Host "Source: $DownloadUrl"
    Write-Host "Destination: $PbfFile"
    # Download to a temp file; --fail makes HTTP errors (404, 500) a non-zero
    # exit code instead of saving an error page as the PBF;
    # --no-progress-meter keeps the log short (errors still show).
    $PbfTmp = "$PbfFile.part"
    curl.exe -L --fail --no-progress-meter -o $PbfTmp $DownloadUrl
    if ($LASTEXITCODE -ne 0) {
        Remove-Item $PbfTmp -ErrorAction SilentlyContinue
        throw "Failed to download $DownloadUrl (curl exit code $LASTEXITCODE)"
    }

    # Verify the download against the checksum Geofabrik publishes next to
    # every file (<url>.md5, content: "<md5>  <filename>").  This catches
    # truncated or corrupted downloads.  No checksum -> no import (fail closed).
    $Md5Tmp = "$PbfTmp.md5"
    curl.exe -L --fail -s -o $Md5Tmp "$DownloadUrl.md5"
    if ($LASTEXITCODE -ne 0) {
        Remove-Item $PbfTmp, $Md5Tmp -ErrorAction SilentlyContinue
        throw "Failed to download checksum $DownloadUrl.md5 (curl exit code $LASTEXITCODE)"
    }
    $expectedMd5 = ((Get-Content $Md5Tmp -Raw).Trim() -split "\s+")[0].ToLower()
    Remove-Item $Md5Tmp -ErrorAction SilentlyContinue
    if ($expectedMd5 -notmatch "^[0-9a-f]{32}$") {
        Remove-Item $PbfTmp -ErrorAction SilentlyContinue
        throw "Checksum file did not contain an MD5 hash (got '$expectedMd5')"
    }
    $actualMd5 = (Get-FileHash -Algorithm MD5 -Path $PbfTmp).Hash.ToLower()
    if ($actualMd5 -ne $expectedMd5) {
        Remove-Item $PbfTmp -ErrorAction SilentlyContinue
        throw "Checksum mismatch: expected $expectedMd5, got $actualMd5. Download discarded."
    }
    Write-Host "Checksum OK (MD5 $actualMd5)" -ForegroundColor Green

    # Keep the previous file until next time, so an older version can always
    # be re-imported.  Only one .prev is kept.
    if (Test-Path $PbfFile) {
        Move-Item -Force $PbfFile "$PbfFile.prev"
        Write-Host "Previous file kept as $PbfFile.prev"
    }
    Move-Item -Force $PbfTmp $PbfFile
} else {
    if (-not (Test-Path $PbfFile)) {
        $existing = Get-ChildItem -Path $DataDir -Filter "*.osm.pbf" | Select-Object -First 1
        if ($existing) {
            $PbfFile = $existing.FullName
        }
    }
    Write-Host "`n[1/6] Skipping download as requested. Using existing: $PbfFile" -ForegroundColor Yellow
}

if (-not (Test-Path $PbfFile)) {
    throw "PBF file not found at $PbfFile"
}

$PbfFileName = Split-Path -Leaf $PbfFile

# --- Free disk space check ------------------------------------------------------
# The import needs room for a second full database plus osm2pgsql's temporary
# tables (dropped at the end), so we require about 2x the live database size.
# Two places are checked, and the smaller one decides:
#   - inside the postgis container: the filesystem holding PostgreSQL's data
#   - on Windows: the drive holding Docker Desktop's disk image (by default
#     under %LOCALAPPDATA%), because that file grows on the real drive.
Write-Host "`nChecking free disk space..." -ForegroundColor Yellow
$liveBytes = [int64]0
try {
    $liveBytes = Get-PsqlInt64 "postgres" "SELECT pg_database_size('$DbName');"
} catch {
    Write-Warning "Could not read the size of '$DbName'; assuming 4 GB."
    $liveBytes = [int64]4GB
}
$neededBytes = [int64]($liveBytes * 2) + ([int64]$ExtraFreeGB * 1GB)

$pgDataDir = Invoke-Psql "postgres" "SHOW data_directory;"
$dfOut = docker exec nepal-postgis df -Pk $pgDataDir
Assert-LastExit "df inside nepal-postgis"
$containerFree = [int64](((($dfOut | Select-Object -Last 1) -split "\s+")[3])) * 1KB

$freeBytes = $containerFree
if ($env:LOCALAPPDATA) {
    $hostDrive = Get-PSDrive -Name $env:LOCALAPPDATA.Substring(0, 1) -ErrorAction SilentlyContinue
    if ($hostDrive -and $hostDrive.Free -lt $freeBytes) { $freeBytes = [int64]$hostDrive.Free }
}

$fmt = { param($b) "{0:N1} GB" -f ($b / 1GB) }
Write-Host ("Live database: {0}; needed: {1}; free: {2}" -f (& $fmt $liveBytes), (& $fmt $neededBytes), (& $fmt $freeBytes))
if ($freeBytes -lt $neededBytes) {
    throw ("Not enough free disk space: need {0}, have {1}. Free some space (e.g. drop old databases) and retry." -f (& $fmt $neededBytes), (& $fmt $freeBytes))
}

# --- Step b: Create temporary database $TargetDb --------------------------------
Write-Host "`n[2/6] Preparing $TargetDb database..." -ForegroundColor Yellow

$null = Invoke-Psql "postgres" "DROP DATABASE IF EXISTS $TargetDb;"
$null = Invoke-Psql "postgres" "CREATE DATABASE $TargetDb;"
$null = Invoke-Psql $TargetDb "CREATE EXTENSION IF NOT EXISTS postgis;"
$null = Invoke-Psql $TargetDb "CREATE EXTENSION IF NOT EXISTS hstore;"

# --- Step c: Run osm2pgsql import into $TargetDb --------------------------------
Write-Host "`n[3/6] Running osm2pgsql import into $TargetDb..." -ForegroundColor Yellow
Write-Host "Image: $Osm2pgsqlImage"

# The compose project is named "nepal-map-agent" (see docker-compose.yml), so
# the network name does not depend on the folder name.
# Flags match manual import: --create, --slim, --drop (clean temp tables), --hstore-all, --latlong, --cache 1000
# --log-progress=false: no live progress counter (it becomes hundreds of lines
# in the log file); the summary lines with counts and timings are still printed.
docker run --rm `
    --network nepal-map-agent_default `
    -v "${DataDir}:/data" `
    -e PGPASSWORD=$DbPassword `
    $Osm2pgsqlImage `
    --create --slim --drop --hstore-all --latlong --cache 1000 --log-progress=false `
    -H nepal-postgis -P 5432 -U $DbUser -d $TargetDb `
    "/data/$PbfFileName"

if ($LASTEXITCODE -ne 0) {
    throw "osm2pgsql import failed with exit code $LASTEXITCODE"
}

# --- Step d: Sanity checks ------------------------------------------------------
Write-Host "`n[4/6] Running sanity checks on imported data..." -ForegroundColor Yellow

$newPointCount = Get-PsqlCount $TargetDb "SELECT count(*) FROM planet_osm_point;"
Write-Host "New DB point count: $newPointCount"

$oldPointCount = $null
try {
    $oldPointCount = Get-PsqlCount $DbName "SELECT count(*) FROM planet_osm_point;"
} catch {
    Write-Warning "Could not read the existing '$DbName' database ($($_.Exception.Message)); skipping the row-count comparison."
}

if ($null -ne $oldPointCount) {
    Write-Host "Old DB point count: $oldPointCount"
    $minExpected = [int]($oldPointCount * 0.85)
    $maxExpected = [int]($oldPointCount * 1.25)
    if ($newPointCount -lt $minExpected -or $newPointCount -gt $maxExpected) {
        throw "Sanity check failed: new row count ($newPointCount) differs by > 15-25% from old ($oldPointCount). Expected between $minExpected and $maxExpected."
    }
}

# Chhatradev check in new DB (bounding-box prefilter so the spatial index is used)
$chhatradevCount = Get-PsqlCount $TargetDb @"
SELECT count(*) FROM planet_osm_point
WHERE way && ST_MakeEnvelope(83.10, 27.90, 83.34, 28.09, 4326)
  AND ST_DWithin(way::geography, ST_SetSRID(ST_MakePoint(83.2253,27.9954),4326)::geography, 10000)
  AND (amenity IS NOT NULL OR (tags->'healthcare') IS NOT NULL);
"@
Write-Host "Chhatradev 10km amenities count in new DB: $chhatradevCount"

if ($chhatradevCount -lt 50) {
    throw "Sanity check failed: Chhatradev returned only $chhatradevCount amenities (expected >= 50)."
}

Write-Host "Sanity checks PASSED!" -ForegroundColor Green

# --- Step d2: Derived tables ----------------------------------------------------
# Tables we build ourselves from the imported OSM data (not made by osm2pgsql).
# They are built in the NEW database before the swap, so geo-data finds them
# the moment it restarts, and a failure here stops the refresh while the live
# database is still untouched.
Write-Host "`n[4/6] Building derived tables in $TargetDb..." -ForegroundColor Yellow

$TrekRoutesSql = Join-Path $ProjectRoot "services\geo-data\sql\trek_routes.sql"
if (-not (Test-Path $TrekRoutesSql)) {
    throw "Missing $TrekRoutesSql (needed to build the trek_routes table)"
}
docker cp "$TrekRoutesSql" nepal-postgis:/tmp/trek_routes.sql
Assert-LastExit "docker cp trek_routes.sql"
docker exec nepal-postgis psql -U $DbUser -d $TargetDb -v ON_ERROR_STOP=1 -q -f /tmp/trek_routes.sql
Assert-LastExit "building trek_routes in $TargetDb"

$newRouteCount = Get-PsqlCount $TargetDb "SELECT count(*) FROM trek_routes;"
Write-Host "New DB trek_routes: $newRouteCount"

$oldRouteCount = $null
try {
    $oldRouteCount = Get-PsqlCount $DbName "SELECT count(*) FROM trek_routes;"
} catch {
    Write-Warning "Could not read trek_routes from '$DbName' (not built there yet?); skipping the route-count comparison."
}

if ($null -ne $oldRouteCount -and $oldRouteCount -gt 0) {
    Write-Host "Old DB trek_routes: $oldRouteCount"
    $minRoutes = [int]($oldRouteCount * 0.80)
    if ($newRouteCount -lt $minRoutes) {
        throw "Sanity check failed: trek_routes dropped from $oldRouteCount to $newRouteCount (expected at least $minRoutes)."
    }
} elseif ($newRouteCount -lt 1) {
    throw "Sanity check failed: trek_routes is empty in $TargetDb."
}

Write-Host "Derived tables OK!" -ForegroundColor Green

if ($TestOnly) {
    Write-Host "`n[5/6] TestOnly mode enabled: skipping database swap. Active database '$DbName' was left completely untouched." -ForegroundColor Green
    Write-Host "`n[6/6] Scratch database '$TargetDb' successfully tested and verified!" -ForegroundColor Green
    return
}

# --- Step e: Database swap ------------------------------------------------------
$Stamp = (Get-Date).ToString("yyyyMMddHHmmss")
$OldDb = "${DbName}_old_$Stamp"
Write-Host "`n[5/6] Swapping databases ($DbName -> $OldDb, $TargetDb -> $DbName)..." -ForegroundColor Yellow

$hadContainer = Test-GeoDataContainer
if ($hadContainer) {
    docker stop nepal-geo-data
    Assert-LastExit "docker stop nepal-geo-data"
}

$swapped = $false
try {
    # Terminate remaining connections so the renames are allowed.
    $null = Invoke-Psql "postgres" "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('$DbName', '$TargetDb') AND pid <> pg_backend_pid();"

    # No DROP before the swap: the current database is renamed to a timestamped
    # backup, so a failure here can never leave you without a database.
    $null = Invoke-Psql "postgres" "ALTER DATABASE $DbName RENAME TO $OldDb;"
    try {
        $null = Invoke-Psql "postgres" "ALTER DATABASE $TargetDb RENAME TO $DbName;"
        $swapped = $true
    } catch {
        Write-Warning "Second rename failed; rolling the first rename back."
        $null = Invoke-Psql "postgres" "ALTER DATABASE $OldDb RENAME TO $DbName;"
        throw
    }
} catch {
    if ($hadContainer) {
        Write-Warning "Swap failed; restarting geo-data against the previous database."
        docker start nepal-geo-data | Out-Null
    }
    throw
}

# Update DATA_AS_OF in .env
$Today = (Get-Date).ToString("yyyy-MM-dd")
if (Test-Path $EnvFile) {
    $envContent = Get-Content $EnvFile
    $newEnv = @()
    $found = $false
    foreach ($line in $envContent) {
        if ($line -match "^DATA_AS_OF=") {
            $newEnv += "DATA_AS_OF=$Today"
            $found = $true
        } else {
            $newEnv += $line
        }
    }
    if (-not $found) {
        $newEnv += "DATA_AS_OF=$Today"
    }
    Set-Content -Path $EnvFile -Value $newEnv
    Write-Host "Updated DATA_AS_OF=$Today in .env"
}

# Recreate (not just start) geo-data so it picks up the new DATA_AS_OF from .env.
if ($hadContainer) {
    docker compose --project-directory $ProjectRoot up -d --no-deps --force-recreate geo-data
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "docker compose recreate failed; starting the existing container instead."
        docker start nepal-geo-data | Out-Null
        Assert-LastExit "docker start nepal-geo-data"
    }
}

# Keep only the newest backup database.
$oldDbs = Invoke-Psql "postgres" "SELECT datname FROM pg_database WHERE datname LIKE '${DbName}\_old\_%' ORDER BY datname DESC OFFSET 1;"
foreach ($db in ($oldDbs -split "`r?`n" | Where-Object { $_ -match "^[A-Za-z0-9_]+$" })) {
    Write-Host "Dropping older backup database $db"
    $null = Invoke-Psql "postgres" "DROP DATABASE IF EXISTS $db;"
}

# --- Step f: Wrap up ------------------------------------------------------------
Write-Host "`n[6/6] Refresh complete!" -ForegroundColor Green
Write-Host "$DbName has been refreshed with new data as of $Today." -ForegroundColor Green
Write-Host "$OldDb has been preserved for rollback." -ForegroundColor Cyan
Write-Host "To drop it after validating: docker exec nepal-postgis psql -U $DbUser -d postgres -c 'DROP DATABASE $OldDb;'" -ForegroundColor Gray