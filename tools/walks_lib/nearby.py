"""Closest-approach nearby posts index builder (data/generated/nearby.json)."""

from __future__ import annotations

import collections
import json
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from .constants import KM_PER_MILE, NEARBY_MAX_ITEMS, NEARBY_RADIUS_KM, NEARBY_SAMPLE_STEP_M
from .tracks import min_points_distance_km, sample_track_points


def build_nearby_posts(
    posts: List[Dict],
    dobih_hills: Dict[int, Dict],
    places_index: Dict[str, Dict],
    gaz_places: Dict[str, Dict],
    canon_place: Callable[[str], Tuple[str, str]],
    gen_data: Path,
) -> Dict[str, List[Dict]]:
    """Compute and write data/generated/nearby.json."""
    # 3b. Nearby posts (data/generated/nearby.json) — closest-approach distance across
    # sampled points along each walk's full track (falling back to front-matter lat/lon,
    # gazetteer start/end places, bagged hills, and geotagged photos when no track exists).
    located_posts: List[Tuple[Dict, List[Tuple[float, float]], Tuple[float, float, float, float]]] = []
    for p in posts:
        if p["unpublished"] or p.get("strip_location"):
            continue
        pts: List[Tuple[float, float]] = []
        c_segs = p.get("coord_segments") or ([p["coords"]] if p.get("coords") else [])
        if c_segs:
            pts = sample_track_points(c_segs, step_m=NEARBY_SAMPLE_STEP_M)
        if not pts:
            if p.get("fm_lat") is not None and p.get("fm_lon") is not None:
                pts.append((float(p["fm_lat"]), float(p["fm_lon"])))
            for raw_pl in (p.get("start"), p.get("end")):
                if raw_pl:
                    ps, _ = canon_place(raw_pl)
                    info = places_index.get(ps) or gaz_places.get(ps) or {}
                    if info.get("lat") is not None and info.get("lon") is not None:
                        pts.append((float(info["lat"]), float(info["lon"])))
            for hid in p.get("hills") or []:
                if hid in dobih_hills and dobih_hills[hid].get("lat") is not None:
                    pts.append((float(dobih_hills[hid]["lat"]), float(dobih_hills[hid]["lon"])))
            for ph in p.get("photos") or []:
                if ph.get("lat") is not None and ph.get("lon") is not None:
                    pts.append((float(ph["lat"]), float(ph["lon"])))
        if pts:
            lats_p = [pt[0] for pt in pts]
            lons_p = [pt[1] for pt in pts]
            bbox = (min(lats_p), max(lats_p), min(lons_p), max(lons_p))
            located_posts.append((p, pts, bbox))

    cand_map: Dict[int, List[Tuple[float, Dict]]] = collections.defaultdict(list)
    n_loc = len(located_posts)
    for i in range(n_loc):
        pa, pts_a, bbox_a = located_posts[i]
        for j in range(i + 1, n_loc):
            pb, pts_b, bbox_b = located_posts[j]
            d_km = min_points_distance_km(pts_a, bbox_a, pts_b, bbox_b, NEARBY_RADIUS_KM)
            if d_km is not None:
                cand_map[i].append((d_km, pb))
                cand_map[j].append((d_km, pa))

    nearby_out: Dict[str, List[Dict]] = {}
    for i, (pa, _, _) in enumerate(located_posts):
        cand = cand_map.get(i)
        if cand:
            cand.sort(key=lambda item: (round(item[0], 2), item[1]["date"]), reverse=False)
            nearby_out[pa["url"]] = [
                {
                    "url": pb["url"],
                    "title": pb["title"],
                    "date": pb["date_ymd"],
                    "distance_km": round(d_km, 1),
                    "distance_mi": round(d_km / KM_PER_MILE, 1),
                    "categories": pb["categories"],
                }
                for d_km, pb in cand[:NEARBY_MAX_ITEMS]
            ]
    (gen_data / "nearby.json").write_text(json.dumps(nearby_out, indent=2, ensure_ascii=False), encoding="utf-8")
    return nearby_out
