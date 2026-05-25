"""Timeline.json -> graph.json for nodemap.

Steps:
  1. Pull visit & activity segments from semanticSegments.
  2. Cluster placeIds whose coords are within MERGE_RADIUS_M into one node
     (Google sometimes splits the same physical location into multiple IDs).
  3. Build edges from time-adjacent visits (with optional activity in between),
     aggregating weight + transport mode counts.
  4. Emit graph.json: { nodes: [...], edges: [...], meta: {...} }
"""

import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime

INPUT = "Timeline.json"
OUTPUT = "graph.json"
TEMPLATE = "template.html"
CSS = "style.css"
DIST = "dist"
DIST_HTML = f"{DIST}/nodemap.html"
DIST_SVG = f"{DIST}/nodemap.svg"
MERGE_RADIUS_M = 50  # placeIds within this radius -> same node
SVG_W, SVG_H = 1600, 1000
LABEL_MIN_VISITS = 4
SVG_MIN_VISITS = 2   # SVG snapshot drops one-off visits; HTML keeps everything


def parse_latlng(s: str) -> tuple[float, float]:
    # "12.3456789°, -98.7654321°"
    a, b = s.replace("°", "").split(",")
    return float(a.strip()), float(b.strip())


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    R = 6371000.0
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


class UnionFind:
    def __init__(self, items):
        self.p = {x: x for x in items}

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb


