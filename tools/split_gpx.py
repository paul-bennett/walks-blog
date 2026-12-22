#!/usr/bin/env python3
"""
In-place GPX splitter: separates accidental car/bus/train sections from walking
tracks (preserving ferries) and splits walking tracks across >5 km gaps.

Usage:
    python3 tools/split_gpx.py path/to/2024-05-01.gpx [--dry-run]
    python3 tools/split_gpx.py path/to/walk.gpx --ferries-cache ~/.cache/walks-blog/osm_ferries.json

What it does:
- Inspects each input GPX file in place.
- If no transport sections and no >5 km walking gaps are found, leaves the file untouched.
- Otherwise:
    1. Moves the original file to `<file>.orig` (e.g. `2024-05-01.gpx.orig`).
    2. Writes the walking segments (including preserved ferries) back to the original
       filename (`2024-05-01.gpx`). If adjacent walking segments are >5 km apart,
       splits them into separate files (`2024-05-01.gpx`, `2024-05-01_HHMMSS.gpx`, ...).
    3. Writes any detected car/bus/train sections to `<stem>-transport.gpx`.
- Preserves all trackpoint data (<ele>, <time>, sensor <extensions>, XML namespaces)
  and track/file metadata.
- Pure Python standard library — no third-party dependencies required.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import math
import re
import shutil
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

# Reuse XML/GPX normalization & serialization helpers from import_gpx.py
sys.path.insert(0, str(Path(__file__).resolve().parent))
import import_gpx  # noqa: E402

EARTH_R_M = 6371000.0

OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

# Default UK + Ireland bounding box (matches tools/find_ferries.py)
DEFAULT_FERRY_BBOX = (49.8, -8.5, 61.0, 2.0)
BUNDLED_FERRIES_PATH = Path(__file__).resolve().parent / "data" / "osm_ferries_uk.json"
DEFAULT_FERRIES_CACHE = Path.home() / ".cache" / "walks-blog" / "osm_ferries.json"

_RE_TRAILING_HHMMSS = re.compile(r"_\d{6}$")


@dataclass
class TrackPointInfo:
    element: ET.Element
    lat: float
    lon: float
    dt: Optional[datetime.datetime]


@dataclass
class WalkChunk:
    points: List[TrackPointInfo]
    track_uid: int
    track_meta: List[ET.Element]
    seg_extensions: Optional[ET.Element]
    is_transport: bool = False
    ferry_name: Optional[str] = None
    distance_m: float = 0.0
    duration_s: float = 0.0
    max_kmh: float = 0.0

    @property
    def earliest_utc(self) -> Optional[datetime.datetime]:
        for p in self.points:
            if p.dt is not None:
                return p.dt
        return None


@dataclass
class FerryWay:
    name: str
    pts: List[Tuple[float, float]]
    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float


@dataclass
class SplitResult:
    input_path: Path
    backup_path: Optional[Path] = None
    walk_files: List[Path] = field(default_factory=list)
    transport_file: Optional[Path] = None
    walk_groups: int = 0
    transport_segments: int = 0
    ferry_segments_kept: int = 0
    changed: bool = False
    notes: List[str] = field(default_factory=list)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * EARTH_R_M * math.asin(min(1.0, math.sqrt(a)))


def _point_to_segment_m(lat: float, lon: float, a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Approximate perpendicular distance in metres from (lat, lon) to segment a-b."""
    cos_lat = math.cos(math.radians(lat))
    m_lat = 111320.0
    m_lon = 111320.0 * max(cos_lat, 1e-6)
    ax, ay = (a[1] - lon) * m_lon, (a[0] - lat) * m_lat
    bx, by = (b[1] - lon) * m_lon, (b[0] - lat) * m_lat
    dx, dy = bx - ax, by - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 < 1e-9:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / seg_len2))
    px, py = ax + t * dx, ay + t * dy
    return math.hypot(px, py)


