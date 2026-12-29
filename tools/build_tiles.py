#!/usr/bin/env python3
"""
Carryolia map data builder.

Turns a (filtered) OpenStreetMap extract into one or more PMTiles archives
that the game reads instead of asking Overpass. Every archive tile (web-map
tile at --zoom, 15 by default) holds gzip-compressed JSON with every object
the game's Overpass queries could return for a spot inside that tile:

  {"v": 1, "e": [ element, element, ... ]}

An element is compact, not Overpass's own layout; the game turns it back into
the Overpass answer it used to get (see the app's MapDataArchive):

  "t"     "n" node, "w" way, "r" relation
  "id"    OSM id
  "k"     why it is here, one letter per query block:
            p = discovery points block ("out tags center")
            q = discovery points block, objects the game asks for since 1.3.5
                (pubs, nightclubs, community centres: QUERY_POINTS_135).
                Older versions skip the letter, so they don't show these as
                plain buildings. An object that is also "p" is only "p".
            v = discovery points block, objects the game asks for since 1.7.1
                (drinking water taps: QUERY_POINTS_171), skipped by older
                versions like "q". An object that is also "p" is only "p".
            w = discovery points block, objects the game asks for since 1.9.7
                (bars, which work like Pubs in the game: QUERY_POINTS_197), skipped
                by older versions like "q". An object that is also "p" is only "p".
            x = discovery points block, objects the game asks for since 5.0.13
                (ice cream parlours mapped as amenity=ice_cream: QUERY_POINTS_5013),
                skipped by older versions like "q". An object that is also "p" is only "p".
            s = discovery points block, objects the game asks for since 23.0.6
                (statues: STATUE_TAGS), skipped by older versions like "q". An object
                that is also "p" is only "p".
            a = discovery areas block ("out tags geom")
            r = roads (RoadRepository, "out body" + nodes); since game 10.0.4 also
                short ferry ways (route=ferry, see MAX_FERRY_METERS), which older
                game versions skip (they only read ways with a highway= tag)
  "tags"  all OSM tags
  "c"     [lat, lon]: a node's position, or the centre of a way's/relation's
          bounding box (what Overpass sends as "center")
  "b"     [minlat, minlon, maxlat, maxlon] (Overpass "bounds")
  "g"     a way's geometry, flat: [lat, lon, lat, lon, ...]
  "n"     a road way's node ids, in the same order as "g"
  "m"     an area relation's members: [{"r": way id, "o": role, "g": [...]}]
  "f"     a relation's outline pieces inside THIS tile: a list of flat runs like "g"
          (only for relations sent without "m"), so the game can do the
          "around" distance test
  "big"   1: an area relation with more points than the game handles
          (DiscoveryConfig.MAX_FOREST_RELATION_POINTS); sent without members
  "obj"   1: a shared object. A big resource area (a way or relation of the
          areas block only, with at least SHARE_MIN_POINTS points crossing at
          least SHARE_MIN_TILES tiles) is stored ONCE, as its own entry at
          zoom OBJECT_ZOOM_RELATION (relations) or OBJECT_ZOOM_WAY (ways),
          x = id % 2^z, y = id // 2^z, holding the full element. The tiles it
          crosses hold this stub instead: tags, "c", "b" and "f" (its outline
          pieces inside that tile), without "g" / "m". The game fetches the
          full element only when it needs the outline.

An object goes into every tile that a piece of its outline passes through,
which is what Overpass's "around" and bounding-box filters look at.

SEEK INDEX (since game 1.4.17). A Traveller's "Seek resources" looks for one
kind of object within 5 km. Reading every tile of such a circle would cost
megabytes, so the archive also holds a small index: per kind of object (the
game's SeekConfig.FILTERS, mirrored in SEEK_TYPES below) and per square at
zoom SEEK_INDEX_ZOOM (12, about 6 km), one tile with the objects of that kind
whose centre lies in the square. It lives at zoom SEEK_ADDRESS_ZOOM (20),
x = code * 2^SEEK_INDEX_ZOOM + x12, y = y12 (code = position in SEEK_TYPES,
from 1), in the same {"v": 1, "e": [...]} layout as a tile:

  points (the Overpass points block of that kind, "out tags center"):
          {"t", "id", "c", "tags"}           -> a building, like discovery
  areas  (the areas block, "out tags geom"):
          {"t", "id", "c", "m": 1}           -> a marker only (no outline;
                                                the outline comes with the
                                                normal tiles when needed)

The summary (and so map-data.json) says "seek_index": SEEK_INDEX_VERSION;
a region without it is searched through Overpass, as before.

FERRIES IN THE INDEX (since game 11.0.7): every ferry that is a road (letter
"r", see is_ferry()) also gets an index entry of kind FERRY with both landings,
{"t": "w", "id", "c": the middle, "g": [lat0, lon0, lat1, lon1], "tags": {"name"}},
so the game finds the ferries within 5 km of its bases from the index and only
then loads the road tiles along them. The ferry itself stays in the tiles as before.

PLACES (since game 2.0.8, the "village, town, city" goals): named place nodes
(place=village, town, city) go into the Seek index only, as kinds VILLAGE,
TOWN and CITY, with just their name, place and population tags (big cities
carry hundreds of name:xx tags). They are not discovery objects, so they
never go into the normal tiles: older game versions don't see them at all.
The index format stays 1 (a higher number would make older versions treat
every region as unindexed). An archive built before this simply has no
place entries; the game then finds nothing and tries again later.

ADDRESS POINTS (since game 6.0.12). In much of Europe (France above all)
buildings come from a land registry as plain building=yes, and their
addresses are separate nodes ("address points": addr:housenumber, addr:street
and nothing that gives them another purpose). The game counts a building=yes
with a house number as a residence (its BuildingParser, since 1.9.6), but the
address points themselves were never kept. Now a building way WITHOUT its own
addr:housenumber gets the house numbers of the address points inside its
outline or on one of its corners: addr:housenumber (several joined with ";"),
addr:street (the first one's) and carryolia:address=point. The address points
themselves never go into the tiles. Not in the regions of
ADDRESS_POINTS_SKIP_REGIONS (the Netherlands: its buildings already say what
they are, from the BAG, and building=yes there is mostly sheds and garages).

HOUSE-SIZED BUILDINGS (since game 6.0.12). Where hardly any building has an
address (much of Spain, Italy, Romania, Turkey, Greece, Portugal, the UK: a
sweep of 19 towns found 1-19% residences there), a plain building=yes is
usually a home. Every square of HOUSE_CELL_DEGREES gets an address share:
(buildings with their own addr:housenumber + address points) / buildings,
counted in pass 1b. In a square below HOUSE_ADDRESS_SHARE_BELOW, a closed
building=yes way without a house number, without any of NOT_A_HOME_KEYS and
with a footprint of HOUSE_MIN_M2..HOUSE_MAX_M2 gets carryolia:house_sized=1;
the game counts it as a residence like one with a house number. Where most
buildings have addresses (Germany, Belgium, ...) a building=yes without one
is usually a barn or annex, so nothing is marked there. Not in
ADDRESS_POINTS_SKIP_REGIONS either.

Usage:
  python build_tiles.py <filtered.osm.pbf> --name netherlands --out-dir out

Writes <out-dir>/<name>-NN.pmtiles (each part below --max-part-bytes, for
GitHub release assets) and <out-dir>/<name>.summary.json, and prints a
summary.
"""

import argparse
import gzip
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from array import array
from datetime import datetime, timezone

import osmium
from pmtiles.tile import Compression, TileType, tileid_to_zxy, zxy_to_tileid
from pmtiles.writer import Writer

FORMAT_VERSION = 1

