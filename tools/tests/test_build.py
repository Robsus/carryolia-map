#!/usr/bin/env python3
"""
Self-test for build_tiles.py on a made-up map (no download needed).

1. Writes a synthetic OSM file round a point in the Netherlands: buildings,
   shops, a storage tank with/without the right content, bicycle parkings
   above/below the capacity limit, fields, a tree row, roads (some long and
   diagonal), a forest relation spanning many tiles, a water relation, a forest
   relation too big for the game, and objects the game never asks for.
2. Filters it with osmium tags-filter and builds the archive.
3. Since game 1.4.17: for random 5 km circles and every kind of the Seek
   index, compares what the index delivers with a brute-force search.
4. For hundreds of random circles, compares what the archive delivers (the
   tiles overlapping the circle, then the same "around" distance test) with a
   brute-force search over the original objects. Does the same for road
   bounding boxes. Any difference fails the test.

Usage: python tools/tests/test_build.py [work dir]
"""

import gzip
import json
import math
import os
import random
import subprocess
import sys

import osmium
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import tileid_to_zxy, zxy_to_tileid

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
import build_tiles as bt  # noqa: E402

ZOOM = 15
LAT0, LON0 = 52.09, 5.12
R = 6_378_137.0
random.seed(7)


def offset(lat, lon, dx, dy):
    return lat + math.degrees(dy / R), lon + math.degrees(dx / (R * math.cos(math.radians(lat))))


def to_xy(lat, lon, lat_ref, lon_ref):
    x = math.radians(lon - lon_ref) * R * math.cos(math.radians((lat + lat_ref) / 2))
    y = math.radians(lat - lat_ref) * R
    return x, y


def seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def line_dist(lat, lon, flat):
    pts = [to_xy(flat[i], flat[i + 1], lat, lon) for i in range(0, len(flat), 2)]
    if len(pts) == 1:
        return math.hypot(*pts[0])
    return min(seg_dist(0, 0, *pts[i], *pts[i + 1]) for i in range(len(pts) - 1))


def seg_hits_box(a, b, box):
    """Does segment a-b (lat, lon) touch box (s, w, n, e)? Liang-Barsky clip."""
    s, w, n, e = box
    x0, y0, x1, y1 = a[1], a[0], b[1], b[0]
    t0, t1 = 0.0, 1.0
    dx, dy = x1 - x0, y1 - y0
    for p, q in ((-dx, x0 - w), (dx, e - x0), (-dy, y0 - s), (dy, n - y0)):
        if p == 0:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
    return True


# ---------------------------------------------------------------- synthetic map

class MapMaker:
    def __init__(self):
        self.nodes = {}   # id -> (lat, lon, tags)
        self.ways = {}    # id -> (node ids, tags)
        self.rels = {}    # id -> (members [(type, ref, role)], tags)
        self.next_node = 1
        self.next_way = 1
        self.next_rel = 1

    def node(self, lat, lon, tags=None):
        nid = self.next_node
        self.next_node += 1
        self.nodes[nid] = (round(lat, 7), round(lon, 7), tags or {})
        return nid

    def way(self, coords, tags=None, closed=False):
        ids = [self.node(lat, lon) for lat, lon in coords]
        if closed:
            ids.append(ids[0])
        wid = self.next_way
        self.next_way += 1
        self.ways[wid] = (ids, tags or {})
        return wid

    def rel(self, members, tags):
        rid = self.next_rel
        self.next_rel += 1
        self.rels[rid] = (members, tags)
        return rid

    def write(self, path):
        if os.path.exists(path):
            os.remove(path)
        w = osmium.SimpleWriter(path)
        for nid in sorted(self.nodes):
            lat, lon, tags = self.nodes[nid]
            w.add_node(osmium.osm.mutable.Node(id=nid, location=(lon, lat), tags=tags, version=1))
        for wid in sorted(self.ways):
            ids, tags = self.ways[wid]
            w.add_way(osmium.osm.mutable.Way(id=wid, nodes=ids, tags=tags, version=1))
        for rid in sorted(self.rels):
            members, tags = self.rels[rid]
            w.add_relation(osmium.osm.mutable.Relation(id=rid, members=members, tags=tags, version=1))
        w.close()


def ring(lat, lon, radius, points=8, wobble=0.0):
    out = []
    for i in range(points):
        a = 2 * math.pi * i / points
        r = radius * (1 + wobble * (random.random() - 0.5))
        out.append(offset(lat, lon, r * math.cos(a), r * math.sin(a)))
    return out