def load_ferry_ways(
    cache_path: Optional[Path] = None,
    bbox: Tuple[float, float, float, float] = DEFAULT_FERRY_BBOX,
    fetch_if_missing: bool = True,
) -> List[FerryWay]:
    """Load OSM `way[route=ferry]` ways from cache (fetching once via Overpass if missing)."""
    raw_list: Optional[List[Dict]] = None
    if cache_path and cache_path.is_file():
        raw_list = json.loads(cache_path.read_text(encoding="utf-8"))
    elif fetch_if_missing:
        s, w, n, e = bbox
        query = f'[out:json][timeout:18];way["route"="ferry"]({s:.4f},{w:.4f},{n:.4f},{e:.4f});out tags geom;'
        data = urllib.parse.urlencode({"data": query}).encode("utf-8")
        raw_resp = None
        errors: List[str] = []
        for url in OVERPASS_URLS:
            host = urllib.parse.urlparse(url).netloc
            print(f"Fetching nearby OSM ferry routes from {host}...", file=sys.stderr, flush=True)
            try:
                req = urllib.request.Request(
                    url,
                    data=data,
                    headers={"User-Agent": "walks-blog-split-gpx/1.0", "Accept": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body = resp.read().decode("utf-8", errors="replace").strip()
                if not body:
                    raise ValueError("empty response body")
                if not body.startswith("{"):
                    snippet = re.sub(r"\s+", " ", body)[:120]
                    raise ValueError(f"non-JSON response: {snippet!r}")
                raw_resp = json.loads(body)
                break
            except Exception as exc:
                errors.append(f"{host}: {exc}")
        if raw_resp is None:
            raise RuntimeError("Overpass ferry query failed (" + "; ".join(errors) + ")")

        raw_list = []
        for el in raw_resp.get("elements") or []:
            if el.get("type") != "way":
                continue
            geom = el.get("geometry") or []
            if len(geom) < 2:
                continue
            pts = [[float(p["lat"]), float(p["lon"])] for p in geom]
            tags = el.get("tags") or {}
            name = (tags.get("name") or tags.get("operator") or f"Ferry #{el['id']}").strip()
            raw_list.append({"id": el["id"], "name": name, "pts": pts})

        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(raw_list, separators=(",", ":")), encoding="utf-8")
    else:
        return []

    ways: List[FerryWay] = []
    for item in raw_list or []:
        pts_raw = item.get("pts") or []
        if len(pts_raw) < 2:
            continue
        pts = [(float(p[0]), float(p[1])) for p in pts_raw]
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        ways.append(
            FerryWay(
                name=str(item.get("name") or "Ferry"),
                pts=pts,
                min_lat=min(lats),
                max_lat=max(lats),
                min_lon=min(lons),
                max_lon=max(lons),
            )
        )
    return ways


def match_ferry_corridor(
    pts: Sequence[TrackPointInfo],
    ferry_ways: Sequence[FerryWay],
    buffer_m: float = 350.0,
    min_match_ratio: float = 0.40,
    max_ferry_p90_kmh: float = 65.0,
    p90_kmh: float = 0.0,
) -> Optional[str]:
    """Return the matched OSM ferry name if `pts` runs along a known ferry corridor."""
    if not ferry_ways or len(pts) < 2 or p90_kmh > max_ferry_p90_kmh:
        return None

    # Sample up to 40 evenly-spaced points for fast matching
    n = len(pts)
    if n <= 40:
        sample = list(pts)
    else:
        step = (n - 1) / 39.0
        sample = [pts[int(round(i * step))] for i in range(40)]

    # Fast bounding-box pre-filter (~0.005 deg ~ 550m margin)
    lat_pad = max(0.005, buffer_m / 111000.0 * 1.5)
    lon_pad = lat_pad * 2.5
    s_lats = [p.lat for p in sample]
    s_lons = [p.lon for p in sample]
    s_min_lat, s_max_lat = min(s_lats) - lat_pad, max(s_lats) + lat_pad
    s_min_lon, s_max_lon = min(s_lons) - lon_pad, max(s_lons) + lon_pad

    nearby_ways = [
        fw
        for fw in ferry_ways
        if not (fw.max_lat < s_min_lat or fw.min_lat > s_max_lat or fw.max_lon < s_min_lon or fw.min_lon > s_max_lon)
    ]
    if not nearby_ways:
        return None

    matched_count = 0
    way_hits: Dict[str, int] = {}
    for pt in sample:
        best_dist = float("inf")
        best_name: Optional[str] = None
        for fw in nearby_ways:
            if (
                pt.lat < fw.min_lat - lat_pad
                or pt.lat > fw.max_lat + lat_pad
                or pt.lon < fw.min_lon - lon_pad
                or pt.lon > fw.max_lon + lon_pad
            ):
                continue
            for idx in range(1, len(fw.pts)):
                d = _point_to_segment_m(pt.lat, pt.lon, fw.pts[idx - 1], fw.pts[idx])
                if d < best_dist:
                    best_dist = d
                    best_name = fw.name
        if best_dist <= buffer_m and best_name is not None:
            matched_count += 1
            way_hits[best_name] = way_hits.get(best_name, 0) + 1

    if matched_count >= 2 and (matched_count / len(sample)) >= min_match_ratio:
        return max(way_hits.items(), key=lambda kv: kv[1])[0]
    return None


def _compute_step_metrics(
    pts: Sequence[TrackPointInfo],
    window_sec: float = 30.0,
) -> Tuple[List[float], List[float], List[float], List[float]]:
    """Return (step_dist_m, step_dt_s, inst_kmh, rolling_kmh) for each step i -> i+1."""
    m = len(pts) - 1
    if m <= 0:
        return [], [], [], []

    dists = [0.0] * m
    dts = [0.0] * m
    inst = [0.0] * m

    for i in range(m):
        dists[i] = haversine_m(pts[i].lat, pts[i].lon, pts[i + 1].lat, pts[i + 1].lon)
        t0, t1 = pts[i].dt, pts[i + 1].dt
        if t0 is not None and t1 is not None:
            dt = (t1 - t0).total_seconds()
            if dt > 0:
                dts[i] = dt
                inst[i] = (dists[i] / 1000.0) / (dt / 3600.0)

    # Smoothed rolling speed over +/- window_sec/2 around each step
    rolling = [0.0] * m
    half_win = window_sec / 2.0
    for i in range(m):
        if dts[i] <= 0:
            continue
        # Don't smear across large stationary gaps (>180s)
        if dts[i] > 180.0:
            rolling[i] = inst[i]
            continue

        total_d = dists[i]
        total_t = dts[i]
        lo = i - 1
        while lo >= 0 and total_t < window_sec and dts[lo] > 0 and dts[lo] <= 180.0:
            if (pts[i].dt - pts[lo].dt).total_seconds() > half_win and total_t >= window_sec:
                break
            total_d += dists[lo]
            total_t += dts[lo]
            lo -= 1
        hi = i + 1
        while hi < m and total_t < window_sec and dts[hi] > 0 and dts[hi] <= 180.0:
            total_d += dists[hi]
            total_t += dts[hi]
            hi += 1

        rolling[i] = (total_d / 1000.0) / (total_t / 3600.0) if total_t > 0 else 0.0

    return dists, dts, inst, rolling


def classify_segment_transport(
    pts: Sequence[TrackPointInfo],
    ferry_ways: Sequence[FerryWay],
    max_walk_kmh: float = 15.0,
    boundary_kmh: float = 9.0,
    min_transport_sec: float = 60.0,
    min_transport_m: float = 300.0,
    bridge_gap_sec: float = 300.0,
    bridge_gap_m: float = 250.0,
    ferry_buffer_m: float = 350.0,
    ferry_loader: Optional[Callable[[Tuple[float, float, float, float]], Sequence[FerryWay]]] = None,
) -> List[Tuple[int, int, bool, Optional[str], float, float, float]]:
    """Split a point list into contiguous (start_idx, end_idx_incl, is_transport, ferry_name, dist_m, dur_s, max_kmh).

    Untimed segments (fewer than 2 timed points) are returned untouched as a single walking chunk.
    """
    n = len(pts)
    if n < 2 or sum(1 for p in pts if p.dt is not None) < 2:
        return [(0, n - 1, False, None, 0.0, 0.0, 0.0)]

    dists, dts, inst, rolling = _compute_step_metrics(pts)
    m = len(dists)

    # 1. Find raw high-speed step runs
    raw_runs: List[Tuple[int, int]] = []
    i = 0
    while i < m:
        if rolling[i] >= max_walk_kmh and dts[i] > 0:
            start = i
            while i < m and rolling[i] >= max_walk_kmh and dts[i] > 0:
                i += 1
            end = i - 1  # inclusive step index
            run_d = sum(dists[start : end + 1])
            run_t = sum(dts[start : end + 1])
            if (run_t >= min_transport_sec and run_d >= min_transport_m) or (
                run_d >= min_transport_m * 1.5 and (run_d / 1000.0) / max(run_t / 3600.0, 1e-6) >= max_walk_kmh
            ):
                raw_runs.append((start, end))
        else:
            i += 1

    if not raw_runs:
        total_d = sum(dists)
        total_t = sum(dts)
        return [(0, n - 1, False, None, total_d, total_t, max(rolling, default=0.0))]

    # 2. Bridge brief stops (traffic lights, bus/train stops) between confirmed transport runs
    merged_runs: List[Tuple[int, int]] = [raw_runs[0]]
    for s, e in raw_runs[1:]:
        prev_s, prev_e = merged_runs[-1]
        gap_d = sum(dists[prev_e + 1 : s])
        gap_t = sum(dts[prev_e + 1 : s])
        if gap_t <= bridge_gap_sec and gap_d <= bridge_gap_m:
            merged_runs[-1] = (prev_s, e)
        else:
            merged_runs.append((s, e))

    # 3. Expand each transport run outward to the nearest stop / speed transition (~boundary_kmh)
    expanded_runs: List[Tuple[int, int]] = []
    for s, e in merged_runs:
        while s > 0 and dts[s - 1] > 0 and dts[s - 1] <= 60.0 and rolling[s - 1] >= boundary_kmh:
            s -= 1
        while e + 1 < m and dts[e + 1] > 0 and dts[e + 1] <= 60.0 and rolling[e + 1] >= boundary_kmh:
            e += 1
        if expanded_runs and s <= expanded_runs[-1][1] + 1:
            expanded_runs[-1] = (expanded_runs[-1][0], max(expanded_runs[-1][1], e))
        else:
            expanded_runs.append((s, e))

    # 4. Check each candidate transport run against OSM ferry corridors
    active_ferries: Sequence[FerryWay] = ferry_ways
    if not active_ferries and ferry_loader is not None and expanded_runs:
        cand_lats = [pts[k].lat for s, e in expanded_runs for k in range(s, e + 2)]
        cand_lons = [pts[k].lon for s, e in expanded_runs for k in range(s, e + 2)]
        pad = 0.05  # ~5.5 km margin around candidate transport segments
        bbox = (min(cand_lats) - pad, min(cand_lons) - pad, max(cand_lats) + pad, max(cand_lons) + pad)
        active_ferries = ferry_loader(bbox)

    step_is_transport = [False] * m
    ferry_spans: List[Tuple[int, int, str]] = []
    for s, e in expanded_runs:
        run_pts = pts[s : e + 2]
        run_speeds = sorted(r for r in rolling[s : e + 1] if r > 0)
        p90 = run_speeds[int(0.9 * (len(run_speeds) - 1))] if run_speeds else 0.0
        ferry_name = match_ferry_corridor(
            run_pts,
            active_ferries,
            buffer_m=ferry_buffer_m,
            p90_kmh=p90,
        )
        if ferry_name is not None:
            ferry_spans.append((s, e, ferry_name))
        else:
            for k in range(s, e + 1):
                step_is_transport[k] = True

    if not any(step_is_transport):
        total_d = sum(dists)
        total_t = sum(dts)
        ferry_label = ferry_spans[0][2] if ferry_spans else None
        return [(0, n - 1, False, ferry_label, total_d, total_t, max(rolling, default=0.0))]

    # 5. Partition into contiguous walk / transport spans (point index ranges)
    result: List[Tuple[int, int, bool, Optional[str], float, float, float]] = []
    k = 0
    while k < m:
        is_tr = step_is_transport[k]
        s = k
        while k < m and step_is_transport[k] == is_tr:
            k += 1
        e = k - 1  # inclusive step index; covers points [s .. e+1]
        p_start = s
        p_end = e + 1
        span_d = sum(dists[s : e + 1])
        span_t = sum(dts[s : e + 1])
        span_max = max(rolling[s : e + 1], default=0.0)
        matched_ferry = None
        if not is_tr:
            for fs, fe, fname in ferry_spans:
                if not (fe < s or fs > e):
                    matched_ferry = fname
                    break
        result.append((p_start, p_end, is_tr, matched_ferry, span_d, span_t, span_max))

    return result


def _group_walk_chunks_by_gap(chunks: List[WalkChunk], split_gap_km: float) -> List[List[WalkChunk]]:
    """Split chronologically sorted walking chunks into groups whenever adjacent gap > split_gap_km."""
    if not chunks:
        return []
    if split_gap_km <= 0:
        return [chunks]

    max_dt = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)
    ordered = sorted(chunks, key=lambda c: (c.earliest_utc or max_dt, c.track_uid))
    threshold_m = split_gap_km * 1000.0

    groups: List[List[WalkChunk]] = [[ordered[0]]]
    for ch in ordered[1:]:
        prev_pt = groups[-1][-1].points[-1]
        curr_pt = ch.points[0]
        gap_m = haversine_m(prev_pt.lat, prev_pt.lon, curr_pt.lat, curr_pt.lon)
        if gap_m > threshold_m:
            groups.append([ch])
        else:
            groups[-1].append(ch)
    return groups


