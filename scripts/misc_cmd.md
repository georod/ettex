# Miscellaneous commands

- create osm db

sudo -u postgres createdb osm_ec

- create extension

sudo -u postgres psql -d osm_ec -c "CREATE EXTENSION postgis"

- import osm data into postgis
 - this did not work
sudo -u postgres osm2pgsql -d osm_ec -O flex -S osm_import.lua --slim --cache 2000 ~/data/osm/ecuador-261217.osm.pbf
 - this worked
osm2pgsql -c -d osm_ec -U postgres -H 127.0.0.1 -W "$HOME/data/osm/ecuador-261217.osm.pbf"