# --- The game's queries (BuildingRepository / RoadRepository / RoutingConfig) ---
AMENITY_POINTS = {
    "place_of_worship", "restaurant", "fast_food", "cafe", "food_court", "veterinary",
    "fuel", "police", "fire_station", "townhall", "library", "school", "college", "university",
}
# Since game 1.3.5 (letter "q", see above).
AMENITY_POINTS_135 = {"pub", "nightclub", "community_centre"}
# Since game 1.7.1 (letter "v", see above): Watertaps.
AMENITY_POINTS_171 = {"drinking_water"}
# Since game 1.9.7 (letter "w", see above): bars.
AMENITY_POINTS_197 = {"bar"}
# Since game 5.0.13 (letter "x", see above): ice cream parlours (amenity=ice_cream;
# shop=ice_cream is a "p" like every shop).
AMENITY_POINTS_5013 = {"ice_cream"}
# Since game 23.0.6 (letter "s", see above): statues. OSM has one main tag for a statue
# as a work of art and one for a statue of somebody remembered; the others are older ways.
STATUE_TAGS = (("artwork_type", "statue"), ("memorial", "statue"), ("memorial:type", "statue"), ("monument", "statue"))
MAN_MADE_POINTS = {"windmill", "works", "petroleum_well"}
TANK_CONTENTS = {"oil", "fuel", "diesel"}
CRAFT_POINTS = {"bakery", "sawmill", "carpenter", "tailor", "blacksmith", "metal_construction", "welder"}
INDUSTRIAL_POINTS = {"mine", "refinery", "oil", "petroleum", "scrap_yard"}
BICYCLE_PARKING_MIN_CAPACITY = 50  # DiscoveryConfig.BICYCLE_PARKING_MIN_CAPACITY
BICYCLE_PARKING_KINDS = {"building", "multi-storey", "underground"}

# --- Address points (since game 6.0.12, see ADDRESS POINTS above) ---
# Keys an address point may carry besides addr:* (a node with any other key,
# a shop, a name, ..., is something else and lends its address to nobody).
ADDRESS_POINT_EXTRA_KEYS = {"source", "ref", "note", "fixme", "FIXME", "check_date", "entrance",
                            "door", "level", "created_by", "survey", "mapillary"}
ADDRESS_POINTS_SKIP_REGIONS = {"netherlands"}
ADDRESS_GRID_DEGREES = 0.002   # grid cells for looking address points up (~150-220 m)
ADDRESS_MAX_NUMBERS = 6        # house numbers kept per building, at most

# --- House-sized buildings (since game 6.0.12, see HOUSE-SIZED BUILDINGS above) ---
HOUSE_CELL_DEGREES = 0.01          # address share per square of ~0.7-1.1 km
HOUSE_ADDRESS_SHARE_BELOW = 0.2    # squares where fewer buildings than this have an address
HOUSE_MIN_M2 = 40.0
HOUSE_MAX_M2 = 300.0
# The game's DiscoveryConfig.NOT_A_HOME_TAGS: a building with any of these is something else.
NOT_A_HOME_KEYS = {"amenity", "shop", "office", "tourism", "healthcare", "craft", "man_made",
                   "industrial", "leisure", "club", "sport", "emergency", "public_transport", "power"}

AREA_LANDUSE = {
    "farmland", "meadow", "orchard", "vineyard", "greenhouse_horticulture", "plant_nursery",
    "allotments", "farmyard", "heath", "grass", "flowerbed", "forest", "quarry",
}
AREA_NATURAL = {"heath", "wetland", "wood", "tree_row", "water"}
AREA_LEISURE = {"garden", "park"}

HIGHWAYS = {
    "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "service", "road",
    "pedestrian", "footway", "path", "steps", "cycleway", "bridleway", "track",
}

MAX_FOREST_RELATION_POINTS = 50_000  # DiscoveryConfig.MAX_FOREST_RELATION_POINTS

# Shared objects (see "obj" above): big areas are stored once, not in every tile they cross.
SHARE_MIN_POINTS = 300
SHARE_MIN_TILES = 4
OBJECT_ZOOM_RELATION = 26
OBJECT_ZOOM_WAY = 27


def object_address(osm_type, osm_id):
    """Where a shared object lives in the archive: (z, x, y)."""
    z = OBJECT_ZOOM_RELATION if osm_type == "r" else OBJECT_ZOOM_WAY
    return z, osm_id % (1 << z), osm_id // (1 << z)


def overpass_number(value):
    """Overpass number(): the value as a number, or NaN."""
    try:
        return float(value.strip())
    except (ValueError, AttributeError):
        return float("nan")


def is_point(tags, osm_type):
    """Matches the discovery query's first block (nwr[...], plus relation[natural=water])."""
    if "building" in tags or "shop" in tags:
        return True
    amenity = tags.get("amenity")
    if amenity in AMENITY_POINTS:
        return True
    if tags.get("tourism") == "museum":
        return True
    man_made = tags.get("man_made")
    if man_made in MAN_MADE_POINTS:
        return True
    if man_made == "storage_tank" and tags.get("content") in TANK_CONTENTS:
        return True
    if tags.get("craft") in CRAFT_POINTS:
        return True
    if tags.get("industrial") in INDUSTRIAL_POINTS:
        return True
    if amenity == "recycling" and tags.get("recycling_type") == "centre":
        return True
    if amenity == "bicycle_parking" and (
        overpass_number(tags.get("capacity", "")) >= BICYCLE_PARKING_MIN_CAPACITY
        or tags.get("bicycle_parking") in BICYCLE_PARKING_KINDS
    ):
        return True
    if osm_type == "r" and tags.get("natural") == "water":
        return True
    return False


def is_point_135(tags, osm_type):
    """Discovery points the game asks for since 1.3.5 (and older versions don't): letter "q"."""
    return tags.get("amenity") in AMENITY_POINTS_135 and not is_point(tags, osm_type)


def is_point_171(tags, osm_type):
    """Discovery points the game asks for since 1.7.1 (and older versions don't): letter "v"."""
    return tags.get("amenity") in AMENITY_POINTS_171 and not is_point(tags, osm_type)


def is_point_197(tags, osm_type):
    """Discovery points the game asks for since 1.9.7 (and older versions don't): letter "w"."""
    return tags.get("amenity") in AMENITY_POINTS_197 and not is_point(tags, osm_type)


def is_point_5013(tags, osm_type):
    """Discovery points the game asks for since 5.0.13 (and older versions don't): letter "x"."""
    return tags.get("amenity") in AMENITY_POINTS_5013 and not is_point(tags, osm_type)


def is_statue(tags):
    return any(tags.get(key) == value for key, value in STATUE_TAGS)


# Letters of the discovery's points block (the "p" block and its later additions).
POINT_LETTERS = ("p", "q", "v", "w", "x", "s")


def has_point_letter(kind):
    return any(letter in kind for letter in POINT_LETTERS)


def point_kind(tags, osm_type):
    """"p", "q", "v", "w", "x", "s" or "" for the discovery's points block."""
    return point_kind_before_2306(tags, osm_type) or ("s" if is_statue(tags) else "")


def point_kind_before_2306(tags, osm_type):
    """The letters older games know: "p", "q", "v", "w", "x" or ""."""
    if is_point(tags, osm_type):
        return "p"
    if is_point_135(tags, osm_type):
        return "q"
    if is_point_171(tags, osm_type):
        return "v"
    if is_point_197(tags, osm_type):
        return "w"
    if is_point_5013(tags, osm_type):
        return "x"
    return ""


def is_area(tags, osm_type):
    """Matches the discovery query's areas block."""
    if osm_type == "w":
        return (
            tags.get("landuse") in AREA_LANDUSE
            or tags.get("natural") in AREA_NATURAL
            or tags.get("leisure") in AREA_LEISURE
            or tags.get("building") == "greenhouse"
        )
    if osm_type == "r":
        return tags.get("type") == "multipolygon" and (
            tags.get("landuse") == "forest" or tags.get("natural") == "wood" or tags.get("leisure") == "park"
        )
    return False


# Ferries (since game 10.0.4): a short ferry way (OSM route=ferry, e.g. a Rhine
# crossing) is sent with the roads ("r"), so Travellers, carriers and lorries
# can cross the water where people really do. Long ones (sea crossings) are
# left out: the game's journeys are a few km at most, and a long line would
# put the ferry into every tile it crosses. Older game versions read only
# ways with a highway= tag from "r" elements, so they skip ferries.
MAX_FERRY_METERS = 5000.0


