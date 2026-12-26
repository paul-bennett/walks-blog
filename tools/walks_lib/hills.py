"""DoBIH hill loading, GPX-to-hill matching, chronological bag numbering, and summaries."""

from __future__ import annotations

import collections
import csv
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import yaml

from .constants import (
    HILL_BBOX_PAD_LAT_DEG,
    HILL_BBOX_PAD_LON_DEG,
    HILL_MATCH_ELEV_TOLERANCE_M,
    HILL_MATCH_RADIUS_M,
    HILL_NEAR_MISS_RADIUS_M,
)
from .tracks import haversine_m
from .utils import slugify

_UK_TZ = ZoneInfo("Europe/London")


def iso_to_uk_date(ts: Optional[str]) -> Optional[str]:
    """Convert an ISO-8601 timestamp string to a UK local YYYY-MM-DD date string."""
    if not ts:
        return None
    s = str(ts).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_UK_TZ).strftime("%Y-%m-%d")
    except ValueError:
        return s[:10] if len(s) >= 10 and s[4] == "-" and s[7] == "-" else None

def load_dobih(csv_path: Path) -> Tuple[Dict[int, Dict], Dict[str, List[int]]]:
    """Load DoBIH or hill-bagging.co.uk CSV if present. Returns (hills_by_id, ids_by_classification)."""
    if not csv_path.exists():
        return {}, {}
    hills = {}
    by_class = collections.defaultdict(list)
    non_flag_cols = {
        "number", "hillnumber", "hill number", "name", "hillname", "region", "section", "area",
        "parent", "classification", "metres", "feet", "gridref", "grid ref", "gridref10",
        "colgridref", "colheight", "drop", "feature", "observations", "survey", "revision",
        "comments", "map50", "map25", "xcoord", "ycoord", "latitude", "longitude", "country",
        "climbed", "tumponly",
    }
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw_row in reader:
            row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}
            num_str = row.get("number") or row.get("hillnumber") or row.get("hill number")
            if not num_str:
                continue
            try:
                hid = int(num_str)
                lat = float(row["latitude"])
                lon = float(row["longitude"])
                metres = float(row["metres"])
            except (KeyError, ValueError):
                continue
            name = row.get("name") or row.get("hillname") or ""
            class_set = {c.strip() for c in (row.get("classification") or "").split(",") if c.strip()}
            for orig_k, orig_v in raw_row.items():
                if not orig_k:
                    continue
                k_clean = orig_k.strip()
                if k_clean.lower() not in non_flag_cols and str(orig_v).strip() == "1":
                    class_set.add(k_clean)
            classes = sorted(class_set)
            h = {
                "id": hid,
                "name": name,
                "slug": f"{slugify(name)}-{hid}",
                "metres": round(metres, 1),
                "feet": int(round(metres * 3.28084)),
                "drop": float(row["drop"]) if row.get("drop") else 0.0,
                "grid_ref": row.get("grid ref") or row.get("gridref") or "",
                "section": row.get("section") or row.get("region") or "",
                "area": row.get("area") or row.get("country") or "",
                "lat": round(lat, 5),
                "lon": round(lon, 5),
                "classes": classes,
            }
            hills[hid] = h
            for c in classes:
                by_class[c].append(hid)
    return hills, by_class


