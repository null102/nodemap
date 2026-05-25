# nodemap

Turn your Google Maps **Timeline.json** export into a personal spatial graph: every place you've been is a node, every time-adjacent trip is an edge.

![demo](demo.png)

## What it does

- **Parses** `Timeline.json` (the semantic-segments export from Google Maps Timeline).
- **Clusters** placeIds within 50 m of each other — Google sometimes splits the same physical location into multiple IDs, so they get merged into one node.
- **Builds edges** from time-adjacent visits, weighting by frequency and layering in transport modes (walk / drive / bike / …) from activity segments.
- **Reverse-geocodes** each cluster centroid via OSM Nominatim so nodes get human-readable names.
- **Emits three artifacts**:
  - `graph.json` — raw data
  - `dist/nodemap.html` — interactive D3 force-directed view (single self-contained file: CSS + data inlined)
  - `dist/nodemap.svg` — static snapshot rendered with a Python Fruchterman–Reingold layout, filtered to recurring places + the largest connected component

Node size scales with visit count. Edge thickness scales with how often you transitioned between two places.

## Usage

```bash
# 1. Export your timeline from Google Maps and drop Timeline.json next to the scripts.
# 2. Build the graph + render artifacts:
python3 build_graph.py

# 3. (Optional) Name the nodes via OSM Nominatim — 1 req/sec, cached locally:
python3 geocode.py
python3 build_graph.py        # re-run so the cache merges into graph.json + dist/

# 4. Open dist/nodemap.html in a browser.
```

No external Python dependencies — just the stdlib. The interactive view loads D3 from the CDN.

## How to get Timeline.json

Google Maps Timeline lives **on your phone** now, not in Takeout. On Android / iOS:

**Settings → Personal content → Export Timeline data**

That gives you a `Timeline.json` file. Drop it in the project root.

## Files

| | |
|---|---|
| `build_graph.py`     | Timeline.json → graph.json + dist/ artifacts |
| `geocode.py`         | Reverse-geocode every node via OSM Nominatim |
| `template.html`      | D3 interactive view (CSS + data get inlined at build time) |
| `style.css`          | Styles for the interactive view |

## License

MIT — see [LICENSE](LICENSE).
