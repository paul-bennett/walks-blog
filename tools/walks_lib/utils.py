"""Text, duration, front-matter, and stats-bucket helpers for walks-blog prebuild."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Dict, Optional, Tuple

import yaml

from .constants import (
    KM_PER_MILE,
    MAINTENANCE_IGNORE_ALIASES,
    _MD_IMG_RE,
)

def extract_md_image_captions(body: str) -> Dict[str, str]:
    """Map lowercased image filenames to their Markdown alt text in a post body."""
    captions: Dict[str, str] = {}
    for alt, target in _MD_IMG_RE.findall(body or ""):
        fname = Path(target.strip("<>")).name.lower()
        alt_clean = alt.replace(r"\[", "[").replace(r"\]", "]").strip()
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


_ISO_DURATION_RE = re.compile(
    r"^\s*(?:P\s*)?(?:(?P<days>\d+)\s*D\s*)?(?:T\s*)?(?:(?P<hours>\d+)\s*H\s*)?(?:(?P<minutes>\d+)\s*M\s*)?(?:(?P<seconds>\d+)\s*S\s*)?$",
    re.IGNORECASE,
)


def parse_iso_duration_minutes(dur: Optional[str]) -> int:
    """Parse a modified ISO 8601 duration (optional P/T, case-insensitive d/h/m/s, optional whitespace) into rounded minutes."""
    if dur is None:
        return 0
    s = str(dur).strip()
    if not s:
        return 0
    m = _ISO_DURATION_RE.fullmatch(s)
    if not m or not any(m.group(k) is not None for k in ("days", "hours", "minutes", "seconds")):
        return 0
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    seconds = int(m.group("seconds") or 0)
    total_s = days * 86400 + hours * 3600 + minutes * 60 + seconds
    if total_s <= 0:
        return 0
    return max(1, (total_s + 30) // 60)


def duration_to_minutes(dur: Optional[str]) -> int:
    if dur is None:
        return 0
    s = str(dur).strip()
    if not s:
        return 0
    iso_m = parse_iso_duration_minutes(s)
    if iso_m > 0:
        return iso_m
    m = re.fullmatch(r"(\d+):(\d\d)", s)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def minutes_to_duration(total_minutes: int) -> str:
    if total_minutes <= 0:
        return ""
    days, rem = divmod(int(total_minutes), 60 * 24)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    return " ".join(parts)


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


def read_front_matter(md_path: Path) -> Tuple[Dict, str]:
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    fm = yaml.safe_load(text[4:end]) or {}
    return fm, text[end + 5 :]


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
        "duration_short": minutes_to_duration(b["duration_min"]),
        "moving_duration_min": b["moving_duration_min"],
        "moving_duration_human": format_duration_human(b["moving_duration_min"]),
        "elapsed_duration_min": b["elapsed_duration_min"],
        "elapsed_duration_human": format_duration_human(b["elapsed_duration_min"]),
        "days": len(b["days"]),
        "walks": b["walks"],
        "writeups": b["writeups"],
        "posts": b["posts"],
    }