def line_length_m(flat):
    """Length in metres of a flat [lat, lon, lat, lon, ...] line (equirectangular, fine at these lengths)."""
    total = 0.0
    for i in range(0, len(flat) - 3, 2):
        lat1, lon1, lat2, lon2 = flat[i], flat[i + 1], flat[i + 2], flat[i + 3]
        dy = (lat2 - lat1) * 111_320.0
        dx = (lon2 - lon1) * 111_320.0 * math.cos(math.radians((lat1 + lat2) / 2))
        total += math.hypot(dx, dy)
    return total


def is_ferry(tags, osm_type, flat=None):
    """A ferry way short enough for the game (needs its geometry [flat] to tell)."""
    if osm_type != "w" or tags.get("route") != "ferry" or flat is None:
        return False
    if tags.get("access") in ("no", "private") or tags.get("foot") == "no":
        return False
    return len(flat) >= 4 and line_length_m(flat) <= MAX_FERRY_METERS


def is_road(tags, osm_type, flat=None):
    return osm_type == "w" and (tags.get("highway") in HIGHWAYS or is_ferry(tags, osm_type, flat))


# --- Seek index (see SEEK INDEX above; the game's SeekConfig.FILTERS) ---
SEEK_INDEX_VERSION = 1
SEEK_INDEX_ZOOM = 12
SEEK_ADDRESS_ZOOM = 20

# Codes are positions in this list (from 1). Only ever append: the game has
# the same list (SeekConfig.SEEK_INDEX_TYPES).
SEEK_TYPES = [
    "FIELD", "VINEYARD", "ORCHARD", "FOREST", "WATER", "PASTURE", "QUARRY", "GREENHOUSE", "FLOWERBED",
    "ALLOTMENT", "FARMYARD", "HEATH", "BOG", "BICYCLE_PARKING", "SCRAPYARD", "CHURCH", "SHOP", "SUPERMARKET",
    "MINE", "MUSEUM", "FUEL_STATION", "OIL_TANK", "OIL_WELL", "WINDMILL", "BAKERY", "SAWMILL", "TAILOR",
    "SMELTER", "FLORIST", "BICYCLE_SHOP", "RESTAURANT", "BUTCHER", "DEPARTMENT_STORE", "GARAGE", "CARPENTER",
    "SPINNING_MILL", "PUB", "NIGHTCLUB", "OIL_REFINERY", "VETERINARY", "POLICE_STATION", "FIRE_STATION",
    "TOWN_HALL", "LIBRARY", "COMMUNITY_CENTRE", "SCHOOL", "INDUSTRIAL",
    # Since game 1.7.1.
    "PERFUMERY", "SHOE_SHOP", "MOBILE_SHOP", "ELECTRONICS_SHOP", "WATER_TAP",
    # Since game 1.9.7.
    "BAR",
    # Since game 2.0.8: places, in the index only (see PLACES above; place_seek_entry()).
    "VILLAGE", "TOWN", "CITY",
    # Since game 2.0.13: opticians (shop=optician, the game's glass chain). The
    # shops were already in the tiles (all shop=* are kept); only the kind is new.
    "OPTICIAN",
    # Since game 2.0.15: bookstores (shop=books) and toy stores (shop=toys), the
    # game's paper chain (2.0.14). Already in the tiles; only the kinds are new.
    "BOOKSTORE", "TOY_STORE",
    # Since game 5.0.12: hairdressers (shop=hairdresser), beauty salons (shop=beauty)
    # and interior stores (shop=interior_decoration), the game's 5.0.11 workshops.
    # Already in the tiles; only the kinds are new.
    "HAIRDRESSER", "BEAUTY_SALON", "INTERIOR_STORE",
    # Since game 5.0.13: pet shops (shop=pet), gift shops (shop=gift), jewellers
    # (shop=jewelry / jewellery) and ice cream parlours (amenity=ice_cream, letter
    # "x", or shop=ice_cream). Only amenity=ice_cream is new in the tiles.
    "PET_SHOP", "GIFT_SHOP", "JEWELLER", "ICE_CREAM_PARLOUR",
    # Since game 6.0.17: chemists (shop=chemist, drugstores), the game's new
    # workshop. Already in the tiles; only the kind is new.
    "CHEMIST",
    # Since game 11.0.7: ferries (the "r" ferry ways of game 10.0.4, see
    # is_ferry()), so the game can load the ferries within 5 km of its bases
    # without reading every tile there. Index only (see FERRIES IN THE INDEX).
    "FERRY",
    # Since game 23.0.6: statues (STATUE_TAGS), new in the tiles (letter "s").
    "STATUE",
]
SEEK_CODE = {name: i + 1 for i, name in enumerate(SEEK_TYPES)}

# The game's CivicConfig.CHURCH_RELIGIONS / CHURCH_BUILDINGS (since game 17.0.7: mosques and temples).
CHURCH_RELIGIONS = {"christian", "muslim", "buddhist", "hindu", "shinto", "jain", "sikh", "taoist"}
CHURCH_BUILDINGS = {"church", "chapel", "cathedral", "mosque", "temple"}