def match_gpx_to_hills(
    pts: List[Tuple[float, float, Optional[float]]],
    hills: Dict[int, Dict],
    extra_ids: Optional[List[int]] = None,
) -> Tuple[List[int], List[Dict], Dict[str, int]]:
    """Match GPX points against DoBIH summits: hit <= 25m (+ 30m vertical), near miss 25-100m.

    Uses a 2D spatial grid over candidate hills so each trackpoint only checks hills in its
    3x3 cell neighbourhood (~220m+ radius, well above HILL_NEAR_MISS_RADIUS_M), turning
    O(H * P) into O(H + P) for large multi-track posts while preserving exact results.

    Returns (ordered_hits, near_misses, hill_order) where ordered_hits is sorted chronologically
    by first summit pass along pts, and hill_order maps str(hid) -> point index along pts
    for hits, near misses, and any extra_ids (manual front-matter hills).
    """
    if not pts or not hills:
        return [], [], {}
    lats = [p[0] for p in pts]
    lons = [p[1] for p in pts]
    min_lat, max_lat = min(lats) - HILL_BBOX_PAD_LAT_DEG, max(lats) + HILL_BBOX_PAD_LAT_DEG
    min_lon, max_lon = min(lons) - HILL_BBOX_PAD_LON_DEG, max(lons) + HILL_BBOX_PAD_LON_DEG
    extra_set = set(extra_ids or [])

    # Grid cell size: 0.002 deg lat (~222 m) x 0.004 deg lon (~216 m at 61°N).
    # Checking the 3x3 neighbourhood guarantees finding every hill within 100 m.
    cell_lat = 0.002
    cell_lon = 0.004
    grid: Dict[Tuple[int, int], List[Tuple[int, Dict]]] = {}
    in_bbox_ids = set()
    for hid, h in hills.items():
        h_lat, h_lon = h["lat"], h["lon"]
        if min_lat <= h_lat <= max_lat and min_lon <= h_lon <= max_lon:
            in_bbox_ids.add(hid)
            ck = (math.floor(h_lat / cell_lat), math.floor(h_lon / cell_lon))
            grid.setdefault(ck, []).append((hid, h))

    # Track best distance, elevation, point index, and first valid hit index per candidate hill
    best_d: Dict[int, float] = {}
    best_ele: Dict[int, Optional[float]] = {}
    best_idx: Dict[int, int] = {}
    first_hit_idx: Dict[int, int] = {}

    if grid:
        _floor = math.floor
        _hav = haversine_m
        _grid_get = grid.get
        for idx, pt in enumerate(pts):
            lat, lon, ele = pt[0], pt[1], pt[2]
            cy = _floor(lat / cell_lat)
            cx = _floor(lon / cell_lon)
            for dy in (-1, 0, 1):
                ny = cy + dy
                for dx in (-1, 0, 1):
                    bucket = _grid_get((ny, cx + dx))
                    if not bucket:
                        continue
                    for hid, h in bucket:
                        d = _hav(lat, lon, h["lat"], h["lon"])
                        if d < best_d.get(hid, 1e9):
                            best_d[hid] = d
                            best_ele[hid] = ele
                            best_idx[hid] = idx
                        if (
                            hid not in first_hit_idx
                            and d <= HILL_MATCH_RADIUS_M
                            and (ele is None or abs(ele - h["metres"]) <= HILL_MATCH_ELEV_TOLERANCE_M)
                        ):
                            first_hit_idx[hid] = idx

    # Exact fallback for any manual front-matter extra_ids not encountered in the grid
    for hid in extra_set:
        if hid in best_d or hid not in hills:
            continue
        h = hills[hid]
        h_lat, h_lon, h_m = h["lat"], h["lon"], h["metres"]
        bd = 1e9
        be = None
        bi = 0
        fhi: Optional[int] = None
        for idx, pt in enumerate(pts):
            lat, lon, ele = pt[0], pt[1], pt[2]
            d = haversine_m(lat, lon, h_lat, h_lon)
            if d < bd:
                bd = d
                be = ele
                bi = idx
            if fhi is None and d <= HILL_MATCH_RADIUS_M and (ele is None or abs(ele - h_m) <= HILL_MATCH_ELEV_TOLERANCE_M):
                fhi = idx
        best_d[hid] = bd
        best_ele[hid] = be
        best_idx[hid] = bi
        if fhi is not None:
            first_hit_idx[hid] = fhi

    hits: List[Tuple[int, int]] = []
    near_misses: List[Dict] = []
    hill_order: Dict[str, int] = {}
    for hid in extra_set:
        if hid in best_idx:
            hill_order[str(hid)] = first_hit_idx.get(hid, best_idx[hid])

    for hid, d in best_d.items():
        if hid not in in_bbox_ids:
            continue
        h = hills[hid]
        ele = best_ele[hid]
        idx = best_idx[hid]
        if d <= HILL_MATCH_RADIUS_M:
            if ele is None or abs(ele - h["metres"]) <= HILL_MATCH_ELEV_TOLERANCE_M:
                order_idx = first_hit_idx.get(hid, idx)
                hits.append((order_idx, hid))
                hill_order[str(hid)] = order_idx
            else:
                hill_order[str(hid)] = idx
                near_misses.append(
                    {
                        "id": hid,
                        "name": h["name"],
                        "metres": h["metres"],
                        "classes": h.get("classes") or [],
                        "dist_m": round(d, 1),
                        "track_ele_m": round(ele, 1),
                        "reason": "elevation",
                    }
                )
        elif d <= HILL_NEAR_MISS_RADIUS_M:
            hill_order[str(hid)] = idx
            near_misses.append(
                {
                    "id": hid,
                    "name": h["name"],
                    "metres": h["metres"],
                    "classes": h.get("classes") or [],
                    "dist_m": round(d, 1),
                    "track_ele_m": round(ele, 1) if ele is not None else None,
                    "reason": "25-100m",
                }
            )
    hits.sort()
    return [hid for _, hid in hits], near_misses, hill_order


