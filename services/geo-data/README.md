# geo-data microservice

Microservice providing grounded administrative geography, disaster-relevant amenity queries and trek / hiking routes for Nepal. Backed by a local **PostGIS** database (OpenStreetMap data) and **tlf-geo** administrative boundaries.

Part of [nepal-map-agent](../../README.md): the assistants and the future map frontend get all their geography from this service.

---

## 1. Architecture & Design Rules

- **Microservices Boundary**: Standalone service; owns its database. All external access is through HTTP endpoints. No other service gets database credentials.
- **Local PostGIS**: Replaces the slow and rate-limited public Overpass API with indexed spatial queries (bounding-box prefilter + GiST index).
- **"Unknown ≠ None" Principle**: Missing OSM tags (e.g. `beds=`, `ward=`) surface as `null`/`unknown` with grounding warnings, never assumed zero or nonexistent. Every data endpoint returns a `data_warning` that must be shown to users.
- **Multi-tier Resolver**:
  1. _Curated_: ~50 famous landmarks (EBC, ABC, Boudhanath, etc.)
  2. _Administrative_: 77 districts, 753 local levels (tlf-geo offline boundaries)
  3. _Nominatim_: Fallback geocoder with disaster-aware category reranking (max 1 request/s)
- **Derived tables**: Tables we build ourselves from the imported OSM data (currently `trek_routes`) are SQL files in `sql/`, rebuilt automatically on every monthly refresh before the database swap.
- **Geography only**: geo-data answers _what is where_. Trek itineraries, permits, costs and seasons belong to the tourism service, which links to OSM routes by `relation_id`.
- **Code layout**: database code (`*_client.py`) is separate from HTTP code (`main.py`) and response shapes (`models.py`).

---

## 2. Prerequisites

- **Docker Desktop** (running on Windows)
- **Python 3.11+** (for local development)
- **PowerShell 7+** or standard Windows PowerShell

---

## 3. Starting the Database

From the repository root (`nepal-map-agent/`):

```powershell
# Start the PostGIS container
docker compose up -d postgis
```

PostGIS runs on:

- **Host**: `localhost:5433` (mapped from container `5432` to avoid conflicting with existing Postgres instances)
- **Inside Docker network**: `nepal-postgis:5432`
- **Database**: `nepal_osm`
- **User**: `map-osm`

The data lives in the `osm_pgdata` Docker volume, so restarting containers does **not** require a re-import. (`docker compose down -v` deletes the volume, and with it all data.)

---

## 4. First-Time Import of OpenStreetMap Data

After the first import, the monthly refresh (section 7) does all of this automatically.

Download the latest Nepal PBF extract from Geofabrik:

```powershell
curl.exe -L -o data/nepal-latest.osm.pbf https://download.geofabrik.de/asia/nepal-latest.osm.pbf
```

Enable the extensions osm2pgsql needs (the PostGIS image does not create `hstore` for you):

```powershell
docker exec nepal-postgis psql -U map-osm -d nepal_osm -c "CREATE EXTENSION IF NOT EXISTS postgis; CREATE EXTENSION IF NOT EXISTS hstore;"
```

Import into PostGIS using the osm2pgsql container, pinned to the tested image digest (the same one `scripts/refresh_osm.ps1` uses):

```powershell
docker run --rm `
    --network nepal-map-agent_default `
    -v "${PWD}\data:/data" `
    -e PGPASSWORD=$env:POSTGRES_PASSWORD `
    iboates/osm2pgsql@sha256:6d15666f9a456b1d4d68832df568ef66c3f8511608bb2bbbc4371d4f9e78d655 `
    --create --slim --drop --hstore-all --latlong --cache 1000 `
    -H nepal-postgis -P 5432 -U map-osm -d nepal_osm `
    /data/nepal-latest.osm.pbf
```

_Flags explained:_

- `--create` (`-c`): Create/overwrite tables
- `--slim` (`-s`): Slim mode required to parse nodes, ways, and relations from PBF
- `--drop`: Drop temporary slim tables (planet_osm_nodes/ways/rels) after import; cuts database size by ~40-50% since monthly swap imports do not need differential updates
- `--hstore-all`: Put all OSM tags into the `tags` hstore column (not just non-standard overflow tags), ensuring full access to all metadata
- `--latlong` (`-l`): Store geometries directly in EPSG:4326 (WGS84 lat/lon)
- `--cache 1000`: Allocate 1,000 MB RAM for node caching during import to speed up processing

> [!NOTE]
> osm2pgsql 2.x prints `The pgsql (default) output is deprecated`. The pinned image keeps working; moving to osm2pgsql's "flex" output is a future task.

Then build the derived tables (needed for `/routes`):

```powershell
docker cp services\geo-data\sql\trek_routes.sql nepal-postgis:/tmp/trek_routes.sql
docker exec nepal-postgis psql -U map-osm -d nepal_osm -v ON_ERROR_STOP=1 -f /tmp/trek_routes.sql
```

It prints a short report (about 134 routes for Nepal) and is safe to run again at any time.

---

## 5. Running the Service

### Option A: Local Virtual Environment (Fast dev loop)

```powershell
cd services/geo-data
.\mapenv\Scripts\Activate.ps1
uvicorn app.main:app --reload --port 8001
```

_Note on Windows_: The service automatically configures `WindowsSelectorEventLoopPolicy` for `psycopg` async compatibility.

### Option B: Docker Compose

```powershell
# Starts PostGIS and geo-data together
docker compose up --build -d
```

Service is available at `http://localhost:8001`. Interactive OpenAPI docs are at `http://localhost:8001/docs`.