def main():
    with open(INPUT) as f:
        data = json.load(f)

    # ---- 1. Collect per-placeId info from visits ----
    place_info: dict[str, dict] = {}  # placeId -> {coords, semantic_types, visit_times}
    visit_sequence: list[tuple[datetime, str]] = []  # (time, placeId) for edge building

    for seg in data["semanticSegments"]:
        if "visit" not in seg:
            continue
        tc = seg["visit"]["topCandidate"]
        pid = tc["placeId"]
        latlng = parse_latlng(tc["placeLocation"]["latLng"])
        stype = tc.get("semanticType", "UNKNOWN")
        start = datetime.fromisoformat(seg["startTime"])

        info = place_info.setdefault(pid, {"coords": [], "stypes": Counter(), "n": 0})
        info["coords"].append(latlng)
        info["stypes"][stype] += 1
        info["n"] += 1
        visit_sequence.append((start, pid))

    # ---- 2. Cluster placeIds by proximity (greedy union-find) ----
    pids = list(place_info.keys())
    centers = {pid: place_info[pid]["coords"][0] for pid in pids}  # pick first sample
    uf = UnionFind(pids)
    for i, a in enumerate(pids):
        for b in pids[i + 1 :]:
            if haversine_m(centers[a], centers[b]) <= MERGE_RADIUS_M:
                uf.union(a, b)

    cluster_members: dict[str, list[str]] = defaultdict(list)
    for pid in pids:
        cluster_members[uf.find(pid)].append(pid)

    # ---- 3. Build node list (one per cluster) ----
    nodes = []
    pid_to_cluster: dict[str, str] = {}
    for root, members in cluster_members.items():
        # aggregate
        all_coords = []
        stypes = Counter()
        n = 0
        for pid in members:
            info = place_info[pid]
            all_coords.extend(info["coords"])
            stypes.update(info["stypes"])
            n += info["n"]
            pid_to_cluster[pid] = root
        # centroid
        lat = sum(c[0] for c in all_coords) / len(all_coords)
        lng = sum(c[1] for c in all_coords) / len(all_coords)
        # dominant semantic type, ignoring UNKNOWN if anything else exists
        non_unknown = Counter({k: v for k, v in stypes.items() if k != "UNKNOWN"})
        dominant = non_unknown.most_common(1)[0][0] if non_unknown else "UNKNOWN"
        nodes.append({
            "id": root,
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "visits": n,
            "semantic_type": dominant,
            "placeIds": members,
        })

    # ---- 4. Build edges from time-adjacent visits ----
    visit_sequence.sort(key=lambda x: x[0])
    edge_data: dict[tuple[str, str], dict] = {}
    for (_, a_pid), (_, b_pid) in zip(visit_sequence, visit_sequence[1:]):
        a, b = pid_to_cluster[a_pid], pid_to_cluster[b_pid]
        if a == b:
            continue
        key = tuple(sorted((a, b)))
        e = edge_data.setdefault(key, {"weight": 0})
        e["weight"] += 1

    # Layer in transport modes from activity segments
    # (activity has start/end latLng, not placeId -- match to nearest cluster)
    node_coords = {n["id"]: (n["lat"], n["lng"]) for n in nodes}

    def nearest_cluster(latlng, max_m=150):
        best, bestd = None, float("inf")
        for nid, c in node_coords.items():
            d = haversine_m(latlng, c)
            if d < bestd:
                best, bestd = nid, d
        return best if bestd <= max_m else None

    activity_modes: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for seg in data["semanticSegments"]:
        if "activity" not in seg:
            continue
        act = seg["activity"]
        try:
            sa = parse_latlng(act["start"]["latLng"])
            ea = parse_latlng(act["end"]["latLng"])
        except (KeyError, ValueError):
            continue
        a = nearest_cluster(sa)
        b = nearest_cluster(ea)
        if not a or not b or a == b:
            continue
        mode = act.get("topCandidate", {}).get("type", "UNKNOWN")
        activity_modes[tuple(sorted((a, b)))][mode] += 1

    edges = []
    for (a, b), e in edge_data.items():
        modes = activity_modes.get((a, b), Counter())
        edges.append({
            "source": a,
            "target": b,
            "weight": e["weight"],
            "modes": dict(modes),
        })

    # ---- 5. Merge reverse-geocode cache if present ----
    try:
        with open("geocode_cache.json") as f:
            cache = json.load(f)
        hit = 0
        for n in nodes:
            key = f"{n['lat']:.5f},{n['lng']:.5f}"
            if key in cache:
                n["name"] = cache[key].get("name") or "?"
                n["display_name"] = cache[key].get("display_name", "")
                hit += 1
        print(f"geocode: {hit}/{len(nodes)} nodes named from cache")
    except FileNotFoundError:
        print("geocode_cache.json not found — nodes will be unnamed")

    # ---- 6. Emit ----
    times = [t for t, _ in visit_sequence]
    meta = {
        "start": times[0].isoformat(),
        "end": times[-1].isoformat(),
        "n_visits": len(visit_sequence),
        "n_clusters_raw": len(pids),
        "n_clusters_merged": len(nodes),
        "merge_radius_m": MERGE_RADIUS_M,
    }

    graph_payload = {"nodes": nodes, "edges": edges, "meta": meta}
    with open(OUTPUT, "w") as f:
        json.dump(graph_payload, f, indent=2)

    print(f"Wrote {OUTPUT}")
    print(f"  nodes: {len(nodes)} (merged from {len(pids)} placeIds)")
    print(f"  edges: {len(edges)}")
    print(f"  visits: {len(visit_sequence)} over {meta['start'][:10]} → {meta['end'][:10]}")
    print()
    print("Top 10 nodes by visits:")
    for n in sorted(nodes, key=lambda x: -x["visits"])[:10]:
        print(f"  {n['visits']:4d}× [{n['semantic_type']:18s}] {n['lat']:.4f},{n['lng']:.4f}")

    # ---- 7. Emit two artifacts into dist/ ----
    os.makedirs(DIST, exist_ok=True)
    emit_html(graph_payload)
    emit_svg(graph_payload)


def emit_html(graph_payload):
    """Inline CSS + graph data into template.html, write to dist/nodemap.html."""
    if not (os.path.exists(TEMPLATE) and os.path.exists(CSS)):
        print(f"skipped html ({TEMPLATE} or {CSS} missing)")
        return
    with open(TEMPLATE) as f:
        html = f.read()
    with open(CSS) as f:
        css = f.read()
    # Escape </ so JSON can't break out of the <script> block
    data_payload = json.dumps(graph_payload, ensure_ascii=False).replace("</", "<\\/")
    style_block = f"<!--STYLE:START--><style>\n{css}\n</style><!--STYLE:END-->"
    data_block = (
        f'<!--DATA:START--><script id="graph-data" type="application/json">'
        f"{data_payload}</script><!--DATA:END-->"
    )
    html, n_s = re.subn(r"<!--STYLE:START-->.*?<!--STYLE:END-->", lambda _: style_block, html, count=1, flags=re.S)
    html, n_d = re.subn(r"<!--DATA:START-->.*?<!--DATA:END-->",   lambda _: data_block,  html, count=1, flags=re.S)
    if not n_s or not n_d:
        print(f"⚠ {TEMPLATE} missing sentinels (STYLE={n_s}, DATA={n_d})")
        return
    with open(DIST_HTML, "w") as f:
        f.write(html)
    print(f"Wrote {DIST_HTML} ({len(html)//1024} KB)")


