-- osm_trek_inventory.sql
-- What trekking / hiking data does our Nepal OSM import actually contain?
-- Read-only: only SELECT queries, nothing is changed.
--
-- Run from the project root in PowerShell (PostGIS container must be running):
--   docker cp scripts\osm_trek_inventory.sql nepal-postgis:/tmp/trek.sql
--   docker exec nepal-postgis psql -U map-osm -d nepal_osm -f /tmp/trek.sql | Out-File -Encoding utf8 trek_report.txt
-- Then open trek_report.txt (UTF-8 so Nepali names display correctly).
--
-- How our import stores things (osm2pgsql --hstore-all --latlong):
--   * named trek routes (OSM relations type=route) -> planet_osm_line, NEGATIVE osm_id
--   * trails (OSM ways highway=path/track...)      -> planet_osm_line, positive osm_id
--   * villages, peaks, lodges, passes (nodes)      -> planet_osm_point
--   * parks, areas (polygons)                       -> planet_osm_polygon
--   * every OSM tag is in the "tags" hstore column, e.g. tags->'ele', tags->'sac_scale'

\pset pager off
\pset footer on
\timing off

\echo
\echo '================================================================'
\echo ' 0. OVERVIEW: rows per table'
\echo '================================================================'
SELECT 'planet_osm_point' AS table_name, count(*) AS rows FROM planet_osm_point
UNION ALL SELECT 'planet_osm_line', count(*) FROM planet_osm_line
UNION ALL SELECT 'planet_osm_polygon', count(*) FROM planet_osm_polygon;

\echo
\echo '================================================================'
\echo ' 1. ROUTE RELATIONS by type (hiking, foot, bicycle, road ...)'
\echo '================================================================'
SELECT route, count(*) AS routes, count(name) AS named,
       round(sum(ST_Length(way::geography)) / 1000) AS total_km
FROM planet_osm_line
WHERE osm_id < 0 AND route IS NOT NULL
GROUP BY route
ORDER BY routes DESC;

\echo
\echo '================================================================'
\echo ' 2. HIKING / FOOT ROUTES: top 60 by length'
\echo '    network: iwn=international nwn=national rwn=regional lwn=local'
\echo '================================================================'
SELECT -osm_id AS relation_id,
       coalesce(name, '(no name)') AS name,
       route,
       tags->'network' AS network,
       tags->'ref' AS ref,
       tags->'from' AS from_,
       tags->'to' AS to_,
       round((ST_Length(way::geography) / 1000)::numeric, 1) AS km
FROM planet_osm_line
WHERE osm_id < 0 AND route IN ('hiking', 'foot', 'walking')
ORDER BY km DESC
LIMIT 60;

\echo
\echo '================================================================'
\echo ' 3. WHICH TAGS do hiking/foot routes carry? (how rich is the data)'
\echo '    (route_name, route_pref_color, nwn/rwn... are added by osm2pgsql itself, ignore them)'
\echo '================================================================'
SELECT key, count(*) AS routes_with_tag
FROM (SELECT skeys(tags) AS key
      FROM planet_osm_line
      WHERE osm_id < 0 AND route IN ('hiking', 'foot', 'walking')) k
GROUP BY key
ORDER BY routes_with_tag DESC
LIMIT 40;

\echo
\echo '================================================================'
\echo ' 4. FAMOUS TREKS: do they exist as named routes?'
\echo '    (searches route relations by name; empty = not mapped as a route)'
\echo '================================================================'
SELECT t.trek,
       count(l.osm_id) AS matches,
       string_agg(DISTINCT coalesce(l.name, '?') || ' [' || coalesce(l.route, '?') || ', '
                  || round(ST_Length(l.way::geography) / 1000) || ' km]', ' | ') AS found
FROM (VALUES
        ('Everest',  '%everest%'),
        ('Annapurna', '%annapurna%'),
        ('Langtang', '%langtang%'),
        ('Manaslu',  '%manaslu%'),
        ('Poon Hill / Ghorepani', '%poon%hill%|%ghorepani%'),
        ('Mardi Himal', '%mardi%'),
        ('Mustang',  '%mustang%'),
        ('Gokyo',    '%gokyo%'),
        ('Three Passes', '%three pass%|%3 pass%'),
        ('Kanchenjunga', '%kanchenjunga%|%kangchenjunga%'),
        ('Makalu',   '%makalu%'),
        ('Dolpo',    '%dolpo%'),
        ('Rara',     '%rara%'),
        ('Tsum Valley', '%tsum%'),
        ('Helambu / Gosainkunda', '%helambu%|%gosainkund%'),
        ('Great Himalaya Trail', '%great himalaya%|%ght%')
     ) AS t(trek, patterns)
