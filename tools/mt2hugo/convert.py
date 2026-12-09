#!/usr/bin/env python3
"""
Convert a Movable Type 4.25 SQLite database (mt.db) into Hugo page bundles.

WARNING: This script was designed to run against the author's very specific
Movable Type blog (hardcoded category/author IDs, custom <mt:pabWalk> tags, and
one-off fixes). It is unlikely to do anything particularly useful for anyone
else in its current form without modification.

Usage:
    python3 tools/mt2hugo/convert.py --db /path/to/mt-copy.db --out . [--site-dir /path/to/public_html]

Features:
- Read-only SQLite access with UTF-8 / cp1252 fallback
- Applies each entry's convert_breaks filter before HTML -> Markdown (pandoc)
- Extracts <mt:pabWalk> (single & multi-walk posts) into front matter with
  agreed fixes for malformed values, logged in conversion_report.md
- Converts <mt:pabWalkLink>, <mt:link>, <mt:blogURL/>, <mt:if name="not-commented-out">
- Cleans up MT <form mt:asset-id=...> popup image wrappers
- Maps MT categories to Hugo `walks` taxonomy vs `categories`
- Preserves unpublished walk entries as data-only pages (`unpublished: true`,
  `build: {render: never, list: never}`) so totals & unlinked nav keep working
- Generates static/.htaccess with 301 redirects from every old MT URL
- Generates data/blogroll.yaml from the MT Links template
- Optionally bundles images from --site-dir into post page bundles / static/
"""

import argparse
import collections
import concurrent.futures
import html
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
from bs4 import BeautifulSoup

# Category IDs in blog 1 whose children (plus Coastwalk itself) are linear walks
COASTWALK_CAT_ID = 1
WALK_PARENT_IDS = {22, 37, 92}  # National Trails, Recreational Paths, Scotland's Great Trails
HILLS_PARENT_ID = 125           # Hills -> redirect old category URLs to /hills/<slug>/
PATHFINDER_PARENT_ID = 46       # Pathfinder Guides

HILLS_REDIRECT_MAP = {
    "munros": "/hills/munros/",
    "corbetts": "/hills/corbetts/",
    "donalds": "/hills/donalds/",
    "county_tops": "/hills/county-tops/",
    "hills": "/hills/",
}

AUTHOR_NAMES = {
    1: "Paul",
    2: "Emma",
}

BLOCK_TAGS_RE = re.compile(
    r"^\s*</?(?:div|p|table|thead|tbody|tr|td|th|ul|ol|li|blockquote|pre|h[1-6]|hr|form|dl|dt|dd|script|style|iframe|figure|figcaption|section|article|header|footer|!--|mt:)",
    re.I,
)


def decode_bytes(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp1252", errors="replace")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", html.unescape(text or "")).encode("ascii", "ignore").decode("ascii").lower().strip()
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "post"