def emit_svg(graph_payload):
    """Run Fruchterman-Reingold layout in Python, render static SVG to dist/nodemap.svg.
    Filters to SVG_MIN_VISITS visits and to the largest connected component, so the
    snapshot stays a focused view of recurring places."""
    nodes_all = graph_payload["nodes"]
    edges_all = graph_payload["edges"]
    keep = {n["id"] for n in nodes_all if n["visits"] >= SVG_MIN_VISITS}
    edges = [e for e in edges_all if e["source"] in keep and e["target"] in keep]

    # Largest connected component
    adj = defaultdict(set)
    for e in edges:
        adj[e["source"]].add(e["target"])
        adj[e["target"]].add(e["source"])
    seen, components = set(), []
    for nid in keep:
        if nid in seen:
            continue
        stack, comp = [nid], set()
        while stack:
            x = stack.pop()
            if x in comp:
                continue
            comp.add(x); seen.add(x)
            stack.extend(adj[x])
        components.append(comp)
    main = max(components, key=len) if components else set()

    nodes = [n for n in nodes_all if n["id"] in main]
    edges = [e for e in edges if e["source"] in main and e["target"] in main]
    pos = layout_fr(nodes, edges, SVG_W, SVG_H)
    svg = render_svg(nodes, edges, pos, SVG_W, SVG_H)
    with open(DIST_SVG, "w") as f:
        f.write(svg)
    dropped_iso = len(keep) - len(main)
    print(
        f"Wrote {DIST_SVG} ({len(svg)//1024} KB, {len(nodes)}/{len(nodes_all)} nodes "
        f"[≥{SVG_MIN_VISITS} visits, main component], {len(edges)} edges"
        + (f", dropped {dropped_iso} isolated" if dropped_iso else "")
        + ")"
    )


def layout_fr(nodes, edges, W, H, iterations=350):
    """Fruchterman-Reingold force-directed layout with edge-weight scaling and
    a final non-overlap pass. Deterministic seed."""
    import random
    rng = random.Random(42)
    n = len(nodes)
    if n == 0:
        return {}

    max_visits = max(nd["visits"] for nd in nodes)
    radius = {nd["id"]: 3 + 21 * math.sqrt(nd["visits"] / max_visits) for nd in nodes}

    # Seed anchors near center, others outward
    cx, cy = W / 2, H / 2
    pos = {}
    for nd in nodes:
        bias = 0.3 + 0.7 * (1 - nd["visits"] / max_visits)
        ang = rng.uniform(0, 2 * math.pi)
        r = bias * min(W, H) * 0.35
        pos[nd["id"]] = [cx + r * math.cos(ang), cy + r * math.sin(ang)]

    area = W * H
    k = math.sqrt(area / n) * 0.85
    t = W / 8.0

    max_w = max(e["weight"] for e in edges) or 1
    es = [(e["source"], e["target"], e["weight"] / max_w) for e in edges]

    for it in range(iterations):
        disp = {nid: [0.0, 0.0] for nid in pos}
        # Repulsion (n²)
        ids = list(pos.keys())
        for i in range(n):
            ai = ids[i]; ax, ay = pos[ai]
            for j in range(i + 1, n):
                bj = ids[j]; bx, by = pos[bj]
                dx = ax - bx; dy = ay - by
                d2 = dx * dx + dy * dy
                if d2 < 0.01:
                    d2 = 0.01; dx = 0.1
                d = math.sqrt(d2)
                f = (k * k) / d
                fx = dx / d * f; fy = dy / d * f
                disp[ai][0] += fx; disp[ai][1] += fy
                disp[bj][0] -= fx; disp[bj][1] -= fy
        # Attraction along edges (weight scales pull)
        for s, tgt, wn in es:
            ax, ay = pos[s]; bx, by = pos[tgt]
            dx = ax - bx; dy = ay - by
            d = max(math.sqrt(dx * dx + dy * dy), 0.01)
            f = (d * d / k) * (0.4 + 1.2 * wn)
            fx = dx / d * f; fy = dy / d * f
            disp[s][0] -= fx; disp[s][1] -= fy
            disp[tgt][0] += fx; disp[tgt][1] += fy
        # Apply with temperature cap; no bounds clamp (autofit at the end)
        for nid, (dx, dy) in disp.items():
            d = max(math.sqrt(dx * dx + dy * dy), 0.01)
            pos[nid][0] += dx / d * min(d, t)
            pos[nid][1] += dy / d * min(d, t)
        t *= 0.96

    # Final overlap relaxation
    for _ in range(40):
        moved = False
        ids = list(pos.keys())
        for i in range(n):
            ai = ids[i]
            for j in range(i + 1, n):
                bj = ids[j]
                ax, ay = pos[ai]; bx, by = pos[bj]
                min_d = radius[ai] + radius[bj] + 3
                dx = ax - bx; dy = ay - by
                d = math.sqrt(dx * dx + dy * dy) or 0.01
                if d < min_d:
                    push = (min_d - d) / 2
                    pos[ai][0] += dx / d * push; pos[ai][1] += dy / d * push
                    pos[bj][0] -= dx / d * push; pos[bj][1] -= dy / d * push
                    moved = True
        if not moved:
            break

    # ---- Autofit: scale & translate so the graph (with node radii) fills canvas with margin ----
    margin = 60
    rmax = max(radius.values())
    xs = [p[0] for p in pos.values()]
    ys = [p[1] for p in pos.values()]
    extent_x = max(xs) - min(xs) + 2 * rmax
    extent_y = max(ys) - min(ys) + 2 * rmax
    scale = min((W - 2 * margin) / extent_x, (H - 2 * margin) / extent_y)
    # Center the scaled layout
    cx_layout = (min(xs) + max(xs)) / 2
    cy_layout = (min(ys) + max(ys)) / 2
    for nid in pos:
        pos[nid][0] = (pos[nid][0] - cx_layout) * scale + W / 2
        pos[nid][1] = (pos[nid][1] - cy_layout) * scale + H / 2
    return pos


