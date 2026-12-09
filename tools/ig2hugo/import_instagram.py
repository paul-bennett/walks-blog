#!/usr/bin/env python3
"""
Import Instagram JSON export (posts_1.json + media/) into Hugo draft page bundles.

WARNING: This script was designed to run against the author's very specific
Instagram account (caption conventions, trail/category regexes, and hashtags).
It is unlikely to do anything particularly useful for anyone else in its current
form without modification.

Usage (on macOS or Linux):
    python3 tools/ig2hugo/import_instagram.py --export-dir /path/to/unzipped-instagram-export [--dry-run] [--max-px 1600]

Features:
- Fixes Meta's double-encoded UTF-8 mojibake in Instagram JSON exports
- Creates Hugo draft page bundles (`draft: true`) under content/posts/YYYY/MM/<slug>/
- Resizes photos to max 1600px (via macOS built-in `sips` or Pillow, preserving EXIF GPS)
- Skips videos (.mp4/.mov) and inserts a short note in the draft where a video was skipped
- Automatically detects Coastwalk and other long-distance trails, parses `Start to End`
  into `start`/`end` + `Start → End` title, and extracts walk stats (distance_mi,
  ascent_m, duration) from the caption into Hugo front matter
- Extracts hashtags into `tags` (and Munros/gigs into `categories`)
- Never overwrites existing post bundles
"""

import argparse
import collections
import datetime
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

# Canonical trail names matching existing Hugo `walks` taxonomy terms
TRAIL_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"^(?:coast|coastwalk)\b", re.I), "Coastwalk"),
    (re.compile(r"#coastwalk\b", re.I), "Coastwalk"),
    (re.compile(r"^(?:john|join)\s+muir\s+way\b", re.I), "John Muir Way"),
    (re.compile(r"#johnmuirway\b", re.I), "John Muir Way"),
    (re.compile(r"^great\s+glen\s+way\b", re.I), "Great Glen Way"),
    (re.compile(r"#greatglenway\b", re.I), "Great Glen Way"),
    (re.compile(r"^caledonian\s+canal\b", re.I), "Great Glen Way"),
    (re.compile(r"^fou?rth\s+(?:and|&)\s+clyde\s+canal\b", re.I), "Forth & Clyde and Union Canal Towpath"),
    (re.compile(r"^union\s+canal\b", re.I), "Forth & Clyde and Union Canal Towpath"),
    (re.compile(r"#(?:forthandclydecanal|unioncanal)\b", re.I), "Forth & Clyde and Union Canal Towpath"),
    (re.compile(r"#rhinsofgallowaycoastpath\b", re.I), "Rhins of Galloway Coast Path"),
    (re.compile(r"^(?:north|south)-(?:east|west)\s+wight\b|^isle\s+of\s+wight\s+epilogue\b", re.I), "Isle of Wight Coast Path"),
    (re.compile(r"#west(?:highland)?way\b", re.I), "West Highland Way"),
    (re.compile(r"#speysideway\b", re.I), "Speyside Way"),
    (re.compile(r"#fifecoastalpath\b", re.I), "Fife Coastal Path"),
    (re.compile(r"#southwestcoastpath\b", re.I), "South West Coast Path"),
    (re.compile(r"#englandcoastpath\b", re.I), "England Coast Path"),
]

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".webm"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic"}


def fix_ig_str(s: str) -> str:
    """Fix Meta's Latin-1-encoded UTF-8 mojibake in Instagram JSON exports."""
    if not isinstance(s, str):
        return ""
    try:
        return s.encode("latin-1").decode("utf-8")
    except Exception:
        return s


