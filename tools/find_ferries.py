#!/usr/bin/env python3
"""
One-off helper to detect ferry crossings in blog posts by matching GPX/FIT tracks
and inter-segment gaps against OpenStreetMap `route=ferry` ways.

Usage:
    python3 tools/find_ferries.py --root /path/to/site
    python3 tools/find_ferries.py --root /path/to/site --cache /tmp/osm_ferries.json
"""

import argparse
import collections
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Reuse parsers and geometry helpers from prebuild.py
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prebuild  # noqa: E402

OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

# Default UK + Ireland bounding box and bundled offline dataset
DEFAULT_BBOX = (49.8, -8.5, 61.0, 2.0)
BUNDLED_FERRIES_PATH = Path(__file__).resolve().parent / "data" / "osm_ferries_uk.json"
FERRY_WORD_RE = re.compile(r"\bferr(?:y|ies|yman)\b", re.IGNORECASE)


def fetch_osm_ferries(
    bbox: Tuple[float, float, float, float],
    cache_path: Optional[Path] = None,
    refresh: bool = False,
) -> List[Dict]:
    """Load OSM `way[route=ferry]` geometries from cache or bundled dataset (querying Overpass only if needed)."""
    if not refresh:
        if cache_path and cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        if BUNDLED_FERRIES_PATH.is_file():
            return json.loads(BUNDLED_FERRIES_PATH.read_text(encoding="utf-8"))

    s, w, n, e = bbox
    query = f'[out:json][timeout:30];way["route"="ferry"]({s},{w},{n},{e});out tags geom;'
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")

    raw = None
    errors: List[str] = []
    for url in OVERPASS_URLS:
        host = urllib.parse.urlparse(url).netloc
        try:
            req = urllib.request.Request(
                url,
                data=data,
                headers={"User-Agent": "walks-blog-find-ferries/1.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=35) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
            if not body or not body.startswith("{"):
                raise ValueError("empty or non-JSON response")
            raw = json.loads(body)
            break
        except Exception as exc:
            errors.append(f"{host}: {exc}")
    if raw is None:
        raise RuntimeError("Overpass query failed (" + "; ".join(errors) + ")")

    ferries: List[Dict] = []
    for el in raw.get("elements") or []:
        if el.get("type") != "way":
            continue
        geom = el.get("geometry") or []
        if len(geom) < 2:
            continue
        pts = [(float(p["lat"]), float(p["lon"])) for p in geom]
        tags = el.get("tags") or {}
        name = (tags.get("name") or tags.get("operator") or "").strip()
        length_m = sum(prebuild.haversine_m(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1]) for i in range(1, len(pts)))
        if length_m < 40:
            continue
        ferries.append(
            {
                "id": el["id"],
                "name": name or f"Ferry (OSM #{el['id']})",
                "has_name": bool(name),
                "foot": tags.get("foot", ""),
                "pts": pts,
                "length_m": round(length_m, 1),
            }
        )

    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(ferries, separators=(",", ":")), encoding="utf-8")
    return ferries


