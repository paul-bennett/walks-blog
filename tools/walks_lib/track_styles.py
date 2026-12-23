"""Configurable GPX/FIT track display styles (data/track_styles.yaml, filename conventions, front-matter overrides)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from .constants import DEFAULT_TRACK_STYLES, SIMPLIFY_DP_EPS_DEG
from .tracks import haversine_m, process_track_exclusions, simplify_dp


def load_track_styles(root: Path, theme_root: Path) -> Dict[str, Dict]:
    """Load track styles by merging built-in defaults, theme data/track_styles.yaml, and site data/track_styles.yaml."""
    styles: Dict[str, Dict] = copy.deepcopy(DEFAULT_TRACK_STYLES)
    for cfg_path in (theme_root / "data" / "track_styles.yaml", root / "data" / "track_styles.yaml"):
        if not cfg_path.is_file():
            continue
        try:
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        raw_styles = raw.get("styles") if isinstance(raw, dict) else None
        if not isinstance(raw_styles, dict):
            continue
        for key, spec in raw_styles.items():
            if not isinstance(spec, dict):
                continue
            k = str(key).strip().lower()
            if not k:
                continue
            base = copy.deepcopy(styles.get(k) or DEFAULT_TRACK_STYLES["walk"])
            for field in ("label", "pattern", "color", "dash_array"):
                if field in spec and spec[field] is not None:
                    base[field] = str(spec[field]).strip()
            if "opacity" in spec and spec["opacity"] is not None:
                try:
                    base["opacity"] = max(0.0, min(1.0, float(spec["opacity"])))
                except (TypeError, ValueError):
                    pass
            if "weight" in spec and spec["weight"] is not None:
                try:
                    base["weight"] = max(0.5, float(spec["weight"]))
                except (TypeError, ValueError):
                    pass
            if "overview" in spec and spec["overview"] is not None:
                base["overview"] = bool(spec["overview"])
            if not base.get("label"):
                base["label"] = k.replace("-", " ").replace("_", " ").title()
            styles[k] = base
    return styles


def _mute_hex_color(hex_color: str) -> str:
    """Desaturate a hex colour towards warm slate grey for `color: muted`."""
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return "#8a8680"
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
    except ValueError:
        return "#8a8680"
    # Blend 60% towards neutral mid-grey (#8a8680 = 138, 134, 128)
    mr = int(round(r * 0.4 + 138 * 0.6))
    mg = int(round(g * 0.4 + 134 * 0.6))
    mb = int(round(b * 0.4 + 128 * 0.6))
    return f"#{mr:02x}{mg:02x}{mb:02x}"


def resolve_style_spec(
    style_key: str,
    track_styles: Dict[str, Dict],
    category_color: str,
    overrides: Optional[Dict] = None,
) -> Dict:
    """Return a fully resolved concrete style dict (with hex colour, pattern, opacity, weight, overview)."""
    k = str(style_key or "walk").strip().lower()
    base = copy.deepcopy(track_styles.get(k) or track_styles.get("walk") or DEFAULT_TRACK_STYLES["walk"])
    if overrides:
        for field in ("label", "pattern", "color", "dash_array"):
            if overrides.get(field) is not None and str(overrides[field]).strip():
                base[field] = str(overrides[field]).strip()
        if overrides.get("opacity") is not None:
            try:
                base["opacity"] = max(0.0, min(1.0, float(overrides["opacity"])))
            except (TypeError, ValueError):
                pass
        if overrides.get("weight") is not None:
            try:
                base["weight"] = max(0.5, float(overrides["weight"]))
            except (TypeError, ValueError):
                pass
        if overrides.get("overview") is not None:
            base["overview"] = bool(overrides["overview"])

    raw_col = str(base.get("color") or "category").strip()
    if raw_col.lower() == "category":
        resolved_col = category_color
    elif raw_col.lower() == "muted":
        resolved_col = _mute_hex_color(category_color)
    else:
        resolved_col = raw_col

    return {
        "style": k,
        "label": str(base.get("label") or k.title()),
        "pattern": str(base.get("pattern") or "chevrons").lower(),
        "color": resolved_col,
        "opacity": float(base.get("opacity") if base.get("opacity") is not None else 0.92),
        "weight": float(base.get("weight") if base.get("weight") is not None else 3.5),
        "dash_array": str(base.get("dash_array") or ""),
        "overview": bool(base.get("overview", True)),
    }


def detect_style_from_filename(filename: str, track_styles: Dict[str, Dict]) -> Optional[str]:
    """Detect a track style from filename suffix (e.g. `foo-cycle.gpx`, `foo_approach.gpx`)."""
    stem = Path(filename).stem.lower()
    # Match longest style keys first to avoid prefix ambiguity
    for key in sorted(track_styles.keys(), key=len, reverse=True):
        if key == "walk":
            continue
        if stem == key or stem.endswith(f"-{key}") or stem.endswith(f"_{key}"):
            return key
    return None


def _matches_file(spec_file: Optional[str], filename: str) -> bool:
    if not spec_file:
        return True
    sf = str(spec_file).strip().lower()
    fn = filename.strip().lower()
    return sf == fn or Path(sf).name == Path(fn).name


def _slice_segment_by_km_ranges(
    seg_pts: List[Tuple],
    base_spec: Dict,
    range_specs: List[Tuple[float, float, Dict]],
) -> List[Tuple[Dict, List[Tuple]]]:
    """Split a track segment into contiguous sub-segments according to (start_km, end_km, spec) overrides."""
    if not seg_pts or not range_specs:
        return [(base_spec, seg_pts)]
    # Compute cumulative km at each point
    cum_km = [0.0]
    for i in range(1, len(seg_pts)):
        cum_km.append(cum_km[-1] + haversine_m(seg_pts[i - 1][0], seg_pts[i - 1][1], seg_pts[i][0], seg_pts[i][1]) / 1000.0)

    def spec_at(km: float) -> Dict:
        chosen = base_spec
        for sk, ek, sp in range_specs:
            if sk <= km <= ek:
                chosen = sp
        return chosen

    out: List[Tuple[Dict, List[Tuple]]] = []
    cur_spec = spec_at(cum_km[0])
    cur_pts = [seg_pts[0]]
    for i in range(1, len(seg_pts)):
        sp = spec_at(cum_km[i])
        if sp["style"] == cur_spec["style"] and sp["color"] == cur_spec["color"] and sp["pattern"] == cur_spec["pattern"]:
            cur_pts.append(seg_pts[i])
        else:
            # Share the boundary point so adjacent styled segments connect seamlessly
            cur_pts.append(seg_pts[i])
            if len(cur_pts) >= 2:
                out.append((cur_spec, cur_pts))
            cur_spec = sp
            cur_pts = [seg_pts[i]]
    if len(cur_pts) >= 2:
        out.append((cur_spec, cur_pts))
    return out


def _simplify_seg_coords(pts: List[Tuple]) -> List[List[float]]:
    if len(pts) < 2:
        return []
    raw_ll = [(p[0], p[1]) for p in pts]
    simp = simplify_dp(raw_ll, SIMPLIFY_DP_EPS_DEG) if len(raw_ll) > 2 else raw_ll
    return [[round(lon, 5), round(lat, 5)] for lat, lon in simp]


def build_styled_tracks(
    parsed_files: List[Tuple[str, List[List[Tuple]]]],
    fm_tracks: List[Dict],
    track_styles: Dict[str, Dict],
    category_color: str,
    exclusion_zones: List[Dict],
    default_track_policy: str,
) -> Tuple[List[List[List[float]]], List[Dict], List[Dict]]:
    """Classify per-file/per-range track segments by style.

    Returns (walk_coord_segments, styled_tracks, legend):
      - If all segments are default `walk` with no custom overrides, returns ([], [], [])
        so callers know to use the existing default single-style path unchanged.
      - Otherwise returns:
          * walk_coord_segments: simplified [[lon, lat], ...] segments for plain default `walk`
          * styled_tracks: list of non-default styled track dicts with `coords`
          * legend: deduplicated list of {style, label, pattern, color} entries for the map legend
    """
    if not parsed_files:
        return [], [], []

    clean_fm = [t for t in (fm_tracks or []) if isinstance(t, dict)]

    # Quick check: does any file have a filename suffix or front-matter tracks entry?
    any_non_default = bool(clean_fm) or any(
        detect_style_from_filename(fname, track_styles) is not None for fname, _ in parsed_files
    )
    if not any_non_default:
        return [], [], []

    walk_segs: List[List[List[float]]] = []
    grouped: Dict[Tuple, Dict] = {}
    legend_order: List[Dict] = []
    seen_legend = set()

    def register_legend(spec: Dict) -> None:
        lkey = (spec["style"], spec["color"], spec["pattern"])
        if lkey not in seen_legend:
            seen_legend.add(lkey)
            legend_order.append(
                {
                    "style": spec["style"],
                    "label": spec["label"],
                    "pattern": spec["pattern"],
                    "color": spec["color"],
                }
            )

    for fname, raw_segs in parsed_files:
        if not raw_segs:
            continue
        # Whole-file front-matter override (no start_km / end_km)
        file_override = None
        range_specs: List[Tuple[float, float, Dict]] = []
        for entry in clean_fm:
            if not _matches_file(entry.get("file"), fname):
                continue
            has_range = entry.get("start_km") is not None or entry.get("end_km") is not None
            if has_range:
                try:
                    sk = float(entry.get("start_km") if entry.get("start_km") is not None else 0.0)
                    ek = float(entry.get("end_km") if entry.get("end_km") is not None else 1e9)
                except (TypeError, ValueError):
                    continue
                sp = resolve_style_spec(entry.get("style") or "walk", track_styles, category_color, overrides=entry)
                range_specs.append((sk, ek, sp))
            else:
                file_override = entry

        if file_override is not None:
            base_spec = resolve_style_spec(
                file_override.get("style") or "walk", track_styles, category_color, overrides=file_override
            )
            base_is_custom = (
                base_spec["style"] != "walk"
                or file_override.get("color") is not None
                or file_override.get("pattern") is not None
                or file_override.get("overview") is not None
            )
        else:
            fn_style = detect_style_from_filename(fname, track_styles)
            base_spec = resolve_style_spec(fn_style or "walk", track_styles, category_color)
            base_is_custom = fn_style is not None

        for seg_pts in raw_segs:
            if len(seg_pts) < 2:
                continue
            # Apply privacy exclusions before styling/simplification
            if exclusion_zones:
                pub_pts, _ = process_track_exclusions(seg_pts, exclusion_zones, default_track_policy)
            else:
                pub_pts = seg_pts
            if len(pub_pts) < 2:
                continue

            pieces = _slice_segment_by_km_ranges(pub_pts, base_spec, range_specs) if range_specs else [(base_spec, pub_pts)]
            for sp, piece_pts in pieces:
                coords = _simplify_seg_coords(piece_pts)
                if len(coords) < 2:
                    continue
                is_plain_walk = (
                    sp["style"] == "walk"
                    and sp["pattern"] == "chevrons"
                    and sp["color"] == category_color
                    and sp["overview"] is True
                    and not base_is_custom
                )
                register_legend(sp)
                if is_plain_walk:
                    walk_segs.append(coords)
                else:
                    gkey = (
                        sp["style"],
                        sp["label"],
                        sp["pattern"],
                        sp["color"],
                        sp["opacity"],
                        sp["weight"],
                        sp["dash_array"],
                        sp["overview"],
                    )
                    if gkey not in grouped:
                        grouped[gkey] = {**sp, "coords": []}
                    grouped[gkey]["coords"].append(coords)

    styled_tracks = list(grouped.values())
    if not styled_tracks:
        return [], [], []
    return walk_segs, styled_tracks, legend_order