def make_map():
    m = MapMaker()
    spread = 6000  # metres round the centre
    rnd = lambda: offset(LAT0, LON0, random.uniform(-spread, spread), random.uniform(-spread, spread))

    for _ in range(3000):  # houses
        lat, lon = rnd()
        m.way(ring(lat, lon, random.uniform(4, 15), 4), {"building": random.choice(["house", "yes", "apartments"])}, closed=True)
    for _ in range(300):  # shops and amenities as nodes
        lat, lon = rnd()
        m.node(lat, lon, random.choice([{"shop": "bakery"}, {"amenity": "cafe"}, {"amenity": "school"},
                                        {"craft": "carpenter"}, {"tourism": "museum"}]))
    # Game 6.0.12: address points (see ADDRESS POINTS in build_tiles.py).
    def square(lat, lon, half):
        return [offset(lat, lon, dx, dy) for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half))]
    lat, lon = offset(LAT0, LON0, 300, 7000)   # outside the random spread
    m.way(square(lat, lon, 6), {"building": "yes", "test": "addr-one"}, closed=True)
    m.node(lat, lon, {"addr:housenumber": "12", "addr:street": "Rue Baudin", "source": "BAN"})
    lat, lon = offset(LAT0, LON0, 330, 7000)
    m.way(square(lat, lon, 6), {"building": "yes", "test": "addr-two"}, closed=True)
    m.node(*offset(lat, lon, -2, 0), {"addr:housenumber": "14", "addr:street": "Rue Baudin"})
    m.node(*offset(lat, lon, 2, 0), {"addr:housenumber": "14bis", "addr:street": "Rue Baudin"})
    lat, lon = offset(LAT0, LON0, 360, 7000)
    m.way(square(lat, lon, 6), {"building": "yes", "addr:housenumber": "3", "test": "addr-own"}, closed=True)
    m.node(lat, lon, {"addr:housenumber": "99"})
    lat, lon = offset(LAT0, LON0, 390, 7000)
    m.way(square(lat, lon, 6), {"building": "yes", "test": "addr-shop"}, closed=True)
    m.node(lat, lon, {"addr:housenumber": "7", "shop": "bakery"})
    lat, lon = offset(LAT0, LON0, 420, 7000)
    corner = m.node(*offset(lat, lon, -6, -6), {"addr:housenumber": "5", "entrance": "main"})
    ids = [corner] + [m.node(a, b) for a, b in square(lat, lon, 6)[1:]]
    m.ways[m.next_way] = (ids + [corner], {"building": "yes", "test": "addr-corner"})
    m.next_way += 1
    lat, lon = offset(LAT0, LON0, 450, 7000)
    m.node(lat, lon, {"addr:housenumber": "1", "addr:street": "Nowhere"})   # in no building

    # Game 6.0.12: house-sized buildings (see HOUSE-SIZED BUILDINGS in build_tiles.py),
    # in squares of their own beyond the random spread.
    rich_lat, rich_lon = offset(LAT0, LON0, -3000, 8500)
    for i in range(10):
        a, b = offset(rich_lat, rich_lon, i * 25, 0)
        m.way(square(a, b, 5), {"building": "yes", "addr:housenumber": str(i + 1)}, closed=True)
    m.way(square(*offset(rich_lat, rich_lon, 0, 40), 5), {"building": "yes", "test": "house-rich"}, closed=True)
    poor_lat, poor_lon = offset(LAT0, LON0, 3000, 8500)
    m.way(square(poor_lat, poor_lon, 5), {"building": "yes", "test": "house-poor"}, closed=True)
    m.way(square(*offset(poor_lat, poor_lon, 30, 0), 1.5), {"building": "yes", "test": "house-small"}, closed=True)
    m.way(square(*offset(poor_lat, poor_lon, 80, 0), 15), {"building": "yes", "test": "house-big"}, closed=True)
    m.way(square(*offset(poor_lat, poor_lon, 0, 40), 5), {"building": "yes", "shop": "bakery", "test": "house-shop"}, closed=True)
    m.way(square(*offset(poor_lat, poor_lon, 30, 40), 5), {"building": "house", "test": "house-typed"}, closed=True)

    for content in ["oil", "water", "diesel", None]:
        lat, lon = rnd()
        tags = {"man_made": "storage_tank"}
        if content:
            tags["content"] = content
        m.way(ring(lat, lon, 10, 6), tags, closed=True)
    for capacity, kind in [("60", None), ("10", None), ("abc", "building"), ("20", None), (" 50", None)]:
        lat, lon = rnd()
        tags = {"amenity": "bicycle_parking", "capacity": capacity}
        if kind:
            tags["bicycle_parking"] = kind
        m.node(lat, lon, tags)
    for rt in ["centre", "container"]:
        lat, lon = rnd()
        m.node(lat, lon, {"amenity": "recycling", "recycling_type": rt})
    for _ in range(30):  # game 1.3.5: pubs, nightclubs, community centres ("q")
        lat, lon = rnd()
        m.node(lat, lon, {"amenity": random.choice(["pub", "nightclub", "community_centre"])})
    for amenity in ["pub", "community_centre"]:
        lat, lon = rnd()
        m.way(ring(lat, lon, 12, 4), {"amenity": amenity, "building": "yes"}, closed=True)  # "p" (building)
        lat, lon = rnd()
        m.way(ring(lat, lon, 25, 5), {"amenity": amenity}, closed=True)  # "q"
    for _ in range(12):  # game 1.9.7: bars ("w")
        lat, lon = rnd()
        m.node(lat, lon, {"amenity": "bar"})
    lat, lon = rnd()
    m.way(ring(lat, lon, 10, 4), {"amenity": "bar", "building": "yes"}, closed=True)  # "p" (building)
    # Game 23.0.6: statues ("s"), also one that is a building ("p"), and a work of art that is no statue (not kept).
    for tags in ({"tourism": "artwork", "artwork_type": "statue", "name": "Statue"}, {"historic": "memorial", "memorial": "statue"},
                 {"historic": "memorial", "memorial:type": "statue"}, {"historic": "monument", "monument": "statue"},
                 {"building": "yes", "artwork_type": "statue"}, {"tourism": "artwork", "artwork_type": "mural"}):
        lat, lon = rnd()
        m.node(lat, lon, tags)
    for _ in range(5):  # game 5.0.13: ice cream parlours ("x")
        lat, lon = rnd()
        m.node(lat, lon, {"amenity": "ice_cream"})
    lat, lon = rnd()
    m.node(lat, lon, {"amenity": "ice_cream", "shop": "ice_cream"})  # "p" (a shop)
    # game 5.0.13: Seek kinds PET_SHOP, GIFT_SHOP, JEWELLER (ICE_CREAM_PARLOUR from the parlours above)
    for shop in ["pet", "pet", "gift", "gift", "jewelry", "jewellery"]:
        lat, lon = rnd()
        m.node(lat, lon, {"shop": shop})
    # game 6.0.17: Seek kind CHEMIST
    for _ in range(3):
        lat, lon = rnd()
        m.node(lat, lon, {"shop": "chemist"})
    for _ in range(12):  # game 1.7.1: drinking water taps ("v")
        lat, lon = rnd()
        m.node(lat, lon, {"amenity": "drinking_water"})
    lat, lon = rnd()
    m.way(ring(lat, lon, 6, 4), {"amenity": "drinking_water", "building": "yes"}, closed=True)  # "p" (building)
    # Game 2.0.8: places, Seek index only (named village / town / city; not hamlets, not unnamed).
    for place, name in [("village", "Dorp A"), ("village", "Dorp B"), ("village", None), ("town", "Stadje"),
                        ("city", "Grote Stad"), ("hamlet", "Gehucht"), ("suburb", "Wijk")]:
        lat, lon = rnd()
        tags = {"place": place, "population": "1234", "wikidata": "Q1"}
        if name:
            tags["name"] = name
        if place == "city":
            tags.update({f"name:{lang}": name + lang for lang in ["de", "en", "fr", "nl", "ru"]})
        m.node(lat, lon, tags)
    for shop in ["perfumery", "shoes", "mobile_phone", "telecommunication", "electronics"]:  # game 1.7.1 shops ("p")
        lat, lon = rnd()
        m.node(lat, lon, {"shop": shop})
    for _ in range(3):  # game 2.0.13: opticians (Seek kind OPTICIAN)
        lat, lon = rnd()
        m.node(lat, lon, {"shop": "optician"})
    for shop in ["books", "books", "toys", "toys"]:  # game 2.0.15: Seek kinds BOOKSTORE, TOY_STORE
        lat, lon = rnd()
        m.node(lat, lon, {"shop": shop})
    # game 5.0.12: Seek kinds HAIRDRESSER, BEAUTY_SALON, INTERIOR_STORE
    for shop in ["hairdresser", "hairdresser", "beauty", "beauty", "interior_decoration", "interior_decoration"]:
        lat, lon = rnd()
        m.node(lat, lon, {"shop": shop})
    for _ in range(200):  # fields, meadows, parks
        lat, lon = rnd()
        m.way(ring(lat, lon, random.uniform(40, 400), 10, 0.4),
              {random.choice(["landuse", "landuse", "leisure", "natural"]): random.choice(
                  ["farmland", "meadow", "grass", "forest"])} if random.random() < 0.7 else {"leisure": "park"},
              closed=True)
    for _ in range(20):  # greenhouses: both points and areas
        lat, lon = rnd()
        m.way(ring(lat, lon, 30, 4), {"building": "greenhouse"}, closed=True)
    for _ in range(30):  # tree rows (lines)
        lat, lon = rnd()
        m.way([(lat, lon), offset(lat, lon, random.uniform(-200, 200), random.uniform(-200, 200))], {"natural": "tree_row"})
    for _ in range(400):  # roads, some long and diagonal
        lat, lon = rnd()
        pts = [(lat, lon)]
        for _ in range(random.randint(1, 8)):
            step = random.choice([30, 80, 300, 2500])
            pts.append(offset(*pts[-1], random.uniform(-step, step), random.uniform(-step, step)))
        m.way(pts, {"highway": random.choice(["residential", "footway", "primary", "motorway", "track"])})
    # Game 10.0.4: ferries. A short river crossing is a road; a sea crossing isn't.
    m.way([(LAT0 + 0.011, LON0 + 0.011), offset(LAT0 + 0.011, LON0 + 0.011, 600, 300)],
          {"route": "ferry", "name": "Rheinfähre", "test": "ferry-short"})
    m.way([(LAT0 - 0.011, LON0 - 0.011), offset(LAT0 - 0.011, LON0 - 0.011, 9000, 4000)],
          {"route": "ferry", "name": "Long ferry", "test": "ferry-long"})
    m.way([(LAT0 + 0.012, LON0 - 0.012), offset(LAT0 + 0.012, LON0 - 0.012, 300, 0)],
          {"route": "ferry", "foot": "no", "test": "ferry-nofoot"})
    for _ in range(300):  # never asked for
        lat, lon = rnd()
        m.way(ring(lat, lon, 50, 5), {"landuse": "residential"}, closed=True)
        m.node(lat, lon, {"natural": "tree"})

    # A forest relation of three outer pieces spanning many tiles, with a clearing.
    big_ring = ring(LAT0 + 0.01, LON0 - 0.02, 2500, 60, 0.2)
    thirds = [big_ring[0:21], big_ring[20:41], big_ring[40:] + [big_ring[0]]]
    piece_ids = [m.way(p) for p in thirds]
    clearing = m.way(ring(LAT0 + 0.01, LON0 - 0.02, 300, 8), closed=True)
    m.rel([("w", piece_ids[0], "outer"), ("w", piece_ids[1], "outer"), ("w", piece_ids[2], "outer"),
           ("w", clearing, "inner")], {"type": "multipolygon", "landuse": "forest"})
    # A lake relation (points block only: no members sent, outline pieces per tile).
    lake = m.way(ring(LAT0 - 0.02, LON0 + 0.03, 1200, 40, 0.3), closed=True)
    m.rel([("w", lake, "outer")], {"type": "multipolygon", "natural": "water"})
    # A forest relation too big for the game (> 50,000 points).
    huge = m.way(ring(LAT0 - 0.03, LON0 - 0.04, 1500, 50_500, 0.0), closed=True)
    m.rel([("w", huge, "outer")], {"type": "multipolygon", "natural": "wood"})
    # A big forest way (shared object: stored once, stubs in the tiles it crosses).
    m.way(ring(LAT0 + 0.03, LON0 + 0.05, 2000, 900, 0.1), {"landuse": "forest"}, closed=True)
    # A forest relation big enough to be shared, with two outer rings.
    r1 = m.way(ring(LAT0 + 0.04, LON0 - 0.06, 1500, 400, 0.1), closed=True)
    r2 = m.way(ring(LAT0 + 0.05, LON0 - 0.03, 600, 200, 0.1), closed=True)
    m.rel([("w", r1, "outer"), ("w", r2, "outer")], {"type": "multipolygon", "natural": "wood"})
    # A park relation whose members are all missing from the extract.
    m.rel([("w", 999_999_999, "outer")], {"type": "multipolygon", "leisure": "park"})
    return m