def _point_to_segment_m(lat: float, lon: float, a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Approximate perpendicular distance in metres from (lat, lon) to segment a-b."""
    cos_lat = math.cos(math.radians(lat))
    m_per_deg_lat = 111320.0
    m_per_deg_lon = 111320.0 * cos_lat
    ax, ay = (a[1] - lon) * m_per_deg_lon, (a[0] - lat) * m_per_deg_lat
    bx, by = (b[1] - lon) * m_per_deg_lon, (b[0] - lat) * m_per_deg_lat
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom < 1e-6:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / denom))
    px, py = ax + t * dx, ay + t * dy
    return math.hypot(px, py)


def point_to_polyline_m(lat: float, lon: float, pts: List[Tuple[float, float]]) -> float:
    best = 1e9
    for i in range(1, len(pts)):
        d = _point_to_segment_m(lat, lon, pts[i - 1], pts[i])
        if d < best:
            best = d
    return best


def build_ferry_grid(ferries: List[Dict], cell_deg: float = 0.05) -> Dict[Tuple[int, int], List[int]]:
    grid: Dict[Tuple[int, int], List[int]] = collections.defaultdict(list)
    for idx, f in enumerate(ferries):
        seen = set()
        for lat, lon in f["pts"]:
            cy = int(math.floor(lat / cell_deg))
            cx = int(math.floor(lon / cell_deg))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    key = (cy + dy, cx + dx)
                    if key not in seen:
                        seen.add(key)
                        grid[key].append(idx)
    return grid


def nearby_ferry_indices(lat: float, lon: float, grid: Dict[Tuple[int, int], List[int]], cell_deg: float = 0.05) -> List[int]:
    return grid.get((int(math.floor(lat / cell_deg)), int(math.floor(lon / cell_deg))), [])


def analyze_post(
    md: Path,
    root: Path,
    ferries: List[Dict],
    grid: Dict[Tuple[int, int], List[int]],
) -> Optional[Dict]:
    fm, body = prebuild.read_front_matter(md)
    if fm.get("draft"):
        return None
    rel_path = str(md.relative_to(root))
    title = str(fm.get("title") or md.parent.name)
    date_str = str(fm.get("date") or "")[:10]
    cats = fm.get("categories") or []
    mentions_ferry = bool(FERRY_WORD_RE.search(title + "\n" + body))

    all_gpx = sorted(
        [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() == ".gpx" and not f.name.lower().startswith("ferry")],
        key=lambda f: f.name.lower(),
    )
    all_fit = sorted(
        [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() == ".fit" and not f.name.lower().startswith("ferry")],
        key=lambda f: f.name.lower(),
    )
    track_files = all_gpx if all_gpx else all_fit

    gap_matches: List[Dict] = []
    recorded_matches: List[Dict] = []
    endpoint_matches: List[Dict] = []

    if track_files:
        parsed_files = [(tf.name, prebuild.parse_track(tf).get("raw_segments") or []) for tf in track_files]
        segments, _gaps = prebuild.clean_and_group_tracks(parsed_files)

        # 1. Check inter-segment gaps against OSM ferry ways
        for gi in range(len(segments) - 1):
            p1 = segments[gi][-1]
            p2 = segments[gi + 1][0]
            gap_m = prebuild.haversine_m(p1[0], p1[1], p2[0], p2[1])
            if gap_m < 40:
                continue
            cand_ids = set(nearby_ferry_indices(p1[0], p1[1], grid)) & set(nearby_ferry_indices(p2[0], p2[1], grid))
            best = None
            for fi in cand_ids:
                f = ferries[fi]
                d1 = point_to_polyline_m(p1[0], p1[1], f["pts"])
                d2 = point_to_polyline_m(p2[0], p2[1], f["pts"])
                if d1 <= 220 and d2 <= 220:
                    score = d1 + d2
                    if best is None or score < best[0]:
                        best = (score, f, d1, d2)
            if best:
                _, f, d1, d2 = best
                gap_matches.append(
                    {
                        "gap": gi + 1,
                        "name": f["name"],
                        "osm_id": f["id"],
                        "gap_m": round(gap_m),
                        "end_dist_m": [round(d1), round(d2)],
                    }
                )

        # 2. Check recorded track points against OSM ferry ways
        cum_km = 0.0
        # Collect candidate ferry IDs touched anywhere along the track
        active_runs: Dict[int, List[Tuple[float, Tuple]]] = {}
        completed_runs: List[Tuple[int, float, float, float, int]] = []  # (fi, start_km, end_km, dist_m, seg_idx)

        def _flush_run(fi: int, seg_idx: int) -> None:
            run = active_runs.pop(fi, None)
            if not run or len(run) < 2:
                return
            r_dist = sum(
                prebuild.haversine_m(run[k - 1][1][0], run[k - 1][1][1], run[k][1][0], run[k][1][1])
                for k in range(1, len(run))
            )
            f = ferries[fi]
            # Require at least 100m on water AND either >= 40% of ferry length or >= 250m
            if r_dist >= 100 and (r_dist >= 0.4 * f["length_m"] or r_dist >= 250):
                completed_runs.append((fi, run[0][0], run[-1][0], r_dist, seg_idx))

        for si, seg in enumerate(segments):
            for pi, pt in enumerate(seg):
                if pi > 0:
                    cum_km += prebuild.haversine_m(seg[pi - 1][0], seg[pi - 1][1], pt[0], pt[1]) / 1000.0
                lat, lon = pt[0], pt[1]
                cands = nearby_ferry_indices(lat, lon, grid)
                hit_fis = set()
                for fi in cands:
                    if point_to_polyline_m(lat, lon, ferries[fi]["pts"]) <= 80.0:
                        hit_fis.add(fi)
                for fi in list(active_runs.keys()):
                    if fi not in hit_fis:
                        _flush_run(fi, si)
                for fi in hit_fis:
                    active_runs.setdefault(fi, []).append((cum_km, pt))
            for fi in list(active_runs.keys()):
                _flush_run(fi, si)

        # Merge overlapping runs (different OSM ways for same crossing -> keep longest/named)
        completed_runs.sort(key=lambda r: (r[1], -r[3]))
        merged_runs: List[Tuple[int, float, float, float, int]] = []
        for r in completed_runs:
            if merged_runs and r[1] <= merged_runs[-1][2] + 0.15:
                prev = merged_runs[-1]
                # Prefer named ferry or longer overlap
                if (ferries[r[0]]["has_name"] and not ferries[prev[0]]["has_name"]) or r[3] > prev[3]:
                    merged_runs[-1] = (r[0], min(prev[1], r[1]), max(prev[2], r[2]), max(prev[3], r[3]), r[4])
                else:
                    merged_runs[-1] = (prev[0], prev[1], max(prev[2], r[2]), prev[3], prev[4])
            else:
                merged_runs.append(r)

        for fi, s_km, e_km, r_dist, si in merged_runs:
            f = ferries[fi]
            recorded_matches.append(
                {
                    "name": f["name"],
                    "osm_id": f["id"],
                    "start_km": round(s_km, 2),
                    "end_km": round(e_km, 2),
                    "overlap_m": round(r_dist),
                    "ferry_length_m": round(f["length_m"]),
                    "segment": si + 1,
                }
            )

        # 3. Check start/end endpoints near ferry piers (possible stage-boundary ferries)
        if segments:
            matched_osm_ids = {m["osm_id"] for m in gap_matches} | {m["osm_id"] for m in recorded_matches}
            for which, pt in (("start", segments[0][0]), ("end", segments[-1][-1])):
                best_ep = None
                for fi in nearby_ferry_indices(pt[0], pt[1], grid):
                    f = ferries[fi]
                    if f["id"] in matched_osm_ids:
                        continue
                    d_start = prebuild.haversine_m(pt[0], pt[1], f["pts"][0][0], f["pts"][0][1])
                    d_end = prebuild.haversine_m(pt[0], pt[1], f["pts"][-1][0], f["pts"][-1][1])
                    d_pier = min(d_start, d_end)
                    if d_pier <= 150:
                        if best_ep is None or d_pier < best_ep[0]:
                            best_ep = (d_pier, f)
                if best_ep:
                    d_pier, f = best_ep
                    endpoint_matches.append(
                        {
                            "endpoint": which,
                            "name": f["name"],
                            "osm_id": f["id"],
                            "pier_dist_m": round(d_pier),
                            "ferry_length_m": round(f["length_m"]),
                        }
                    )

    if not (gap_matches or recorded_matches or endpoint_matches or mentions_ferry):
        return None

    return {
        "date": date_str,
        "title": title,
        "rel_path": rel_path,
        "categories": cats,
        "has_track": bool(track_files),
        "mentions_ferry": mentions_ferry,
        "gap_matches": gap_matches,
        "recorded_matches": recorded_matches,
        "endpoint_matches": endpoint_matches,
        "existing_ferries": fm.get("ferries") or [],
    }


def analyze_post_offline(md: Path, root: Path) -> Optional[Dict]:
    """Fallback local heuristic when OSM Overpass is unavailable: detects low-elevation fast
    runs (>= 8.5 km/h, >= 150 m, ele < 25 m), inter-segment gaps, and ferry text mentions."""
    fm, body = prebuild.read_front_matter(md)
    if fm.get("draft"):
        return None
    rel_path = str(md.relative_to(root))
    title = str(fm.get("title") or md.parent.name)
    date_str = str(fm.get("date") or "")[:10]
    cats = fm.get("categories") or []
    mentions_ferry = bool(FERRY_WORD_RE.search(title + "\n" + body))

    all_gpx = sorted(
        [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() == ".gpx" and not f.name.lower().startswith("ferry")],
        key=lambda f: f.name.lower(),
    )
    all_fit = sorted(
        [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() == ".fit" and not f.name.lower().startswith("ferry")],
        key=lambda f: f.name.lower(),
    )
    track_files = all_gpx if all_gpx else all_fit

    fast_runs: List[Dict] = []
    gap_matches: List[Dict] = []
    if track_files:
        parsed_files = [(tf.name, prebuild.parse_track(tf).get("raw_segments") or []) for tf in track_files]
        segments, _gaps = prebuild.clean_and_group_tracks(parsed_files)
        for gi in range(len(segments) - 1):
            p1, p2 = segments[gi][-1], segments[gi + 1][0]
            e1 = p1[2] if len(p1) > 2 and p1[2] is not None else 0
            e2 = p2[2] if len(p2) > 2 and p2[2] is not None else 0
            gap_m = prebuild.haversine_m(p1[0], p1[1], p2[0], p2[1])
            if gap_m >= 80 and max(e1, e2) < 25:
                gap_matches.append({"gap": gi + 1, "name": "Possible ferry gap", "gap_m": round(gap_m)})
        cum_km = 0.0
        for si, seg in enumerate(segments):
            cur = None
            for pi, pt in enumerate(seg):
                if pi == 0:
                    continue
                p0 = seg[pi - 1]
                d = prebuild.haversine_m(p0[0], p0[1], pt[0], pt[1])
                cum_km += d / 1000.0
                t0, t1 = prebuild._pt_time_s(p0), prebuild._pt_time_s(pt)
                spd = (d / (t1 - t0)) * 3.6 if (t0 and t1 and t1 > t0) else 0.0
                ele = pt[2] if len(pt) > 2 and pt[2] is not None else 0.0
                if spd >= 8.5 and ele < 25:
                    if cur is None:
                        cur = [cum_km - d / 1000.0, cum_km, spd]
                    else:
                        cur[1] = cum_km
                        cur[2] = max(cur[2], spd)
                else:
                    if cur and (cur[1] - cur[0]) >= 0.15:
                        fast_runs.append(
                            {
                                "name": "Fast low-elevation segment",
                                "start_km": round(cur[0], 2),
                                "end_km": round(cur[1], 2),
                                "overlap_m": round((cur[1] - cur[0]) * 1000),
                                "ferry_length_m": round((cur[1] - cur[0]) * 1000),
                                "max_kmh": round(cur[2], 1),
                                "segment": si + 1,
                            }
                        )
                    cur = None
            if cur and (cur[1] - cur[0]) >= 0.15:
                fast_runs.append(
                    {
                        "name": "Fast low-elevation segment",
                        "start_km": round(cur[0], 2),
                        "end_km": round(cur[1], 2),
                        "overlap_m": round((cur[1] - cur[0]) * 1000),
                        "ferry_length_m": round((cur[1] - cur[0]) * 1000),
                        "max_kmh": round(cur[2], 1),
                        "segment": si + 1,
                    }
                )

    if not (gap_matches or fast_runs or mentions_ferry):
        return None
    return {
        "date": date_str,
        "title": title,
        "rel_path": rel_path,
        "categories": cats,
        "has_track": bool(track_files),
        "mentions_ferry": mentions_ferry,
        "gap_matches": gap_matches,
        "recorded_matches": fast_runs,
        "endpoint_matches": [],
        "existing_ferries": fm.get("ferries") or [],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Detect ferry crossings in walk GPX/FIT tracks using OSM route=ferry.")
    ap.add_argument("--root", type=Path, required=True, help="Site root directory containing content/posts/")
    ap.add_argument("--cache", type=Path, default=None, help="Optional JSON cache path for Overpass ferry data")
    ap.add_argument("--refresh", action="store_true", help="Re-query Overpass API instead of using the bundled UK & Ireland dataset")
    ap.add_argument("--json", type=Path, default=None, help="Optional path to write full JSON report")
    ap.add_argument("--offline", action="store_true", help="Skip OSM ferry geometries and use local speed/gap/text heuristics")
    args = ap.parse_args()

    ferries: Optional[List[Dict]] = None
    grid: Dict[Tuple[int, int], List[int]] = {}
    if not args.offline:
        try:
            ferries = fetch_osm_ferries(DEFAULT_BBOX, cache_path=args.cache, refresh=args.refresh)
            print(f"Loaded {len(ferries)} OSM ferry ways.")
            grid = build_ferry_grid(ferries)
        except Exception as exc:
            print(f"Warning: {exc}\nFalling back to --offline local heuristics.")

    posts_dir = args.root / "content" / "posts"
    results: List[Dict] = []
    for md in sorted(posts_dir.rglob("index.md")):
        res = analyze_post(md, args.root, ferries, grid) if ferries is not None else analyze_post_offline(md, args.root)
        if res:
            results.append(res)

    results.sort(key=lambda r: (r["date"], r["rel_path"]))

    track_hits = [r for r in results if r["gap_matches"] or r["recorded_matches"]]
    endpoint_hits = [r for r in results if r["endpoint_matches"] and not (r["gap_matches"] or r["recorded_matches"])]
    text_only_hits = [r for r in results if r["mentions_ferry"] and not (r["gap_matches"] or r["recorded_matches"] or r["endpoint_matches"])]

    print(f"\n=== Track-matched ferry crossings ({len(track_hits)} posts) ===")
    for r in track_hits:
        print(f"\n- {r['date']} | {r['title']} ({r['rel_path']})")
        for m in r["gap_matches"]:
            print(f"    [GAP #{m['gap']}] {m['name']} (~{m['gap_m']}m)")
        for m in r["recorded_matches"]:
            print(f"    [RECORDED] {m['name']} (start_km: {m['start_km']}, end_km: {m['end_km']}, overlap {m['overlap_m']}m / ferry {m['ferry_length_m']}m)")

    print(f"\n=== Endpoint near ferry pier — possible stage-boundary ferries ({len(endpoint_hits)} posts) ===")
    for r in endpoint_hits:
        eps = ", ".join(f"{e['endpoint']} near {e['name']} ({e['pier_dist_m']}m)" for e in r["endpoint_matches"])
        print(f"- {r['date']} | {r['title']} ({r['rel_path']}): {eps}")

    print(f"\n=== Mentions 'ferry' in text (no track match / no GPX) ({len(text_only_hits)} posts) ===")
    for r in text_only_hits:
        tag = "has track" if r["has_track"] else "no track"
        print(f"- {r['date']} | {r['title']} ({r['rel_path']}) [{tag}]")

    if args.json:
        args.json.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nWrote JSON report to {args.json}")


if __name__ == "__main__":
    main()