def _chunks_to_gpx_doc(
    doc_name: str,
    chunks: Sequence[WalkChunk],
    file_meta: Dict[str, ET.Element],
) -> ET.Element:
    """Convert WalkChunks into a GPX 1.1 XML root element via import_gpx._build_gpx_document."""
    grouped: Dict[int, Tuple[List[ET.Element], List[import_gpx.SegmentRecord]]] = {}
    order: List[int] = []

    for ch in chunks:
        pts_els = [p.element for p in ch.points]
        seg_rec = import_gpx.SegmentRecord(
            day=None,
            points=pts_els,
            keys=[],
            has_all_timestamps=all(p.dt is not None for p in ch.points),
            earliest_utc=ch.earliest_utc,
            richness=0,
            seg_extensions=ch.seg_extensions,
            track_uid=ch.track_uid,
            track_meta=ch.track_meta,
            file_meta=file_meta,
            source_file=Path(),
        )
        if ch.track_uid not in grouped:
            grouped[ch.track_uid] = (ch.track_meta, [])
            order.append(ch.track_uid)
        grouped[ch.track_uid][1].append(seg_rec)

    tracks_list = [grouped[uid] for uid in order]
    return import_gpx._build_gpx_document(doc_name, tracks_list, file_meta)


def _walk_group_filename(
    original_path: Path,
    group_idx: int,
    group: Sequence[WalkChunk],
    tz: ZoneInfo,
    used: set[Path],
) -> Path:
    """First walking group keeps the original filename; additional groups get _HHMMSS (or -2)."""
    if group_idx == 0:
        used.add(original_path)
        return original_path

    base_stem = _RE_TRAILING_HHMMSS.sub("", original_path.stem)
    first_dt = group[0].earliest_utc
    if first_dt is not None:
        hhmmss = first_dt.astimezone(tz).strftime("%H%M%S")
        candidate = original_path.with_name(f"{base_stem}_{hhmmss}{original_path.suffix}")
        if candidate not in used and not candidate.exists():
            used.add(candidate)
            return candidate

    idx = group_idx + 1
    while True:
        candidate = original_path.with_name(f"{original_path.stem}-{idx}{original_path.suffix}")
        if candidate not in used and not candidate.exists():
            used.add(candidate)
            return candidate
        idx += 1


