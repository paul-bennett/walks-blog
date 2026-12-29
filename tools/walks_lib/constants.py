"""Shared thresholds, defaults, and regex constants for walks-blog prebuild."""

from __future__ import annotations

import re
from typing import Dict


# Units & Earth geometry
KM_PER_MILE = 1.609344
EARTH_R_M = 6371000.0

# Track cache schema version (bump whenever cached route/hill results change)
ROUTE_CACHE_VERSION = 10

DEFAULT_TRACK_STYLES = {
    "walk": {
        "label": "Walk",
        "aliases": [],
        "pattern": "chevrons",
        "colour": "category",
        "opacity": 0.92,
        "weight": 4.0,
        "dash_array": "",
        "overview": True,
    },
    "cycle": {
        "label": "Cycling",
        "aliases": ["bike", "bicycle"],
        "pattern": "cycle",
        "colour": "category",
        "opacity": 0.95,
        "weight": 3.5,
        "dash_array": "",
        "overview": True,
    },
    "ferry": {
        "label": "Ferry",
        "aliases": ["boat"],
        "pattern": "ferry",
        "colour": "category",
        "opacity": 0.9,
        "weight": 2.5,
        "dash_array": "",
        "overview": True,
    },
    "approach": {
        "label": "Approach",
        "aliases": ["retreat"],
        "pattern": "dashed",
        "colour": "#8a8680",
        "opacity": 0.65,
        "weight": 3.0,
        "dash_array": "6, 6",
        "overview": False,
    },
    "return": {
        "label": "Return",
        "aliases": [],
        "pattern": "dashed",
        "colour": "#8a8680",
        "opacity": 0.65,
        "weight": 3.0,
        "dash_array": "6, 6",
        "overview": False,
    },
    "alt": {
        "label": "Alternative leg",
        "aliases": [],
        "pattern": "chevrons",
        "colour": "#0d9488",
        "opacity": 0.9,
        "weight": 3.5,
        "dash_array": "",
        "overview": True,
    },
    "reconstructed": {
        "label": "Reconstructed route",
        "aliases": ["approx", "approximate", "ghost", "recreated"],
        "pattern": "chevrons",
        "colour": "category",
        "opacity": 0.92,
        "weight": 4.0,
        "dash_array": "",
        "ghost": True,
        "overview": True,
    },
}

# Default per-day colour palette for multi-day write-ups ("category" inherits the post's category colour)
DEFAULT_DAY_COLOURS = [
    "category",
    "#0891b2",  # teal
    "#16a34a",  # emerald
    "#be185d",  # rose
    "#2563eb",  # royal blue
    "#d97706",  # amber
    "#7c3aed",  # violet
]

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

_MD_IMG_RE = re.compile(r"!\[((?:\\.|[^\]\\])*)\]\(([^)\s]+)")
_IMG_EXTS = (".jpg", ".jpeg", ".png")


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