def seek_matches(tags, osm_type):
    """The kinds of SeekConfig.FILTERS this object matches, each with its block:
    [(kind, "p" | "a")]. "p": the points block (nwr[...], relation[natural=water]),
    "a": the areas block (way[...], relation[type=multipolygon][...])."""
    out = []
    g = tags.get
    landuse, natural, leisure = g("landuse"), g("natural"), g("leisure")
    amenity, shop, building = g("amenity"), g("shop"), g("building")
    man_made, craft, industrial = g("man_made"), g("craft"), g("industrial")

    if osm_type == "w":
        if landuse in ("farmland", "greenhouse_horticulture", "plant_nursery"):
            out.append(("FIELD", "a"))
        if landuse == "vineyard":
            out.append(("VINEYARD", "a"))
        if landuse == "orchard":
            out.append(("ORCHARD", "a"))
        if landuse == "forest" or natural in ("wood", "tree_row") or leisure == "park":
            out.append(("FOREST", "a"))
        if natural == "water":
            out.append(("WATER", "a"))
        if landuse == "meadow":
            out.append(("PASTURE", "a"))
        if landuse == "quarry":
            out.append(("QUARRY", "a"))
        if building == "greenhouse":
            out.append(("GREENHOUSE", "a"))
        if landuse == "flowerbed" or leisure == "garden":
            out.append(("FLOWERBED", "a"))
        if landuse == "allotments":
            out.append(("ALLOTMENT", "a"))
        if landuse == "farmyard":
            out.append(("FARMYARD", "a"))
        if natural == "heath" or landuse == "heath":
            out.append(("HEATH", "a"))
        if natural == "wetland":
            out.append(("BOG", "a"))
    if osm_type == "r":
        if g("type") == "multipolygon" and (landuse == "forest" or natural == "wood" or leisure == "park"):
            out.append(("FOREST", "a"))
        if natural == "water":
            out.append(("WATER", "p"))

    def point(kind):
        out.append((kind, "p"))

    if amenity == "bicycle_parking" and (
        overpass_number(g("capacity", "")) >= BICYCLE_PARKING_MIN_CAPACITY or g("bicycle_parking") in BICYCLE_PARKING_KINDS
    ):
        point("BICYCLE_PARKING")
    if industrial == "scrap_yard" or (amenity == "recycling" and g("recycling_type") == "centre"):
        point("SCRAPYARD")
    # Since game 17.0.7 mosques and temples count as churches too (CivicConfig.CHURCH_RELIGIONS /
    # CHURCH_BUILDINGS; older games simply get a few more candidates).
    if (amenity == "place_of_worship" and g("religion") in CHURCH_RELIGIONS) or building in CHURCH_BUILDINGS:
        point("CHURCH")
    if shop is not None or building in ("retail", "commercial"):
        point("SHOP")
    if shop in ("supermarket", "convenience", "greengrocer") or building == "supermarket" or \
            amenity in ("fast_food", "cafe", "food_court"):
        point("SUPERMARKET")
    if industrial == "mine":
        point("MINE")
    if g("tourism") == "museum":
        point("MUSEUM")
    if amenity == "fuel":
        point("FUEL_STATION")
    if man_made == "storage_tank" and g("content") in TANK_CONTENTS:
        point("OIL_TANK")
    if man_made == "petroleum_well":
        point("OIL_WELL")
    if man_made == "windmill" or building == "windmill":
        point("WINDMILL")
    if shop == "bakery" or craft == "bakery":
        point("BAKERY")
    if craft in ("sawmill", "carpenter") or shop in ("hardware", "doityourself"):
        point("SAWMILL")
    if shop in ("clothes", "tailor") or craft == "tailor":
        point("TAILOR")
    if craft in ("blacksmith", "metal_construction", "welder") or man_made == "works":
        point("SMELTER")
    if shop == "florist":
        point("FLORIST")
    if shop == "bicycle":
        point("BICYCLE_SHOP")
    if amenity == "restaurant":
        point("RESTAURANT")
    if shop == "butcher":
        point("BUTCHER")
    if shop in ("houseware", "department_store", "variety_store"):
        point("DEPARTMENT_STORE")
    if shop in ("car_repair", "car"):
        point("GARAGE")
    if shop == "furniture":
        point("CARPENTER")
    if shop in ("fabric", "wool", "sewing"):
        point("SPINNING_MILL")
    if amenity == "pub":
        point("PUB")
    if amenity == "nightclub":
        point("NIGHTCLUB")
    if amenity == "bar":  # since game 1.9.7
        point("BAR")
    if industrial in ("refinery", "oil", "petroleum"):
        point("OIL_REFINERY")
    if amenity == "veterinary":
        point("VETERINARY")
    if amenity == "police":
        point("POLICE_STATION")
    if amenity == "fire_station" or building == "fire_station":
        point("FIRE_STATION")
    if amenity == "townhall":
        point("TOWN_HALL")
    if amenity == "library":
        point("LIBRARY")
    if amenity == "community_centre":
        point("COMMUNITY_CENTRE")
    if amenity in ("school", "college", "university"):
        point("SCHOOL")
    if building == "industrial":
        point("INDUSTRIAL")
    # Since game 1.7.1.
    if shop == "perfumery":
        point("PERFUMERY")
    if shop == "shoes":
        point("SHOE_SHOP")
    if shop in ("mobile_phone", "telecommunication"):
        point("MOBILE_SHOP")
    if shop == "electronics":
        point("ELECTRONICS_SHOP")
    if amenity == "drinking_water":
        point("WATER_TAP")
    # Since game 2.0.13.
    if shop == "optician":
        point("OPTICIAN")
    # Since game 2.0.15.
    if shop == "books":
        point("BOOKSTORE")
    if shop == "toys":
        point("TOY_STORE")
    # Since game 5.0.12.
    if shop == "hairdresser":
        point("HAIRDRESSER")
    if shop == "beauty":
        point("BEAUTY_SALON")
    if shop == "interior_decoration":
        point("INTERIOR_STORE")
    # Since game 5.0.13.
    if shop == "pet":
        point("PET_SHOP")
    if shop == "gift":
        point("GIFT_SHOP")
    if shop in ("jewelry", "jewellery"):
        point("JEWELLER")
    if amenity == "ice_cream" or shop == "ice_cream":
        point("ICE_CREAM_PARLOUR")
    # Since game 6.0.17.
    if shop == "chemist":
        point("CHEMIST")
    # Since game 23.0.6.
    if is_statue(tags):
        point("STATUE")
    return out


# Since game 2.0.8 (see PLACES): place=* value -> Seek kind, and the tags kept.
PLACE_SEEK_KINDS = {"village": "VILLAGE", "town": "TOWN", "city": "CITY"}
PLACE_TAGS_KEPT = ("name", "place", "population")


def place_seek_entry(osm_id, tags, lat, lon):
    """((z, x, y), entry) of a named village / town / city node, or None."""
    kind = PLACE_SEEK_KINDS.get(tags.get("place"))
    if kind is None or not tags.get("name"):
        return None
    kept = {k: tags[k] for k in PLACE_TAGS_KEPT if k in tags}
    return seek_address(SEEK_CODE[kind], lat, lon), {"t": "n", "id": osm_id, "c": [lat, lon], "tags": kept}


def seek_address(code, lat, lon):
    """(z, x, y) of the index tile of kind [code] for an object centred at (lat, lon)."""
    n = 1 << SEEK_INDEX_ZOOM
    x, y = tile_xy(lat, lon, n)
    return SEEK_ADDRESS_ZOOM, code * n + clamp(int(x), n), clamp(int(y), n)


def ferry_seek_entry(element):
    """FERRIES IN THE INDEX (since game 11.0.7): ((z, x, y), entry) of a ferry
    way that is a road (letter "r", route=ferry, see is_ferry()), or None. The
    entry holds the two landings, "g": [lat0, lon0, lat1, lon1], and sits at the
    middle between them ("c"); of the tags only the name is kept."""
    tags = element.get("tags", {})
    g = element.get("g") or []
    if element.get("t") != "w" or "r" not in element.get("k", "") or tags.get("route") != "ferry" or len(g) < 4:
        return None
    a, b = [g[0], g[1]], [g[-2], g[-1]]
    c = [round((a[0] + b[0]) / 2, 7), round((a[1] + b[1]) / 2, 7)]
    kept = {k: tags[k] for k in ("name",) if k in tags}
    return seek_address(SEEK_CODE["FERRY"], c[0], c[1]), {"t": "w", "id": element["id"], "c": c, "g": a + b, "tags": kept}


def seek_entries(element):
    """The index entries of a tile element (needs "t", "id", "k", "tags", "c"):
    [((z, x, y), entry)], one per kind of SeekConfig.FILTERS it matches. Only
    objects the discovery itself returns (letters p, q, v, w, x, a) are indexed,
    plus (since game 11.0.7) ferries (ferry_seek_entry())."""
    ferry = ferry_seek_entry(element)
    if ferry is not None:
        return [ferry]
    kinds = element.get("k", "")
    if not (has_point_letter(kinds) or "a" in kinds) or "c" not in element:
        return []
    lat, lon = element["c"]
    result = []
    seen = set()
    for name, block in seek_matches(element.get("tags", {}), element["t"]):
        if name in seen:
            continue
        seen.add(name)
        if block == "p":
            entry = {"t": element["t"], "id": element["id"], "c": element["c"], "tags": element["tags"]}
        else:
            entry = {"t": element["t"], "id": element["id"], "c": element["c"], "m": 1}
        result.append((seek_address(SEEK_CODE[name], lat, lon), entry))
    return result


# --- Tile maths (web mercator, as PMTiles / slippy maps) ---
MAX_LAT = 85.0511287798


def is_address_point(tags):
    """True for a node that is only an address (see ADDRESS POINTS)."""
    if not tags.get("addr:housenumber"):
        return False
    for k in tags:
        if k.startswith("addr:"):
            continue
        if k.split(":")[0] not in ADDRESS_POINT_EXTRA_KEYS:
            return False
    return True


class AddressPoints:
    """The address points of a region, in a coarse grid (see ADDRESS POINTS)."""

    def __init__(self):
        self.lat = array("d")
        self.lon = array("d")
        self.numbers = []
        self.streets = []
        self.cells = {}

    def __len__(self):
        return len(self.numbers)

    @staticmethod
    def cell(lat, lon):
        return int(math.floor(lat / ADDRESS_GRID_DEGREES)), int(math.floor(lon / ADDRESS_GRID_DEGREES))

    def add(self, lat, lon, number, street):
        i = len(self.numbers)
        self.lat.append(lat)
        self.lon.append(lon)
        self.numbers.append(number)
        self.streets.append(street)
        self.cells.setdefault(self.cell(lat, lon), []).append(i)

    def inside(self, flat):
        """Indices of the address points inside the closed outline [flat] (lat, lon, ...) or on one of its corners."""
        lats, lons = flat[0::2], flat[1::2]
        s, n_, w, e = min(lats), max(lats), min(lons), max(lons)
        (c0, d0), (c1, d1) = self.cell(s, w), self.cell(n_, e)
        corners = set(zip(lats, lons))
        found = []
        for ci in range(c0, c1 + 1):
            for di in range(d0, d1 + 1):
                for i in self.cells.get((ci, di), ()):
                    la, lo = self.lat[i], self.lon[i]
                    if la < s or la > n_ or lo < w or lo > e:
                        continue
                    if (la, lo) in corners or point_in_ring(la, lo, lats, lons):
                        found.append(i)
        return found


