#!/usr/bin/env python3
"""
Deduplicate a directory tree of GPX files and organize tracks into one GPX file per day.

Usage:
    python3 tools/import_gpx.py <input_dir> <output_dir> [options]

Output layout:
    <output_dir>/
      YYYY/
        YYYY-MM/
          YYYY-MM-DD.gpx
          YYYY-MM-DD_HHMMSS.gpx  (only if multiple files are needed for a day)
      undated/
        undated.gpx          (only if tracks without point timestamps are found)

Features:
- Recursively scans <input_dir> for *.gpx files (case-insensitive, skipping macOS ._ files).
- Deduplicates at three levels:
    1. Byte-identical files (SHA-256).
    2. Identical track segments across files (normalized lat/lon/UTC time, keeping the
       richest copy with the most point data/extensions and enriching any missing fields).
    3. Strict-subset track segments whose timestamped points are already fully contained
       in a longer segment on the same day (enriching the longer segment before dropping).
- Preserves all trackpoint data (<ele>, <time>, <extensions> such as heart rate, cadence,
  temperature, etc., and XML namespace prefixes) as well as track and file metadata.
- Ignores waypoints (<wpt>) and planned routes (<rte>).
- Splits midnight-crossing segments across calendar days in the chosen timezone (default UTC).
- Pure Python standard library — no third-party dependencies required.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import io
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

GPX_11_NS = "http://www.topografix.com/GPX/1/1"
GPX_10_NS = "http://www.topografix.com/GPX/1/0"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

# Any trackpoint timestamp earlier than 1990 (e.g. Unix epoch 1970-01-01 or
# Garmin epoch 1989-12-31) is treated as bogus/unset.
MIN_VALID_YEAR = 1990

_MONTH_ABBR = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
_RE_DATE_SEP = re.compile(r"(?<!\d)(\d{4})[-_.](\d{2})[-_.](\d{2})(?!\d)")
_RE_DATE_COMPACT = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
_RE_DATE_GARMIN = re.compile(
    r"(?<!\d)(\d{1,2})[-_ ](JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[-_ ](\d{2,4})(?!\d)",
    re.IGNORECASE,
)

WELL_KNOWN_PREFIXES: Dict[str, str] = {
    GPX_11_NS: "",
    XSI_NS: "xsi",
    "http://www.garmin.com/xmlschemas/TrackPointExtension/v1": "gpxtpx",
    "http://www.garmin.com/xmlschemas/TrackPointExtension/v2": "gpxtpx",
    "http://www.garmin.com/xmlschemas/GpxExtensions/v3": "gpxx",
    "http://www.garmin.com/xmlschemas/WaypointExtension/v1": "wptx1",
    "http://www.cluetrust.com/XML/GPXDATA/1/0": "gpxdata",
}

# Track-level metadata child tags in GPX 1.1 order (excluding <trkseg>)
TRK_META_TAGS = ("name", "cmt", "desc", "src", "link", "number", "type", "extensions")

# Point-level canonical key:
#   Timed point:   (lat6, lon6, utc_iso_str, None)
#   Untimed point: (lat6, lon6, None, ele1_or_none)
PointKey = Tuple[float, float, Optional[str], Optional[float]]


@dataclass
class SegmentRecord:
    """A single day-scoped <trkseg> with its canonical point keys and parent track info."""

    day: Optional[str]  # "YYYY-MM-DD" or None if undated
    points: List[ET.Element]
    keys: List[PointKey]
    has_all_timestamps: bool
    earliest_utc: Optional[datetime.datetime]
    richness: int
    seg_extensions: Optional[ET.Element]
    track_uid: int
    track_meta: List[ET.Element]
    file_meta: Dict[str, ET.Element]
    source_file: Path


@dataclass
class PostRecord:
    """A Hugo page bundle under content/posts/ indexed for GPX matching."""

    day: str  # "YYYY-MM-DD"
    bundle_dir: Path
    slug: str
    title: str
    is_walk: bool
    has_track: bool


@dataclass
class ImportStats:
    files_found: int = 0
    files_identical_skipped: int = 0
    files_recovered: int = 0
    files_parse_errors: int = 0
    waypoints_ignored: int = 0
    routes_ignored: int = 0
    segments_read: int = 0
    segments_empty_skipped: int = 0
    segments_exact_dupes_dropped: int = 0
    segments_subset_dupes_dropped: int = 0
    segments_kept: int = 0
    points_kept: int = 0
    bogus_timestamps_stripped: int = 0
    segments_dated_from_filename: int = 0
    days_written: int = 0
    files_written: int = 0
    posts_matched: int = 0
    files_written_to_posts: int = 0
    files_written_to_unposted: int = 0
    days_skipped_existing_track: int = 0
    days_ambiguous_posts: int = 0
    undated_segments: int = 0
    warnings: List[str] = field(default_factory=list)


def _split_tag(tag: str) -> Tuple[str, str]:
    """Split '{uri}local' into (uri, local). Returns ('', tag) if unnamespaced."""
    if tag.startswith("{"):
        end = tag.find("}")
        if end != -1:
            return tag[1:end], tag[end + 1 :]
    return "", tag


def _gpx_tag(local: str) -> str:
    return f"{{{GPX_11_NS}}}{local}"


def _normalize_gpx_element(el: ET.Element, inside_extensions: bool = False) -> ET.Element:
    """Deep-copy an element, promoting GPX 1.0 or unnamespaced GPX tags to GPX 1.1.

    Elements inside <extensions> are preserved verbatim with their original namespaces.
    """
    ns, local = _split_tag(el.tag)
    if inside_extensions:
        new_tag = el.tag
        child_in_ext = True
    else:
        if ns in ("", GPX_10_NS, GPX_11_NS):
            new_tag = _gpx_tag(local)
        else:
            new_tag = el.tag
        child_in_ext = local == "extensions"

    new_el = ET.Element(new_tag, dict(el.attrib))
    new_el.text = el.text
    new_el.tail = None
    for child in el:
        new_el.append(_normalize_gpx_element(child, inside_extensions=child_in_ext))
    return new_el


def _normalize_trkpt(pt_el: ET.Element) -> Tuple[ET.Element, bool]:
    """Normalize a <trkpt> to GPX 1.1.

    Promotes non-standard time/ele attributes to child elements, normalizes
    space-separated ISO timestamps, and strips bogus pre-1990 timestamps (such
    as Unix epoch 1970-01-01 or Garmin epoch 1989-12-31).

    Returns (normalized_element, stripped_bogus_timestamp).
    """
    norm = _normalize_gpx_element(pt_el)
    stripped_bogus = False

    ele_attr = norm.attrib.pop("ele", None)
    if ele_attr is not None and ele_attr.strip() and _find_child(norm, "ele") is None:
        ele_el = ET.Element(_gpx_tag("ele"))
        ele_el.text = ele_attr.strip()
        norm.insert(0, ele_el)

    time_attr = norm.attrib.pop("time", None)
    if time_attr is not None and time_attr.strip() and _find_child(norm, "time") is None:
        dt = _parse_timestamp(time_attr)
        if dt is not None and dt.year < MIN_VALID_YEAR:
            stripped_bogus = True
        else:
            time_el = ET.Element(_gpx_tag("time"))
            time_el.text = _canonical_utc_str(dt) if dt is not None else time_attr.strip()
            insert_idx = 1 if len(norm) > 0 and _split_tag(norm[0].tag)[1] == "ele" else 0
            norm.insert(insert_idx, time_el)
    else:
        time_el = _find_child(norm, "time")
        if time_el is not None and time_el.text:
            dt = _parse_timestamp(time_el.text)
            if dt is not None and dt.year < MIN_VALID_YEAR:
                norm.remove(time_el)
                stripped_bogus = True
            elif dt is not None and " " in time_el.text.strip():
                time_el.text = _canonical_utc_str(dt)

    return norm, stripped_bogus


def _parse_timestamp(raw: Optional[str]) -> Optional[datetime.datetime]:
    """Parse an ISO-8601 GPX timestamp into a timezone-aware UTC datetime."""
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        # Handle occasional trailing 'Z' with spaces or non-standard fractional precision
        if text.endswith(("Z", "z")):
            try:
                dt = datetime.datetime.fromisoformat(text[:-1] + "+00:00")
            except ValueError:
                return None
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _canonical_utc_str(dt: datetime.datetime) -> str:
    """Canonical UTC ISO string so 09:00:00Z, 09:00:00.000Z, and 10:00:00+01:00 match."""
    dt_utc = dt.astimezone(datetime.timezone.utc)
    if dt_utc.microsecond == 0:
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    frac = f"{dt_utc.microsecond:06d}".rstrip("0")
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S") + f".{frac}Z"


def _find_child(el: ET.Element, local: str) -> Optional[ET.Element]:
    """Find first direct child with the given local tag name (any GPX namespace)."""
    for child in el:
        _, cname = _split_tag(child.tag)
        if cname == local:
            return child
    return None


def _point_richness(pt: ET.Element) -> int:
    """Score how much data a <trkpt> carries so deduplication prefers richer copies."""
    score = 0
    for child in pt:
        _, cname = _split_tag(child.tag)
        if cname == "extensions":
            # Weight extension subtrees higher than bare tags
            ext_descendants = sum(1 for _ in child.iter()) - 1
            score += 5 + ext_descendants * 3
        elif cname == "ele":
            score += 3
        else:
            score += 1
    return score


def _track_meta_richness(meta: Sequence[ET.Element]) -> int:
    return sum(1 + sum(1 for _ in el.iter()) for el in meta)


def _make_point_key(pt: ET.Element) -> Tuple[Optional[PointKey], Optional[datetime.datetime]]:
    """Build canonical dedup key and parsed UTC timestamp for a <trkpt>."""
    lat_raw = pt.attrib.get("lat")
    lon_raw = pt.attrib.get("lon")
    if lat_raw is None or lon_raw is None:
        return None, None
    try:
        lat = round(float(lat_raw), 6)
        lon = round(float(lon_raw), 6)
    except ValueError:
        return None, None

    time_el = _find_child(pt, "time")
    dt = _parse_timestamp(time_el.text if time_el is not None else None)
    if dt is not None:
        return (lat, lon, _canonical_utc_str(dt), None), dt

    ele_el = _find_child(pt, "ele")
    ele_val: Optional[float] = None
    if ele_el is not None and ele_el.text:
        try:
            ele_val = round(float(ele_el.text.strip()), 1)
        except ValueError:
            ele_val = None
    return (lat, lon, None, ele_val), None


def _enrich_point(target: ET.Element, donor: ET.Element) -> None:
    """Copy any missing child elements (or missing extension children) from donor into target."""
    existing_tags = {_split_tag(c.tag)[1]: c for c in target}
    for dchild in donor:
        _, dname = _split_tag(dchild.tag)
        if dname not in existing_tags:
            target.append(copy.deepcopy(dchild))
            existing_tags[dname] = target[-1]
        elif dname == "extensions":
            target_ext = existing_tags["extensions"]
            target_ext_tags = {c.tag for c in target_ext}
            for ext_child in dchild:
                if ext_child.tag not in target_ext_tags:
                    target_ext.append(copy.deepcopy(ext_child))
                    target_ext_tags.add(ext_child.tag)


def _enrich_segment_from_donor(target: SegmentRecord, donor: SegmentRecord) -> None:
    """Enrich points in target segment using matching points from a duplicate donor segment."""
    donor_by_key: Dict[PointKey, ET.Element] = {}
    for key, pt in zip(donor.keys, donor.points):
        if key not in donor_by_key:
            donor_by_key[key] = pt
    for key, pt in zip(target.keys, target.points):
        dpt = donor_by_key.get(key)
        if dpt is not None:
            _enrich_point(pt, dpt)
    if target.seg_extensions is None and donor.seg_extensions is not None:
        target.seg_extensions = copy.deepcopy(donor.seg_extensions)
    if not target.track_meta and donor.track_meta:
        target.track_meta = [copy.deepcopy(el) for el in donor.track_meta]


def _discover_gpx_files(input_dir: Path) -> List[Path]:
    """Recursively find all *.gpx files (case-insensitive), ignoring macOS ._ resource forks."""
    found: List[Path] = []
    for path in input_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.name.startswith("._"):
            continue
        if path.suffix.lower() == ".gpx":
            found.append(path)
    found.sort(key=lambda p: p.relative_to(input_dir).as_posix())
    return found


def _iterparse_bytes(raw_bytes: bytes) -> Tuple[ET.Element, Dict[str, str]]:
    """Parse GPX XML bytes and return (root, {uri: prefix})."""
    ns_map: Dict[str, str] = {}
    root: Optional[ET.Element] = None
    for event, elem in ET.iterparse(io.BytesIO(raw_bytes), events=("start", "start-ns")):
        if event == "start-ns":
            prefix, uri = elem
            if uri and uri not in (GPX_10_NS, GPX_11_NS):
                if prefix and uri not in ns_map:
                    ns_map[uri] = prefix
        elif event == "start" and root is None:
            root = elem
    if root is None:
        raise ET.ParseError("Empty XML document")
    return root, ns_map


def _repair_truncated_gpx(raw_bytes: bytes) -> Optional[bytes]:
    """Attempt to recover a GPX file truncated mid-write by trimming to the last complete element."""
    text = raw_bytes.decode("utf-8", errors="ignore")
    # Find the rightmost complete trackpoint, segment, or track closing tag
    markers = [
        ("</trkpt>", "</trkseg></trk></gpx>"),
        ("</trkseg>", "</trk></gpx>"),
        ("</trk>", "</gpx>"),
    ]
    candidates: List[Tuple[int, str, str]] = []
    for marker, suffix in markers:
        pos = text.rfind(marker)
        if pos != -1:
            candidates.append((pos + len(marker), marker, suffix))

    # Also support self-closing <trkpt .../> elements if truncated mid-point
    last_self_close = None
    for m in re.finditer(r"<trkpt\b[^>]*/>", text):
        last_self_close = m.end()
    if last_self_close is not None:
        candidates.append((last_self_close, "<trkpt.../>", "</trkseg></trk></gpx>"))

    candidates.sort(key=lambda c: c[0], reverse=True)
    for cut_pos, _, suffix in candidates:
        repaired = (text[:cut_pos] + suffix).encode("utf-8")
        try:
            _iterparse_bytes(repaired)
            return repaired
        except ET.ParseError:
            continue
    return None


def _parse_gpx_with_namespaces(raw_bytes: bytes) -> Tuple[ET.Element, Dict[str, str], bool]:
    """Parse GPX bytes and return (root, {uri: prefix}, was_recovered)."""
    try:
        root, ns_map = _iterparse_bytes(raw_bytes)
        return root, ns_map, False
    except ET.ParseError:
        repaired = _repair_truncated_gpx(raw_bytes)
        if repaired is not None:
            root, ns_map = _iterparse_bytes(repaired)
            return root, ns_map, True
        raise


def _extract_date_from_filename(path: Path) -> Optional[str]:
    """Extract a single unambiguous YYYY-MM-DD date (>= 1990) from a GPX filename stem.

    Supports YYYY-MM-DD / YYYY_MM_DD / YYYY.MM.DD, compact YYYYMMDD, and Garmin
    DD-MMM-YY / DD-MMM-YYYY formats. Returns None if zero or multiple distinct dates match.
    """
    stem = path.stem

    def _valid(year: int, month: int, day: int) -> Optional[str]:
        if not (MIN_VALID_YEAR <= year <= 2099):
            return None
        try:
            return datetime.date(year, month, day).isoformat()
        except ValueError:
            return None

    for pattern in (_RE_DATE_SEP, _RE_DATE_COMPACT):
        dates: Set[str] = set()
        for m in pattern.finditer(stem):
            d = _valid(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if d:
                dates.add(d)
        if len(dates) == 1:
            return next(iter(dates))
        if len(dates) > 1:
            return None

    garmin_dates: Set[str] = set()
    for m in _RE_DATE_GARMIN.finditer(stem):
        day = int(m.group(1))
        month = _MONTH_ABBR[m.group(2).upper()]
        yr_raw = int(m.group(3))
        year = (1900 + yr_raw if yr_raw >= 90 else 2000 + yr_raw) if len(m.group(3)) == 2 else yr_raw
        d = _valid(year, month, day)
        if d:
            garmin_dates.add(d)
    if len(garmin_dates) == 1:
        return next(iter(garmin_dates))
    return None


def _extract_file_metadata(root: ET.Element) -> Dict[str, ET.Element]:
    """Extract portable file-level metadata (<author>, <copyright>) from <gpx><metadata>."""
    out: Dict[str, ET.Element] = {}
    meta_el = _find_child(root, "metadata")
    if meta_el is None:
        return out
    for tag in ("author", "copyright"):
        child = _find_child(meta_el, tag)
        if child is not None:
            out[tag] = _normalize_gpx_element(child)
    return out


def _extract_track_metadata(trk_el: ET.Element) -> List[ET.Element]:
    """Extract track-level metadata elements in GPX 1.1 schema order."""
    by_local: Dict[str, List[ET.Element]] = defaultdict(list)
    for child in trk_el:
        _, local = _split_tag(child.tag)
        if local in TRK_META_TAGS:
            by_local[local].append(_normalize_gpx_element(child))
    ordered: List[ET.Element] = []
    for tag in TRK_META_TAGS:
        ordered.extend(by_local.get(tag, []))
    return ordered


def _split_segment_by_day(
    points_with_meta: List[Tuple[ET.Element, PointKey, Optional[datetime.datetime]]],
    tz: ZoneInfo,
) -> List[Tuple[Optional[str], List[Tuple[ET.Element, PointKey, Optional[datetime.datetime]]]]]:
    """Split a segment's points into contiguous day-scoped chunks in timezone `tz`.

    Untimed points inside a timed segment inherit the current day (or the first timed
    point's day if they appear at the very start of the segment).
    """
    if not points_with_meta:
        return []

    first_day: Optional[str] = None
    for _, _, dt in points_with_meta:
        if dt is not None:
            first_day = dt.astimezone(tz).date().isoformat()
            break

    if first_day is None:
        # Entire segment is undated
        return [(None, points_with_meta)]

    chunks: List[Tuple[Optional[str], List[Tuple[ET.Element, PointKey, Optional[datetime.datetime]]]]] = []
    current_day = first_day
    current_pts: List[Tuple[ET.Element, PointKey, Optional[datetime.datetime]]] = []

    for item in points_with_meta:
        _, _, dt = item
        pt_day = dt.astimezone(tz).date().isoformat() if dt is not None else current_day
        if pt_day != current_day and current_pts:
            chunks.append((current_day, current_pts))
            current_pts = []
            current_day = pt_day
        current_pts.append(item)

    if current_pts:
        chunks.append((current_day, current_pts))
    return chunks


def _deduplicate_day_segments(
    segments: List[SegmentRecord], stats: ImportStats
) -> List[SegmentRecord]:
    """Deduplicate segments belonging to the same day (or all undated segments).

    1. Exact canonical point-sequence duplicates -> keep richest, enrich from dropped.
    2. Strict-subset timed segments whose points are all already covered by a longer
       accepted segment on the same day -> enrich the covering segment and drop subset.
    """
    # Step 1: exact sequence dedup
    by_exact_key: Dict[Tuple[PointKey, ...], SegmentRecord] = {}
    for seg in segments:
        sig = tuple(seg.keys)
        existing = by_exact_key.get(sig)
        if existing is None:
            by_exact_key[sig] = seg
            continue

        stats.segments_exact_dupes_dropped += 1
        existing_score = (existing.richness, _track_meta_richness(existing.track_meta))
        candidate_score = (seg.richness, _track_meta_richness(seg.track_meta))
        if candidate_score > existing_score:
            _enrich_segment_from_donor(seg, existing)
            by_exact_key[sig] = seg
        else:
            _enrich_segment_from_donor(existing, seg)

    unique_segs = list(by_exact_key.values())

    # Step 2: strict-subset dedup for timed segments
    timed = [s for s in unique_segs if s.has_all_timestamps]
    untimed = [s for s in unique_segs if not s.has_all_timestamps]

    # Sort longest first, then richest first, so full segments are accepted before slices
    timed.sort(key=lambda s: (-len(s.keys), -s.richness, s.earliest_utc or datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)))

    accepted_timed: List[SegmentRecord] = []
    accepted_key_sets: List[Set[PointKey]] = []

    for seg in timed:
        seg_key_set = set(seg.keys)
        covering_idx: Optional[int] = None
        for idx, acc_keys in enumerate(accepted_key_sets):
            if seg_key_set.issubset(acc_keys):
                covering_idx = idx
                break
        if covering_idx is not None:
            _enrich_segment_from_donor(accepted_timed[covering_idx], seg)
            stats.segments_subset_dupes_dropped += 1
        else:
            accepted_timed.append(seg)
            accepted_key_sets.append(seg_key_set)

    kept = accepted_timed + untimed
    # Sort chronologically (undated last)
    max_dt = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)
    kept.sort(key=lambda s: (s.earliest_utc or max_dt, s.track_uid))
    return kept


def _collect_used_namespaces(root: ET.Element) -> Set[str]:
    """Return all non-GPX namespace URIs actually referenced in `root`."""
    uris: Set[str] = set()
    for el in root.iter():
        ns, _ = _split_tag(el.tag)
        if ns and ns != GPX_11_NS:
            uris.add(ns)
        for attr in el.attrib:
            ans, _ = _split_tag(attr)
            if ans and ans != GPX_11_NS:
                uris.add(ans)
    return uris


def _register_output_namespaces(used_uris: Iterable[str], discovered: Dict[str, str]) -> None:
    """Register default GPX 1.1 namespace and collision-free prefixes for extension URIs."""
    ET.register_namespace("", GPX_11_NS)
    used_prefixes: Set[str] = {""}

    for uri in sorted(set(used_uris)):
        preferred = WELL_KNOWN_PREFIXES.get(uri) or discovered.get(uri) or "ext"
        prefix = preferred
        suffix = 2
        while prefix in used_prefixes:
            prefix = f"{preferred}{suffix}"
            suffix += 1
        used_prefixes.add(prefix)
        ET.register_namespace(prefix, uri)


def _build_gpx_document(
    name: str,
    tracks: List[Tuple[List[ET.Element], List[SegmentRecord]]],
    file_meta: Dict[str, ET.Element],
) -> ET.Element:
    """Construct a GPX 1.1 XML root element for a day (or single track)."""
    gpx = ET.Element(
        _gpx_tag("gpx"),
        {
            "version": "1.1",
            "creator": "walks-blog import_gpx.py",
        },
    )

    # Compute metadata: earliest time and bounds across all trackpoints
    min_lat = float("inf")
    max_lat = float("-inf")
    min_lon = float("inf")
    max_lon = float("-inf")
    earliest_utc: Optional[datetime.datetime] = None

    for _, segs in tracks:
        for seg in segs:
            if seg.earliest_utc is not None:
                if earliest_utc is None or seg.earliest_utc < earliest_utc:
                    earliest_utc = seg.earliest_utc
            for pt in seg.points:
                try:
                    lat = float(pt.attrib["lat"])
                    lon = float(pt.attrib["lon"])
                except (KeyError, ValueError):
                    continue
                if lat < min_lat:
                    min_lat = lat
                if lat > max_lat:
                    max_lat = lat
                if lon < min_lon:
                    min_lon = lon
                if lon > max_lon:
                    max_lon = lon

    meta = ET.SubElement(gpx, _gpx_tag("metadata"))
    name_el = ET.SubElement(meta, _gpx_tag("name"))
    name_el.text = name
    for tag in ("author", "copyright"):
        if tag in file_meta:
            meta.append(copy.deepcopy(file_meta[tag]))
    if earliest_utc is not None:
        time_el = ET.SubElement(meta, _gpx_tag("time"))
        time_el.text = _canonical_utc_str(earliest_utc)
    if min_lat <= max_lat and min_lon <= max_lon:
        ET.SubElement(
            meta,
            _gpx_tag("bounds"),
            {
                "minlat": f"{min_lat:.6f}",
                "minlon": f"{min_lon:.6f}",
                "maxlat": f"{max_lat:.6f}",
                "maxlon": f"{max_lon:.6f}",
            },
        )

    for trk_meta, segs in tracks:
        trk = ET.SubElement(gpx, _gpx_tag("trk"))
        for m_el in trk_meta:
            trk.append(copy.deepcopy(m_el))
        for seg in segs:
            trkseg = ET.SubElement(trk, _gpx_tag("trkseg"))
            for pt in seg.points:
                trkseg.append(copy.deepcopy(pt))
            if seg.seg_extensions is not None:
                trkseg.append(copy.deepcopy(seg.seg_extensions))

    return gpx


def _first_point_time_suffix(
    batch: Sequence[Tuple[List[ET.Element], List[SegmentRecord]]],
    tz: ZoneInfo,
) -> Optional[str]:
    """Return HHMMSS in `tz` for the first timestamped point in `batch`, or None if undated."""
    for _, segs in batch:
        for seg in segs:
            for pt in seg.points:
                time_el = _find_child(pt, "time")
                dt = _parse_timestamp(time_el.text if time_el is not None else None)
                if dt is not None:
                    return dt.astimezone(tz).strftime("%H%M%S")
            if seg.earliest_utc is not None:
                return seg.earliest_utc.astimezone(tz).strftime("%H%M%S")
    return None


def _next_available_path(
    directory: Path,
    stem: str,
    planned: Set[Path],
    time_suffix: Optional[str] = None,
    prefer_time_suffix: bool = False,
) -> Path:
    """Return <directory>/<stem>.gpx, or <stem>_<HHMMSS>.gpx when multiple files exist for a day.

    Falls back to a numeric suffix only if the _HHMMSS name also collides (or for undated tracks).
    """
    if prefer_time_suffix and time_suffix:
        base_stem = f"{stem}_{time_suffix}"
        candidate = directory / f"{base_stem}.gpx"
        if candidate not in planned and not candidate.exists():
            planned.add(candidate)
            return candidate
    else:
        candidate = directory / f"{stem}.gpx"
        if candidate not in planned and not candidate.exists():
            planned.add(candidate)
            return candidate
        if time_suffix:
            base_stem = f"{stem}_{time_suffix}"
            candidate = directory / f"{base_stem}.gpx"
            if candidate not in planned and not candidate.exists():
                planned.add(candidate)
                return candidate
        else:
            base_stem = stem

    idx = 2
    while True:
        candidate = directory / f"{base_stem}_{idx}.gpx"
        if candidate not in planned and not candidate.exists():
            planned.add(candidate)
            return candidate
        idx += 1


def _write_gpx_file(root: ET.Element, out_path: Path, discovered_ns: Dict[str, str]) -> None:
    """Serialize a GPX 1.1 element tree with clean indentation and namespace prefixes."""
    used_uris = _collect_used_namespaces(root)
    _register_output_namespaces(used_uris, discovered_ns)
    ET.indent(root, space="  ")
    tree = ET.ElementTree(root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tree.write(out_path, encoding="utf-8", xml_declaration=True)


def _strip_yaml_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _load_walk_categories(posts_dir: Path) -> Set[str]:
    """Load lowercase category names under the 'Walks' subtree of data/taxonomy_tree.yaml."""
    walk_cats: Set[str] = {"walks", "coastwalk"}
    candidates = [
        posts_dir.parent.parent / "data" / "taxonomy_tree.yaml",
        posts_dir.parent / "data" / "taxonomy_tree.yaml",
    ]
    tree_path = next((p for p in candidates if p.is_file()), None)
    if tree_path is None:
        return walk_cats

    try:
        lines = tree_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return walk_cats

    walks_indent: Optional[int] = None
    name_re = re.compile(r"^(\s*)-\s*name:\s*(.+?)\s*$")
    for raw_line in lines:
        stripped = raw_line.split("#", 1)[0].rstrip()
        if not stripped:
            continue
        m = name_re.match(stripped)
        if not m:
            continue
        indent = len(m.group(1))
        name = _strip_yaml_quotes(m.group(2)).lower()
        if walks_indent is None:
            if name == "walks":
                walks_indent = indent
                walk_cats.add(name)
        else:
            if indent <= walks_indent:
                break
            walk_cats.add(name)

    return walk_cats


def _parse_front_matter(md_path: Path) -> Dict[str, object]:
    """Lightweight stdlib YAML front-matter parser for Hugo index.md files."""
    try:
        text = md_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}

    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    fm_lines: List[str] = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        fm_lines.append(line)

    data: Dict[str, object] = {}
    current_list_key: Optional[str] = None
    for line in fm_lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if current_list_key is not None and re.match(r"^\s*-\s+", line):
            item = _strip_yaml_quotes(re.sub(r"^\s*-\s+", "", line))
            if item:
                lst = data.setdefault(current_list_key, [])
                if isinstance(lst, list):
                    lst.append(item)
            continue

        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not m:
            # Indented nested mapping (e.g. walk_legs entries)
            continue
        key = m.group(1)
        val = m.group(2).strip()
        if not val:
            data[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            items = [_strip_yaml_quotes(part) for part in inner.split(",") if part.strip()] if inner else []
            data[key] = items
            current_list_key = None
        else:
            data[key] = _strip_yaml_quotes(val)
            current_list_key = None

    return data


def _bundle_has_track(bundle_dir: Path) -> bool:
    """Return True if `bundle_dir` already contains a .gpx or .fit track file."""
    try:
        for entry in bundle_dir.iterdir():
            if entry.is_file() and not entry.name.startswith("._") and entry.suffix.lower() in {".gpx", ".fit"}:
                return True
    except OSError:
        return False
    return False


def _is_walk_post(fm: Dict[str, object], walk_categories: Set[str], has_track: bool) -> bool:
    """Determine whether a Hugo post is a walk post (matching prebuild.py heuristics)."""
    if has_track:
        return True
    for num_key in ("distance_mi", "ascent_m"):
        val = fm.get(num_key)
        if isinstance(val, str):
            try:
                if float(val) > 0:
                    return True
            except ValueError:
                pass
    for present_key in ("duration", "moving_duration", "elapsed_duration", "walk_legs", "hills", "walks"):
        val = fm.get(present_key)
        if val:
            return True
    if fm.get("start") and fm.get("end"):
        return True
    cats = fm.get("categories")
    if isinstance(cats, list):
        for c in cats:
            if isinstance(c, str) and c.strip().lower() in walk_categories:
                return True
    return False


def _index_posts_dir(posts_dir: Path) -> Dict[str, List[PostRecord]]:
    """Index Hugo post bundles under `posts_dir` keyed by YYYY-MM-DD date."""
    walk_categories = _load_walk_categories(posts_dir)
    by_day: Dict[str, List[PostRecord]] = defaultdict(list)

    for md_path in sorted(posts_dir.rglob("index.md")):
        bundle_dir = md_path.parent
        rel_parts = md_path.relative_to(posts_dir).parts
        day_str: Optional[str] = None
        if (
            len(rel_parts) >= 4
            and len(rel_parts[0]) == 4 and rel_parts[0].isdigit()
            and len(rel_parts[1]) == 2 and rel_parts[1].isdigit()
            and len(rel_parts[2]) == 2 and rel_parts[2].isdigit()
        ):
            day_str = f"{rel_parts[0]}-{rel_parts[1]}-{rel_parts[2]}"

        fm = _parse_front_matter(md_path)
        if day_str is None:
            raw_date = fm.get("date")
            if isinstance(raw_date, str):
                m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw_date.strip())
                if m:
                    day_str = m.group(1)
        if day_str is None:
            continue

        has_track = _bundle_has_track(bundle_dir)
        is_walk = _is_walk_post(fm, walk_categories, has_track)
        title = str(fm.get("title") or bundle_dir.name)
        by_day[day_str].append(
            PostRecord(
                day=day_str,
                bundle_dir=bundle_dir,
                slug=bundle_dir.name,
                title=title,
                is_walk=is_walk,
                has_track=has_track,
            )
        )

    return by_day


def run_import(
    input_dir: Path,
    output_dir: Path,
    timezone_name: str = "UTC",
    split_tracks: bool = False,
    dry_run: bool = False,
    overwrite: bool = False,
    verbose: bool = False,
    posts_dir: Optional[Path] = None,
    match_any_post: bool = False,
    include_existing_tracks: bool = False,
) -> ImportStats:
    """Scan `input_dir`, deduplicate GPX tracks/segments, and write daily GPX files.

    When `posts_dir` is provided (e.g. a Hugo blog's `content/posts` directory), each
    day's GPX file is written directly into the matching post bundle if an unambiguous
    suitable post exists; otherwise it is written to `output_dir` (the unposted directory).
    """
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    posts_by_day: Dict[str, List[PostRecord]] = {}
    if posts_dir is not None:
        if not posts_dir.is_dir():
            raise FileNotFoundError(f"Posts directory does not exist: {posts_dir}")
        posts_by_day = _index_posts_dir(posts_dir)

    if not dry_run and output_dir.exists():
        if not output_dir.is_dir():
            raise FileExistsError(f"Output path exists and is not a directory: {output_dir}")
        if not overwrite and any(output_dir.iterdir()):
            raise FileExistsError(
                f"Output directory is not empty: {output_dir} (pass --overwrite to allow writing into it)"
            )

    tz = ZoneInfo(timezone_name)
    stats = ImportStats()
    gpx_files = _discover_gpx_files(input_dir)
    stats.files_found = len(gpx_files)

    seen_hashes: Set[str] = set()
    discovered_ns: Dict[str, str] = {}
    segments_by_day: Dict[Optional[str], List[SegmentRecord]] = defaultdict(list)
    track_counter = 0

    for gpx_path in gpx_files:
        try:
            raw_bytes = gpx_path.read_bytes()
        except OSError as exc:
            msg = f"WARNING: Could not read {gpx_path}: {exc}"
            stats.warnings.append(msg)
            stats.files_parse_errors += 1
            print(msg, file=sys.stderr)
            continue

        file_hash = hashlib.sha256(raw_bytes).hexdigest()
        if file_hash in seen_hashes:
            stats.files_identical_skipped += 1
            if verbose:
                print(f"  [skip exact file duplicate] {gpx_path.relative_to(input_dir)}")
            continue
        seen_hashes.add(file_hash)

        try:
            root, file_ns, was_recovered = _parse_gpx_with_namespaces(raw_bytes)
        except ET.ParseError as exc:
            msg = f"WARNING: Failed to parse XML in {gpx_path}: {exc}"
            stats.warnings.append(msg)
            stats.files_parse_errors += 1
            print(msg, file=sys.stderr)
            continue

        if was_recovered:
            msg = f"WARNING: Recovered truncated GPX file {gpx_path} (dropped incomplete trailing data)"
            stats.warnings.append(msg)
            stats.files_recovered += 1
            print(msg, file=sys.stderr)

        for uri, prefix in file_ns.items():
            discovered_ns.setdefault(uri, prefix)

        file_meta = _extract_file_metadata(root)
        filename_fallback_date = _extract_date_from_filename(gpx_path)

        for child in root:
            _, cname = _split_tag(child.tag)
            if cname == "wpt":
                stats.waypoints_ignored += 1
                continue
            if cname == "rte":
                stats.routes_ignored += 1
                continue
            if cname != "trk":
                continue

            track_counter += 1
            trk_meta = _extract_track_metadata(child)

            for trk_child in child:
                _, tname = _split_tag(trk_child.tag)
                if tname != "trkseg":
                    continue

                stats.segments_read += 1
                seg_ext_raw = _find_child(trk_child, "extensions")
                seg_ext = _normalize_gpx_element(seg_ext_raw) if seg_ext_raw is not None else None

                pts_with_meta: List[Tuple[ET.Element, PointKey, Optional[datetime.datetime]]] = []
                for pt_el in trk_child:
                    _, pname = _split_tag(pt_el.tag)
                    if pname != "trkpt":
                        continue
                    norm_pt, stripped_bogus = _normalize_trkpt(pt_el)
                    if stripped_bogus:
                        stats.bogus_timestamps_stripped += 1
                    key, dt = _make_point_key(norm_pt)
                    if key is None:
                        continue
                    pts_with_meta.append((norm_pt, key, dt))

                if not pts_with_meta:
                    stats.segments_empty_skipped += 1
                    continue

                for day_key, chunk in _split_segment_by_day(pts_with_meta, tz):
                    if day_key is None and filename_fallback_date is not None:
                        day_key = filename_fallback_date
                        stats.segments_dated_from_filename += 1
                    chunk_pts = [p for p, _, _ in chunk]
                    chunk_keys = [k for _, k, _ in chunk]
                    dts = [dt for _, _, dt in chunk if dt is not None]
                    has_all_ts = len(dts) == len(chunk)
                    earliest = min(dts) if dts else None
                    richness = sum(_point_richness(p) for p in chunk_pts)

                    segments_by_day[day_key].append(
                        SegmentRecord(
                            day=day_key,
                            points=chunk_pts,
                            keys=chunk_keys,
                            has_all_timestamps=has_all_ts,
                            earliest_utc=earliest,
                            richness=richness,
                            seg_extensions=copy.deepcopy(seg_ext) if seg_ext is not None else None,
                            track_uid=track_counter,
                            track_meta=[copy.deepcopy(m) for m in trk_meta],
                            file_meta=file_meta,
                            source_file=gpx_path,
                        )
                    )

    if not dry_run and posts_dir is None:
        output_dir.mkdir(parents=True, exist_ok=True)

    planned_paths: Set[Path] = set()
    # Deterministic order: dated days chronologically, then undated (None) last
    sorted_days = sorted(d for d in segments_by_day if d is not None)
    all_day_keys: List[Optional[str]] = list(sorted_days)
    if None in segments_by_day:
        all_day_keys.append(None)

    for day_key in all_day_keys:
        kept_segs = _deduplicate_day_segments(segments_by_day[day_key], stats)
        if not kept_segs:
            continue

        stats.segments_kept += len(kept_segs)
        stats.points_kept += sum(len(s.points) for s in kept_segs)

        matched_post: Optional[PostRecord] = None
        if day_key is None:
            stats.undated_segments += len(kept_segs)
            target_dir = output_dir / "undated"
            stem = "undated"
        else:
            year, month, _ = day_key.split("-")
            stem = day_key
            if posts_dir is not None:
                day_posts = posts_by_day.get(day_key, [])
                walk_candidates = [p for p in day_posts if p.is_walk]
                candidates = walk_candidates if walk_candidates else (day_posts if match_any_post else [])
                if len(candidates) == 1:
                    matched_post = candidates[0]
                    if matched_post.has_track and not include_existing_tracks:
                        stats.days_skipped_existing_track += 1
                        if verbose or dry_run:
                            print(
                                f"  [skip: post already has track] {day_key} -> {matched_post.bundle_dir}"
                            )
                        continue
                    target_dir = matched_post.bundle_dir
                    stats.posts_matched += 1
                else:
                    if len(candidates) > 1:
                        slugs = ", ".join(p.slug for p in candidates)
                        msg = f"WARNING: Multiple candidate posts for {day_key} ({slugs}); writing to unposted"
                        stats.warnings.append(msg)
                        stats.days_ambiguous_posts += 1
                        print(msg, file=sys.stderr)
                    target_dir = output_dir / year / f"{year}-{month}"
            else:
                target_dir = output_dir / year / f"{year}-{month}"
            stats.days_written += 1

        # Group segments back into their original tracks while preserving chronological order
        grouped_tracks: Dict[int, Tuple[List[ET.Element], List[SegmentRecord]]] = {}
        track_order: List[int] = []
        day_file_meta: Dict[str, ET.Element] = {}
        for seg in kept_segs:
            for k, v in seg.file_meta.items():
                day_file_meta.setdefault(k, v)
            if seg.track_uid not in grouped_tracks:
                grouped_tracks[seg.track_uid] = (seg.track_meta, [])
                track_order.append(seg.track_uid)
            grouped_tracks[seg.track_uid][1].append(seg)

        tracks_list = [grouped_tracks[uid] for uid in track_order]

        file_batches: List[List[Tuple[List[ET.Element], List[SegmentRecord]]]]
        if split_tracks and len(tracks_list) > 1:
            file_batches = [[t] for t in tracks_list]
        else:
            file_batches = [tracks_list]

        multi_for_day = len(file_batches) > 1
        for batch in file_batches:
            time_suffix = _first_point_time_suffix(batch, tz) if day_key is not None else None
            out_path = _next_available_path(
                target_dir,
                stem,
                planned_paths,
                time_suffix=time_suffix,
                prefer_time_suffix=multi_for_day,
            )
            doc_name = stem if day_key is not None else "undated"
            if verbose or dry_run:
                n_trks = len(batch)
                n_segs = sum(len(segs) for _, segs in batch)
                n_pts = sum(len(s.points) for _, segs in batch for s in segs)
                prefix = "[dry-run] " if dry_run else ""
                dest_tag = "[post] " if matched_post is not None else ("[unposted] " if posts_dir is not None else "")
                print(f"{prefix}{dest_tag}{out_path} ({n_trks} track(s), {n_segs} segment(s), {n_pts} pts)")
            if not dry_run:
                doc = _build_gpx_document(doc_name, batch, day_file_meta)
                _write_gpx_file(doc, out_path, discovered_ns)
            stats.files_written += 1
            if posts_dir is not None:
                if matched_post is not None:
                    stats.files_written_to_posts += 1
                else:
                    stats.files_written_to_unposted += 1

    return stats


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Recursively deduplicate GPX files and organize tracks into daily GPX files "
            "(either under output/YYYY/YYYY-MM/YYYY-MM-DD.gpx or directly into matching "
            "Hugo blog post bundles with --posts-dir)."
        )
    )
    parser.add_argument("input_dir", type=Path, help="Input directory containing GPX files (scanned recursively)")
    parser.add_argument(
        "output_dir",
        type=Path,
        nargs="?",
        default=None,
        help="Output directory (or unposted directory when --posts-dir is used)",
    )
    parser.add_argument(
        "--posts-dir",
        type=Path,
        default=None,
        help="Hugo content/posts directory; matching walk posts receive their GPX directly",
    )
    parser.add_argument(
        "--unposted-dir",
        type=Path,
        default=None,
        help="Directory for GPX files that do not match a post (alternative to positional output_dir)",
    )
    parser.add_argument(
        "--match-any-post",
        action="store_true",
        help="With --posts-dir, match non-walk posts too instead of restricting to walk posts",
    )
    parser.add_argument(
        "--include-existing-tracks",
        action="store_true",
        help="With --posts-dir, also write GPX files into posts that already contain a .gpx or .fit file",
    )
    parser.add_argument(
        "--timezone",
        default="UTC",
        help="IANA timezone used to bucket trackpoints into calendar days (default: UTC, e.g. Europe/London)",
    )
    parser.add_argument(
        "--split-tracks",
        action="store_true",
        help="Write each distinct track on the same day into its own YYYY-MM-DD_HHMMSS.gpx file",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow writing into an existing non-empty output/unposted directory (collisions get _HHMMSS suffixes)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what files would be written without creating or modifying anything",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print per-file details as tracks are processed",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.output_dir is not None and args.unposted_dir is not None:
        parser.error("Specify either positional output_dir or --unposted-dir, not both.")
    resolved_output = args.unposted_dir or args.output_dir
    if resolved_output is None:
        if args.posts_dir is not None:
            parser.error("When using --posts-dir, specify an unposted directory (positional or --unposted-dir).")
        parser.error("output_dir is required.")

    try:
        stats = run_import(
            input_dir=args.input_dir,
            output_dir=resolved_output,
            timezone_name=args.timezone,
            split_tracks=args.split_tracks,
            dry_run=args.dry_run,
            overwrite=args.overwrite,
            verbose=args.verbose,
            posts_dir=args.posts_dir,
            match_any_post=args.match_any_post,
            include_existing_tracks=args.include_existing_tracks,
        )
    except (FileNotFoundError, FileExistsError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    action = "Would write" if args.dry_run else "Wrote"
    posts_summary = ""
    if args.posts_dir is not None:
        posts_summary = (
            f"  Matched posts:              {stats.posts_matched} ({stats.files_written_to_posts} file(s))\n"
            f"  Unposted files:             {stats.files_written_to_unposted}\n"
            f"  Skipped (has track):        {stats.days_skipped_existing_track}\n"
            f"  Ambiguous multi-post days:  {stats.days_ambiguous_posts}\n"
        )
    print(
        f"\nSummary:\n"
        f"  Input GPX files found:      {stats.files_found}\n"
        f"  Identical files skipped:    {stats.files_identical_skipped}\n"
        f"  Truncated files recovered:  {stats.files_recovered}\n"
        f"  Parse/read errors:          {stats.files_parse_errors}\n"
        f"  Waypoints ignored:          {stats.waypoints_ignored}\n"
        f"  Routes ignored:             {stats.routes_ignored}\n"
        f"  Track segments read:        {stats.segments_read}\n"
        f"  Empty segments skipped:     {stats.segments_empty_skipped}\n"
        f"  Bogus (<1990) times stripped: {stats.bogus_timestamps_stripped}\n"
        f"  Segments dated by filename: {stats.segments_dated_from_filename}\n"
        f"  Exact duplicate segs:       {stats.segments_exact_dupes_dropped}\n"
        f"  Subset duplicate segs:      {stats.segments_subset_dupes_dropped}\n"
        f"  Segments kept:              {stats.segments_kept} ({stats.points_kept} trackpoints)\n"
        f"{posts_summary}"
        f"  {action} {stats.files_written} file(s) across {stats.days_written} day(s)"
        + (f" (+ {stats.undated_segments} undated segment(s))" if stats.undated_segments else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
