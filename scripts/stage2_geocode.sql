-- Stage 2: locate the records that still have no coordinate, using OpenStreetMap data in PostGIS.
-- Run from the folder that holds stage1_out/:   psql -d osm_ec -f stage2_geocode.sql
--
-- Needs in the database osm_ec (EPSG:4326):
--   osm_line, osm_point, osm_polygon   created by osm_import.lua (full OSM import; this script builds the
--                                      osm_streets and osm_pois views it needs from them)
--   cantons(province, canton, geom)   your canton polygons; names must match canton_std / province_std from stage 1
--                                     (i.e. the names in nxcantons_pts.csv)
-- Result: geocoded.csv (serial_id, lat, lon, method, quality, matched, score, n_candidates)
-- Methods, best first: osm intersection | osm near-intersection | osm business name | osm street (nearest to town centre)

\set ON_ERROR_STOP on
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

<<<<<<< HEAD
-- 0b. views on the full OSM import: named roads and tourism/food/travel places ----------------------------
CREATE OR REPLACE VIEW osm_streets AS
    SELECT way_id AS osm_id, tags->>'name' AS name, tags->>'alt_name' AS alt_name, tags->>'highway' AS highway, geom
    FROM osm_line
    WHERE tags->>'name' IS NOT NULL
      AND tags->>'highway' IN ('motorway','trunk','primary','secondary','tertiary','unclassified','residential',
                               'living_street','service','pedestrian','track','road');

CREATE OR REPLACE FUNCTION poi_kind(t jsonb) RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN t->>'tourism' IN ('hotel','hostel','guest_house','motel','apartment','chalet','camp_site','information','attraction','museum')
            THEN 'tourism=' || (t->>'tourism')
        WHEN t->>'amenity' IN ('restaurant','cafe','bar','pub','fast_food','food_court','ice_cream','car_rental','bicycle_rental','boat_rental','bus_station')
            THEN 'amenity=' || (t->>'amenity')
        WHEN t->>'shop' = 'travel_agency' THEN 'shop=travel_agency'
        WHEN t->>'office' IN ('travel_agent','tour_operator') THEN 'office=' || (t->>'office')
    END
$$;

CREATE OR REPLACE VIEW osm_pois AS
    SELECT node_id AS osm_id, tags->>'name' AS name, poi_kind(tags) AS kind, geom
    FROM osm_point WHERE tags ? 'name' AND poi_kind(tags) IS NOT NULL
    UNION ALL
    SELECT area_id, tags->>'name', poi_kind(tags), ST_PointOnSurface(geom)
    FROM osm_polygon WHERE tags ? 'name' AND poi_kind(tags) IS NOT NULL;

-- 0. the records to locate -------------------------------------------------------------
DROP TABLE IF EXISTS to_geocode;
CREATE TABLE to_geocode (serial_id text, nombre text, actividad text, province_std text, canton_std text, provincia text, canton text,
    parroquia text, calle1 text, calle2 text, direccion text, street_a text, street_b text, street_c text, house_no text,
    geocode_route text, coord_note text);
\copy to_geocode FROM 'stage1_out/to_geocode.csv' CSV HEADER
-- TRIAL RUN: uncomment to keep only 30 random records
-- DELETE FROM to_geocode WHERE serial_id NOT IN (SELECT serial_id FROM to_geocode ORDER BY random() LIMIT 30);