# ---------------------------------------------------------------- expected answers (brute force)

def expected_objects(m):
    """Every object the game's queries match, with its full geometry, from the synthetic map."""
    objs = {}
    for nid, (lat, lon, tags) in m.nodes.items():
        if tags and bt.point_kind(tags, "n"):
            objs[("n", nid)] = (bt.point_kind(tags, "n"), [lat, lon], None)
    for wid, (ids, tags) in m.ways.items():
        if not tags:
            continue
        flat = [v for nid in ids for v in m.nodes[nid][:2]]
        kind = bt.point_kind(tags, "w") + ("a" if bt.is_area(tags, "w") else "") + \
               ("r" if bt.is_road(tags, "w", flat) else "")
        if kind:
            objs[("w", wid)] = (kind, flat, None)
    for rid, (members, tags) in m.rels.items():
        kind = bt.point_kind(tags, "r") + ("a" if bt.is_area(tags, "r") else "")
        if not kind:
            continue
        lines = []
        for t, ref, _ in members:
            if t == "w" and ref in m.ways:
                lines.append([v for nid in m.ways[ref][0] for v in m.nodes[nid][:2]])
        if lines:
            objs[("r", rid)] = (kind, None, lines)
    return objs


def obj_dist(lat, lon, flat, lines):
    if lines is not None:
        return min(line_dist(lat, lon, l) for l in lines)
    return line_dist(lat, lon, flat)


