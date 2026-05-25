"""Reverse-geocode every node in graph.json via OSM Nominatim.

- Caches results in geocode_cache.json keyed by "lat,lng" (5 decimals ~1m).
- Respects Nominatim's 1 req/sec policy and identifies itself via User-Agent.
- Re-run is safe: already-cached nodes are skipped.

After this, re-run build_graph.py so the cache gets merged into graph.json.
"""

import json
import time
import urllib.parse
import urllib.request

GRAPH = "graph.json"
CACHE = "geocode_cache.json"
UA = "nodemap/0.1 (personal use)"


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def short_name(payload):
    """Pick the most human-readable label from Nominatim's address parts."""
    a = payload.get("address", {})
    return (
        a.get("shop")
        or a.get("amenity")
        or a.get("tourism")
        or a.get("leisure")
        or a.get("building")
        or a.get("house_name")
        or a.get("road")
        or a.get("neighbourhood")
        or a.get("suburb")
        or a.get("city")
        or a.get("town")
        or a.get("village")
        or "?"
    )


def main():
    g = load(GRAPH, None)
    if g is None:
        raise SystemExit("run build_graph.py first to produce graph.json")
    cache = load(CACHE, {})

    todo = [n for n in g["nodes"] if f"{n['lat']:.5f},{n['lng']:.5f}" not in cache]
    print(f"{len(todo)} of {len(g['nodes'])} nodes need geocoding")
    if not todo:
        return

    for i, n in enumerate(todo, 1):
        key = f"{n['lat']:.5f},{n['lng']:.5f}"
        qs = urllib.parse.urlencode({
            "lat": n["lat"],
            "lon": n["lng"],
            "format": "json",
            "addressdetails": 1,
            "zoom": 18,
        })
        url = f"https://nominatim.openstreetmap.org/reverse?{qs}"
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                payload = json.loads(r.read())
            entry = {
                "name": short_name(payload),
                "display_name": payload.get("display_name", ""),
                "address": payload.get("address", {}),
            }
        except Exception as e:
            entry = {"name": "?", "display_name": "", "address": {}, "error": str(e)}
        cache[key] = entry
        print(f"[{i:3d}/{len(todo)}] {key:24s} -> {entry['name']}")
        if i % 10 == 0:
            save(CACHE, cache)
        time.sleep(1.1)

    save(CACHE, cache)
    print(f"cached {len(cache)} entries -> {CACHE}")


if __name__ == "__main__":
    main()