After changing code, rebuild the image: `docker compose up -d --build geo-data`.

---

## 6. Running Tests

```powershell
cd services/geo-data
.\mapenv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\mapenv\Scripts\python.exe -m pytest tests/ -v
```

| File                                                 | Covers                                                                                      |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `tests/test_geo_data.py`                             | amenity utils, resolver, `/health`, `/resolve`, `/profile`, `/amenities`, `/amenities/area` |
| `tests/test_routes.py`                               | `routes_client` helpers, `/routes`, `/routes/{relation_id}`                                 |
| `tests/test_config.py`, `tests/test_review_fixes.py` | configuration and regression fixes                                                          |

- **Unit and endpoint tests** run completely offline: database and resolver calls are replaced with mocks (`unittest.mock.patch` + `AsyncMock`).
- **Integration tests** (marked `@_DB_SKIP`) run against the local PostGIS container if reachable, and skip cleanly if the DB is down. The route integration tests also need the `trek_routes` table.

End-to-end smoke test against the running service (from the project root):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\verify_geo_data.ps1
```

---

## 7. Monthly Data Refresh (automatic)

A Windows scheduled task (`NepalOSM_MonthlyRefresh`) runs the refresh on the **1st of every month at 02:00**. If the PC is off then, it runs as soon as it is back on. It only runs while you are logged on, with Docker Desktop running.

### The scripts (project root `scripts/`)

| Script                      | Purpose                                                                                                                              |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `refresh_osm.ps1`           | The refresh itself (steps below)                                                                                                     |
| `run_refresh.ps1`           | Runs `refresh_osm.ps1` and saves all output to `logs\refresh_<date>_<time>.log` (keeps the newest 12). The scheduled task runs this. |
| `register_refresh_task.ps1` | Creates or replaces the scheduled task. Run once, as Administrator.                                                                  |
| `rollback_osm.ps1`          | Undoes the last refresh: the newest backup becomes live again (asks for confirmation)                                                |
| `verify_geo_data.ps1`       | Smoke test of the running service: 10 checks, including the routes endpoints                                                         |

### What a refresh does

1. Downloads `nepal-latest.osm.pbf` (to a `.part` file first), verifies it against Geofabrik's `.md5` checksum, and keeps the previous file as `nepal-latest.osm.pbf.prev`
2. Checks free disk space (about 2× the live database plus 2 GB, inside the container and on the Windows drive)
3. Creates temporary database `nepal_osm_next` and imports with the **pinned** osm2pgsql image
4. Sanity checks on `nepal_osm_next`:
   - Point count within 0.85× – 1.25× of the live database
   - Chhatradev 10 km query returns >= 50 amenities
   - Builds derived tables (`sql/trek_routes.sql`); route count must not drop by more than 20%
5. Stops `geo-data` and swaps databases (a few seconds of downtime; a failed swap is rolled back):
   - `nepal_osm` → `nepal_osm_old_<timestamp>` (rollback copy)
   - `nepal_osm_next` → `nepal_osm`
6. Updates `DATA_AS_OF` in `.env`, recreates `geo-data`, and keeps only the newest `nepal_osm_old_*` backup

Everything that can fail happens **before** the swap: a failed refresh leaves the live database untouched. A guard refuses to run if `-TargetDb` names the live database, a backup, or a system database.

Disk use: normally 2 databases (live + last month's backup, ~3.5 GB each); 3 during a refresh.

### Commands

```powershell
# Monthly check (after the 1st)
Get-Content (Get-ChildItem logs\refresh_*.log | Sort-Object Name | Select-Object -Last 1) -Tail 20
powershell -ExecutionPolicy Bypass -File scripts\verify_geo_data.ps1

# Run a refresh now (in the background, with log)
schtasks /Run /TN NepalOSM_MonthlyRefresh

# Test without touching live data (add -SkipDownload to reuse the existing .pbf)
powershell -ExecutionPolicy Bypass -File scripts\run_refresh.ps1 -TestOnly
docker exec nepal-postgis psql -U map-osm -d postgres -c "DROP DATABASE nepal_osm_next;"

# Task status ("Last Result: 0" = success)
schtasks /Query /TN NepalOSM_MonthlyRefresh /V /FO LIST

# New data looks wrong: undo the last refresh
powershell -ExecutionPolicy Bypass -File scripts\rollback_osm.ps1

