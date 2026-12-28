"""GPX/FIT parsing, track cleaning/grouping, ferry extraction, and exclusion zones."""

from __future__ import annotations

import bisect
import json
import math
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import yaml

try:
    import fitdecode
except ImportError:
    fitdecode = None

from .constants import (
    EARTH_R_M,
    ELEVATION_DEADBAND_M,
    ELEVATION_PROFILE_MAX_POINTS,
    ELEVATION_PROFILE_MIN_POINTS,
    ELEVATION_PROFILE_MULTI_SEG_MIN_POINTS,
    ELEVATION_PROFILE_MULTI_SEG_TOTAL_POINTS,
    GAP_FM_DIST_TRUST_RATIO,
    GAP_WINDING_FACTOR,
    INTRA_SEG_JUMP_M,
    INTRA_SEG_TIMED_GAP_S,
    INTRA_SEG_TIMED_JUMP_M,
    KM_PER_MILE,
    NEARBY_EARLY_EXIT_M,
    NEARBY_SAMPLE_STEP_M,
    SIMPLIFY_DP_EPS_DEG,
    STUB_MIN_DIST_M,
    STUB_MIN_POINTS,
    TRACK_JOIN_THRESHOLD_M,
    TRACK_MOVING_MAX_DT_S,
    TRACK_MOVING_MIN_SPEED_MPS,
)
from .utils import minutes_to_duration, read_front_matter, slugify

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
                entry = [round((dist_offset_m + dist_m) / 1000.0, 3), round(ele, 1), round(lat, 5), round(lon, 5)]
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


def _gpx_activity_type(meta: Dict) -> str:
    """Map a resolved track style dict to a standard GPX 1.1 <type> value."""
    pat = str(meta.get("pattern") or "").strip().lower()
    style = str(meta.get("style") or "").strip().lower()
    if pat == "cycle" or "cycle" in style or "bike" in style:
        return "cycling"
    if pat == "ferry" or "ferry" in style or "boat" in style:
        return "ferry"
    return "hiking"


