#!/usr/bin/env python3
"""Decide whether a scheduled GitHub Actions build needs to run.

Uses only the Python standard library so it can run in a few seconds before
installing Python dependencies or Hugo.

A build is needed when any of the following is true:
  1. --live-paths was not provided or is empty (e.g. first deploy, or no deploy key).
  2. Any published, non-draft post in content/posts/ has a publish date <= now
     and its expected HTML path is missing from --live-paths.
  3. The current UTC hour matches --daily-hour (default 6, so daily maintenance
     and upstream version checks still run once per day).

Writes `should_build=true|false` and `reason=...` to $GITHUB_OUTPUT (or
--github-output) when set, and prints a human-readable summary to stdout.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

FM_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")
TRUTHY = {"true", "yes", "on", "1"}


def hugo_urlize(segment: str) -> str:
    """Approximate Hugo's path URLization (removePathAccents + spaces -> hyphens)."""
    s = unicodedata.normalize("NFKD", segment).encode("ascii", "ignore").decode("ascii")
    s = s.strip().lower()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"[^a-z0-9._~-]+", "", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s


def parse_front_matter_scalars(md_path: Path) -> Dict[str, str]:
    """Extract top-level scalar key/value pairs from YAML front matter (stdlib only)."""
    try:
        text = md_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: Dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        # Ignore indented lines (nested YAML blocks/lists) and comments
        if not line or line[0].isspace() or line.lstrip().startswith("#"):
            continue
        m = FM_KEY_RE.match(line)
        if not m:
            continue
        key = m.group(1).strip().lower()
        val = m.group(2).strip()
        if not val:
            continue
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1].strip()
        else:
            # Strip trailing inline comment when unquoted
            val = re.sub(r"\s+#.*$", "", val).strip()
        out[key] = val
    return out


def parse_iso_utc(raw: str) -> Optional[datetime]:
    """Parse an ISO-8601 date or datetime string into a timezone-aware UTC datetime."""
    if not raw:
        return None
    s = raw.strip()
    # Date-only (YYYY-MM-DD)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def expected_live_path(fm: Dict[str, str], md_path: Path) -> Optional[str]:
    """Compute the expected relative HTML path on the live branch."""
    custom_url = fm.get("url", "").strip()
    if custom_url:
        p = custom_url.strip("/")
        if not p:
            return "index.html"
        return p if p.endswith(".html") else f"{p}/index.html"
    date_str = fm.get("date", "")
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", date_str)
    if not m:
        return None
    year, month, day = m.group(1), m.group(2), m.group(3)
    raw_slug = (fm.get("slug") or md_path.parent.name).strip("/")
    slug = hugo_urlize(raw_slug) or raw_slug.lower()
    return f"{year}/{month}/{day}/{slug}/index.html"


def check_posts(
    root: Path,
    live_paths: Optional[Set[str]],
    now: datetime,
    daily_hour: int,
) -> Tuple[bool, str, List[str], Optional[Tuple[datetime, str]]]:
    posts_dir = root / "content" / "posts"
    due_missing: List[str] = []
    next_future: Optional[Tuple[datetime, str]] = None

    if posts_dir.exists():
        for md in sorted(posts_dir.rglob("index.md")):
            fm = parse_front_matter_scalars(md)
            if not fm:
                continue
            if fm.get("draft", "").lower() in TRUTHY:
                continue
            if fm.get("unpublished", "").lower() in TRUTHY:
                continue
            pub_raw = fm.get("publishdate") or fm.get("date") or ""
            pub_dt = parse_iso_utc(pub_raw)
            if pub_dt is None:
                continue
            rel_src = str(md.parent.relative_to(root / "content"))
            if pub_dt > now:
                if next_future is None or pub_dt < next_future[0]:
                    next_future = (pub_dt, rel_src)
                continue
            if live_paths is not None:
                exp = expected_live_path(fm, md)
                if exp and exp.lower() not in live_paths:
                    due_missing.append(f"{rel_src} ({exp})")

    if live_paths is None:
        return True, "Live branch file list unavailable; running full build.", due_missing, next_future
    if due_missing:
        return True, f"{len(due_missing)} newly due post(s) missing from live branch.", due_missing, next_future
    if daily_hour >= 0 and now.hour == daily_hour:
        return True, f"Daily scheduled rebuild ({daily_hour:02d}:xx UTC).", due_missing, next_future
    return False, "No newly due posts; skipping build.", due_missing, next_future


def main() -> int:
    ap = argparse.ArgumentParser(description="Check whether a scheduled build is needed.")
    ap.add_argument("--root", type=Path, default=Path("."), help="Content repository root")
    ap.add_argument("--live-paths", type=Path, default=None, help="File listing paths currently on the live branch")
    ap.add_argument("--daily-hour", type=int, default=6, help="UTC hour (0-23) to always run a daily build (-1 to disable)")
    ap.add_argument("--now", type=str, default=None, help="Override current UTC time (ISO-8601, for testing)")
    ap.add_argument("--github-output", type=Path, default=None, help="Path to GITHUB_OUTPUT file")
    args = ap.parse_args()

    now = parse_iso_utc(args.now) if args.now else datetime.now(timezone.utc)
    if now is None:
        print(f"Invalid --now value: {args.now}", file=sys.stderr)
        return 2

    live_paths: Optional[Set[str]] = None
    if args.live_paths and args.live_paths.exists():
        lines = [ln.strip().lower() for ln in args.live_paths.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if lines:
            live_paths = set(lines)

    should_build, reason, due_missing, next_future = check_posts(args.root, live_paths, now, args.daily_hour)

    print(f"[check_scheduled] UTC now: {now.strftime('%Y-%m-%dT%H:%M:%SZ')}")
    print(f"[check_scheduled] should_build={'true' if should_build else 'false'} — {reason}")
    for item in due_missing[:20]:
        print(f"  + due & not yet live: {item}")
    if len(due_missing) > 20:
        print(f"  ... and {len(due_missing) - 20} more")
    if next_future:
        nf_dt, nf_path = next_future
        print(f"[check_scheduled] Next future post: {nf_path} at {nf_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}")

    gh_out = args.github_output or (Path(os.environ["GITHUB_OUTPUT"]) if os.environ.get("GITHUB_OUTPUT") else None)
    if gh_out:
        with gh_out.open("a", encoding="utf-8") as f:
            f.write(f"should_build={'true' if should_build else 'false'}\n")
            f.write(f"reason={reason}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