-- 1. name normalisation: no accents, no punctuation, no street-type words ('Av.', 'Calle', 'Gral.' ...) -------
CREATE OR REPLACE FUNCTION norm_street(t text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT btrim(regexp_replace(
             regexp_replace(regexp_replace(lower(unaccent(coalesce(t, ''))), '[^a-z0-9]+', ' ', 'g'),
               '\m(calle|avenida|av|avda|pasaje|pje|callejon|via|camino|carretera|ruta|ciudadela|cdla|barrio|sector|general|gral|doctor|dr|ingeniero|ing|monsenor|mons|coronel|crnl|san|santa)\M', ' ', 'g'),
             '\s+', ' ', 'g'))
$$;

DROP TABLE IF EXISTS streets_n;
CREATE TABLE streets_n AS
    SELECT osm_id, norm_street(name) AS n, name, geom FROM osm_streets WHERE name IS NOT NULL
    UNION ALL
    SELECT osm_id, norm_street(alt_name), alt_name, geom FROM osm_streets WHERE alt_name IS NOT NULL;
DELETE FROM streets_n WHERE length(n) < 3;
CREATE INDEX ON streets_n USING gist (geom);
CREATE INDEX ON streets_n USING gin (n gin_trgm_ops);

DROP TABLE IF EXISTS poi_n;
CREATE TABLE poi_n AS SELECT osm_id, name, kind, lower(unaccent(name)) AS n, geom FROM osm_pois WHERE name IS NOT NULL;
CREATE INDEX ON poi_n USING gist (geom);
CREATE INDEX ON poi_n USING gin (n gin_trgm_ops);
ANALYZE streets_n; ANALYZE poi_n;

SET pg_trgm.similarity_threshold = 0.55;

-- 2. intersections: street A x street B (or A x C when 'entre A y B ... C'), always inside the record's canton ------------
DROP TABLE IF EXISTS ix_cand;
CREATE TABLE ix_cand AS
WITH g AS (
    SELECT t.serial_id, c.geom AS cg, ST_PointOnSurface(c.geom) AS cref,
           norm_street(t.street_a) AS na, norm_street(t.street_b) AS nb, norm_street(t.street_c) AS nc
    FROM to_geocode t
    JOIN cantons c ON c.province = t.province_std AND c.canton = t.canton_std
    WHERE t.geocode_route = 'intersection'
), pairs AS (
    SELECT serial_id, 1 AS pair_rank, cg, cref, na AS n1, nb AS n2 FROM g WHERE length(nb) >= 3
    UNION ALL
    SELECT serial_id, 2, cg, cref, na, nc FROM g WHERE length(nc) >= 3
)
SELECT p.serial_id, p.pair_rank, p.cref, s1.geom AS g1, s2.geom AS g2,
       similarity(s1.n, p.n1) + similarity(s2.n, p.n2) AS score
FROM pairs p
JOIN streets_n s1 ON s1.n % p.n1 AND ST_Intersects(s1.geom, p.cg)
JOIN streets_n s2 ON s2.n % p.n2 AND ST_Intersects(s2.geom, p.cg) AND ST_DWithin(s1.geom, s2.geom, 0.0004)   -- ~40 m
WHERE s1.osm_id <> s2.osm_id;

DROP TABLE IF EXISTS ix_pts;
CREATE TABLE ix_pts AS
SELECT serial_id, pair_rank, score, cref, (d).geom AS geom, true AS exact
FROM (SELECT serial_id, pair_rank, score, cref, ST_Dump(ST_Intersection(g1, g2)) AS d FROM ix_cand) q
WHERE GeometryType((d).geom) = 'POINT'
UNION ALL                                                          -- streets that pass close but do not share a node
SELECT serial_id, pair_rank, score, cref, ST_LineInterpolatePoint(ST_ShortestLine(g1, g2), 0.5), false
FROM ix_cand WHERE NOT ST_Intersects(g1, g2);

DROP TABLE IF EXISTS ix_best;                                      -- best match per record; n_candidates > 1 means some ambiguity
CREATE TABLE ix_best AS
SELECT DISTINCT ON (serial_id) serial_id, ST_Y(geom) AS lat, ST_X(geom) AS lon, exact, score,
       count(*) OVER (PARTITION BY serial_id) AS n_candidates
FROM ix_pts
ORDER BY serial_id, pair_rank, exact DESC, score DESC, ST_Distance(geom, cref);

DROP TABLE IF EXISTS geocoded;
CREATE TABLE geocoded (serial_id text, lat numeric(8,5), lon numeric(8,5), method text, quality int, matched text, score real, n_candidates int);

INSERT INTO geocoded
SELECT b.serial_id, round(b.lat::numeric, 5), round(b.lon::numeric, 5),
       CASE WHEN b.exact THEN 'osm intersection' ELSE 'osm near-intersection' END, CASE WHEN b.exact THEN 1 ELSE 2 END,
       t.street_a || ' x ' || t.street_b, b.score, b.n_candidates
FROM ix_best b
JOIN to_geocode t USING (serial_id)
JOIN cantons c ON c.province = t.province_std AND c.canton = t.canton_std
WHERE ST_Intersects(ST_Buffer(c.geom, 0.02), ST_SetSRID(ST_MakePoint(b.lon, b.lat), 4326));      -- must be inside the canton (+2 km)

-- 3. business name (hotels, restaurants, agencies...) inside the canton, for everything not located yet --------
INSERT INTO geocoded
SELECT DISTINCT ON (t.serial_id) t.serial_id, round(ST_Y(p.geom)::numeric, 5), round(ST_X(p.geom)::numeric, 5), 'osm business name', 3,
       p.name, similarity(p.n, lower(unaccent(t.nombre))), 1
FROM to_geocode t
JOIN cantons c ON c.province = t.province_std AND c.canton = t.canton_std
JOIN poi_n p ON p.n % lower(unaccent(t.nombre)) AND ST_Intersects(p.geom, c.geom)
WHERE t.serial_id NOT IN (SELECT serial_id FROM geocoded)
  AND length(btrim(t.nombre)) >= 5 AND similarity(p.n, lower(unaccent(t.nombre))) >= 0.7
ORDER BY t.serial_id, similarity(p.n, lower(unaccent(t.nombre))) DESC;

-- 4. one named street only: the point of that street closest to the canton's centre (low quality) ---------------
INSERT INTO geocoded
SELECT DISTINCT ON (t.serial_id) t.serial_id,
       round(ST_Y(ST_ClosestPoint(s.geom, ST_PointOnSurface(c.geom)))::numeric, 5), round(ST_X(ST_ClosestPoint(s.geom, ST_PointOnSurface(c.geom)))::numeric, 5),
       'osm street (nearest to town centre)', 4, s.name, similarity(s.n, norm_street(t.street_a)), 1
FROM to_geocode t
JOIN cantons c ON c.province = t.province_std AND c.canton = t.canton_std
JOIN streets_n s ON s.n % norm_street(t.street_a) AND ST_Intersects(s.geom, c.geom)
WHERE t.geocode_route = 'one street' AND t.serial_id NOT IN (SELECT serial_id FROM geocoded)
  AND similarity(s.n, norm_street(t.street_a)) >= 0.7
ORDER BY t.serial_id, similarity(s.n, norm_street(t.street_a)) DESC, ST_Distance(s.geom, ST_PointOnSurface(c.geom));

-- 5. results ------------------------------------------------------------------------------------------------
SELECT method, count(*) AS records, round(avg(n_candidates), 1) AS avg_candidates FROM geocoded GROUP BY method ORDER BY min(quality);
SELECT (SELECT count(*) FROM to_geocode) AS to_geocode, (SELECT count(*) FROM geocoded) AS located;
\copy (SELECT * FROM geocoded ORDER BY serial_id) TO 'geocoded.csv' CSV HEADER
