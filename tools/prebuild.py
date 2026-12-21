#!/usr/bin/env python3
"""
Pre-build pipeline for the Hugo walking blog.

Runs before `hugo` (locally and in GitHub Actions) to generate:
  - data/generated/walks.json        (stage chaining, prev/next nav, walk totals)
  - data/generated/stats.json        (totals by walk, category, tag, year, overall)
  - data/generated/places.json       (gazetteer places + posts visiting each place)
  - data/generated/hills.json        (DoBIH hill lists, bagged hills, per-post badges)
  - static/generated/routes/*.json   (simplified GeoJSON + elevation + photo EXIF per post)
  - static/generated/walks/*.geojson (combined GeoJSON per walk)
  - static/generated/all_routes.geojson
  - static/exports/hill-bagging.csv  (hill-bagging.co.uk import CSV)
"""

import argparse
import calendar
import collections
import csv
from datetime import date as dt_date, datetime, timezone
import hashlib
import json
import math
import os
import re
import time
import tomllib
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from exif_gps import extract_image_gps

# ---------------------------------------------------------------------------
# Constants & configurable thresholds
# ---------------------------------------------------------------------------

# Units & Earth geometry
KM_PER_MILE = 1.609344
EARTH_R_M = 6371000.0

# Track cache schema version (bump whenever cached route/hill results change)
ROUTE_CACHE_VERSION = 7

# Track simplification, segmentation & elevation profiles
SIMPLIFY_DP_EPS_DEG = 0.00015                  # Douglas-Peucker tolerance in degrees (~15 m)
ELEVATION_DEADBAND_M = 2.0                     # Ignore GPS elevation jitter below 2 m when summing ascent/descent
ELEVATION_PROFILE_MAX_POINTS = 160             # Target sample count for single-segment elevation profiles
ELEVATION_PROFILE_MIN_POINTS = 20              # Minimum divisor floor for profile downsampling
ELEVATION_PROFILE_MULTI_SEG_TOTAL_POINTS = 180 # Total sample budget split across multi-segment profiles
ELEVATION_PROFILE_MULTI_SEG_MIN_POINTS = 40    # Minimum samples per segment in multi-segment profiles
TRACK_JOIN_THRESHOLD_M = 250.0                 # Max gap between consecutive files/segments to merge into one track
INTRA_SEG_JUMP_M = 500.0                       # Unconditional split threshold for straight-line GPS jumps
INTRA_SEG_TIMED_JUMP_M = 300.0                 # Distance threshold paired with INTRA_SEG_TIMED_GAP_S for paused splits
INTRA_SEG_TIMED_GAP_S = 300.0                  # Time gap threshold (5 min) for paused-recording splits
STUB_MIN_POINTS = 5                            # Minimum trackpoints before a stray segment is discarded as a stub
STUB_MIN_DIST_M = 20.0                         # Minimum length (m) before a stray segment is discarded as a stub
GAP_WINDING_FACTOR = 1.2                       # Multiplier estimating trail length from straight-line gap distance
GAP_FM_DIST_TRUST_RATIO = 0.8                  # Use front-matter distance for single gap if > recorded + 80% of gap
TRACK_MOVING_MIN_SPEED_MPS = 0.35              # Min speed (m/s, ~0.8 mph) to count an interval as moving time
TRACK_MOVING_MAX_DT_S = 120.0                  # Max inter-point gap (s) counted as moving time (longer = pause)

# DoBIH hill summit matching & near misses
HILL_MATCH_RADIUS_M = 25.0                     # Max horizontal distance (m) from summit for automatic bag
HILL_MATCH_ELEV_TOLERANCE_M = 30.0             # Max vertical difference (m) from DoBIH height for automatic bag
HILL_NEAR_MISS_RADIUS_M = 100.0                # Outer horizontal radius (m) for reporting DoBIH near misses
HILL_BBOX_PAD_LAT_DEG = 0.002                  # Latitude bounding-box pre-filter pad (~220 m)
HILL_BBOX_PAD_LON_DEG = 0.003                  # Longitude bounding-box pre-filter pad (~180 m at UK latitudes)

# Nearby walks & place matching
NEARBY_RADIUS_KM = 5.0                         # Closest-approach radius (km) for Nearby Walks
NEARBY_MAX_ITEMS = 6                           # Maximum Nearby Walks listed per post
NEARBY_SAMPLE_STEP_M = 500.0                   # Track sampling interval (m) for Nearby Walks
NEARBY_EARLY_EXIT_M = 50.0                     # Early-exit distance (m) when two tracks effectively touch
CIRCULAR_WALK_SAME_POINT_M = 50.0              # Start/end proximity (m) to treat a walk as circular in place index

# Privacy exclusion zone defaults (overridable in data/location_exclusions.yaml)
DEFAULT_EXCLUSION_STRIP_RADIUS_M = 250.0
DEFAULT_EXCLUSION_WARN_RADIUS_M = 1000.0

# Maintenance & Site Lint thresholds
DISTANCE_DISCREPANCY_MIN_MI = 0.5              # Min absolute front-matter vs track distance difference (mi)
DISTANCE_DISCREPANCY_MIN_RATIO = 0.2           # Min relative distance difference (20%)
ASCENT_DISCREPANCY_MIN_M = 150                 # Min absolute front-matter vs track ascent difference (m)
ASCENT_DISCREPANCY_MIN_RATIO = 0.5             # Min relative ascent difference (50%)
DURATION_DISCREPANCY_MIN_MIN = 20              # Min absolute front-matter vs track duration difference (min)
DURATION_DISCREPANCY_MIN_RATIO = 0.25          # Min relative duration difference (25%)
IMPLAUSIBLE_PACE_MIN_DIST_MI = 0.5             # Min walk distance (mi) before checking implied pace
IMPLAUSIBLE_PACE_MIN_DURATION_MIN = 15         # Min walk duration (min) before checking implied pace
IMPLAUSIBLE_PACE_MIN_MPH = 0.5                 # Lower bound for plausible walking pace (mph)
IMPLAUSIBLE_PACE_MAX_MPH = 6.5                 # Upper bound for plausible walking pace (mph)
DEFAULT_MAX_IMAGE_MB = 4.0                     # Default oversized-image threshold (MB)
LINT_EXCERPT_MAX_LEN = 140                     # Max line width in Site Lint source excerpts
LINT_TOOLTIP_MAX_ITEMS = 8                     # Max diagnostic lines shown in staging post corner-triangle tooltip

# Visual defaults
DEFAULT_TRACK_COLOR = "#7c3aed"

_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)")
_IMG_EXTS = (".jpg", ".jpeg", ".png")


def extract_md_image_captions(body: str) -> Dict[str, str]:
    """Map lowercased image filenames to their Markdown alt text in a post body."""
    captions: Dict[str, str] = {}
    for alt, target in _MD_IMG_RE.findall(body or ""):
        fname = Path(target.strip("<>")).name.lower()
        alt_clean = alt.strip()
        if fname and alt_clean and fname not in captions:
            captions[fname] = alt_clean
    return captions


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower().strip()
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "item"


def norm_place(name: str) -> str:
    s = (name or "").lower().strip()
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\bst\.", "st", s)
    s = re.sub(r"['’.,()\"-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def duration_to_minutes(dur: Optional[str]) -> int:
    if not dur:
        return 0
    m = re.fullmatch(r"(\d+):(\d\d)", str(dur).strip())
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def minutes_to_duration(total_minutes: int) -> str:
    if total_minutes <= 0:
        return ""
    hours, mins = divmod(int(total_minutes), 60)
    return f"{hours}:{mins:02d}"


def format_duration_human(total_minutes: int) -> str:
    if total_minutes <= 0:
        return "0 minutes"
    days, rem = divmod(total_minutes, 60 * 24)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} day" + ("" if days == 1 else "s"))
    if hours:
        parts.append(f"{hours} hour" + ("" if hours == 1 else "s"))
    if mins:
        parts.append(f"{mins} minute" + ("" if mins == 1 else "s"))
    return " ".join(parts)


MAINTENANCE_IGNORE_ALIASES = {
    "distance-discrepancy": {"distance-discrepancy", "distance-discrepancies", "distance"},
    "near-misses": {"near-misses", "near-miss", "dobih-near-misses", "hills"},
    "missing-subtitle": {"missing-subtitle", "missing-subtitles", "subtitle", "subtitles"},
    "missing-track": {"missing-track", "missing-tracks", "no-track", "no-tracks"},
    "missing-walk-data": {"missing-walk-data", "walk-data", "missing-data"},
    "uncategorised": {"uncategorised", "uncategorized"},
    "unknown-category": {"unknown-category", "unknown-categories"},
    "location-warning": {"location-warning", "location-warnings"},
    "broken-links": {"broken-links", "broken-link", "dead-links", "dead-link"},
    "unknown-frontmatter-key": {"unknown-frontmatter-key", "unknown-frontmatter-keys", "unknown-key", "unknown-keys"},
    "invalid-frontmatter-type": {"invalid-frontmatter-type", "frontmatter-type", "invalid-type"},
    "invalid-maintenance-ignore": {"invalid-maintenance-ignore", "unknown-ignore"},
    "implausible-walk-stats": {"implausible-walk-stats", "walk-stats", "pace", "duration-mismatch"},
    "ascent-discrepancy": {"ascent-discrepancy", "ascent-discrepancies", "ascent"},
    "duration-discrepancy": {"duration-discrepancy", "duration-discrepancies"},
    "invalid-ferry-spec": {"invalid-ferry-spec", "ferry-spec", "ferries"},
    "duplicate-permalink": {"duplicate-permalink", "duplicate-slug", "duplicate-url"},
    "duplicate-tags": {"duplicate-tags", "duplicate-tag", "dup-tags"},
    "unused-bundle-file": {"unused-bundle-file", "unused-bundle-files", "unused-image", "unused-images"},
    "missing-image-alt": {"missing-image-alt", "missing-alt", "image-alt", "alt"},
    "oversized-image": {"oversized-image", "oversized-images", "large-image"},
    "legacy-self-links": {"legacy-self-links", "legacy-self-link", "legacy-links"},
}


def should_ignore_maintenance(fm: Dict, check: str) -> bool:
    """Return True if post front matter suppresses a given advisory maintenance check.

    Supports:
      maintenance_ignore: true
      maintenance_ignore: all
      maintenance_ignore: distance-discrepancy
      maintenance_ignore: [distance-discrepancy, near-misses]
    Also honours legacy `hills_reviewed: true` for `near-misses`.
    """
    if check == "near-misses" and fm.get("hills_reviewed"):
        return True
    raw = fm.get("maintenance_ignore")
    if not raw:
        return False
    if raw is True:
        return True
    if isinstance(raw, str):
        tokens = {raw.strip().lower().replace("_", "-")}
    elif isinstance(raw, (list, tuple, set)):
        tokens = {str(x).strip().lower().replace("_", "-") for x in raw if x is not None}
    else:
        return False
    if "all" in tokens or "*" in tokens:
        return True
    accepted = MAINTENANCE_IGNORE_ALIASES.get(check, {check})
    return bool(tokens & accepted)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_M * math.asin(min(1.0, math.sqrt(a)))


def sample_track_points(
    coord_segments: Optional[List[List[List[float]]]],
    step_m: float = NEARBY_SAMPLE_STEP_M,
) -> List[Tuple[float, float]]:
    """Sample (lat, lon) points along GeoJSON [lon, lat] track segments every ~step_m,
    always preserving each segment's start and end points."""
    out: List[Tuple[float, float]] = []
    for seg in coord_segments or []:
        if not seg:
            continue
        prev = (float(seg[0][1]), float(seg[0][0]))
        out.append(prev)
        acc = 0.0
        for c in seg[1:]:
            cur = (float(c[1]), float(c[0]))
            acc += haversine_m(prev[0], prev[1], cur[0], cur[1])
            if acc >= step_m:
                out.append(cur)
                acc = 0.0
            prev = cur
        if len(seg) > 1 and out[-1] != prev:
            out.append(prev)
    return out


def min_points_distance_km(
    pts_a: List[Tuple[float, float]],
    bbox_a: Tuple[float, float, float, float],
    pts_b: List[Tuple[float, float]],
    bbox_b: Tuple[float, float, float, float],
    max_km: float,
) -> Optional[float]:
    """Return the minimum haversine distance (km) between any point in pts_a and any
    point in pts_b if <= max_km, else None. Uses an expanded bounding-box prefilter."""
    if not pts_a or not pts_b:
        return None
    min_la, max_la, min_lo, max_lo = bbox_a
    min_lb, max_lb, min_lob, max_lob = bbox_b
    lat_pad = max_km / 111.0 + 0.01
    if max_la + lat_pad < min_lb or max_lb + lat_pad < min_la:
        return None
    mid_lat = 0.5 * (max(min_la, min_lb) + min(max_la, max_lb))
    lon_pad = max_km / (111.0 * max(0.2, math.cos(math.radians(mid_lat)))) + 0.01
    if max_lo + lon_pad < min_lob or max_lob + lon_pad < min_lo:
        return None

    max_m = max_km * 1000.0
    best_m = max_m + 1.0
    for la, loa in pts_a:
        if la < min_lb - lat_pad or la > max_lb + lat_pad:
            continue
        if loa < min_lob - lon_pad or loa > max_lob + lon_pad:
            continue
        for lb, lob in pts_b:
            d = haversine_m(la, loa, lb, lob)
            if d < best_m:
                best_m = d
                if best_m <= NEARBY_EARLY_EXIT_M:
                    return best_m / 1000.0
    return (best_m / 1000.0) if best_m <= max_m else None