def extract_hill_dates(pts: List[Tuple], hill_order: Dict[str, int]) -> Dict[str, str]:
    """Return {str(hid): 'YYYY-MM-DD'} in UK local time for every hill whose matched trackpoint has a timestamp."""
    out: Dict[str, str] = {}
    if not pts or not hill_order:
        return out
    n = len(pts)
    for hid_str, idx in hill_order.items():
        if isinstance(idx, int) and 0 <= idx < n:
            pt = pts[idx]
            if len(pt) > 3 and pt[3]:
                d = iso_to_uk_date(pt[3])
                if d:
                    out[str(hid_str)] = d
    return out


def _merge_hills_in_order(
    fm_hills: List[int],
    matched_hills: List[int],
    hill_order: Dict[str, int],
) -> List[int]:
    """Deduplicate and order hills chronologically using track point indices where known,
    preserving front-matter order for hills without a track index."""
    combined: List[int] = []
    seen = set()
    for hid in list(matched_hills) + list(fm_hills):
        if hid not in seen:
            seen.add(hid)
            combined.append(hid)
    if not hill_order:
        return combined
    # Track-ordered hills first (by point index), then any remaining hills in their original order.
    fallback_pos = {hid: i for i, hid in enumerate(combined)}
    return sorted(
        combined,
        key=lambda hid: (0, hill_order[str(hid)], fallback_pos[hid])
        if str(hid) in hill_order
        else (1, 0, fallback_pos[hid]),
    )


def first_ascent_keys(
    extra_ascents: List[Tuple[int, str]],
    post_hills: List[Tuple],
) -> Dict[int, Tuple]:
    """Return a sortable chronological key for each hill's first ascent.

    extra_ascents is a list of (hill_id, date) in data-file order; post_hills is a list of
    (date, ordered hill ids) or (date, ordered hill ids, hill_dates_dict) per post in post order
    (hills already in in-walk order). Keys sort by date, then extra ascents before posts on the
    same day (matching the ascent ordering used elsewhere), then post order, then in-walk order.
    The key's second/third elements identify the source: (date, 0, extra_idx, 0) or
    (date, 1, post_idx, hill_idx)."""
    keys: Dict[int, Tuple] = {}

    def consider(hid: int, key: Tuple) -> None:
        if hid not in keys or key < keys[hid]:
            keys[hid] = key

    for ei, (hid, d) in enumerate(extra_ascents):
        consider(int(hid), (d or "9999-99-99", 0, ei, 0))
    for pi, item in enumerate(post_hills):
        d = item[0]
        hids = item[1]
        hdates = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
        for hi, hid in enumerate(hids):
            hd = hdates.get(str(hid)) or d or "9999-99-99"
            consider(int(hid), (hd, 1, pi, hi))
    return keys


def compute_bag_numbers(
    first_keys: Dict[int, Tuple],
    class_members: Dict[str, List[int]],
) -> Dict[str, Dict[int, int]]:
    """For each class code, number its bagged members 1..N in order of first ascent
    (ties broken by hill id). Returns {code: {hill_id: bag_number}}."""
    out: Dict[str, Dict[int, int]] = {}
    for code, members in class_members.items():
        bagged = [hid for hid in set(members) if hid in first_keys]
        bagged.sort(key=lambda hid: (first_keys[hid], hid))
        out[code] = {hid: i + 1 for i, hid in enumerate(bagged)}
    return out


