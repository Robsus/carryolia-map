"""Game 17.0.7: mosques and temples count as churches in the Seek index.

Run: python3 tools/tests/test_churches.py (needs osmium and pmtiles, like build_tiles.py)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from build_tiles import seek_matches  # noqa: E402


def church(tags):
    return ("CHURCH", "p") in seek_matches(tags, "w") or ("CHURCH", "p") in seek_matches(tags, "n")


CASES = [
    ({"amenity": "place_of_worship", "religion": "christian"}, True),
    ({"amenity": "place_of_worship", "religion": "muslim"}, True),
    ({"amenity": "place_of_worship", "religion": "buddhist"}, True),
    ({"amenity": "place_of_worship", "religion": "hindu"}, True),
    ({"amenity": "place_of_worship", "religion": "shinto"}, True),
    ({"building": "mosque"}, True),
    ({"building": "temple"}, True),
    ({"building": "chapel"}, True),
    ({"amenity": "place_of_worship", "religion": "jewish"}, False),
    ({"amenity": "place_of_worship"}, False),
    ({"building": "house"}, False),
]

if __name__ == "__main__":
    bad = [(t, want) for t, want in CASES if church(t) != want]
    for t, want in bad:
        print("FAIL", t, "should be a church" if want else "should not be a church")
    print(f"{len(CASES) - len(bad)}/{len(CASES)} passed")
    sys.exit(1 if bad else 0)
