-- services/geo-data/sql/trek_routes.sql
--
-- Builds the table "trek_routes": ONE row per hiking route (trek) from OSM.
--
-- Why this table exists:
--   osm2pgsql stores each route relation in planet_osm_line, but splits long
--   routes into several rows (pieces).  The Annapurna Circuit, for example, is
--   stored as ~15 rows with the same osm_id.  Every query would have to glue
--   the pieces together again.  We do it ONCE here and store the result.
--
-- Safe to run again at any time (e.g. after every monthly OSM refresh):
--   it builds a new table first and only swaps it in when the build succeeded.
--
-- Run (from the project root, PowerShell):
--   docker cp services\geo-data\sql\trek_routes.sql nepal-postgis:/tmp/trek_routes.sql
--   docker exec nepal-postgis psql -U map-osm -d nepal_osm -v ON_ERROR_STOP=1 -f /tmp/trek_routes.sql

\set ON_ERROR_STOP on

-- ── 1. Build the new table under a temporary name ───────────────────────────
DROP TABLE IF EXISTS trek_routes_new;

CREATE TABLE trek_routes_new AS
WITH pieces AS (
    -- All rows that came from a hiking/foot route relation.
    -- osm2pgsql marks relations with a NEGATIVE osm_id, so -osm_id is the
    -- real OSM relation id (the one you can open on openstreetmap.org).
    SELECT -osm_id AS relation_id,
           route,
           tags,
           way
    FROM planet_osm_line
    WHERE osm_id < 0
      AND route IN ('hiking', 'foot', 'walking')
),
merged AS (
    SELECT relation_id,
           -- Every piece of one relation carries the same tags, so we can
           -- simply take them from any one piece.
           (array_agg(route))[1] AS route,
           (array_agg(tags))[1]  AS tags,
           -- ST_Collect: put all pieces into one geometry.
           -- ST_LineMerge: join pieces whose ends touch into longer lines.
           -- ST_Multi: always store a MultiLineString, so the column has ONE type
           --   (a route with gaps stays several parts, a clean one has 1 part).
           ST_Multi(ST_LineMerge(ST_Collect(way))) AS geom
    FROM pieces
    GROUP BY relation_id
)
SELECT relation_id,
       tags->'name'        AS name,
       tags->'name:en'     AS name_en,
       tags->'ref'         AS ref,
       route,
       tags->'network'     AS network,      -- iwn / nwn / rwn / lwn
       tags->'from'        AS from_name,
       tags->'to'          AS to_name,
       tags->'roundtrip'   AS roundtrip,
       tags->'wikidata'    AS wikidata,
       tags->'description' AS description,
       -- Real length in kilometres (::geography = measure on the Earth in metres)
       round((ST_Length(geom::geography) / 1000.0)::numeric, 2) AS length_km,
       -- How many separate parts the merged line has.
       -- 1 = one continuous line; more = the route has gaps in OSM.
       ST_NumGeometries(geom) AS num_parts,
       tags,                                -- keep all tags for later use
       geom
FROM merged;

-- ── 2. Column type + indexes on the new table ───────────────────────────────
-- Declare the exact geometry type, so PostGIS (and anyone reading \d) knows
-- every row holds a MultiLineString in GPS coordinates (SRID 4326).
ALTER TABLE trek_routes_new
    ALTER COLUMN geom TYPE geometry(MultiLineString, 4326);

-- Primary key: fast lookup for GET /routes/{relation_id}
ALTER TABLE trek_routes_new ADD PRIMARY KEY (relation_id);
-- Spatial index: fast "routes near this point / in this box" queries later
CREATE INDEX trek_routes_new_geom_idx ON trek_routes_new USING gist (geom);

-- Tell the query planner about the new table's contents
ANALYZE trek_routes_new;

-- ── 3. Swap: replace the old table in one transaction ───────────────────────
-- Either both steps happen or neither does, so the service never sees a
-- moment without a trek_routes table.
BEGIN;
DROP TABLE IF EXISTS trek_routes;
ALTER TABLE trek_routes_new RENAME TO trek_routes;
ALTER INDEX trek_routes_new_pkey     RENAME TO trek_routes_pkey;
ALTER INDEX trek_routes_new_geom_idx RENAME TO trek_routes_geom_idx;
COMMIT;

-- ── 4. Short report so you can see the result ───────────────────────────────
\echo
\echo 'trek_routes built:'
SELECT count(*)                                  AS routes,
       count(name)                               AS named,
       count(*) FILTER (WHERE num_parts = 1)     AS continuous,
       count(*) FILTER (WHERE num_parts > 1)     AS with_gaps,
       round(sum(length_km))                     AS total_km
FROM trek_routes;

\echo
\echo 'Longest 10:'
SELECT relation_id, name, ref, network, length_km, num_parts
FROM trek_routes
ORDER BY length_km DESC
LIMIT 10;