def point_in_ring(lat, lon, lats, lons):
    """Ray casting: is (lat, lon) inside the ring given as parallel lists?"""
    inside = False
    j = len(lats) - 1
    for i in range(len(lats)):
        if (lats[i] > lat) != (lats[j] > lat) and \
                lon < (lons[j] - lons[i]) * (lat - lats[i]) / (lats[j] - lats[i]) + lons[i]:
            inside = not inside
        j = i
    return inside


def house_cell(lat, lon):
    return int(math.floor(lat / HOUSE_CELL_DEGREES)), int(math.floor(lon / HOUSE_CELL_DEGREES))


def read_address_points(path, stats):
    """Pass 1b: every address point of the file (see ADDRESS POINTS), and per
    square the buildings and addresses (see HOUSE-SIZED BUILDINGS).
    Returns (points, {square: address share})."""
    points = AddressPoints()
    buildings = {}   # square -> [buildings, with their own house number]
    for obj in osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY):
        if not obj.tags:
            continue
        if obj.is_way():
            if "building" not in obj.tags:
                continue
            loc = next((nd.location for nd in obj.nodes if nd.location.valid()), None)
            if loc is None:
                continue
            c = buildings.setdefault(house_cell(deg(loc.y), deg(loc.x)), [0, 0])
            c[0] += 1
            if "addr:housenumber" in obj.tags:
                c[1] += 1
            continue
        if not obj.location.valid() or "addr:housenumber" not in obj.tags:
            continue
        tags = {t.k: t.v for t in obj.tags}
        if not is_address_point(tags):
            continue
        points.add(deg(obj.location.y), deg(obj.location.x), tags["addr:housenumber"], tags.get("addr:street", ""))
    stats.count("address_points", len(points))
    point_counts = {}
    for i in range(len(points)):
        cell = house_cell(points.lat[i], points.lon[i])
        point_counts[cell] = point_counts.get(cell, 0) + 1
    shares = {cell: min(1.0, (own + point_counts.get(cell, 0)) / total)
              for cell, (total, own) in buildings.items() if total}
    stats.count("house_squares_few_addresses", sum(1 for v in shares.values() if v < HOUSE_ADDRESS_SHARE_BELOW))
    return points, shares


def ring_area_m2(flat):
    """Footprint of a closed outline (lat, lon, ...) in square metres (flat-earth, fine for a building)."""
    lat0 = flat[0]
    k = 111320.0
    c = math.cos(math.radians(lat0))
    s = 0.0
    n = len(flat) // 2
    for i in range(n):
        j = (i + 1) % n
        s += (flat[2 * i + 1] * c) * flat[2 * j] - (flat[2 * j + 1] * c) * flat[2 * i]
    return abs(s) / 2 * k * k


def with_house_size(tags, flat, shares, stats):
    """[tags] plus carryolia:house_sized=1 for a plain, house-sized building=yes
    in a square with few addresses (see HOUSE-SIZED BUILDINGS); else [tags]."""
    if not shares or tags.get("building") != "yes" or tags.get("addr:housenumber"):
        return tags
    if any(k in tags for k in NOT_A_HOME_KEYS):
        return tags
    if len(flat) < 8 or flat[0] != flat[-2] or flat[1] != flat[-1]:
        return tags
    share = shares.get(house_cell(flat[0], flat[1]))
    if share is None or share >= HOUSE_ADDRESS_SHARE_BELOW:
        return tags
    if not (HOUSE_MIN_M2 <= ring_area_m2(flat) <= HOUSE_MAX_M2):
        return tags
    tags = dict(tags)
    tags["carryolia:house_sized"] = "1"
    stats.count("buildings_house_sized")
    return tags


def with_point_address(tags, flat, points, stats):
    """[tags] of a building way, with the house numbers of the address points
    inside it when it has none of its own (see ADDRESS POINTS); else [tags]."""
    if points is None or not len(points) or "building" not in tags or tags.get("addr:housenumber"):
        return tags
    if len(flat) < 8 or flat[0] != flat[-2] or flat[1] != flat[-1]:
        return tags  # not a closed outline
    found = points.inside(flat)
    if not found:
        return tags
    numbers = []
    for i in found:
        if points.numbers[i] not in numbers:
            numbers.append(points.numbers[i])
    tags = dict(tags)
    tags["addr:housenumber"] = ";".join(numbers[:ADDRESS_MAX_NUMBERS])
    street = next((points.streets[i] for i in found if points.streets[i]), "")
    if street and not tags.get("addr:street"):
        tags["addr:street"] = street
    tags["carryolia:address"] = "point"
    stats.count("buildings_with_point_address")
    return tags


def tile_xy(lat, lon, n):
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


def clamp(i, n):
    return 0 if i < 0 else (n - 1 if i >= n else i)


def segment_tiles(out, x0, y0, x1, y1, n, depth=0):
    """Every tile the segment (in tile units) passes through, plus at most a few neighbours."""
    tx0, tx1 = sorted((clamp(int(x0), n), clamp(int(x1), n)))
    ty0, ty1 = sorted((clamp(int(y0), n), clamp(int(y1), n)))
    if (tx1 - tx0 <= 1 and ty1 - ty0 <= 1) or depth > 24:
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                out.add((tx, ty))
        return
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    segment_tiles(out, x0, y0, mx, my, n, depth + 1)
    segment_tiles(out, mx, my, x1, y1, n, depth + 1)


def line_tiles(flat, n):
    """Tiles of a flat [lat, lon, ...] line; per segment, so the result can be split per tile."""
    out = set()
    pts = [tile_xy(flat[i], flat[i + 1], n) for i in range(0, len(flat), 2)]
    if len(pts) == 1:
        out.add((clamp(int(pts[0][0]), n), clamp(int(pts[0][1]), n)))
        return out, pts
    for i in range(len(pts) - 1):
        segment_tiles(out, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], n)
    return out, pts


def line_pieces(lines, n):
    """For flat lines: every tile they cross, and per tile the runs of segments inside it."""
    pieces = {}
    tiles_all = set()
    for flat in lines:
        flat = list(flat)
        pts = [tile_xy(flat[i], flat[i + 1], n) for i in range(0, len(flat), 2)]
        prev = set()
        for i in range(len(pts) - 1):
            seg = set()
            segment_tiles(seg, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], n)
            for t in seg:
                runs = pieces.setdefault(t, [])
                a = flat[2 * i: 2 * i + 2]
                bpt = flat[2 * i + 2: 2 * i + 4]
                if t in prev and runs and runs[-1][-2:] == a:
                    runs[-1].extend(bpt)
                else:
                    runs.append(a + bpt)
            prev = seg
            tiles_all |= seg
    return tiles_all, pieces


def bounds_of(flat):
    lats = flat[0::2]
    lons = flat[1::2]
    return [min(lats), min(lons), max(lats), max(lons)]


def centre_of(b):
    return [round((b[0] + b[2]) / 2.0, 7), round((b[1] + b[3]) / 2.0, 7)]


def deg(e7):
    return round(e7 / 1e7, 7)


try:
    import orjson

    def dumps(obj):
        return orjson.dumps(obj).decode("utf-8")
except ImportError:  # slower, same result
    def dumps(obj):
        return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