def simplify_dp(pts: List[Tuple[float, float]], eps: float = SIMPLIFY_DP_EPS_DEG) -> List[Tuple[float, float]]:
    """Douglas-Peucker simplification on (lon, lat) pairs."""
    if len(pts) <= 2:
        return pts
    (x1, y1), (x2, y2) = pts[0], pts[-1]
    dx, dy = x2 - x1, y2 - y1
    denom = math.hypot(dx, dy)
    max_d, idx = 0.0, 0
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / denom if denom else math.hypot(px - x1, py - y1)
        if d > max_d:
            max_d, idx = d, i
    if max_d > eps:
        left = simplify_dp(pts[: idx + 1], eps)
        right = simplify_dp(pts[idx:], eps)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def _summarize_track_points(
    pts: List[Tuple],
    dist_offset_m: float = 0.0,
    max_profile_pts: int = ELEVATION_PROFILE_MAX_POINTS,
) -> Dict:
    if not pts:
        return {
            "points": [],
            "coords": [],
            "distance_km": 0.0,
            "ascent_m": 0,
            "descent_m": 0,
            "elevation": [],
            "moving_min": 0,
            "elapsed_min": 0,
            "moving_s": 0.0,
            "first_ts_s": None,
            "last_ts_s": None,
        }

    dist_m = 0.0
    ascent = 0.0
    descent = 0.0
    profile = []
    step = max(1, len(pts) // max(ELEVATION_PROFILE_MIN_POINTS, max_profile_pts))
    last_ele = pts[0][2]
    first_ts_s: Optional[float] = None
    last_ts_s: Optional[float] = None
    prev_ts_s: Optional[float] = None
    moving_s = 0.0
    for i, pt in enumerate(pts):
        lat, lon, ele, _ts = pt[0], pt[1], pt[2], pt[3]
        temp_c = pt[4] if len(pt) > 4 else None
        step_dist_m = 0.0
        if i > 0:
            step_dist_m = haversine_m(pts[i - 1][0], pts[i - 1][1], lat, lon)
            dist_m += step_dist_m
            if ele is not None and last_ele is not None:
                diff = ele - last_ele
                if abs(diff) >= ELEVATION_DEADBAND_M:
                    if diff > 0:
                        ascent += diff
                    else:
                        descent += -diff
                    last_ele = ele
            elif ele is not None:
                last_ele = ele
        ts_s: Optional[float] = None
        if _ts:
            try:
                ts_s = datetime.fromisoformat(str(_ts).replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts_s = None
        if ts_s is not None:
            if first_ts_s is None:
                first_ts_s = ts_s
            last_ts_s = ts_s
            if prev_ts_s is not None:
                dt = ts_s - prev_ts_s
                if 0 < dt <= TRACK_MOVING_MAX_DT_S and (step_dist_m / dt) >= TRACK_MOVING_MIN_SPEED_MPS:
                    moving_s += dt
            prev_ts_s = ts_s
        if i % step == 0 or i == len(pts) - 1:
            if ele is not None:
                entry = [round((dist_offset_m + dist_m) / 1000.0, 2), round(ele, 1), round(lat, 5), round(lon, 5)]
                epoch_s = int(ts_s) if ts_s is not None else None
                if temp_c is not None:
                    entry.append(epoch_s)
                    entry.append(round(float(temp_c), 1))
                elif epoch_s is not None:
                    entry.append(epoch_s)
                profile.append(entry)

    elapsed_s = max(0.0, last_ts_s - first_ts_s) if (first_ts_s is not None and last_ts_s is not None) else 0.0
    moving_s = min(moving_s, elapsed_s)
    elapsed_min = max(1, int(round(elapsed_s / 60.0))) if elapsed_s > 0 else 0
    moving_min = min(elapsed_min, max(1, int(round(moving_s / 60.0)))) if moving_s > 0 else 0

    coords = simplify_dp([(pt[1], pt[0]) for pt in pts])
    return {
        "points": pts,
        "coords": [[round(x, 5), round(y, 5)] for x, y in coords],
        "distance_km": round(dist_m / 1000.0, 2),
        "ascent_m": int(round(ascent)),
        "descent_m": int(round(descent)),
        "elevation": profile,
        "moving_min": moving_min,
        "elapsed_min": elapsed_min,
        "moving_s": moving_s,
        "first_ts_s": first_ts_s,
        "last_ts_s": last_ts_s,
    }


def _norm_track_time(val) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        dt = val.astimezone(timezone.utc) if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return s


def _pt_time_s(pt: Tuple) -> Optional[float]:
    if len(pt) > 3 and pt[3]:
        try:
            return datetime.fromisoformat(str(pt[3]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _seg_length_m(pts: List[Tuple]) -> float:
    total = 0.0
    for i in range(1, len(pts)):
        total += haversine_m(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
    return total


def _is_stub_segment(pts: List[Tuple]) -> bool:
    return len(pts) < STUB_MIN_POINTS or _seg_length_m(pts) < STUB_MIN_DIST_M


def _split_segment_on_jumps(pts: List[Tuple]) -> List[List[Tuple]]:
    """Split a single raw segment whenever consecutive points jump an implausible distance."""
    if len(pts) < 2:
        return [pts] if pts else []
    out: List[List[Tuple]] = [[pts[0]]]
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        d = haversine_m(a[0], a[1], b[0], b[1])
        ta, tb = _pt_time_s(a), _pt_time_s(b)
        dt = (tb - ta) if (ta is not None and tb is not None and tb >= ta) else None
        if d > INTRA_SEG_JUMP_M or (d > INTRA_SEG_TIMED_JUMP_M and dt is not None and dt > INTRA_SEG_TIMED_GAP_S):
            out.append([b])
        else:
            out[-1].append(b)
    return out


def _parse_gpx_trkpt(el) -> Tuple:
    lat = float(el.attrib["lat"])
    lon = float(el.attrib["lon"])
    ele = None
    ts = None
    temp_c = None
    for child in el:
        if child.tag.endswith("ele") and child.text:
            try:
                ele = float(child.text.strip())
            except ValueError:
                pass
        elif child.tag.endswith("time") and child.text:
            ts = _norm_track_time(child.text)
        elif child.tag.endswith("extensions"):
            for ext in child.iter():
                tag_l = ext.tag.lower()
                if (tag_l.endswith("}atemp") or tag_l == "atemp" or tag_l.endswith("}temp") or tag_l == "temp") and ext.text:
                    try:
                        temp_c = float(ext.text.strip())
                        break
                    except ValueError:
                        pass
    return (lat, lon, ele, ts, temp_c)


def parse_gpx(path: Path) -> Dict:
    tree = ET.parse(path)
    root = tree.getroot()
    raw_segments: List[List[Tuple]] = []
    trksegs = [el for el in root.iter() if el.tag.endswith("trkseg")]
    if trksegs:
        for seg_el in trksegs:
            seg_pts = [_parse_gpx_trkpt(ch) for ch in seg_el if ch.tag.endswith("trkpt")]
            if seg_pts:
                raw_segments.extend(_split_segment_on_jumps(seg_pts))
    else:
        pts = [_parse_gpx_trkpt(el) for el in root.iter() if el.tag.endswith("trkpt")]
        if pts:
            raw_segments.extend(_split_segment_on_jumps(pts))
    flat_pts = [pt for seg in raw_segments for pt in seg]
    summary = _summarize_track_points(flat_pts)
    summary["raw_segments"] = raw_segments
    return summary


def parse_fit(path: Path) -> Dict:
    try:
        import fitdecode
    except ImportError:
        print(f"Warning: fitdecode not installed; skipping FIT track {path} (install with: pip install fitdecode)")
        summary = _summarize_track_points([])
        summary["raw_segments"] = []
        return summary

    semicircle_to_deg = 180.0 / (2 ** 31)
    seg_groups: List[List[Tuple]] = []
    cur: List[Tuple] = []
    with fitdecode.FitReader(str(path)) as fit:
        for frame in fit:
            if not isinstance(frame, fitdecode.FitDataMessage):
                continue
            if frame.name == "event":
                ev = str(frame.get_value("event", fallback="") or "").lower()
                ev_type = str(frame.get_value("event_type", fallback="") or "").lower()
                if ev == "timer" and ev_type in ("stop", "stop_all", "stop_disable", "stop_disable_all") and cur:
                    seg_groups.append(cur)
                    cur = []
                continue
            if frame.name != "record":
                continue
            lat_raw = frame.get_value("position_lat", fallback=None)
            lon_raw = frame.get_value("position_long", fallback=None)
            if lat_raw is None or lon_raw is None:
                continue
            lat = float(lat_raw) * semicircle_to_deg
            lon = float(lon_raw) * semicircle_to_deg
            ele = frame.get_value("enhanced_altitude", fallback=None)
            if ele is None:
                ele = frame.get_value("altitude", fallback=None)
            ele = float(ele) if ele is not None else None
            ts = _norm_track_time(frame.get_value("timestamp", fallback=None))
            temp_raw = frame.get_value("temperature", fallback=None)
            temp_c = float(temp_raw) if temp_raw is not None else None
            cur.append((lat, lon, ele, ts, temp_c))
    if cur:
        seg_groups.append(cur)
    raw_segments: List[List[Tuple]] = []
    for grp in seg_groups:
        raw_segments.extend(_split_segment_on_jumps(grp))
    flat_pts = [pt for seg in raw_segments for pt in seg]
    summary = _summarize_track_points(flat_pts)
    summary["raw_segments"] = raw_segments
    return summary


def _first_track_time(pts: List[Tuple]) -> str:
    for pt in pts:
        if len(pt) > 3 and pt[3]:
            return str(pt[3])
    return ""




def _gap_record(prev_pt: Tuple, next_pt: Tuple) -> Dict:
    straight_km = haversine_m(prev_pt[0], prev_pt[1], next_pt[0], next_pt[1]) / 1000.0
    t1, t2 = _pt_time_s(prev_pt), _pt_time_s(next_pt)
    gap_min = int(round((t2 - t1) / 60.0)) if (t1 is not None and t2 is not None and t2 > t1) else None
    return {
        "straight_km": round(straight_km, 2),
        "gap_km": round(straight_km * GAP_WINDING_FACTOR, 2),
        "gap_min": gap_min,
    }


def format_track_gap_note(track_gaps: List[Dict]) -> Optional[str]:
    """Return a concise reader-facing note when one or more non-ferry intra-file GPS gaps were detected."""
    gps_gaps = [g for g in (track_gaps or []) if not g.get("is_ferry")]
    if not gps_gaps:
        return None
    if len(gps_gaps) == 1:
        g = gps_gaps[0]
        parts = [f"~{float(g['gap_km']):.1f} km est."]
        if g.get("gap_min") and g["gap_min"] >= 1:
            mins = int(g["gap_min"])
            parts.append(f"{mins // 60}h {mins % 60:02d}m" if mins >= 60 else f"{mins}m")
        return f"Note: An unrecorded GPS gap ({', '.join(parts)}) is shown as a dotted line on the elevation chart."
    total_km = sum(float(g.get("gap_km") or 0.0) for g in gps_gaps)
    return f"Note: {len(gps_gaps)} unrecorded GPS gaps (totalling ~{total_km:.1f} km est.) are shown as dotted lines on the elevation chart."


def _normalize_ferry_coords(raw_coords) -> List[List[float]]:
    """Convert YAML [[lat, lon], ...] coordinates to GeoJSON [[lon, lat], ...]."""
    out: List[List[float]] = []
    if not isinstance(raw_coords, list):
        return out
    for item in raw_coords:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                lat, lon = float(item[0]), float(item[1])
                out.append([round(lon, 5), round(lat, 5)])
            except (TypeError, ValueError):
                continue
    return out


def _ferry_coords_distance_m(coords: List[List[float]]) -> float:
    total = 0.0
    for i in range(1, len(coords)):
        total += haversine_m(coords[i - 1][1], coords[i - 1][0], coords[i][1], coords[i][0])
    return total


def _ferry_name_from_spec(spec: Dict, fallback: str = "Ferry crossing") -> str:
    name = str(spec.get("name") or "").strip()
    if name:
        return name
    fr = str(spec.get("from") or "").strip()
    to = str(spec.get("to") or "").strip()
    if fr and to:
        return f"{fr} → {to} ferry"
    return fallback


def _extract_ferries_from_segments(
    segments: List[List[Tuple]],
    ferry_specs: List,
    ferry_files: List[Path],
    track_gaps: List[Dict],
) -> Tuple[List[List[Tuple]], List[Dict], List[Optional[str]], List[Dict]]:
    """Apply post-level ferry annotations (gap, segment, start_km/end_km, coords) and ferry-*.gpx/fit files.

    Returns (walk_segments, ferry_crossings, gap_ferry_labels, updated_track_gaps).
    """
    work_segs = [list(s) for s in segments if s]
    updated_gaps = [dict(g) for g in (track_gaps or [])]
    ferries_out: List[Dict] = []

    # Map gap index (0-based, between work_segs[i] and work_segs[i+1]) -> ferry name
    gap_label_map: Dict[int, str] = {}

    # 1. Process explicit ferry-*.gpx / ferry-*.fit files in bundle
    for ff in ferry_files:
        parsed = parse_track(ff).get("raw_segments") or []
        stem = re.sub(r"^ferry[-_ ]*", "", ff.stem, flags=re.IGNORECASE).replace("-", " ").replace("_", " ").strip()
        fname = stem.title() if stem else "Ferry crossing"
        for seg in parsed:
            if len(seg) >= 2:
                coords = [[round(pt[1], 5), round(pt[0], 5)] for pt in seg]
                ferries_out.append(
                    {
                        "name": fname,
                        "coords": coords,
                        "distance_m": round(_ferry_coords_distance_m(coords)),
                    }
                )

    specs = [s for s in (ferry_specs or []) if isinstance(s, dict)]

    # 2. Process `gap: N` (1-based inter-segment gap index) before mutating segments
    for spec in specs:
        if spec.get("gap") is not None:
            try:
                gidx = int(spec["gap"]) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= gidx < len(work_segs) - 1:
                p1 = work_segs[gidx][-1]
                p2 = work_segs[gidx + 1][0]
                fname = _ferry_name_from_spec(spec)
                coords = _normalize_ferry_coords(spec.get("coords")) or [
                    [round(p1[1], 5), round(p1[0], 5)],
                    [round(p2[1], 5), round(p2[0], 5)],
                ]
                entry: Dict = {
                    "name": fname,
                    "coords": coords,
                    "distance_m": round(_ferry_coords_distance_m(coords)),
                }
                if spec.get("from"):
                    entry["from"] = str(spec["from"]).strip()
                if spec.get("to"):
                    entry["to"] = str(spec["to"]).strip()
                ferries_out.append(entry)
                gap_label_map[gidx] = fname
                if gidx < len(updated_gaps):
                    updated_gaps[gidx]["is_ferry"] = True
                    updated_gaps[gidx]["ferry_name"] = fname

    # 3. Process `segment: N` (1-based segment index) — remove whole segment from walking track
    removed_seg_indices: set = set()
    for spec in specs:
        if spec.get("segment") is not None:
            try:
                sidx = int(spec["segment"]) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= sidx < len(work_segs) and sidx not in removed_seg_indices:
                seg = work_segs[sidx]
                fname = _ferry_name_from_spec(spec)
                coords = _normalize_ferry_coords(spec.get("coords")) or [
                    [round(pt[1], 5), round(pt[0], 5)] for pt in seg
                ]
                entry = {
                    "name": fname,
                    "coords": coords,
                    "distance_m": round(_ferry_coords_distance_m(coords)),
                }
                if spec.get("from"):
                    entry["from"] = str(spec["from"]).strip()
                if spec.get("to"):
                    entry["to"] = str(spec["to"]).strip()
                ferries_out.append(entry)
                removed_seg_indices.add(sidx)
                # Mark adjacent gap label if this was an interior segment
                if 0 < sidx < len(work_segs) - 1:
                    gap_label_map[sidx - 1] = fname

    if removed_seg_indices:
        new_segs: List[List[Tuple]] = []
        new_gap_labels: Dict[int, str] = {}
        for i, seg in enumerate(work_segs):
            if i in removed_seg_indices:
                if new_segs:
                    new_gap_labels[len(new_segs) - 1] = gap_label_map.get(i - 1, "Ferry crossing")
                continue
            if i in gap_label_map and new_segs:
                new_gap_labels[len(new_segs) - 1] = gap_label_map[i]
            new_segs.append(seg)
        work_segs = new_segs
        gap_label_map = new_gap_labels

    # 4. Process `start_km` / `end_km` slices (recorded ferry inside a continuous walking track)
    km_slices = []
    for spec in specs:
        if spec.get("start_km") is not None and spec.get("end_km") is not None:
            try:
                s_km = float(spec["start_km"])
                e_km = float(spec["end_km"])
                if e_km > s_km >= 0:
                    km_slices.append((s_km, e_km, spec))
            except (TypeError, ValueError):
                continue
    if km_slices and work_segs:
        km_slices.sort(key=lambda x: x[0])
        # Compute cumulative km per point across work_segs
        cum_km = 0.0
        out_segs: List[List[Tuple]] = []
        out_gap_labels: Dict[int, str] = {}
        slice_pts: Dict[int, List[Tuple]] = {idx: [] for idx in range(len(km_slices))}

        for si, seg in enumerate(work_segs):
            if si > 0 and out_segs and (si - 1) in gap_label_map:
                out_gap_labels[len(out_segs) - 1] = gap_label_map[si - 1]
            cur_walk: List[Tuple] = []
            prev_in_slice: Optional[int] = None
            for pi, pt in enumerate(seg):
                if pi > 0:
                    cum_km += haversine_m(seg[pi - 1][0], seg[pi - 1][1], pt[0], pt[1]) / 1000.0
                in_slice: Optional[int] = None
                for idx, (s_km, e_km, _sp) in enumerate(km_slices):
                    if s_km <= cum_km <= e_km:
                        in_slice = idx
                        break
                if in_slice is not None:
                    if prev_in_slice is None and cur_walk:
                        # Include boundary point so ferry connects cleanly to walking track
                        slice_pts[in_slice].append(cur_walk[-1])
                        out_segs.append(cur_walk)
                        out_gap_labels[len(out_segs) - 1] = _ferry_name_from_spec(km_slices[in_slice][2])
                        cur_walk = []
                    slice_pts[in_slice].append(pt)
                else:
                    if prev_in_slice is not None:
                        slice_pts[prev_in_slice].append(pt)
                    cur_walk.append(pt)
                prev_in_slice = in_slice
            if cur_walk:
                out_segs.append(cur_walk)

        for idx, (_s_km, _e_km, spec) in enumerate(km_slices):
            pts = slice_pts[idx]
            if len(pts) >= 2:
                fname = _ferry_name_from_spec(spec)
                coords = _normalize_ferry_coords(spec.get("coords")) or [
                    [round(pt[1], 5), round(pt[0], 5)] for pt in pts
                ]
                entry = {
                    "name": fname,
                    "coords": coords,
                    "distance_m": round(_ferry_coords_distance_m(coords)),
                }
                if spec.get("from"):
                    entry["from"] = str(spec["from"]).strip()
                if spec.get("to"):
                    entry["to"] = str(spec["to"]).strip()
                ferries_out.append(entry)

        work_segs = out_segs
        gap_label_map = out_gap_labels

    # 5. Process standalone explicit `coords` entries (not already handled by gap/segment/km)
    for spec in specs:
        if (
            spec.get("coords")
            and spec.get("gap") is None
            and spec.get("segment") is None
            and spec.get("start_km") is None
        ):
            coords = _normalize_ferry_coords(spec.get("coords"))
            if len(coords) >= 2:
                entry = {
                    "name": _ferry_name_from_spec(spec),
                    "coords": coords,
                    "distance_m": round(_ferry_coords_distance_m(coords)),
                }
                if spec.get("from"):
                    entry["from"] = str(spec["from"]).strip()
                if spec.get("to"):
                    entry["to"] = str(spec["to"]).strip()
                ferries_out.append(entry)

    num_gaps = max(0, len(work_segs) - 1)
    gap_labels: List[Optional[str]] = [gap_label_map.get(i) for i in range(num_gaps)]
    return work_segs, ferries_out, gap_labels, updated_gaps


def load_trail_ferries(root: Path) -> List[Dict]:
    """Load trail-level ferry crossings from data/ferries.yaml and category _index.md frontmatter."""
    out: List[Dict] = []

    def _add_entry(item: Dict, default_trail: Optional[str] = None) -> None:
        if not isinstance(item, dict):
            return
        coords = _normalize_ferry_coords(item.get("coords"))
        if len(coords) < 2:
            return
        trails_raw = item.get("trails")
        if trails_raw is None and item.get("trail"):
            trails_raw = [item.get("trail")]
        if trails_raw is None and default_trail:
            trails_raw = [default_trail]
        trails = [slugify(str(t)) for t in (trails_raw or []) if str(t).strip()]
        out.append(
            {
                "name": _ferry_name_from_spec(item),
                "from": str(item.get("from") or "").strip(),
                "to": str(item.get("to") or "").strip(),
                "trails": trails,
                "after_stage": str(item.get("after_stage") or "").strip(),
                "coords": coords,
                "distance_m": round(_ferry_coords_distance_m(coords)),
            }
        )

    ferries_yaml = root / "data" / "ferries.yaml"
    if ferries_yaml.exists():
        try:
            raw = yaml.safe_load(ferries_yaml.read_text(encoding="utf-8"))
            items = raw.get("ferries", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            for it in items:
                _add_entry(it)
        except Exception as e:
            print(f"Warning: could not parse {ferries_yaml}: {e}")

    cat_dir = root / "content" / "categories"
    if cat_dir.exists():
        for idx_md in sorted(cat_dir.glob("*/_index.md")):
            try:
                fm, _ = read_front_matter(idx_md)
                cat_slug = slugify(str(fm.get("title") or idx_md.parent.name))
                for it in (fm.get("ferries") or []):
                    _add_entry(it, default_trail=cat_slug)
            except Exception:
                continue

    return out


def clean_and_group_tracks(
    parsed_files: List[Tuple[str, List[List[Tuple]]]]
) -> Tuple[List[List[Tuple]], List[Dict]]:
    """Preserve intra-file <trkseg> / jump splits (keeping even short segments) and group
    multi-file tracks chronologically, joining consecutive segments within TRACK_JOIN_THRESHOLD_M.
    Returns (final_segments, intra_file_gaps)."""
    cleaned_items: List[Tuple[str, List[Tuple]]] = []
    intra_file_gaps: List[Dict] = []

    for name, raw_segs in parsed_files:
        non_empty = [list(s) for s in raw_segs if s]
        if not non_empty:
            continue
        merged: List[List[Tuple]] = [non_empty[0]]
        for seg in non_empty[1:]:
            prev_end = merged[-1][-1]
            cur_start = seg[0]
            gap_m = haversine_m(prev_end[0], prev_end[1], cur_start[0], cur_start[1])
            if gap_m <= TRACK_JOIN_THRESHOLD_M:
                merged[-1].extend(seg)
            else:
                intra_file_gaps.append(_gap_record(prev_end, cur_start))
                merged.append(seg)

        for si, seg in enumerate(merged):
            cleaned_items.append((f"{name}#{si:03d}", seg))

    return combine_or_group_tracks(cleaned_items), intra_file_gaps


def combine_or_group_tracks(parsed_tracks: List[Tuple[str, List[Tuple]]]) -> List[List[Tuple]]:
    """Order multiple tracks chronologically (falling back to filename) and join consecutive tracks
    whose end and next start are within TRACK_JOIN_THRESHOLD_M; keep farther ones as separate segments."""
    non_empty = [(name, pts) for name, pts in parsed_tracks if pts]
    if not non_empty:
        return []
    non_empty.sort(key=lambda item: (_first_track_time(item[1]) == "", _first_track_time(item[1]), item[0].lower()))

    segments: List[List[Tuple]] = [list(non_empty[0][1])]
    for _name, pts in non_empty[1:]:
        prev_end = segments[-1][-1]
        cur_start = pts[0]
        gap_m = haversine_m(prev_end[0], prev_end[1], cur_start[0], cur_start[1])
        if gap_m <= TRACK_JOIN_THRESHOLD_M:
            segments[-1].extend(pts)
        else:
            segments.append(list(pts))
    return segments


def _summarize_track_segments(segments: List[List[Tuple]], fm_dist_km: float = 0.0) -> Dict:
    valid = [seg for seg in segments if seg]
    if not valid:
        return {
            "points": [],
            "segments": [],
            "coords": [],
            "coord_segments": [],
            "distance_km": 0.0,
            "ascent_m": 0,
            "descent_m": 0,
            "elevation": [],
            "elevation_segments": None,
            "elevation_gaps": [],
            "moving_min": 0,
            "elapsed_min": 0,
        }
    if len(valid) == 1:
        s = _summarize_track_points(valid[0])
        return {
            **s,
            "segments": [valid[0]],
            "coord_segments": [s["coords"]] if s["coords"] else [],
            "elevation_segments": None,
            "elevation_gaps": [],
        }

    all_pts: List[Tuple] = []
    coord_segments: List[List[List[float]]] = []
    elev_segments: List[List] = []
    flat_elev: List = []
    straight_gaps_km: List[float] = []
    total_dist_m = 0.0
    total_ascent = 0
    total_descent = 0
    total_moving_s = 0.0
    first_ts_s: Optional[float] = None
    last_ts_s: Optional[float] = None
    per_seg_pts = max(ELEVATION_PROFILE_MULTI_SEG_MIN_POINTS, ELEVATION_PROFILE_MULTI_SEG_TOTAL_POINTS // len(valid))

    for idx, seg in enumerate(valid):
        if idx > 0:
            prev_end = valid[idx - 1][-1]
            cur_start = seg[0]
            straight_gaps_km.append(haversine_m(prev_end[0], prev_end[1], cur_start[0], cur_start[1]) / 1000.0)
        s = _summarize_track_points(seg, dist_offset_m=total_dist_m, max_profile_pts=per_seg_pts)
        all_pts.extend(seg)
        if s["coords"]:
            coord_segments.append(s["coords"])
        total_dist_m += s["distance_km"] * 1000.0
        total_ascent += s["ascent_m"]
        total_descent += s["descent_m"]
        total_moving_s += float(s.get("moving_s") or 0.0)
        if s.get("first_ts_s") is not None:
            first_ts_s = s["first_ts_s"] if first_ts_s is None else min(first_ts_s, s["first_ts_s"])
        if s.get("last_ts_s") is not None:
            last_ts_s = s["last_ts_s"] if last_ts_s is None else max(last_ts_s, s["last_ts_s"])
        seg_elev = s["elevation"]
        # Ensure single-point segments still have 2 points so the elevation chart renders their endpoint
        if len(seg_elev) == 1:
            seg_elev = [seg_elev[0], list(seg_elev[0])]
        elev_segments.append(seg_elev)
        flat_elev.extend(seg_elev)

    elapsed_s = max(0.0, last_ts_s - first_ts_s) if (first_ts_s is not None and last_ts_s is not None) else 0.0
    total_moving_s = min(total_moving_s, elapsed_s)
    elapsed_min = max(1, int(round(elapsed_s / 60.0))) if elapsed_s > 0 else 0
    moving_min = min(elapsed_min, max(1, int(round(total_moving_s / 60.0)))) if total_moving_s > 0 else 0

    recorded_km = total_dist_m / 1000.0
    elev_gaps: List[float] = []
    if len(straight_gaps_km) == 1 and fm_dist_km > recorded_km + straight_gaps_km[0] * GAP_FM_DIST_TRUST_RATIO:
        elev_gaps.append(round(fm_dist_km - recorded_km, 2))
    else:
        for sg in straight_gaps_km:
            elev_gaps.append(round(sg * GAP_WINDING_FACTOR, 2))

    return {
        "points": all_pts,
        "segments": valid,
        "coords": coord_segments[0] if len(coord_segments) == 1 else [c for cs in coord_segments for c in cs],
        "coord_segments": coord_segments,
        "distance_km": round(recorded_km, 2),
        "ascent_m": total_ascent,
        "descent_m": total_descent,
        "elevation": flat_elev,
        "elevation_segments": elev_segments,
        "elevation_gaps": elev_gaps,
        "moving_min": moving_min,
        "elapsed_min": elapsed_min,
    }


def track_geometry(coord_segments: Optional[List[List[List[float]]]]) -> Optional[Dict]:
    if not coord_segments:
        return None
    if len(coord_segments) == 1:
        return {"type": "LineString", "coordinates": coord_segments[0]}
    return {"type": "MultiLineString", "coordinates": coord_segments}


def parse_track(path: Path) -> Dict:
    if path.suffix.lower() == ".fit":
        return parse_fit(path)
    return parse_gpx(path)


def write_clean_gpx(out_path: Path, name: str, pts_or_segments: List) -> None:
    """Write a sanitized GPX 1.1 file containing only lat/lon, altitude, and UTC time (no heart rate or extensions)."""
    from xml.sax.saxutils import escape

    if pts_or_segments and isinstance(pts_or_segments[0], list):
        segments = [seg for seg in pts_or_segments if seg]
    else:
        segments = [pts_or_segments] if pts_or_segments else []

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="pab-blog" xmlns="http://www.topografix.com/GPX/1/1">',
        "  <trk>",
        f"    <name>{escape(name or 'Track')}</name>",
    ]
    for seg in segments:
        lines.append("    <trkseg>")
        for lat, lon, ele, ts, *_ in seg:
            parts = [f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">']
            if ele is not None:
                parts.append(f"<ele>{ele:.1f}</ele>")
            if ts:
                parts.append(f"<time>{escape(ts)}</time>")
            parts.append("</trkpt>")
            lines.append("".join(parts))
        lines.append("    </trkseg>")
    lines.extend(["  </trk>", "</gpx>", ""])
    out_path.write_text("\n".join(lines), encoding="utf-8")


def process_track_exclusions(
    pts: List[Tuple],
    exclusion_zones: List[Dict],
    default_policy: str = "trim",
) -> Tuple[List[Tuple], List[Dict]]:
    """Apply geographic exclusion zones to GPX/FIT track points.

    Returns (published_pts, events), where each event is a dict with keys:
    'action' ('trimmed' | 'warn') and 'details' (human-readable summary).
    """
    if not pts or not exclusion_zones:
        return pts, []

    n = len(pts)

    def _match_point(lat: float, lon: float):
        strip_z = None
        strip_d = None
        warn_z = None
        warn_d = None
        for z in exclusion_zones:
            d = haversine_m(lat, lon, z["lat"], z["lon"])
            if d <= z["strip_radius_m"] and (strip_d is None or d < strip_d):
                strip_z = z
                strip_d = d
            elif d <= z["warn_radius_m"] and (warn_d is None or d < warn_d):
                warn_z = z
                warn_d = d
        return strip_z, strip_d, warn_z, warn_d

    pt_strip = []
    for lat, lon, *_ in pts:
        sz, sd, wz, wd = _match_point(lat, lon)
        pt_strip.append((sz, sd, wz, wd))

    # Leading points inside any trim-policy zone's strip_radius_m
    lead_cut = 0
    lead_zones = []
    while lead_cut < n:
        sz = pt_strip[lead_cut][0]
        if sz is not None and sz.get("track_policy", default_policy) == "trim":
            if sz["label"] not in lead_zones:
                lead_zones.append(sz["label"])
            lead_cut += 1
        else:
            break

    # Trailing points inside any trim-policy zone's strip_radius_m
    trail_cut = n
    trail_zones = []
    while trail_cut > lead_cut:
        sz = pt_strip[trail_cut - 1][0]
        if sz is not None and sz.get("track_policy", default_policy) == "trim":
            if sz["label"] not in trail_zones:
                trail_zones.append(sz["label"])
            trail_cut -= 1
        else:
            break

    events: List[Dict] = []
    pub_pts = pts[lead_cut:trail_cut]

    if lead_cut > 0 or trail_cut < n:
        zones_joined = ", ".join(dict.fromkeys(lead_zones + trail_zones))
        if not pub_pts:
            events.append(
                {
                    "action": "trimmed",
                    "details": f"Entire track ({n} pts) inside {zones_joined}; omitted from map and GPX download",
                }
            )
            return [], events
        parts = []
        if lead_cut > 0:
            parts.append(f"{lead_cut} start pt{'s' if lead_cut != 1 else ''}")
        if trail_cut < n:
            tc = n - trail_cut
            parts.append(f"{tc} end pt{'s' if tc != 1 else ''}")
        events.append(
            {
                "action": "trimmed",
                "details": f"Trimmed {' and '.join(parts)} inside {zones_joined}",
            }
        )

    # Check warnings on untrimmed endpoints and interior pass-throughs
    warn_parts: List[str] = []

    if lead_cut == 0:
        sz, sd, wz, wd = pt_strip[0]
        if sz is not None:
            warn_parts.append(f"Starts inside {sz['label']} ({int(round(sd))} m)")
        elif wz is not None:
            warn_parts.append(f"Starts within warning zone of {wz['label']} ({int(round(wd))} m)")

    if trail_cut == n:
        sz, sd, wz, wd = pt_strip[n - 1]
        if sz is not None:
            warn_parts.append(f"Ends inside {sz['label']} ({int(round(sd))} m)")
        elif wz is not None:
            warn_parts.append(f"Ends within warning zone of {wz['label']} ({int(round(wd))} m)")

    # Interior pass-throughs (points strictly between untrimmed start/end, or any remaining point in pub_pts
    # not already reported as an endpoint warning)
    interior_start = lead_cut + (1 if lead_cut == 0 else 0)
    interior_end = trail_cut - (1 if trail_cut == n else 0)
    interior_hits: Dict[str, List[float]] = {}
    for idx in range(interior_start, interior_end):
        sz, sd, _wz, _wd = pt_strip[idx]
        if sz is not None:
            interior_hits.setdefault(sz["label"], []).append(sd)
    for zlabel, dists in interior_hits.items():
        warn_parts.append(
            f"Passes through {zlabel} ({len(dists)} pt{'s' if len(dists) != 1 else ''}, min {int(round(min(dists)))} m)"
        )

    if warn_parts:
        events.append({"action": "warn", "details": "; ".join(warn_parts)})

    return pub_pts, events


def read_front_matter(md_path: Path) -> Tuple[Dict, str]:
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    fm = yaml.safe_load(text[4:end]) or {}
    return fm, text[end + 5 :]


def lookup_place_online(name: str, os_api_key: str) -> Optional[Dict]:
    """Best-effort lookup: OS Names API first (GB), then Nominatim. Never raises."""
    if os_api_key:
        try:
            q = urllib.parse.urlencode({"query": name, "maxresults": 1, "key": os_api_key})
            url = f"https://api.os.uk/search/names/v1/find?{q}"
            with urllib.request.urlopen(url, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                results = data.get("results") or []
                if results:
                    ge = results[0].get("GAZETTEER_ENTRY", {})
                    # OS Names returns British National Grid E/N; fall back to Nominatim for WGS84 if needed
                    if ge.get("NAME1"):
                        return {"name": name, "source": "os_names", "region": ge.get("COUNTY_UNITARY", "")}
        except Exception:
            pass
    try:
        q = urllib.parse.urlencode({"q": f"{name}, UK", "format": "json", "limit": 1})
        req = urllib.request.Request(
            f"https://nominatim.openstreetmap.org/search?{q}",
            headers={"User-Agent": "walks-blog-builder/1.0"},
        )
        time.sleep(1.1)  # Nominatim 1 req/s rate limit
        with urllib.request.urlopen(req, timeout=8) as resp:
            arr = json.loads(resp.read().decode("utf-8"))
            if arr:
                return {
                    "name": name,
                    "lat": round(float(arr[0]["lat"]), 5),
                    "lon": round(float(arr[0]["lon"]), 5),
                    "source": "nominatim",
                }
    except Exception:
        pass
    return None


def lookup_uk_postcode(postcode: str) -> Optional[Tuple[float, float]]:
    """Resolve a UK postcode centroid (lat, lon) via api.postcodes.io (no API key needed)."""
    pc = re.sub(r"\s+", "", (postcode or "").strip().upper())
    if not pc:
        return None
    try:
        url = f"https://api.postcodes.io/postcodes/{urllib.parse.quote(pc)}"
        req = urllib.request.Request(url, headers={"User-Agent": "walks-blog-builder/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            res = data.get("result") or {}
            lat, lon = res.get("latitude"), res.get("longitude")
            if lat is not None and lon is not None:
                return round(float(lat), 6), round(float(lon), 6)
    except Exception:
        pass
    return None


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

    hits: List[Tuple[int, int]] = []
    near_misses: List[Dict] = []
    hill_order: Dict[str, int] = {}
    for hid, h in hills.items():
        in_bbox = min_lat <= h["lat"] <= max_lat and min_lon <= h["lon"] <= max_lon
        if not in_bbox and hid not in extra_set:
            continue
        best_d = 1e9
        best_ele = None
        best_idx = 0
        first_hit_idx: Optional[int] = None
        for idx, (lat, lon, ele, *_) in enumerate(pts):
            d = haversine_m(lat, lon, h["lat"], h["lon"])
            if d < best_d:
                best_d = d
                best_ele = ele
                best_idx = idx
            if (
                first_hit_idx is None
                and d <= HILL_MATCH_RADIUS_M
                and (ele is None or abs(ele - h["metres"]) <= HILL_MATCH_ELEV_TOLERANCE_M)
            ):
                first_hit_idx = idx
        if hid in extra_set:
            hill_order[str(hid)] = first_hit_idx if first_hit_idx is not None else best_idx
        if not in_bbox:
            continue
        if best_d <= HILL_MATCH_RADIUS_M:
            if best_ele is None or abs(best_ele - h["metres"]) <= HILL_MATCH_ELEV_TOLERANCE_M:
                order_idx = first_hit_idx if first_hit_idx is not None else best_idx
                hits.append((order_idx, hid))
                hill_order[str(hid)] = order_idx
            else:
                hill_order[str(hid)] = best_idx
                near_misses.append(
                    {
                        "id": hid,
                        "name": h["name"],
                        "metres": h["metres"],
                        "classes": h.get("classes") or [],
                        "dist_m": round(best_d, 1),
                        "track_ele_m": round(best_ele, 1),
                        "reason": "elevation",
                    }
                )
        elif best_d <= HILL_NEAR_MISS_RADIUS_M:
            hill_order[str(hid)] = best_idx
            near_misses.append(
                {
                    "id": hid,
                    "name": h["name"],
                    "metres": h["metres"],
                    "classes": h.get("classes") or [],
                    "dist_m": round(best_d, 1),
                    "track_ele_m": round(best_ele, 1) if best_ele is not None else None,
                    "reason": "25-100m",
                }
            )
    hits.sort()
    return [hid for _, hid in hits], near_misses, hill_order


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
    post_hills: List[Tuple[str, List[int]]],
) -> Dict[int, Tuple]:
    """Return a sortable chronological key for each hill's first ascent.

    extra_ascents is a list of (hill_id, date) in data-file order; post_hills is a list of
    (date, ordered hill ids) per post in post order (hills already in in-walk order).
    Keys sort by date, then extra ascents before posts on the same day (matching the
    ascent ordering used elsewhere), then post order, then in-walk order. The key's
    second/third elements identify the source: (date, 0, extra_idx, 0) or
    (date, 1, post_idx, hill_idx)."""
    keys: Dict[int, Tuple] = {}

    def consider(hid: int, key: Tuple) -> None:
        if hid not in keys or key < keys[hid]:
            keys[hid] = key

    for ei, (hid, d) in enumerate(extra_ascents):
        consider(int(hid), (d or "9999-99-99", 0, ei, 0))
    for pi, (d, hids) in enumerate(post_hills):
        for hi, hid in enumerate(hids):
            consider(int(hid), (d or "9999-99-99", 1, pi, hi))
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


def make_bucket() -> Dict:
    return {
        "distance_mi": 0.0,
        "distance_km": 0.0,
        "ascent_m": 0,
        "duration_min": 0,
        "moving_duration_min": 0,
        "elapsed_duration_min": 0,
        "days": set(),
        "walks": 0,
        "writeups": 0,
        "posts": 0,
    }


def add_to_bucket(b: Dict, post: Dict):
    b["posts"] += 1
    has_walk_stats = (
        post["distance_mi"] > 0
        or post["ascent_m"] > 0
        or post["duration_min"] > 0
        or post.get("moving_duration_min", 0) > 0
        or post.get("elapsed_duration_min", 0) > 0
        or post["leg_count"] > 0
        or bool(post["start"] and post["end"])
    )
    if has_walk_stats:
        b["distance_mi"] += post["distance_mi"]
        b["distance_km"] += post["distance_km"]
        b["ascent_m"] += post["ascent_m"]
        b["duration_min"] += post["duration_min"]
        b["moving_duration_min"] += post.get("moving_duration_min", 0)
        b["elapsed_duration_min"] += post.get("elapsed_duration_min", 0)
        if post["date_ymd"]:
            b["days"].add(post["date_ymd"])
        b["walks"] += max(1, post["leg_count"])
        if not post["unpublished"]:
            b["writeups"] += 1


def finalize_bucket(b: Dict) -> Dict:
    return {
        "distance_mi": round(b["distance_mi"], 2),
        "distance_km": round(b["distance_km"], 2),
        "ascent_m": int(round(b["ascent_m"])),
        "ascent_ft": int(round(b["ascent_m"] * 3.28084)),
        "duration_min": b["duration_min"],
        "duration_human": format_duration_human(b["duration_min"]),
        "moving_duration_min": b["moving_duration_min"],
        "moving_duration_human": format_duration_human(b["moving_duration_min"]),
        "elapsed_duration_min": b["elapsed_duration_min"],
        "elapsed_duration_human": format_duration_human(b["elapsed_duration_min"]),
        "days": len(b["days"]),
        "walks": b["walks"],
        "writeups": b["writeups"],
        "posts": b["posts"],
    }


def main():
    ap = argparse.ArgumentParser(description="Pre-build data generator for Hugo walking blog.")
    ap.add_argument("--root", default=".", help="Hugo site root")
    ap.add_argument("--lookup-gazetteer", action="store_true", help="Look up unknown place names online (OS Names / Nominatim)")
    ap.add_argument("--lookup-exclusions", action="store_true", help="Resolve UK postcodes in data/location_exclusions.yaml via postcodes.io")
    ap.add_argument("--staging", action="store_true", help="Include draft posts in generated data")
    ap.add_argument(
        "--lint",
        action="store_true",
        help="Run staging site lint audit and print compiler-style diagnostics (file:line:col: severity[rule]: message)",
    )
    ap.add_argument(
        "--rebuild-routes",
        action="store_true",
        help="Force re-parsing all GPX/FIT tracks and rebuilding cached route files",
    )
    args = ap.parse_args()
    if args.lint:
        args.staging = True

    root = Path(args.root).resolve()
    posts_dir = root / "content" / "posts"
    gen_data = root / "data" / "generated"
    gen_static = root / "static" / "generated"
    exports_dir = root / "static" / "exports"
    for d in (gen_data, gen_static / "routes", gen_static / "walks", exports_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Load gazetteer cache
    gaz_path = root / "data" / "gazetteer.yaml"
    gaz_raw = yaml.safe_load(gaz_path.read_text(encoding="utf-8")) if gaz_path.exists() else {}
    gaz_places: Dict[str, Dict] = (gaz_raw or {}).get("places") or {}
    alias_to_canon: Dict[str, str] = {}
    for pslug, pdata in gaz_places.items():
        alias_to_canon[norm_place(pdata.get("name", pslug))] = pslug
        for al in pdata.get("aliases") or []:
            alias_to_canon[norm_place(al)] = pslug

    def canon_place(name: str) -> Tuple[str, str]:
        """Returns (canonical_slug, display_name)."""
        np = norm_place(name)
        if np in alias_to_canon:
            ps = alias_to_canon[np]
            return ps, gaz_places[ps].get("name", name)
        ps = slugify(np)
        return ps, name

    # Load taxonomy_tree.yaml to discover which categories are chained linear walks (`chained: true`),
    # completed walks (`completed: true`), and map track colours (`color` / `color_priority`).
    tree_cfg_path = root / "data" / "taxonomy_tree.yaml"
    tree_cfg = yaml.safe_load(tree_cfg_path.read_text(encoding="utf-8")) if tree_cfg_path.exists() else {}
    chained_slugs = set()
    completed_slugs = set()
    known_category_slugs = set()
    cat_colors: Dict[str, Tuple[str, int, str]] = {}  # slug -> (color, priority, label)

    def _collect_walk_flags(
        nodes,
        inherited_chained: bool = False,
        inherited_completed: bool = False,
        inherited_color: Optional[str] = None,
        inherited_priority: int = 0,
        inherited_color_label: Optional[str] = None,
    ):
        for n in nodes or []:
            val_chained = n["chained"] if "chained" in n else inherited_chained
            val_completed = n["completed"] if "completed" in n else inherited_completed
            if n.get("color"):
                val_color = str(n["color"]).strip()
                val_color_label = str(n["name"]).strip()
            else:
                val_color = inherited_color
                val_color_label = inherited_color_label
            val_priority = int(n["color_priority"]) if "color_priority" in n and n["color_priority"] is not None else inherited_priority
            slug = slugify(n["name"])
            known_category_slugs.add(slug)
            if val_color:
                cat_colors[slug] = (val_color, val_priority, val_color_label or str(n["name"]).strip())
            children = n.get("children") or []
            if children:
                _collect_walk_flags(children, val_chained, val_completed, val_color, val_priority, val_color_label)
            else:
                if val_chained:
                    chained_slugs.add(slug)
                if val_completed:
                    completed_slugs.add(slug)

    _collect_walk_flags((tree_cfg or {}).get("categories"), False, False, None, 0, None)

    # Slugs of the top-level "Walks" category and every descendant; posts in any of these
    # are expected to carry distance, ascent and duration front matter.
    walks_tree_slugs = set()

    def _collect_walks_subtree(nodes, inside: bool = False):
        for n in nodes or []:
            slug = slugify(n["name"])
            here = inside or slug == "walks"
            if here:
                walks_tree_slugs.add(slug)
            _collect_walks_subtree(n.get("children") or [], here)

    _collect_walks_subtree((tree_cfg or {}).get("categories"))
    walks_tree_slugs.add("walks")

    def resolve_track_color(fm: Dict, post_cats: List[str]) -> Tuple[str, str]:
        override = fm.get("map_color") or fm.get("track_color") or fm.get("color")
        if override and str(override).strip():
            return str(override).strip(), "Custom"
        best_color = None
        best_prio = None
        best_label = None
        for c in post_cats or []:
            entry = cat_colors.get(slugify(c))
            if entry:
                col, prio, lbl = entry
                if best_prio is None or prio > best_prio:
                    best_color = col
                    best_prio = prio
                    best_label = lbl
        if best_color:
            return best_color, best_label or "Other walks"
        return DEFAULT_TRACK_COLOR, "Other walks"

    theme_root = Path(__file__).resolve().parent.parent
    hugo_cfg_path = root / "hugo.toml"
    hugo_cfg = tomllib.loads(hugo_cfg_path.read_text(encoding="utf-8")) if hugo_cfg_path.exists() else {}
    site_params = hugo_cfg.get("params") or {}
    default_author = str(site_params.get("defaultAuthor") or site_params.get("author") or "")
    featured_walk_slug = slugify(str(site_params.get("featuredWalk") or ""))

    # Load DoBIH if present
    dobih_csv = root / "data" / "dobih" / "hillcsv.csv"
    dobih_hills, dobih_by_class = load_dobih(dobih_csv)
    hill_lists_path = root / "data" / "hill_lists.yaml"
    if not hill_lists_path.exists():
        hill_lists_path = theme_root / "data" / "hill_lists.yaml"
    hill_lists_cfg = yaml.safe_load(hill_lists_path.read_text(encoding="utf-8")) if hill_lists_path.exists() else {"lists": []}
    hill_lists_cfg = hill_lists_cfg or {"lists": []}
    extra_ascents_path = root / "data" / "ascents_extra.yaml"
    extra_ascents_cfg = (
        yaml.safe_load(extra_ascents_path.read_text(encoding="utf-8")) if extra_ascents_path.exists() else {"ascents": []}
    ) or {"ascents": []}

    # Load geographic location exclusion zones (data/location_exclusions.yaml, private in site repo)
    exclusions_path = root / "data" / "location_exclusions.yaml"
    exclusions_raw = (
        yaml.safe_load(exclusions_path.read_text(encoding="utf-8")) if exclusions_path.exists() else {}
    ) or {}
    default_strip_radius_m = float(
        exclusions_raw.get("default_strip_radius_m", exclusions_raw.get("default_radius_m", DEFAULT_EXCLUSION_STRIP_RADIUS_M))
    )
    default_warn_radius_m = float(exclusions_raw.get("default_warn_radius_m", DEFAULT_EXCLUSION_WARN_RADIUS_M))
    default_track_policy = str(exclusions_raw.get("track_policy") or "trim").strip().lower()
    if default_track_policy not in ("trim", "warn"):
        default_track_policy = "trim"
    excl_dirty = False
    exclusion_zones: List[Dict] = []
    for z in exclusions_raw.get("zones") or []:
        if not isinstance(z, dict):
            continue
        pc = str(z.get("postcode") or "").strip()
        if args.lookup_exclusions and pc and (z.get("lat") is None or z.get("lon") is None):
            resolved = lookup_uk_postcode(pc)
            if resolved:
                z["lat"], z["lon"] = resolved
                excl_dirty = True
                print(f"Resolved exclusion postcode {pc} -> ({z['lat']}, {z['lon']})")
            else:
                print(f"Warning: could not resolve exclusion postcode {pc!r}")
        if z.get("lat") is not None and z.get("lon") is not None:
            strip_r = float(z.get("strip_radius_m", z.get("radius_m", default_strip_radius_m)))
            warn_r = float(z.get("warn_radius_m", default_warn_radius_m))
            z_policy = str(z.get("track_policy") or default_track_policy).strip().lower()
            if z_policy not in ("trim", "warn"):
                z_policy = default_track_policy
            exclusion_zones.append(
                {
                    "label": str(z.get("label") or pc or "Exclusion zone"),
                    "postcode": pc,
                    "lat": float(z["lat"]),
                    "lon": float(z["lon"]),
                    "strip_radius_m": strip_r,
                    "warn_radius_m": max(warn_r, strip_r),
                    "track_policy": z_policy,
                }
            )
    if excl_dirty and exclusions_path.exists():
        exclusions_path.write_text(
            yaml.safe_dump(exclusions_raw, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )

    # Load track cache (non-public metadata stored in data/generated/track_cache.json;
    # route geometry & elevation are read directly from cached static/generated/routes/<key>.json)
    global_track_input_mtime = 0.0
    for dep in (dobih_csv, exclusions_path):
        if dep.exists():
            global_track_input_mtime = max(global_track_input_mtime, dep.stat().st_mtime)
    track_cache_path = gen_data / "track_cache.json"
    track_cache: Dict[str, Dict] = {}
    if not args.rebuild_routes and track_cache_path.exists():
        try:
            loaded_tc = json.loads(track_cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded_tc, dict) and loaded_tc.get("version") == ROUTE_CACHE_VERSION:
                track_cache = loaded_tc.get("routes") or {}
        except Exception:
            track_cache = {}
    new_track_cache: Dict[str, Dict] = {}
    routes_cached = 0
    routes_rebuilt = 0

    # Scan all posts
    posts = []
    all_route_features = []
    routes_index: Dict[str, Dict] = {}
    strip_location_images: List[str] = []
    strip_location_posts: List[str] = []
    stripped_images_detail: List[Dict] = []
    location_warnings: List[Dict] = []
    track_privacy_events: List[Dict] = []
    missing_subtitle_posts: List[Dict] = []
    missing_track_posts: List[Dict] = []
    missing_walk_data_posts: List[Dict] = []
    unknown_category_posts: List[Dict] = []
    all_photo_markers: List[Dict] = []
    near_miss_report = []
    discrepancies = []
    distance_discrepancies: List[Dict] = []

    for md in sorted(posts_dir.rglob("index.md")):
        fm, body = read_front_matter(md)
        if not fm:
            continue
        if fm.get("draft") and not args.staging:
            continue

        date_str = str(fm.get("date", ""))
        date_ymd = date_str[:10]
        year = date_str[:4]
        month = date_str[5:7]
        day = date_str[8:10]
        slug = fm.get("slug") or md.parent.name
        rel_path = str(md.parent.relative_to(root / "content"))
        url = f"/{year}/{month}/{day}/{slug}/"
        unpublished = bool(fm.get("unpublished", False))

        def _safe_float(val, default=0.0):
            if val is None or isinstance(val, bool):
                return default
            try:
                return float(val)
            except (TypeError, ValueError):
                return default

        # Parse distance (accept either distance_mi or distance_km)
        if "distance_mi" in fm and fm["distance_mi"] is not None:
            d_mi = _safe_float(fm["distance_mi"], 0.0)
            d_km = d_mi * KM_PER_MILE
        elif "distance_km" in fm and fm["distance_km"] is not None:
            d_km = _safe_float(fm["distance_km"], 0.0)
            d_mi = d_km / KM_PER_MILE
        else:
            d_mi, d_km = 0.0, 0.0

        ascent_m = int(round(_safe_float(fm.get("ascent_m"), 0.0)))
        raw_walk_legs = fm.get("walk_legs")
        walk_legs = raw_walk_legs if isinstance(raw_walk_legs, list) else []
        leg_count = len(walk_legs)
        moving_min = duration_to_minutes(fm.get("moving_duration"))
        elapsed_min = duration_to_minutes(fm.get("elapsed_duration"))
        if moving_min == 0 and walk_legs:
            moving_min = sum(duration_to_minutes(leg.get("moving_duration")) for leg in walk_legs if isinstance(leg, dict))
        if elapsed_min == 0 and walk_legs:
            elapsed_min = sum(duration_to_minutes(leg.get("elapsed_duration")) for leg in walk_legs if isinstance(leg, dict))
        dur_min = duration_to_minutes(fm.get("duration")) or elapsed_min or moving_min

        # Auto-parse start/end from title if omitted
        title = str(fm.get("title", ""))
        start = fm.get("start")
        end = fm.get("end")
        if not (start and end) and "→" in title:
            parts = title.split("→", 1)
            start, end = parts[0].strip(), parts[1].strip()

        raw_cats = fm.get("categories")
        if isinstance(raw_cats, list):
            post_cats = raw_cats
        elif isinstance(raw_cats, str) and raw_cats.strip():
            post_cats = [raw_cats.strip()]
        else:
            post_cats = []
        strip_loc = bool(fm.get("strip_location", False))
        track_color, track_color_label = resolve_track_color(fm, post_cats)

        # Check for GPX or Garmin FIT tracks in page bundle (prefer GPX if both formats exist)
        all_gpx = sorted(
            [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() == ".gpx"],
            key=lambda f: f.name.lower(),
        )
        all_fit = sorted(
            [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() == ".fit"],
            key=lambda f: f.name.lower(),
        )
        ferry_files = [f for f in (all_gpx + all_fit) if f.name.lower().startswith("ferry")]
        gpx_files = [f for f in all_gpx if not f.name.lower().startswith("ferry")]
        fit_files = [f for f in all_fit if not f.name.lower().startswith("ferry")]
        track_files = gpx_files if gpx_files else fit_files
        raw_ferries = fm.get("ferries")
        ferry_specs = raw_ferries if isinstance(raw_ferries, list) else []
        gpx_rel = None
        gpx_data = None
        pub_gpx_data = None
        clean_gpx_name = None
        track_gaps: List[Dict] = []
        post_ferries: List[Dict] = []
        elev_gap_labels: List[Optional[str]] = []
        raw_hills = fm.get("hills")
        hills = []
        if isinstance(raw_hills, list):
            for _h in raw_hills:
                if not isinstance(_h, bool):
                    try:
                        hills.append(int(_h))
                    except (TypeError, ValueError):
                        pass

        if track_files:
            route_key = f"{year}-{month}-{day}-{slug}"
            tf_names = [tf.name for tf in track_files]
            gpx_rel = tf_names[0] if len(tf_names) == 1 else ", ".join(tf_names)
            route_json_path = gen_static / "routes" / f"{route_key}.json"
            clean_gpx_path = gen_static / "routes" / f"{route_key}.gpx"
            ferries_sig = hashlib.sha1(
                json.dumps({"fm": ferry_specs, "files": [f.name for f in ferry_files]}, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()[:12]
            max_input_mtime = max(
                [global_track_input_mtime]
                + [tf.stat().st_mtime for tf in track_files]
                + [ff.stat().st_mtime for ff in ferry_files]
            )

            used_cache = False
            if not args.rebuild_routes and not strip_loc:
                cached_meta = track_cache.get(route_key)
                if (
                    isinstance(cached_meta, dict)
                    and cached_meta.get("track_files") == tf_names
                    and cached_meta.get("ferries_sig", "") == ferries_sig
                ):
                    if cached_meta.get("trimmed_all"):
                        if track_cache_path.exists() and track_cache_path.stat().st_mtime >= max_input_mtime:
                            gpx_data = {
                                "distance_km": float(cached_meta.get("raw_distance_km") or 0.0),
                                "ascent_m": int(cached_meta.get("raw_ascent_m") or 0),
                                "descent_m": int(cached_meta.get("raw_descent_m") or 0),
                                "moving_min": int(cached_meta.get("raw_moving_min") or 0),
                                "elapsed_min": int(cached_meta.get("raw_elapsed_min") or 0),
                            }
                            pub_gpx_data = {
                                "coords": [],
                                "coord_segments": [],
                                "elevation": [],
                                "elevation_segments": None,
                                "elevation_gaps": [],
                            }
                            used_cache = True
                    elif route_json_path.exists() and clean_gpx_path.exists():
                        out_mtime = min(route_json_path.stat().st_mtime, clean_gpx_path.stat().st_mtime)
                        if out_mtime >= max_input_mtime:
                            try:
                                cached_rj = json.loads(route_json_path.read_text(encoding="utf-8"))
                                geom = cached_rj.get("geometry") or {}
                                gtype = geom.get("type")
                                gcoords = geom.get("coordinates") or []
                                if gtype == "LineString" and gcoords:
                                    c_segs = [gcoords]
                                elif gtype == "MultiLineString" and gcoords:
                                    c_segs = gcoords
                                else:
                                    c_segs = []
                                if c_segs:
                                    cprops = cached_rj.get("properties") or {}
                                    gpx_data = {
                                        "distance_km": float(cached_meta.get("raw_distance_km") or 0.0),
                                        "ascent_m": int(cached_meta.get("raw_ascent_m") or 0),
                                        "descent_m": int(cached_meta.get("raw_descent_m") or 0),
                                        "moving_min": int(cached_meta.get("raw_moving_min") or 0),
                                        "elapsed_min": int(cached_meta.get("raw_elapsed_min") or 0),
                                    }
                                    pub_gpx_data = {
                                        "coords": c_segs[0] if len(c_segs) == 1 else [c for cs in c_segs for c in cs],
                                        "coord_segments": c_segs,
                                        "elevation": cprops.get("elevation") or [],
                                        "elevation_segments": cprops.get("elevation_segments"),
                                        "elevation_gaps": cprops.get("elevation_gaps") or [],
                                    }
                                    used_cache = True
                            except Exception:
                                used_cache = False

            if used_cache:
                routes_cached += 1
                cached_meta = track_cache[route_key]
                new_track_cache[route_key] = cached_meta
                track_gaps = list(cached_meta.get("track_gaps") or [])
                post_ferries = list(cached_meta.get("ferries") or [])
                elev_gap_labels = list(cached_meta.get("elevation_gap_labels") or [])
                if dobih_hills:
                    cached_hill_order = cached_meta.get("hill_order") or {}
                    if not fm.get("hills_reviewed"):
                        matched = [int(h) for h in (cached_meta.get("matched_hills") or [])]
                        hills = _merge_hills_in_order(hills, matched, cached_hill_order)
                        nears = [nm for nm in (cached_meta.get("near_misses") or []) if nm["id"] not in hills]
                        if nears and not should_ignore_maintenance(fm, "near-misses"):
                            near_miss_report.append(
                                {
                                    "date": date_ymd,
                                    "url": url,
                                    "title": title,
                                    "rel_path": rel_path,
                                    "near_misses": nears,
                                }
                            )
                    elif cached_hill_order:
                        hills = _merge_hills_in_order(hills, [], cached_hill_order)
                ignore_loc_warn = should_ignore_maintenance(fm, "location-warning")
                for ev in cached_meta.get("privacy_events") or []:
                    if ev.get("action") == "warn" and ignore_loc_warn:
                        continue
                    track_privacy_events.append(
                        {
                            "date": date_ymd,
                            "post_title": title,
                            "post_url": url,
                            "file": gpx_rel,
                            "action": ev["action"],
                            "details": ev["details"],
                        }
                    )
                if pub_gpx_data["coord_segments"]:
                    clean_gpx_name = f"{route_key}.gpx"
                    route_props = {
                        "title": title,
                        "url": url,
                        "date": date_ymd,
                        "categories": post_cats,
                        "color": track_color,
                        "color_label": track_color_label,
                    }
                    post_subtitle = str(fm.get("subtitle") or "").strip()
                    if post_subtitle:
                        route_props["subtitle"] = post_subtitle
                    all_route_features.append(
                        {
                            "type": "Feature",
                            "properties": route_props,
                            "geometry": track_geometry(pub_gpx_data["coord_segments"]),
                        }
                    )
            else:
                routes_rebuilt += 1
                parsed_files = [(tf.name, parse_track(tf).get("raw_segments") or []) for tf in track_files]
                raw_segments, track_gaps = clean_and_group_tracks(parsed_files)
                if ferry_specs or ferry_files:
                    raw_segments, post_ferries, elev_gap_labels, track_gaps = _extract_ferries_from_segments(
                        raw_segments, ferry_specs, ferry_files, track_gaps
                    )
                gpx_data = _summarize_track_segments(raw_segments, fm_dist_km=d_km)
                if len(track_gaps) == 1 and len(gpx_data.get("elevation_gaps") or []) == 1:
                    track_gaps[0]["gap_km"] = gpx_data["elevation_gaps"][0]

                matched_hills: List[int] = []
                raw_nears: List[Dict] = []
                hill_order: Dict[str, int] = {}
                if dobih_hills:
                    matched_hills, raw_nears, hill_order = match_gpx_to_hills(
                        gpx_data["points"], dobih_hills, extra_ids=hills
                    )
                    if not fm.get("hills_reviewed"):
                        hills = _merge_hills_in_order(hills, matched_hills, hill_order)
                        nears = [nm for nm in raw_nears if nm["id"] not in hills]
                        if nears and not should_ignore_maintenance(fm, "near-misses"):
                            near_miss_report.append(
                                {
                                    "date": date_ymd,
                                    "url": url,
                                    "title": title,
                                    "rel_path": rel_path,
                                    "near_misses": nears,
                                }
                            )
                    elif hill_order:
                        hills = _merge_hills_in_order(hills, [], hill_order)

                pub_gpx_data = gpx_data
                raw_privacy_events: List[Dict] = []
                if not strip_loc and exclusion_zones and gpx_data["segments"]:
                    pub_segments: List[List[Tuple]] = []
                    any_trimmed = False
                    ignore_loc_warn = should_ignore_maintenance(fm, "location-warning")
                    for seg_pts in gpx_data["segments"]:
                        pub_pts, t_events = process_track_exclusions(
                            seg_pts, exclusion_zones, default_track_policy
                        )
                        for ev in t_events:
                            raw_privacy_events.append({"action": ev["action"], "details": ev["details"]})
                            if ev["action"] == "warn" and ignore_loc_warn:
                                continue
                            track_privacy_events.append(
                                {
                                    "date": date_ymd,
                                    "post_title": title,
                                    "post_url": url,
                                    "file": gpx_rel,
                                    "action": ev["action"],
                                    "details": ev["details"],
                                }
                            )
                        if len(pub_pts) != len(seg_pts):
                            any_trimmed = True
                        if pub_pts:
                            pub_segments.append(pub_pts)
                    if any_trimmed:
                        pub_gpx_data = _summarize_track_segments(pub_segments)

                if not strip_loc:
                    new_track_cache[route_key] = {
                        "track_files": tf_names,
                        "ferries_sig": ferries_sig,
                        "raw_distance_km": gpx_data["distance_km"],
                        "raw_ascent_m": gpx_data["ascent_m"],
                        "raw_descent_m": gpx_data["descent_m"],
                        "raw_moving_min": int(gpx_data.get("moving_min") or 0),
                        "raw_elapsed_min": int(gpx_data.get("elapsed_min") or 0),
                        "matched_hills": matched_hills,
                        "hill_order": hill_order,
                        "near_misses": raw_nears,
                        "privacy_events": raw_privacy_events,
                        "track_gaps": track_gaps,
                        "ferries": post_ferries,
                        "elevation_gap_labels": elev_gap_labels,
                        "trimmed_all": not bool(pub_gpx_data and pub_gpx_data["coord_segments"]),
                    }

                if not strip_loc and pub_gpx_data and pub_gpx_data["coord_segments"]:
                    clean_gpx_name = f"{route_key}.gpx"
                    write_clean_gpx(clean_gpx_path, title, pub_gpx_data["segments"])
                    route_props = {
                        "title": title,
                        "url": url,
                        "date": date_ymd,
                        "categories": post_cats,
                        "color": track_color,
                        "color_label": track_color_label,
                    }
                    post_subtitle = str(fm.get("subtitle") or "").strip()
                    if post_subtitle:
                        route_props["subtitle"] = post_subtitle
                    all_route_features.append(
                        {
                            "type": "Feature",
                            "properties": route_props,
                            "geometry": track_geometry(pub_gpx_data["coord_segments"]),
                        }
                    )
            if d_mi == 0 and gpx_data["distance_km"] > 0:
                d_km = gpx_data["distance_km"]
                d_mi = d_km / KM_PER_MILE
            elif d_mi > 0 and gpx_data["distance_km"] > 0:
                track_mi = gpx_data["distance_km"] / KM_PER_MILE
                diff_mi = abs(d_mi - track_mi)
                if (
                    diff_mi > DISTANCE_DISCREPANCY_MIN_MI
                    and diff_mi / d_mi > DISTANCE_DISCREPANCY_MIN_RATIO
                    and not should_ignore_maintenance(fm, "distance-discrepancy")
                ):
                    discrepancies.append(f"{url}: front matter {d_mi:.2f} mi vs track {track_mi:.2f} mi")
                    distance_discrepancies.append(
                        {
                            "date": date_ymd,
                            "post_title": title,
                            "post_url": url,
                            "rel_path": rel_path,
                            "front_matter_mi": round(d_mi, 2),
                            "track_mi": round(track_mi, 2),
                            "diff_mi": round(track_mi - d_mi, 2),
                            "abs_diff_mi": round(diff_mi, 2),
                            "pct_diff": round((diff_mi / d_mi) * 100.0, 1),
                            "track_files": gpx_rel,
                        }
                    )
            if ascent_m == 0 and gpx_data["ascent_m"] > 0:
                ascent_m = gpx_data["ascent_m"]
            has_fm_duration = bool(str(fm.get("duration") or "").strip()) or (
                bool(walk_legs)
                and all(bool(str(leg.get("duration") or "").strip()) for leg in walk_legs if isinstance(leg, dict))
            )
            if not has_fm_duration:
                if moving_min == 0 and int(gpx_data.get("moving_min") or 0) > 0:
                    moving_min = int(gpx_data["moving_min"])
                if elapsed_min == 0 and int(gpx_data.get("elapsed_min") or 0) > 0:
                    elapsed_min = int(gpx_data["elapsed_min"])
                if dur_min == 0:
                    dur_min = elapsed_min or moving_min
        elif (ferry_specs or ferry_files) and not strip_loc:
            _, post_ferries, _, _ = _extract_ferries_from_segments([], ferry_specs, ferry_files, [])

        if post_ferries and not strip_loc:
            for fc in post_ferries:
                fprops = {
                    "kind": "ferry",
                    "title": fc["name"],
                    "url": url,
                    "date": date_ymd,
                    "categories": post_cats,
                    "color": track_color,
                    "color_label": track_color_label,
                }
                if fc.get("from"):
                    fprops["from"] = fc["from"]
                if fc.get("to"):
                    fprops["to"] = fc["to"]
                all_route_features.append(
                    {
                        "type": "Feature",
                        "properties": fprops,
                        "geometry": {"type": "LineString", "coordinates": fc["coords"]},
                    }
                )

        # Scan bundle images for EXIF GPS markers (or record for EXIF stripping if strip_location / in exclusion zone)
        bundle_imgs = sorted(
            [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() in _IMG_EXTS],
            key=lambda f: f.name.lower(),
        )
        photo_markers: List[Dict] = []
        if strip_loc:
            strip_location_posts.append(url)
            strip_candidates = sorted(
                [f for f in md.parent.iterdir() if f.is_file() and f.suffix.lower() in (*_IMG_EXTS, ".webp", ".avif")],
                key=lambda f: f.name.lower(),
            )
            for img_f in strip_candidates:
                img_url = f"{url}{img_f.name}"
                strip_location_images.append(img_url)
                stripped_images_detail.append(
                    {
                        "date": date_ymd,
                        "post_title": title,
                        "post_url": url,
                        "file": img_f.name,
                        "image_url": img_url,
                        "reason": "Front matter: strip_location",
                        "reason_type": "frontmatter",
                    }
                )
        elif bundle_imgs:
            captions = extract_md_image_captions(body)
            ignore_loc_warn = should_ignore_maintenance(fm, "location-warning")
            for img_f in bundle_imgs:
                gps = extract_image_gps(img_f)
                if not gps:
                    continue
                matched_strip_zone = None
                matched_strip_dist = None
                matched_warn_zone = None
                matched_warn_dist = None
                for z in exclusion_zones:
                    dist = haversine_m(gps[0], gps[1], z["lat"], z["lon"])
                    if dist <= z["strip_radius_m"] and (matched_strip_dist is None or dist < matched_strip_dist):
                        matched_strip_zone = z
                        matched_strip_dist = dist
                    elif dist <= z["warn_radius_m"] and (matched_warn_dist is None or dist < matched_warn_dist):
                        matched_warn_zone = z
                        matched_warn_dist = dist
                img_url = f"{url}{img_f.name}"
                if matched_strip_zone is not None:
                    dist_m = int(round(matched_strip_dist))
                    strip_location_images.append(img_url)
                    stripped_images_detail.append(
                        {
                            "date": date_ymd,
                            "post_title": title,
                            "post_url": url,
                            "file": img_f.name,
                            "image_url": img_url,
                            "reason": f"Zone: {matched_strip_zone['label']} ({dist_m} m)",
                            "reason_type": "zone",
                            "zone": matched_strip_zone["label"],
                            "distance_m": dist_m,
                        }
                    )
                else:
                    warn_text = None
                    if matched_warn_zone is not None and not ignore_loc_warn:
                        warn_dist_m = int(round(matched_warn_dist))
                        warn_text = f"Near {matched_warn_zone['label']} ({warn_dist_m} m)"
                        location_warnings.append(
                            {
                                "date": date_ymd,
                                "post_title": title,
                                "post_url": url,
                                "file": img_f.name,
                                "image_url": img_url,
                                "zone": matched_warn_zone["label"],
                                "distance_m": warn_dist_m,
                                "reason": warn_text,
                            }
                        )
                    cap = captions.get(img_f.name.lower(), img_f.stem)
                    photo_markers.append(
                        {
                            "lat": gps[0],
                            "lon": gps[1],
                            "file": img_f.name,
                            "url": img_url,
                            "caption": cap,
                        }
                    )
                    if not unpublished:
                        entry = {
                            "lat": gps[0],
                            "lon": gps[1],
                            "file": img_f.name,
                            "url": img_url,
                            "caption": cap,
                            "post_url": url,
                            "post_title": title,
                            "date": date_ymd,
                        }
                        if warn_text:
                            entry["warning"] = warn_text
                        all_photo_markers.append(entry)

        # Any category marked `chained: true` in taxonomy_tree.yaml (plus any legacy `walks:`) gets linear stage chaining
        post_walks = [c for c in post_cats if slugify(c) in chained_slugs]
        raw_walks = fm.get("walks")
        for w in (raw_walks if isinstance(raw_walks, list) else []):
            if w not in post_walks:
                post_walks.append(w)

        is_walk_post = (
            d_mi > 0
            or ascent_m > 0
            or dur_min > 0
            or moving_min > 0
            or elapsed_min > 0
            or leg_count > 0
            or bool(start and end)
            or bool(post_walks)
        )
        if is_walk_post and not unpublished and not should_ignore_maintenance(fm, "missing-subtitle"):
            if walk_legs:
                missing_leg_n = sum(
                    1
                    for leg in walk_legs
                    if isinstance(leg, dict) and not str(leg.get("subtitle") or "").strip()
                )
                if missing_leg_n > 0:
                    missing_subtitle_posts.append(
                        {
                            "title": title,
                            "url": url,
                            "date": date_ymd,
                            "rel_path": rel_path,
                            "categories": post_cats,
                            "note": f"{missing_leg_n} of {leg_count} walk_legs missing subtitle",
                        }
                    )
            elif not str(fm.get("subtitle") or "").strip():
                missing_subtitle_posts.append(
                    {
                        "title": title,
                        "url": url,
                        "date": date_ymd,
                        "rel_path": rel_path,
                        "categories": post_cats,
                        "note": "Missing front-matter subtitle",
                    }
                )
        if is_walk_post and not unpublished and not track_files and not should_ignore_maintenance(fm, "missing-track"):
            missing_track_posts.append(
                {
                    "title": title,
                    "url": url,
                    "date": date_ymd,
                    "rel_path": rel_path,
                    "categories": post_cats,
                    "distance_mi": round(d_mi, 2),
                }
            )
        in_walks_tree = any(slugify(c) in walks_tree_slugs for c in post_cats)
        if in_walks_tree and not unpublished and not should_ignore_maintenance(fm, "missing-walk-data"):
            # Front matter or values automatically derived from the post's GPX/FIT track(s) satisfy the check.
            legs = [leg for leg in walk_legs if isinstance(leg, dict)]

            def _has(src: Dict, key: str) -> bool:
                v = src.get(key)
                return v is not None and str(v).strip() != ""

            def _has_any(keys) -> bool:
                if any(_has(fm, k) for k in keys):
                    return True
                return bool(legs) and all(any(_has(leg, k) for k in keys) for leg in legs)

            missing: List[str] = []
            if not _has_any(("distance_mi", "distance_km")) and d_mi <= 0:
                missing.append("distance")
            if not _has_any(("ascent_m",)) and ascent_m <= 0:
                missing.append("ascent")
            if not _has_any(("duration",)):
                has_moving = _has_any(("moving_duration",)) or moving_min > 0
                has_elapsed = _has_any(("elapsed_duration",)) or elapsed_min > 0
                if not has_moving and not has_elapsed:
                    missing.append("duration")
                elif not has_moving:
                    missing.append("moving_duration")
                elif not has_elapsed:
                    missing.append("elapsed_duration")
            if missing:
                missing_walk_data_posts.append(
                    {
                        "title": title,
                        "url": url,
                        "date": date_ymd,
                        "rel_path": rel_path,
                        "categories": post_cats,
                        "missing": missing,
                    }
                )
        if (
            known_category_slugs
            and post_cats
            and not unpublished
            and not should_ignore_maintenance(fm, "unknown-category")
        ):
            unknown_cats = [str(c) for c in post_cats if slugify(str(c)) not in known_category_slugs]
            if unknown_cats:
                unknown_category_posts.append(
                    {
                        "title": title,
                        "url": url,
                        "date": date_ymd,
                        "rel_path": rel_path,
                        "draft": bool(fm.get("draft")),
                        "categories": [str(c) for c in post_cats],
                        "unknown_categories": unknown_cats,
                    }
                )

        posts.append(
            {
                "rel_path": rel_path,
                "url": url,
                "route_key": f"{year}-{month}-{day}-{slug}",
                "clean_gpx_name": clean_gpx_name,
                "title": title,
                "date": date_str,
                "date_ymd": date_ymd,
                "year": year,
                "author": fm.get("author", default_author),
                "draft": bool(fm.get("draft", False)),
                "unpublished": unpublished,
                "strip_location": strip_loc,
                "categories": post_cats,
                "tags": fm.get("tags") if isinstance(fm.get("tags"), list) else [],
                "walks": post_walks,
                "start": start,
                "end": end,
                "distance_mi": round(d_mi, 2),
                "distance_km": round(d_km, 2),
                "ascent_m": ascent_m,
                "gpx_ascent_m": gpx_data["ascent_m"] if gpx_data else 0,
                "gpx_distance_km": gpx_data["distance_km"] if gpx_data else 0.0,
                "gpx_moving_min": int(gpx_data.get("moving_min") or 0) if gpx_data else 0,
                "gpx_elapsed_min": int(gpx_data.get("elapsed_min") or 0) if gpx_data else 0,
                "descent_m": gpx_data["descent_m"] if gpx_data else 0,
                "elevation": pub_gpx_data["elevation"] if (not strip_loc and pub_gpx_data) else None,
                "elevation_segments": pub_gpx_data["elevation_segments"] if (not strip_loc and pub_gpx_data) else None,
                "elevation_gaps": pub_gpx_data["elevation_gaps"] if (not strip_loc and pub_gpx_data) else [],
                "elevation_gap_labels": elev_gap_labels if not strip_loc else [],
                "track_gaps": track_gaps if not strip_loc else [],
                "ferries": post_ferries if not strip_loc else [],
                "duration_min": dur_min,
                "duration": fm.get("duration") or minutes_to_duration(dur_min),
                "moving_duration_min": moving_min,
                "elapsed_duration_min": elapsed_min,
                "subtitle": fm.get("subtitle") or "",
                "leg_count": leg_count,
                "hills": hills,
                "gpx": gpx_rel,
                "track_color": track_color,
                "fm_lat": _safe_float(fm.get("lat"), None) if fm.get("lat") is not None else None,
                "fm_lon": _safe_float(fm.get("lon"), None) if fm.get("lon") is not None else None,
                "coords": pub_gpx_data["coords"] if (not strip_loc and pub_gpx_data) else None,
                "coord_segments": pub_gpx_data["coord_segments"] if (not strip_loc and pub_gpx_data) else None,
                "photos": photo_markers,
            }
        )

    # Sort chronologically for cumulative stats
    posts.sort(key=lambda p: (p["date"], p["url"]))

    # 1. Build places index (+ optional online lookup)
    places_index: Dict[str, Dict] = {}
    os_api_key = os.environ.get("OS_API_KEY", "")
    gaz_dirty = False

    def register_place(raw_name: str, post: Dict, role: str):
        nonlocal gaz_dirty
        pslug, display = canon_place(raw_name)
        if pslug not in places_index:
            info = gaz_places.get(pslug, {})
            if args.lookup_gazetteer and not info.get("lat"):
                found = lookup_place_online(display, os_api_key)
                if found:
                    gaz_places[pslug] = {**info, **found}
                    info = gaz_places[pslug]
                    gaz_dirty = True
            places_index[pslug] = {
                "slug": pslug,
                "name": info.get("name", display),
                "lat": info.get("lat"),
                "lon": info.get("lon"),
                "grid_ref": info.get("grid_ref", ""),
                "posts": [],
            }
        if not post["unpublished"]:
            places_index[pslug]["posts"].append(
                {"title": post["title"], "url": post["url"], "date": post["date_ymd"], "role": role, "walks": post["walks"]}
            )

    for p in posts:
        if p["start"]:
            register_place(p["start"], p, "start")
        if p["end"]:
            register_place(p["end"], p, "end")

    if gaz_dirty:
        gaz_path.write_text(yaml.safe_dump({"places": gaz_places}, sort_keys=True, allow_unicode=True), encoding="utf-8")

    # 1b. Emit per-post map JSON (track + photo EXIF GPS markers + start/end place markers)
    active_route_files = set()
    for p in posts:
        place_markers: List[Dict] = []
        if not p["strip_location"]:
            has_track_coords = bool(p["coords"] and len(p["coords"]) >= 1)
            if has_track_coords:
                # Derive start/end coordinates directly from the GPX/FIT track endpoints
                s_lon, s_lat = p["coords"][0][0], p["coords"][0][1]
                e_lon, e_lat = p["coords"][-1][0], p["coords"][-1][1]
                s_slug, s_name = canon_place(p["start"]) if p["start"] else (None, "")
                e_slug, e_name = canon_place(p["end"]) if p["end"] else (None, "")
                same_point = haversine_m(s_lat, s_lon, e_lat, e_lon) <= CIRCULAR_WALK_SAME_POINT_M
                if same_point and (not s_slug or not e_slug or s_slug == e_slug):
                    slug = s_slug or e_slug
                    name = s_name or e_name
                    place_markers.append(
                        {
                            "role": "start_end",
                            "name": name,
                            "slug": slug,
                            "url": f"/places/{slug}/" if slug else None,
                            "lat": round(s_lat, 6),
                            "lon": round(s_lon, 6),
                        }
                    )
                else:
                    place_markers.append(
                        {
                            "role": "start",
                            "name": s_name,
                            "slug": s_slug,
                            "url": f"/places/{s_slug}/" if s_slug else None,
                            "lat": round(s_lat, 6),
                            "lon": round(s_lon, 6),
                        }
                    )
                    place_markers.append(
                        {
                            "role": "end",
                            "name": e_name,
                            "slug": e_slug,
                            "url": f"/places/{e_slug}/" if e_slug else None,
                            "lat": round(e_lat, 6),
                            "lon": round(e_lon, 6),
                        }
                    )
            else:
                start_entry = None
                end_entry = None
                if p["start"]:
                    ss, _ = canon_place(p["start"])
                    pi = places_index.get(ss)
                    if pi and pi.get("lat") is not None and pi.get("lon") is not None:
                        start_entry = pi
                if p["end"]:
                    es, _ = canon_place(p["end"])
                    pi = places_index.get(es)
                    if pi and pi.get("lat") is not None and pi.get("lon") is not None:
                        end_entry = pi
                if start_entry and end_entry and start_entry["slug"] == end_entry["slug"]:
                    place_markers.append(
                        {
                            "role": "start_end",
                            "name": start_entry["name"],
                            "slug": start_entry["slug"],
                            "url": f"/places/{start_entry['slug']}/",
                            "lat": start_entry["lat"],
                            "lon": start_entry["lon"],
                        }
                    )
                else:
                    if start_entry:
                        place_markers.append(
                            {
                                "role": "start",
                                "name": start_entry["name"],
                                "slug": start_entry["slug"],
                                "url": f"/places/{start_entry['slug']}/",
                                "lat": start_entry["lat"],
                                "lon": start_entry["lon"],
                            }
                        )
                    if end_entry:
                        place_markers.append(
                            {
                                "role": "end",
                                "name": end_entry["name"],
                                "slug": end_entry["slug"],
                                "url": f"/places/{end_entry['slug']}/",
                                "lat": end_entry["lat"],
                                "lon": end_entry["lon"],
                            }
                        )

        hill_markers: List[Dict] = []
        if not p["strip_location"] and p["hills"]:
            for hid in p["hills"]:
                h = dobih_hills.get(hid)
                if h and h.get("lat") is not None and h.get("lon") is not None:
                    hill_markers.append(
                        {
                            "id": hid,
                            "name": h["name"],
                            "slug": h["slug"],
                            "url": f"/hills/{h['slug']}/",
                            "metres": h["metres"],
                            "feet": h["feet"],
                            "lat": round(float(h["lat"]), 6),
                            "lon": round(float(h["lon"]), 6),
                        }
                    )

        has_track = bool(p["coord_segments"])
        has_ferries = bool(p.get("ferries"))
        has_photos = bool(p["photos"])
        has_places = bool(place_markers)
        has_hills = bool(hill_markers)
        if has_track or has_ferries or has_photos or has_places or has_hills:
            rkey = p["route_key"]
            gap_note = format_track_gap_note(p.get("track_gaps") or [])
            routes_index[p["url"]] = {
                "route_key": rkey,
                "download_name": p["clean_gpx_name"],
                "photo_count": len(p["photos"]),
                "place_count": len(place_markers),
                "hill_count": len(hill_markers),
                **({"distance_mi": round(p["distance_mi"], 1)} if p["distance_mi"] > 0 else {}),
                **({"distance_km": round(p["distance_km"], 1)} if p["distance_km"] > 0 else {}),
                **({"ascent_m": p["ascent_m"]} if p["ascent_m"] > 0 else {}),
                **({"moving_duration": minutes_to_duration(p["moving_duration_min"])} if p["moving_duration_min"] > 0 else {}),
                **({"elapsed_duration": minutes_to_duration(p["elapsed_duration_min"])} if p["elapsed_duration_min"] > 0 else {}),
                **({"ferry_count": len(p["ferries"])} if has_ferries else {}),
                **({"track_gap_note": gap_note} if gap_note else {}),
            }
            props: Dict = {
                "title": p["title"],
                "url": p["url"],
                "date": p["date_ymd"],
            }
            if p.get("subtitle"):
                props["subtitle"] = str(p["subtitle"]).strip()
            if has_track:
                props.update(
                    {
                        "distance_mi": p["distance_mi"],
                        "distance_km": p["distance_km"],
                        "ascent_m": p["ascent_m"],
                        "descent_m": p["descent_m"],
                        "elevation": p["elevation"],
                        "gpx": p["clean_gpx_name"],
                        "color": p["track_color"],
                    }
                )
                if p.get("elevation_segments"):
                    props["elevation_segments"] = p["elevation_segments"]
                if p.get("elevation_gaps"):
                    props["elevation_gaps"] = p["elevation_gaps"]
                if any(p.get("elevation_gap_labels") or []):
                    props["elevation_gap_labels"] = p["elevation_gap_labels"]
            if has_ferries:
                props["ferries"] = p["ferries"]
            if has_photos:
                props["photos"] = p["photos"]
            if has_places:
                props["places"] = place_markers
            if has_hills:
                props["hills"] = hill_markers
            route_json = {
                "type": "Feature",
                "properties": props,
                "geometry": track_geometry(p["coord_segments"]) if has_track else None,
            }
            active_route_files.add(f"{rkey}.json")
            if p["clean_gpx_name"]:
                active_route_files.add(p["clean_gpx_name"])
            out_rj_path = gen_static / "routes" / f"{rkey}.json"
            new_rj_text = json.dumps(route_json, separators=(",", ":"))
            if args.rebuild_routes or not out_rj_path.exists() or out_rj_path.read_text(encoding="utf-8") != new_rj_text:
                out_rj_path.write_text(new_rj_text, encoding="utf-8")

    # Remove stale route files (e.g. deleted posts or posts newly marked strip_location)
    for old_f in (gen_static / "routes").iterdir():
        if old_f.is_file() and old_f.suffix in (".json", ".gpx") and old_f.name not in active_route_files:
            old_f.unlink()

    # Persist non-public track cache metadata
    track_cache_path.write_text(
        json.dumps({"version": ROUTE_CACHE_VERSION, "routes": new_track_cache}, separators=(",", ":"), ensure_ascii=False),
        encoding="utf-8",
    )

    # 2. Walk chaining + per-walk stats + walk GeoJSON
    trail_ferries = load_trail_ferries(root)
    for tf in trail_ferries:
        fprops = {"kind": "ferry", "title": tf["name"]}
        if tf.get("from"):
            fprops["from"] = tf["from"]
        if tf.get("to"):
            fprops["to"] = tf["to"]
        all_route_features.append(
            {
                "type": "Feature",
                "properties": fprops,
                "geometry": {"type": "LineString", "coordinates": tf["coords"]},
            }
        )
    walks_data: Dict[str, Dict] = {}
    post_walk_nav: Dict[str, Dict[str, Dict]] = collections.defaultdict(dict)  # post_url -> walk_slug -> nav info
    walk_link_index: Dict[str, Dict] = {"starts": {}, "ends": {}}

    posts_by_walk: Dict[str, List[Dict]] = collections.defaultdict(list)
    for p in posts:
        for w in p["walks"]:
            posts_by_walk[w].append(p)

    for walk_name, wposts in sorted(posts_by_walk.items()):
        wslug = slugify(walk_name)
        bucket = make_bucket()
        for p in wposts:
            add_to_bucket(bucket, p)

        stages = [p for p in wposts if p["start"] and p["end"]]
        essays = [p for p in wposts if not (p["start"] and p["end"])]

        by_start: Dict[str, List[Dict]] = collections.defaultdict(list)
        by_end: Dict[str, List[Dict]] = collections.defaultdict(list)
        for s in stages:
            ss, _ = canon_place(s["start"])
            es, _ = canon_place(s["end"])
            by_start[ss].append(s)
            by_end[es].append(s)
            # Global walk-link index (prefer featured walk, then any walk)
            if (featured_walk_slug and wslug == featured_walk_slug) or norm_place(s["start"]) not in walk_link_index["starts"]:
                walk_link_index["starts"][norm_place(s["start"])] = {
                    "place": s["start"],
                    "url": None if s["unpublished"] else s["url"],
                    "unpublished": s["unpublished"],
                }
            if (featured_walk_slug and wslug == featured_walk_slug) or norm_place(s["end"]) not in walk_link_index["ends"]:
                walk_link_index["ends"][norm_place(s["end"])] = {
                    "place": s["end"],
                    "url": None if s["unpublished"] else s["url"],
                    "unpublished": s["unpublished"],
                }

        # Order stages by following start->end chains (without guessing across breaks)
        visited = set()
        ordered_stages = []
        # Heads: stages whose start has no incoming end
        heads = [s for s in stages if canon_place(s["start"])[0] not in by_end]
        for seed in heads + stages:
            if seed["url"] in visited:
                continue
            cur = seed
            while cur and cur["url"] not in visited:
                visited.add(cur["url"])
                ordered_stages.append(cur)
                es, _ = canon_place(cur["end"])
                nxt_candidates = [c for c in by_start.get(es, []) if c["url"] not in visited]
                cur = nxt_candidates[0] if nxt_candidates else None

        total_walk_mi = round(sum(s["distance_mi"] for s in ordered_stages), 2)
        total_walk_km = round(sum(s["distance_km"] for s in ordered_stages), 2)
        # Running totals are tracked both chronologically (total walked up to that stage's date)
        # and geographically along the route chain (route_cum_mi/km).
        chrono_cum_mi: Dict[str, float] = {}
        chrono_cum_km: Dict[str, float] = {}
        chrono_num: Dict[str, int] = {}
        run_mi = 0.0
        run_km = 0.0
        for cidx, cs in enumerate(sorted(ordered_stages, key=lambda x: (x["date"], x["url"])), 1):
            run_mi = round(run_mi + cs["distance_mi"], 2)
            run_km = round(run_km + cs["distance_km"], 2)
            chrono_cum_mi[cs["url"]] = run_mi
            chrono_cum_km[cs["url"]] = run_km
            chrono_num[cs["url"]] = cidx
        route_run_mi = 0.0
        route_run_km = 0.0
        stage_rows = []
        walk_features = []

        for idx, s in enumerate(ordered_stages, 1):
            route_run_mi = round(route_run_mi + s["distance_mi"], 2)
            route_run_km = round(route_run_km + s["distance_km"], 2)
            cum_mi = chrono_cum_mi[s["url"]]
            cum_km = chrono_cum_km[s["url"]]
            ss, sname = canon_place(s["start"])
            es, ename = canon_place(s["end"])

            prev_candidates = [c for c in by_end.get(ss, []) if c["url"] != s["url"]]
            next_candidates = [c for c in by_start.get(es, []) if c["url"] != s["url"]]
            prev_s = prev_candidates[0] if prev_candidates else None
            next_s = next_candidates[0] if next_candidates else None

            nav = {
                "walk_name": walk_name,
                "walk_slug": wslug,
                "completed": wslug in completed_slugs,
                "stage_num": idx,
                "stage_total": len(ordered_stages),
                "cum_mi": cum_mi,
                "cum_km": cum_km,
                "route_cum_mi": route_run_mi,
                "route_cum_km": route_run_km,
                "total_mi": total_walk_mi,
                "total_km": total_walk_km,
                "start_slug": ss,
                "end_slug": es,
                "prev": (
                    {"place": prev_s["start"], "title": prev_s["title"], "url": None if prev_s["unpublished"] else prev_s["url"], "unpublished": prev_s["unpublished"]}
                    if prev_s
                    else None
                ),
                "next": (
                    {"place": next_s["end"], "title": next_s["title"], "url": None if next_s["unpublished"] else next_s["url"], "unpublished": next_s["unpublished"]}
                    if next_s
                    else None
                ),
            }
            post_walk_nav[s["url"]][wslug] = nav

            stage_slug = s["url"].strip("/").split("/")[-1] if s.get("url") else ""
            stage_row = {
                "stage_num": idx,
                "chrono_num": chrono_num[s["url"]],
                "title": s["title"],
                "url": None if s["unpublished"] else s["url"],
                "unpublished": s["unpublished"],
                "date": s["date_ymd"],
                "start": sname,
                "start_slug": ss,
                "end": ename,
                "end_slug": es,
                "distance_mi": s["distance_mi"],
                "distance_km": s["distance_km"],
                "cum_mi": cum_mi,
                "cum_km": cum_km,
                "route_cum_mi": route_run_mi,
                "route_cum_km": route_run_km,
                "ascent_m": s["ascent_m"],
                "duration": s["duration"],
            }
            if stage_slug:
                stage_row["slug"] = stage_slug
            stage_rows.append(stage_row)
            if s["coord_segments"]:
                wf_props = {"title": s["title"], "url": s["url"], "stage": idx, "color": s["track_color"]}
                if s.get("subtitle"):
                    wf_props["subtitle"] = str(s["subtitle"]).strip()
                walk_features.append(
                    {
                        "type": "Feature",
                        "properties": wf_props,
                        "geometry": track_geometry(s["coord_segments"]),
                    }
                )
            for fc in s.get("ferries") or []:
                fprops = {"kind": "ferry", "title": fc["name"], "url": s["url"], "stage": idx, "color": s["track_color"]}
                if fc.get("from"):
                    fprops["from"] = fc["from"]
                if fc.get("to"):
                    fprops["to"] = fc["to"]
                walk_features.append(
                    {
                        "type": "Feature",
                        "properties": fprops,
                        "geometry": {"type": "LineString", "coordinates": fc["coords"]},
                    }
                )

        # Attach trail-level ferries (from data/ferries.yaml or category _index.md)
        trail_ferries_for_walk = [tf for tf in trail_ferries if wslug in tf.get("trails", [])]
        walk_ferry_color, _ = resolve_track_color({}, [walk_name])
        for tf in trail_ferries_for_walk:
            fprops = {"kind": "ferry", "title": tf["name"], "color": walk_ferry_color}
            if tf.get("from"):
                fprops["from"] = tf["from"]
            if tf.get("to"):
                fprops["to"] = tf["to"]
            walk_features.append(
                {
                    "type": "Feature",
                    "properties": fprops,
                    "geometry": {"type": "LineString", "coordinates": tf["coords"]},
                }
            )
            after = tf.get("after_stage")
            if after:
                for sr in stage_rows:
                    if sr.get("slug") == after or sr.get("url", "").strip("/").endswith(f"/{after}"):
                        sr.setdefault("ferries_after", []).append(
                            {
                                "name": tf["name"],
                                "from": tf.get("from") or "",
                                "to": tf.get("to") or "",
                            }
                        )
                        break

        if walk_features:
            (gen_static / "walks" / f"{wslug}.geojson").write_text(
                json.dumps({"type": "FeatureCollection", "features": walk_features}, separators=(",", ":")),
                encoding="utf-8",
            )

        walks_data[wslug] = {
            "name": walk_name,
            "slug": wslug,
            "totals": finalize_bucket(bucket),
            "stage_count": len(stage_rows),
            "out_of_order": any(r["route_cum_mi"] != r["cum_mi"] for r in stage_rows),
            "has_map": bool(walk_features),
            "stages": stage_rows,
            "essays": [{"title": e["title"], "url": e["url"], "date": e["date_ymd"]} for e in essays if not e["unpublished"]],
        }

    # 3. Stats by category, tag, year, overall + running cumulative per post
    overall = make_bucket()
    by_cat = collections.defaultdict(make_bucket)
    by_tag = collections.defaultdict(make_bucket)
    by_year = collections.defaultdict(make_bucket)
    cat_cum: Dict[str, Dict[str, float]] = collections.defaultdict(dict)
    tag_cum: Dict[str, Dict[str, float]] = collections.defaultdict(dict)

    for p in posts:
        add_to_bucket(overall, p)
        if p["year"]:
            add_to_bucket(by_year[p["year"]], p)
        for c in p["categories"]:
            cs = slugify(c)
            add_to_bucket(by_cat[cs], p)
            if p["distance_mi"] > 0:
                cat_cum[cs][p["url"]] = round(by_cat[cs]["distance_mi"], 2)
        for t in p["tags"]:
            ts = slugify(t)
            add_to_bucket(by_tag[ts], p)
            if p["distance_mi"] > 0:
                tag_cum[ts][p["url"]] = round(by_tag[ts]["distance_mi"], 2)

    stats_out = {
        "overall": finalize_bucket(overall),
        "walks": {k: v["totals"] for k, v in walks_data.items()},
        "categories": {k: finalize_bucket(v) for k, v in by_cat.items()},
        "tags": {k: finalize_bucket(v) for k, v in by_tag.items()},
        "years": {k: finalize_bucket(v) for k, v in sorted(by_year.items(), reverse=True)},
        "cat_cum": dict(cat_cum),
        "tag_cum": dict(tag_cum),
    }

    # 4. DoBIH hill-bagging summaries & export CSV
    all_post_hill_dates = {(hid, p["date_ymd"]) for p in posts for hid in p["hills"]}
    pub_post_hill_dates = {(hid, p["date_ymd"]) for p in posts if not p["draft"] for hid in p["hills"]}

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
                {"date": p["date_ymd"], "url": None if p["unpublished"] else p["url"], "title": p["title"], "extra": False}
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
            first = ascents_by_hill[hid][0]
            is_first = (first["url"] == p["url"]) and (first["date"] == p["date_ymd"])
            items.append(
                {
                    "id": hid,
                    "name": h["name"],
                    "slug": h["slug"],
                    "metres": h["metres"],
                    "feet": h["feet"],
                    "classes": h["classes"],
                    "first_ascent": is_first,
                }
            )
        post_hills_out[p["url"]] = items

    # Chronological bag numbers per tracked hill list (issue #133): each list's bagged hills
    # are numbered 1..N in order of first ascent (date, then in-walk order). Only first
    # ascents get numbers; totals are the list's DoBIH membership size.
    fa_keys = first_ascent_keys(counted_extra_ascents, [(p["date_ymd"], p["hills"]) for p in posts])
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

    # Write hill-bagging.co.uk import CSV
    with (exports_dir / "hill-bagging.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        for hid, ascs in sorted(ascents_by_hill.items()):
            for a in ascs:
                w.writerow([hid, a["date"], a["title"]])

    # 5. Multi-level taxonomy tree (data/taxonomy_tree.yaml -> data/generated/taxonomy_tree.json)
    tree_cfg_path = root / "data" / "taxonomy_tree.yaml"
    tree_cfg = yaml.safe_load(tree_cfg_path.read_text(encoding="utf-8")) if tree_cfg_path.exists() else {}

    def build_tax_tree(tax_name: str, field_name: str) -> Dict:
        direct_posts: Dict[str, List[Dict]] = collections.defaultdict(list)
        term_display: Dict[str, str] = {}
        for p in posts:
            for term in p[field_name]:
                s = slugify(term)
                direct_posts[s].append(p)
                term_display.setdefault(s, term)

        nodes_out: Dict[str, Dict] = {}
        placed_slugs = set()

        def walk_node(raw_node: Dict, ancestors: List[Dict], depth: int) -> Tuple[Optional[Dict], List[Dict]]:
            name = raw_node["name"]
            s = slugify(name)
            placed_slugs.add(s)
            url = f"/{tax_name}/{s}/"
            bc = ancestors + [{"name": name, "slug": s, "url": url}]

            child_nodes = []
            desc_posts_by_url: Dict[str, Dict] = {}
            for p in direct_posts.get(s, []):
                desc_posts_by_url[p["url"]] = p

            for ch in raw_node.get("children") or []:
                cnode, cposts = walk_node(ch, bc, depth + 1)
                if cnode is not None:
                    child_nodes.append(cnode)
                    for cp in cposts:
                        desc_posts_by_url[cp["url"]] = cp

            all_p = sorted(desc_posts_by_url.values(), key=lambda x: (x["date"], x["url"]), reverse=True)
            if not all_p and not child_nodes:
                return None, []

            b = make_bucket()
            for p in all_p:
                add_to_bucket(b, p)
            totals = finalize_bucket(b)
            has_direct = bool(direct_posts.get(s))
            node_summary = {
                "name": name,
                "slug": s,
                "url": url,
                "depth": depth,
                "has_direct": has_direct,
                "is_group_only": (not has_direct) and bool(child_nodes),
                "totals": totals,
                "children": child_nodes,
            }
            nodes_out[s] = {
                "name": name,
                "slug": s,
                "url": url,
                "breadcrumbs": bc,
                "has_direct": has_direct,
                "is_group_only": (not has_direct) and bool(child_nodes),
                "totals": totals,
                "children": [
                    {"name": c["name"], "slug": c["slug"], "url": c["url"], "totals": c["totals"]}
                    for c in child_nodes
                ],
                "posts": [
                    {
                        "title": p["title"],
                        "url": p["url"],
                        "date": p["date_ymd"],
                        "distance_mi": p["distance_mi"],
                        "ascent_m": p["ascent_m"],
                    }
                    for p in all_p
                    if not p["unpublished"]
                ],
            }
            return node_summary, all_p

        root_list = []
        for top in (tree_cfg or {}).get(tax_name) or []:
            node, _ = walk_node(top, [], 0)
            if node is not None:
                root_list.append(node)

        # Append any term used in posts that wasn't listed in data/taxonomy_tree.yaml
        for s in sorted(direct_posts.keys()):
            if s not in placed_slugs:
                node, _ = walk_node({"name": term_display[s]}, [], 0)
                if node is not None:
                    root_list.append(node)

        group_only = [
            {"slug": s, "name": n["name"]}
            for s, n in nodes_out.items()
            if n["is_group_only"]
        ]
        term_overrides = []
        for s, n in nodes_out.items():
            if n["has_direct"] and any(ch in n["name"] for ch in ("&", "/")):
                raw_path = unicodedata.normalize("NFKD", n["name"]).encode("ascii", "ignore").decode("ascii").lower().strip()
                raw_path = re.sub(r"['’]", "", raw_path)
                raw_path = re.sub(r"\s+", "-", raw_path)
                term_overrides.append({"raw_path": raw_path, "name": n["name"], "url": n["url"]})
        return {"tree": root_list, "nodes": nodes_out, "group_only": group_only, "term_overrides": term_overrides}

    taxonomy_tree_out = {
        "walks": build_tax_tree("walks", "walks"),
        "categories": build_tax_tree("categories", "categories"),
    }

    # Write all generated JSON data files
    (gen_data / "taxonomy_tree.json").write_text(
        json.dumps(taxonomy_tree_out, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (gen_data / "walks.json").write_text(
        json.dumps({"walks": walks_data, "post_nav": dict(post_walk_nav), "walk_links": walk_link_index}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (gen_data / "routes.json").write_text(json.dumps(routes_index, indent=2, ensure_ascii=False), encoding="utf-8")
    stripped_images_detail.sort(key=lambda x: (x["date"], x["post_url"], x["file"]), reverse=True)
    location_warnings.sort(key=lambda x: (x["distance_m"], x["date"], x["post_url"], x["file"]))
    track_privacy_events.sort(
        key=lambda x: (0 if x["action"] == "warn" else 1, x["date"], x["post_url"], x["file"]),
        reverse=False,
    )
    zones_summary = [
        {
            "label": z["label"],
            "postcode": z["postcode"],
            "strip_radius_m": int(round(z["strip_radius_m"])),
            "warn_radius_m": int(round(z["warn_radius_m"])),
            "track_policy": z["track_policy"],
        }
        for z in exclusion_zones
    ]
    (gen_data / "strip_location.json").write_text(
        json.dumps(
            {
                "posts": sorted(strip_location_posts),
                "images": sorted(set(strip_location_images)),
                "details": stripped_images_detail,
                "warnings": location_warnings,
                "tracks": track_privacy_events,
                "zones": zones_summary,
                "photo_map_count": len(all_photo_markers),
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    all_photos_path = gen_static / "all_photos.json"
    if args.staging:
        all_photos_zones = [
            {
                "label": z["label"],
                "postcode": z["postcode"],
                "lat": z["lat"],
                "lon": z["lon"],
                "strip_radius_m": int(round(z["strip_radius_m"])),
                "warn_radius_m": int(round(z["warn_radius_m"])),
            }
            for z in exclusion_zones
        ]
        all_photos_path.write_text(
            json.dumps(
                {"photos": all_photo_markers, "zones": all_photos_zones},
                separators=(",", ":"),
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    elif all_photos_path.exists():
        all_photos_path.unlink()
    (gen_data / "stats.json").write_text(json.dumps(stats_out, indent=2, ensure_ascii=False), encoding="utf-8")
    (gen_data / "places.json").write_text(json.dumps({"places": places_index}, indent=2, ensure_ascii=False), encoding="utf-8")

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
    dobih_ver_file = root / "data" / "dobih" / "VERSION"
    dobih_version = dobih_ver_file.read_text(encoding="utf-8").strip() if dobih_ver_file.exists() else ""
    (gen_data / "hills.json").write_text(
        json.dumps(
            {
                "dobih_loaded": bool(dobih_hills),
                "dobih_version": dobih_version,
                "lists": lists_out,
                "bagged": bagged_hills_detail,
                "post_hills": post_hills_out,
                "post_counts": post_counts_out,
                "total_bagged_unique": len(ascents_by_hill),
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (gen_static / "all_routes.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": all_route_features}, separators=(",", ":")),
        encoding="utf-8",
    )

    # 5b. Year, Month, and Day calendar archives (data/generated/archives.json)
    now_utc = datetime.now(timezone.utc)

    def _is_future_post(date_str: str) -> bool:
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt > now_utc
        except Exception:
            return False

    archive_posts = [
        p
        for p in posts
        if not p["unpublished"]
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p["date_ymd"])
        and (args.staging or not _is_future_post(p["date"]))
    ]

    posts_by_day: Dict[str, List[Dict]] = collections.defaultdict(list)
    posts_by_month: Dict[str, List[Dict]] = collections.defaultdict(list)
    posts_by_year: Dict[str, List[Dict]] = collections.defaultdict(list)
    for p in archive_posts:
        ymd = p["date_ymd"]
        ym = ymd[:7]
        yr = ymd[:4]
        posts_by_day[ymd].append(p)
        posts_by_month[ym].append(p)
        posts_by_year[yr].append(p)

    sorted_days = sorted(posts_by_day.keys())
    sorted_months = sorted(posts_by_month.keys())
    sorted_years = sorted(posts_by_year.keys())

    cal = calendar.Calendar(firstweekday=6)  # Sunday-first, matching old MT calendar

    def _build_month_weeks(y_int: int, m_int: int) -> List[List[Dict]]:
        weeks = []
        for week in cal.monthdayscalendar(y_int, m_int):
            row = []
            for d_int in week:
                if d_int == 0:
                    row.append({"day": 0, "url": "", "count": 0})
                else:
                    ymd = f"{y_int:04d}-{m_int:02d}-{d_int:02d}"
                    cnt = len(posts_by_day.get(ymd, ()))
                    row.append(
                        {
                            "day": d_int,
                            "url": f"/{y_int:04d}/{m_int:02d}/{d_int:02d}/" if cnt else "",
                            "count": cnt,
                        }
                    )
            weeks.append(row)
        return weeks

    def _fmt_day_short(ymd: str) -> str:
        d_obj = dt_date.fromisoformat(ymd)
        return f"{d_obj.day} {calendar.month_abbr[d_obj.month]} {d_obj.year}"

    def _fmt_day_long(ymd: str) -> str:
        d_obj = dt_date.fromisoformat(ymd)
        return f"{calendar.day_name[d_obj.weekday()]}, {d_obj.day} {calendar.month_name[d_obj.month]} {d_obj.year}"

    days_out: Dict[str, Dict] = {}
    for idx, ymd in enumerate(sorted_days):
        y_int, m_int, d_int = int(ymd[:4]), int(ymd[5:7]), int(ymd[8:10])
        prev_k = sorted_days[idx - 1] if idx > 0 else None
        next_k = sorted_days[idx + 1] if idx + 1 < len(sorted_days) else None
        days_out[ymd] = {
            "key": ymd,
            "year": y_int,
            "month": m_int,
            "day": d_int,
            "title": _fmt_day_long(ymd),
            "url": f"/{y_int:04d}/{m_int:02d}/{d_int:02d}/",
            "month_url": f"/{y_int:04d}/{m_int:02d}/",
            "month_label": f"{calendar.month_name[m_int]} {y_int}",
            "year_url": f"/{y_int:04d}/",
            "prev_url": f"/{prev_k[:4]}/{prev_k[5:7]}/{prev_k[8:10]}/" if prev_k else "",
            "prev_label": _fmt_day_short(prev_k) if prev_k else "",
            "next_url": f"/{next_k[:4]}/{next_k[5:7]}/{next_k[8:10]}/" if next_k else "",
            "next_label": _fmt_day_short(next_k) if next_k else "",
            "posts": [p["rel_path"] for p in posts_by_day[ymd]],
        }

    months_out: Dict[str, Dict] = {}
    for idx, ym in enumerate(sorted_months):
        y_int, m_int = int(ym[:4]), int(ym[5:7])
        prev_k = sorted_months[idx - 1] if idx > 0 else None
        next_k = sorted_months[idx + 1] if idx + 1 < len(sorted_months) else None
        months_out[ym] = {
            "key": ym,
            "year": y_int,
            "month": m_int,
            "name": calendar.month_name[m_int],
            "title": f"{calendar.month_name[m_int]} {y_int}",
            "url": f"/{y_int:04d}/{m_int:02d}/",
            "year_url": f"/{y_int:04d}/",
            "post_count": len(posts_by_month[ym]),
            "prev_url": f"/{prev_k[:4]}/{prev_k[5:7]}/" if prev_k else "",
            "prev_label": f"{calendar.month_name[int(prev_k[5:7])]} {int(prev_k[:4])}" if prev_k else "",
            "next_url": f"/{next_k[:4]}/{next_k[5:7]}/" if next_k else "",
            "next_label": f"{calendar.month_name[int(next_k[5:7])]} {int(next_k[:4])}" if next_k else "",
            "weeks": _build_month_weeks(y_int, m_int),
            "posts": [p["rel_path"] for p in posts_by_month[ym]],
        }

    years_out: Dict[str, Dict] = {}
    for idx, yr in enumerate(sorted_years):
        y_int = int(yr)
        prev_k = sorted_years[idx - 1] if idx > 0 else None
        next_k = sorted_years[idx + 1] if idx + 1 < len(sorted_years) else None
        year_months = []
        for m_int in range(1, 13):
            ym = f"{y_int:04d}-{m_int:02d}"
            m_cnt = len(posts_by_month.get(ym, ()))
            year_months.append(
                {
                    "month": m_int,
                    "name": calendar.month_name[m_int],
                    "url": f"/{y_int:04d}/{m_int:02d}/" if m_cnt else "",
                    "post_count": m_cnt,
                    "weeks": _build_month_weeks(y_int, m_int),
                }
            )
        day_cnt = sum(1 for d in sorted_days if d.startswith(yr + "-"))
        years_out[yr] = {
            "key": yr,
            "year": y_int,
            "url": f"/{yr}/",
            "post_count": len(posts_by_year[yr]),
            "day_count": day_cnt,
            "prev_url": f"/{prev_k}/" if prev_k else "",
            "prev_label": prev_k or "",
            "next_url": f"/{next_k}/" if next_k else "",
            "next_label": next_k or "",
            "months": year_months,
        }

    (gen_data / "archives.json").write_text(
        json.dumps(
            {
                "years_desc": list(reversed(sorted_years)),
                "years": years_out,
                "months": months_out,
                "days": days_out,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 6. Staging maintenance audit (software updates, data updates, unpublished walks)
    lint_summary: Optional[Dict] = None
    if args.staging:
        def _http_get_text(url: str, headers: Optional[Dict[str, str]] = None) -> Optional[str]:
            try:
                req = urllib.request.Request(url, headers=headers or {"User-Agent": "pab-blog-maintenance/1.0"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except Exception:
                return None

        def _gh_latest_release(repo: str) -> Optional[str]:
            hdrs = {"User-Agent": "pab-blog-maintenance/1.0", "Accept": "application/vnd.github+json"}
            tok = os.environ.get("GITHUB_TOKEN") or ""
            if tok:
                hdrs["Authorization"] = f"Bearer {tok}"
            raw = _http_get_text(f"https://api.github.com/repos/{repo}/releases/latest", hdrs)
            if not raw:
                return None
            try:
                return json.loads(raw).get("tag_name")
            except Exception:
                return None

        def _norm_ver(v: Optional[str]) -> str:
            return re.sub(r"^[vV]", "", (v or "").strip())

        def _ver_tuple(v: str) -> Tuple[int, ...]:
            return tuple(int(x) for x in re.findall(r"\d+", v))

        deploy_yml = (root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8") if (root / ".github" / "workflows" / "deploy.yml").exists() else ""
        baseof_path = root / "layouts" / "_default" / "baseof.html"
        if not baseof_path.exists():
            baseof_path = theme_root / "layouts" / "_default" / "baseof.html"
        baseof_html = baseof_path.read_text(encoding="utf-8") if baseof_path.exists() else ""

        m_hugo = re.search(r'hugo-version:\s*"([^"]+)"', deploy_yml)
        cur_hugo = m_hugo.group(1) if m_hugo else ""
        m_leaf = re.search(r"leaflet@([0-9.]+)/", baseof_html)
        cur_leaf = m_leaf.group(1) if m_leaf else ""
        m_chk = re.search(r"actions/checkout@[0-9a-f]+\s*#\s*(v[0-9.]+)", deploy_yml)
        cur_chk = m_chk.group(1) if m_chk else ""
        m_py_act = re.search(r"actions/setup-python@[0-9a-f]+\s*#\s*(v[0-9.]+)", deploy_yml)
        cur_py_act = m_py_act.group(1) if m_py_act else ""
        m_hugo_act = re.search(r"peaceiris/actions-hugo@[0-9a-f]+\s*#\s*(v[0-9.]+)", deploy_yml)
        cur_hugo_act = m_hugo_act.group(1) if m_hugo_act else ""

        sw_specs = [
            ("Hugo", cur_hugo, "gohugoio/hugo", "https://github.com/gohugoio/hugo/releases"),
            ("Leaflet", cur_leaf, "Leaflet/Leaflet", "https://leafletjs.com/download.html"),
            ("actions/checkout", cur_chk, "actions/checkout", "https://github.com/actions/checkout/releases"),
            ("actions/setup-python", cur_py_act, "actions/setup-python", "https://github.com/actions/setup-python/releases"),
            ("peaceiris/actions-hugo", cur_hugo_act, "peaceiris/actions-hugo", "https://github.com/peaceiris/actions-hugo/releases"),
        ]
        software_items = []
        sw_updates = 0
        for name, cur, gh_repo, url in sw_specs:
            latest = _gh_latest_release(gh_repo)
            status = "unknown"
            update_avail = False
            if cur and latest:
                c_t, l_t = _ver_tuple(_norm_ver(cur)), _ver_tuple(_norm_ver(latest))
                # For major-only pins like "v3", compare only as many segments as pinned
                cmp_len = min(len(c_t), len(l_t))
                if cmp_len and l_t[:cmp_len] > c_t[:cmp_len]:
                    status = "update"
                    update_avail = True
                    sw_updates += 1
                else:
                    status = "current"
            software_items.append({
                "name": name,
                "current": cur or "—",
                "latest": latest or "Unable to check",
                "status": status,
                "update_available": update_avail,
                "url": url,
            })

        # Check DoBIH latest version from hill-bagging.co.uk/dobih/downloads (best-effort)
        def _extract_dobih_version(html_text: str) -> Optional[str]:
            if not html_text:
                return None
            plain = re.sub(r"<[^>]+>", " ", html_text)
            plain = re.sub(r"\s+", " ", plain)
            m = re.search(r"current\s+version\b[^0-9]{0,40}\bv?(\d+\.\d+(?:\.\d+)?)\b", plain, re.I)
            if m:
                return m.group(1)
            m = re.search(r"\b(?:DoBIH|version)\s+v?(\d+\.\d+(?:\.\d+)?)\b", plain, re.I)
            if m:
                return m.group(1)
            return None

        dobih_latest = None
        for dobih_url in (
            "https://www.hill-bagging.co.uk/dobih/downloads",
            "https://www.hills-database.co.uk/downloads.html",
        ):
            dobih_html = _http_get_text(dobih_url)
            dobih_latest = _extract_dobih_version(dobih_html or "")
            if dobih_latest:
                break

        dobih_update = bool(dobih_version and dobih_latest and _ver_tuple(dobih_latest) > _ver_tuple(dobih_version))
        uncached_places = sum(1 for p in places_index.values() if p.get("lat") is None)
        data_items = [
            {
                "name": "Database of British & Irish Hills (DoBIH)",
                "current": f"v{dobih_version}" if dobih_version else "Not installed",
                "latest": f"v{dobih_latest}" if dobih_latest else "Check hill-bagging.co.uk",
                "status": "update" if dobih_update else ("current" if dobih_version and dobih_latest else "unknown"),
                "update_available": dobih_update,
                "notes": f"{len(dobih_hills):,} hills loaded; upgrade via tools/dobih-upgrade.py",
                "url": "https://www.hill-bagging.co.uk/dobih/downloads",
            },
            {
                "name": "Gazetteer cache (data/gazetteer.yaml)",
                "current": f"{len(places_index) - uncached_places:,} / {len(places_index):,} places geocoded",
                "latest": f"{len(places_index):,} places",
                "status": "update" if uncached_places > 0 else "current",
                "update_available": uncached_places > 0,
                "notes": f"{uncached_places:,} place(s) missing coordinates — run tools/prebuild.py --lookup-gazetteer" if uncached_places else "All walk places have cached coordinates",
                "url": "",
            },
            {
                "name": "Extra ascents (data/ascents_extra.yaml)",
                "current": f"{len(extra_ascents_cfg.get('ascents') or []):,} pre-blog ascents",
                "latest": "Manual",
                "status": "current",
                "update_available": False,
                "notes": "Hills bagged before the blog or without a walk post",
                "url": "",
            },
        ]
        data_updates = sum(1 for d in data_items if d["update_available"])

        unpublished_posts = [
            {
                "title": p["title"],
                "date": p["date_ymd"],
                "rel_path": p["rel_path"],
                "categories": p["categories"],
                "distance_mi": p["distance_mi"],
            }
            for p in reversed(posts)
            if p["unpublished"]
        ]
        missing_subtitle_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        missing_track_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        missing_walk_data_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        unknown_category_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        distance_discrepancies.sort(key=lambda x: (x["date"], x["abs_diff_mi"]), reverse=True)

        dobih_near_misses = []
        for entry in near_miss_report:
            for nm in entry["near_misses"]:
                if nm["reason"] == "elevation":
                    ele_str = f"{nm['track_ele_m']:.0f} m" if nm.get("track_ele_m") is not None else "?"
                    details = f"Elevation mismatch (track {ele_str} vs hill {nm['metres']:.0f} m)"
                else:
                    details = "25–100 m from summit"
                dobih_near_misses.append(
                    {
                        "date": entry["date"],
                        "post_title": entry["title"],
                        "post_url": entry["url"],
                        "rel_path": entry["rel_path"],
                        "hill_id": nm["id"],
                        "hill_name": nm["name"],
                        "metres": nm["metres"],
                        "classes": nm.get("classes") or [],
                        "dist_m": nm["dist_m"],
                        "reason": nm["reason"],
                        "track_ele_m": nm.get("track_ele_m"),
                        "details": details,
                    }
                )
        dobih_near_misses.sort(key=lambda x: (x["date"], -x["dist_m"]), reverse=True)

        # Broken internal links audit (staging-only)
        valid_paths: set = {
            "/", "/index.xml", "/sitemap.xml", "/robots.txt", "/sidebar.html",
            "/posts/", "/walks/", "/hills/", "/places/", "/map/", "/stats/",
            "/search/", "/archives/", "/categories/", "/tags/",
            "/maintenance/software/", "/maintenance/data/", "/maintenance/drafts/",
            "/maintenance/future/", "/maintenance/unpublished/", "/maintenance/uncategorised/",
            "/maintenance/missing-subtitles/", "/maintenance/missing-tracks/",
            "/maintenance/missing-walk-data/", "/maintenance/distance-discrepancies/",
            "/maintenance/near-misses/", "/maintenance/photo-map/", "/maintenance/broken-links/",
            "/maintenance/lint/",
        }

        def _add_valid(path_str: str) -> None:
            if not path_str:
                return
            p_norm = "/" + path_str.strip().lstrip("/")
            p_low = p_norm.lower()
            valid_paths.add(p_low)
            if p_low.endswith("/") and len(p_low) > 1:
                valid_paths.add(p_low[:-1])
            elif not p_low.endswith("/") and "." not in p_low.rsplit("/", 1)[-1]:
                valid_paths.add(p_low + "/")

        # Register post URLs, aliases, bundle files, and relref targets
        post_bundle_files: Dict[str, set] = {}
        relref_targets: set = set()
        for p in posts:
            _add_valid(p["url"])
            rel_p = p["rel_path"].strip("/")
            relref_targets.add(rel_p.lower())
            relref_targets.add(f"/{rel_p}".lower())
            relref_targets.add(f"{rel_p}/index.md".lower())
            relref_targets.add(f"/{rel_p}/index.md".lower())
            slug_part = p["url"].strip("/").split("/")[-1].lower()
            if slug_part:
                relref_targets.add(slug_part)
            bdir = root / "content" / p["rel_path"]
            bfiles: set = set()
            if bdir.is_dir():
                for bf in bdir.iterdir():
                    if bf.is_file():
                        bfiles.add(bf.name.lower())
                        _add_valid(f"{p['url'].rstrip('/')}/{bf.name}")
            post_bundle_files[p["url"]] = bfiles
            for c in p.get("categories") or []:
                cs = slugify(str(c))
                _add_valid(f"/categories/{cs}/")
                _add_valid(f"/categories/{cs}/index.xml")
            for t in p.get("tags") or []:
                ts = slugify(str(t))
                _add_valid(f"/tags/{ts}/")
                _add_valid(f"/tags/{ts}/index.xml")
            if p.get("date_ymd") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p["date_ymd"]):
                yy, mm, dd = p["date_ymd"].split("-")
                _add_valid(f"/{yy}/")
                _add_valid(f"/{yy}/{mm}/")
                _add_valid(f"/{yy}/{mm}/{dd}/")

        for cs in known_category_slugs:
            _add_valid(f"/categories/{cs}/")
            _add_valid(f"/categories/{cs}/index.xml")
        for pslug in places_index:
            _add_valid(f"/places/{pslug}/")
        for h in dobih_hills.values():
            if h.get("slug"):
                _add_valid(f"/hills/{h['slug']}/")
        for lslug in lists_out:
            _add_valid(f"/hills/{lslug}/")

        # Register standalone content pages & aliases (including posts' aliases)
        content_root = root / "content"
        if content_root.is_dir():
            for md_f in content_root.rglob("*.md"):
                try:
                    fm_c, _ = read_front_matter(md_f)
                except Exception:
                    continue
                for al in (fm_c.get("aliases") or []):
                    if isinstance(al, str) and al.strip():
                        _add_valid(al)
                if fm_c.get("url"):
                    _add_valid(str(fm_c["url"]))
                rel_md = md_f.relative_to(content_root).as_posix()
                if not rel_md.startswith("posts/"):
                    stem_path = rel_md[:-len("/_index.md")] if rel_md.endswith("/_index.md") else (
                        rel_md[:-len("/index.md")] if rel_md.endswith("/index.md") else (
                            "" if rel_md == "_index.md" else rel_md[:-3]
                        )
                    )
                    if stem_path:
                        _add_valid(f"/{stem_path}/")
                        relref_targets.add(stem_path.lower())
                        relref_targets.add(f"/{stem_path}".lower())
                        relref_targets.add(rel_md.lower())
                        relref_targets.add(f"/{rel_md}".lower())

        # Register static files (site static/ and theme static/)
        for st_dir in (root / "static", Path(__file__).resolve().parent.parent / "static"):
            if st_dir.is_dir():
                for sf in st_dir.rglob("*"):
                    if sf.is_file():
                        _add_valid("/" + sf.relative_to(st_dir).as_posix())

        _FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
        _INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
        _RELREF_RE = re.compile(r"\{\{[<%]\s*(relref|ref)\s+[\"']([^\"']+)[\"']\s*[>%]\}\}")
        _MD_LINK_RE = re.compile(r"(!?)\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
        _HTML_LINK_RE = re.compile(r"<(a|img)\b[^>]*?\b(href|src)\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)

        def _is_external_or_skip(raw_u: str) -> bool:
            u = raw_u.strip()
            if not u or u.startswith("#") or u.startswith("//") or "{{" in u:
                return True
            low = u.lower()
            return low.startswith(("http://", "https://", "mailto:", "tel:", "javascript:", "data:"))

        _file_lines_cache: Dict[str, List[str]] = {}

        def _get_file_lines(md_path: Path) -> List[str]:
            key = str(md_path)
            if key not in _file_lines_cache:
                try:
                    _file_lines_cache[key] = md_path.read_text(encoding="utf-8", errors="replace").splitlines()
                except Exception:
                    _file_lines_cache[key] = []
            return _file_lines_cache[key]

        def _fm_end_line(lines: List[str]) -> int:
            """Return 1-based line number of closing YAML front matter delimiter `---`, or 0."""
            if not lines or lines[0].strip() != "---":
                return 0
            for idx in range(1, len(lines)):
                if lines[idx].strip() == "---":
                    return idx + 1
            return 0

        def _clip_line_around(text: str, hl: Optional[List[int]], max_len: int = LINT_EXCERPT_MAX_LEN) -> Tuple[str, Optional[List[int]]]:
            if len(text) <= max_len:
                return text, hl
            if hl and len(hl) == 2:
                s, e = hl
                win_start = max(0, s - 45)
                win_end = min(len(text), max(e + 45, win_start + max_len))
                if win_end - win_start < max_len:
                    win_start = max(0, win_end - max_len)
                prefix = "…" if win_start > 0 else ""
                suffix = "…" if win_end < len(text) else ""
                clipped = prefix + text[win_start:win_end] + suffix
                shift = len(prefix) - win_start
                return clipped, [max(0, s + shift), min(len(clipped), e + shift)]
            return text[: max_len - 1] + "…", None

        def _build_source_context(
            rel_path_str: str,
            *,
            line_num: Optional[int] = None,
            match_text: Optional[str] = None,
            frontmatter_keys: Optional[List[str]] = None,
            search_in_fm_only: bool = False,
            context_lines: int = 2,
            hint: Optional[str] = None,
        ) -> Optional[Dict]:
            md_path = root / "content" / rel_path_str / "index.md"
            lines = _get_file_lines(md_path)
            if not lines:
                return None
            rel_file = f"content/{rel_path_str}/index.md"
            fm_end = _fm_end_line(lines)
            target_line: Optional[int] = line_num
            hl_span: Optional[List[int]] = None

            if target_line is not None and 1 <= target_line <= len(lines):
                if match_text:
                    pos = lines[target_line - 1].find(match_text)
                    if pos >= 0:
                        hl_span = [pos, pos + len(match_text)]
            elif match_text:
                limit = fm_end if (search_in_fm_only and fm_end > 0) else len(lines)
                for idx in range(limit):
                    pos = lines[idx].find(match_text)
                    if pos >= 0:
                        target_line = idx + 1
                        hl_span = [pos, pos + len(match_text)]
                        break

            if target_line is None and frontmatter_keys and fm_end > 1:
                for key in frontmatter_keys:
                    pat = re.compile(rf"^(\s*{re.escape(key)}\s*:)(.*)$")
                    for idx in range(1, fm_end - 1):
                        m = pat.match(lines[idx])
                        if m:
                            target_line = idx + 1
                            val_part = m.group(2).strip()
                            if val_part:
                                vpos = lines[idx].find(val_part, len(m.group(1)))
                                hl_span = [vpos, vpos + len(val_part)]
                            else:
                                hl_span = [0, len(lines[idx])]
                            break
                    if target_line is not None:
                        break

            if target_line is None:
                target_line = fm_end if fm_end > 0 else 1
                ln_txt = lines[target_line - 1]
                hl_span = [0, len(ln_txt)] if ln_txt else None

            if hl_span is None:
                ln_txt = lines[target_line - 1]
                stripped = ln_txt.strip()
                if stripped:
                    p0 = ln_txt.find(stripped)
                    hl_span = [p0, p0 + len(stripped)]

            lo = max(1, target_line - context_lines)
            hi = min(len(lines), target_line + context_lines)
            excerpt: List[Dict] = []
            for ln in range(lo, hi + 1):
                raw_t = lines[ln - 1]
                if ln == target_line:
                    t_clipped, hl_clipped = _clip_line_around(raw_t, hl_span)
                    row: Dict = {"n": ln, "t": t_clipped}
                    if hl_clipped:
                        row["hl"] = hl_clipped
                    excerpt.append(row)
                else:
                    t_clipped, _ = _clip_line_around(raw_t, None)
                    excerpt.append({"n": ln, "t": t_clipped})

            ctx: Dict = {"file": rel_file, "line": target_line, "lines": excerpt}
            if hint:
                ctx["hint"] = hint
            return ctx

        def _blank_preserve_newlines(m: re.Match) -> str:
            return re.sub(r"[^\n]", " ", m.group(0))

        broken_links: List[Dict] = []
        seen_broken: set = set()

        for p in posts:
            if p["unpublished"]:
                continue
            md_path = root / "content" / p["rel_path"] / "index.md"
            if not md_path.is_file():
                continue
            try:
                fm_p, body_p = read_front_matter(md_path)
            except Exception:
                continue
            if should_ignore_maintenance(fm_p, "broken-links"):
                continue

            raw_lines = _get_file_lines(md_path)
            fm_end_ln = _fm_end_line(raw_lines)
            # Determine exact 1-based line number where body_p begins in index.md
            raw_full = "\n".join(raw_lines)
            body_start_line = fm_end_ln + 1 if fm_end_ln > 0 else 1
            if body_p and fm_end_ln > 0:
                after_fm_idx = sum(len(raw_lines[i]) + 1 for i in range(fm_end_ln))
                b_pos = raw_full.find(body_p[:60], after_fm_idx)
                if b_pos >= 0:
                    body_start_line = raw_full.count("\n", 0, b_pos) + 1

            cleaned = _INLINE_CODE_RE.sub(_blank_preserve_newlines, _FENCE_RE.sub(_blank_preserve_newlines, body_p or ""))
            bfiles = post_bundle_files.get(p["url"], set())

            def _record_broken(kind: str, target: str, match_offset: int) -> None:
                key = (p["url"], target)
                if key in seen_broken:
                    return
                seen_broken.add(key)
                ln_num = body_start_line + cleaned.count("\n", 0, match_offset)
                src = _build_source_context(
                    p["rel_path"],
                    line_num=ln_num,
                    match_text=target,
                    hint=f"Broken {kind}: {target}",
                )
                entry: Dict = {
                    "date": p["date_ymd"],
                    "post_title": p["title"],
                    "post_url": p["url"],
                    "rel_path": p["rel_path"],
                    "kind": kind,
                    "target": target,
                }
                if src:
                    entry["source"] = src
                broken_links.append(entry)

            # 1. Hugo relref / ref shortcodes
            for m in _RELREF_RE.finditer(cleaned):
                raw_t = m.group(2).strip()
                t_no_frag = raw_t.split("#", 1)[0].split("?", 1)[0].strip()
                if not t_no_frag:
                    continue
                t_low = urllib.parse.unquote(t_no_frag).strip("/").lower()
                if (
                    t_low not in relref_targets
                    and f"/{t_low}" not in relref_targets
                    and f"posts/{t_low}" not in relref_targets
                ):
                    _record_broken("relref", raw_t, m.start(2))

            # 2. Markdown links & images
            candidates: List[Tuple[str, str, int]] = []
            for m in _MD_LINK_RE.finditer(cleaned):
                kind = "image" if m.group(1) == "!" else "link"
                candidates.append((kind, m.group(2).strip(), m.start(2)))

            # 3. HTML <a href> & <img src>
            for m in _HTML_LINK_RE.finditer(cleaned):
                kind = "image" if m.group(1).lower() == "img" else "link"
                candidates.append((kind, m.group(3).strip(), m.start(3)))

            for kind, raw_u, offset in candidates:
                if _is_external_or_skip(raw_u):
                    continue
                u_clean = urllib.parse.unquote(raw_u.split("#", 1)[0].split("?", 1)[0].strip())
                if not u_clean:
                    continue
                if u_clean.startswith("/"):
                    if u_clean.lower() not in valid_paths:
                        _record_broken(kind, raw_u, offset)
                else:
                    # Relative to page bundle or post URL
                    rel_norm = u_clean[2:] if u_clean.startswith("./") else u_clean
                    if rel_norm.lower() in bfiles:
                        continue
                    joined = urllib.parse.urljoin(p["url"].rstrip("/") + "/", u_clean)
                    if joined.lower() not in valid_paths:
                        _record_broken(kind, raw_u, offset)

        broken_links.sort(key=lambda x: (x["date"], x["post_url"], x["target"]), reverse=True)

        # Attach source context excerpts to all other staging maintenance lists
        for item in distance_discrepancies:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["distance_mi", "distance_km", "walk_legs"],
                hint=f"Front matter {item['front_matter_mi']:.2f} mi vs track {item['track_mi']:.2f} mi",
            )
            if src:
                item["source"] = src

        for item in missing_subtitle_posts:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["subtitle", "walk_legs", "title"],
                hint=item.get("note") or "Missing subtitle",
            )
            if src:
                item["source"] = src

        for item in missing_track_posts:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["categories", "title"],
                hint="No .gpx or .fit track file in page bundle",
            )
            if src:
                item["source"] = src

        for item in missing_walk_data_posts:
            miss_str = ", ".join(item.get("missing") or [])
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["distance_mi", "distance_km", "ascent_m", "duration", "title"],
                hint=f"Missing front matter: {miss_str}" if miss_str else "Missing walk data",
            )
            if src:
                item["source"] = src

        for item in unknown_category_posts:
            unk = (item.get("unknown_categories") or [""])[0]
            src = _build_source_context(
                item["rel_path"],
                match_text=unk or None,
                frontmatter_keys=["categories"],
                search_in_fm_only=True,
                hint=f"Unknown category: {unk}" if unk else "Unknown category",
            )
            if src:
                item["source"] = src

        for item in dobih_near_misses:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["hills", "title"],
                hint=f"Near miss: {item['hill_name']} (DoBIH #{item['hill_id']}, {item['dist_m']} m)",
            )
            if src:
                item["source"] = src

        for item in unpublished_posts:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["unpublished", "build", "title"],
                hint="Unpublished walk entry",
            )
            if src:
                item["source"] = src

        # Unified per-post Site Lint aggregation (/maintenance/lint/)
        LINT_RULES = {
            "broken-links": {"severity": "error", "label": "Broken link"},
            "unknown-category": {"severity": "error", "label": "Unknown category"},
            "uncategorised": {"severity": "error", "label": "Uncategorised"},
            "unknown-frontmatter-key": {"severity": "error", "label": "Unknown front-matter key"},
            "invalid-frontmatter-type": {"severity": "error", "label": "Invalid front-matter type"},
            "invalid-ferry-spec": {"severity": "error", "label": "Invalid ferry spec"},
            "duplicate-permalink": {"severity": "error", "label": "Duplicate permalink"},
            "duplicate-tags": {"severity": "error", "label": "Duplicate tag"},
            "distance-discrepancy": {"severity": "warning", "label": "Distance discrepancy"},
            "ascent-discrepancy": {"severity": "warning", "label": "Ascent discrepancy"},
            "duration-discrepancy": {"severity": "warning", "label": "Duration discrepancy"},
            "implausible-walk-stats": {"severity": "warning", "label": "Implausible walk stats"},
            "missing-walk-data": {"severity": "warning", "label": "Missing walk data"},
            "missing-subtitle": {"severity": "warning", "label": "Missing subtitle"},
            "location-warning": {"severity": "warning", "label": "Location warning"},
            "invalid-maintenance-ignore": {"severity": "warning", "label": "Unknown ignore rule"},
            "legacy-self-links": {"severity": "warning", "label": "Legacy self-link"},
            "missing-track": {"severity": "info", "label": "Missing track"},
            "near-misses": {"severity": "info", "label": "DoBIH near miss"},
            "unused-bundle-file": {"severity": "info", "label": "Unused bundle image"},
            "missing-image-alt": {"severity": "info", "label": "Missing image alt"},
            "oversized-image": {"severity": "info", "label": "Oversized image"},
        }
        posts_by_url = {p["url"]: p for p in posts}
        posts_by_rel = {p["rel_path"]: p for p in posts}
        lint_bucket: Dict[str, List[Dict]] = collections.defaultdict(list)

        def _add_lint_diag(
            post_url: str,
            rule: str,
            message: str,
            *,
            source: Optional[Dict] = None,
            fix: Optional[str] = None,
            fix_snippet: Optional[str] = None,
        ) -> None:
            meta = LINT_RULES[rule]
            line_num = 1
            hl = None
            if source:
                line_num = int(source.get("line") or 1)
                for row in source.get("lines") or []:
                    if int(row.get("n") or 0) == line_num and row.get("hl"):
                        hl = row["hl"]
                        break
            diag: Dict = {
                "rule": rule,
                "severity": meta["severity"],
                "label": meta["label"],
                "line": line_num,
                "message": message,
            }
            if hl:
                diag["hl"] = hl
            if fix:
                diag["fix"] = fix
            if fix_snippet:
                diag["fix_snippet"] = fix_snippet
            bucket_key = None
            if source and isinstance(source.get("file"), str):
                sf = source["file"]
                if sf.startswith("content/") and sf.endswith("/index.md"):
                    cand = sf[len("content/") : -len("/index.md")]
                    if cand in posts_by_rel:
                        bucket_key = cand
            if bucket_key is None:
                if post_url in posts_by_rel:
                    bucket_key = post_url
                elif post_url in posts_by_url:
                    bucket_key = posts_by_url[post_url]["rel_path"]
            if bucket_key is None:
                return
            lint_bucket[bucket_key].append(diag)

        for item in broken_links:
            _add_lint_diag(
                item["post_url"],
                "broken-links",
                f"Dead internal {item['kind']}: `{item['target']}`",
                source=item.get("source"),
                fix="Fix the target path or add `maintenance_ignore: [broken-links]`",
            )

        for item in unknown_category_posts:
            unks = item.get("unknown_categories") or []
            _add_lint_diag(
                item["url"],
                "unknown-category",
                f"Unknown categor{'y' if len(unks) == 1 else 'ies'}: {', '.join(unks)}",
                source=item.get("source"),
                fix="Add to `data/taxonomy_tree.yaml` or fix the category name",
            )

        for p in posts:
            if p["unpublished"] or p["categories"]:
                continue
            md_path = root / "content" / p["rel_path"] / "index.md"
            if not md_path.is_file():
                continue
            try:
                fm_u, _ = read_front_matter(md_path)
            except Exception:
                continue
            if should_ignore_maintenance(fm_u, "uncategorised"):
                continue
            src_u = _build_source_context(
                p["rel_path"],
                frontmatter_keys=["categories", "title"],
                hint="Post has no categories assigned",
            )
            _add_lint_diag(
                p["url"],
                "uncategorised",
                "Post has no assigned categories",
                source=src_u,
                fix="Add `categories: [...]` or `maintenance_ignore: [uncategorised]`",
            )

        for item in distance_discrepancies:
            sign = "+" if item["diff_mi"] > 0 else ""
            _add_lint_diag(
                item["post_url"],
                "distance-discrepancy",
                f"Front matter {item['front_matter_mi']:.2f} mi vs track {item['track_mi']:.2f} mi ({sign}{item['diff_mi']:.2f} mi / {item['pct_diff']:.0f}%)",
                source=item.get("source"),
                fix="Update `distance_mi`/`distance_km` or add `maintenance_ignore: [distance-discrepancy]`",
            )

        for item in missing_walk_data_posts:
            miss = ", ".join(item.get("missing") or [])
            _add_lint_diag(
                item["url"],
                "missing-walk-data",
                f"Missing walk front matter: {miss}",
                source=item.get("source"),
                fix="Add missing distance/ascent/duration fields or `maintenance_ignore: [missing-walk-data]`",
            )

        for item in missing_subtitle_posts:
            _add_lint_diag(
                item["url"],
                "missing-subtitle",
                item.get("note") or "Walk post is missing a `subtitle`",
                source=item.get("source"),
                fix="Add `subtitle: ...` or `maintenance_ignore: [missing-subtitle]`",
            )

        for w in location_warnings:
            pu = w.get("post_url")
            if pu and pu in posts_by_url:
                p_ref = posts_by_url[pu]
                src_w = _build_source_context(
                    p_ref["rel_path"],
                    match_text=w.get("file"),
                    frontmatter_keys=["strip_location", "title"],
                    hint=f"Photo {w.get('file')} is {w.get('distance_m')} m from {w.get('zone')}",
                )
                _add_lint_diag(
                    pu,
                    "location-warning",
                    f"Photo `{w.get('file')}` is {w.get('distance_m')} m from exclusion zone ({w.get('zone')})",
                    source=src_w,
                    fix="Set `strip_location: true` or add `maintenance_ignore: [location-warning]`",
                )

        for ev in track_privacy_events:
            if ev.get("action") != "warn":
                continue
            pu = ev.get("post_url")
            if pu and pu in posts_by_url:
                p_ref = posts_by_url[pu]
                src_t = _build_source_context(
                    p_ref["rel_path"],
                    frontmatter_keys=["strip_location", "title"],
                    hint=f"Track `{ev.get('file')}`: {ev.get('details')}",
                )
                _add_lint_diag(
                    pu,
                    "location-warning",
                    f"Track `{ev.get('file')}`: {ev.get('details')}",
                    source=src_t,
                    fix="Trim track, set `strip_location: true`, or add `maintenance_ignore: [location-warning]`",
                )

        for item in missing_track_posts:
            _add_lint_diag(
                item["url"],
                "missing-track",
                "Walk post has no `.gpx` or `.fit` track file in its bundle",
                source=item.get("source"),
                fix="Add a `.gpx`/`.fit` track or `maintenance_ignore: [missing-track]`",
            )

        for item in dobih_near_misses:
            _add_lint_diag(
                item["post_url"],
                "near-misses",
                f"Passed {item['dist_m']} m from {item['hill_name']} ({item['metres']} m, DoBIH #{item['hill_id']} — {item['details']})",
                source=item.get("source"),
                fix=f"Claim summit with `hills: [{item['hill_id']}]` or dismiss with `maintenance_ignore: [near-misses]`",
                fix_snippet=f"hills: [{item['hill_id']}]",
            )

        # Extended Site Lint rules (schema/types, walk sanity, media hygiene, legacy self-links)
        lint_cfg = (hugo_cfg.get("params") or {}).get("lint") or {}
        extra_fm_keys = {str(k).strip() for k in (lint_cfg.get("extraKeys") or []) if str(k).strip()}
        KNOWN_FM_KEYS = {
            # Standard Hugo keys
            "title", "date", "lastmod", "publishDate", "expiryDate", "draft",
            "slug", "url", "aliases", "summary", "description", "keywords",
            "weight", "type", "layout", "outputs", "build", "resources",
            "params", "markup", "series", "categories", "tags",
            # walks-blog keys
            "author", "subtitle", "start", "end", "distance_mi", "distance_km",
            "ascent_m", "duration", "moving_duration", "elapsed_duration",
            "walk_legs", "walks", "hills", "hills_reviewed", "ferries",
            "lat", "lon", "color", "map_color", "track_color",
            "strip_location", "unpublished", "maintenance_ignore",
            "mt_id", "source", "approximate",
        } | extra_fm_keys
        LIST_FM_KEYS = {"categories", "tags", "hills", "aliases", "ferries", "walk_legs", "walks", "series", "keywords"}
        NUM_FM_KEYS = {"distance_mi", "distance_km", "ascent_m", "lat", "lon", "mt_id", "weight"}
        DUR_FM_KEYS = {"duration", "moving_duration", "elapsed_duration"}
        ALL_IGNORE_TOKENS = {"all", "*"} | {tok for al in MAINTENANCE_IGNORE_ALIASES.values() for tok in al}
        IMG_BUNDLE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".avif"}
        max_img_mb = float(lint_cfg.get("maxImageMB") or DEFAULT_MAX_IMAGE_MB)
        max_img_bytes = int(max_img_mb * 1024 * 1024)

        legacy_hosts: set = set()
        for h in (lint_cfg.get("legacyHosts") or []):
            hs = str(h).strip().lower()
            if hs:
                legacy_hosts.add(hs)
        prelaunch_host = str(((hugo_cfg.get("params") or {}).get("prelaunch") or {}).get("host") or "").strip().lower()
        if prelaunch_host:
            legacy_hosts.add(prelaunch_host)
        base_url_host = urllib.parse.urlparse(str(hugo_cfg.get("baseURL") or "")).netloc.lower()
        if base_url_host and base_url_host not in ("example.org", "localhost", "127.0.0.1"):
            legacy_hosts.add(base_url_host)

        _MD_IMG_FULL_RE = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
        _HTML_IMG_TAG_RE = re.compile(r"<img\b([^>]*)>", re.IGNORECASE)
        _ATTR_SRC_RE = re.compile(r'\bsrc\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
        _ATTR_ALT_RE = re.compile(r'\balt\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)
        _GALLERY_SC_RE = re.compile(r"\{\{[<%]\s*gallery\b([^>%]*)([>%])\}\}", re.IGNORECASE)
        _ABS_HTTP_RE = re.compile(r"https?://([A-Za-z0-9.-]+)(/[^\s)\"'<>]*)?", re.IGNORECASE)

        def _norm_alt_token(s: str) -> str:
            s = s.strip()
            if s.startswith("[") and s.endswith("]"):
                s = s[1:-1].strip()
            return re.sub(r"[\s._-]+", "", s).lower()

        def _is_missing_or_filename_alt(alt: str, src: str) -> bool:
            a_norm = _norm_alt_token(alt)
            if not a_norm:
                return True
            fname = urllib.parse.unquote(Path(src.split("?", 1)[0].split("#", 1)[0]).name)
            fstem = Path(fname).stem
            return a_norm in (_norm_alt_token(fname), _norm_alt_token(fstem))

        # Duplicate permalink check
        url_groups: Dict[str, List[Dict]] = collections.defaultdict(list)
        for p in posts:
            if not p["unpublished"]:
                url_groups[p["url"].lower()].append(p)
        for _u_low, grp in url_groups.items():
            if len(grp) > 1:
                others_str = ", ".join(f"`content/{g['rel_path']}/index.md`" for g in grp)
                for p in grp:
                    md_path = root / "content" / p["rel_path"] / "index.md"
                    fm_d = read_front_matter(md_path)[0] if md_path.is_file() else {}
                    if should_ignore_maintenance(fm_d, "duplicate-permalink"):
                        continue
                    src_d = _build_source_context(p["rel_path"], frontmatter_keys=["slug", "url", "title"])
                    _add_lint_diag(
                        p["url"],
                        "duplicate-permalink",
                        f"Duplicate permalink `{p['url']}` shared by: {others_str}",
                        source=src_d,
                        fix="Give one post a unique `slug`",
                    )

        for p in posts:
            if p["unpublished"]:
                continue
            md_path = root / "content" / p["rel_path"] / "index.md"
            if not md_path.is_file():
                continue
            try:
                fm_p, body_p = read_front_matter(md_path)
            except Exception:
                continue

            raw_lines = _get_file_lines(md_path)
            fm_end_ln = _fm_end_line(raw_lines)
            raw_full = "\n".join(raw_lines)
            body_start_line = fm_end_ln + 1 if fm_end_ln > 0 else 1
            if body_p and fm_end_ln > 0:
                after_fm_idx = sum(len(raw_lines[i]) + 1 for i in range(fm_end_ln))
                b_pos = raw_full.find(body_p[:60], after_fm_idx)
                if b_pos >= 0:
                    body_start_line = raw_full.count("\n", 0, b_pos) + 1
            cleaned_body = _INLINE_CODE_RE.sub(_blank_preserve_newlines, _FENCE_RE.sub(_blank_preserve_newlines, body_p or ""))

            # 1. unknown-frontmatter-key
            if not should_ignore_maintenance(fm_p, "unknown-frontmatter-key"):
                for k in fm_p.keys():
                    if str(k) not in KNOWN_FM_KEYS:
                        src_k = _build_source_context(p["rel_path"], frontmatter_keys=[str(k)], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "unknown-frontmatter-key",
                            f"Unknown front-matter key `{k}`",
                            source=src_k,
                            fix=f"Fix typo or add `{k}` to `[params.lint] extraKeys` in `hugo.toml`",
                        )

            # 2. invalid-frontmatter-type
            if not should_ignore_maintenance(fm_p, "invalid-frontmatter-type"):
                for k in LIST_FM_KEYS:
                    if k in fm_p and fm_p[k] is not None and not isinstance(fm_p[k], list):
                        src_t = _build_source_context(p["rel_path"], frontmatter_keys=[k], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "invalid-frontmatter-type",
                            f"`{k}` should be a YAML list, not `{type(fm_p[k]).__name__}`",
                            source=src_t,
                            fix=f"Change `{k}` to a list, e.g. `{k}: [{fm_p[k]}]`",
                        )
                for k in NUM_FM_KEYS:
                    if k in fm_p and fm_p[k] is not None:
                        v = fm_p[k]
                        if isinstance(v, bool) or not isinstance(v, (int, float)):
                            src_t = _build_source_context(p["rel_path"], frontmatter_keys=[k], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"`{k}` should be a number, got `{v!r}`",
                                source=src_t,
                                fix=f"Use a plain numeric value for `{k}` (without units or quotes)",
                            )
                for k in DUR_FM_KEYS:
                    if k in fm_p and fm_p[k] is not None and str(fm_p[k]).strip() != "":
                        if duration_to_minutes(fm_p[k]) <= 0:
                            src_t = _build_source_context(p["rel_path"], frontmatter_keys=[k], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"`{k}` value `{fm_p[k]}` could not be parsed as a duration",
                                source=src_t,
                                fix=f"Use `'H:MM'` (quoted), e.g. `{k}: '3:45'`",
                            )
                if "date" not in fm_p or not fm_p.get("date"):
                    src_t = _build_source_context(p["rel_path"], frontmatter_keys=["title"], search_in_fm_only=True)
                    _add_lint_diag(p["url"], "invalid-frontmatter-type", "Missing `date` in front matter", source=src_t)
                else:
                    d_raw = fm_p["date"]
                    if not isinstance(d_raw, (datetime, dt_date)):
                        try:
                            datetime.fromisoformat(str(d_raw).replace("Z", "+00:00"))
                        except ValueError:
                            src_t = _build_source_context(p["rel_path"], frontmatter_keys=["date"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"Invalid ISO-8601 `date`: `{d_raw}`",
                                source=src_t,
                                fix="Use ISO-8601 format, e.g. `date: '2025-05-01T17:00:00Z'`",
                            )
                if isinstance(fm_p.get("hills"), list):
                    for hval in fm_p["hills"]:
                        try:
                            hid = int(hval)
                        except (TypeError, ValueError):
                            src_t = _build_source_context(p["rel_path"], match_text=str(hval), frontmatter_keys=["hills"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"Non-integer DoBIH hill ID in `hills`: `{hval}`",
                                source=src_t,
                                fix="Use integer DoBIH hill numbers in `hills: [...]`",
                            )
                            continue
                        if dobih_hills and hid not in dobih_hills:
                            src_t = _build_source_context(p["rel_path"], match_text=str(hid), frontmatter_keys=["hills"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"DoBIH hill ID `{hid}` not found in loaded DoBIH database",
                                source=src_t,
                                fix="Verify the DoBIH hill number on hill-bagging.co.uk",
                            )

            # 3. invalid-maintenance-ignore
            if not should_ignore_maintenance(fm_p, "invalid-maintenance-ignore") and fm_p.get("maintenance_ignore"):
                raw_ig = fm_p.get("maintenance_ignore")
                if raw_ig is not True:
                    ig_items = [raw_ig] if isinstance(raw_ig, str) else (list(raw_ig) if isinstance(raw_ig, list) else [])
                    for tok in ig_items:
                        norm_tok = str(tok).strip().lower().replace("_", "-")
                        if norm_tok and norm_tok not in ALL_IGNORE_TOKENS:
                            src_ig = _build_source_context(p["rel_path"], match_text=str(tok), frontmatter_keys=["maintenance_ignore"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-maintenance-ignore",
                                f"Unrecognised rule `{tok}` in `maintenance_ignore`",
                                source=src_ig,
                                fix="Check the rule name spelling (e.g. `broken-links`, `missing-subtitle`)",
                            )

            # 4. invalid-ferry-spec
            if not should_ignore_maintenance(fm_p, "invalid-ferry-spec") and isinstance(fm_p.get("ferries"), list):
                for fi, fspec in enumerate(fm_p["ferries"]):
                    if not isinstance(fspec, dict):
                        src_f = _build_source_context(p["rel_path"], frontmatter_keys=["ferries"], search_in_fm_only=True)
                        _add_lint_diag(p["url"], "invalid-ferry-spec", f"`ferries[{fi}]` must be a mapping", source=src_f)
                        continue
                    has_sel = any(fspec.get(k) is not None for k in ("gap", "segment", "start_km", "coords"))
                    if not has_sel:
                        src_f = _build_source_context(p["rel_path"], match_text=str(fspec.get("name") or ""), frontmatter_keys=["ferries"], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "invalid-ferry-spec",
                            f"Ferry entry `{fspec.get('name') or fi}` needs `gap`, `segment`, `start_km`/`end_km`, or `coords`",
                            source=src_f,
                        )
                    if fspec.get("start_km") is not None or fspec.get("end_km") is not None:
                        try:
                            sk, ek = float(fspec.get("start_km")), float(fspec.get("end_km"))
                            if ek <= sk or sk < 0:
                                raise ValueError()
                        except (TypeError, ValueError):
                            src_f = _build_source_context(p["rel_path"], frontmatter_keys=["ferries"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-ferry-spec",
                                f"Invalid ferry `start_km`/`end_km`: {fspec.get('start_km')} → {fspec.get('end_km')}",
                                source=src_f,
                                fix="Ensure `0 <= start_km < end_km`",
                            )
                    if fspec.get("coords") is not None and len(_normalize_ferry_coords(fspec.get("coords"))) < 2:
                        src_f = _build_source_context(p["rel_path"], frontmatter_keys=["ferries"], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "invalid-ferry-spec",
                            "Ferry `coords` must contain at least 2 `[lat, lon]` pairs",
                            source=src_f,
                        )

            # 5. implausible-walk-stats
            if not should_ignore_maintenance(fm_p, "implausible-walk-stats"):
                mv = p.get("moving_duration_min") or 0
                el = p.get("elapsed_duration_min") or 0
                if mv > 0 and el > 0 and mv > el:
                    src_w = _build_source_context(p["rel_path"], frontmatter_keys=["moving_duration", "elapsed_duration"], search_in_fm_only=True)
                    _add_lint_diag(
                        p["url"],
                        "implausible-walk-stats",
                        f"`moving_duration` ({mv} min) exceeds `elapsed_duration` ({el} min)",
                        source=src_w,
                        fix="Check whether `moving_duration` and `elapsed_duration` were swapped",
                    )
                fm_d_mi = 0.0
                if isinstance(fm_p.get("distance_mi"), (int, float)) and not isinstance(fm_p.get("distance_mi"), bool):
                    fm_d_mi = float(fm_p["distance_mi"])
                elif isinstance(fm_p.get("distance_km"), (int, float)) and not isinstance(fm_p.get("distance_km"), bool):
                    fm_d_mi = float(fm_p["distance_km"]) / KM_PER_MILE
                dur_m = p.get("duration_min") or 0
                if fm_d_mi >= IMPLAUSIBLE_PACE_MIN_DIST_MI and dur_m >= IMPLAUSIBLE_PACE_MIN_DURATION_MIN:
                    mph = fm_d_mi / (dur_m / 60.0)
                    if mph < IMPLAUSIBLE_PACE_MIN_MPH or mph > IMPLAUSIBLE_PACE_MAX_MPH:
                        src_w = _build_source_context(p["rel_path"], frontmatter_keys=["distance_mi", "distance_km", "duration"], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "implausible-walk-stats",
                            f"Implied walking pace is {mph:.2f} mph ({fm_d_mi:.2f} mi in {dur_m} min)",
                            source=src_w,
                            fix="Check for a decimal-point typo in distance or duration, or add `maintenance_ignore: [implausible-walk-stats]`",
                        )

            # 6. ascent-discrepancy
            if not should_ignore_maintenance(fm_p, "ascent-discrepancy"):
                fm_asc_raw = fm_p.get("ascent_m")
                fm_asc = (
                    float(fm_asc_raw)
                    if isinstance(fm_asc_raw, (int, float)) and not isinstance(fm_asc_raw, bool) and fm_asc_raw > 0
                    else 0.0
                )
                if fm_asc == 0.0 and isinstance(fm_p.get("walk_legs"), list):
                    fm_asc = sum(
                        float(leg["ascent_m"])
                        for leg in fm_p["walk_legs"]
                        if isinstance(leg, dict)
                        and isinstance(leg.get("ascent_m"), (int, float))
                        and not isinstance(leg.get("ascent_m"), bool)
                        and leg["ascent_m"] > 0
                    )
                gpx_asc = p.get("gpx_ascent_m") or 0
                if fm_asc > 0 and gpx_asc > 0:
                    diff_a = abs(fm_asc - float(gpx_asc))
                    if diff_a > ASCENT_DISCREPANCY_MIN_M and diff_a / fm_asc > ASCENT_DISCREPANCY_MIN_RATIO:
                        src_a = _build_source_context(p["rel_path"], frontmatter_keys=["ascent_m", "walk_legs"], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "ascent-discrepancy",
                            f"Front matter `ascent_m: {int(fm_asc)}` vs track `{int(gpx_asc)} m` (diff {int(diff_a)} m)",
                            source=src_a,
                            fix="Verify `ascent_m` is in metres (not feet) or add `maintenance_ignore: [ascent-discrepancy]`",
                        )

            # 6b. duration-discrepancy
            if not should_ignore_maintenance(fm_p, "duration-discrepancy"):
                gpx_mv = p.get("gpx_moving_min") or 0
                gpx_el = p.get("gpx_elapsed_min") or 0
                if gpx_mv > 0 or gpx_el > 0:
                    fm_legs = fm_p.get("walk_legs") if isinstance(fm_p.get("walk_legs"), list) else []
                    fm_mv = duration_to_minutes(fm_p.get("moving_duration"))
                    if fm_mv == 0 and fm_legs:
                        fm_mv = sum(duration_to_minutes(leg.get("moving_duration")) for leg in fm_legs if isinstance(leg, dict))
                    fm_el = duration_to_minutes(fm_p.get("elapsed_duration"))
                    if fm_el == 0 and fm_legs:
                        fm_el = sum(duration_to_minutes(leg.get("elapsed_duration")) for leg in fm_legs if isinstance(leg, dict))
                    fm_dur = duration_to_minutes(fm_p.get("duration"))
                    if fm_dur == 0 and fm_legs:
                        fm_dur = sum(duration_to_minutes(leg.get("duration")) for leg in fm_legs if isinstance(leg, dict))

                    if fm_el > 0 and gpx_el > 0:
                        diff_e = abs(fm_el - gpx_el)
                        if diff_e > DURATION_DISCREPANCY_MIN_MIN and diff_e / float(fm_el) > DURATION_DISCREPANCY_MIN_RATIO:
                            src_d = _build_source_context(p["rel_path"], frontmatter_keys=["elapsed_duration", "walk_legs"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "duration-discrepancy",
                                f"Front matter `elapsed_duration: {minutes_to_duration(fm_el)}` vs track `{minutes_to_duration(gpx_el)}` (diff {diff_e} min)",
                                source=src_d,
                                fix="Check `elapsed_duration` against the GPX/FIT track or add `maintenance_ignore: [duration-discrepancy]`",
                            )
                    if fm_mv > 0 and gpx_mv > 0:
                        diff_m = abs(fm_mv - gpx_mv)
                        if diff_m > DURATION_DISCREPANCY_MIN_MIN and diff_m / float(fm_mv) > DURATION_DISCREPANCY_MIN_RATIO:
                            src_d = _build_source_context(p["rel_path"], frontmatter_keys=["moving_duration", "walk_legs"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "duration-discrepancy",
                                f"Front matter `moving_duration: {minutes_to_duration(fm_mv)}` vs track `{minutes_to_duration(gpx_mv)}` (diff {diff_m} min)",
                                source=src_d,
                                fix="Check `moving_duration` against the GPX/FIT track or add `maintenance_ignore: [duration-discrepancy]`",
                            )
                    elif fm_dur > 0 and fm_el == 0 and fm_mv == 0:
                        targets = [t for t in (gpx_el, gpx_mv) if t > 0]
                        best_t = min(targets, key=lambda t: abs(fm_dur - t))
                        diff_d = abs(fm_dur - best_t)
                        if diff_d > DURATION_DISCREPANCY_MIN_MIN and diff_d / float(fm_dur) > DURATION_DISCREPANCY_MIN_RATIO:
                            src_d = _build_source_context(p["rel_path"], frontmatter_keys=["duration", "walk_legs"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "duration-discrepancy",
                                f"Front matter `duration: {minutes_to_duration(fm_dur)}` vs track `{minutes_to_duration(best_t)}` (diff {diff_d} min)",
                                source=src_d,
                                fix="Check `duration` against the GPX/FIT track or add `maintenance_ignore: [duration-discrepancy]`",
                            )

            # 6c. duplicate-tags
            if not should_ignore_maintenance(fm_p, "duplicate-tags") and isinstance(fm_p.get("tags"), list):
                seen_tags: Dict[str, str] = {}
                dup_tags: List[str] = []
                for raw_t in fm_p["tags"]:
                    if raw_t is None:
                        continue
                    t_str = str(raw_t).strip()
                    if not t_str:
                        continue
                    t_key = slugify(t_str)
                    if t_key in seen_tags:
                        dup_tags.append(t_str)
                    else:
                        seen_tags[t_key] = t_str
                if dup_tags:
                    src_t = _build_source_context(p["rel_path"], frontmatter_keys=["tags"], search_in_fm_only=True)
                    dup_list = ", ".join(f"`{t}`" for t in dup_tags)
                    _add_lint_diag(
                        p["url"],
                        "duplicate-tags",
                        f"Duplicate tag(s) in `tags`: {dup_list}",
                        source=src_t,
                        fix="Remove duplicate entries from `tags` (tags are matched case-/slug-insensitively)",
                    )

            # 7. missing-image-alt (empty OR filename-only alt text)
            if not should_ignore_maintenance(fm_p, "missing-image-alt"):
                for m in _MD_IMG_FULL_RE.finditer(cleaned_body):
                    alt_txt, src_txt = m.group(1), m.group(2).strip()
                    if _is_missing_or_filename_alt(alt_txt, src_txt):
                        ln_n = body_start_line + cleaned_body.count("\n", 0, m.start())
                        src_i = _build_source_context(p["rel_path"], line_num=ln_n, match_text=m.group(0))
                        reason = "repeats filename" if alt_txt.strip() else "is empty"
                        _add_lint_diag(
                            p["url"],
                            "missing-image-alt",
                            f"Image `{src_txt}` alt text {reason}",
                            source=src_i,
                            fix="Add descriptive alt text inside `![...]` or add `maintenance_ignore: [missing-image-alt]`",
                        )
                for m in _HTML_IMG_TAG_RE.finditer(cleaned_body):
                    attrs = m.group(1)
                    msrc = _ATTR_SRC_RE.search(attrs)
                    if not msrc:
                        continue
                    src_txt = msrc.group(1).strip()
                    malt = _ATTR_ALT_RE.search(attrs)
                    alt_txt = malt.group(1) if malt else ""
                    if _is_missing_or_filename_alt(alt_txt, src_txt):
                        ln_n = body_start_line + cleaned_body.count("\n", 0, m.start())
                        src_i = _build_source_context(p["rel_path"], line_num=ln_n, match_text=m.group(0))
                        reason = "repeats filename" if alt_txt.strip() else "is missing"
                        _add_lint_diag(
                            p["url"],
                            "missing-image-alt",
                            f"HTML `<img>` `{src_txt}` alt attribute {reason}",
                            source=src_i,
                            fix="Add a descriptive `alt=\"...\"` attribute or `maintenance_ignore: [missing-image-alt]`",
                        )

            # 8. unused-bundle-file & 9. oversized-image (images only; .gpx/.fit are auto-compiled!)
            bdir = md_path.parent
            if bdir.is_dir():
                check_unused = not should_ignore_maintenance(fm_p, "unused-bundle-file")
                check_oversized = not should_ignore_maintenance(fm_p, "oversized-image")
                # Collect all referenced filenames in index.md (Markdown, HTML, gallery shortcodes, frontmatter)
                referenced_names: set = set()
                if check_unused:
                    for m in _MD_LINK_RE.finditer(body_p or ""):
                        referenced_names.add(urllib.parse.unquote(Path(m.group(2).split("?", 1)[0].split("#", 1)[0]).name).lower())
                    for m in _HTML_LINK_RE.finditer(body_p or ""):
                        referenced_names.add(urllib.parse.unquote(Path(m.group(3).split("?", 1)[0].split("#", 1)[0]).name).lower())
                    for m in _GALLERY_SC_RE.finditer(body_p or ""):
                        # Any filenames listed in gallery shortcode attributes
                        for tok in re.findall(r"[\w.-]+\.(?:jpe?g|png|gif|webp|svg|avif)", m.group(1), re.IGNORECASE):
                            referenced_names.add(tok.lower())
                    # Check if a bare {{< gallery >}} shortcode without explicit image list auto-includes all bundle images
                    has_auto_gallery = any(
                        not re.search(r'\bimages\s*=', m.group(1), re.IGNORECASE)
                        for m in _GALLERY_SC_RE.finditer(body_p or "")
                    )
                else:
                    has_auto_gallery = True

                for bf in sorted(bdir.iterdir(), key=lambda f: f.name.lower()):
                    if not bf.is_file():
                        continue
                    ext = bf.suffix.lower()
                    if ext not in IMG_BUNDLE_EXTS:
                        continue
                    if check_unused and not has_auto_gallery and bf.name.lower() not in referenced_names:
                        src_u = _build_source_context(p["rel_path"], frontmatter_keys=["title"], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "unused-bundle-file",
                            f"Image `{bf.name}` in bundle is not referenced in `index.md`",
                            source=src_u,
                            fix=f"Reference `{bf.name}` in the post, remove the file, or add `maintenance_ignore: [unused-bundle-file]`",
                        )
                    if check_oversized:
                        try:
                            sz = bf.stat().st_size
                        except OSError:
                            sz = 0
                        if sz > max_img_bytes:
                            mb = sz / (1024 * 1024)
                            src_o = _build_source_context(p["rel_path"], match_text=bf.name, frontmatter_keys=["title"])
                            _add_lint_diag(
                                p["url"],
                                "oversized-image",
                                f"Image `{bf.name}` is {mb:.1f} MB (threshold {max_img_mb:.1f} MB)",
                                source=src_o,
                                fix="Resize/compress the image or add `maintenance_ignore: [oversized-image]`",
                            )

            # 10. legacy-self-links
            if legacy_hosts and not should_ignore_maintenance(fm_p, "legacy-self-links"):
                seen_leg: set = set()
                for m in _ABS_HTTP_RE.finditer(cleaned_body):
                    host = m.group(1).lower()
                    if host in legacy_hosts:
                        full_u = m.group(0)
                        if full_u in seen_leg:
                            continue
                        seen_leg.add(full_u)
                        ln_n = body_start_line + cleaned_body.count("\n", 0, m.start())
                        src_l = _build_source_context(p["rel_path"], line_num=ln_n, match_text=full_u)
                        _add_lint_diag(
                            p["url"],
                            "legacy-self-links",
                            f"Hardcoded self/legacy URL `{full_u}`",
                            source=src_l,
                            fix="Replace with an internal `{{< relref \"...\" >}}` or root-relative link",
                        )

        # Build unified hunked source view per post
        lint_posts: List[Dict] = []
        rule_counts: Dict[str, int] = collections.Counter()
        sev_counts: Dict[str, int] = collections.Counter()
        sev_rank = {"error": 0, "warning": 1, "info": 2}

        for rp, diags in lint_bucket.items():
            p_ref = posts_by_rel.get(rp)
            if not p_ref:
                continue
            diags.sort(key=lambda d: (d["line"], sev_rank.get(d["severity"], 9), d["rule"]))
            md_path = root / "content" / p_ref["rel_path"] / "index.md"
            raw_lines = _get_file_lines(md_path)
            fm_end = _fm_end_line(raw_lines)
            rel_file = f"content/{p_ref['rel_path']}/index.md"

            diags_by_line: Dict[int, List[Dict]] = collections.defaultdict(list)
            for d in diags:
                diags_by_line[d["line"]].append(d)

            # Determine line ranges to display (front matter if any diag is in FM, plus +/-2 context around each diag)
            ranges: List[Tuple[int, int]] = []
            if fm_end > 0 and any(d["line"] <= fm_end for d in diags):
                ranges.append((1, min(len(raw_lines), fm_end)))
            for ln in diags_by_line:
                ranges.append((max(1, ln - 2), min(len(raw_lines), ln + 2)))
            ranges.sort()
            merged_ranges: List[Tuple[int, int]] = []
            for lo, hi in ranges:
                if merged_ranges and lo <= merged_ranges[-1][1] + 2:
                    merged_ranges[-1] = (merged_ranges[-1][0], max(merged_ranges[-1][1], hi))
                else:
                    merged_ranges.append((lo, hi))

            hunk_rows: List[Dict] = []
            prev_hi = 0
            for lo, hi in merged_ranges:
                if prev_hi > 0 and lo > prev_hi + 1:
                    hunk_rows.append({"gap": lo - prev_hi - 1})
                elif prev_hi == 0 and lo > 1:
                    hunk_rows.append({"gap": lo - 1})
                for ln in range(lo, hi + 1):
                    txt = raw_lines[ln - 1] if 1 <= ln <= len(raw_lines) else ""
                    line_diags = diags_by_line.get(ln) or []
                    # Clip overly long lines around the first diagnostic highlight if needed
                    first_hl = next((d.get("hl") for d in line_diags if d.get("hl")), None)
                    t_clipped, hl_clipped = _clip_line_around(txt, first_hl, max_len=145)
                    row_obj: Dict = {"n": ln, "t": t_clipped}
                    if line_diags:
                        # Adjust highlight offsets if line was clipped from the left
                        shift = 0
                        if first_hl and hl_clipped:
                            shift = hl_clipped[0] - first_hl[0]
                        out_diags = []
                        for d in line_diags:
                            od = {
                                "rule": d["rule"],
                                "severity": d["severity"],
                                "message": d["message"],
                            }
                            if d.get("fix"):
                                od["fix"] = d["fix"]
                            if d.get("fix_snippet"):
                                od["fix_snippet"] = d["fix_snippet"]
                            if d.get("hl"):
                                ns = max(0, min(len(t_clipped), d["hl"][0] + shift))
                                ne = max(ns, min(len(t_clipped), d["hl"][1] + shift))
                                if ne > ns:
                                    od["hl"] = [ns, ne]
                            out_diags.append(od)
                        row_obj["diags"] = out_diags
                    hunk_rows.append(row_obj)
                prev_hi = hi
            if raw_lines and prev_hi < len(raw_lines):
                hunk_rows.append({"gap": len(raw_lines) - prev_hi})

            err_c = sum(1 for d in diags if d["severity"] == "error")
            warn_c = sum(1 for d in diags if d["severity"] == "warning")
            info_c = sum(1 for d in diags if d["severity"] == "info")
            post_rules = sorted({d["rule"] for d in diags}, key=lambda r: (sev_rank[LINT_RULES[r]["severity"]], r))
            post_sevs = [s for s in ("error", "warning", "info") if any(d["severity"] == s for d in diags)]
            for d in diags:
                rule_counts[d["rule"]] += 1
                sev_counts[d["severity"]] += 1

            # Compact per-rule summary badges for the table row
            per_rule_counts = collections.Counter(d["rule"] for d in diags)
            rule_chips = [
                {
                    "rule": r,
                    "severity": LINT_RULES[r]["severity"],
                    "label": LINT_RULES[r]["label"],
                    "count": per_rule_counts[r],
                }
                for r in post_rules
            ]

            lint_posts.append(
                {
                    "date": p_ref["date_ymd"],
                    "title": p_ref["title"],
                    "url": p_ref["url"],
                    "file": rel_file,
                    "draft": bool(p_ref.get("draft")),
                    "total": len(diags),
                    "errors": err_c,
                    "warnings": warn_c,
                    "infos": info_c,
                    "rules": post_rules,
                    "severities": post_sevs,
                    "chips": rule_chips,
                    "ignore_snippet": f"maintenance_ignore: [{', '.join(post_rules)}]",
                    "hunks": hunk_rows,
                }
            )

        lint_posts.sort(key=lambda x: (-(1 if x["errors"] else 0), -x["errors"], -x["warnings"], x["date"]), reverse=False)
        # Sort cleanly: most recent first by default (consistent with all other maintenance pages)
        lint_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)

        lint_summary = {
            "posts": len(lint_posts),
            "total": sum(sev_counts.values()),
            "errors": sev_counts.get("error", 0),
            "warnings": sev_counts.get("warning", 0),
            "infos": sev_counts.get("info", 0),
            "rules": [
                {
                    "rule": r,
                    "severity": LINT_RULES[r]["severity"],
                    "label": LINT_RULES[r]["label"],
                    "count": rule_counts.get(r, 0),
                    "posts": sum(1 for lp in lint_posts if r in lp["rules"]),
                }
                for r in LINT_RULES
                if rule_counts.get(r, 0) > 0
            ],
        }

        if args.lint:
            for lp in lint_posts:
                for row in lp["hunks"]:
                    for d in row.get("diags") or []:
                        col = (d["hl"][0] + 1) if d.get("hl") else 1
                        print(f"{lp['file']}:{row['n']}:{col}: {d['severity']}[{d['rule']}]: {d['message']}")

        lint_by_url: Dict[str, Dict] = {}
        for lp in lint_posts:
            u = lp.get("url")
            if not u:
                continue
            item_lines = []
            for row in lp.get("hunks") or []:
                for d in row.get("diags") or []:
                    msg = str(d.get("message") or d.get("rule") or "").replace("`", "").strip()
                    sev_tag = str(d.get("severity") or "info")
                    item_lines.append(f"• [{sev_tag}] {msg}")
            if u not in lint_by_url:
                lint_by_url[u] = {
                    "total": lp["total"],
                    "errors": lp["errors"],
                    "warnings": lp["warnings"],
                    "infos": lp["infos"],
                    "file": lp["file"],
                    "lines": item_lines,
                }
            else:
                lint_by_url[u]["total"] += lp["total"]
                lint_by_url[u]["errors"] += lp["errors"]
                lint_by_url[u]["warnings"] += lp["warnings"]
                lint_by_url[u]["infos"] += lp["infos"]
                lint_by_url[u]["lines"].extend(item_lines)
        for entry in lint_by_url.values():
            raw_lines = entry.pop("lines", [])
            n_tot = entry["total"]
            hdr = f"{n_tot} lint {'issue' if n_tot == 1 else 'issues'} (click to inspect):"
            shown = raw_lines[:LINT_TOOLTIP_MAX_ITEMS]
            extra = len(raw_lines) - len(shown)
            if extra > 0:
                shown.append(f"… and {extra} more")
            entry["tooltip"] = "\n".join([hdr, *shown])

        (gen_data / "maintenance.json").write_text(
            json.dumps(
                {
                    "checked_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
                    "software_updates": sw_updates,
                    "software": software_items,
                    "data_updates": data_updates,
                    "data": data_items,
                    "unpublished_posts": unpublished_posts,
                    "missing_subtitle_posts": missing_subtitle_posts,
                    "missing_track_posts": missing_track_posts,
                    "missing_walk_data_posts": missing_walk_data_posts,
                    "unknown_category_posts": unknown_category_posts,
                    "distance_discrepancies": distance_discrepancies,
                    "dobih_near_misses": dobih_near_misses,
                    "broken_links": broken_links,
                    "lint_summary": lint_summary,
                    "lint_posts": lint_posts,
                    "lint_by_url": lint_by_url,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    else:
        maint_json_path = gen_data / "maintenance.json"
        if maint_json_path.exists():
            maint_json_path.unlink()

    print("Prebuild complete:")
    print(f"  {len(posts)} posts")
    print(f"  {len(walks_data)} walks")
    print(f"  {len(places_index)} places")
    print(f"  {len(all_route_features)} GPX routes ({routes_cached} cached, {routes_rebuilt} rebuilt)")
    print(f"  {len(ascents_by_hill)} bagged hills")
    if discrepancies:
        print(f"Distance discrepancies ({len(discrepancies)}):")
        for d in discrepancies[:20]:
            print("  -", d)
    if lint_summary is not None:
        l_tot = lint_summary["total"]
        l_posts = lint_summary["posts"]
        l_err = lint_summary["errors"]
        l_warn = lint_summary["warnings"]
        l_info = lint_summary["infos"]
        if l_tot == 0:
            print("Site lint: 0 issues across 0 posts (clean)")
        else:
            print(
                f"Site lint: {l_tot} issue{'s' if l_tot != 1 else ''} across "
                f"{l_posts} post{'s' if l_posts != 1 else ''} "
                f"({l_err} error{'s' if l_err != 1 else ''}, "
                f"{l_warn} warning{'s' if l_warn != 1 else ''}, "
                f"{l_info} info)"
            )
            for sev, label in (("error", "errors"), ("warning", "warnings"), ("info", "info")):
                items = sorted(
                    [r for r in lint_summary["rules"] if r["severity"] == sev],
                    key=lambda r: (-r["count"], r["rule"]),
                )
                if items:
                    prefix = f"  {label:<8} "
                    indent = " " * len(prefix)
                    for idx, r in enumerate(items):
                        lead = prefix if idx == 0 else indent
                        print(f"{lead}{r['rule']} ({r['count']})")


if __name__ == "__main__":
    main()