def write_clean_gpx(
    out_path: Path,
    name: str,
    pts_or_segments: List,
    styled_legs: Optional[List[Tuple[Dict, List[Tuple]]]] = None,
) -> None:
    """Write a sanitised GPX 1.1 file containing only lat/lon, altitude, and UTC time (no heart rate or extensions).

    When styled_legs is provided (a chronological list of (style_meta, pts) pairs), writes:
    - <wpt> transition waypoints at each leg boundary (GPX 1.1 schema places <wpt> before <trk>), and
    - one named, typed <trk> per leg.
    """
    from xml.sax.saxutils import escape

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="pab-blog" xmlns="http://www.topografix.com/GPX/1/1">',
    ]

    valid_legs = [(meta or {}, pts) for meta, pts in (styled_legs or []) if pts]
    if valid_legs:
        # Emit <wpt> transition waypoints at each leg boundary (in strict GPX 1.1 element order)
        for idx in range(1, len(valid_legs)):
            prev_meta, _prev_pts = valid_legs[idx - 1]
            cur_meta, cur_pts = valid_legs[idx]
            lat, lon, ele, ts, *_ = cur_pts[0]
            prev_lbl = str(prev_meta.get("label") or prev_meta.get("style") or "Track").strip()
            cur_lbl = str(cur_meta.get("label") or cur_meta.get("style") or "Track").strip()
            wpt_name = f"{prev_lbl} \u2192 {cur_lbl}"
            wpt_desc = f"Leg transition from {prev_lbl} to {cur_lbl}"
            lines.append(f'  <wpt lat="{lat:.6f}" lon="{lon:.6f}">')
            if ele is not None:
                lines.append(f"    <ele>{ele:.1f}</ele>")
            if ts:
                lines.append(f"    <time>{escape(ts)}</time>")
            lines.append(f"    <name>{escape(wpt_name)}</name>")
            lines.append(f"    <desc>{escape(wpt_desc)}</desc>")
            lines.append("    <type>Transition</type>")
            lines.append("  </wpt>")

        # Emit one named, typed <trk> per chronological leg
        base_title = str(name or "").strip()
        for meta, leg_pts in valid_legs:
            lbl = str(meta.get("label") or meta.get("style") or "Track").strip()
            trk_name = f"{base_title} \u2014 {lbl}" if base_title else lbl
            trk_type = _gpx_activity_type(meta)
            lines.extend([
                "  <trk>",
                f"    <name>{escape(trk_name)}</name>",
                f"    <type>{escape(trk_type)}</type>",
                "    <trkseg>",
            ])
            for lat, lon, ele, ts, *_ in leg_pts:
                parts = [f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">']
                if ele is not None:
                    parts.append(f"<ele>{ele:.1f}</ele>")
                if ts:
                    parts.append(f"<time>{escape(ts)}</time>")
                parts.append("</trkpt>")
                lines.append("".join(parts))
            lines.extend(["    </trkseg>", "  </trk>"])

        lines.extend(["</gpx>", ""])
        out_path.write_text("\n".join(lines), encoding="utf-8")
        return

    if pts_or_segments and isinstance(pts_or_segments[0], list):
        segments = [seg for seg in pts_or_segments if seg]
    else:
        segments = [pts_or_segments] if pts_or_segments else []

    lines.extend([
        "  <trk>",
        f"    <name>{escape(name or 'Track')}</name>",
    ])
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


def collect_timed_track_segments(
    segments: List[List[Tuple]],
) -> List[List[Tuple[float, float, float]]]:
    """Extract sorted (epoch_s, lat, lon) lists for each track segment that has timestamps."""
    timed: List[List[Tuple[float, float, float]]] = []
    for seg in segments:
        pts: List[Tuple[float, float, float]] = []
        for pt in seg:
            ts_s = _pt_time_s(pt)
            if ts_s is not None:
                pts.append((ts_s, float(pt[0]), float(pt[1])))
        if pts:
            pts.sort(key=lambda item: item[0])
            timed.append(pts)
    return timed


def infer_photo_gps_from_track(
    photo_dt: datetime,
    has_explicit_offset: bool,
    timed_segments: List[List[Tuple[float, float, float]]],
    *,
    max_interp_gap_s: float = 300.0,
    max_endpoint_delta_s: float = 180.0,
    default_tz: str = "Europe/London",
) -> Optional[Tuple[float, float]]:
    """Infer (lat, lon) for an untagged photo by matching its EXIF timestamp to a track.

    - Uses the explicit EXIF timezone offset when present (OffsetTimeOriginal).
    - Otherwise interprets naive EXIF local timestamps in ``default_tz`` (handling
      UK GMT/BST automatically so summer photos are not shifted 1 hour along the
      track), falling back to raw UTC only if ``default_tz`` misses the track.
    - Linearly interpolates between bracketing track points up to ``max_interp_gap_s``
      apart, or snaps to the nearest track point within ``max_endpoint_delta_s``.
    """
    if not timed_segments:
        return None

    seg_times = [[p[0] for p in seg] for seg in timed_segments]

    def _lookup(target_t: float) -> Optional[Tuple[float, float]]:
        # 1. Exact bracketed linear interpolation inside a segment
        best_interp: Optional[Tuple[float, float, float]] = None  # (gap, lat, lon)
        for seg, times in zip(timed_segments, seg_times):
            if target_t < times[0] or target_t > times[-1]:
                continue
            idx = bisect.bisect_left(times, target_t)
            if idx < len(times) and times[idx] == target_t:
                return round(seg[idx][1], 6), round(seg[idx][2], 6)
            if 0 < idx < len(times):
                t1, lat1, lon1 = seg[idx - 1]
                t2, lat2, lon2 = seg[idx]
                gap = t2 - t1
                if 0 < gap <= max_interp_gap_s:
                    frac = (target_t - t1) / gap
                    lat = lat1 + (lat2 - lat1) * frac
                    lon = lon1 + (lon2 - lon1) * frac
                    if best_interp is None or gap < best_interp[0]:
                        best_interp = (gap, lat, lon)
        if best_interp is not None:
            return round(best_interp[1], 6), round(best_interp[2], 6)

        # 2. Nearest point snap within max_endpoint_delta_s (handles start/end or coarse gaps)
        best_snap: Optional[Tuple[float, float, float]] = None  # (delta, lat, lon)
        for seg, times in zip(timed_segments, seg_times):
            idx = bisect.bisect_left(times, target_t)
            for j in (idx - 1, idx):
                if 0 <= j < len(seg):
                    delta = abs(seg[j][0] - target_t)
                    if delta <= max_endpoint_delta_s and (best_snap is None or delta < best_snap[0]):
                        best_snap = (delta, seg[j][1], seg[j][2])
        if best_snap is not None:
            return round(best_snap[1], 6), round(best_snap[2], 6)
        return None

    candidate_epochs: List[float] = []
    if has_explicit_offset and photo_dt.tzinfo is not None:
        candidate_epochs.append(photo_dt.timestamp())
    else:
        naive = photo_dt.replace(tzinfo=None)
        try:
            tz_local = ZoneInfo(default_tz)
            candidate_epochs.append(naive.replace(tzinfo=tz_local).timestamp())
        except Exception:
            pass
        utc_ts = naive.replace(tzinfo=timezone.utc).timestamp()
        if not candidate_epochs or abs(utc_ts - candidate_epochs[0]) > 1e-3:
            candidate_epochs.append(utc_ts)

    for epoch_t in candidate_epochs:
        hit = _lookup(epoch_t)
        if hit is not None:
            return hit
    return None