LEFT JOIN planet_osm_line l
       ON l.osm_id < 0
      AND l.route IS NOT NULL
      AND EXISTS (SELECT 1 FROM unnest(string_to_array(t.patterns, '|')) p
                  WHERE l.name ILIKE p OR l.tags->'name:en' ILIKE p)
GROUP BY t.trek
ORDER BY matches DESC, t.trek;

\echo
\echo '================================================================'
\echo ' 5a. TRAILS (ways): how many km of each path type'
\echo '================================================================'
SELECT highway, count(*) AS segments, count(name) AS named,
       round(sum(ST_Length(way::geography)) / 1000) AS total_km
FROM planet_osm_line
WHERE osm_id > 0 AND highway IN ('path', 'footway', 'track', 'steps', 'bridleway')
GROUP BY highway
ORDER BY total_km DESC;

\echo
\echo ' 5b. Trail difficulty (sac_scale) on paths/tracks'
SELECT coalesce(tags->'sac_scale', '(not tagged)') AS sac_scale,
       count(*) AS segments,
       round(sum(ST_Length(way::geography)) / 1000) AS km
FROM planet_osm_line
WHERE osm_id > 0 AND highway IN ('path', 'footway', 'track', 'steps', 'bridleway')
GROUP BY 1
ORDER BY km DESC;

\echo
\echo ' 5c. Trail visibility / surface tagging coverage'
SELECT count(*) AS trail_segments,
       count(tags->'trail_visibility') AS with_visibility,
       count(tags->'surface') AS with_surface,
       count(tags->'name') AS with_name
FROM planet_osm_line
WHERE osm_id > 0 AND highway IN ('path', 'footway', 'track', 'steps', 'bridleway');

\echo
\echo '================================================================'
\echo ' 6a. TREKKING POINTS: accommodation, viewpoints, camping'
\echo '================================================================'
SELECT tags->'tourism' AS tourism, count(*) AS total, count(name) AS named,
       count(tags->'ele') AS with_altitude
FROM planet_osm_point
WHERE tags ? 'tourism'
GROUP BY 1
ORDER BY total DESC
LIMIT 25;

\echo
\echo ' 6b. Mountains, passes and trail amenities'
SELECT 'peak (natural=peak)' AS kind, count(*) AS total, count(name) AS named, count(tags->'ele') AS with_altitude
  FROM planet_osm_point WHERE tags->'natural' = 'peak'
UNION ALL SELECT 'pass (mountain_pass=yes)', count(*), count(name), count(tags->'ele')
  FROM planet_osm_point WHERE tags->'mountain_pass' = 'yes'
UNION ALL SELECT 'saddle (natural=saddle)', count(*), count(name), count(tags->'ele')
  FROM planet_osm_point WHERE tags->'natural' = 'saddle'
UNION ALL SELECT 'glacier (polygon)', count(*), count(name), count(tags->'ele')
  FROM planet_osm_polygon WHERE tags->'natural' = 'glacier'
UNION ALL SELECT 'shelter', count(*), count(name), count(tags->'ele')
  FROM planet_osm_point WHERE tags->'amenity' = 'shelter'
UNION ALL SELECT 'drinking_water', count(*), count(name), count(tags->'ele')
  FROM planet_osm_point WHERE tags->'amenity' = 'drinking_water'
UNION ALL SELECT 'monastery / gompa', count(*), count(name), count(tags->'ele')
  FROM planet_osm_point WHERE tags->'amenity' = 'monastery' OR tags->'building' = 'monastery'
UNION ALL SELECT 'helipad', count(*), count(name), count(tags->'ele')
  FROM planet_osm_point WHERE tags->'aeroway' = 'helipad';