def slugify(text: str, max_len: int = 19) -> str:
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower().strip()
    s = re.sub(r"['’]", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    return s or "ig-post"


def format_hashtag(raw: str) -> str:
    """Strip #, split CamelCase into words, preserve internal casing, uppercase first char."""
    s = raw.lstrip("#").replace("_", " ").strip()
    if not s:
        return ""
    s = re.sub(r"(?<=[a-zà-öø-ÿ0-9])(?=[A-ZÀ-ÖØ-Þ])", " ", s)
    s = re.sub(r"(?<=[A-ZÀ-ÖØ-Þ])(?=[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ])", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[0].upper() + s[1:] if s else ""


def parse_walk_stats(caption: str) -> Dict:
    """Extract distance_mi, ascent_m, and duration (H:MM) from caption stats."""
    res: Dict = {}
    # Focus on the trailing stats block if there's an obvious stats segment, else full caption
    # Match distance: e.g. "15.25 miles", "7.82mi", "15.86 mi"
    m_dist = re.search(
        r"(?:^|[\s;(,])(\d+(?:\.\d+)?)\s*(?:miles?|mi)\b(?=\s*[;,)#\n]|$|\s+with\s+\d|\s*\(of\s+which)",
        caption,
        re.I,
    )
    if m_dist:
        val = float(m_dist.group(1))
        if val == 1035.0:
            res["distance_mi"] = 10.35
            res["stats_warning"] = "Fixed typo '1035mi' -> 10.35 mi"
        elif 0.2 <= val <= 60.0:
            res["distance_mi"] = round(val, 2)
        else:
            res["stats_warning"] = f"Suspicious distance '{m_dist.group(0).strip()}' (skipped)"

    # Match ascent: e.g. "329 metres ascent", "1,002 metres ascent", "1,359m ascent", "366 meters ascent"
    m_asc = re.search(r"(\d{1,2},?\d{3}|\d{1,4})\s*(?:metres?|meters?|m)\s+ascent\b", caption, re.I)
    if m_asc:
        res["ascent_m"] = int(m_asc.group(1).replace(",", ""))

    # Match duration: prefer elapsed/total time, fallback to moving time
    def _parse_hm(h_str: str, m_str: str) -> str:
        return f"{int(h_str)}:{int(m_str):02d}"

    elapsed_patterns = [
        re.compile(r"(\d+)\s*h\s*(\d{1,2})\s*m?\s*(?:elapsed|total)", re.I),
        re.compile(r"(\d+):(\d{2})\s*(?:elapsed|total)", re.I),
    ]
    moving_patterns = [
        re.compile(r"(\d+)\s*h\s*(\d{1,2})\s*m?\s*moving", re.I),
        re.compile(r"(\d+):(\d{2})\s*moving", re.I),
    ]
    for pat in elapsed_patterns:
        m = pat.search(caption)
        if m:
            res["duration"] = _parse_hm(m.group(1), m.group(2))
            break
    if "duration" not in res:
        for pat in moving_patterns:
            m = pat.search(caption)
            if m:
                res["duration"] = _parse_hm(m.group(1), m.group(2))
                break

    return res


def detect_walks_and_route(caption: str) -> Tuple[List[str], Optional[str], Optional[str], Optional[str]]:
    """
    Detect walk taxonomy terms, optional (start, end), and a clean post title.
    Returns (walks, start, end, suggested_title).
    """
    walks: List[str] = []
    first_line = caption.splitlines()[0].strip() if caption else ""
    for pat, walk_name in TRAIL_PATTERNS:
        if pat.search(caption):
            if walk_name not in walks:
                walks.append(walk_name)

    start, end, title = None, None, None

    # Pattern 1: "Prefix: Start to End." (e.g. "Coast: Gleann an Dubh-Lochain to Inverie.")
    m = re.match(r"^([A-Za-z0-9 &’'\-]{2,40}):\s*([^\.\n…]{3,90}?)(?:[\.\n…]|$)", first_line)
    if m:
        prefix, rest = m.group(1).strip(), m.group(2).strip()
        m_to = re.match(r"^(.{2,45}?)\s+to\s+(.{2,45})$", rest)
        if m_to and walks:
            start, end = m_to.group(1).strip(), m_to.group(2).strip()
            title = f"{start} → {end}"
        elif re.match(r"^munro\b", prefix, re.I):
            title = rest[:45].rstrip(" ,;:-")
        else:
            combined = f"{prefix}: {rest}"
            title = combined if len(combined) <= 45 else prefix
    else:
        # Pattern 2: "Coast, Strachur to Otter Ferry" anywhere in caption
        m2 = re.search(r"\bCoast,\s*([A-Z][^,;\n]{2,40}?)\s+to\s+([A-Z][^,;\n]{2,40}?)(?:[;,\.\n]|$)", caption)
        if m2:
            start, end = m2.group(1).strip(), m2.group(2).strip()
            title = f"{start} → {end}"
            if "Coastwalk" not in walks:
                walks.append("Coastwalk")

    if not title:
        # Fallback: short title from first sentence (max 6 words / 45 chars)
        first_sent = re.split(r"(?<=[.!?])\s+|\n", first_line)[0].strip()
        first_sent = re.sub(r"#[^\W]+", "", first_sent).strip(" .,:;-–—")
        words = first_sent.split()
        title = " ".join(words[:6]) if words else "Instagram Post"
        if len(title) > 45:
            title = title[:42].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"

    return walks, start, end, title


def resize_and_copy_image(src: Path, dest: Path, max_px: int):
    """Copy image to dest, resizing longest edge to max_px while preserving EXIF."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    if max_px <= 0:
        return
    # Prefer macOS built-in `sips` (fast, zero dependencies, preserves EXIF GPS)
    if shutil.which("sips"):
        subprocess.run(
            ["sips", "-Z", str(max_px), "-s", "formatOptions", "82", str(dest)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    # Fallback to Pillow if installed
    try:
        from PIL import Image, ImageOps

        with Image.open(dest) as im:
            exif = im.info.get("exif")
            im = ImageOps.exif_transpose(im)
            if max(im.size) > max_px:
                im.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
                save_kw = {"quality": 82, "optimize": True}
                if exif:
                    save_kw["exif"] = exif
                im.save(dest, **save_kw)
    except ImportError:
        pass


def main():
    ap = argparse.ArgumentParser(description="Import Instagram JSON export into Hugo draft page bundles.")
    ap.add_argument("--export-dir", default=None, help="Path to unzipped Instagram export root (contains media/ and your_instagram_activity/)")
    ap.add_argument("--json", dest="json_file", default=None, help="Explicit path to posts_1.json (auto-detected from --export-dir if omitted)")
    ap.add_argument("--out", default=".", help="Hugo repo root (default: .)")
    ap.add_argument("--max-px", type=int, default=1600, help="Resize images to max dimension in pixels (0 = no resize, default: 1600)")
    ap.add_argument("--overwrite-instagram", action="store_true", help="Overwrite existing source: instagram drafts (reuses already-resized photos)")
    ap.add_argument("--dry-run", action="store_true", help="Analyse posts and report stats without writing files")
    args = ap.parse_args()

    export_dir = Path(args.export_dir).expanduser().resolve() if args.export_dir else None
    if args.json_file:
        json_paths = [Path(args.json_file).expanduser().resolve()]
    elif export_dir:
        json_paths = sorted(export_dir.rglob("posts_*.json"))
    else:
        ap.error("Provide --export-dir (unzipped Instagram folder) or --json (for --dry-run).")

    if not json_paths:
        sys.exit(f"No posts_*.json found under {export_dir}")

    raw_posts = []
    for jp in json_paths:
        raw_posts.extend(json.loads(jp.read_text(encoding="utf-8")))

    out_root = Path(args.out).resolve()
    posts_root = out_root / "content" / "posts"

    created = 0
    skipped_existing = 0
    images_copied = 0
    videos_skipped = 0
    missing_media = 0
    walks_counts = collections.Counter()
    stats_parsed = 0
    warnings = []
    seen_bundles = set()

    for p in raw_posts:
        media = p.get("media") or []
        ts = p.get("creation_timestamp") or (media[0].get("creation_timestamp") if media else 0)
        if not ts:
            continue
        dt = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
        yyyy, mm, dd = dt.strftime("%Y"), dt.strftime("%m"), dt.strftime("%d")
        iso_date = dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        caption = fix_ig_str(p.get("title") or (media[0].get("title") if media else "") or "").strip()
        walks, start, end, title = detect_walks_and_route(caption)
        stats = parse_walk_stats(caption)
        if "stats_warning" in stats:
            warnings.append(f"{dt.strftime('%Y-%m-%d')} '{title}': {stats.pop('stats_warning')}")
        if stats:
            stats_parsed += 1
        for w in walks:
            walks_counts[w] += 1

        # Hashtags -> formatted tags (+ marker tag so all imported drafts are easy to find)
        raw_tags = re.findall(r"#([^\W]+)", caption)
        raw_tags_lower = {h.lower() for h in raw_tags}
        dedup_tags: Dict[str, str] = {}
        for h in raw_tags:
            formatted = format_hashtag(h)
            if not formatted:
                continue
            key = formatted.lower()
            # Prefer CamelCase/spaced version over all-lowercase if both appear
            if key not in dedup_tags or (dedup_tags[key].islower() and not formatted.islower()):
                dedup_tags[key] = formatted
        hashtags = ["Imported From Instagram"] + sorted(dedup_tags.values(), key=str.lower)
        categories = []
        if any(h in ("munro", "munros", "munroofthemonth") for h in raw_tags_lower) or re.match(r"^munro:", caption, re.I):
            categories.append("Munros")
        if any(h in ("livemusic", "gig", "musicmakesglasgow") for h in raw_tags_lower):
            categories.append("Gig")

        base_slug = slugify(title, max_len=19)
        slug = base_slug
        n = 2
        while (yyyy, mm, dd, slug) in seen_bundles:
            suffix = f"-{n}"
            slug = base_slug[: 19 - len(suffix)].rstrip("-") + suffix
            n += 1
        seen_bundles.add((yyyy, mm, dd, slug))

        bdir = posts_root / yyyy / mm / dd / slug
        if bdir.exists() and not args.dry_run:
            idx_md = bdir / "index.md"
            is_ig = idx_md.is_file() and "\nsource: instagram\n" in idx_md.read_text(encoding="utf-8")
            if not (args.overwrite_instagram and is_ig):
                skipped_existing += 1
                continue

        # Collect image vs video media
        img_uris = []
        vid_count = 0
        for m in media:
            uri = m.get("uri") or ""
            ext = Path(uri).suffix.lower()
            if ext in VIDEO_EXTS:
                vid_count += 1
                videos_skipped += 1
            elif uri:
                img_uris.append(uri)

        if args.dry_run:
            created += 1
            images_copied += len(img_uris)
            continue

        bdir.mkdir(parents=True, exist_ok=True)
        md_images = []
        for idx, uri in enumerate(img_uris, 1):
            if export_dir:
                src = export_dir / uri
                if not src.is_file():
                    missing_media += 1
                    continue
                dest_name = f"photo-{idx:02d}{src.suffix.lower()}"
                if not (bdir / dest_name).is_file():
                    resize_and_copy_image(src, bdir / dest_name, args.max_px)
                md_images.append(f"![]({dest_name})")
                images_copied += 1

        fm: Dict = {
            "title": title,
            "date": iso_date,
            "slug": slug,
            "draft": True,
            "author": "Paul",
            "source": "instagram",
        }
        all_cats = list(walks) + [c for c in categories if c not in walks]
        if all_cats:
            fm["categories"] = all_cats
        if hashtags:
            fm["tags"] = hashtags
        if start and end:
            fm["start"] = start
            fm["end"] = end
        for k in ("distance_mi", "ascent_m", "duration"):
            if k in stats:
                fm[k] = stats[k]

        body_parts = []
        if caption:
            body_parts.append(caption)
        if vid_count:
            body_parts.append(f"<!-- {vid_count} Instagram video(s) skipped during import -->")
        if md_images:
            body_parts.append("\n\n".join(md_images))

        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=120).strip()
        (bdir / "index.md").write_text(f"---\n{fm_yaml}\n---\n\n" + "\n\n".join(body_parts) + "\n", encoding="utf-8")
        created += 1

    mode = "DRY RUN" if args.dry_run else "IMPORT COMPLETE"
    print(f"=== {mode} ===")
    print(f"Posts processed: {created} (skipped existing: {skipped_existing})")
    print(f"Photos {'found' if args.dry_run else 'resized & bundled'}: {images_copied} (videos skipped: {videos_skipped}, missing files: {missing_media})")
    print(f"Posts with parsed walk stats: {stats_parsed}")
    print("Detected walks:")
    for w, n in walks_counts.most_common():
        print(f"  - {w}: {n}")
    if warnings:
        print("Warnings:")
        for w in warnings:
            print(f"  - {w}")


if __name__ == "__main__":
    main()