class Stats:
    def __init__(self):
        self.started = time.time()
        self.phases = {}
        self.counts = {}
        self.bytes_by_kind = {}
        self.min_lat = 90.0
        self.min_lon = 180.0
        self.max_lat = -90.0
        self.max_lon = -180.0

    def count(self, key, by=1):
        self.counts[key] = self.counts.get(key, 0) + by

    def extent(self, b):
        self.min_lat = min(self.min_lat, b[0])
        self.min_lon = min(self.min_lon, b[1])
        self.max_lat = max(self.max_lat, b[2])
        self.max_lon = max(self.max_lon, b[3])


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class LineSink:
    """Collects '<tile id>\t<element json>' lines in a gzip file, for sorting by tile."""

    def __init__(self, path, zoom, stats):
        self.f = gzip.open(path, "wt", compresslevel=1, encoding="utf-8")
        self.zoom = zoom
        self.stats = stats

    def add(self, tiles, element_json, kind):
        for tx, ty in tiles:
            tid = zxy_to_tileid(self.zoom, tx, ty)
            self.f.write(f"{tid:020d}\t{element_json}\n")
        self.stats.count("lines", len(tiles))
        self.stats.bytes_by_kind[kind] = self.stats.bytes_by_kind.get(kind, 0) + len(element_json) * len(tiles)

    def add_object(self, osm_type, osm_id, element_json, kind):
        """A shared object: stored once, at its own address."""
        z, x, y = object_address(osm_type, osm_id)
        tid = zxy_to_tileid(z, x, y)
        self.f.write(f"{tid:020d}\t{element_json}\n")
        self.stats.count("lines")
        self.stats.count("shared_objects")
        self.stats.bytes_by_kind["shared"] = self.stats.bytes_by_kind.get("shared", 0) + len(element_json)

    def add_seek(self, element):
        """The element's Seek index entries (see SEEK INDEX)."""
        for (z, x, y), entry in seek_entries(element):
            text = dumps(entry)
            self.f.write(f"{zxy_to_tileid(z, x, y):020d}\t{text}\n")
            self.stats.count("seek_entries")
            self.stats.bytes_by_kind["seek"] = self.stats.bytes_by_kind.get("seek", 0) + len(text)

    def add_place(self, osm_id, tags, lat, lon):
        """Since game 2.0.8: a named village / town / city node into the Seek index (see PLACES)."""
        found = place_seek_entry(osm_id, tags, lat, lon)
        if found is None:
            return
        (z, x, y), entry = found
        text = dumps(entry)
        self.f.write(f"{zxy_to_tileid(z, x, y):020d}\t{text}\n")
        self.stats.count("seek_entries")
        self.stats.count("places")
        self.stats.bytes_by_kind["seek"] = self.stats.bytes_by_kind.get("seek", 0) + len(text)

    def add_stub(self, element, pieces, kind):
        """The tile entries of a shared object: per tile, its outline pieces there."""
        for t, runs in pieces.items():
            element["f"] = runs
            self.add([t], dumps(element), kind)
        element.pop("f", None)

    def close(self):
        self.f.close()


def read_relations(path, stats):
    """Pass 1: the relations the game asks for, and which member ways they need."""
    wanted = {}
    needed_ways = set()
    for rel in osmium.FileProcessor(path, osmium.osm.RELATION):
        tags = {t.k: t.v for t in rel.tags}
        kind = point_kind(tags, "r") + ("a" if is_area(tags, "r") else "")
        if not kind:
            continue
        members = [(m.ref, m.role) for m in rel.members if m.type == "w"]
        if not members:
            continue
        wanted[rel.id] = (kind, tags, members)
        needed_ways.update(ref for ref, _ in members)
    stats.count("relations_wanted", len(wanted))
    return wanted, needed_ways


def object_tiles(flat, n):
    """Tiles of a flat [lat, lon, ...] line. Small objects (most buildings) take a shortcut:
    every tile of their bounding box (at most 2 x 2); bigger ones go segment by segment."""
    lats = flat[0::2]
    lons = flat[1::2]
    x0, y0 = tile_xy(max(lats), min(lons), n)
    x1, y1 = tile_xy(min(lats), max(lons), n)
    tx0, tx1 = clamp(int(x0), n), clamp(int(x1), n)
    ty0, ty1 = clamp(int(y0), n), clamp(int(y1), n)
    if tx1 - tx0 <= 1 and ty1 - ty0 <= 1:
        return [(tx, ty) for tx in range(tx0, tx1 + 1) for ty in range(ty0, ty1 + 1)]
    tiles, _ = line_tiles(flat, n)
    return tiles


def nodes_and_ways_worker(path, zoom, needed_ways, workers, index, lines_path):
    """Pass 2, one of [workers] processes: the nodes and ways whose id % workers == index.

    Reads a file whose ways already carry their node coordinates
    (osmium add-locations-to-ways), so no location index is needed here.
    Returns the counts, the extent and the geometry of relation member ways it saw."""
    n = 1 << zoom
    stats = Stats()
    sink = LineSink(lines_path, zoom, stats)
    member_geometry = {}
    seen = 0
    last_log = time.time()
    for obj in osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY):
        if obj.id % workers != index:
            continue
        seen += 1
        if index == 0 and time.time() - last_log > 60:
            log(f"  worker 0: {seen:,} objects, {stats.counts.get('lines', 0):,} tile entries")
            last_log = time.time()

        if obj.is_node():
            if not obj.tags:
                continue
            tags = {t.k: t.v for t in obj.tags}
            # Since game 2.0.8: places go into the Seek index only (see PLACES).
            if "place" in tags and obj.location.valid():
                sink.add_place(obj.id, tags, deg(obj.location.y), deg(obj.location.x))
            kind = point_kind(tags, "n")
            if not kind or not obj.location.valid():
                continue
            lat, lon = deg(obj.location.y), deg(obj.location.x)
            tx, ty = tile_xy(lat, lon, n)
            element = {"t": "n", "id": obj.id, "k": kind, "tags": tags, "c": [lat, lon]}
            stats.extent([lat, lon, lat, lon])
            stats.count("nodes_" + kind)
            sink.add([(clamp(int(tx), n), clamp(int(ty), n))], dumps(element), kind)
            sink.add_seek(element)
            continue

        # A way.
        node_ids = []
        flat = []
        for nd in obj.nodes:
            loc = nd.location
            if loc.valid():
                node_ids.append(nd.ref)
                flat.append(deg(loc.y))
                flat.append(deg(loc.x))
        if obj.id in needed_ways and len(flat) >= 4:
            member_geometry[obj.id] = array("d", flat)
        if not obj.tags or len(flat) < 2:
            continue
        tags = {t.k: t.v for t in obj.tags}
        # Since game 6.0.12: house numbers from the address points inside (see ADDRESS POINTS).
        tags = with_point_address(tags, flat, ADDRESS_POINTS, stats)
        tags = with_house_size(tags, flat, ADDRESS_SHARES, stats)
        kind = point_kind(tags, "w") + ("a" if is_area(tags, "w") else "") + \
               ("r" if is_road(tags, "w", flat) else "")
        if not kind:
            continue
        element = {"t": "w", "id": obj.id, "k": kind, "tags": tags, "g": flat}
        if has_point_letter(kind) or "a" in kind:
            b = bounds_of(flat)
            element["b"] = b
            element["c"] = centre_of(b)
            stats.extent(b)
        if "r" in kind:
            element["n"] = node_ids
        for letter in kind:
            stats.count("ways_" + letter)
        sink.add_seek(element)
        tiles = object_tiles(flat, n)
        if kind == "a" and len(flat) // 2 >= SHARE_MIN_POINTS and len(tiles) >= SHARE_MIN_TILES:
            # Stored once; the tiles get a stub with their outline pieces.
            sink.add_object("w", obj.id, dumps(element), kind)
            tiles_all, pieces = line_pieces([flat], n)
            stub = {"t": "w", "id": obj.id, "k": kind, "tags": tags, "b": element["b"], "c": element["c"], "obj": 1}
            sink.add_stub(stub, pieces, kind)
            stats.count("ways_shared")
        else:
            sink.add(tiles, dumps(element), kind)
    sink.close()
    return {"counts": stats.counts, "bytes_by_kind": stats.bytes_by_kind,
            "extent": [stats.min_lat, stats.min_lon, stats.max_lat, stats.max_lon],
            "member_geometry": member_geometry}


_WORKER_ARGS = None

# Since game 6.0.12: the region's address points (read in pass 1b, before the
# workers are forked, so every worker shares them; None = none / skipped),
# and the address share per square (see HOUSE-SIZED BUILDINGS).
ADDRESS_POINTS = None
ADDRESS_SHARES = None


