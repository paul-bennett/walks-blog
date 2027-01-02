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
  - static/maintenance/exports/hill-bagging.csv (staging-only hill-bagging.co.uk import CSV)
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

from exif_gps import extract_image_datetime, extract_image_gps

# ---------------------------------------------------------------------------
# Constants & configurable thresholds
# ---------------------------------------------------------------------------

from walks_lib.archives import build_archives
from walks_lib.constants import (
    ASCENT_DISCREPANCY_MIN_M,
    ASCENT_DISCREPANCY_MIN_RATIO,
    CIRCULAR_WALK_SAME_POINT_M,
    DEFAULT_EXCLUSION_STRIP_RADIUS_M,
    DEFAULT_EXCLUSION_WARN_RADIUS_M,
    DEFAULT_MAX_IMAGE_MB,
    DEFAULT_TRACK_COLOR,
    DISTANCE_DISCREPANCY_MIN_MI,
    DISTANCE_DISCREPANCY_MIN_RATIO,
    DURATION_DISCREPANCY_MIN_MIN,
    DURATION_DISCREPANCY_MIN_RATIO,
    EARTH_R_M,
    ELEVATION_DEADBAND_M,
    ELEVATION_PROFILE_MAX_POINTS,
    ELEVATION_PROFILE_MIN_POINTS,
    ELEVATION_PROFILE_MULTI_SEG_MIN_POINTS,
    ELEVATION_PROFILE_MULTI_SEG_TOTAL_POINTS,
    GAP_FM_DIST_TRUST_RATIO,
    GAP_WINDING_FACTOR,
    HILL_BBOX_PAD_LAT_DEG,
    HILL_BBOX_PAD_LON_DEG,
    HILL_MATCH_ELEV_TOLERANCE_M,
    HILL_MATCH_RADIUS_M,
    HILL_NEAR_MISS_RADIUS_M,
    IMPLAUSIBLE_PACE_MAX_MPH,
    IMPLAUSIBLE_PACE_MIN_DIST_MI,
    IMPLAUSIBLE_PACE_MIN_DURATION_MIN,
    IMPLAUSIBLE_PACE_MIN_MPH,
    INTRA_SEG_JUMP_M,
    INTRA_SEG_TIMED_GAP_S,
    INTRA_SEG_TIMED_JUMP_M,
    KM_PER_MILE,
    LINT_EXCERPT_MAX_LEN,
    LINT_TOOLTIP_MAX_ITEMS,
    MAINTENANCE_IGNORE_ALIASES,
    NEARBY_EARLY_EXIT_M,
    NEARBY_MAX_ITEMS,
    NEARBY_RADIUS_KM,
    NEARBY_SAMPLE_STEP_M,
    ROUTE_CACHE_VERSION,
    SIMPLIFY_DP_EPS_DEG,
    STUB_MIN_DIST_M,
    STUB_MIN_POINTS,
    TRACK_JOIN_THRESHOLD_M,
    TRACK_MOVING_MAX_DT_S,
    TRACK_MOVING_MIN_SPEED_MPS,
    _IMG_EXTS,
    _MD_IMG_RE,
)
from walks_lib.hills import (
    _merge_hills_in_order,
    build_hills_data,
    compress_number_ranges,
    compute_bag_numbers,
    extract_hill_dates,
    first_ascent_keys,
    hill_list_singular,
    load_dobih,
    match_gpx_to_hills,
)
from walks_lib.lint import print_lint_summary, run_staging_maintenance
from walks_lib.nearby import build_nearby_posts
from walks_lib.track_styles import build_styled_tracks, load_day_colours, load_track_styles_config
from walks_lib.tracks import (
    _extract_ferries_from_segments,
    _ferry_coords_distance_m,
    _ferry_name_from_spec,
    _first_track_time,
    _gap_record,
    _is_stub_segment,
    _norm_track_time,
    _normalize_ferry_coords,
    _parse_gpx_trkpt,
    _pt_time_s,
    _seg_length_m,
    _split_segment_on_jumps,
    _summarize_track_points,
    _summarize_track_segments,
    clean_and_group_tracks,
    collect_timed_track_segments,
    combine_or_group_tracks,
    format_track_gap_note,
    haversine_m,
    infer_photo_gps_from_track,
    load_trail_ferries,
    min_points_distance_km,
    parse_fit,
    parse_gpx,
    parse_track,
    process_track_exclusions,
    sample_track_points,
    simplify_dp,
    track_geometry,
    write_clean_gpx,
)
from walks_lib.utils import (
    add_to_bucket,
    duration_to_minutes,
    extract_md_image_captions,
    finalize_bucket,
    format_duration_human,
    make_bucket,
    minutes_to_duration,
    norm_place,
    read_front_matter,
    should_ignore_maintenance,
    slugify,
)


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