def mt_html_text_transform(text: str) -> str:
    """Approximate MT::Util::html_text_transform ('Convert Line Breaks')."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paras = re.split(r"\n{2,}", text.strip())
    out = []
    for p in paras:
        p = p.strip()
        if not p:
            continue
        if BLOCK_TAGS_RE.match(p):
            out.append(p)
        else:
            out.append("<p>" + p.replace("\n", "<br />\n") + "</p>")
    return "\n\n".join(out)


def parse_pabwalk_attrs(raw_attrs: str, entry_id: int, fixes: List[str]) -> Dict:
    """Parse attributes from <mt:pabWalk ...> with agreed fixes for known typos."""
    # Fix unquoted/malformed ascent=""561 in post 2101
    if 'ascent=""561' in raw_attrs:
        raw_attrs = raw_attrs.replace('ascent=""561', 'ascent="561"')
        fixes.append(f"Post {entry_id}: fixed malformed `ascent=\"\"561` -> `561`")

    attrs = {}
    for m in re.finditer(r'([A-Za-z_]+)\s*=\s*"([^"]*)"', raw_attrs):
        attrs[m.group(1).lower()] = html.unescape(m.group(2)).strip()

    # Known attribute name typos
    if "durtaion" in attrs:
        attrs["duration"] = attrs.pop("durtaion")
        fixes.append(f"Post {entry_id}: fixed typo `durtaion` -> `duration`")
    if "asent" in attrs:
        attrs["ascent"] = attrs.pop("asent")
        fixes.append(f"Post {entry_id}: fixed typo `asent` -> `ascent`")

    # Known swapped ascent/duration in post 1799
    if entry_id == 1799 and attrs.get("ascent") == "5:44" and attrs.get("duration") == "435":
        attrs["duration"], attrs["ascent"] = "5:44", "435"
        fixes.append(f"Post {entry_id}: swapped `ascent=\"5:44\"` and `duration=\"435\"`")

    res: Dict = {}
    approximate = False

    # Distance (miles)
    d_raw = attrs.get("distance", "")
    if d_raw:
        if "?" in d_raw:
            approximate = True
            d_clean = d_raw.replace("?", "").strip()
            fixes.append(f"Post {entry_id}: parsed approximate distance `{d_raw}` -> `{d_clean}`")
        else:
            d_clean = d_raw
        m = re.match(r"^(\d+(?:\.\d+)?)", d_clean)
        if m:
            res["distance_mi"] = float(m.group(1))
        else:
            fixes.append(f"Post {entry_id}: could not parse distance `{d_raw}`")

    # Ascent (metres)
    a_raw = attrs.get("ascent", "")
    if a_raw:
        a_clean = re.sub(r"\s*m$", "", a_raw, flags=re.I).strip()
        if a_clean != a_raw:
            fixes.append(f"Post {entry_id}: stripped unit from ascent `{a_raw}` -> `{a_clean}`")
        m = re.match(r"^(\d+(?:\.\d+)?)", a_clean)
        if m:
            val = float(m.group(1))
            res["ascent_m"] = int(val) if val.is_integer() else val
        else:
            fixes.append(f"Post {entry_id}: could not parse ascent `{a_raw}`")

    # Duration (H:MM)
    t_raw = attrs.get("duration", "")
    if t_raw:
        t_clean = t_raw.strip()
        if "?" in t_clean:
            approximate = True
            t_clean = t_clean.replace("?", "").strip()
            fixes.append(f"Post {entry_id}: parsed approximate duration `{t_raw}` -> `{t_clean}`")
        if t_clean.endswith("'"):
            t_clean = t_clean.rstrip("'").strip()
            fixes.append(f"Post {entry_id}: stripped trailing quote from duration `{t_raw}` -> `{t_clean}`")
        if re.fullmatch(r"\d+\.\d\d", t_clean):
            t_fixed = t_clean.replace(".", ":")
            fixes.append(f"Post {entry_id}: fixed dot separator in duration `{t_raw}` -> `{t_fixed}`")
            t_clean = t_fixed
        elif re.fullmatch(r"\d{3}", t_clean):
            t_fixed = f"{t_clean[0]}:{t_clean[1:]}"
            fixes.append(f"Post {entry_id}: inserted colon in duration `{t_raw}` -> `{t_fixed}`")
            t_clean = t_fixed
        if re.fullmatch(r"\d+:\d\d", t_clean):
            res["duration"] = t_clean
        else:
            fixes.append(f"Post {entry_id}: non-standard duration `{t_raw}` kept as-is")
            res["duration"] = t_clean

    if attrs.get("subtitle"):
        res["subtitle"] = attrs["subtitle"]

    if approximate:
        res["approximate"] = True

    return res


def duration_to_minutes(dur: str) -> int:
    m = re.fullmatch(r"(\d+):(\d\d)", dur or "")
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def minutes_to_duration(mins: int) -> str:
    return f"{mins // 60}:{mins % 60:02d}"


def html_to_markdown(html_str: str) -> str:
    """Convert HTML to GitHub-flavored Markdown via pandoc, preserving raw HTML when needed."""
    if not html_str.strip():
        return ""
    proc = subprocess.run(
        [
            "pandoc",
            "-f", "html+raw_html",
            "-t", "gfm-raw_html+raw_html",
            "--wrap=none",
        ],
        input=html_str,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return html_str
    return proc.stdout.strip()


def process_entry_batch(batch_items):
    """Worker function for parallel pandoc conversion."""
    out = []
    for entry_id, html_body, tokens in batch_items:
        md = html_to_markdown(html_body)
        # Restore protected Hugo shortcodes and HTML comments
        for tok, replacement in tokens:
            md = md.replace(tok, replacement)
        # Clean up any leftover empty paragraphs or excessive blank lines
        md = re.sub(r"\n{3,}", "\n\n", md).strip()
        out.append((entry_id, md))
    return out


def extract_blogroll(conn: sqlite3.Connection) -> Dict:
    row = conn.execute(
        "SELECT template_text FROM mt_template WHERE template_blog_id=1 AND template_name='Links'"
    ).fetchone()
    if not row:
        return {"groups": []}
    soup = BeautifulSoup(row[0], "html.parser")
    groups = []
    current = None
    for el in soup.find_all(["div"]):
        cls = el.get("class") or []
        if "sidetitle" in cls:
            current = {"title": el.get_text(strip=True), "links": []}
            groups.append(current)
        elif "side" in cls and current is not None:
            for a in el.find_all("a", href=True):
                current["links"].append({"name": a.get_text(strip=True), "url": a["href"]})
    return {"groups": groups}


def resolve_site_image(url: str, site_dir: Path) -> Optional[Path]:
    """Resolve an MT image, thumbnail, or popup .html URL to the actual image file in site_dir."""
    rel = url.lstrip("/")
    p = site_dir / rel
    if p.is_file() and not rel.endswith(".html"):
        return p
    parent = p.parent
    if not parent.is_dir():
        return None
    stem = p.stem
    # Strip MT thumbnail & asset-id suffixes: -thumb-135x90-2156, -thumb, -2156
    base = re.sub(r"-thumb(?:-\d+x\d+)?(?:-\d+)?$", "", stem, flags=re.I)
    base = re.sub(r"-\d{2,5}$", "", base)
    candidates = [stem, base]
    exts = [p.suffix.lower()] if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp3", ".pdf") else []
    exts += [".jpg", ".jpeg", ".png", ".gif", ".webp"]
    for cand in candidates:
        for ext in exts:
            f = parent / f"{cand}{ext}"
            if f.is_file():
                return f
    return None


def main():
    ap = argparse.ArgumentParser(description="Convert MT 4.25 SQLite DB to Hugo content.")
    ap.add_argument("--db", required=True, help="Path to mt-copy.db")
    ap.add_argument("--out", default=".", help="Path to Hugo repo root")
    ap.add_argument("--site-dir", default=None, help="Optional path to published MT site (for bundling images)")
    ap.add_argument("--workers", type=int, default=max(2, os.cpu_count() or 4))
    args = ap.parse_args()

    out_root = Path(args.out).resolve()
    posts_root = out_root / "content" / "posts"
    site_dir = Path(args.site_dir).resolve() if args.site_dir else None

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.text_factory = decode_bytes
    conn.row_factory = sqlite3.Row
    q = lambda sql, *a: conn.execute(sql, a).fetchall()

    # 1. Load categories
    cats = {}
    for r in q("SELECT category_id, category_label, category_basename, category_parent FROM mt_category WHERE category_blog_id=1"):
        cats[r["category_id"]] = {
            "id": r["category_id"],
            "label": html.unescape(r["category_label"]),
            "basename": r["category_basename"],
            "parent": r["category_parent"] or 0,
        }

    # Entry -> category IDs
    entry_cats: Dict[int, List[int]] = collections.defaultdict(list)
    for r in q("SELECT placement_entry_id, placement_category_id FROM mt_placement WHERE placement_blog_id=1 ORDER BY placement_is_primary DESC, placement_id ASC"):
        entry_cats[r["placement_entry_id"]].append(r["placement_category_id"])

    # 2. Load assets (to resolve MT popup HTML -> full image)
    assets_by_id = {}
    popup_to_full_img = {}
    for r in q("SELECT asset_id, asset_class, asset_url, asset_parent FROM mt_asset WHERE asset_blog_id=1"):
        url = (r["asset_url"] or "").replace("%r/./", "/").replace("%r/", "/")
        assets_by_id[r["asset_id"]] = {"class": r["asset_class"], "url": url, "parent": r["asset_parent"]}
    for aid, a in assets_by_id.items():
        if a["class"] == "file" and a["url"].endswith(".html") and a["parent"] in assets_by_id:
            popup_to_full_img[a["url"]] = assets_by_id[a["parent"]]["url"]

    # 3. Load fileinfo (old URLs for 301 redirects)
    old_entry_urls: Dict[int, List[str]] = collections.defaultdict(list)
    old_cat_urls: Dict[int, str] = {}
    old_date_urls: List[Tuple[str, str]] = []
    for r in q("SELECT fileinfo_archive_type, fileinfo_entry_id, fileinfo_category_id, fileinfo_url, fileinfo_startdate FROM mt_fileinfo WHERE fileinfo_blog_id=1"):
        at = r["fileinfo_archive_type"]
        u = r["fileinfo_url"] or ""
        if at == "Individual" and r["fileinfo_entry_id"]:
            old_entry_urls[r["fileinfo_entry_id"]].append(u)
        elif at == "Category" and r["fileinfo_category_id"]:
            old_cat_urls[r["fileinfo_category_id"]] = u
        elif at in ("Yearly", "Monthly", "Daily") and u:
            old_date_urls.append((at, u))

    # 4. Load all entries from blog 1 and assign unique clean slugs
    entries = q("""
        SELECT entry_id, entry_author_id, entry_authored_on, entry_created_on,
               entry_modified_on, entry_basename, entry_convert_breaks,
               entry_status, entry_title, entry_text, entry_text_more, entry_excerpt
        FROM mt_entry
        WHERE entry_blog_id=1
        ORDER BY entry_authored_on ASC, entry_id ASC
    """)

    used_paths = set()
    entry_meta = {}
    for r in entries:
        eid = r["entry_id"]
        dt = r["entry_authored_on"] or r["entry_created_on"] or "2000-01-01 00:00:00"
        yyyy, mm, dd = dt[0:4], dt[5:7], dt[8:10]
        base = (r["entry_basename"] or "").strip()
        slug = slugify(base.replace("_", "-")) if base else slugify(r["entry_title"])
        key = (yyyy, mm, dd, slug)
        suffix = 2
        while key in used_paths:
            key = (yyyy, mm, dd, f"{slug}-{suffix}")
            suffix += 1
        used_paths.add(key)
        final_slug = key[3]
        entry_meta[eid] = {
            "yyyy": yyyy,
            "mm": mm,
            "dd": dd,
            "slug": final_slug,
            "rel_bundle": f"posts/{yyyy}/{mm}/{dd}/{final_slug}",
            "url": f"/{yyyy}/{mm}/{dd}/{final_slug}/",
            "status": r["entry_status"],
            "title": html.unescape(r["entry_title"] or "").strip(),
        }

    # 5. Pre-process each entry body & build front matter
    fixes: List[str] = []
    warnings: List[str] = []
    unrecognised_tags = collections.Counter()
    image_refs_by_entry: Dict[int, List[str]] = collections.defaultdict(list)
    image_ref_counts = collections.Counter()

    prepared = {}
    pandoc_jobs = []

    for r in entries:
        eid = r["entry_id"]
        meta = entry_meta[eid]
        title = meta["title"]
        dt = r["entry_authored_on"] or r["entry_created_on"] or "2000-01-01 00:00:00"
        iso_date = dt.replace(" ", "T") + "Z"
        mod = r["entry_modified_on"]
        iso_mod = (mod.replace(" ", "T") + "Z") if mod and mod != dt else None

        # Categorisation: walks vs categories
        cids = entry_cats.get(eid, [])
        walks_list = []
        cats_list = []
        for cid in cids:
            if cid not in cats:
                continue
            c = cats[cid]
            if cid == COASTWALK_CAT_ID or c["parent"] in WALK_PARENT_IDS:
                if c["label"] not in walks_list:
                    walks_list.append(c["label"])
            else:
                if c["label"] not in cats_list:
                    cats_list.append(c["label"])

        # Parse Start -> End from title
        start_place, end_place = None, None
        m_arrow = re.match(r"^(.*?)\s*→\s*(.+)$", title)
        if m_arrow:
            start_place = m_arrow.group(1).strip()
            end_place = m_arrow.group(2).strip()

        # Combine text + text_more
        raw_text = r["entry_text"] or ""
        raw_more = r["entry_text_more"] or ""
        if raw_more.strip():
            combined = raw_text.rstrip() + "\n\n<!--more-->\n\n" + raw_more.lstrip()
        else:
            combined = raw_text

        cb = (r["entry_convert_breaks"] or "").strip()

        # Protect <mt:if name="not-commented-out">...</mt:if> as HTML comment (user decision)
        tokens: List[Tuple[str, str]] = []

        def add_token(replacement: str) -> str:
            tok = f"HUGOTOKENX{len(tokens)}XEND"
            tokens.append((tok, replacement))
            return tok

        def repl_mt_if(m):
            inner = m.group(1).strip().replace("--", "—")
            return "\n\n" + add_token(f"<!-- Hidden in MT (not-commented-out):\n{inner}\n-->") + "\n\n"

        combined = re.sub(
            r'<mt:if\s+name="not-commented-out"\s*>(.*?)</mt:if>',
            repl_mt_if,
            combined,
            flags=re.I | re.S,
        )

        # Protect <!--more-->
        combined = combined.replace("<!--more-->", add_token("<!--more-->"))

        # Extract <mt:pabWalk ...>
        pabwalk_re = re.compile(r"<\$?mt:?pabWalk\b([^>]*?)/?>", re.I)
        pabwalk_matches = list(pabwalk_re.finditer(combined))
        walk_legs = []
        for idx, m in enumerate(pabwalk_matches):
            walk_legs.append(parse_pabwalk_attrs(m.group(1), eid, fixes))

        fm: Dict = {
            "title": title,
            "date": iso_date,
            "slug": meta["slug"],
            "author": AUTHOR_NAMES.get(r["entry_author_id"], "Paul"),
            "mt_id": eid,
        }
        if iso_mod:
            fm["lastmod"] = iso_mod
        if cats_list:
            fm["categories"] = cats_list
        if walks_list:
            fm["walks"] = walks_list
        if start_place and end_place:
            fm["start"] = start_place
            fm["end"] = end_place

        if len(walk_legs) == 1:
            leg = walk_legs[0]
            for k in ("distance_mi", "ascent_m", "duration", "subtitle", "approximate"):
                if k in leg:
                    fm[k] = leg[k]
            # Check if <mt:pabWalk> was placed after prose (not at top / right after lead image)
            prefix = combined[: pabwalk_matches[0].start()]
            prefix_text = BeautifulSoup(prefix, "html.parser").get_text(strip=True)
            if len(prefix_text) > 40:
                tok = add_token("{{< walk-summary >}}")
                combined = pabwalk_re.sub(f"\n\n{tok}\n\n", combined, count=1)
            else:
                combined = pabwalk_re.sub("", combined, count=1)
        elif len(walk_legs) > 1:
            tot_d = round(sum(l.get("distance_mi", 0.0) for l in walk_legs), 2)
            tot_a = sum(l.get("ascent_m", 0) for l in walk_legs)
            tot_m = sum(duration_to_minutes(l.get("duration", "")) for l in walk_legs)
            if tot_d:
                fm["distance_mi"] = tot_d
            if tot_a:
                fm["ascent_m"] = tot_a
            if tot_m:
                fm["duration"] = minutes_to_duration(tot_m)
            fm["walk_legs"] = walk_legs
            leg_idx = [0]

            def repl_multi(m):
                i = leg_idx[0]
                leg_idx[0] += 1
                return "\n\n" + add_token(f'{{{{< walk-summary leg="{i}" >}}}}') + "\n\n"

            combined = pabwalk_re.sub(repl_multi, combined)

        # Series detection for Pathfinder Guides (e.g. "Walk 18: ...")
        if fm.get("subtitle"):
            m_ser = re.match(r"^(Walk\s+\d+)\s*:", fm["subtitle"], re.I)
            if m_ser:
                fm["series"] = m_ser.group(1)

        # Unpublished handling:
        # Walk entries with status != 2 stay as hidden data-only pages so totals & unlinked nav work!
        is_walk_entry = bool(walks_list or walk_legs)
        if r["entry_status"] != 2:
            if is_walk_entry:
                fm["unpublished"] = True
                fm["build"] = {"render": "never", "list": "never"}
            else:
                fm["draft"] = True

        # Replace <mt:pabWalkLink start/end="...">
        def repl_walk_link(m):
            attrs = dict(re.findall(r'([A-Za-z_]+)\s*=\s*"([^"]*)"', m.group(1)))
            if "start" in attrs:
                return add_token(f'{{{{< walk-link start="{attrs["start"]}" >}}}}')
            if "end" in attrs:
                return add_token(f'{{{{< walk-link end="{attrs["end"]}" >}}}}')
            return ""

        combined = re.sub(r"<\$?mt:?pabWalkLink\b([^>]*?)\$?/?>", repl_walk_link, combined, flags=re.I)

        # Replace <mt:link entry_id="N">
        def repl_mt_link(m):
            target_id = int(m.group(1))
            t = entry_meta.get(target_id)
            if not t:
                warnings.append(f"Post {eid}: <mt:link entry_id={target_id}> target not found")
                return "#"
            if t["status"] != 2:
                warnings.append(f"Post {eid}: <mt:link entry_id={target_id}> targets unpublished post")
                return t["url"]
            return add_token(f'{{{{< relref "/{t["rel_bundle"]}" >}}}}')

        combined = re.sub(r'<\$?mt:?link\s+entry_id\s*=\s*"(\d+)"\s*\$?/?\"?>', repl_mt_link, combined, flags=re.I)

        # Replace <mt:blogURL/> -> /
        combined = re.sub(r"<\$?mt:?blogurl\s*\$?/?>/?", "/", combined, flags=re.I)

        # Check for any remaining unrecognised MT tags
        for m in re.finditer(r"<\$?/?(mt:?[A-Za-z_:]+)[^>]*>", combined, re.I):
            unrecognised_tags[m.group(1).lower()] += 1
            warnings.append(f"Post {eid}: unrecognised tag `{m.group(0)[:80]}`")

        # Clean up MT image popup wrappers (<form mt:asset-id=...><a onclick="window.open(...)"><img></a></form>)
        if "<form" in combined or "window.open" in combined:
            soup = BeautifulSoup(combined, "html.parser")
            for form in soup.find_all("form"):
                if form.get("mt:asset-id") or "mt-enclosure" in (form.get("class") or []):
                    form.unwrap()
            for a in soup.find_all("a"):
                if a.get("onclick") and "window.open" in a["onclick"]:
                    del a["onclick"]
                href = a.get("href", "")
                if href in popup_to_full_img:
                    a["href"] = popup_to_full_img[href]
            combined = str(soup)

        # Track image/asset references (including popup .html and -thumb) for bundling
        for img_url in re.findall(r'(?:src|href)="(/[^"]+)"', combined):
            if img_url.startswith(("/images/", "/assets/")):
                image_refs_by_entry[eid].append(img_url)
                if site_dir:
                    resolved = resolve_site_image(img_url, site_dir)
                    if resolved:
                        image_ref_counts[str(resolved)] += 1
                else:
                    image_ref_counts[img_url] += 1

        # Apply MT text filter (Convert Line Breaks) where the post used it
        if cb in ("pab_format_expandtags_transform", "__default__"):
            combined = mt_html_text_transform(combined)

        prepared[eid] = (fm, meta, tokens)
        pandoc_jobs.append((eid, combined, tokens))

    # 6. Parallel HTML -> Markdown conversion via pandoc
    print(f"Converting {len(pandoc_jobs)} entries via pandoc ({args.workers} workers)...")
    batch_size = max(1, len(pandoc_jobs) // (args.workers * 4))
    batches = [pandoc_jobs[i : i + batch_size] for i in range(0, len(pandoc_jobs), batch_size)]
    md_by_id = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as ex:
        for res_batch in ex.map(process_entry_batch, batches):
            for eid, md in res_batch:
                md_by_id[eid] = md

    # 7. Write Hugo page bundles (and optionally copy images from --site-dir)
    if posts_root.exists():
        shutil.rmtree(posts_root)
    posts_root.mkdir(parents=True, exist_ok=True)

    bundled_images = 0
    shared_images = set()
    missing_images = 0

    for eid, (fm, meta, _) in prepared.items():
        bdir = out_root / "content" / meta["rel_bundle"]
        bdir.mkdir(parents=True, exist_ok=True)
        md = md_by_id[eid]

        if site_dir:
            copied_in_bundle = set()
            for img_url in sorted(set(image_refs_by_entry.get(eid, [])), key=len, reverse=True):
                src_file = resolve_site_image(img_url, site_dir)
                if not src_file:
                    missing_images += 1
                    continue
                # Count how many distinct entries use this file
                dest_name = src_file.name
                if src_file not in copied_in_bundle:
                    shutil.copy2(src_file, bdir / dest_name)
                    copied_in_bundle.add(src_file)
                    bundled_images += 1
                md = md.replace(img_url, dest_name)

        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=120).strip()
        (bdir / "index.md").write_text(f"---\n{fm_yaml}\n---\n\n{md}\n", encoding="utf-8")

    # Copy shared images into static/ if --site-dir given
    if site_dir and shared_images:
        for img_url in shared_images:
            src_file = site_dir / img_url.lstrip("/")
            if src_file.exists():
                dest = out_root / "static" / img_url.lstrip("/")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dest)

    # 8. Write data/blogroll.yaml
    blogroll = extract_blogroll(conn)
    (out_root / "data").mkdir(parents=True, exist_ok=True)
    (out_root / "data" / "blogroll.yaml").write_text(
        yaml.safe_dump(blogroll, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )

    # 9. Generate static/.htaccess with 301 redirects
    htaccess_lines = [
        "# Generated by tools/mt2hugo/convert.py — 301 redirects from old Movable Type URLs",
        "Options -Indexes",
        "ErrorDocument 404 /404.html",
        "",
        "# Feeds & top-level indexes",
        "Redirect 301 /index.xml /index.xml",
        "Redirect 301 /index.rdf /index.xml",
        "Redirect 301 /atom.xml /index.xml",
        "Redirect 301 /archive.html /archives/",
        "Redirect 301 /categories.html /categories/",
        "",
        "# Category & walk archives",
    ]
    seen_redirects = set()
    for cid, old_u in sorted(old_cat_urls.items(), key=lambda kv: kv[1]):
        if cid not in cats or not old_u or old_u in seen_redirects:
            continue
        c = cats[cid]
        base = c["basename"]
        if base in HILLS_REDIRECT_MAP:
            target = HILLS_REDIRECT_MAP[base]
        elif cid == COASTWALK_CAT_ID or c["parent"] in WALK_PARENT_IDS:
            target = f"/walks/{slugify(c['label'])}/"
        else:
            target = f"/categories/{slugify(c['label'])}/"
        htaccess_lines.append(f"Redirect 301 {old_u} {target}")
        seen_redirects.add(old_u)

    htaccess_lines.append("")
    htaccess_lines.append("# Individual entry archives")
    for eid, urls in sorted(old_entry_urls.items()):
        if eid not in entry_meta or entry_meta[eid]["status"] != 2:
            continue
        target = entry_meta[eid]["url"]
        for old_u in urls:
            if old_u and old_u != target and old_u not in seen_redirects:
                htaccess_lines.append(f"Redirect 301 {old_u} {target}")
                seen_redirects.add(old_u)

    (out_root / "static").mkdir(parents=True, exist_ok=True)
    (out_root / "static" / ".htaccess").write_text("\n".join(htaccess_lines) + "\n", encoding="utf-8")

    # 10. Write conversion report
    report = [
        "# MT -> Hugo Conversion Report",
        "",
        f"- **Entries converted:** {len(prepared)}",
        f"- **301 redirects generated:** {len(seen_redirects)}",
        f"- **Malformed pabWalk fixes applied:** {len(fixes)}",
        f"- **Warnings:** {len(warnings)}",
        f"- **Unrecognised MT tags:** {dict(unrecognised_tags) or 'None'}",
    ]
    if site_dir:
        report.append(f"- **Images bundled:** {bundled_images} (shared: {len(shared_images)}, missing: {missing_images})")
    if fixes:
        report.append("\n## Malformed pabWalk Fixes")
        report.extend(f"- {f}" for f in fixes)
    if warnings:
        report.append("\n## Warnings (first 50)")
        report.extend(f"- {w}" for w in warnings[:50])

    rep_path = out_root / "tools" / "mt2hugo" / "conversion_report.md"
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    rep_path.write_text("\n".join(report) + "\n", encoding="utf-8")

    print(f"Done! {len(prepared)} entries written, {len(seen_redirects)} redirects, {len(fixes)} pabWalk fixes, {len(warnings)} warnings.")
    print(f"Report: {rep_path}")


if __name__ == "__main__":
    main()