def render_svg(nodes, edges, pos, W, H):
    from html import escape
    max_visits = max(n["visits"] for n in nodes)
    max_w = max(e["weight"] for e in edges) or 1

    def r(v): return 3 + 21 * math.sqrt(v / max_visits)
    def sw(w): return 0.4 + 2.6 * (w / max_w)

    def node_style(stype):
        if stype in ("INFERRED_HOME", "INFERRED_WORK"):
            return ' fill="#000"'
        if stype == "SEARCHED_ADDRESS":
            return ' fill="#fff" stroke-dasharray="2 2"'
        return ' fill="#fff"'

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
        f'width="{W}" height="{H}" font-family="Helvetica, Arial, sans-serif">',
        '<style>',
        '  text { font-size: 11px; fill: #000; paint-order: stroke; '
        'stroke: #fff; stroke-width: 3; }',
        '  .edge { stroke: #bbb; fill: none; }',
        '  .node { stroke: #000; stroke-width: 1.5; }',
        '</style>',
        f'<rect width="{W}" height="{H}" fill="#fff"/>',
        '<g class="edges">',
    ]
    for e in edges:
        x1, y1 = pos[e["source"]]; x2, y2 = pos[e["target"]]
        out.append(
            f'<line class="edge" x1="{x1:.1f}" y1="{y1:.1f}" '
            f'x2="{x2:.1f}" y2="{y2:.1f}" stroke-width="{sw(e["weight"]):.2f}"/>'
        )
    out.append('</g><g class="nodes">')
    for n in nodes:
        x, y = pos[n["id"]]
        out.append(
            f'<circle class="node" cx="{x:.1f}" cy="{y:.1f}" '
            f'r="{r(n["visits"]):.1f}"{node_style(n["semantic_type"])}/>'
        )
    out.append('</g><g class="labels">')
    for n in nodes:
        if n["visits"] < LABEL_MIN_VISITS:
            continue
        x, y = pos[n["id"]]
        out.append(
            f'<text x="{x:.1f}" y="{(y - r(n["visits"]) - 4):.1f}" '
            f'text-anchor="middle">{escape(n.get("name") or "?")}</text>'
        )
    out.append('</g></svg>\n')
    return "\n".join(out)


if __name__ == "__main__":
    main()
