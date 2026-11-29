#!/usr/bin/env python3
"""
Self-test for plan_regions.py and the dateline rule of make_manifest.py and the request retries, on a
made-up Geofabrik index (no download needed).

Usage: python tools/tests/test_plan.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import make_manifest as mm  # noqa: E402
import plan_regions as pr  # noqa: E402

GB = 1_000_000_000
G = "https://download.geofabrik.de/"


def entry(rid, parent, path):
    return {"id": rid, "parent": parent, "name": rid.split("/")[-1].title(),
            "urls": {"pbf": f"{G}{path}-latest.osm.pbf"}}


INDEX = {e["id"]: e for e in [
    entry("europe", None, "europe"),
    entry("north-america", None, "north-america"),
    entry("netherlands", "europe", "europe/netherlands"),
    entry("georgia", "europe", "europe/georgia"),
    entry("germany", "europe", "europe/germany"),
    entry("bayern", "germany", "europe/germany/bayern"),
    entry("berlin", "germany", "europe/germany/berlin"),
    entry("russia", "europe", "europe/russia"),
    entry("turkey", "asia", "europe/turkey"),
    entry("us", "north-america", "north-america/us"),
    entry("us/georgia", "us", "north-america/us/georgia"),
    entry("us/california", "us", "north-america/us/california"),
    entry("us/alaska", "us", "north-america/us/alaska"),
    entry("us-west", "us", "north-america/us-west"),
    entry("us-south", "us", "north-america/us-south"),
    entry("canada", "north-america", "north-america/canada"),
]}
SIZES = {
    "europe": 30 * GB, "north-america": 15 * GB, "netherlands": 1.4 * GB, "georgia": 0.1 * GB,
    "germany": 4.4 * GB, "bayern": 0.9 * GB, "berlin": 0.1 * GB, "russia": 3.5 * GB, "turkey": 1.1 * GB,
    "us": 10.9 * GB, "us/georgia": 0.33 * GB, "us/california": 1.2 * GB, "us/alaska": 0.13 * GB,
    "canada": 4 * GB, "us-west": 3.4 * GB, "us-south": 2.9 * GB,
}
BY_URL = {e["urls"]["pbf"]: SIZES[rid] for rid, e in INDEX.items()}

failures = 0


def check(ok, what):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += 0 if ok else 1


def main():
    pr.size_of = lambda url, cache=None: BY_URL[url]
    regions = pr.plan(INDEX, 2.0 * GB)
    ids = [r["id"] for r in regions]
    by = {r["id"]: r for r in regions}
    check(sorted(ids) == sorted(["netherlands", "georgia", "bayern", "berlin", "turkey",
                                 "us-georgia", "us-california", "us-alaska"]), f"regions: {sorted(ids)}")
    check("us" not in ids and "canada" not in ids and "russia" not in ids, "the US comes as its states; Canada and Russia stay out")
    check("us-west" not in ids and "us-south" not in ids, "Geofabrik's combined US extracts stay out")
    check(all("/" not in i for i in ids), "no region id has a /")
    check(by["us-georgia"]["parent"] == "us" and by["bayern"]["parent"] == "germany", "parents")
    check(by["georgia"]["pbf"].endswith("europe/georgia-latest.osm.pbf") and
          by["us-georgia"]["pbf"].endswith("north-america/us/georgia-latest.osm.pbf"), "the country and the state keep their own extracts")
    check(by["us-california"]["poly"] == G + "north-america/us/california.poly", "poly URL")
    check(all(1 <= r["day"] <= 28 for r in regions) and by["us-georgia"]["day"] == pr.day_of("us-georgia"), "rebuild days")

    # Dateline: Alaska with its western Aleutians as a second ring east of 180.
    main_ring = {"hole": False, "pts": [(51.0, -179.9), (72.0, -179.9), (72.0, -129.0), (51.0, -129.0)] * 5}
    attu = {"hole": False, "pts": [(52.5, 172.4), (53.0, 172.4), (53.0, 173.5), (52.5, 173.5)]}
    kept = mm.one_side_of_the_dateline([main_ring, attu])
    lons = [p[1] for r in kept for p in r["pts"]]
    check(kept == [main_ring] and max(lons) - min(lons) < 60, "Alaska keeps its own side of the 180th meridian")
    nl = [{"hole": False, "pts": [(50.7, 3.3), (53.6, 3.3), (53.6, 7.3), (50.7, 7.3)]},
          {"hole": True, "pts": [(52.0, 5.0), (52.1, 5.0), (52.1, 5.1)]}]
    check(mm.one_side_of_the_dateline(nl) == nl, "any other outline is left as it is")
    west_of_180 = [{"hole": False, "pts": [(51.0, -190.0), (72.0, -190.0), (72.0, -129.0), (51.0, -129.0)]}]
    check(mm.one_side_of_the_dateline(west_of_180) == west_of_180, "one ring past -180 is left as it is")

    # Retries (29 Nov 2026: one "Network is unreachable" stopped a whole run).
    calls = []
    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise OSError(101, "Network is unreachable")
        return "index"
    check(pr.with_retries("test", flaky, waits=[0, 0, 0]) == "index" and len(calls) == 3,
          "a request that fails twice is tried again and succeeds")
    def broken():
        raise OSError(101, "Network is unreachable")
    try:
        pr.with_retries("test", broken, waits=[0, 0])
        check(False, "a request that keeps failing still fails in the end")
    except OSError:
        check(True, "a request that keeps failing still fails in the end")

    print("ALL PASSED" if failures == 0 else f"{failures} FAILED")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
