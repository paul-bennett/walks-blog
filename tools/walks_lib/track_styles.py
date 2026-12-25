"""Configurable GPX/FIT track display styles (data/track_styles.yaml, filename token scanning, aliases, and composable merging)."""

from __future__ import annotations

import copy
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import yaml

from .constants import DEFAULT_DAY_COLOURS, DEFAULT_TRACK_STYLES, SIMPLIFY_DP_EPS_DEG
from .hills import iso_to_uk_date
from .tracks import haversine_m, process_track_exclusions, simplify_dp

_PATTERN_PRIORITY = {
    "chevrons": 1,
    "solid": 2,
    "dashed": 2,
    "cycle": 3,
    "ferry": 3,
}

_TOKEN_SPLIT_RE = re.compile(r"[-_\s.+]+")


def load_day_colours(root: Path, theme_root: Path) -> List[str]:
    """Load per-day colour palette for multi-day write-ups from data/track_styles.yaml."""
    palette: List[str] = list(DEFAULT_DAY_COLOURS)
    for cfg_path in (theme_root / "data" / "track_styles.yaml", root / "data" / "track_styles.yaml"):
        if not cfg_path.is_file():
            continue
        try:
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        raw_cols = raw.get("day_colours") if raw.get("day_colours") is not None else raw.get("day_colors")
        if isinstance(raw_cols, list):
            cleaned = [str(c).strip() for c in raw_cols if str(c).strip()]
            if cleaned:
                palette = cleaned
    return palette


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
            if "ghost" in spec and spec["ghost"] is not None:
                base["ghost"] = bool(spec["ghost"])
            else:
                base.setdefault("ghost", False)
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

    # Compose ghost: enabled if ANY component style has ghost: true (e.g. reconstructed + bike)
    ghost = any(bool(sp.get("ghost", False)) for sp in specs)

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
        if overrides.get("ghost") is not None:
            ghost = bool(overrides["ghost"])

    return {
        "style": canonical_key,
        "label": label,
        "pattern": chosen_pattern,
        "colour": _resolve_colour_value(raw_colour, category_colour),
        "opacity": opacity,
        "weight": weight,
        "dash_array": dash_array,
        "overview": overview,
        "ghost": ghost,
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


def _format_short_day(ymd: str) -> str:
    """Format 'YYYY-MM-DD' as compact UK date like '2 Jun'."""
    try:
        dt = datetime.strptime(ymd, "%Y-%m-%d")
        return f"{dt.day} {dt.strftime('%b')}"
    except ValueError:
        return ymd


def _split_pts_by_day(pts: List[Tuple]) -> List[Tuple[Optional[str], List[Tuple]]]:
    """Split a trackpoint sequence into contiguous runs sharing the same UK local calendar date."""
    if not pts:
        return []
    runs: List[Tuple[Optional[str], List[Tuple]]] = []
    cur_day: Optional[str] = None
    cur_pts: List[Tuple] = []
    for pt in pts:
        d = iso_to_uk_date(pt[3]) if len(pt) > 3 and pt[3] else None
        if d is None:
            d = cur_day
        if cur_pts and d is not None and cur_day is not None and d != cur_day:
            runs.append((cur_day, cur_pts))
            cur_pts = [pt]
            cur_day = d
        else:
            if cur_day is None and d is not None:
                cur_day = d
            cur_pts.append(pt)
    if cur_pts:
        runs.append((cur_day, cur_pts))
    return runs


def _resolve_day_palette(
    distinct_days: List[str],
    category_colour: str,
    day_colours: Optional[List[str]] = None,
) -> Dict[str, Dict]:
    """Assign each chronological day a style key, label, and distinct colour."""
    palette = list(day_colours) if day_colours else list(DEFAULT_DAY_COLOURS)
    if not palette:
        palette = list(DEFAULT_DAY_COLOURS)
    cat_norm = str(category_colour or "").strip().lower()
    # Build candidate colours for Day 2+ excluding colours that match the post's category colour
    alt_pool: List[str] = []
    for raw_c in palette:
        rc = _resolve_colour_value(raw_c, category_colour)
        if rc.lower() != cat_norm and rc.lower() not in [c.lower() for c in alt_pool]:
            alt_pool.append(rc)
    if not alt_pool:
        alt_pool = [c for c in DEFAULT_DAY_COLOURS[1:] if c.lower() != cat_norm] or ["#0891b2", "#16a34a"]

    out: Dict[str, Dict] = {}
    for idx, ymd in enumerate(distinct_days):
        day_num = idx + 1
        if idx == 0:
            col = _resolve_colour_value(palette[0], category_colour)
        else:
            col = alt_pool[(idx - 1) % len(alt_pool)]
        out[ymd] = {
            "day_num": day_num,
            "style": f"day-{day_num}",
            "label": f"Day {day_num} ({_format_short_day(ymd)})",
            "colour": col,
        }
    return out


def build_styled_tracks(
    parsed_files: List[Tuple[str, List[List[Tuple]]]],
    fm_tracks: List[Dict],
    track_styles: Dict[str, Dict],
    category_colour: str,
    exclusion_zones: List[Dict],
    default_track_policy: str,
    default_style: str = "walk",
    day_colours: Optional[List[str]] = None,
) -> Tuple[List[List[List[float]]], List[Dict], List[Dict], List[Tuple[Dict, List[Tuple]]]]:
    """Classify per-file/per-range track segments by style (combining multiple matched styles)
    and automatically distinguish days when a post's tracks span 2+ UK calendar days.

    Returns (walk_coord_segments, styled_tracks, track_legend, elev_legs), where elev_legs is a
    chronologically ordered list of (style_meta, raw_pts) pairs for styled elevation plotting
    (empty when the post has no non-default styled tracks and spans at most one day).
    """
    if not parsed_files:
        return [], [], [], []

    # Pre-scan published points to detect multi-day posts (2+ distinct UK calendar dates)
    distinct_day_set = set()
    for _fname, raw_segs in parsed_files:
        for seg_pts in raw_segs or []:
            if len(seg_pts) < 2:
                continue
            pub_pts = (
                process_track_exclusions(seg_pts, exclusion_zones, default_track_policy)[0]
                if exclusion_zones
                else seg_pts
            )
            for pt in pub_pts:
                if len(pt) > 3 and pt[3]:
                    d = iso_to_uk_date(pt[3])
                    if d:
                        distinct_day_set.add(d)
    distinct_days = sorted(distinct_day_set)
    is_multi_day = len(distinct_days) >= 2
    day_info = _resolve_day_palette(distinct_days, category_colour, day_colours) if is_multi_day else {}

    clean_fm = [t for t in (fm_tracks or []) if isinstance(t, dict)]
    def_spec = resolve_style_spec(default_style, track_styles, category_colour, default_style=default_style)
    default_is_standard_chevrons = (
        def_spec["pattern"] == "chevrons"
        and def_spec["colour"] == category_colour
        and def_spec["overview"] is True
    )

    any_non_default = is_multi_day or (not default_is_standard_chevrons) or bool(clean_fm) or any(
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
        lkey = (spec["style"], spec["colour"], spec["pattern"], bool(spec.get("ghost", False)))
        if lkey not in seen_legend:
            seen_legend.add(lkey)
            item = {
                "style": spec["style"],
                "label": spec["label"],
                "pattern": spec["pattern"],
                "colour": spec["colour"],
            }
            if spec.get("ghost"):
                item["ghost"] = True
            legend_order.append(item)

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
                or file_override.get("ghost") is not None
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
                sub_runs = _split_pts_by_day(piece_pts) if is_multi_day else [(None, piece_pts)]
                for di, (day_ymd, run_pts) in enumerate(sub_runs):
                    coords = _simplify_seg_coords(run_pts)
                    if len(coords) < 2:
                        continue
                    eff_sp = dict(sp)
                    is_plain_default = (
                        eff_sp["style"] == default_style
                        and eff_sp["pattern"] == "chevrons"
                        and eff_sp["colour"] == category_colour
                        and eff_sp["overview"] is True
                        and not eff_sp.get("ghost", False)
                        and not base_is_custom
                    )
                    elev_is_default = eff_sp["style"] == default_style and not eff_sp.get("ghost", False)
                    put_in_walk_segs = is_plain_default
                    if is_multi_day and day_ymd and day_ymd in day_info:
                        dinfo = day_info[day_ymd]
                        if is_plain_default:
                            eff_sp["style"] = dinfo["style"]
                            eff_sp["label"] = dinfo["label"]
                            eff_sp["colour"] = dinfo["colour"]
                            eff_sp["overview_colour"] = category_colour
                            elev_is_default = dinfo["day_num"] == 1
                            put_in_walk_segs = (
                                dinfo["day_num"] == 1
                                and dinfo["colour"].lower() == str(category_colour).lower()
                            )
                        else:
                            eff_sp["label"] = f"{dinfo['label']} \u00b7 {eff_sp['label']}"

                    register_legend(eff_sp)
                    elev_meta = {
                        "style": eff_sp["style"],
                        "label": eff_sp["label"],
                        "pattern": eff_sp["pattern"],
                        "colour": eff_sp["colour"],
                        "opacity": eff_sp["opacity"],
                        "dash_array": eff_sp["dash_array"],
                        "is_default": elev_is_default,
                        "overview": bool(eff_sp.get("overview", True)),
                    }
                    if day_ymd:
                        elev_meta["day_ymd"] = day_ymd
                    if eff_sp.get("ghost"):
                        elev_meta["ghost"] = True
                    ft = _first_pt_time(run_pts)
                    raw_elev_pieces.append(((ft == "", ft, fi, si, pi, di), elev_meta, list(run_pts)))
                    if put_in_walk_segs:
                        walk_segs.append(coords)
                    else:
                        gkey = (
                            eff_sp["style"],
                            eff_sp["label"],
                            eff_sp["pattern"],
                            eff_sp["colour"],
                            eff_sp["opacity"],
                            eff_sp["weight"],
                            eff_sp["dash_array"],
                            eff_sp["overview"],
                            eff_sp.get("overview_colour", ""),
                            bool(eff_sp.get("ghost", False)),
                        )
                        if gkey not in grouped:
                            grouped[gkey] = {**eff_sp, "coords": []}
                        grouped[gkey]["coords"].append(coords)

    styled_tracks = list(grouped.values())
    if not styled_tracks:
        return [], [], [], []

    # Sort elevation pieces chronologically and merge adjacent pieces only when they share the
    # same style and are within TRACK_JOIN_THRESHOLD_M (preserving leg and day boundaries).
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

    # Keep day-* legend items in chronological Day 1, Day 2, ... order even if filenames weren't
    if is_multi_day:
        def _legend_sort_key(item: Dict) -> Tuple[int, int]:
            st = str(item.get("style") or "")
            if st.startswith("day-") and st[4:].isdigit():
                return (0, int(st[4:]))
            return (1, 0)
        legend_order.sort(key=_legend_sort_key)

    # Only show legend when there are 2+ styles or a non-default style is present
    show_legend = len(legend_order) > 1 or any(item["style"] != default_style for item in legend_order)
    return walk_segs, styled_tracks, (legend_order if show_legend else []), merged_elev_legs