\echo
\echo ' 6c. Highest named peaks (checks altitude quality)'
SELECT name, tags->'name:en' AS name_en, tags->'ele' AS ele
FROM planet_osm_point
WHERE tags->'natural' = 'peak' AND tags->'ele' ~ '^[0-9]+(\.[0-9]+)?$'
ORDER BY (tags->'ele')::numeric DESC
LIMIT 15;

\echo
\echo '================================================================'
\echo ' 7. LANDMARK CHECKLIST: are key trek stops mapped, with altitude?'
\echo '================================================================'
SELECT c.landmark,
       count(p.osm_id) AS found,
       string_agg(DISTINCT coalesce(p.name, '?') || ' (' ||
                  coalesce(p.tags->'place', p.tags->'tourism', p.tags->'natural',
                           p.tags->'mountain_pass', p.tags->'amenity', '?')
                  || ', ele=' || coalesce(p.tags->'ele', '-') || ')', ' | ')
         FILTER (WHERE p.osm_id IS NOT NULL) AS details
FROM (VALUES
        ('Lukla'), ('Namche Bazaar'), ('Tengboche'), ('Dingboche'), ('Lobuche'),
        ('Gorak Shep'), ('Everest Base Camp'), ('Kala Patthar'), ('Gokyo'),
        ('Manang'), ('Thorong La'), ('Muktinath'), ('Jomsom'),
        ('Ghorepani'), ('Poon Hill'), ('Ghandruk'), ('Annapurna Base Camp'),
        ('Machapuchare Base Camp'), ('Kyanjin Gompa'), ('Langtang'),
        ('Samagaun'), ('Larkya La'), ('Lo Manthang'), ('Gosainkunda')
     ) AS c(landmark)
LEFT JOIN planet_osm_point p
       ON p.name ILIKE '%' || c.landmark || '%'
       OR p.tags->'name:en' ILIKE '%' || c.landmark || '%'
GROUP BY c.landmark
ORDER BY found, c.landmark;

\echo
\echo '================================================================'
\echo ' 8. LODGES ALONG FAMOUS ROUTES (tourism lodging within 1 km of route)'
\echo '================================================================'
SELECT r.name AS route,
       round(ST_Length(r.way::geography) / 1000) AS route_km,
       count(p.osm_id) AS lodges_within_1km,
       count(p.tags->'ele') AS lodges_with_altitude
FROM planet_osm_line r
LEFT JOIN planet_osm_point p
       ON p.tags->'tourism' IN ('guest_house', 'hotel', 'hostel', 'alpine_hut', 'motel')
      AND p.way && ST_Expand(r.way, 0.012)
      AND ST_DWithin(p.way::geography, r.way::geography, 1000)
WHERE r.osm_id < 0
  AND r.route IN ('hiking', 'foot', 'walking')
  AND (r.name ILIKE ANY (ARRAY['%everest%', '%annapurna%', '%langtang%', '%manaslu%',
                               '%poon%', '%mardi%', '%gokyo%', '%mustang%']))
GROUP BY r.osm_id, r.name, r.way
ORDER BY lodges_within_1km DESC;

\echo
\echo '================================================================'
\echo ' 9. PROTECTED AREAS (national parks, conservation areas)'
\echo '================================================================'
SELECT name, tags->'name:en' AS name_en,
       coalesce(tags->'boundary', tags->'leisure') AS kind,
       tags->'protect_class' AS protect_class,
       round((ST_Area(way::geography) / 1e6)::numeric) AS area_km2
FROM planet_osm_polygon
WHERE tags->'boundary' IN ('national_park', 'protected_area')
   OR tags->'leisure' = 'nature_reserve'
ORDER BY area_km2 DESC
LIMIT 30;

\echo
\echo '================================================================'
\echo ' 10. VILLAGES/TOWNS: how many have altitude (ele) tagged?'
\echo '================================================================'
SELECT tags->'place' AS place, count(*) AS total, count(tags->'ele') AS with_altitude,
       round(100.0 * count(tags->'ele') / count(*), 1) AS pct_with_altitude
FROM planet_osm_point
WHERE tags->'place' IN ('city', 'town', 'village', 'hamlet', 'locality', 'isolated_dwelling')
GROUP BY 1
ORDER BY total DESC;

\echo
\echo '=== END OF REPORT ==='