def split_gpx_file(
    gpx_path: Path,
    ferry_ways: Sequence[FerryWay],
    max_walk_kmh: float = 15.0,
    boundary_kmh: float = 9.0,
    min_transport_sec: float = 60.0,
    min_transport_m: float = 300.0,
    bridge_gap_sec: float = 300.0,
    bridge_gap_m: float = 250.0,
    ferry_buffer_m: float = 350.0,
    split_gap_km: float = 5.0,
    timezone_name: str = "UTC",
    dry_run: bool = False,
    overwrite: bool = False,
    verbose: bool = False,
    ferry_loader: Optional[Callable[[Tuple[float, float, float, float]], Sequence[FerryWay]]] = None,
) -> SplitResult:
    """Inspect a GPX file and split transport sections and >5 km walking gaps in-place."""
    if not gpx_path.is_file():
        raise FileNotFoundError(f"GPX file does not exist: {gpx_path}")

    tz = ZoneInfo(timezone_name)
    raw_bytes = gpx_path.read_bytes()
    root, file_ns, was_recovered = import_gpx._parse_gpx_with_namespaces(raw_bytes)
    file_meta = import_gpx._extract_file_metadata(root)

    res = SplitResult(input_path=gpx_path)
    if was_recovered:
        res.notes.append("Recovered truncated GPX XML")

    walk_chunks: List[WalkChunk] = []
    transport_chunks: List[WalkChunk] = []
    track_counter = 0

    for child in root:
        _, cname = import_gpx._split_tag(child.tag)
        if cname != "trk":
            continue
        track_counter += 1
        trk_meta = import_gpx._extract_track_metadata(child)

        for trk_child in child:
            _, tname = import_gpx._split_tag(trk_child.tag)
            if tname != "trkseg":
                continue

            seg_ext_raw = import_gpx._find_child(trk_child, "extensions")
            seg_ext = import_gpx._normalize_gpx_element(seg_ext_raw) if seg_ext_raw is not None else None

            pts: List[TrackPointInfo] = []
            for pt_el in trk_child:
                _, pname = import_gpx._split_tag(pt_el.tag)
                if pname != "trkpt":
                    continue
                norm_pt, _ = import_gpx._normalize_trkpt(pt_el)
                try:
                    lat = float(norm_pt.attrib["lat"])
                    lon = float(norm_pt.attrib["lon"])
                except (KeyError, ValueError):
                    continue
                time_el = import_gpx._find_child(norm_pt, "time")
                dt = import_gpx._parse_timestamp(time_el.text if time_el is not None else None)
                pts.append(TrackPointInfo(element=norm_pt, lat=lat, lon=lon, dt=dt))

            if not pts:
                continue

            spans = classify_segment_transport(
                pts,
                ferry_ways=ferry_ways,
                max_walk_kmh=max_walk_kmh,
                boundary_kmh=boundary_kmh,
                min_transport_sec=min_transport_sec,
                min_transport_m=min_transport_m,
                bridge_gap_sec=bridge_gap_sec,
                bridge_gap_m=bridge_gap_m,
                ferry_buffer_m=ferry_buffer_m,
                ferry_loader=ferry_loader,
            )
            for s_idx, e_idx, is_tr, ferry_name, dist_m, dur_s, max_kmh in spans:
                sub_pts = pts[s_idx : e_idx + 1]
                if not sub_pts:
                    continue
                chunk = WalkChunk(
                    points=sub_pts,
                    track_uid=track_counter,
                    track_meta=[copy.deepcopy(m) for m in trk_meta],
                    seg_extensions=copy.deepcopy(seg_ext) if seg_ext is not None else None,
                    is_transport=is_tr,
                    ferry_name=ferry_name,
                    distance_m=dist_m,
                    duration_s=dur_s,
                    max_kmh=max_kmh,
                )
                if is_tr:
                    transport_chunks.append(chunk)
                    avg_kmh = (dist_m / 1000.0) / (dur_s / 3600.0) if dur_s > 0 else 0.0
                    res.notes.append(
                        f"transport: {dist_m / 1000.0:.2f} km in {dur_s / 60.0:.1f} min "
                        f"(avg {avg_kmh:.1f} km/h, max {max_kmh:.1f} km/h, {len(sub_pts)} pts)"
                    )
                else:
                    walk_chunks.append(chunk)
                    if ferry_name:
                        res.ferry_segments_kept += 1
                        res.notes.append(f"ferry kept: matched OSM '{ferry_name}' ({len(sub_pts)} pts)")

    walk_groups = _group_walk_chunks_by_gap(walk_chunks, split_gap_km=split_gap_km)
    res.walk_groups = len(walk_groups)
    res.transport_segments = len(transport_chunks)

    needs_split = len(transport_chunks) > 0 or len(walk_groups) > 1
    if not needs_split:
        if verbose or dry_run:
            print(f"[unchanged] {gpx_path} (no transport sections and no >{split_gap_km:g} km gaps)")
            for note in res.notes:
                print(f"  - {note}")
        return res

    res.changed = True
    backup_path = gpx_path.with_name(gpx_path.name + ".orig")
    if not dry_run and backup_path.exists() and not overwrite:
        raise FileExistsError(
            f"Backup file already exists: {backup_path} (pass --overwrite to replace it)"
        )
    res.backup_path = backup_path

    used_paths: set[Path] = set()
    planned_walks: List[Tuple[Path, List[WalkChunk]]] = []
    for idx, group in enumerate(walk_groups):
        out_p = _walk_group_filename(gpx_path, idx, group, tz, used_paths)
        planned_walks.append((out_p, group))
        res.walk_files.append(out_p)

    transport_path: Optional[Path] = None
    if transport_chunks:
        transport_path = gpx_path.with_name(f"{gpx_path.stem}-transport{gpx_path.suffix}")
        res.transport_file = transport_path

    prefix = "[dry-run] " if dry_run else ""
    print(f"{prefix}Splitting {gpx_path}:")
    for note in res.notes:
        print(f"  - {note}")
    if len(walk_groups) > 1:
        print(f"  - walking segments split into {len(walk_groups)} files (gap > {split_gap_km:g} km)")
    print(f"  -> backup:    {backup_path}")
    for out_p, grp in planned_walks:
        n_pts = sum(len(c.points) for c in grp)
        print(f"  -> walk:      {out_p} ({len(grp)} segment(s), {n_pts} pts)")
    if transport_path is not None:
        n_pts = sum(len(c.points) for c in transport_chunks)
        print(f"  -> transport: {transport_path} ({len(transport_chunks)} segment(s), {n_pts} pts)")

    if not dry_run:
        shutil.move(str(gpx_path), str(backup_path))
        for out_p, grp in planned_walks:
            doc = _chunks_to_gpx_doc(out_p.stem, grp, file_meta)
            import_gpx._write_gpx_file(doc, out_p, file_ns)
        if transport_path is not None:
            doc = _chunks_to_gpx_doc(transport_path.stem, transport_chunks, file_meta)
            import_gpx._write_gpx_file(doc, transport_path, file_ns)

    return res


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Split car/bus/train transport sections out of a GPX file in-place (keeping ferries) "
            "and split walking tracks across >5 km gaps. Moves the original to <file>.orig."
        )
    )
    parser.add_argument("gpx_files", nargs="+", type=Path, help="One or more GPX files to process in-place")
    parser.add_argument(
        "--max-walk-kmh",
        type=float,
        default=15.0,
        help="Sustained rolling speed (km/h) above which motion is classified as transport (default: 15.0)",
    )
    parser.add_argument(
        "--boundary-kmh",
        type=float,
        default=9.0,
        help="Speed (km/h) used to trim acceleration/braking tails around transport runs (default: 9.0)",
    )
    parser.add_argument(
        "--min-transport-sec",
        type=float,
        default=60.0,
        help="Minimum sustained duration (seconds) for a transport run (default: 60)",
    )
    parser.add_argument(
        "--min-transport-m",
        type=float,
        default=300.0,
        help="Minimum distance (metres) for a transport run (default: 300)",
    )
    parser.add_argument(
        "--split-gap-km",
        type=float,
        default=5.0,
        help="Split walking segments into separate files when adjacent gap exceeds this distance in km (default: 5.0; 0 to disable)",
    )
    parser.add_argument(
        "--ferries-cache",
        type=Path,
        default=DEFAULT_FERRIES_CACHE,
        help=f"Optional custom cached OSM route=ferry JSON (falls back to bundled UK & Ireland dataset)",
    )
    parser.add_argument(
        "--fetch-ferries",
        action="store_true",
        help="Query Overpass API lazily for nearby ferry routes instead of using the bundled UK & Ireland dataset",
    )
    parser.add_argument(
        "--no-ferries",
        action="store_true",
        help="Disable OSM ferry corridor protection",
    )
    parser.add_argument(
        "--timezone",
        default="UTC",
        help="IANA timezone for _HHMMSS suffixes when splitting walking files (default: UTC)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow overwriting an existing .gpx.orig backup file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview splits without moving or writing any files",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Also print unchanged files",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    ferry_ways: List[FerryWay] = []
    ferry_loader: Optional[Callable[[Tuple[float, float, float, float]], Sequence[FerryWay]]] = None
    if not args.no_ferries:
        local_cache: Optional[Path] = None
        if not args.fetch_ferries:
            if args.ferries_cache and args.ferries_cache.is_file():
                local_cache = args.ferries_cache
            elif BUNDLED_FERRIES_PATH.is_file():
                local_cache = BUNDLED_FERRIES_PATH

        if local_cache is not None:
            try:
                ferry_ways = load_ferry_ways(cache_path=local_cache, fetch_if_missing=False)
            except Exception as exc:
                print(
                    f"WARNING: Could not read ferry dataset {local_cache} ({exc}); continuing without ferry protection.",
                    file=sys.stderr,
                )
        else:
            bbox_cache: Dict[Tuple[float, float, float, float], List[FerryWay]] = {}
            warned = False

            def _lazy_load_ferries(bbox: Tuple[float, float, float, float]) -> Sequence[FerryWay]:
                nonlocal warned
                key = tuple(round(v, 2) for v in bbox)  # type: ignore[assignment]
                if key in bbox_cache:
                    return bbox_cache[key]
                try:
                    ways = load_ferry_ways(cache_path=None, bbox=bbox, fetch_if_missing=True)
                    bbox_cache[key] = ways
                    return ways
                except Exception as exc:
                    if not warned:
                        print(
                            f"WARNING: Could not load OSM ferry routes ({exc}); continuing without ferry protection "
                            "(pass --no-ferries to silence or provide a cached --ferries-cache).",
                            file=sys.stderr,
                        )
                        warned = True
                    bbox_cache[key] = []
                    return []

            ferry_loader = _lazy_load_ferries

    exit_code = 0
    for gpx_path in args.gpx_files:
        try:
            split_gpx_file(
                gpx_path=gpx_path,
                ferry_ways=ferry_ways,
                max_walk_kmh=args.max_walk_kmh,
                boundary_kmh=args.boundary_kmh,
                min_transport_sec=args.min_transport_sec,
                min_transport_m=args.min_transport_m,
                split_gap_km=args.split_gap_km,
                timezone_name=args.timezone,
                dry_run=args.dry_run,
                overwrite=args.overwrite,
                verbose=args.verbose,
                ferry_loader=ferry_loader,
            )
        except (FileNotFoundError, FileExistsError, ET.ParseError) as exc:
            print(f"Error processing {gpx_path}: {exc}", file=sys.stderr)
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