def compress_number_ranges(nums: List[int]) -> str:
    """Format bag numbers compactly: [12, 14, 15, 16] -> '#12, #14–16'."""
    vals = sorted(set(int(n) for n in nums))
    parts: List[str] = []
    i = 0
    while i < len(vals):
        j = i
        while j + 1 < len(vals) and vals[j + 1] == vals[j] + 1:
            j += 1
        parts.append(f"#{vals[i]}" if i == j else f"#{vals[i]}\u2013{vals[j]}")
        i = j + 1
    return ", ".join(parts)


def hill_list_singular(lcfg: Dict) -> str:
    """Singular display name for a hill list (e.g. 'Munros' -> 'Munro'); override with `singular:`."""
    if lcfg.get("singular"):
        return str(lcfg["singular"])
    name = str(lcfg.get("name") or lcfg.get("code") or "")
    return name[:-1] if name.endswith("s") and not name.endswith("ss") else name



def _post_hill_date(p: Dict, hid: int) -> str:
    hdates = p.get("hill_dates") or {}
    return str(hdates.get(str(hid)) or p["date_ymd"])


def build_hills_data(
    posts: List[Dict],
    dobih_hills: Dict[int, Dict],
    dobih_by_class: Dict[str, List[int]],
    hill_lists_cfg: Dict,
    extra_ascents_cfg: Dict,
    root: Path,
    exports_dir: Optional[Path],
) -> Tuple[Dict[int, List[Dict]], Dict[str, List[Dict]], Dict[str, List[Dict]], List[Dict], Dict[str, Dict]]:
    """Aggregate DoBIH ascents, chronological bag numbers, list totals, and hill-bagging CSV."""
    # 4. DoBIH hill-bagging summaries & export CSV
    all_post_hill_dates = {(hid, _post_hill_date(p, hid)) for p in posts for hid in p["hills"]}
    pub_post_hill_dates = {(hid, _post_hill_date(p, hid)) for p in posts if not p["draft"] for hid in p["hills"]}

    extra_ascents_raw = list(extra_ascents_cfg.get("ascents") or [])
    kept_extra_on_disk = []
    removed_extra = 0
    ascents_by_hill: Dict[int, List[Dict]] = collections.defaultdict(list)
    counted_extra_ascents: List[Tuple[int, str]] = []
    for ex in extra_ascents_raw:
        if "dobih" not in ex:
            kept_extra_on_disk.append(ex)
            continue
        key = (int(ex["dobih"]), str(ex.get("date") or "")[:10])
        if key in pub_post_hill_dates:
            removed_extra += 1
            continue
        kept_extra_on_disk.append(ex)
        if key in all_post_hill_dates:
            # Covered by a draft post in staging — don't double-count in memory,
            # but keep in ascents_extra.yaml until the post is published.
            continue
        ascents_by_hill[key[0]].append(
            {"date": key[1], "url": None, "title": ex.get("note") or "Pre-blog ascent", "extra": True}
        )
        counted_extra_ascents.append(key)

    if removed_extra:
        extra_ascents_cfg["ascents"] = kept_extra_on_disk
        extra_path = root / "data" / "ascents_extra.yaml"
        extra_path.write_text(
            yaml.safe_dump({"ascents": kept_extra_on_disk}, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        print(f"Removed {removed_extra} ascent(s) from {extra_path.relative_to(root)} now covered by posts.")

    for p in posts:
        for hid in p["hills"]:
            ascents_by_hill[hid].append(
                {
                    "date": _post_hill_date(p, hid),
                    "url": None if p["unpublished"] else p["url"],
                    "title": p["title"],
                    "extra": False,
                }
            )
    for hid in ascents_by_hill:
        ascents_by_hill[hid].sort(key=lambda a: a["date"] or "9999-99-99")

    # Determine first ascents per post
    post_hills_out: Dict[str, List[Dict]] = {}
    for p in posts:
        if not p["hills"]:
            continue
        items = []
        for hid in p["hills"]:
            h = dobih_hills.get(hid, {"id": hid, "name": f"DoBIH #{hid}", "slug": f"hill-{hid}", "metres": 0, "feet": 0, "classes": []})
            hdate = _post_hill_date(p, hid)
            first = ascents_by_hill[hid][0]
            is_first = (first["url"] == p["url"]) and (first["date"] == hdate)
            entry = {
                "id": hid,
                "name": h["name"],
                "slug": h["slug"],
                "metres": h["metres"],
                "feet": h["feet"],
                "classes": h["classes"],
                "first_ascent": is_first,
            }
            if hdate != p["date_ymd"]:
                entry["date"] = hdate
            items.append(entry)
        post_hills_out[p["url"]] = items

    # Chronological bag numbers per tracked hill list (issue #133): each list's bagged hills
    # are numbered 1..N in order of first ascent (date, then in-walk order). Only first
    # ascents get numbers; totals are the list's DoBIH membership size.
    fa_keys = first_ascent_keys(
        counted_extra_ascents,
        [(p["date_ymd"], p["hills"], p.get("hill_dates") or {}) for p in posts],
    )
    tracked_lists = [l for l in (hill_lists_cfg.get("lists") or []) if l.get("code")]
    bag_numbers = compute_bag_numbers(fa_keys, {str(l["code"]): dobih_by_class.get(l["code"], []) for l in tracked_lists})
    post_counts_out: Dict[str, List[Dict]] = {}
    hill_bag_numbers: Dict[int, List[Dict]] = collections.defaultdict(list)
    for lcfg in tracked_lists:
        code = str(lcfg["code"])
        total = len(set(dobih_by_class.get(lcfg["code"], [])))
        nums_by_post: Dict[int, List[int]] = collections.defaultdict(list)
        for hid, n in bag_numbers.get(code, {}).items():
            hill_bag_numbers[hid].append(
                {"code": code, "name": hill_list_singular(lcfg), "slug": lcfg.get("slug", ""), "number": n, "total": total}
            )
            k = fa_keys[hid]
            if k[1] == 1:
                nums_by_post[k[2]].append(n)
        for pi, nums in nums_by_post.items():
            nums.sort()
            post_counts_out.setdefault(posts[pi]["url"], []).append(
                {
                    "code": code,
                    "name": lcfg.get("name", code),
                    "slug": lcfg.get("slug", ""),
                    "numbers": nums,
                    "total": total,
                    "label": compress_number_ranges(nums),
                }
            )

    lists_out = []
    for lcfg in hill_lists_cfg.get("lists") or []:
        code = lcfg["code"]
        member_ids = dobih_by_class.get(code, [])
        rows = []
        bagged_count = 0
        for hid in member_ids:
            h = dobih_hills[hid]
            ascs = ascents_by_hill.get(hid, [])
            bagged = bool(ascs)
            if bagged:
                bagged_count += 1
            rows.append(
                {
                    "id": hid,
                    "name": h["name"],
                    "slug": h["slug"],
                    "metres": h["metres"],
                    "feet": h["feet"],
                    "section": h["section"],
                    "lat": h["lat"],
                    "lon": h["lon"],
                    "bagged": bagged,
                    "first_date": ascs[0]["date"] if bagged else "",
                    "ascent_count": len(ascs),
                    "first_url": ascs[0]["url"] if bagged else None,
                    "ascents": [{"date": a["date"], "url": a["url"]} for a in ascs],
                }
            )
        rows.sort(key=lambda r: (-r["metres"], r["name"]))
        total = len(rows)
        pct = round((bagged_count / total) * 100.0, 1) if total else 0.0
        lists_out.append(
            {
                "slug": lcfg["slug"],
                "name": lcfg["name"],
                "code": code,
                "description": lcfg.get("description", ""),
                "bagged": bagged_count,
                "total": total,
                "percent": pct,
                "hills": rows,
            }
        )

    bagged_hills_detail = {}
    for hid, ascs in ascents_by_hill.items():
        h = dobih_hills.get(hid, {"id": hid, "name": f"DoBIH #{hid}", "slug": f"hill-{hid}", "metres": 0, "feet": 0, "classes": [], "lat": None, "lon": None, "grid_ref": "", "area": ""})
        bagged_hills_detail[h["slug"]] = {**h, "ascents": ascs, "bag_numbers": hill_bag_numbers.get(hid, [])}

    # Write hill-bagging.co.uk import CSV (staging-only)
    if exports_dir is not None:
        exports_dir.mkdir(parents=True, exist_ok=True)
        with (exports_dir / "hill-bagging.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            for hid, ascs in sorted(ascents_by_hill.items()):
                for a in ascs:
                    w.writerow([hid, a["date"], a["title"]])

    return ascents_by_hill, post_hills_out, post_counts_out, lists_out, bagged_hills_detail
