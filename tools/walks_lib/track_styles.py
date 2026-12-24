"""Configurable GPX/FIT track display styles (data/track_styles.yaml, filename token scanning, aliases, and composable merging)."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import yaml

from .constants import DEFAULT_TRACK_STYLES, SIMPLIFY_DP_EPS_DEG
from .tracks import haversine_m, process_track_exclusions, simplify_dp

_PATTERN_PRIORITY = {
    "chevrons": 1,
    "solid": 2,
    "dashed": 2,
    "cycle": 3,
    "ferry": 3,
}

_TOKEN_SPLIT_RE = re.compile(r"[-_\s.+]+")


def load_track_styles_config(root: Path, theme_root: Path) -> Tuple[Dict[str, Dict], str]:
    """Load track styles and default style key by merging built-in defaults, theme, and site data/track_styles.yaml."""
    styles: Dict[str, Dict] = copy.deepcopy(DEFAULT_TRACK_STYLES)
    configured_default: Optional[str] = None
    for cfg_path in (theme_root / "data" / "track_styles.yaml", root / "data" / "track_styles.yaml"):
        if not cfg_path.is_file():
            continue
        try:
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        if isinstance(raw, dict) and raw.get("default") is not None and str(raw["default"]).strip():
            configured_default = str(raw["default"]).strip().lower()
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
            for field in ("label", "pattern", "dash_array"):
                if field in spec and spec[field] is not None:
                    base[field] = str(spec[field]).strip()
            raw_col = spec.get("colour") if spec.get("colour") is not None else spec.get("color")
            if raw_col is not None:
                base["colour"] = str(raw_col).strip()
            if "aliases" in spec and spec["aliases"] is not None:
                raw_al = spec["aliases"]
                if isinstance(raw_al, str):
                    al_list = [a.strip().lower() for a in _TOKEN_SPLIT_RE.split(raw_al) if a.strip()]
                elif isinstance(raw_al, list):
                    al_list = [str(a).strip().lower() for a in raw_al if str(a).strip()]
                else:
                    al_list = []
                base["aliases"] = al_list
            else:
                base.setdefault("aliases", [])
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

    alias_map = build_alias_map(styles)
    if configured_default and configured_default in alias_map:
        default_key = alias_map[configured_default]
    elif "walk" in styles:
        default_key = "walk"
    else:
        default_key = next(iter(styles.keys()))
    return styles, default_key


def load_track_styles(root: Path, theme_root: Path) -> Dict[str, Dict]:
    """Load merged track styles dict (convenience wrapper around load_track_styles_config)."""
    styles, _ = load_track_styles_config(root, theme_root)
    return styles


def build_alias_map(track_styles: Dict[str, Dict]) -> Dict[str, str]:
    """Map every canonical style name and configured alias (lowercase) -> canonical style key."""
    alias_map: Dict[str, str] = {}
    for key, spec in track_styles.items():
        k = str(key).strip().lower()
        alias_map[k] = k
        for al in (spec.get("aliases") or []):
            a = str(al).strip().lower()
            if a and a not in alias_map:
                alias_map[a] = k
    return alias_map


def _mute_hex_colour(hex_colour: str) -> str:
    """Desaturate a hex colour towards warm slate grey for `colour: muted`."""
    s = str(hex_colour or "").strip().lstrip("#")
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
    mr = int(round(r * 0.4 + 138 * 0.6))
    mg = int(round(g * 0.4 + 134 * 0.6))
    mb = int(round(b * 0.4 + 128 * 0.6))
    return f"#{mr:02x}{mg:02x}{mb:02x}"


def _resolve_colour_value(raw_col: str, category_colour: str) -> str:
    s = str(raw_col or "category").strip()
    if s.lower() == "category":
        return category_colour
    if s.lower() == "muted":
        return _mute_hex_colour(category_colour)
    return s


def parse_style_list(raw_style: Union[str, List, None], track_styles: Dict[str, Dict]) -> List[str]:
    """Parse a style name, alias, space/+-separated string, or list of styles into canonical keys."""
    if not raw_style:
        return []
    alias_map = build_alias_map(track_styles)
    raw_tokens: List[str] = []
    if isinstance(raw_style, list):
        for item in raw_style:
            if item is not None:
                raw_tokens.extend(t for t in _TOKEN_SPLIT_RE.split(str(item).strip().lower()) if t)
    else:
        raw_tokens.extend(t for t in _TOKEN_SPLIT_RE.split(str(raw_style).strip().lower()) if t)

    out: List[str] = []
    for tok in raw_tokens:
        canon = alias_map.get(tok, tok)
        if canon not in out:
            out.append(canon)
    return out


def detect_styles_from_filename(
    filename: str,
    track_styles: Dict[str, Dict],
    default_style: str = "walk",
) -> List[str]:
    """Scan all tokens in a filename stem for style names or aliases (e.g. `my-file-approach-bike.gpx`)."""
    stem = Path(filename).stem.lower()
    alias_map = build_alias_map(track_styles)
    def_key = alias_map.get(str(default_style or "walk").strip().lower(), "walk")
    tokens = [t for t in _TOKEN_SPLIT_RE.split(stem) if t]
    matched: List[str] = []
    for tok in tokens:
        canon = alias_map.get(tok)
        if canon and canon != def_key and canon not in matched:
            matched.append(canon)
    return matched


def resolve_style_spec(
    style_keys: Union[str, List[str], None],
    track_styles: Dict[str, Dict],
    category_colour: str,
    overrides: Optional[Dict] = None,
    default_style: str = "walk",
) -> Dict:
    """Compose one or more style keys (sum of styles) with optional per-track overrides."""
    def_key = str(default_style or "walk").strip().lower()
    keys = parse_style_list(style_keys, track_styles) if style_keys else [def_key]
    if not keys:
        keys = [def_key]

    base_default = track_styles.get(def_key) or track_styles.get("walk") or DEFAULT_TRACK_STYLES["walk"]
    specs = [copy.deepcopy(track_styles.get(k) or base_default) for k in keys]

    # Compose pattern: highest-specificity pattern wins (cycle/ferry > dashed/solid > chevrons), later breaks ties
    chosen_pattern = str(base_default.get("pattern") or "chevrons").lower()
    chosen_pat_rank = _PATTERN_PRIORITY.get(chosen_pattern, 1)
    chosen_pat_spec = base_default
    for sp in specs:
        pat = str(sp.get("pattern") or "chevrons").lower()
        rank = _PATTERN_PRIORITY.get(pat, 1)
        if rank >= chosen_pat_rank:
            chosen_pattern = pat
            chosen_pat_rank = rank
            chosen_pat_spec = sp

    # Compose colour: explicit (non-category) colour overrides category default
    raw_colour = "category"
    for sp in specs:
        col = str(sp.get("colour") or sp.get("color") or "category").strip()
        if col.lower() != "category":
            raw_colour = col

    # Compose opacity: most muted (lowest) opacity wins when combining styles (e.g. approach + cycle -> 0.65)
    opacities = [float(sp["opacity"]) for sp in specs if sp.get("opacity") is not None]
    opacity = min(opacities) if opacities else float(base_default.get("opacity", 0.92))

    # Compose weight: prefer weight of the winning pattern style
    weight = float(chosen_pat_spec.get("weight") if chosen_pat_spec.get("weight") is not None else 3.5)

    # Compose dash_array: from any dashed style if winning pattern is dashed
    dash_array = ""
    if chosen_pattern == "dashed":
        for sp in specs:
            if sp.get("dash_array"):
                dash_array = str(sp["dash_array"]).strip()

    # Compose overview: excluded if ANY component style has overview: false
    overview = all(bool(sp.get("overview", True)) for sp in specs)

    # Compose label: join unique labels
    label_parts: List[str] = []
    for k, sp in zip(keys, specs):
        lbl = str(sp.get("label") or k.title()).strip()
        if lbl and lbl not in label_parts:
            label_parts.append(lbl)
    label = " · ".join(label_parts) if label_parts else "Walk"

    # Canonical combined key (sorted when composed so `approach+cycle` == `cycle+approach`)
    canonical_key = keys[0] if len(keys) == 1 else "+".join(sorted(keys))

    # Apply explicit per-track front-matter overrides on top
    if overrides:
        if overrides.get("label") is not None and str(overrides["label"]).strip():
            label = str(overrides["label"]).strip()
        if overrides.get("pattern") is not None and str(overrides["pattern"]).strip():
            chosen_pattern = str(overrides["pattern"]).strip().lower()
        ov_col = overrides.get("colour") if overrides.get("colour") is not None else overrides.get("color")
        if ov_col is not None and str(ov_col).strip():
            raw_colour = str(ov_col).strip()
        if overrides.get("dash_array") is not None and str(overrides["dash_array"]).strip():
            dash_array = str(overrides["dash_array"]).strip()
        if overrides.get("opacity") is not None:
            try:
                opacity = max(0.0, min(1.0, float(overrides["opacity"])))
            except (TypeError, ValueError):
                pass
        if overrides.get("weight") is not None:
            try:
                weight = max(0.5, float(overrides["weight"]))
            except (TypeError, ValueError):
                pass
        if overrides.get("overview") is not None:
            overview = bool(overrides["overview"])

    return {
        "style": canonical_key,
        "label": label,
        "pattern": chosen_pattern,
        "colour": _resolve_colour_value(raw_colour, category_colour),
        "opacity": opacity,
        "weight": weight,
        "dash_array": dash_array,
        "overview": overview,
    }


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
        if sp["style"] == cur_spec["style"] and sp["colour"] == cur_spec["colour"] and sp["pattern"] == cur_spec["pattern"]:
            cur_pts.append(seg_pts[i])
        else:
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


def _first_pt_time(pts: List[Tuple]) -> str:
    for pt in pts:
        if len(pt) > 3 and pt[3]:
            return str(pt[3])
    return ""


def build_styled_tracks(
    parsed_files: List[Tuple[str, List[List[Tuple]]]],
    fm_tracks: List[Dict],
    track_styles: Dict[str, Dict],
    category_colour: str,
    exclusion_zones: List[Dict],
    default_track_policy: str,
    default_style: str = "walk",
) -> Tuple[List[List[List[float]]], List[Dict], List[Dict], List[Tuple[Dict, List[Tuple]]]]:
    """Classify per-file/per-range track segments by style (combining multiple matched styles).

    Returns (walk_coord_segments, styled_tracks, track_legend, elev_legs), where elev_legs is a
    chronologically ordered list of (style_meta, raw_pts) pairs for styled elevation plotting
    (empty when the post has no non-default styled tracks).
    """
    if not parsed_files:
        return [], [], [], []

    clean_fm = [t for t in (fm_tracks or []) if isinstance(t, dict)]
    def_spec = resolve_style_spec(default_style, track_styles, category_colour, default_style=default_style)
    default_is_standard_chevrons = (
        def_spec["pattern"] == "chevrons"
        and def_spec["colour"] == category_colour
        and def_spec["overview"] is True
    )

    any_non_default = (not default_is_standard_chevrons) or bool(clean_fm) or any(
        bool(detect_styles_from_filename(fname, track_styles, default_style=default_style)) for fname, _ in parsed_files
    )
    if not any_non_default:
        return [], [], [], []

    walk_segs: List[List[List[float]]] = []
    grouped: Dict[Tuple, Dict] = {}
    legend_order: List[Dict] = []
    seen_legend = set()
    raw_elev_pieces: List[Tuple[Tuple, Dict, List[Tuple]]] = []

    def register_legend(spec: Dict) -> None:
        lkey = (spec["style"], spec["colour"], spec["pattern"])
        if lkey not in seen_legend:
            seen_legend.add(lkey)
            legend_order.append(
                {
                    "style": spec["style"],
                    "label": spec["label"],
                    "pattern": spec["pattern"],
                    "colour": spec["colour"],
                }
            )

    for fi, (fname, raw_segs) in enumerate(parsed_files):
        if not raw_segs:
            continue
        file_override = None
        range_specs: List[Tuple[float, float, Dict]] = []
        for entry in clean_fm:
            if not _matches_file(entry.get("file"), fname):
                continue
            has_range = entry.get("start_km") is not None or entry.get("end_km") is not None
            raw_st = entry.get("styles") if entry.get("styles") is not None else entry.get("style")
            if has_range:
                try:
                    sk = float(entry.get("start_km") if entry.get("start_km") is not None else 0.0)
                    ek = float(entry.get("end_km") if entry.get("end_km") is not None else 1e9)
                except (TypeError, ValueError):
                    continue
                sp = resolve_style_spec(
                    raw_st or default_style,
                    track_styles,
                    category_colour,
                    overrides=entry,
                    default_style=default_style,
                )
                range_specs.append((sk, ek, sp))
            else:
                file_override = entry

        if file_override is not None:
            raw_st = file_override.get("styles") if file_override.get("styles") is not None else file_override.get("style")
            base_spec = resolve_style_spec(
                raw_st or default_style,
                track_styles,
                category_colour,
                overrides=file_override,
                default_style=default_style,
            )
            base_is_custom = (
                base_spec["style"] != default_style
                or file_override.get("colour") is not None
                or file_override.get("color") is not None
                or file_override.get("pattern") is not None
                or file_override.get("overview") is not None
            )
        else:
            fn_styles = detect_styles_from_filename(fname, track_styles, default_style=default_style)
            base_spec = resolve_style_spec(
                fn_styles or default_style,
                track_styles,
                category_colour,
                default_style=default_style,
            )
            base_is_custom = bool(fn_styles)

        for si, seg_pts in enumerate(raw_segs):
            if len(seg_pts) < 2:
                continue
            if exclusion_zones:
                pub_pts, _ = process_track_exclusions(seg_pts, exclusion_zones, default_track_policy)
            else:
                pub_pts = seg_pts
            if len(pub_pts) < 2:
                continue

            pieces = _slice_segment_by_km_ranges(pub_pts, base_spec, range_specs) if range_specs else [(base_spec, pub_pts)]
            for pi, (sp, piece_pts) in enumerate(pieces):
                coords = _simplify_seg_coords(piece_pts)
                if len(coords) < 2:
                    continue
                is_plain_default = (
                    sp["style"] == default_style
                    and sp["pattern"] == "chevrons"
                    and sp["colour"] == category_colour
                    and sp["overview"] is True
                    and not base_is_custom
                )
                register_legend(sp)
                elev_meta = {
                    "style": sp["style"],
                    "label": sp["label"],
                    "pattern": sp["pattern"],
                    "colour": sp["colour"],
                    "opacity": sp["opacity"],
                    "dash_array": sp["dash_array"],
                    "is_default": sp["style"] == default_style,
                }
                ft = _first_pt_time(piece_pts)
                raw_elev_pieces.append(((ft == "", ft, fi, si, pi), elev_meta, list(piece_pts)))
                if is_plain_default:
                    walk_segs.append(coords)
                else:
                    gkey = (
                        sp["style"],
                        sp["label"],
                        sp["pattern"],
                        sp["colour"],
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
        return [], [], [], []

    # Sort elevation pieces chronologically and merge adjacent pieces only when they share the
    # same style and are within TRACK_JOIN_THRESHOLD_M (preserving leg boundaries).
    from .constants import TRACK_JOIN_THRESHOLD_M

    raw_elev_pieces.sort(key=lambda item: item[0])
    merged_elev_legs: List[Tuple[Dict, List[Tuple]]] = []
    for _skey, meta, pts in raw_elev_pieces:
        if merged_elev_legs:
            prev_meta, prev_pts = merged_elev_legs[-1]
            same_style = (
                prev_meta["style"] == meta["style"]
                and prev_meta["colour"] == meta["colour"]
                and prev_meta["pattern"] == meta["pattern"]
            )
            if same_style:
                gap_m = haversine_m(prev_pts[-1][0], prev_pts[-1][1], pts[0][0], pts[0][1])
                if gap_m <= TRACK_JOIN_THRESHOLD_M:
                    prev_pts.extend(pts)
                    continue
        merged_elev_legs.append((meta, list(pts)))

    # Only show legend when there are 2+ styles or a non-default style is present
    show_legend = len(legend_order) > 1 or any(item["style"] != default_style for item in legend_order)
    return walk_segs, styled_tracks, (legend_order if show_legend else []), merged_elev_legs