def _run_worker(index):
    path, zoom, needed_ways, workers, tmp_dir = _WORKER_ARGS
    return nodes_and_ways_worker(path, zoom, needed_ways, workers, index,
                                 os.path.join(tmp_dir, f"lines-{index}.gz"))


def read_nodes_and_ways(path, zoom, needed_ways, workers, tmp_dir, stats):
    """Pass 2 over [workers] processes; returns the relation member geometry."""
    global _WORKER_ARGS
    _WORKER_ARGS = (path, zoom, needed_ways, workers, tmp_dir)
    if workers == 1:
        results = [_run_worker(0)]
    else:
        import multiprocessing
        with multiprocessing.get_context("fork").Pool(workers) as pool:
            results = pool.map(_run_worker, range(workers))
    member_geometry = {}
    for r in results:
        for k, v in r["counts"].items():
            stats.count(k, v)
        for k, v in r["bytes_by_kind"].items():
            stats.bytes_by_kind[k] = stats.bytes_by_kind.get(k, 0) + v
        if r["extent"][0] <= r["extent"][2]:
            stats.extent(r["extent"])
        member_geometry.update(r["member_geometry"])
    return member_geometry


def write_relations(wanted, member_geometry, zoom, sink, stats):
    """Pass 3: relations, with member geometry ("a") or per-tile outline pieces ("p" only, or too big)."""
    n = 1 << zoom
    for rel_id, (kind, tags, members) in wanted.items():
        geoms = [(ref, role, member_geometry.get(ref)) for ref, role in members]
        geoms = [(ref, role, g) for ref, role, g in geoms if g is not None and len(g) >= 4]
        if not geoms:
            stats.count("relations_without_geometry")
            continue
        all_lats = [v for _, _, g in geoms for v in g[0::2]]
        all_lons = [v for _, _, g in geoms for v in g[1::2]]
        b = [min(all_lats), min(all_lons), max(all_lats), max(all_lons)]
        stats.extent(b)
        points = sum(len(g) // 2 for _, _, g in geoms)
        big = "a" in kind and points > MAX_FOREST_RELATION_POINTS
        element = {"t": "r", "id": rel_id, "k": kind, "tags": tags, "c": centre_of(b), "b": b}
        sink.add_seek(element)

        # Which tiles each member passes through, and the pieces inside each tile.
        tiles_all, pieces = line_pieces([g for _, _, g in geoms], n)

        if "a" in kind and not big:
            members = [{"r": ref, "o": role, "g": list(g)} for ref, role, g in geoms]
            if points >= SHARE_MIN_POINTS and len(tiles_all) >= SHARE_MIN_TILES:
                # Stored once; the tiles get a stub with their outline pieces.
                sink.add_object("r", rel_id, dumps(dict(element, m=members)), kind)
                sink.add_stub(dict(element, obj=1), pieces, kind)
                stats.count("relations_shared")
            else:
                element["m"] = members
                sink.add(tiles_all, dumps(element), kind)
        else:
            if big:
                element["big"] = 1
                stats.count("relations_big")
            for t in tiles_all:
                element["f"] = pieces[t]
                sink.add([t], dumps(element), kind)
            element.pop("f", None)
        stats.count("relations_" + kind)
        stats.count("relation_tile_entries", len(tiles_all))


class PartWriter:
    """Writes tiles (in tile-id order) into PMTiles parts below max_bytes each."""

    def __init__(self, out_dir, name, zoom, max_bytes, metadata):
        self.out_dir = out_dir
        self.name = name
        self.zoom = zoom
        self.max_bytes = max_bytes
        self.metadata = metadata
        self.parts = []
        self.writer = None
        self.file = None
        self.part_info = None

    def _open(self):
        index = len(self.parts) + 1
        filename = f"{self.name}-{index:02d}.pmtiles"
        self.file = open(os.path.join(self.out_dir, filename), "wb")
        self.writer = Writer(self.file)
        self.part_info = {"file": filename, "min_tile": None, "max_tile": None, "tiles": 0,
                          "bounds": [90.0, 180.0, -90.0, -180.0]}

    def _close(self):
        info = self.part_info
        b = info["bounds"]
        header = {
            "tile_type": TileType.UNKNOWN,
            "tile_compression": Compression.GZIP,
            "min_lon_e7": int(b[1] * 1e7), "min_lat_e7": int(b[0] * 1e7),
            "max_lon_e7": int(b[3] * 1e7), "max_lat_e7": int(b[2] * 1e7),
            "center_zoom": self.zoom,
            "center_lon_e7": int((b[1] + b[3]) / 2 * 1e7), "center_lat_e7": int((b[0] + b[2]) / 2 * 1e7),
        }
        self.writer.finalize(header, dict(self.metadata, part=info["file"]))
        self.file.close()
        info["bytes"] = os.path.getsize(os.path.join(self.out_dir, info["file"]))
        self.parts.append(info)
        self.writer = None

    def add(self, tile_id, data):
        # Room for the directories (a few MB at most) is kept free.
        reserve = min(64_000_000, self.max_bytes // 20)
        if self.writer is not None and self.writer.offset + len(data) > self.max_bytes - reserve:
            self._close()
        if self.writer is None:
            self._open()
        self.writer.write_tile(tile_id, data)
        info = self.part_info
        if info["min_tile"] is None:
            info["min_tile"] = tile_id
        info["max_tile"] = tile_id
        info["tiles"] += 1
        z, x, y = tileid_to_zxy(tile_id)
        if z != self.zoom:
            return  # a shared object: not a place on the map
        n = 1 << z
        lon0 = x / n * 360.0 - 180.0
        lon1 = (x + 1) / n * 360.0 - 180.0
        lat1 = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
        lat0 = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
        b = info["bounds"]
        info["bounds"] = [min(b[0], lat0), min(b[1], lon0), max(b[2], lat1), max(b[3], lon1)]

    def finish(self):
        if self.writer is not None:
            self._close()
        return self.parts


def _compress(item):
    """One tile: its JSON, gzip-compressed (runs in a worker process)."""
    tid, raw = item
    return tid, raw, gzip.compress(raw, compresslevel=9, mtime=0)


def sort_and_write(lines_glob, tmp_dir, part_writer, stats, sort_memory, workers=1):
    """Sorts the tile lines by tile id and writes one gzip JSON per tile (compressed on [workers] processes)."""
    cmd = (f"gzip -dc {lines_glob} | LC_ALL=C sort -S {sort_memory} --parallel=4 "
           f"-T '{tmp_dir}' --compress-program=gzip")
    proc = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, text=True, encoding="utf-8",
                            bufsize=1 << 20)

    def tiles_in_order():
        current = None
        elements = []
        last_line = None
        for line in proc.stdout:
            if line == last_line:
                continue  # the same element twice in one tile
            last_line = line
            tab = line.index("\t")
            tid = int(line[:tab])
            if tid != current:
                if current is not None:
                    yield current, ('{"v":%d,"e":[' % FORMAT_VERSION + ",".join(elements) + "]}").encode("utf-8")
                current = tid
                elements = []
            elements.append(line[tab + 1:-1])
        if current is not None:
            yield current, ('{"v":%d,"e":[' % FORMAT_VERSION + ",".join(elements) + "]}").encode("utf-8")

    largest = (0, None)
    total_raw = 0
    total_gz = 0
    tiles = 0

    def write(tid, raw, data):
        nonlocal largest, total_raw, total_gz, tiles
        part_writer.add(tid, data)
        tiles += 1
        total_raw += len(raw)
        total_gz += len(data)
        if len(data) > largest[0] and tileid_to_zxy(tid)[0] == part_writer.zoom:
            largest = (len(data), tid, len(raw), raw.count(b'"t":'))

    if workers > 1:
        import multiprocessing
        with multiprocessing.get_context("fork").Pool(workers) as pool:
            # imap keeps the order: tiles must be written by tile id.
            for tid, raw, data in pool.imap(_compress, tiles_in_order(), chunksize=32):
                write(tid, raw, data)
    else:
        for item in tiles_in_order():
            write(*_compress(item))
    if proc.wait() != 0:
        raise RuntimeError("sort failed")
    stats.counts["tiles"] = tiles
    stats.counts["tile_bytes_raw"] = total_raw
    stats.counts["tile_bytes_gzip"] = total_gz
    return largest


def main():
    global ADDRESS_POINTS, ADDRESS_SHARES
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="filtered .osm.pbf (see filters.txt)")
    ap.add_argument("--name", required=True, help="region name, used in file names (e.g. netherlands)")
    ap.add_argument("--out-dir", default="out")
    ap.add_argument("--zoom", type=int, default=15)
    ap.add_argument("--max-part-bytes", type=int, default=1_900_000_000,
                    help="largest archive part (GitHub release assets must be under 2 GiB)")
    ap.add_argument("--tmp-dir", default=None, help="room for temporary files (default: next to --out-dir)")
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1, help="processes for the node/way pass")
    ap.add_argument("--sort-memory", default="40%", help="memory for sort(1)")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    tmp_root = args.tmp_dir or os.path.join(args.out_dir, "tmp")
    os.makedirs(tmp_root, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="carryolia-", dir=tmp_root)
    stats = Stats()

    header = osmium.FileProcessor(args.input, osmium.osm.RELATION).header
    osm_timestamp = header.get("osmosis_replication_timestamp", "")

    try:
        t = time.time()
        log("Pass 0/4: node coordinates onto the ways (osmium add-locations-to-ways)")
        located = os.path.join(tmp_dir, "located.osm.pbf")
        subprocess.run(["osmium", "add-locations-to-ways", args.input, "-o", located, "--no-progress"], check=True)
        stats.phases["locations"] = time.time() - t

        t = time.time()
        log("Pass 1/4: relations")
        wanted, needed_ways = read_relations(located, stats)
        stats.phases["relations"] = time.time() - t
        log(f"  {len(wanted):,} relations, {len(needed_ways):,} member ways needed")

        t = time.time()
        if args.name in ADDRESS_POINTS_SKIP_REGIONS:
            log("Pass 1b/4: address points: skipped in this region")
        else:
            log("Pass 1b/4: address points and address share per square")
            ADDRESS_POINTS, ADDRESS_SHARES = read_address_points(located, stats)
            log(f"  {len(ADDRESS_POINTS):,} address points, "
                f"{stats.counts.get('house_squares_few_addresses', 0):,} squares with few addresses")
        stats.phases["address_points"] = time.time() - t

        t = time.time()
        log(f"Pass 2/4: nodes and ways ({args.workers} processes)")
        member_geometry = read_nodes_and_ways(located, args.zoom, needed_ways, args.workers, tmp_dir, stats)
        os.remove(located)
        ADDRESS_POINTS = ADDRESS_SHARES = None
        stats.phases["nodes_ways"] = time.time() - t
        lines_path = os.path.join(tmp_dir, "lines-relations.gz")
        sink = LineSink(lines_path, args.zoom, stats)

        t = time.time()
        log("Pass 3/4: relation geometry")
        write_relations(wanted, member_geometry, args.zoom, sink, stats)
        del member_geometry
        sink.close()
        stats.phases["relation_geometry"] = time.time() - t

        t = time.time()
        log(f"Pass 4/4: sorting {stats.counts.get('lines', 0):,} tile entries and writing tiles")
        metadata = {
            "name": f"Carryolia map data: {args.name}",
            "format": "carryolia-osm-json",
            "format_version": FORMAT_VERSION,
            "zoom": args.zoom,
            "region": args.name,
            "osm_timestamp": osm_timestamp,
            "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "attribution": "© OpenStreetMap contributors",
            "license": "ODbL-1.0 (https://opendatacommons.org/licenses/odbl/)",
        }
        part_writer = PartWriter(args.out_dir, args.name, args.zoom, args.max_part_bytes, metadata)
        largest = sort_and_write(os.path.join(tmp_dir, "lines-*.gz"), tmp_dir, part_writer, stats, args.sort_memory,
                                 workers=args.workers)
        parts = part_writer.finish()
        stats.phases["sort_write"] = time.time() - t
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    c = stats.counts
    tiles = c.get("tiles", 0)
    summary = {
        "region": args.name,
        "zoom": args.zoom,
        "format_version": FORMAT_VERSION,
        "osm_timestamp": osm_timestamp,
        "built": metadata["built"],
        "seconds": {k: round(v, 1) for k, v in stats.phases.items()},
        "seconds_total": round(time.time() - stats.started, 1),
        "counts": c,
        "json_bytes_by_kind": stats.bytes_by_kind,
        "bounds": [stats.min_lat, stats.min_lon, stats.max_lat, stats.max_lon],
        "parts": parts,
        "archive_bytes": sum(p["bytes"] for p in parts),
        "average_tile_gzip_bytes": round(c.get("tile_bytes_gzip", 0) / tiles) if tiles else 0,
        "largest_tile": None,
        # Since game 1.4.17: the archive holds the Seek index (see SEEK INDEX).
        "seek_index": SEEK_INDEX_VERSION,
        "seek_index_zoom": SEEK_INDEX_ZOOM,
    }
    if largest[1] is not None:
        z, x, y = tileid_to_zxy(largest[1])
        nn = 1 << z
        lon = (x + 0.5) / nn * 360.0 - 180.0
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 0.5) / nn))))
        summary["largest_tile"] = {"z": z, "x": x, "y": y, "lat": round(lat, 5), "lon": round(lon, 5),
                                   "gzip_bytes": largest[0], "json_bytes": largest[2], "elements": largest[3]}
    with open(os.path.join(args.out_dir, f"{args.name}.summary.json"), "w") as f:
        json.dump(summary, f, indent=2)

    mb = lambda v: f"{v / 1e6:,.1f} MB"
    print()
    print(f"=== Carryolia map data: {args.name} (zoom {args.zoom}) ===")
    print(f"OSM data as of:   {osm_timestamp or 'unknown'}")
    print(f"Time:             {summary['seconds_total'] / 60:.1f} min  " +
          ", ".join(f"{k} {v / 60:.1f}" for k, v in stats.phases.items()))
    print(f"Archive:          {mb(summary['archive_bytes'])} in {len(parts)} part(s)")
    print(f"Tiles:            {tiles:,}  (average {summary['average_tile_gzip_bytes'] / 1000:.1f} kB gzip)")
    if summary["largest_tile"]:
        lt = summary["largest_tile"]
        print(f"Largest tile:     {lt['gzip_bytes'] / 1000:.0f} kB gzip ({lt['elements']:,} elements) "
              f"at {lt['lat']}, {lt['lon']}")
    print(f"Objects:          {sum(c.get('nodes_' + x, 0) for x in POINT_LETTERS):,} point nodes, "
          f"{sum(c.get('ways_' + x, 0) for x in POINT_LETTERS):,} building ways, "
          f"{c.get('ways_a', 0):,} area ways, {c.get('ways_r', 0):,} roads")
    print(f"Relations:        {c.get('relations_wanted', 0):,} wanted, {c.get('relations_big', 0):,} too big, "
          f"{c.get('relation_tile_entries', 0):,} tile entries")
    print(f"Address points:   {c.get('address_points', 0):,}, house numbers given to "
          f"{c.get('buildings_with_point_address', 0):,} buildings")
    print(f"House-sized:      {c.get('buildings_house_sized', 0):,} plain buildings marked in "
          f"{c.get('house_squares_few_addresses', 0):,} squares with few addresses")
    print(f"Seek index:       {c.get('seek_entries', 0):,} entries (zoom {SEEK_INDEX_ZOOM} squares), "
          f"{c.get('places', 0):,} places")
    print(f"Shared objects:   {c.get('shared_objects', 0):,} ({c.get('ways_shared', 0):,} ways, "
          f"{c.get('relations_shared', 0):,} relations), stored once instead of in every tile")
    total = sum(stats.bytes_by_kind.values()) or 1
    print("JSON by kind:     " + ", ".join(
        f"{k} {v / total * 100:.0f}%" for k, v in sorted(stats.bytes_by_kind.items(), key=lambda kv: -kv[1])))
    for p in parts:
        print(f"  {p['file']}: {mb(p['bytes'])}, {p['tiles']:,} tiles")


if __name__ == "__main__":
    main()
