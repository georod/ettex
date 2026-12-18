-- osm2pgsql "flex" style: keeps only what the geocoding needs from the Ecuador OSM extract
--   osm_streets : named roads (lines)
--   osm_pois    : named hotels, restaurants, travel agencies, ... (points; buildings are reduced to their centroid)
-- Usage:  osm2pgsql -d ettex -O flex -S osm_import.lua ecuador-latest.osm.pbf

local streets = osm2pgsql.define_way_table('osm_streets', {
    { column = 'name',     type = 'text' },
    { column = 'alt_name', type = 'text' },
    { column = 'highway',  type = 'text' },
    { column = 'geom',     type = 'linestring', projection = 4326 },
})

local pois = osm2pgsql.define_table({
    name = 'osm_pois',
    ids = { type = 'any', id_column = 'osm_id', type_column = 'osm_type' },
    columns = {
        { column = 'name', type = 'text' },
        { column = 'kind', type = 'text' },
        { column = 'geom', type = 'point', projection = 4326 },
    },
})

local street_types = {
    motorway = true, trunk = true, primary = true, secondary = true, tertiary = true, unclassified = true,
    residential = true, living_street = true, service = true, pedestrian = true, track = true, road = true,
}
local tourism = { hotel = true, hostel = true, guest_house = true, motel = true, apartment = true, chalet = true,
                  camp_site = true, information = true, attraction = true, museum = true }
local amenity = { restaurant = true, cafe = true, bar = true, pub = true, fast_food = true, food_court = true,
                  ice_cream = true, car_rental = true, bicycle_rental = true, boat_rental = true, bus_station = true }

local function poi_kind(tags)
    if tags.name == nil then return nil end
    if tags.tourism and tourism[tags.tourism] then return 'tourism=' .. tags.tourism end
    if tags.amenity and amenity[tags.amenity] then return 'amenity=' .. tags.amenity end
    if tags.shop == 'travel_agency' then return 'shop=travel_agency' end
    if tags.office == 'travel_agent' or tags.office == 'tour_operator' then return 'office=' .. tags.office end
    return nil
end

function osm2pgsql.process_node(object)
    local kind = poi_kind(object.tags)
    if kind then
        pois:insert({ name = object.tags.name, kind = kind, geom = object:as_point() })
    end
end

function osm2pgsql.process_way(object)
    local t = object.tags
    if t.highway and t.name and street_types[t.highway] then
        streets:insert({ name = t.name, alt_name = t.alt_name, highway = t.highway, geom = object:as_linestring() })
        return
    end
    local kind = poi_kind(t)
    if kind and object.is_closed then
        pois:insert({ name = t.name, kind = kind, geom = object:as_polygon():centroid() })
    end
end
