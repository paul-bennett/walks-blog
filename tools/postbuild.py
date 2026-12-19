#!/usr/bin/env python3
"""
Post-build step for walks-blog.

1. Reads data/generated/strip_location.json (emitted by tools/prebuild.py) and
   losslessly strips EXIF/XMP GPS location metadata from all listed photographs
   in the built output directory (e.g. public-live or public-staging).
2. Builds the static client-side Pagefind search index into <public_dir>/pagefind/
   when `pagefind` (or `python3 -m pagefind` via `pip install "pagefind[bin]"`)
   is available, unless --no-search is passed.

Usage:
    python3 tools/postbuild.py [--root .] [--no-search] <public_dir>
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from exif_gps import strip_image_gps_file


def run_pagefind(public_dir: Path) -> None:
    """Build static Pagefind search index into <public_dir>/pagefind/ if available."""
    pf_bin = shutil.which("pagefind")
    if pf_bin:
        cmd = [pf_bin, "--site", str(public_dir), "--quiet"]
    else:
        # Try python3 -m pagefind (installed via `pip install "pagefind[bin]"`)
        probe = subprocess.run(
            [sys.executable, "-m", "pagefind", "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if probe.returncode != 0:
            print("Postbuild search: pagefind not installed (skipping /pagefind/ index; install with: pip install \"pagefind[bin]\").")
            return
        cmd = [sys.executable, "-m", "pagefind", "--site", str(public_dir), "--quiet"]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip()
        raise SystemExit(f"Pagefind indexing failed ({res.returncode}): {msg}")
    print(f"Postbuild search ({public_dir.name}): built Pagefind index in {public_dir.name}/pagefind/.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Strip EXIF GPS metadata and build Pagefind search index.")
    ap.add_argument("public_dir", type=Path, help="Hugo output directory (e.g. public-live)")
    ap.add_argument("--root", type=Path, default=Path("."), help="Hugo site root (default: current directory)")
    ap.add_argument("--no-search", action="store_true", help="Skip building the Pagefind search index")
    args = ap.parse_args()

    root = args.root.resolve()
    public_dir = args.public_dir.resolve()

    manifest_path = root / "data" / "generated" / "strip_location.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        rel_paths = manifest.get("images") or []
        stripped = 0
        checked = 0
        unsupported = 0
        for rel in rel_paths:
            target = (public_dir / rel.lstrip("/")).resolve()
            if not target.is_relative_to(public_dir) or not target.is_file():
                continue
            if target.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                unsupported += 1
                print(
                    f"Postbuild privacy warning ({public_dir.name}): cannot strip metadata from "
                    f"unsupported image format {rel} (only JPEG/PNG are stripped)."
                )
                continue
            checked += 1
            if strip_image_gps_file(target):
                stripped += 1
        print(f"Postbuild privacy check ({public_dir.name}): checked {checked} image(s), stripped GPS from {stripped}.")

    if not args.no_search:
        run_pagefind(public_dir)


if __name__ == "__main__":
    main()
