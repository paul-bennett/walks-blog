#!/usr/bin/env python3
"""
Post-build step for walks-blog.

Reads data/generated/strip_location.json (emitted by tools/prebuild.py) and
losslessly strips EXIF/XMP GPS location metadata from all listed photographs
in the built output directory (e.g. public-live or public-staging).

Usage:
    python3 tools/postbuild.py [--root .] <public_dir>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from exif_gps import strip_image_gps_file


def main() -> None:
    ap = argparse.ArgumentParser(description="Strip EXIF GPS metadata from privacy-flagged built images.")
    ap.add_argument("public_dir", type=Path, help="Hugo output directory (e.g. public-live)")
    ap.add_argument("--root", type=Path, default=Path("."), help="Hugo site root (default: current directory)")
    args = ap.parse_args()

    root = args.root.resolve()
    manifest_path = root / "data" / "generated" / "strip_location.json"
    if not manifest_path.exists():
        return

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    rel_paths = manifest.get("images") or []
    public_dir = args.public_dir.resolve()

    stripped = 0
    checked = 0
    for rel in rel_paths:
        target = public_dir / rel.lstrip("/")
        if not target.is_file():
            continue
        checked += 1
        if strip_image_gps_file(target):
            stripped += 1

    print(f"Postbuild privacy check ({public_dir.name}): checked {checked} image(s), stripped GPS from {stripped}.")


if __name__ == "__main__":
    main()