# ---------------------------------------------------------------- archive side

OBJECTS = {}
SEEK = {}  # (code, x12, y12) -> index entries


def load_archive(out_dir, name):
    """Map tiles by (x, y); shared objects (other zoom levels) go into OBJECTS by (type, id)."""
    tiles = {}
    for fn in sorted(os.listdir(out_dir)):
        if fn.startswith(name) and fn.endswith(".pmtiles"):
            with open(os.path.join(out_dir, fn), "rb") as f:
                get = MmapSource(f)
                for (z, x, y), data in all_tiles(get):
                    doc = json.loads(gzip.decompress(data))
                    assert doc["v"] == 1
                    if z == ZOOM:
                        tiles.setdefault((x, y), []).extend(doc["e"])
                    elif z == bt.SEEK_ADDRESS_ZOOM:
                        n12 = 1 << bt.SEEK_INDEX_ZOOM
                        SEEK.setdefault((x // n12, x % n12, y), []).extend(doc["e"])
                    else:
                        for el in doc["e"]:
                            assert bt.object_address(el["t"], el["id"]) == (z, x, y), "shared object at the wrong address"
                            OBJECTS[(el["t"], el["id"])] = el
    return tiles


def tiles_for_box(s, w, n_, e, zoom=ZOOM):
    n = 1 << zoom
    x0, y0 = bt.tile_xy(n_, w, n)
    x1, y1 = bt.tile_xy(s, e, n)
    return [(x, y) for x in range(int(x0), int(x1) + 1) for y in range(int(y0), int(y1) + 1)]


def archive_around(tiles, lat, lon, radius):
    """What the game would get for a discovery "around" query: the tiles overlapping the circle, filtered."""
    s, w = offset(lat, lon, -radius, -radius)
    n_, e = offset(lat, lon, radius, radius)
    found = {}
    for t in tiles_for_box(s, w, n_, e):
        for el in tiles.get(t, []):
            if not any(x in el["k"] for x in ("p", "q", "v", "w", "x", "s", "a")):
                continue
            if el["t"] == "n":
                d = line_dist(lat, lon, el["c"])
            elif "f" in el:
                d = min(line_dist(lat, lon, run) for run in el["f"])
            elif el["t"] == "w":
                d = line_dist(lat, lon, el["g"])
            elif "m" in el:
                d = min(line_dist(lat, lon, mm["g"]) for mm in el["m"])
            if d <= radius:
                key = (el["t"], el["id"])
                found[key] = min(found.get(key, 1e18), d)
    return found


def archive_roads(tiles, box):
    s, w, n_, e = box
    found = set()
    for t in tiles_for_box(s, w, n_, e):
        for el in tiles.get(t, []):
            if "r" not in el["k"]:
                continue
            g = el["g"]
            assert len(g) == 2 * len(el["n"]), "road nodes and geometry differ in length"
            pts = [(g[i], g[i + 1]) for i in range(0, len(g), 2)]
            if any(seg_hits_box(pts[i], pts[i + 1], box) for i in range(len(pts) - 1)):
                found.add(el["id"])
    return found


def main():
    work = sys.argv[1] if len(sys.argv) > 1 else "/tmp/carryolia-test"
    os.makedirs(work, exist_ok=True)
    raw = os.path.join(work, "synthetic.osm.pbf")
    filtered = os.path.join(work, "synthetic-filtered.osm.pbf")
    out = os.path.join(work, "out")

    m = make_map()
    m.write(raw)
    subprocess.run(["osmium", "tags-filter", raw, "--expressions", os.path.join(TOOLS, "filters.txt"),
                    "-o", filtered, "--overwrite", "--no-progress"], check=True)
    subprocess.run([sys.executable, os.path.join(TOOLS, "build_tiles.py"), filtered, "--name", "synthetic",
                    "--out-dir", out, "--max-part-bytes", "300000000"], check=True)

    tiles = load_archive(out, "synthetic")
    expected = expected_objects(m)
    failures = 0

    # Checks on single objects.
    by_key = {}
    for els in tiles.values():
        for el in els:
            by_key.setdefault((el["t"], el["id"]), el)
    tank_kinds = {m.ways[k[1]][1].get("content"): k for k in by_key if k[0] == "w" and
                  m.ways[k[1]][1].get("man_made") == "storage_tank"}
    assert set(tank_kinds) == {"oil", "diesel"}, f"storage tanks: {set(tank_kinds)}"
    caps = sorted(m.nodes[k[1]][2].get("capacity") for k in by_key
                  if k[0] == "n" and m.nodes[k[1]][2].get("amenity") == "bicycle_parking")
    assert caps == [" 50", "60", "abc"], f"bicycle parkings: {caps}"
    rec = [k for k in by_key if k[0] == "n" and m.nodes[k[1]][2].get("amenity") == "recycling"]
    assert len(rec) == 1, "recycling centre"
    rels = {k[1]: by_key[k] for k in by_key if k[0] == "r"}
    forest, lake, huge = rels[1], rels[2], rels[3]
    assert "m" in forest and len(forest["m"]) == 4 and forest["k"] == "a", "forest relation"
    assert "m" not in lake and "f" in lake and lake["k"] == "p", "lake relation"
    assert huge.get("big") == 1 and "m" not in huge, "huge relation"
    assert 5 not in rels, "relation without member geometry must be left out"
    shared_rel = rels[4]
    assert shared_rel.get("obj") == 1 and "m" not in shared_rel and "f" in shared_rel, "shared relation stub"
    full = OBJECTS[("r", 4)]
    assert len(full["m"]) == 2 and sum(len(mm["g"]) for mm in full["m"]) // 2 == 602, "shared relation object"
    big_way = [el for k, el in by_key.items() if k[0] == "w" and el.get("obj") == 1]
    assert len(big_way) == 1 and "g" not in big_way[0], "shared way stub"
    full_way = OBJECTS[("w", big_way[0]["id"])]
    assert len(full_way["g"]) // 2 == 901 and full_way["k"] == "a", "shared way object"
    print(f"shared objects: {len(OBJECTS)}")
    greenhouse = [el for k, el in by_key.items() if k[0] == "w" and el["tags"].get("building") == "greenhouse"]
    assert greenhouse and all(el["k"] == "pa" for el in greenhouse), "greenhouses are points and areas"
    # Game 1.3.5: pubs, nightclubs and community centres are "q", unless they are a building ("p").
    drinks = {k: el for k, el in by_key.items() if el["tags"].get("amenity") in bt.AMENITY_POINTS_135}
    assert len(drinks) == 34, f"pubs, nightclubs, community centres: {len(drinks)}"
    for k, el in drinks.items():
        want_kind = "p" if "building" in el["tags"] else "q"
        assert el["k"] == want_kind, f"{k}: kind {el['k']}, expected {want_kind}"
        assert "c" in el, f"{k}: no centre"
    assert sum(1 for el in drinks.values() if el["k"] == "q") == 32, "q objects"
    # Game 1.7.1: drinking water taps are "v", unless they are a building ("p").
    taps = {k: el for k, el in by_key.items() if el["tags"].get("amenity") == "drinking_water"}
    assert len(taps) == 13, f"drinking water taps: {len(taps)}"
    for k, el in taps.items():
        want_kind = "p" if "building" in el["tags"] else "v"
        assert el["k"] == want_kind, f"{k}: kind {el['k']}, expected {want_kind}"
    # Game 1.9.7: bars are "w", unless they are a building ("p").
    bars = {k: el for k, el in by_key.items() if el["tags"].get("amenity") == "bar"}
    assert len(bars) == 13, f"bars: {len(bars)}"
    for k, el in bars.items():
        want_kind = "p" if "building" in el["tags"] else "w"
        assert el["k"] == want_kind, f"{k}: kind {el['k']}, expected {want_kind}"
        assert "c" in el, f"{k}: no centre"
    # Game 5.0.13: amenity=ice_cream is "x", unless it is also a shop ("p").
    ices = {k: el for k, el in by_key.items() if el["tags"].get("amenity") == "ice_cream"}
    assert len(ices) == 6, f"ice cream parlours: {len(ices)}"
    for k, el in ices.items():
        want_kind = "p" if "shop" in el["tags"] else "x"
        assert el["k"] == want_kind, f"{k}: kind {el['k']}, expected {want_kind}"
        assert "c" in el, f"{k}: no centre"
    # Game 23.0.6: statues are "s", unless older games know the object already ("p"); murals aren't sent.
    statues = [el for el in by_key.values() if bt.is_statue(el["tags"])]
    assert len(statues) == 5, f"statues: {len(statues)}"
    for el in statues:
        assert el["k"] == ("p" if "building" in el["tags"] else "s"), f"statue {el['id']}: kind {el['k']}"
        assert "c" in el, f"statue {el['id']}: no centre"
        # Games before 23.0.6 only look for these letters.
        assert "building" in el["tags"] or not set(el["k"]) & set("pqvwxar"), f"statue {el['id']} visible to older games"
    assert not any(el["tags"].get("artwork_type") == "mural" for el in by_key.values()), "murals are not kept"
    print("statues: ok")
    shops171 = [el for el in by_key.values() if el["tags"].get("shop") in ("perfumery", "shoes", "mobile_phone", "telecommunication", "electronics")]
    assert len(shops171) == 5 and all(el["k"] == "p" for el in shops171), "1.7.1 shops are plain points"
    motorway = [k for k in by_key if k[0] == "w" and by_key[k]["tags"].get("highway") == "motorway"]
    assert not motorway, "motorways are not roads for the game"
    # Game 10.0.4: short ferries are roads with their node ids; long ones and foot=no aren't sent.
    ferries = {el["tags"].get("test"): el for el in by_key.values() if el["tags"].get("route") == "ferry"}
    assert set(ferries) == {"ferry-short"}, f"ferries in the tiles: {set(ferries)}"
    assert ferries["ferry-short"]["k"] == "r" and len(ferries["ferry-short"]["n"]) == 2, f"short ferry: {ferries['ferry-short']}"
    print("ferries: ok")
    # Game 6.0.12: house numbers from address points.
    addr = {el["tags"]["test"]: el["tags"] for el in by_key.values() if str(el["tags"].get("test", "")).startswith("addr-")}
    assert set(addr) == {"addr-one", "addr-two", "addr-own", "addr-shop", "addr-corner"}, f"address test buildings: {set(addr)}"
    assert addr["addr-one"].get("addr:housenumber") == "12" and addr["addr-one"].get("addr:street") == "Rue Baudin" \
        and addr["addr-one"].get("carryolia:address") == "point", f"addr-one: {addr['addr-one']}"
    assert sorted(addr["addr-two"].get("addr:housenumber", "").split(";")) == ["14", "14bis"], f"addr-two: {addr['addr-two']}"
    assert addr["addr-own"].get("addr:housenumber") == "3" and "carryolia:address" not in addr["addr-own"], f"addr-own: {addr['addr-own']}"
    assert "addr:housenumber" not in addr["addr-shop"], f"addr-shop: {addr['addr-shop']}"
    assert addr["addr-corner"].get("addr:housenumber") == "5", f"addr-corner: {addr['addr-corner']}"
    loose = [el for el in by_key.values() if el["t"] == "n" and el["tags"].get("addr:housenumber") and not
             any(k in el["tags"] for k in ("shop", "amenity", "craft", "tourism"))]
    assert not loose, f"address points must not be in the tiles: {loose[:3]}"
    print("address points: ok")
    house = {el["tags"]["test"]: el["tags"] for el in by_key.values() if str(el["tags"].get("test", "")).startswith("house-")}
    assert set(house) == {"house-rich", "house-poor", "house-small", "house-big", "house-shop", "house-typed"}, f"house test buildings: {set(house)}"
    marked = {k for k, t in house.items() if t.get("carryolia:house_sized") == "1"}
    assert marked == {"house-poor"}, f"house-sized marks: {marked}"
    assert not any(t.get("carryolia:house_sized") for t in addr.values()), "a building with a house number is never marked"
    print("house-sized buildings: ok")
    print("single-object checks: ok")

    # Discovery circles.
    checked = 0
    for i in range(400):
        lat, lon = offset(LAT0, LON0, random.uniform(-6500, 6500), random.uniform(-6500, 6500))
        radius = random.choice([150, 200, 250, 600, 2000])
        want = {k for k, (kind, flat, lines) in expected.items()
                if any(x in kind for x in ("p", "q", "v", "w", "x", "s", "a")) and obj_dist(lat, lon, flat, lines) <= radius}
        got = archive_around(tiles, lat, lon, radius)
        missing = want - set(got)
        extra = set(got) - want
        # Objects right on the edge can differ by rounding; anything else is a bug.
        missing = {k for k in missing if obj_dist(lat, lon, *expected[k][1:]) < radius - 0.01}
        extra = {k for k in extra if got[k] < radius - 0.01}
        if missing or extra:
            failures += 1
            print(f"circle {i} ({lat:.5f},{lon:.5f} r={radius}): missing {sorted(missing)[:5]} extra {sorted(extra)[:5]}")
        checked += len(want)
    print(f"discovery circles: 400 checked, {checked:,} objects expected in total, {failures} with differences")

    # Road boxes (RoadRepository: RoutingConfig.ROAD_TILE_SIZE_DEGREES squares).
    road_failures = 0
    size = 0.0025
    for i in range(400):
        lat, lon = offset(LAT0, LON0, random.uniform(-6000, 6000), random.uniform(-6000, 6000))
        s = math.floor(lat / size) * size
        w = math.floor(lon / size) * size
        box = (s, w, s + size, w + size)
        want = set()
        for k, (kind, flat, _) in expected.items():
            if "r" in kind:
                pts = [(flat[j], flat[j + 1]) for j in range(0, len(flat), 2)]
                if any(seg_hits_box(pts[j], pts[j + 1], box) for j in range(len(pts) - 1)):
                    want.add(k[1])
        got = archive_roads(tiles, box)
        if want != got:
            road_failures += 1
            print(f"road box {i}: missing {sorted(want - got)[:5]} extra {sorted(got - want)[:5]}")
    print(f"road boxes: 400 checked, {road_failures} with differences")

    # Seek index (game 1.4.17): per kind, the objects whose centre lies within the circle.
    with open(os.path.join(out, "synthetic.summary.json")) as f:
        summary = json.load(f)
    assert summary.get("seek_index") == bt.SEEK_INDEX_VERSION, "summary without seek_index"
    centres = {}
    for k, (kind, flat, lines) in expected.items():
        if not any(x in kind for x in ("p", "q", "v", "w", "x", "s", "a")):
            continue
        if k[0] == "n":
            centres[k] = flat[:2]
        else:
            pts = flat if lines is None else [v for l in lines for v in l]
            centres[k] = bt.centre_of(bt.bounds_of(pts))
    tags_of = {("n", i): t for i, (_, _, t) in m.nodes.items()}
    tags_of.update({("w", i): t for i, (_, t) in m.ways.items()})
    tags_of.update({("r", i): t for i, (_, t) in m.rels.items()})
    kinds_seen = set()
    for entries in SEEK.values():
        for e in entries:
            assert ("tags" in e) != ("m" in e), f"index entry {e['t']}{e['id']}: tags xor marker"
    seek_failures = 0
    seek_checked = 0
    n12 = 1 << bt.SEEK_INDEX_ZOOM
    for i in range(60):
        lat, lon = offset(LAT0, LON0, random.uniform(-6000, 6000), random.uniform(-6000, 6000))
        radius = 5000
        s_, w_ = offset(lat, lon, -radius, -radius)
        n_, e_ = offset(lat, lon, radius, radius)
        squares = tiles_for_box(s_, w_, n_, e_, bt.SEEK_INDEX_ZOOM)
        for name in bt.SEEK_TYPES:
            if name in bt.PLACE_SEEK_KINDS.values() or name == "FERRY":
                continue  # checked below (game 2.0.8, game 11.0.7)
            code = bt.SEEK_CODE[name]
            want = {}
            for k, c in centres.items():
                blocks = [b for kind, b in bt.seek_matches(tags_of[k], k[0]) if kind == name]
                if blocks and line_dist(lat, lon, c) <= radius:
                    want[k] = blocks[0]
            got = {}
            for (x, y) in squares:
                for e in SEEK.get((code, x, y), []):
                    if line_dist(lat, lon, e["c"]) <= radius:
                        got[(e["t"], e["id"])] = "a" if e.get("m") else "p"
            # Right on the edge rounding may differ; anything else is a bug.
            diff = {k for k in set(want) ^ set(got)
                    if abs(line_dist(lat, lon, centres[k]) - radius) > 0.01}
            wrong_block = {k for k in set(want) & set(got) if want[k] != got[k]}
            if diff or wrong_block:
                seek_failures += 1
                print(f"seek circle {i} {name}: differences {sorted(diff)[:5]} wrong block {sorted(wrong_block)[:5]}")
            if want:
                kinds_seen.add(name)
            seek_checked += len(want)
    print(f"seek index: 60 circles x {len(bt.SEEK_TYPES)} kinds, {seek_checked:,} finds expected, "
          f"{len(kinds_seen)} kinds present, {seek_failures} with differences")
    assert {"SHOP", "FOREST", "WATER", "PUB", "BAR", "OIL_TANK", "BICYCLE_PARKING", "SCRAPYARD", "GREENHOUSE",
            "FIELD", "PASTURE", "OPTICIAN", "BOOKSTORE", "TOY_STORE",
            "HAIRDRESSER", "BEAUTY_SALON", "INTERIOR_STORE",
            "PET_SHOP", "GIFT_SHOP", "JEWELLER", "ICE_CREAM_PARLOUR", "CHEMIST"} <= kinds_seen, f"kinds in the test map: {sorted(kinds_seen)}"
    # Game 2.0.13: OPTICIAN comes after the places, at code 57 (the game's SeekConfig.SEEK_INDEX_TYPES).
    assert bt.SEEK_CODE["OPTICIAN"] == 57, bt.SEEK_CODE["OPTICIAN"]
    opticians = [e for (code, _, _), es in SEEK.items() if code == 57 for e in es]
    assert len(opticians) == 3 and all(e["tags"].get("shop") == "optician" for e in opticians), opticians
    # Game 2.0.15: BOOKSTORE 58, TOY_STORE 59 (the game's SeekConfig.SEEK_INDEX_TYPES).
    assert (bt.SEEK_CODE["BOOKSTORE"], bt.SEEK_CODE["TOY_STORE"]) == (58, 59)
    for code, shop in ((58, "books"), (59, "toys")):
        found = [e for (c, _, _), es in SEEK.items() if c == code for e in es]
        assert len(found) == 2 and all(e["tags"].get("shop") == shop for e in found), (code, found)
    # Game 5.0.12: HAIRDRESSER 60, BEAUTY_SALON 61, INTERIOR_STORE 62 (the game's SeekConfig.SEEK_INDEX_TYPES).
    assert (bt.SEEK_CODE["HAIRDRESSER"], bt.SEEK_CODE["BEAUTY_SALON"], bt.SEEK_CODE["INTERIOR_STORE"]) == (60, 61, 62)
    for code, shop in ((60, "hairdresser"), (61, "beauty"), (62, "interior_decoration")):
        found = [e for (c, _, _), es in SEEK.items() if c == code for e in es]
        assert len(found) == 2 and all(e["tags"].get("shop") == shop for e in found), (code, found)
    # Game 5.0.13: PET_SHOP 63, GIFT_SHOP 64, JEWELLER 65, ICE_CREAM_PARLOUR 66.
    assert [bt.SEEK_CODE[k] for k in ("PET_SHOP", "GIFT_SHOP", "JEWELLER", "ICE_CREAM_PARLOUR")] == [63, 64, 65, 66]
    for code, want in ((63, 2), (64, 2), (65, 2), (66, 6)):
        found = [e for (c, _, _), es in SEEK.items() if c == code for e in es]
        assert len(found) == want, (code, len(found), found)
    # Game 6.0.17: CHEMIST 67.
    assert bt.SEEK_CODE["CHEMIST"] == 67, bt.SEEK_CODE["CHEMIST"]
    chemists = [e for (c, _, _), es in SEEK.items() if c == 67 for e in es]
    assert len(chemists) == 3 and all(e["tags"].get("shop") == "chemist" for e in chemists), chemists

    # Game 11.0.7: FERRY 68, only the ferries that are roads, with both landings, at their middle, name only.
    assert bt.SEEK_CODE["FERRY"] == 68, bt.SEEK_CODE["FERRY"]
    ferry_entries = [(x, y, e) for (c, x, y), es in SEEK.items() if c == 68 for e in es]
    assert len(ferry_entries) == 1, f"ferries in the index: {ferry_entries}"
    fx, fy, fe = ferry_entries[0]
    short = ferries["ferry-short"]
    assert fe["id"] == short["id"] and fe["g"] == short["g"][:2] + short["g"][-2:], fe
    assert fe["tags"] == {"name": "Rheinfähre"}, fe["tags"]
    mid = bt.tile_xy(fe["c"][0], fe["c"][1], n12)
    assert (int(mid[0]), int(mid[1])) == (fx, fy), "ferry in the wrong square"
    print("ferries in the index: 1 (the short one; the long and the foot=no one left out)")

    # Game 2.0.8: places in the Seek index, each in its own square, only name / place / population.
    want_places = {}
    for nid, (lat, lon, tags) in m.nodes.items():
        kind = bt.PLACE_SEEK_KINDS.get((tags or {}).get("place"))
        if kind and tags.get("name"):
            want_places[nid] = (kind, lat, lon, {k: tags[k] for k in ("name", "place", "population") if k in tags})
    got_places = {}
    for (code, x, y), entries in SEEK.items():
        for e in entries:
            if code in (bt.SEEK_CODE["VILLAGE"], bt.SEEK_CODE["TOWN"], bt.SEEK_CODE["CITY"]):
                xy = bt.tile_xy(e["c"][0], e["c"][1], n12)
                assert (int(xy[0]), int(xy[1])) == (x, y), f"place {e['id']} in the wrong square"
                got_places[e["id"]] = (bt.SEEK_TYPES[code - 1], e["c"][0], e["c"][1], e["tags"])
    place_failures = 0 if got_places == want_places else 1
    if place_failures:
        print(f"places: want {want_places}\n        got {got_places}")
    print(f"places: {len(want_places)} expected (hamlet, suburb and unnamed left out), {place_failures} with differences")
    tiled = {el["id"] for els in tiles.values() for el in els if el["t"] == "n" and el["id"] in want_places}
    assert not tiled, f"places in the normal tiles: {tiled}"
    seek_failures += place_failures

    if failures or road_failures or seek_failures:
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
