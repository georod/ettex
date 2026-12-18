-- osm2pgsql "flex" style: imports the WHOLE Ecuador extract, every tag kept (as jsonb), so the
-- database can be reused for other projects. Database: osm_ec  (EPSG:4326 geometries)
--
--   osm_point    every node that has tags                      (node_id,  tags, geom point)
--   osm_line     every non-area way (roads, rivers, paths...)   (way_id,   tags, geom linestring)
--   osm_polygon  closed ways that are areas + multipolygon /
--                boundary relations (buildings, landuse, admin) (area_id,   tags, geom multipolygon)
--                area_id > 0 is a way id, area_id < 0 is minus a relation id
--   osm_route    route relations (bus lines, hiking, ...)      (relation_id, tags, geom multilinestring)
--
-- Query a tag with  tags->>'highway'  or  tags ? 'shop'  (GIN index on tags).
--
-- Usage:
--   createdb osm_ec
--   psql -d osm_ec -c "CREATE EXTENSION postgis"
--   osm2pgsql -d osm_ec -O flex -S osm_import.lua --slim --cache 2000 ecuador-latest.osm.pbf

local point = osm2pgsql.define_node_table('osm_point', {
    { column = 'tags', type = 'jsonb' },
    { column = 'geom', type = 'point', projection = 4326, not_null = true },
}, { indexes = { { column = 'geom', method = 'gist' }, { column = 'tags', method = 'gin' } } })

local line = osm2pgsql.define_way_table('osm_line', {
    { column = 'tags', type = 'jsonb' },
    { column = 'geom', type = 'linestring', projection = 4326, not_null = true },
}, { indexes = { { column = 'geom', method = 'gist' }, { column = 'tags', method = 'gin' } } })

local polygon = osm2pgsql.define_area_table('osm_polygon', {
    { column = 'tags', type = 'jsonb' },
    { column = 'geom', type = 'multipolygon', projection = 4326, not_null = true },
}, { indexes = { { column = 'geom', method = 'gist' }, { column = 'tags', method = 'gin' } } })

local route = osm2pgsql.define_relation_table('osm_route', {
    { column = 'tags', type = 'jsonb' },
    { column = 'geom', type = 'multilinestring', projection = 4326, not_null = true },
}, { indexes = { { column = 'geom', method = 'gist' }, { column = 'tags', method = 'gin' } } })

-- Tags that make a closed way an area (osm2pgsql's usual rule of thumb)
local area_keys = {
    building = true, landuse = true, leisure = true, amenity = true, shop = true, tourism = true, office = true,
    place = true, boundary = true, aeroway = true, historic = true, military = true, craft = true,
    healthcare = true, water = true, club = true, emergency = true, 
}
local not_area_values = {
    natural = { coastline = true, cliff = true, ridge = true, arete = true, tree_row = true, valley = true, earth_bank = true },
    man_made = { pier = true, breakwater = true, groyne = true, cutline = true, embankment = true, pipeline = true,
                 dyke = true, goods_conveyor = true },
    waterway = { river = true, stream = true, canal = true, drain = true, ditch = true, rapids = true, weir = true, dam = true },
}

local function is_area(tags)
    if tags.area == 'yes' then return true end
    if tags.area == 'no' then return false end
    for k, _ in pairs(tags) do
        if area_keys[k] then return true end
    end
    if tags.natural and not not_area_values.natural[tags.natural] then return true end
    if tags.man_made and not not_area_values.man_made[tags.man_made] then return true end
    if tags.waterway and not not_area_values.waterway[tags.waterway] and tags.waterway ~= nil then return true end
    return false
end

local function has_tags(tags) return next(tags) ~= nil end

function osm2pgsql.process_node(object)
    if has_tags(object.tags) then
        point:insert({ tags = object.tags, geom = object:as_point() })
    end
end

function osm2pgsql.process_way(object)
    if object.is_closed and is_area(object.tags) then
        polygon:insert({ tags = object.tags, geom = object:as_multipolygon() })
    else
        line:insert({ tags = object.tags, geom = object:as_linestring() })
    end
end

function osm2pgsql.process_relation(object)
    local t = object.tags.type
    if t == 'multipolygon' or t == 'boundary' then
        polygon:insert({ tags = object.tags, geom = object:as_multipolygon() })
    elseif t == 'route' then
        route:insert({ tags = object.tags, geom = object:as_multilinestring() })
    end
end