def main():
    ap = argparse.ArgumentParser(description="Pre-build data generator for Hugo walking blog.")
    ap.add_argument("--root", default=".", help="Hugo site root")
    ap.add_argument("--lookup-gazetteer", action="store_true", help="Look up unknown place names online (OS Names / Nominatim)")
    ap.add_argument("--lookup-exclusions", action="store_true", help="Resolve UK postcodes in data/location_exclusions.yaml via postcodes.io")
    ap.add_argument("--staging", action="store_true", help="Include draft posts in generated data")
    ap.add_argument(
        "--lint",
        action="store_true",
        help="Run staging site lint audit and print compiler-style diagnostics (file:line:col[-endcol]: severity[rule]: message)",
    )
    ap.add_argument(
        "--rebuild-routes",
        action="store_true",
        help="Force re-parsing all GPX/FIT tracks and rebuilding cached route files",
    )
    ap.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase logging verbosity (-v: phases, -vv: per-file & cache decisions, -vvv: mtimes & diagnostics)",
    )
    ap.add_argument(
        "--verbosity",
        type=int,
        default=0,
        choices=(0, 1, 2, 3),
        help="Explicit verbosity level 0–3 (0=quiet, 1=phases, 2=files & cache hit/miss, 3=mtimes & deep trace)",
    )
    args = ap.parse_args()
    if args.lint:
        args.staging = True
    verbosity = max(args.verbose, args.verbosity)

    t0 = time.monotonic()

    def vlog(msg: str, level: int = 1) -> None:
        if verbosity >= level:
            print(f"[+{time.monotonic() - t0:6.2f}s] {msg}", flush=True)

    vlog(f"Starting prebuild (staging={args.staging}, rebuild_routes={args.rebuild_routes}, verbosity={verbosity})")

    root = Path(args.root).resolve()

    def _rel(path: Path) -> str:
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            return str(path)

    def write_output(path: Path, text: str, skip_if_unchanged: bool = False) -> bool:
        rel_p = _rel(path)
        if skip_if_unchanged and path.exists() and path.read_text(encoding="utf-8") == text:
            vlog(f"  UNCHANGED {rel_p} ({len(text):,} B)", level=2)
            return False
        path.write_text(text, encoding="utf-8")
        vlog(f"  WRITE     {rel_p} ({len(text):,} B)", level=2)
        return True

    posts_dir = root / "content" / "posts"
    gen_data = root / "data" / "generated"
    gen_static = root / "static" / "generated"
    exports_dir = root / "static" / "maintenance" / "exports"
    for d in (gen_data, gen_static / "routes", gen_static / "walks", gen_static / "categories"):
        d.mkdir(parents=True, exist_ok=True)
    if args.staging:
        exports_dir.mkdir(parents=True, exist_ok=True)
    else:
        if exports_dir.exists():
            for child in list(exports_dir.iterdir()):
                if child.is_file() or child.is_symlink():
                    child.unlink()
            try:
                exports_dir.rmdir()
            except OSError:
                pass
            try:
                exports_dir.parent.rmdir()
            except OSError:
                pass
    legacy_exports_dir = root / "static" / "exports"
    legacy_hb_csv = legacy_exports_dir / "hill-bagging.csv"
    if legacy_hb_csv.exists():
        legacy_hb_csv.unlink()
        try:
            legacy_exports_dir.rmdir()
        except OSError:
            pass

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
    # completed walks (`completed: true`), and map track colours (`colour` / `colour_priority`, also accepting US `color` / `color_priority`).
    tree_cfg_path = root / "data" / "taxonomy_tree.yaml"
    tree_cfg = yaml.safe_load(tree_cfg_path.read_text(encoding="utf-8")) if tree_cfg_path.exists() else {}
    chained_slugs = set()
    completed_slugs = set()
    known_category_slugs = set()
    cat_colours: Dict[str, Tuple[str, int, str]] = {}  # slug -> (colour, priority, label)

    def _collect_walk_flags(
        nodes,
        inherited_chained: bool = False,
        inherited_completed: bool = False,
        inherited_colour: Optional[str] = None,
        inherited_priority: int = 0,
        inherited_colour_label: Optional[str] = None,
    ):
        for n in nodes or []:
            val_chained = n["chained"] if "chained" in n else inherited_chained
            val_completed = n["completed"] if "completed" in n else inherited_completed
            node_col = n.get("colour") or n.get("color")
            if node_col:
                val_colour = str(node_col).strip()
                val_colour_label = str(n["name"]).strip()
            else:
                val_colour = inherited_colour
                val_colour_label = inherited_colour_label
            raw_prio = n.get("colour_priority") if n.get("colour_priority") is not None else n.get("color_priority")
            val_priority = int(raw_prio) if raw_prio is not None else inherited_priority
            slug = slugify(n["name"])
            known_category_slugs.add(slug)
            if val_colour:
                cat_colours[slug] = (val_colour, val_priority, val_colour_label or str(n["name"]).strip())
            children = n.get("children") or []
            if children:
                _collect_walk_flags(children, val_chained, val_completed, val_colour, val_priority, val_colour_label)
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

    def resolve_track_color_groups(fm: Dict, post_cats: List[str]) -> Tuple[str, str, List[Dict]]:
        override = (
            fm.get("map_colour")
            or fm.get("track_colour")
            or fm.get("colour")
            or fm.get("map_color")
            or fm.get("track_color")
            or fm.get("color")
        )
        by_label: Dict[str, Tuple[str, int, str]] = {}
        for c in post_cats or []:
            c_slug = slugify(c)
            entry = cat_colours.get(c_slug)
            if not entry:
                continue
            col, prio, lbl = entry
            lbl_clean = lbl or "Other walks"
            prev = by_label.get(lbl_clean)
            if prev is None or prio > prev[1]:
                by_label[lbl_clean] = (col, prio, c_slug)

        # If more-specific coloured categories match, drop the generic "Walks" root so
        # multi-category posts aren't double-counted under the catch-all "Walks" pill.
        if len(by_label) > 1:
            non_root = {lbl: info for lbl, info in by_label.items() if slugify(lbl) != "walks"}
            if non_root:
                by_label = non_root

        groups: List[Dict] = [
            {"label": lbl, "color": col, "priority": prio}
            for lbl, (col, prio, _) in sorted(by_label.items(), key=lambda kv: (-kv[1][1], kv[0].lower()))
        ]

        if override and str(override).strip():
            ov_col = str(override).strip()
            custom_group = {"label": "Custom", "color": ov_col, "priority": 1000}
            return ov_col, "Custom", [custom_group] + groups

        if groups:
            return groups[0]["color"], groups[0]["label"], groups
        return DEFAULT_TRACK_COLOR, "Other walks", []

    def resolve_track_color(fm: Dict, post_cats: List[str]) -> Tuple[str, str]:
        col, lbl, _ = resolve_track_color_groups(fm, post_cats)
        return col, lbl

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
    track_styles, default_track_style = load_track_styles_config(root, theme_root)
    day_colours = load_day_colours(root, theme_root)

    def _append_overview_features(
        dest: List[Dict],
        base_props: Dict,
        coord_segments: Optional[List],
        walk_coord_segments: Optional[List],
        styled_tracks: Optional[List[Dict]],
    ) -> None:
        if styled_tracks:
            if walk_coord_segments:
                dest.append(
                    {
                        "type": "Feature",
                        "properties": dict(base_props),
                        "geometry": track_geometry(walk_coord_segments),
                    }
                )
            for st in styled_tracks:
                if not st.get("overview", True) or not st.get("coords"):
                    continue
                st_props = dict(base_props)
                st_props["color"] = st.get("overview_colour") or st.get("colour") or st.get("color") or base_props.get("color")
                st_props["style"] = st["style"]
                st_props["pattern"] = st["pattern"]
                st_props["opacity"] = st["opacity"]
                st_props["weight"] = st["weight"]
                if st.get("dash_array"):
                    st_props["dash_array"] = st["dash_array"]
                if st.get("ghost"):
                    st_props["ghost"] = True
                if st["pattern"] == "ferry":
                    st_props["kind"] = "ferry"
                dest.append(
                    {
                        "type": "Feature",
                        "properties": st_props,
                        "geometry": track_geometry(st["coords"]),
                    }
                )
        elif coord_segments:
            dest.append(
                {
                    "type": "Feature",
                    "properties": dict(base_props),
                    "geometry": track_geometry(coord_segments),
                }
            )

    def _file_sha1(path: Path) -> str:
        h = hashlib.sha1()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()[:16]

    global_dep_hashes: Dict[str, str] = {}
    for dep in (dobih_csv, exclusions_path, root / "data" / "track_styles.yaml", theme_root / "data" / "track_styles.yaml"):
        if dep.exists():
            dh = _file_sha1(dep)
            global_dep_hashes[_rel(dep)] = dh
            vlog(f"  dep {_rel(dep)} sha1={dh}", level=3)
    global_inputs_sig = hashlib.sha1(
        json.dumps(global_dep_hashes, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    track_cache_path = gen_data / "track_cache.json"
    track_cache: Dict[str, Dict] = {}
    if not args.rebuild_routes and track_cache_path.exists():
        try:
            loaded_tc = json.loads(track_cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded_tc, dict) and loaded_tc.get("version") == ROUTE_CACHE_VERSION:
                track_cache = loaded_tc.get("routes") or {}
                vlog(f"Loaded track_cache.json (version={ROUTE_CACHE_VERSION}, entries={len(track_cache)})", level=2)
            else:
                vlog(
                    f"Ignoring track_cache.json (version={loaded_tc.get('version') if isinstance(loaded_tc, dict) else 'invalid'} != {ROUTE_CACHE_VERSION})",
                    level=2,
                )
        except Exception as exc:
            vlog(f"Ignoring unreadable track_cache.json ({exc})", level=2)
            track_cache = {}
    elif args.rebuild_routes:
        vlog("Skipping track_cache.json (--rebuild-routes set)", level=2)
    else:
        vlog("No existing track_cache.json found; all routes will be built", level=2)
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
    distance_discrepancies: List[Dict] = []

    md_files = sorted(posts_dir.rglob("index.md"))
    vlog(f"Scanning {len(md_files)} post bundles (DoBIH hills loaded: {len(dobih_hills)})...")
    for md_idx, md in enumerate(md_files, start=1):
        if verbosity >= 1 and (md_idx % 250 == 0 or md_idx == len(md_files)):
            vlog(f"  scanned {md_idx}/{len(md_files)} posts ({routes_cached} cached, {routes_rebuilt} rebuilt)")
        fm, body = read_front_matter(md)
        if not fm:
            vlog(f"  SKIP      {_rel(md)} (empty/missing front matter)", level=3)
            continue
        if fm.get("draft") and not args.staging:
            vlog(f"  SKIP      {_rel(md)} (draft, staging=False)", level=3)
            continue
        vlog(f"  post      {_rel(md)}", level=3)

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
        raw_show_map = fm.get("show_map", None)
        show_map: Optional[bool] = raw_show_map if isinstance(raw_show_map, bool) else None
        track_color, track_color_label, track_color_groups = resolve_track_color_groups(fm, post_cats)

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
        if verbosity >= 1 and len(track_files) > 5:
            vlog(f"  processing {len(track_files)} track files in {url}")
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
        gpx_hill_dates: Dict[str, str] = {}
        fm_hill_dates: Dict[str, str] = {}
        raw_hill_dates = fm.get("hill_dates")
        if isinstance(raw_hill_dates, dict):
            for _hk, _hv in raw_hill_dates.items():
                try:
                    _hid_key = str(int(_hk))
                except (TypeError, ValueError):
                    continue
                _hd_str = str(_hv or "").strip()[:10]
                if len(_hd_str) == 10 and _hd_str[4] == "-" and _hd_str[7] == "-":
                    fm_hill_dates[_hid_key] = _hd_str
        post_near_misses: List[Dict] = []
        post_walk_segs: List[List[List[float]]] = []
        post_styled_tracks: List[Dict] = []
        post_track_legend: List[Dict] = []
        post_elev_seg_styles: List[Dict] = []
        post_leg_endpoints: Optional[Dict] = None
        post_leg_transitions: List[Dict] = []
        fm_tracks = fm.get("tracks") if isinstance(fm.get("tracks"), list) else []
        if isinstance(raw_hills, list):
            for _h in raw_hills:
                if not isinstance(_h, bool):
                    try:
                        hills.append(int(_h))
                    except (TypeError, ValueError):
                        pass
        raw_hills_ignored = fm.get("hills_ignored")
        hills_ignored: set = set()
        if isinstance(raw_hills_ignored, list):
            for _hi in raw_hills_ignored:
                if not isinstance(_hi, bool):
                    try:
                        hills_ignored.add(int(_hi))
                    except (TypeError, ValueError):
                        pass
        elif raw_hills_ignored is not None and not isinstance(raw_hills_ignored, bool):
            try:
                hills_ignored.add(int(raw_hills_ignored))
            except (TypeError, ValueError):
                pass

        if track_files:
            route_key = f"{year}-{month}-{day}-{slug}"
            tf_names = [tf.name for tf in track_files]
            gpx_rel = tf_names[0] if len(tf_names) == 1 else ", ".join(tf_names)
            route_json_path = gen_static / "routes" / f"{route_key}.json"
            clean_gpx_path = gen_static / "routes" / f"{route_key}.gpx"
            fm_sig = hashlib.sha1(
                json.dumps(
                    {
                        "ferries": ferry_specs,
                        "tracks": fm_tracks,
                        "fm_dist_km": round(float(d_km), 4),
                        "hills": sorted(set(hills)),
                        "hill_dates": fm_hill_dates,
                    },
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
            ).hexdigest()[:12]
            files_sig = hashlib.sha1(
                json.dumps(
                    [
                        [tf.name, tf.stat().st_size, _file_sha1(tf)]
                        for tf in list(track_files) + list(ferry_files)
                    ],
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()[:12]

            used_cache = False
            cache_reason = ""
            if args.rebuild_routes:
                cache_reason = "--rebuild-routes"
            elif strip_loc:
                cache_reason = "strip_location=true"
            else:
                cached_meta = track_cache.get(route_key)
                if not isinstance(cached_meta, dict):
                    cache_reason = "no cache entry"
                elif cached_meta.get("global_sig") != global_inputs_sig:
                    cache_reason = "global config changed (dobih/exclusions/track_styles)"
                elif cached_meta.get("files_sig") != files_sig:
                    cache_reason = "track/ferry file content changed"
                elif cached_meta.get("fm_sig") != fm_sig:
                    cache_reason = "front-matter track/ferry/distance/hills changed"
                elif cached_meta.get("trimmed_all"):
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
                elif not (route_json_path.exists() and clean_gpx_path.exists()):
                    missing_parts = [p.name for p in (route_json_path, clean_gpx_path) if not p.exists()]
                    cache_reason = f"missing output ({', '.join(missing_parts)})"
                else:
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
                        cached_styled = list(cached_meta.get("styled_tracks") or [])
                        if cached_styled and (
                            "elevation_segment_styles" not in cached_meta
                            or "leg_endpoints" not in cached_meta
                            or "leg_transitions" not in cached_meta
                            or not cached_meta.get("gpx_has_styled_legs")
                        ):
                            used_cache = False
                            cache_reason = "styled_tracks cache incomplete"
                        elif c_segs or cached_styled:
                            cprops = cached_rj.get("properties") or {}
                            all_c_segs = list(c_segs)
                            for st in cached_styled:
                                all_c_segs.extend(st.get("coords") or [])
                            gpx_data = {
                                "distance_km": float(cached_meta.get("raw_distance_km") or 0.0),
                                "ascent_m": int(cached_meta.get("raw_ascent_m") or 0),
                                "descent_m": int(cached_meta.get("raw_descent_m") or 0),
                                "moving_min": int(cached_meta.get("raw_moving_min") or 0),
                                "elapsed_min": int(cached_meta.get("raw_elapsed_min") or 0),
                            }
                            pub_gpx_data = {
                                "coords": all_c_segs[0] if len(all_c_segs) == 1 else [c for cs in all_c_segs for c in cs],
                                "coord_segments": all_c_segs,
                                "elevation": cprops.get("elevation") or [],
                                "elevation_segments": cprops.get("elevation_segments"),
                                "elevation_gaps": cprops.get("elevation_gaps") or [],
                            }
                            post_styled_tracks = cached_styled
                            post_walk_segs = list(c_segs) if cached_styled else []
                            post_track_legend = list(cached_meta.get("track_legend") or [])
                            post_elev_seg_styles = list(
                                cprops.get("elevation_segment_styles")
                                or cached_meta.get("elevation_segment_styles")
                                or []
                            )
                            post_leg_endpoints = cached_meta.get("leg_endpoints")
                            post_leg_transitions = list(cached_meta.get("leg_transitions") or [])
                            used_cache = True
                            vlog(
                                f"    sig   {route_key}: files={files_sig} fm={fm_sig} global={global_inputs_sig}",
                                level=3,
                            )
                        else:
                            cache_reason = "cached geometry empty"
                    except Exception as exc:
                        used_cache = False
                        cache_reason = f"cache read error ({exc})"

            if used_cache:
                routes_cached += 1
                vlog(f"  CACHED    route {route_key} ({len(tf_names)} track file(s))", level=2)
                cached_meta = track_cache[route_key]
                new_track_cache[route_key] = cached_meta
                track_gaps = list(cached_meta.get("track_gaps") or [])
                post_ferries = list(cached_meta.get("ferries") or [])
                elev_gap_labels = list(cached_meta.get("elevation_gap_labels") or [])
                if dobih_hills:
                    cached_hill_order = cached_meta.get("hill_order") or {}
                    gpx_hill_dates = dict(cached_meta.get("hill_dates") or {})
                    if not fm.get("hills_reviewed"):
                        matched = [int(h) for h in (cached_meta.get("matched_hills") or []) if int(h) not in hills_ignored]
                        hills = _merge_hills_in_order(hills, matched, cached_hill_order)
                        post_near_misses = [
                            nm for nm in (cached_meta.get("near_misses") or [])
                            if nm["id"] not in hills and nm["id"] not in hills_ignored
                        ]
                        if post_near_misses and not should_ignore_maintenance(fm, "near-misses"):
                            near_miss_report.append(
                                {
                                    "date": date_ymd,
                                    "url": url,
                                    "title": title,
                                    "rel_path": rel_path,
                                    "near_misses": post_near_misses,
                                }
                            )
                    else:
                        if cached_hill_order:
                            hills = _merge_hills_in_order(hills, [], cached_hill_order)
                        post_near_misses = [
                            nm for nm in (cached_meta.get("near_misses") or [])
                            if nm["id"] not in hills and nm["id"] not in hills_ignored
                        ]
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
                    if len(track_color_groups) > 1:
                        route_props["color_groups"] = track_color_groups
                    post_subtitle = str(fm.get("subtitle") or "").strip()
                    if post_subtitle:
                        route_props["subtitle"] = post_subtitle
                    _append_overview_features(
                        all_route_features,
                        route_props,
                        pub_gpx_data["coord_segments"],
                        post_walk_segs,
                        post_styled_tracks,
                    )
            else:
                routes_rebuilt += 1
                vlog(f"  REBUILD   route {route_key} ({cache_reason})", level=2)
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
                    gpx_hill_dates = extract_hill_dates(gpx_data["points"], hill_order)
                    if not fm.get("hills_reviewed"):
                        hills = _merge_hills_in_order(
                            hills, [h for h in matched_hills if h not in hills_ignored], hill_order
                        )
                        post_near_misses = [
                            nm for nm in raw_nears if nm["id"] not in hills and nm["id"] not in hills_ignored
                        ]
                        if post_near_misses and not should_ignore_maintenance(fm, "near-misses"):
                            near_miss_report.append(
                                {
                                    "date": date_ymd,
                                    "url": url,
                                    "title": title,
                                    "rel_path": rel_path,
                                    "near_misses": post_near_misses,
                                }
                            )
                    else:
                        if hill_order:
                            hills = _merge_hills_in_order(hills, [], hill_order)
                        post_near_misses = [
                            nm for nm in raw_nears if nm["id"] not in hills and nm["id"] not in hills_ignored
                        ]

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
                    post_walk_segs, post_styled_tracks, post_track_legend, post_elev_legs = build_styled_tracks(
                        parsed_files=parsed_files,
                        fm_tracks=fm_tracks,
                        track_styles=track_styles,
                        category_colour=track_color,
                        exclusion_zones=exclusion_zones,
                        default_track_policy=default_track_policy,
                        default_style=default_track_style,
                        day_colours=day_colours,
                    )
                    if post_elev_legs and pub_gpx_data is not None:
                        styled_elev_data = _summarize_track_segments(
                            [pts for _, pts in post_elev_legs], fm_dist_km=d_km
                        )
                        if styled_elev_data.get("elevation"):
                            pub_gpx_data = {
                                **pub_gpx_data,
                                "elevation": styled_elev_data["elevation"],
                                "elevation_segments": styled_elev_data["elevation_segments"],
                                "elevation_gaps": styled_elev_data["elevation_gaps"],
                            }
                            post_elev_seg_styles = [meta for meta, _ in post_elev_legs]
                        # Derive main walk start/end (overview: true legs) and optional ghost start/end
                        # for auxiliary legs (approach/retreat/return) before or after the main walk.
                        main_leg_idxs = [
                            i for i, (m, pts) in enumerate(post_elev_legs) if m.get("overview", True) and pts
                        ]
                        has_aux_legs = any(not m.get("overview", True) and pts for m, pts in post_elev_legs)
                        if main_leg_idxs and has_aux_legs:
                            if raw_privacy_events:
                                _, _, _, raw_styled_legs = build_styled_tracks(
                                    parsed_files=parsed_files,
                                    fm_tracks=fm_tracks,
                                    track_styles=track_styles,
                                    category_colour=track_color,
                                    exclusion_zones=[],
                                    default_track_policy=default_track_policy,
                                    default_style=default_track_style,
                                    day_colours=day_colours,
                                )
                                main_raw_pts = [pts for m, pts in raw_styled_legs if m.get("overview", True) and pts]
                            else:
                                main_raw_pts = [post_elev_legs[i][1] for i in main_leg_idxs]
                            if main_raw_pts:
                                main_stats = _summarize_track_segments(main_raw_pts, fm_dist_km=d_km)
                                gpx_data = {
                                    **gpx_data,
                                    "distance_km": main_stats["distance_km"],
                                    "ascent_m": main_stats["ascent_m"],
                                    "descent_m": main_stats["descent_m"],
                                    "moving_min": main_stats["moving_min"],
                                    "elapsed_min": main_stats["elapsed_min"],
                                }
                        if main_leg_idxs:
                            first_m, last_m = main_leg_idxs[0], main_leg_idxs[-1]
                            ms_pt = post_elev_legs[first_m][1][0]
                            me_pt = post_elev_legs[last_m][1][-1]
                            post_leg_endpoints = {
                                "main_start": [round(float(ms_pt[1]), 6), round(float(ms_pt[0]), 6)],
                                "main_end": [round(float(me_pt[1]), 6), round(float(me_pt[0]), 6)],
                            }
                            if first_m > 0 and post_elev_legs[0][1]:
                                gs_pt = post_elev_legs[0][1][0]
                                post_leg_endpoints["ghost_start"] = {
                                    "lon": round(float(gs_pt[1]), 6),
                                    "lat": round(float(gs_pt[0]), 6),
                                    "label": str(post_elev_legs[0][0].get("label") or ""),
                                }
                            if last_m < len(post_elev_legs) - 1 and post_elev_legs[-1][1]:
                                ge_pt = post_elev_legs[-1][1][-1]
                                post_leg_endpoints["ghost_end"] = {
                                    "lon": round(float(ge_pt[1]), 6),
                                    "lat": round(float(ge_pt[0]), 6),
                                    "label": str(post_elev_legs[-1][0].get("label") or ""),
                                }
                        # Compute segment changeover transitions (tent for day change, cycle/boot for mode switch),
                        # letting solid S/E take precedence at main start/end boundaries.
                        first_m_idx = main_leg_idxs[0] if main_leg_idxs else 0
                        last_m_idx = main_leg_idxs[-1] if main_leg_idxs else len(post_elev_legs) - 1
                        for li in range(len(post_elev_legs) - 1):
                            m_prev, pts_prev = post_elev_legs[li]
                            m_next, pts_next = post_elev_legs[li + 1]
                            if not pts_prev or not pts_next:
                                continue
                            if main_leg_idxs and (li + 1 == first_m_idx or li + 1 == last_m_idx + 1):
                                continue
                            d_prev = str(m_prev.get("day_ymd") or "")
                            d_next = str(m_next.get("day_ymd") or "")
                            p_prev = str(m_prev.get("pattern") or "")
                            p_next = str(m_next.get("pattern") or "")
                            t_kind = ""
                            t_label = ""
                            if d_prev and d_next and d_prev != d_next:
                                t_kind = "tent"
                                l_prev = str(m_prev.get("label") or d_prev)
                                l_next = str(m_next.get("label") or d_next)
                                t_label = f"Overnight ({l_prev} \u2192 {l_next})"
                            elif p_prev != p_next:
                                if p_next == "cycle":
                                    t_kind = "cycle"
                                    t_label = "Switch to cycling"
                                elif p_prev == "cycle" and p_next in ("chevrons", "dashed", "solid"):
                                    t_kind = "boot"
                                    t_label = "Switch to walking"
                            if t_kind:
                                tr_pt = pts_prev[-1]
                                post_leg_transitions.append(
                                    {
                                        "kind": t_kind,
                                        "label": t_label,
                                        "lat": round(float(tr_pt[0]), 6),
                                        "lon": round(float(tr_pt[1]), 6),
                                        "seg_idx": li + 1,
                                    }
                                )
                    new_track_cache[route_key] = {
                        "track_files": tf_names,
                        "global_sig": global_inputs_sig,
                        "files_sig": files_sig,
                        "fm_sig": fm_sig,
                        "raw_distance_km": gpx_data["distance_km"],
                        "raw_ascent_m": gpx_data["ascent_m"],
                        "raw_descent_m": gpx_data["descent_m"],
                        "raw_moving_min": int(gpx_data.get("moving_min") or 0),
                        "raw_elapsed_min": int(gpx_data.get("raw_elapsed_min") if "raw_elapsed_min" in gpx_data else (gpx_data.get("elapsed_min") or 0)),
                        "matched_hills": matched_hills,
                        "hill_order": hill_order,
                        "hill_dates": gpx_hill_dates,
                        "near_misses": raw_nears,
                        "privacy_events": raw_privacy_events,
                        "track_gaps": track_gaps,
                        "ferries": post_ferries,
                        "elevation_gap_labels": elev_gap_labels,
                        "styled_tracks": post_styled_tracks,
                        "track_legend": post_track_legend,
                        "elevation_segment_styles": post_elev_seg_styles,
                        "leg_endpoints": post_leg_endpoints,
                        "leg_transitions": post_leg_transitions,
                        "gpx_has_styled_legs": bool(post_elev_legs),
                        "trimmed_all": not bool(pub_gpx_data and pub_gpx_data["coord_segments"]),
                    }

                if not strip_loc and pub_gpx_data and pub_gpx_data["coord_segments"]:
                    clean_gpx_name = f"{route_key}.gpx"
                    write_clean_gpx(
                        clean_gpx_path,
                        title,
                        pub_gpx_data["segments"],
                        styled_legs=post_elev_legs if post_elev_legs else None,
                    )
                    vlog(f"  WRITE     {_rel(clean_gpx_path)} ({clean_gpx_path.stat().st_size:,} B)", level=2)
                    route_props = {
                        "title": title,
                        "url": url,
                        "date": date_ymd,
                        "categories": post_cats,
                        "color": track_color,
                        "color_label": track_color_label,
                    }
                    if len(track_color_groups) > 1:
                        route_props["color_groups"] = track_color_groups
                    post_subtitle = str(fm.get("subtitle") or "").strip()
                    if post_subtitle:
                        route_props["subtitle"] = post_subtitle
                    _append_overview_features(
                        all_route_features,
                        route_props,
                        pub_gpx_data["coord_segments"],
                        post_walk_segs,
                        post_styled_tracks,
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
                if len(track_color_groups) > 1:
                    fprops["color_groups"] = track_color_groups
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
            timed_track_segs: Optional[List[List[Tuple[float, float, float]]]] = None
            has_track_files = bool(gpx_files or fit_files)
            for img_f in bundle_imgs:
                gps = extract_image_gps(img_f)
                if not gps and has_track_files:
                    dt_info = extract_image_datetime(img_f)
                    if dt_info is not None:
                        if timed_track_segs is None:
                            raw_segs: List[List[Tuple]] = []
                            sanitised_gpx = (gen_static / "routes" / clean_gpx_name) if clean_gpx_name else None
                            if sanitised_gpx is not None and sanitised_gpx.is_file():
                                raw_segs.extend(parse_gpx(sanitised_gpx).get("raw_segments") or [])
                            else:
                                for tf in gpx_files + fit_files:
                                    raw_segs.extend(parse_track(tf).get("raw_segments") or [])
                            timed_track_segs = collect_timed_track_segments(raw_segs)
                        gps = infer_photo_gps_from_track(dt_info[0], dt_info[1], timed_track_segs)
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

        has_walk_stats = (
            d_mi > 0
            or ascent_m > 0
            or dur_min > 0
            or moving_min > 0
            or elapsed_min > 0
            or leg_count > 0
        )
        is_walk_post = (
            has_walk_stats
            or bool(start and end)
            or bool(post_walks)
        )
        if has_walk_stats and not unpublished and not should_ignore_maintenance(fm, "missing-subtitle"):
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
                "show_map": show_map,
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
                "elevation_segment_styles": post_elev_seg_styles if not strip_loc else [],
                "elevation_gaps": pub_gpx_data["elevation_gaps"] if (not strip_loc and pub_gpx_data) else [],
                "elevation_gap_labels": elev_gap_labels if not strip_loc else [],
                "track_gaps": track_gaps if not strip_loc else [],
                "ferries": post_ferries if not strip_loc else [],
                "duration_min": dur_min,
                "duration": fm.get("duration") or minutes_to_duration(dur_min),
                "moving_duration_min": moving_min,
                "elapsed_duration_min": elapsed_min,
                "subtitle": fm.get("subtitle") or "",
                "via": (
                    [fm.get("via").strip()]
                    if isinstance(fm.get("via"), str) and fm.get("via").strip()
                    else (
                        [str(v).strip() for v in fm.get("via") if str(v or "").strip()]
                        if isinstance(fm.get("via"), list)
                        else []
                    )
                ),
                "branch": str(fm.get("branch") or "").strip(),
                "branches": (
                    {slugify(str(k)): str(v).strip() for k, v in fm.get("branches").items() if str(v or "").strip()}
                    if isinstance(fm.get("branches"), dict)
                    else {}
                ),
                "walk_nav": (
                    {slugify(str(k)): v for k, v in fm.get("walk_nav").items() if isinstance(v, dict)}
                    if isinstance(fm.get("walk_nav"), dict)
                    else {}
                ),
                "leg_count": leg_count,
                "hills": hills,
                "hill_dates": {**gpx_hill_dates, **fm_hill_dates},
                "near_misses": post_near_misses,
                "gpx": gpx_rel,
                "track_color": track_color,
                "track_color_label": track_color_label,
                "fm_lat": _safe_float(fm.get("lat"), None) if fm.get("lat") is not None else None,
                "fm_lon": _safe_float(fm.get("lon"), None) if fm.get("lon") is not None else None,
                "coords": pub_gpx_data["coords"] if (not strip_loc and pub_gpx_data) else None,
                "coord_segments": pub_gpx_data["coord_segments"] if (not strip_loc and pub_gpx_data) else None,
                "walk_coord_segments": post_walk_segs if not strip_loc else [],
                "styled_tracks": post_styled_tracks if not strip_loc else [],
                "track_legend": post_track_legend if not strip_loc else [],
                "leg_endpoints": post_leg_endpoints if not strip_loc else None,
                "leg_transitions": post_leg_transitions if not strip_loc else [],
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
    all_bagged_ids = {hid for p in posts for hid in p["hills"]}
    for ex in (extra_ascents_cfg.get("ascents") or []):
        if isinstance(ex, dict) and ex.get("dobih") is not None:
            try:
                all_bagged_ids.add(int(ex["dobih"]))
            except (TypeError, ValueError):
                pass
    active_route_files = set()
    for p in posts:
        place_markers: List[Dict] = []
        if not p["strip_location"]:
            has_track_coords = bool(p["coords"] and len(p["coords"]) >= 1)
            if has_track_coords:
                # Derive solid start/end coordinates from the main walk leg(s) (or full track if unstyled)
                leg_ep = p.get("leg_endpoints") or {}
                if leg_ep.get("main_start") and leg_ep.get("main_end"):
                    s_lon, s_lat = leg_ep["main_start"][0], leg_ep["main_start"][1]
                    e_lon, e_lat = leg_ep["main_end"][0], leg_ep["main_end"][1]
                else:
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

                # Optional ghost S/E markers for auxiliary legs before/after the main walk
                g_start = leg_ep.get("ghost_start")
                g_end = leg_ep.get("ghost_end")
                if g_start and (
                    haversine_m(g_start["lat"], g_start["lon"], s_lat, s_lon) <= CIRCULAR_WALK_SAME_POINT_M
                    or haversine_m(g_start["lat"], g_start["lon"], e_lat, e_lon) <= CIRCULAR_WALK_SAME_POINT_M
                ):
                    g_start = None
                if g_end and (
                    haversine_m(g_end["lat"], g_end["lon"], s_lat, s_lon) <= CIRCULAR_WALK_SAME_POINT_M
                    or haversine_m(g_end["lat"], g_end["lon"], e_lat, e_lon) <= CIRCULAR_WALK_SAME_POINT_M
                ):
                    g_end = None

                if g_start and g_end and haversine_m(g_start["lat"], g_start["lon"], g_end["lat"], g_end["lon"]) <= CIRCULAR_WALK_SAME_POINT_M:
                    place_markers.append(
                        {
                            "role": "start_end",
                            "ghost": True,
                            "leg_label": g_start.get("label") or g_end.get("label") or "",
                            "name": "",
                            "slug": None,
                            "url": None,
                            "lat": g_start["lat"],
                            "lon": g_start["lon"],
                        }
                    )
                else:
                    if g_start:
                        place_markers.append(
                            {
                                "role": "start",
                                "ghost": True,
                                "leg_label": g_start.get("label") or "",
                                "name": "",
                                "slug": None,
                                "url": None,
                                "lat": g_start["lat"],
                                "lon": g_start["lon"],
                            }
                        )
                    if g_end:
                        place_markers.append(
                            {
                                "role": "end",
                                "ghost": True,
                                "leg_label": g_end.get("label") or "",
                                "name": "",
                                "slug": None,
                                "url": None,
                                "lat": g_end["lat"],
                                "lon": g_end["lon"],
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

        near_miss_markers: List[Dict] = []
        if not p["strip_location"] and p.get("near_misses"):
            for nm in p["near_misses"]:
                hid = nm.get("id")
                h = dobih_hills.get(hid)
                if h and h.get("lat") is not None and h.get("lon") is not None:
                    nm_url = (
                        f"/hills/{h['slug']}/"
                        if hid in all_bagged_ids
                        else f"https://www.hill-bagging.co.uk/mountaindetails.php?rf={hid}"
                    )
                    nm_entry: Dict = {
                        "id": hid,
                        "name": h["name"],
                        "slug": h["slug"],
                        "url": nm_url,
                        "metres": h["metres"],
                        "feet": h["feet"],
                        "lat": round(float(h["lat"]), 6),
                        "lon": round(float(h["lon"]), 6),
                        "dist_m": nm.get("dist_m"),
                        "reason": nm.get("reason") or "",
                    }
                    if nm.get("track_ele_m") is not None:
                        nm_entry["track_ele_m"] = nm["track_ele_m"]
                    near_miss_markers.append(nm_entry)

        has_track = bool(p["coord_segments"])
        has_ferries = bool(p.get("ferries"))
        has_photos = bool(p["photos"])
        has_places = bool(place_markers)
        has_hills = bool(hill_markers)
        has_near_miss_hills = bool(near_miss_markers)
        has_any_map_data = has_track or has_ferries or has_photos or has_places or has_hills or has_near_miss_hills
        if p["show_map"] is False:
            emit_post_map = False
        elif p["show_map"] is True:
            emit_post_map = has_any_map_data
        else:
            # Default: only show a post-page map when the post has a track log, ferry track, or hills
            emit_post_map = has_track or has_ferries or has_hills
        if emit_post_map:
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
                if p.get("elevation_segment_styles"):
                    props["elevation_segment_styles"] = p["elevation_segment_styles"]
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
            if p.get("leg_transitions"):
                solid_se_pts = [(pm["lat"], pm["lon"]) for pm in place_markers if not pm.get("ghost")]
                filtered_tr = [
                    tr
                    for tr in p["leg_transitions"]
                    if not any(
                        haversine_m(tr["lat"], tr["lon"], slat, slon) <= CIRCULAR_WALK_SAME_POINT_M
                        for slat, slon in solid_se_pts
                    )
                ]
                if filtered_tr:
                    props["leg_transitions"] = filtered_tr
            if has_hills:
                props["hills"] = hill_markers
            if has_near_miss_hills:
                props["near_miss_hills"] = near_miss_markers
            if p.get("styled_tracks"):
                props["styled_tracks"] = p["styled_tracks"]
                if p.get("track_legend"):
                    props["track_legend"] = p["track_legend"]
                geom_segs = p.get("walk_coord_segments") or []
                route_geom = track_geometry(geom_segs) if geom_segs else None
            else:
                route_geom = track_geometry(p["coord_segments"]) if has_track else None
            route_json = {
                "type": "Feature",
                "properties": props,
                "geometry": route_geom,
            }
            active_route_files.add(f"{rkey}.json")
            if p["clean_gpx_name"]:
                active_route_files.add(p["clean_gpx_name"])
            out_rj_path = gen_static / "routes" / f"{rkey}.json"
            new_rj_text = json.dumps(route_json, separators=(",", ":"))
            write_output(out_rj_path, new_rj_text, skip_if_unchanged=not args.rebuild_routes)

    # Remove stale route files (e.g. deleted posts or posts newly marked strip_location)
    for old_f in (gen_static / "routes").iterdir():
        if old_f.is_file() and old_f.suffix in (".json", ".gpx") and old_f.name not in active_route_files:
            old_f.unlink()
            vlog(f"  DELETE    {_rel(old_f)} (stale)", level=2)

    # Persist non-public track cache metadata
    write_output(
        track_cache_path,
        json.dumps({"version": ROUTE_CACHE_VERSION, "routes": new_track_cache}, separators=(",", ":"), ensure_ascii=False),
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
        by_via: Dict[str, List[Dict]] = collections.defaultdict(list)
        for s in stages:
            ss, _ = canon_place(s["start"])
            es, _ = canon_place(s["end"])
            by_start[ss].append(s)
            by_end[es].append(s)
            for vp in s.get("via") or []:
                vs, _ = canon_place(vp)
                if vs and vs not in (ss, es):
                    by_via[vs].append(s)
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

        place_degree: Dict[str, int] = collections.defaultdict(int)
        for p_slug, plist in by_start.items():
            place_degree[p_slug] += len(plist)
        for p_slug, plist in by_end.items():
            place_degree[p_slug] += len(plist)
        for p_slug, plist in by_via.items():
            place_degree[p_slug] += len(plist)

        # Order stages by following connected chains across the walk graph
        # (preferring directed start->end continuation, falling back to undirected
        # head-to-head / tail-to-tail links for bi-directional walks, and continuing
        # into mid-stage branches attached via `via:` places).
        visited = set()
        ordered_stages = []
        deg1_directed_heads = [
            s for s in stages
            if place_degree[canon_place(s["start"])[0]] == 1 and canon_place(s["start"])[0] not in by_end
        ]
        deg1_any = [
            s for s in stages
            if place_degree[canon_place(s["start"])[0]] == 1 or place_degree[canon_place(s["end"])[0]] == 1
        ]
        directed_heads = [s for s in stages if canon_place(s["start"])[0] not in by_end]
        for seed in deg1_directed_heads + deg1_any + directed_heads + stages:
            if seed["url"] in visited:
                continue
            cur = seed
            ss0, _ = canon_place(cur["start"])
            es0, _ = canon_place(cur["end"])
            # Start from the degree-1 endpoint if touching one, so exit is the other endpoint
            if place_degree[es0] == 1 and place_degree[ss0] > 1:
                cur_exit = ss0
            else:
                cur_exit = es0
            pending_via: List[Tuple[str, Dict]] = []
            while cur and cur["url"] not in visited:
                visited.add(cur["url"])
                ordered_stages.append(cur)
                for vp in cur.get("via") or []:
                    vs, _ = canon_place(vp)
                    if vs:
                        for cand in by_start.get(vs, []) + by_end.get(vs, []):
                            if cand["url"] not in visited:
                                pending_via.append((vs, cand))
                # Prefer directed continuation (next.start == cur_exit)
                nxt_dir = [c for c in by_start.get(cur_exit, []) if c["url"] not in visited]
                if nxt_dir:
                    cur = nxt_dir[0]
                    cur_exit = canon_place(cur["end"])[0]
                    continue
                # Fall back to undirected continuation (next.end == cur_exit, walked in reverse)
                nxt_rev = [c for c in by_end.get(cur_exit, []) if c["url"] not in visited]
                if nxt_rev:
                    cur = nxt_rev[0]
                    cur_exit = canon_place(cur["start"])[0]
                    continue
                # Fall back to parent stage passing through cur_exit via `via:`
                nxt_via_parent = [c for c in by_via.get(cur_exit, []) if c["url"] not in visited]
                if nxt_via_parent:
                    cur = nxt_via_parent[0]
                    cur_exit = canon_place(cur["end"])[0]
                    continue
                # Continue with any queued mid-stage branch off this chain
                cur = None
                while pending_via:
                    vs, cand = pending_via.pop(0)
                    if cand["url"] not in visited:
                        cur = cand
                        cs, _ = canon_place(cand["start"])
                        ce, _ = canon_place(cand["end"])
                        cur_exit = ce if cs == vs else cs
                        break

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

        def _stage_branch(st: Dict) -> str:
            wn = st.get("walk_nav", {}).get(wslug)
            if isinstance(wn, dict) and str(wn.get("branch") or "").strip():
                return str(wn["branch"]).strip()
            if st.get("branches", {}).get(wslug):
                return st["branches"][wslug]
            return st.get("branch") or ""

        stage_by_ref: Dict[str, Dict] = {}
        for st in ordered_stages:
            u = st["url"]
            stage_by_ref[u] = st
            stage_by_ref[u.rstrip("/")] = st
            slug_part = u.strip("/").split("/")[-1]
            if slug_part and slug_part not in stage_by_ref:
                stage_by_ref[slug_part] = st
            if st.get("rel_path"):
                stage_by_ref[st["rel_path"]] = st

        def _resolve_nav_override(val, default_side: str, shared_place_slug: str) -> List[Tuple[Dict, str, bool]]:
            if val is False or val == []:
                return []
            items = val if isinstance(val, list) else [val]
            resolved: List[Tuple[Dict, str, bool]] = []
            seen_u = set()
            for item in items:
                ref = str(item or "").strip()
                if not ref:
                    continue
                target = stage_by_ref.get(ref) or stage_by_ref.get(ref.rstrip("/")) or stage_by_ref.get(ref.strip("/").split("/")[-1])
                if not target or target["url"] in seen_u:
                    continue
                seen_u.add(target["url"])
                ts, _ = canon_place(target["start"])
                te, _ = canon_place(target["end"])
                if ts == shared_place_slug:
                    place_txt = target["end"]
                elif te == shared_place_slug:
                    place_txt = target["start"]
                else:
                    place_txt = target["start"] if default_side == "prev" else target["end"]
                resolved.append((target, place_txt, False))
            return resolved

        def _format_nav_links(pairs: List[Tuple[Dict, str, bool]]) -> List[Dict]:
            place_counts = collections.Counter(p_txt.strip().lower() for _, p_txt, _ in pairs)
            multi = len(pairs) > 1
            out_links: List[Dict] = []
            for cand, place_txt, is_via_parent in pairs:
                br = _stage_branch(cand)
                sub = str(cand.get("subtitle") or "").strip()
                label = place_txt
                if place_counts[place_txt.strip().lower()] > 1:
                    disambig = br or sub or cand["date_ymd"]
                    if disambig:
                        label = f"{place_txt} ({disambig})"
                elif multi and br and br.lower() not in place_txt.lower():
                    label = f"{place_txt} ({br})"
                entry = {
                    "place": label,
                    "raw_place": place_txt,
                    "title": cand["title"],
                    "url": None if cand["unpublished"] else cand["url"],
                    "unpublished": cand["unpublished"],
                }
                if br:
                    entry["branch"] = br
                if is_via_parent:
                    entry["via_parent"] = True
                out_links.append(entry)
            return out_links

        for idx, s in enumerate(ordered_stages, 1):
            route_run_mi = round(route_run_mi + s["distance_mi"], 2)
            route_run_km = round(route_run_km + s["distance_km"], 2)
            cum_mi = chrono_cum_mi[s["url"]]
            cum_km = chrono_cum_km[s["url"]]
            ss, sname = canon_place(s["start"])
            es, ename = canon_place(s["end"])
            s_endpoints = {ss, es}
            s_branch = _stage_branch(s)
            wn_override = s.get("walk_nav", {}).get(wslug) if isinstance(s.get("walk_nav"), dict) else None

            if isinstance(wn_override, dict) and "prev" in wn_override:
                prev_pairs = _resolve_nav_override(wn_override["prev"], "prev", ss)
            else:
                prev_pairs = [(c, c["start"], False) for c in by_end.get(ss, []) if c["url"] != s["url"]]
                # Same-endpoint undirected fallback (bi-directional walks at degree >= 2 and T-junctions at degree >= 3,
                # excluding parallel alternatives sharing both endpoints)
                if place_degree[ss] >= 2:
                    seen_prev_urls = {c["url"] for c, _, _ in prev_pairs}
                    covered_places = {canon_place(c["start"])[0] for c, _, _ in prev_pairs}
                    for c in by_start.get(ss, []):
                        if c["url"] == s["url"] or c["url"] in seen_prev_urls:
                            continue
                        cs, ce = canon_place(c["start"])[0], canon_place(c["end"])[0]
                        if {cs, ce} == s_endpoints or ce in covered_places:
                            continue
                        prev_pairs.append((c, c["end"], False))
                        seen_prev_urls.add(c["url"])
                        covered_places.add(ce)
                    # Parent stages passing through ss mid-stage via `via:`
                    for c in by_via.get(ss, []):
                        if c["url"] == s["url"] or c["url"] in seen_prev_urls:
                            continue
                        prev_pairs.append((c, c["start"], True))
                        prev_pairs.append((c, c["end"], True))
                        seen_prev_urls.add(c["url"])

            if isinstance(wn_override, dict) and "next" in wn_override:
                next_pairs = _resolve_nav_override(wn_override["next"], "next", es)
            else:
                next_pairs = [(c, c["end"], False) for c in by_start.get(es, []) if c["url"] != s["url"]]
                # Same-endpoint undirected fallback (bi-directional walks at degree >= 2 and T-junctions at degree >= 3,
                # excluding parallel alternatives sharing both endpoints)
                if place_degree[es] >= 2:
                    seen_next_urls = {c["url"] for c, _, _ in next_pairs}
                    covered_places = {canon_place(c["end"])[0] for c, _, _ in next_pairs}
                    for c in by_end.get(es, []):
                        if c["url"] == s["url"] or c["url"] in seen_next_urls:
                            continue
                        cs, ce = canon_place(c["start"])[0], canon_place(c["end"])[0]
                        if {cs, ce} == s_endpoints or cs in covered_places:
                            continue
                        next_pairs.append((c, c["start"], False))
                        seen_next_urls.add(c["url"])
                        covered_places.add(cs)
                    # Parent stages passing through es mid-stage via `via:`
                    for c in by_via.get(es, []):
                        if c["url"] == s["url"] or c["url"] in seen_next_urls:
                            continue
                        next_pairs.append((c, c["start"], True))
                        next_pairs.append((c, c["end"], True))
                        seen_next_urls.add(c["url"])

            prev_links = _format_nav_links(prev_pairs)
            next_links = _format_nav_links(next_pairs)

            mid_junctions: List[Dict] = []
            via_places_meta: List[Dict] = []
            for vp in s.get("via") or []:
                vs, vname = canon_place(vp)
                if not vs or vs in (ss, es):
                    continue
                via_places_meta.append({"place": vname, "slug": vs})
                mpairs: List[Tuple[Dict, str, bool]] = []
                seen_mid_u = {s["url"]}
                for c in by_start.get(vs, []):
                    if c["url"] not in seen_mid_u:
                        mpairs.append((c, c["end"], False))
                        seen_mid_u.add(c["url"])
                for c in by_end.get(vs, []):
                    if c["url"] not in seen_mid_u:
                        mpairs.append((c, c["start"], False))
                        seen_mid_u.add(c["url"])
                mid_junctions.append(
                    {
                        "place": vname,
                        "slug": vs,
                        "links": _format_nav_links(mpairs),
                    }
                )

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
                "start_place": s["start"],
                "end_place": s["end"],
                "prev": prev_links[0] if prev_links else None,
                "next": next_links[0] if next_links else None,
                "prev_links": prev_links,
                "next_links": next_links,
            }
            if mid_junctions:
                nav["mid_junctions"] = mid_junctions
            if s_branch:
                nav["branch"] = s_branch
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
            if via_places_meta:
                stage_row["via_places"] = via_places_meta
            if s_branch:
                stage_row["branch"] = s_branch
            if stage_slug:
                stage_row["slug"] = stage_slug
            stage_rows.append(stage_row)
            if s["coord_segments"] or s.get("styled_tracks"):
                wf_props = {"title": s["title"], "url": s["url"], "stage": idx, "color": s["track_color"]}
                if s.get("subtitle"):
                    wf_props["subtitle"] = str(s["subtitle"]).strip()
                _append_overview_features(
                    walk_features,
                    wf_props,
                    s["coord_segments"],
                    s.get("walk_coord_segments"),
                    s.get("styled_tracks"),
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
            write_output(
                gen_static / "walks" / f"{wslug}.geojson",
                json.dumps({"type": "FeatureCollection", "features": walk_features}, separators=(",", ":")),
            )

        walks_data[wslug] = {
            "name": walk_name,
            "slug": wslug,
            "color": walk_ferry_color,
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
    ascents_by_hill, post_hills_out, post_counts_out, lists_out, bagged_hills_detail = build_hills_data(
        posts=posts,
        dobih_hills=dobih_hills,
        dobih_by_class=dobih_by_class,
        hill_lists_cfg=hill_lists_cfg,
        extra_ascents_cfg=extra_ascents_cfg,
        root=root,
        exports_dir=exports_dir if args.staging else None,
    )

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
        written_cat_maps = set()

        def walk_node(raw_node: Dict, ancestors: List[Dict], depth: int) -> Tuple[Optional[Dict], List[Dict], set]:
            name = raw_node["name"]
            s = slugify(name)
            placed_slugs.add(s)
            url = f"/{tax_name}/{s}/"
            bc = ancestors + [{"name": name, "slug": s, "url": url}]

            child_nodes = []
            desc_slugs = {s}
            desc_posts_by_url: Dict[str, Dict] = {}
            for p in direct_posts.get(s, []):
                desc_posts_by_url[p["url"]] = p

            for ch in raw_node.get("children") or []:
                cnode, cposts, cslugs = walk_node(ch, bc, depth + 1)
                if cnode is not None:
                    child_nodes.append(cnode)
                    desc_slugs.update(cslugs)
                    for cp in cposts:
                        desc_posts_by_url[cp["url"]] = cp

            all_p = sorted(desc_posts_by_url.values(), key=lambda x: (x["date"], x["url"]), reverse=True)
            if not all_p and not child_nodes:
                return None, [], set()

            b = make_bucket()
            for p in all_p:
                add_to_bucket(b, p)
            totals = finalize_bucket(b)
            has_direct = bool(direct_posts.get(s))

            has_map = False
            if tax_name == "categories":
                if s in walks_data:
                    has_map = bool(walks_data[s].get("has_map"))
                else:
                    cat_features = []
                    for p in all_p:
                        if p["unpublished"] or p["strip_location"]:
                            continue
                        if p.get("coord_segments") or p.get("styled_tracks"):
                            cf_props = {
                                "title": p["title"],
                                "url": p["url"],
                                "date": p["date_ymd"],
                                "color": p["track_color"],
                                "color_label": p.get("track_color_label") or "",
                            }
                            if p.get("subtitle"):
                                cf_props["subtitle"] = p["subtitle"]
                            _append_overview_features(
                                cat_features,
                                cf_props,
                                p.get("coord_segments"),
                                p.get("walk_coord_segments"),
                                p.get("styled_tracks"),
                            )
                        for fc in p.get("ferries") or []:
                            fprops = {
                                "kind": "ferry",
                                "title": fc["name"],
                                "url": p["url"],
                                "date": p["date_ymd"],
                                "color": p["track_color"],
                                "color_label": p.get("track_color_label") or "",
                            }
                            if fc.get("from"):
                                fprops["from"] = fc["from"]
                            if fc.get("to"):
                                fprops["to"] = fc["to"]
                            cat_features.append(
                                {
                                    "type": "Feature",
                                    "properties": fprops,
                                    "geometry": {"type": "LineString", "coordinates": fc["coords"]},
                                }
                            )
                    seen_trail_ferries = set()
                    for tf in trail_ferries:
                        tf_trails = set(tf.get("trails") or [])
                        if tf_trails & desc_slugs:
                            tf_key = (tf["name"], tf.get("from") or "", tf.get("to") or "")
                            if tf_key in seen_trail_ferries:
                                continue
                            seen_trail_ferries.add(tf_key)
                            tf_color, _ = resolve_track_color({}, [name])
                            fprops = {"kind": "ferry", "title": tf["name"], "color": tf_color}
                            if tf.get("from"):
                                fprops["from"] = tf["from"]
                            if tf.get("to"):
                                fprops["to"] = tf["to"]
                            cat_features.append(
                                {
                                    "type": "Feature",
                                    "properties": fprops,
                                    "geometry": {"type": "LineString", "coordinates": tf["coords"]},
                                }
                            )
                    if cat_features:
                        fname = f"{s}.geojson"
                        write_output(
                            gen_static / "categories" / fname,
                            json.dumps({"type": "FeatureCollection", "features": cat_features}, separators=(",", ":")),
                        )
                        written_cat_maps.add(fname)
                        has_map = True

            node_summary = {
                "name": name,
                "slug": s,
                "url": url,
                "depth": depth,
                "has_direct": has_direct,
                "is_group_only": (not has_direct) and bool(child_nodes),
                "has_map": has_map,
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
                "has_map": has_map,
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
            return node_summary, all_p, desc_slugs

        root_list = []
        for top in (tree_cfg or {}).get(tax_name) or []:
            node, _, _ = walk_node(top, [], 0)
            if node is not None:
                root_list.append(node)

        # Append any term used in posts that wasn't listed in data/taxonomy_tree.yaml
        for s in sorted(direct_posts.keys()):
            if s not in placed_slugs:
                node, _, _ = walk_node({"name": term_display[s]}, [], 0)
                if node is not None:
                    root_list.append(node)

        if tax_name == "categories":
            cat_dir = gen_static / "categories"
            for old_f in cat_dir.iterdir():
                if old_f.is_file() and old_f.name not in written_cat_maps:
                    old_f.unlink()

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
    write_output(
        gen_data / "taxonomy_tree.json",
        json.dumps(taxonomy_tree_out, indent=2, ensure_ascii=False),
    )
    _TOPO_FALLBACK_COLOURS = [
        "#2563eb",
        "#16a34a",
        "#d97706",
        "#9333ea",
        "#dc2626",
        "#0891b2",
        "#c026d3",
        "#4f46e5",
    ]

    def _build_post_topo() -> Dict[str, Dict]:
        # Build global place -> stages index across all walks for cross-trail interchanges & crossings
        stages_by_place: Dict[str, List[Dict]] = collections.defaultdict(list)
        for ws, wdata in walks_data.items():
            wname = wdata["name"]
            wcol = str(wdata.get("color") or "").strip()
            for sr in wdata.get("stages") or []:
                s_slug = sr.get("start_slug") or ""
                e_slug = sr.get("end_slug") or ""
                if s_slug:
                    stages_by_place[s_slug].append(
                        {
                            "walk_slug": ws,
                            "walk_name": wname,
                            "color": wcol,
                            "url": sr.get("url"),
                            "title": sr.get("title") or "",
                            "unpublished": bool(sr.get("unpublished")),
                            "other_place": sr.get("end") or "",
                            "branch": sr.get("branch") or "",
                        }
                    )
                if e_slug:
                    stages_by_place[e_slug].append(
                        {
                            "walk_slug": ws,
                            "walk_name": wname,
                            "color": wcol,
                            "url": sr.get("url"),
                            "title": sr.get("title") or "",
                            "unpublished": bool(sr.get("unpublished")),
                            "other_place": sr.get("start") or "",
                            "branch": sr.get("branch") or "",
                        }
                    )
                for vp in sr.get("via_places") or []:
                    v_slug = vp.get("slug") or ""
                    if not v_slug:
                        continue
                    for other_p in (sr.get("start") or "", sr.get("end") or ""):
                        if other_p:
                            stages_by_place[v_slug].append(
                                {
                                    "walk_slug": ws,
                                    "walk_name": wname,
                                    "color": wcol,
                                    "url": sr.get("url"),
                                    "title": sr.get("title") or "",
                                    "unpublished": bool(sr.get("unpublished")),
                                    "other_place": other_p,
                                    "branch": sr.get("branch") or "",
                                }
                            )

        # Detect cross-trail track intersections & adjacent shared corridors automatically from GPX/FIT coords
        auto_crossings: Dict[str, List[Dict]] = collections.defaultdict(list)
        auto_corridors: Dict[str, List[Dict]] = collections.defaultdict(list)

        def _dist_m_fast(p1: Tuple[float, float], p2: Tuple[float, float]) -> float:
            dlat = (p1[0] - p2[0]) * 111320.0
            dlon = (p1[1] - p2[1]) * 111320.0 * math.cos(math.radians(p1[0]))
            return math.hypot(dlat, dlon)

        post_by_url = {p["url"]: p for p in posts if p.get("url")}
        tracked_stages: List[Dict] = []
        for pu, nmap in post_walk_nav.items():
            if not nmap:
                continue
            pobj = post_by_url.get(pu)
            if not pobj:
                continue
            segs = pobj.get("walk_coord_segments") or pobj.get("coord_segments") or []
            raw_pts: List[Tuple[float, float]] = []
            for seg in segs:
                for pt in seg:
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                        raw_pts.append((float(pt[1]), float(pt[0])))
            if len(raw_pts) < 2:
                continue
            ds_pts: List[Tuple[float, float]] = [raw_pts[0]]
            cum_m: List[float] = [0.0]
            for pt in raw_pts[1:]:
                prev = ds_pts[-1]
                d = _dist_m_fast(prev, pt)
                if d < 60.0:
                    continue
                if d > 90.0:
                    steps = max(2, int(math.ceil(d / 60.0)))
                    for s_i in range(1, steps + 1):
                        frac = s_i / steps
                        ipt = (prev[0] + (pt[0] - prev[0]) * frac, prev[1] + (pt[1] - prev[1]) * frac)
                        cum_m.append(cum_m[-1] + d / steps)
                        ds_pts.append(ipt)
                else:
                    ds_pts.append(pt)
                    cum_m.append(cum_m[-1] + d)
            if ds_pts[-1] != raw_pts[-1]:
                cum_m.append(cum_m[-1] + _dist_m_fast(ds_pts[-1], raw_pts[-1]))
                ds_pts.append(raw_pts[-1])
            if cum_m[-1] < 200.0:
                continue
            lats = [pt[0] for pt in ds_pts]
            lons = [pt[1] for pt in ds_pts]
            ref_n = next(iter(nmap.values()))
            tracked_stages.append(
                {
                    "url": pu,
                    "title": pobj.get("title") or "",
                    "unpublished": bool(pobj.get("unpublished")),
                    "walk_slugs": set(nmap.keys()),
                    "start_slug": ref_n.get("start_slug") or "",
                    "end_slug": ref_n.get("end_slug") or "",
                    "start_place": ref_n.get("start_place") or "",
                    "end_place": ref_n.get("end_place") or "",
                    "pts": ds_pts,
                    "cum": cum_m,
                    "total": cum_m[-1],
                    "bbox": (min(lats), max(lats), min(lons), max(lons)),
                }
            )

        def _record_track_hit(me: Dict, other: Dict, near_pairs: List[Tuple[int, int]]) -> None:
            if not near_pairs:
                return
            first_me, first_other = near_pairs[0]
            last_me, last_other = near_pairs[-1]
            t0 = me["cum"][first_me] / me["total"]
            t1 = me["cum"][last_me] / me["total"]
            span_m = me["cum"][last_me] - me["cum"][first_me]
            same_dir = first_other <= last_other
            entry_place = other["start_place"] if same_dir else other["end_place"]
            exit_place = other["end_place"] if same_dir else other["start_place"]
            if not entry_place or not exit_place:
                return
            # Endpoint snap (e.g. hyphen differences like "Bowness on Solway" vs "Bowness-on-Solway")
            if (t1 <= 0.04 or t0 >= 0.96) and span_m < 800.0:
                snap_slug = me["start_slug"] if t1 <= 0.04 else me["end_slug"]
                if snap_slug:
                    for ows in sorted(other["walk_slugs"]):
                        owdata = walks_data.get(ows) or {}
                        for op in (entry_place, exit_place):
                            if op.strip().lower() not in (me["start_place"].strip().lower(), me["end_place"].strip().lower()):
                                stages_by_place[snap_slug].append(
                                    {
                                        "walk_slug": ows,
                                        "walk_name": owdata.get("name") or ows,
                                        "color": str(owdata.get("color") or "").strip(),
                                        "url": None if other["unpublished"] else other["url"],
                                        "title": other["title"],
                                        "unpublished": other["unpublished"],
                                        "other_place": op,
                                        "branch": "",
                                    }
                                )
                return
            hit_meta = {
                "walk_slugs": sorted(other["walk_slugs"]),
                "url": None if other["unpublished"] else other["url"],
                "title": other["title"],
                "unpublished": other["unpublished"],
                "entry_place": entry_place,
                "exit_place": exit_place,
                "t0": t0,
                "t1": t1,
                "t_mid": (t0 + t1) / 2.0,
                "span_m": span_m,
            }
            if span_m >= 1000.0 and (t1 - t0) >= 0.08:
                auto_corridors[me["url"]].append(hit_meta)
            else:
                auto_crossings[me["url"]].append(hit_meta)

        for i in range(len(tracked_stages)):
            sa = tracked_stages[i]
            ba = sa["bbox"]
            for j in range(i + 1, len(tracked_stages)):
                sb = tracked_stages[j]
                if sa["walk_slugs"] & sb["walk_slugs"]:
                    continue
                if {sa["start_slug"], sa["end_slug"]} & {sb["start_slug"], sb["end_slug"]}:
                    continue
                bb = sb["bbox"]
                if ba[1] + 0.0012 < bb[0] or bb[1] + 0.0012 < ba[0] or ba[3] + 0.0024 < bb[2] or bb[3] + 0.0024 < ba[2]:
                    continue
                near_a: List[Tuple[int, int]] = []
                near_b_map: Dict[int, Tuple[float, int]] = {}
                for ia, pa in enumerate(sa["pts"]):
                    if pa[0] < bb[0] - 0.0012 or pa[0] > bb[1] + 0.0012 or pa[1] < bb[2] - 0.0024 or pa[1] > bb[3] + 0.0024:
                        continue
                    best_d = 60.01
                    best_ib = -1
                    for ib, pb in enumerate(sb["pts"]):
                        if abs(pa[0] - pb[0]) > 0.0008 or abs(pa[1] - pb[1]) > 0.0016:
                            continue
                        d = _dist_m_fast(pa, pb)
                        if d <= 60.0:
                            if d < best_d:
                                best_d = d
                                best_ib = ib
                            prev_b = near_b_map.get(ib)
                            if prev_b is None or d < prev_b[0]:
                                near_b_map[ib] = (d, ia)
                    if best_ib >= 0:
                        near_a.append((ia, best_ib))
                if near_a:
                    _record_track_hit(sa, sb, near_a)
                    near_b = [(ib, near_b_map[ib][1]) for ib in sorted(near_b_map.keys())]
                    _record_track_hit(sb, sa, near_b)

        out: Dict[str, Dict] = {}
        for post_url, navs_map in post_walk_nav.items():
            if not navs_map:
                continue
            # Deterministic line order: featured walk first (if present), then alphabetical by walk name
            ordered_slugs = sorted(
                navs_map.keys(),
                key=lambda ws: (0 if (featured_walk_slug and ws == featured_walk_slug) else 1, navs_map[ws]["walk_name"].lower()),
            )
            post_wslugs = set(ordered_slugs)
            used_cols: set = set()
            lines: List[Dict] = []

            def _alloc_colour(raw_col: str) -> str:
                col = str(raw_col or "").strip()
                if not col or col.lower() in used_cols:
                    for cand_col in _TOPO_FALLBACK_COLOURS:
                        if cand_col.lower() not in used_cols:
                            col = cand_col
                            break
                    else:
                        col = col or _TOPO_FALLBACK_COLOURS[len(used_cols) % len(_TOPO_FALLBACK_COLOURS)]
                used_cols.add(col.lower())
                return col

            for ws in ordered_slugs:
                nav = navs_map[ws]
                col = _alloc_colour((walks_data.get(ws) or {}).get("color") or "")
                lines.append(
                    {
                        "walk_slug": ws,
                        "walk_name": nav["walk_name"],
                        "color": col,
                        "stage_num": nav["stage_num"],
                        "stage_total": nav["stage_total"],
                        "completed": nav["completed"],
                        "cum_mi": nav["cum_mi"],
                        "total_mi": nav["total_mi"],
                        "branch": nav.get("branch") or "",
                    }
                )

            ref_nav = navs_map[ordered_slugs[0]]
            start_place = ref_nav.get("start_place") or ref_nav.get("start_slug") or ""
            end_place = ref_nav.get("end_place") or ref_nav.get("end_slug") or ""
            start_slug = ref_nav.get("start_slug") or ""
            end_slug = ref_nav.get("end_slug") or ""

            connecting_lines_by_slug: Dict[str, Dict] = {}
            connecting_line_order: List[str] = []

            def _ensure_connecting_line(ws: str, wname: str, raw_col: str, at_place: str) -> Dict:
                if ws not in connecting_lines_by_slug:
                    col = _alloc_colour(raw_col)
                    connecting_lines_by_slug[ws] = {
                        "walk_slug": ws,
                        "walk_name": wname,
                        "color": col,
                        "places": [at_place] if at_place else [],
                    }
                    connecting_line_order.append(ws)
                elif at_place and at_place not in connecting_lines_by_slug[ws]["places"]:
                    connecting_lines_by_slug[ws]["places"].append(at_place)
                return connecting_lines_by_slug[ws]

            def _group_side(side_key: str, endpoint_slug: str, endpoint_place: str) -> List[Dict]:
                grouped: Dict[Tuple[str, str], Dict] = {}
                same_order: List[Tuple[str, str]] = []
                seen_urls: set = {post_url}
                for li, ws in enumerate(ordered_slugs):
                    nav = navs_map[ws]
                    side_links = nav.get(f"{side_key}_links") or ([nav[side_key]] if nav.get(side_key) else [])
                    for lk in side_links:
                        u = lk.get("url") or ""
                        if u:
                            seen_urls.add(u)
                        raw_p = lk.get("raw_place") or lk.get("place") or ""
                        gkey = (u, raw_p.strip().lower())
                        if gkey not in grouped:
                            grouped[gkey] = {
                                "url": lk.get("url"),
                                "place": lk.get("place") or raw_p,
                                "raw_place": raw_p,
                                "title": lk.get("title") or raw_p,
                                "unpublished": bool(lk.get("unpublished")),
                                "branch": lk.get("branch") or "",
                                "line_indices": [],
                                "cross_colors": [],
                                "is_cross": False,
                                "via_parent": bool(lk.get("via_parent")),
                            }
                            same_order.append(gkey)
                        elif lk.get("via_parent"):
                            grouped[gkey]["via_parent"] = True
                        if li not in grouped[gkey]["line_indices"]:
                            grouped[gkey]["line_indices"].append(li)

                # Add cross-trail stages touching this endpoint (other trails only)
                cross_grouped: Dict[Tuple[str, str], Dict] = {}
                cross_order: List[Tuple[str, str]] = []
                for cand in stages_by_place.get(endpoint_slug, []):
                    cws = cand["walk_slug"]
                    if cws in post_wslugs:
                        continue
                    cu = cand.get("url") or ""
                    if cu and cu in seen_urls:
                        continue
                    other_p = cand.get("other_place") or ""
                    if not other_p or other_p.strip().lower() in (start_place.strip().lower(), end_place.strip().lower()):
                        continue
                    gkey = (cu, other_p.strip().lower())
                    cl_meta = _ensure_connecting_line(cws, cand["walk_name"], cand["color"], endpoint_place)
                    if gkey not in cross_grouped:
                        cross_grouped[gkey] = {
                            "url": cand.get("url"),
                            "place": other_p,
                            "raw_place": other_p,
                            "title": f"{cand['title']} ({cand['walk_name']})" if cand["title"] else cand["walk_name"],
                            "unpublished": bool(cand.get("unpublished")),
                            "branch": cand.get("branch") or "",
                            "line_indices": [],
                            "cross_colors": [],
                            "is_cross": True,
                            "via_parent": False,
                        }
                        cross_order.append(gkey)
                    if cl_meta["color"] not in cross_grouped[gkey]["cross_colors"]:
                        cross_grouped[gkey]["cross_colors"].append(cl_meta["color"])

                same_list = [grouped[k] for k in same_order]
                cross_list = [cross_grouped[k] for k in cross_order]
                # For a crossing (2+ cross-trail branches + same-trail continuation), place half above and half below
                # so the current trail stays horizontal through the middle and the crossing trail runs top-to-bottom.
                if same_list and len(cross_list) >= 2:
                    half = len(cross_list) // 2
                    return cross_list[:half] + same_list + cross_list[half:]
                return same_list + cross_list

            prev_groups = _group_side("prev", start_slug, start_place)
            next_groups = _group_side("next", end_slug, end_place)

            # Collect mid-stage junctions declared via `via:` that have at least one same-trail or cross-trail branch
            mid_order: List[str] = []
            mid_names: Dict[str, str] = {}
            mid_grouped_by_slug: Dict[str, Dict[Tuple[str, str], Dict]] = collections.defaultdict(dict)
            mid_same_order_by_slug: Dict[str, List[Tuple[str, str]]] = collections.defaultdict(list)
            mid_seen_urls_by_slug: Dict[str, set] = collections.defaultdict(lambda: {post_url})
            for li, ws in enumerate(ordered_slugs):
                nav = navs_map[ws]
                for mj in nav.get("mid_junctions") or []:
                    vs = mj.get("slug") or ""
                    vname = mj.get("place") or ""
                    if not vs:
                        continue
                    if vs not in mid_names:
                        mid_order.append(vs)
                        mid_names[vs] = vname
                    for lk in mj.get("links") or []:
                        u = lk.get("url") or ""
                        if u:
                            mid_seen_urls_by_slug[vs].add(u)
                        raw_p = lk.get("raw_place") or lk.get("place") or ""
                        gkey = (u, raw_p.strip().lower())
                        if gkey not in mid_grouped_by_slug[vs]:
                            mid_grouped_by_slug[vs][gkey] = {
                                "url": lk.get("url"),
                                "place": lk.get("place") or raw_p,
                                "raw_place": raw_p,
                                "title": lk.get("title") or raw_p,
                                "unpublished": bool(lk.get("unpublished")),
                                "branch": lk.get("branch") or "",
                                "line_indices": [],
                                "cross_colors": [],
                                "is_cross": False,
                            }
                            mid_same_order_by_slug[vs].append(gkey)
                        if li not in mid_grouped_by_slug[vs][gkey]["line_indices"]:
                            mid_grouped_by_slug[vs][gkey]["line_indices"].append(li)

            active_mids: List[Dict] = []
            for vs in mid_order:
                vname = mid_names[vs]
                seen_u = mid_seen_urls_by_slug[vs]
                cross_m_grouped: Dict[Tuple[str, str], Dict] = {}
                cross_m_order: List[Tuple[str, str]] = []
                for cand in stages_by_place.get(vs, []):
                    cws = cand["walk_slug"]
                    if cws in post_wslugs:
                        continue
                    cu = cand.get("url") or ""
                    if cu and cu in seen_u:
                        continue
                    other_p = cand.get("other_place") or ""
                    if not other_p or other_p.strip().lower() in (start_place.strip().lower(), end_place.strip().lower()):
                        continue
                    gkey = (cu, other_p.strip().lower())
                    cl_meta = _ensure_connecting_line(cws, cand["walk_name"], cand["color"], vname)
                    if gkey not in cross_m_grouped:
                        cross_m_grouped[gkey] = {
                            "url": cand.get("url"),
                            "place": other_p,
                            "raw_place": other_p,
                            "title": f"{cand['title']} ({cand['walk_name']})" if cand["title"] else cand["walk_name"],
                            "unpublished": bool(cand.get("unpublished")),
                            "branch": cand.get("branch") or "",
                            "line_indices": [],
                            "cross_colors": [],
                            "is_cross": True,
                        }
                        cross_m_order.append(gkey)
                    if cl_meta["color"] not in cross_m_grouped[gkey]["cross_colors"]:
                        cross_m_grouped[gkey]["cross_colors"].append(cl_meta["color"])
                mgroups = [mid_grouped_by_slug[vs][k] for k in mid_same_order_by_slug[vs]] + [
                    cross_m_grouped[k] for k in cross_m_order
                ]
                if mgroups:
                    active_mids.append({"slug": vs, "place": vname, "groups": mgroups})

            # Collect deduplicated automatic track crossings & adjacent shared corridors for this post
            linked_urls: set = {post_url}
            for grp in prev_groups + next_groups:
                if grp.get("url"):
                    linked_urls.add(grp["url"])
            for mj in active_mids:
                for grp in mj["groups"]:
                    if grp.get("url"):
                        linked_urls.add(grp["url"])

            post_corridors: List[Dict] = []
            for cor in sorted(auto_corridors.get(post_url, []), key=lambda c: (c["t0"], -c["span_m"])):
                cu = cor.get("url") or ""
                if cu and cu in linked_urls:
                    continue
                if cu:
                    linked_urls.add(cu)
                cols = []
                for ows in cor["walk_slugs"]:
                    owdata = walks_data.get(ows) or {}
                    cl_meta = _ensure_connecting_line(ows, owdata.get("name") or ows, owdata.get("color") or "", "")
                    if cl_meta["color"] not in cols:
                        cols.append(cl_meta["color"])
                if cols:
                    post_corridors.append({**cor, "colors": cols})

            post_crossings: List[Dict] = []
            for cr in sorted(auto_crossings.get(post_url, []), key=lambda c: c["t_mid"]):
                cu = cr.get("url") or ""
                if cu and cu in linked_urls:
                    continue
                if cu:
                    linked_urls.add(cu)
                cols = []
                for ows in cr["walk_slugs"]:
                    owdata = walks_data.get(ows) or {}
                    cl_meta = _ensure_connecting_line(ows, owdata.get("name") or ows, owdata.get("color") or "", "")
                    if cl_meta["color"] not in cols:
                        cols.append(cl_meta["color"])
                if cols:
                    post_crossings.append({**cr, "colors": cols})

            n_lines = len(lines)
            rail_gap = 7 if n_lines > 1 else 0
            rail_span = rail_gap * (n_lines - 1)
            max_branches = max(1, len(prev_groups), len(next_groups))
            branch_gap = max(46, rail_span + 32)

            width = 640
            top_pad = 36 if active_mids else 32
            if post_corridors:
                top_pad = max(top_pad, 48 + len(post_corridors) * 24)
            if post_crossings:
                top_pad = max(top_pad, (54 + len(post_corridors) * 24) if post_corridors else 56)
            bottom_pad = 36
            span_h = (max_branches - 1) * branch_gap
            height = max(84, top_pad + span_h + rail_span + bottom_pad)
            mid_y = round(top_pad + (span_h + rail_span) / 2.0, 1)

            has_mid_feature = bool(active_mids or post_corridors or post_crossings)
            if has_mid_feature and prev_groups and next_groups:
                x_prev, x_start, x_end, x_next = 76, 208, 432, 564
            else:
                x_prev = 84
                x_start = 232 if prev_groups else 150
                x_end = 408 if next_groups else 490
                if not prev_groups and not next_groups:
                    x_start, x_end = 190, 450
                x_next = 556

            def _rail_y(idx: int) -> float:
                return round(mid_y + (idx - (n_lines - 1) / 2.0) * rail_gap, 1)

            current_rails = [
                {"x1": x_start, "x2": x_end, "y": _rail_y(i), "color": ln["color"]}
                for i, ln in enumerate(lines)
            ]

            prev_has_perp = any(g["is_cross"] or g.get("via_parent") for g in prev_groups)
            next_has_perp = any(g["is_cross"] or g.get("via_parent") for g in next_groups)

            cap_top = round(_rail_y(0) - (5 if n_lines > 1 else 6), 1)
            cap_h = round((_rail_y(n_lines - 1) - _rail_y(0)) + (10 if n_lines > 1 else 12), 1)
            cap_w = 12
            cap_rx = 6
            start_lbl_x = round(x_start + 12, 1) if prev_has_perp else x_start
            start_lbl_y = round(cap_top + cap_h + 18, 1)
            start_lbl_anchor = "start" if prev_has_perp else "middle"
            end_lbl_x = round(x_end - 12, 1) if next_has_perp else x_end
            end_lbl_y = round(cap_top + cap_h + 18, 1)
            end_lbl_anchor = "end" if next_has_perp else "middle"

            current_nodes = [
                {
                    "x": x_start,
                    "label": start_place,
                    "rect_x": round(x_start - cap_w / 2.0, 1),
                    "rect_y": cap_top,
                    "rect_w": cap_w,
                    "rect_h": cap_h,
                    "rx": cap_rx,
                    "text_x": start_lbl_x,
                    "text_y": start_lbl_y,
                    "text_anchor": start_lbl_anchor,
                },
                {
                    "x": x_end,
                    "label": end_place,
                    "rect_x": round(x_end - cap_w / 2.0, 1),
                    "rect_y": cap_top,
                    "rect_w": cap_w,
                    "rect_h": cap_h,
                    "rx": cap_rx,
                    "text_x": end_lbl_x,
                    "text_y": end_lbl_y,
                    "text_anchor": end_lbl_anchor,
                },
            ]

            def _perp_bend_path(x_j: float, y_j: float, x_n: float, y_n: float, radius: float = 16.0) -> str:
                """Leave (x_j, y_j) perpendicularly (vertically) then round 90 deg horizontally to (x_n, y_n)."""
                dy = y_n - y_j
                dx = x_n - x_j
                if abs(dy) < 1.0:
                    return f"M {x_j} {y_j} L {x_n} {y_n}"
                r = max(3.0, min(radius, abs(dy) * 0.75, abs(dx) * 0.45))
                sy = 1.0 if dy > 0 else -1.0
                sx = 1.0 if dx > 0 else -1.0
                y_corner_start = round(y_n - sy * r, 1)
                x_corner_end = round(x_j + sx * r, 1)
                return f"M {x_j} {y_j} L {x_j} {y_corner_start} Q {x_j} {y_n}, {x_corner_end} {y_n} L {x_n} {y_n}"

            def _layout_side_branches(groups: List[Dict], side: str) -> List[Dict]:
                if not groups:
                    return []
                count = len(groups)
                x_node = x_prev if side == "prev" else x_next
                x_join = x_start if side == "prev" else x_end
                # Count how many branches each perpendicular colour appears in on this side,
                # so a continuous crossing trail (appearing both above & below) stays at pos=0 on x_join.
                perp_col_freq: Dict[str, int] = collections.Counter()
                for g in groups:
                    if g["is_cross"]:
                        for c in g["cross_colors"]:
                            perp_col_freq[c] += 1
                    elif g.get("via_parent"):
                        for li in g["line_indices"]:
                            perp_col_freq[lines[li]["color"]] += 1
                out_branches: List[Dict] = []
                for bi, grp in enumerate(groups):
                    base_y = round(mid_y + (bi - (count - 1) / 2.0) * branch_gap, 1)
                    paths = []
                    node_ys = []
                    join_ys = []
                    use_perp = bool(grp["is_cross"] or grp.get("via_parent"))
                    if use_perp:
                        raw_cols = (
                            list(grp["cross_colors"])
                            if grp["is_cross"]
                            else [lines[li]["color"] for li in grp["line_indices"]]
                        )
                        cols = sorted(raw_cols, key=lambda c: (-perp_col_freq[c], raw_cols.index(c)))
                        sx = 1.0 if (x_node - x_join) >= 0 else -1.0
                        sy = 1.0 if (base_y - mid_y) >= 0 else -1.0
                        c_gap = 6.5
                        base_r = 16.0
                        for pos, col in enumerate(cols):
                            y_join = mid_y
                            # Concentric inner offset: pos=0 runs straight through x_join; pos>=1 nests inside the bend
                            x_stem = round(x_join + sx * pos * c_gap, 1)
                            y_node = round(base_y - sy * pos * c_gap, 1)
                            r_here = max(4.0, base_r - pos * c_gap)
                            node_ys.append(y_node)
                            join_ys.append(y_join)
                            d = _perp_bend_path(x_stem, y_join, x_node, y_node, radius=r_here)
                            paths.append({"d": d, "color": col})
                    else:
                        lidxs = grp["line_indices"]
                        m_cnt = len(lidxs)
                        for pos, li in enumerate(lidxs):
                            y_join = _rail_y(li)
                            y_node = round(base_y + (pos - (m_cnt - 1) / 2.0) * rail_gap, 1) if count > 1 else y_join
                            node_ys.append(y_node)
                            join_ys.append(y_join)
                            if abs(y_node - y_join) < 0.5:
                                d = f"M {x_node} {y_node} L {x_join} {y_join}"
                            else:
                                c1 = round(x_node + (x_join - x_node) * 0.45, 1)
                                c2 = round(x_join - (x_join - x_node) * 0.45, 1)
                                d = f"M {x_node} {y_node} C {c1} {y_node}, {c2} {y_join}, {x_join} {y_join}"
                            paths.append({"d": d, "color": lines[li]["color"]})

                    # Center hit-target path so the entire connecting line is effortlessly clickable
                    y_node_mid = round(sum(node_ys) / len(node_ys), 1)
                    y_join_mid = round(sum(join_ys) / len(join_ys), 1)
                    if use_perp:
                        hit_d = _perp_bend_path(x_join, y_join_mid, x_node, y_node_mid)
                    elif abs(y_node_mid - y_join_mid) < 0.5:
                        hit_d = f"M {x_node} {y_node_mid} L {x_join} {y_join_mid}"
                    else:
                        c1 = round(x_node + (x_join - x_node) * 0.45, 1)
                        c2 = round(x_join - (x_join - x_node) * 0.45, 1)
                        hit_d = f"M {x_node} {y_node_mid} C {c1} {y_node_mid}, {c2} {y_join_mid}, {x_join} {y_join_mid}"

                    n_top = round(min(node_ys) - 4.5, 1)
                    n_h = round((max(node_ys) - min(node_ys)) + 9.0, 1)
                    n_w = 10
                    if count == 1:
                        text_x = x_node
                        text_y = round(n_top + n_h + 18, 1)
                        text_anchor = "middle"
                    else:
                        text_x = round(x_node - 4, 1) if side == "prev" else round(x_node + 4, 1)
                        if bi == 0:
                            text_y = round(n_top - 6, 1)
                        elif bi == count - 1:
                            text_y = round(n_top + n_h + 15, 1)
                        else:
                            text_x = round(x_node - 10, 1) if side == "prev" else round(x_node + 10, 1)
                            text_y = round(y_node_mid + 4, 1)
                            text_anchor = "end" if side == "prev" else "start"
                        if bi == 0 or bi == count - 1:
                            text_anchor = "start" if side == "prev" else "end"

                    out_branches.append(
                        {
                            "side": side,
                            "url": grp["url"],
                            "place": grp["place"],
                            "title": grp["title"],
                            "unpublished": grp["unpublished"],
                            "branch": grp["branch"],
                            "is_cross": grp["is_cross"],
                            "accent_color": grp["cross_colors"][0] if grp["is_cross"] else "",
                            "paths": paths,
                            "hit_d": hit_d,
                            "rect_x": round(x_node - n_w / 2.0, 1),
                            "rect_y": n_top,
                            "rect_w": n_w,
                            "rect_h": n_h,
                            "rx": 5,
                            "text_x": text_x,
                            "text_y": text_y,
                            "text_anchor": text_anchor,
                        }
                    )
                return out_branches

            mid_branches: List[Dict] = []
            if active_mids:
                bend_dir = -1.0 if (next_has_perp and not prev_has_perp) else 1.0
                for mi, mj in enumerate(active_mids):
                    x_mid = round(x_start + (mi + 1) * (x_end - x_start) / (len(active_mids) + 1), 1)
                    current_nodes.append(
                        {
                            "x": x_mid,
                            "label": mj["place"],
                            "rect_x": round(x_mid - cap_w / 2.0, 1),
                            "rect_y": cap_top,
                            "rect_w": cap_w,
                            "rect_h": cap_h,
                            "rx": cap_rx,
                            "text_x": x_mid,
                            "text_y": round(cap_top - 8, 1),
                            "text_anchor": "middle",
                        }
                    )
                    x_node = round(x_mid + bend_dir * 56, 1)
                    for bi, grp in enumerate(mj["groups"]):
                        base_y = round(cap_top + cap_h + 44 + bi * 34, 1)
                        cols = (
                            list(grp["cross_colors"])
                            if grp["is_cross"]
                            else [lines[li]["color"] for li in grp["line_indices"]]
                        )
                        paths = []
                        node_ys = []
                        c_gap = 6.5
                        base_r = 16.0
                        for pos, col in enumerate(cols):
                            x_stem = round(x_mid + bend_dir * pos * c_gap, 1)
                            y_node = round(base_y - pos * c_gap, 1)
                            r_here = max(4.0, base_r - pos * c_gap)
                            node_ys.append(y_node)
                            d = _perp_bend_path(x_stem, mid_y, x_node, y_node, radius=r_here)
                            paths.append({"d": d, "color": col})
                        y_node_mid = round(sum(node_ys) / len(node_ys), 1)
                        hit_d = _perp_bend_path(x_mid, mid_y, x_node, y_node_mid)
                        n_top = round(min(node_ys) - 4.5, 1)
                        n_h = round((max(node_ys) - min(node_ys)) + 9.0, 1)
                        n_w = 10
                        height = max(height, round(n_top + n_h + 18, 1))
                        mid_branches.append(
                            {
                                "side": "mid",
                                "url": grp["url"],
                                "place": grp["place"],
                                "title": grp["title"],
                                "unpublished": grp["unpublished"],
                                "branch": grp["branch"],
                                "is_cross": grp["is_cross"],
                                "accent_color": grp["cross_colors"][0] if grp["is_cross"] else "",
                                "paths": paths,
                                "hit_d": hit_d,
                                "rect_x": round(x_node - n_w / 2.0, 1),
                                "rect_y": n_top,
                                "rect_w": n_w,
                                "rect_h": n_h,
                                "rx": 5,
                                "text_x": round(x_node + bend_dir * 10, 1),
                                "text_y": round(y_node_mid + 4, 1),
                                "text_anchor": "start" if bend_dir > 0 else "end",
                            }
                        )

            # Render automatic adjacent-running shared corridors as parallel rails above the main line
            corridor_edges: List[Dict] = []
            highest_corridor_y = cap_top
            for ci, cor in enumerate(post_corridors):
                y_adj = round(_rail_y(0) - 8.5 - ci * 7.5, 1)
                y_arm = round(y_adj - 24.0 - ci * 16.0, 1)
                highest_corridor_y = min(highest_corridor_y, y_arm)
                x_enter = x_start if cor["t0"] <= 0.06 else round(x_start + min(0.82, max(0.12, cor["t0"])) * (x_end - x_start), 1)
                x_exit = x_end if cor["t1"] >= 0.94 else round(x_start + max(0.18, min(0.88, cor["t1"])) * (x_end - x_start), 1)
                if x_exit - x_enter < 28.0:
                    xm = (x_enter + x_exit) / 2.0
                    x_enter = round(max(x_start, xm - 14.0), 1)
                    x_exit = round(min(x_end, xm + 14.0), 1)
                x_l = round(max(x_start - 34.0, x_enter - 38.0), 1)
                x_r = round(min(x_end + 34.0, x_exit + 38.0), 1)

                def _corridor_path(xl: float, xe: float, xx: float, xr: float, y_a: float, y_p: float) -> str:
                    dy = abs(y_p - y_a)
                    rl = max(4.0, min(14.0, dy * 0.45, max(8.0, xe - xl) * 0.4))
                    rr = max(4.0, min(14.0, dy * 0.45, max(8.0, xr - xx) * 0.4))
                    # Smooth S-bend down from (xl, y_a) to (xe, y_p), straight to (xx, y_p), S-bend up to (xr, y_a)
                    return (
                        f"M {xl} {y_a} "
                        f"L {round(xe - rl * 1.4, 1)} {y_a} "
                        f"C {round(xe - rl * 0.3, 1)} {y_a}, {round(xe - rl * 0.9, 1)} {y_p}, {xe} {y_p} "
                        f"L {xx} {y_p} "
                        f"C {round(xx + rr * 0.9, 1)} {y_p}, {round(xx + rr * 0.3, 1)} {y_a}, {round(xx + rr * 1.4, 1)} {y_a} "
                        f"L {xr} {y_a}"
                    )

                cols = cor["colors"]
                c_paths = []
                for pos, col in enumerate(cols):
                    off = pos * 5.0
                    c_paths.append(
                        {
                            "d": _corridor_path(x_l, x_enter, x_exit, x_r, round(y_arm - off, 1), round(y_adj - off, 1)),
                            "color": col,
                        }
                    )
                hit_d = _corridor_path(x_l, x_enter, x_exit, x_r, y_arm, y_adj)
                n_w = 10
                n_h = round(9.0 + (len(cols) - 1) * 5.0, 1)
                n_top = round(y_arm - (len(cols) - 1) * 5.0 - 4.5, 1)
                accent = cols[0]
                wnames = ", ".join((walks_data.get(ows) or {}).get("name") or ows for ows in cor["walk_slugs"])
                corridor_edges.append(
                    {
                        "url": cor["url"],
                        "title": f"{cor['title']} ({wnames})" if cor["title"] else wnames,
                        "unpublished": cor["unpublished"],
                        "paths": c_paths,
                        "hit_d": hit_d,
                        "nodes": [
                            {
                                "place": cor["entry_place"],
                                "rect_x": round(x_l - n_w / 2.0, 1),
                                "rect_y": n_top,
                                "rect_w": n_w,
                                "rect_h": n_h,
                                "rx": 5,
                                "text_x": round(x_l - 10, 1),
                                "text_y": round(y_arm + 4, 1),
                                "text_anchor": "end",
                                "accent_color": accent,
                            },
                            {
                                "place": cor["exit_place"],
                                "rect_x": round(x_r - n_w / 2.0, 1),
                                "rect_y": n_top,
                                "rect_w": n_w,
                                "rect_h": n_h,
                                "rx": 5,
                                "text_x": round(x_r + 10, 1),
                                "text_y": round(y_arm + 4, 1),
                                "text_anchor": "start",
                                "accent_color": accent,
                            },
                        ],
                    }
                )

            # Render automatic mid-stage point crossings (X-crossings) perpendicularly through the main line
            if post_crossings:
                y_dn_base = round(cap_top + cap_h + 44 + (len(active_mids) * 34 if active_mids else 0), 1)
                y_up_base = round(min(cap_top - 28.0, highest_corridor_y - 22.0), 1)
                for ci, cr in enumerate(post_crossings):
                    if len(post_crossings) == 1:
                        t_clamped = min(0.75, max(0.25, cr["t_mid"]))
                    else:
                        t_clamped = 0.25 + (ci / max(1, len(post_crossings) - 1)) * 0.50
                    x_cross = round(x_start + t_clamped * (x_end - x_start), 1)
                    cols = cr["colors"]
                    accent = cols[0]
                    wnames = ", ".join((walks_data.get(ows) or {}).get("name") or ows for ows in cr["walk_slugs"])
                    ctitle = f"{cr['title']} ({wnames})" if cr["title"] else wnames
                    for arm_idx, (arm_place, y_arm, bend_dir) in enumerate(
                        [
                            (cr["entry_place"], round(y_up_base - ci * 26.0, 1), -1.0),
                            (cr["exit_place"], round(y_dn_base + ci * 30.0, 1), 1.0),
                        ]
                    ):
                        x_node = round(x_cross + bend_dir * 44.0, 1)
                        sy = 1.0 if y_arm > mid_y else -1.0
                        paths = []
                        node_ys = []
                        c_gap = 6.5
                        base_r = 14.0
                        for pos, col in enumerate(cols):
                            x_stem = round(x_cross + bend_dir * pos * c_gap, 1)
                            y_node = round(y_arm - sy * pos * c_gap, 1)
                            r_here = max(4.0, base_r - pos * c_gap)
                            node_ys.append(y_node)
                            paths.append({"d": _perp_bend_path(x_stem, mid_y, x_node, y_node, radius=r_here), "color": col})
                        y_node_mid = round(sum(node_ys) / len(node_ys), 1)
                        n_top = round(min(node_ys) - 4.5, 1)
                        n_h = round((max(node_ys) - min(node_ys)) + 9.0, 1)
                        n_w = 10
                        height = max(height, round(n_top + n_h + 18, 1))
                        mid_branches.append(
                            {
                                "side": "mid",
                                "url": cr["url"],
                                "place": arm_place,
                                "title": ctitle,
                                "unpublished": cr["unpublished"],
                                "branch": "",
                                "is_cross": True,
                                "accent_color": accent,
                                "paths": paths,
                                "hit_d": _perp_bend_path(x_cross, mid_y, x_node, y_node_mid, radius=base_r),
                                "rect_x": round(x_node - n_w / 2.0, 1),
                                "rect_y": n_top,
                                "rect_w": n_w,
                                "rect_h": n_h,
                                "rx": 5,
                                "text_x": round(x_node + bend_dir * 10, 1),
                                "text_y": round(y_node_mid + 4, 1),
                                "text_anchor": "start" if bend_dir > 0 else "end",
                            }
                        )

            connecting_lines = [
                {
                    "walk_slug": cl["walk_slug"],
                    "walk_name": cl["walk_name"],
                    "color": cl["color"],
                    "at": " / ".join(cl["places"]),
                }
                for ws in connecting_line_order
                for cl in [connecting_lines_by_slug[ws]]
            ]

            out[post_url] = {
                "width": width,
                "height": height,
                "start_place": start_place,
                "end_place": end_place,
                "multi_line": n_lines > 1,
                "lines": lines,
                "connecting_lines": connecting_lines,
                "current_rails": current_rails,
                "current_nodes": current_nodes,
                "prev_branches": _layout_side_branches(prev_groups, "prev"),
                "next_branches": _layout_side_branches(next_groups, "next"),
                "mid_branches": mid_branches,
                "corridor_edges": corridor_edges,
            }
        return out

    post_walk_topo = _build_post_topo()
    write_output(
        gen_data / "walks.json",
        json.dumps(
            {
                "walks": walks_data,
                "post_nav": dict(post_walk_nav),
                "post_topo": post_walk_topo,
                "walk_links": walk_link_index,
            },
            indent=2,
            ensure_ascii=False,
        ),
    )
    write_output(gen_data / "routes.json", json.dumps(routes_index, indent=2, ensure_ascii=False))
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
    write_output(
        gen_data / "strip_location.json",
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
        write_output(
            all_photos_path,
            json.dumps(
                {"photos": all_photo_markers, "zones": all_photos_zones},
                separators=(",", ":"),
                ensure_ascii=False,
            ),
        )
    elif all_photos_path.exists():
        all_photos_path.unlink()
        vlog(f"  DELETE    {_rel(all_photos_path)} (staging=False)", level=2)
    write_output(gen_data / "stats.json", json.dumps(stats_out, indent=2, ensure_ascii=False))
    write_output(gen_data / "places.json", json.dumps({"places": places_index}, indent=2, ensure_ascii=False))

    # 3b. Nearby posts (data/generated/nearby.json)
    vlog("Building nearby posts index...")
    build_nearby_posts(
        posts=posts,
        dobih_hills=dobih_hills,
        places_index=places_index,
        gaz_places=gaz_places,
        canon_place=canon_place,
        gen_data=gen_data,
    )
    if (gen_data / "nearby.json").exists():
        vlog(f"  WRITE     {_rel(gen_data / 'nearby.json')} ({(gen_data / 'nearby.json').stat().st_size:,} B)", level=2)

    dobih_ver_file = root / "data" / "dobih" / "VERSION"
    dobih_version = dobih_ver_file.read_text(encoding="utf-8").strip() if dobih_ver_file.exists() else ""
    write_output(
        gen_data / "hills.json",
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
    )
    write_output(
        gen_static / "all_routes.geojson",
        json.dumps({"type": "FeatureCollection", "features": all_route_features}, separators=(",", ":")),
    )

    # 5b. Year, Month, and Day calendar archives (data/generated/archives.json)
    vlog("Building calendar archives...")
    build_archives(posts=posts, staging=args.staging, gen_data=gen_data)
    if (gen_data / "archives.json").exists():
        vlog(f"  WRITE     {_rel(gen_data / 'archives.json')} ({(gen_data / 'archives.json').stat().st_size:,} B)", level=2)

    # 6. Staging maintenance audit & Site Lint
    if args.staging:
        vlog("Running staging maintenance audit & Site Lint...")
    lint_summary = run_staging_maintenance(
        args=args,
        root=root,
        theme_root=theme_root,
        gen_data=gen_data,
        hugo_cfg=hugo_cfg,
        posts=posts,
        walks_data=walks_data,
        places_index=places_index,
        all_route_features=all_route_features,
        routes_cached=routes_cached,
        routes_rebuilt=routes_rebuilt,
        dobih_hills=dobih_hills,
        dobih_version=dobih_version,
        lists_out=lists_out,
        extra_ascents_cfg=extra_ascents_cfg,
        known_category_slugs=known_category_slugs,
        distance_discrepancies=distance_discrepancies,
        near_miss_report=near_miss_report,
        location_warnings=location_warnings,
        track_privacy_events=track_privacy_events,
        missing_subtitle_posts=missing_subtitle_posts,
        missing_track_posts=missing_track_posts,
        missing_walk_data_posts=missing_walk_data_posts,
        unknown_category_posts=unknown_category_posts,
    )

    print("Prebuild complete:")
    print(f"  {len(posts)} posts")
    print(f"  {len(walks_data)} walks")
    print(f"  {len(places_index)} places")
    print(f"  {len(all_route_features)} GPX routes ({routes_cached} cached, {routes_rebuilt} rebuilt)")
    print(f"  {len(ascents_by_hill)} bagged hills")
    print_lint_summary(lint_summary)


if __name__ == "__main__":
    main()