# (Re)create the task, as Administrator / remove it
powershell -ExecutionPolicy Bypass -File scripts\register_refresh_task.ps1
schtasks /Delete /TN NepalOSM_MonthlyRefresh /F
```

If a log ends with `FAILED`, live data is unchanged: find the first error message near the end of the log, fix the cause (Docker not running, no internet, disk full...) and run it again.

> [!NOTE]
> The `nepal_osm_old_*` copy protects against **bad data**, not against losing the Docker volume or the disk. That is acceptable because everything in this database is derived (it can be rebuilt from Geofabrik's .pbf and the SQL in `sql/`). Source-of-truth data, such as the future curated tourism database, needs real backups elsewhere.

---

## 8. API Endpoints

| Method | Endpoint                                      | Description                                                                                                       |
| ------ | --------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `GET`  | `/health`                                     | Service health status and OSM `data_as_of` date                                                                   |
| `GET`  | `/resolve?q=...`                              | 3-tier place resolver to coordinates with ambiguity flags                                                         |
| `GET`  | `/profile?lat=...&lon=...`                    | Administrative hierarchy (Province down to Ward) and 2021 demographics                                            |
| `GET`  | `/amenities?lat=...&lon=...&radius_m=...`     | PostGIS disaster amenities grouped by 7 categories; named node+way duplicates (same category, <100 m) merged      |
| `POST` | `/amenities/area`                             | Amenities inside a GeoJSON Polygon/MultiPolygon or a `local_level_code` (max 8,500 km², 200k vertices)            |
| `GET`  | `/routes?q=...&limit=...&include_unnamed=...` | Hiking / trek routes, longest first; `q` matches name, English name or ref (e.g. `annapurna`, `AC`). No geometry. |
| `GET`  | `/routes/{relation_id}?detail=low\|full`      | One route with its line as GeoJSON `MultiLineString`, bounding box, and start/end points for continuous routes    |

All endpoints reject unknown query parameters with HTTP 422. A database failure returns 502.

### Routes: notes

- `relation_id` is the OpenStreetMap relation id; `osm_url` links to it on openstreetmap.org.
- `num_parts` / `continuous`: OSM routes are often stored as several pieces. `num_parts > 1` means gaps **or** side branches (e.g. the Annapurna Circuit, ~238 km, has 12–14 parts). `start_point`/`end_point` are `null` unless the route is one continuous line.
- `detail=low` (default) simplifies the line to ~50 m precision (`ST_Simplify`), keeping responses small; `full` returns every point.
- Route lines show **where** a trek goes, not an itinerary: days, stages and conditions are not in OSM.
- For AI assistants: return the route **summary** and `relation_id` to the model; let the map frontend fetch the geometry from this endpoint directly.

---

## 9. Database Tables

Created by osm2pgsql (default "pgsql" output):

| Table                  | Contains                                                                                                |
| ---------------------- | ------------------------------------------------------------------------------------------------------- |
| `planet_osm_point`     | OSM nodes with tags: villages, peaks, lodges, passes, amenities (~219k rows)                            |
| `planet_osm_line`      | Lines: paths, roads, rivers; **and** route relations (negative `osm_id`, often split into several rows) |
| `planet_osm_polygon`   | Areas: buildings, parks, lakes, glaciers (~8.7M rows)                                                   |
| `planet_osm_roads`     | Subset of main roads for map rendering (unused)                                                         |
| `osm2pgsql_properties` | Import metadata; `data_as_of` is read from here                                                         |

Common columns: `osm_id`, `name`, frequent tags as columns (`amenity`, `tourism`, `highway`, `route`...), `tags` (hstore with **all** tags, read with `tags->'key'`), `way` (geometry, EPSG:4326).

Built by us (`sql/trek_routes.sql`):

| Table         | Contains                                                                                                                                                                                                                                           |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `trek_routes` | One row per hiking/foot route relation: `relation_id`, `name`, `name_en`, `ref`, `route`, `network`, `from_name`, `to_name`, `length_km`, `num_parts`, `tags`, `geom` (MultiLineString, 4326). Primary key on `relation_id`, GiST index on `geom`. |

Measure distances, lengths and areas with `::geography` (results in metres / m²); without it, results are in degrees.

---

## 10. Code Layout

```
services/geo-data/
├── app/
│   ├── main.py                  HTTP endpoints, parameter validation, error → status codes
│   ├── models.py                Pydantic response models (shown at /docs)
│   ├── config.py                settings from environment variables
│   ├── db_client.py             connection pool, amenity queries, DBError
│   ├── routes_client.py         trek route queries (trek_routes table)
│   ├── resolve_client.py        3-tier place resolver
│   ├── admin_matcher.py         tlf-geo administrative boundary matching
│   ├── amenity_utils.py         amenity categories and deduplication
│   └── curated_destinations.py  curated landmarks for the resolver
├── sql/
│   └── trek_routes.sql          builds the trek_routes table (rebuilt monthly)
├── scripts/                     manual helper scripts (DB connection, resolver checks)
├── tests/                       pytest suite (see section 6)
├── Dockerfile
├── requirements.txt / requirements-dev.txt
└── pytest.ini
```
