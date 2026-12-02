#!/usr/bin/env python3
"""
Upgrade the pinned Database of British and Irish Hills (DoBIH) CSV release.

Usage:
    python3 tools/dobih-upgrade.py --csv ~/Downloads/hbdownload.csv [--version 18.6] [--import-climbed] [--dry-run]

Supports both official DoBIH CSV headers (Number, Name, ...) and hill-bagging.co.uk
export headers (hillnumber, hillname, ..., climbed). Compares the incoming CSV
against data/dobih/hillcsv.csv and reports any changes affecting hills you have
already bagged (reclassified, deleted, renamed, or moved > 25m).
"""

import argparse
import csv
import datetime
import math
import re
import shutil
from pathlib import Path
from typing import Dict, List, Set, Tuple

import yaml

EARTH_R_M = 6371000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_M * math.asin(min(1.0, math.sqrt(a)))


def parse_climbed_date(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    # DD/MM/YYYY -> YYYY-MM-DD
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return raw


def load_csv(path: Path) -> Tuple[Dict[int, Dict], List[Dict]]:
    """Load DoBIH or hill-bagging.co.uk CSV. Returns (hills_by_id, climbed_rows)."""
    out: Dict[int, Dict] = {}
    climbed_rows: List[Dict] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw_row in reader:
            row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}
            num_str = row.get("number") or row.get("hillnumber") or row.get("hill number")
            if not num_str:
                continue
            try:
                hid = int(num_str)
                metres = float(row.get("metres") or 0)
                lat = float(row.get("latitude") or 0)
                lon = float(row.get("longitude") or 0)
            except ValueError:
                continue
            name = row.get("name") or row.get("hillname") or ""
            classes = {c.strip() for c in (row.get("classification") or "").split(",") if c.strip()}
            # Also include any 0/1 classification flag columns from original header casing
            for orig_k, orig_v in raw_row.items():
                if not orig_k:
                    continue
                k_clean = orig_k.strip()
                if k_clean.lower() not in {
                    "number", "hillnumber", "hill number", "name", "hillname", "region", "section", "area",
                    "parent", "classification", "metres", "feet", "gridref", "grid ref", "gridref10",
                    "colgridref", "colheight", "drop", "feature", "observations", "survey", "revision",
                    "comments", "map50", "map25", "xcoord", "ycoord", "latitude", "longitude", "country",
                    "climbed", "tumponly",
                } and str(orig_v).strip() == "1":
                    classes.add(k_clean)
            out[hid] = {
                "name": name,
                "metres": metres,
                "lat": lat,
                "lon": lon,
                "classes": sorted(classes),
            }
            climbed_raw = row.get("climbed") or ""
            if climbed_raw:
                climbed_rows.append({
                    "dobih": hid,
                    "date": parse_climbed_date(climbed_raw),
                    "note": f"Imported from hill-bagging.co.uk ({name})",
                })
    return out, climbed_rows


def collect_bagged_ids(root: Path) -> Set[int]:
    ids: Set[int] = set()
    extra = root / "data" / "ascents_extra.yaml"
    if extra.exists():
        data = yaml.safe_load(extra.read_text(encoding="utf-8")) or {}
        for a in data.get("ascents") or []:
            if "dobih" in a:
                ids.add(int(a["dobih"]))
    for md in (root / "content" / "posts").rglob("index.md"):
        text = md.read_text(encoding="utf-8")
        if text.startswith("---\n"):
            end = text.find("\n---\n", 4)
            if end != -1:
                fm = yaml.safe_load(text[4:end]) or {}
                for h in fm.get("hills") or []:
                    ids.add(int(h))
    return ids


def main():
    ap = argparse.ArgumentParser(description="Upgrade pinned DoBIH CSV and diff bagged hills.")
    ap.add_argument("--csv", required=True, help="Path to DoBIH hillcsv.csv or hill-bagging.co.uk hbdownload.csv")
    ap.add_argument("--version", default=None, help="Optional DoBIH version label (e.g. 18.6; defaults to today's date)")
    ap.add_argument("--import-climbed", action="store_true", help="Also import any 'climbed' column dates into data/ascents_extra.yaml")
    ap.add_argument("--root", default=".", help="Hugo repo root")
    ap.add_argument("--dry-run", action="store_true", help="Report changes without modifying files")
    args = ap.parse_args()

    version = args.version or datetime.date.today().isoformat()
    root = Path(args.root).resolve()
    dest_dir = root / "data" / "dobih"
    dest_csv = dest_dir / "hillcsv.csv"
    new_data, climbed_rows = load_csv(Path(args.csv))
    bagged = collect_bagged_ids(root)

    print(f"Incoming DoBIH ({version}): {len(new_data)} hills. Bagged hills in repo: {len(bagged)}.")
    if climbed_rows:
        print(f"CSV also contains {len(climbed_rows)} climbed hills (pass --import-climbed to add them to data/ascents_extra.yaml).")

    if dest_csv.exists():
        old_data, _ = load_csv(dest_csv)
        changes = []
        for hid in sorted(bagged):
            o = old_data.get(hid)
            n = new_data.get(hid)
            if o and not n:
                changes.append(f"DELETED #{hid} ({o['name']})")
            elif o and n:
                if o["name"] != n["name"]:
                    changes.append(f"RENAMED #{hid}: {o['name']} -> {n['name']}")
                if o["classes"] != n["classes"]:
                    changes.append(f"RECLASSIFIED #{hid} ({n['name']}): {o['classes']} -> {n['classes']}")
                dist = haversine_m(o["lat"], o["lon"], n["lat"], n["lon"])
                if dist > 25.0:
                    changes.append(f"MOVED #{hid} ({n['name']}): {dist:.1f} m")
        if changes:
            print("Changes affecting bagged hills:")
            for c in changes:
                print("  -", c)
        else:
            print("No changes affecting bagged hills.")

    if not args.dry_run:
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(args.csv, dest_csv)
        (dest_dir / "VERSION").write_text(f"{version}\n", encoding="utf-8")
        print(f"Installed DoBIH ({version}) -> {dest_csv}")

        if args.import_climbed and climbed_rows:
            extra_path = root / "data" / "ascents_extra.yaml"
            existing = yaml.safe_load(extra_path.read_text(encoding="utf-8")) if extra_path.exists() else {}
            ascents = list((existing or {}).get("ascents") or [])
            seen = {(int(a["dobih"]), str(a.get("date") or "")) for a in ascents if "dobih" in a}
            added = 0
            for c in climbed_rows:
                key = (c["dobih"], c["date"])
                if key not in seen:
                    ascents.append(c)
                    seen.add(key)
                    added += 1
            extra_path.write_text(yaml.safe_dump({"ascents": ascents}, sort_keys=False, allow_unicode=True), encoding="utf-8")
            print(f"Imported {added} new climbed hills into {extra_path} (total extra ascents: {len(ascents)}).")


if __name__ == "__main__":
    main()
