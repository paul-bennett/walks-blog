"""Shared test helpers and synthetic fixture builders for walks-blog."""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def make_gpx(
    segments: Sequence[Sequence[Tuple[float, float, Optional[float], Optional[str]]]],
    name: str = "Test Track",
) -> str:
    """Build a minimal valid GPX 1.1 document from one or more point segments."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="walks-blog-tests" xmlns="http://www.topografix.com/GPX/1/1">',
        f"  <trk><name>{name}</name>",
    ]
    for seg in segments:
        lines.append("    <trkseg>")
        for pt in seg:
            lat, lon = pt[0], pt[1]
            ele = pt[2] if len(pt) > 2 else None
            ts = pt[3] if len(pt) > 3 else None
            parts = [f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">']
            if ele is not None:
                parts.append(f"<ele>{ele:.1f}</ele>")
            if ts is not None:
                parts.append(f"<time>{ts}</time>")
            parts.append("</trkpt>")
            lines.append("".join(parts))
        lines.append("    </trkseg>")
    lines.extend(["  </trk>", "</gpx>", ""])
    return "\n".join(lines)


def _deg_to_dms_rationals(val: float) -> Tuple[Tuple[int, int], Tuple[int, int], Tuple[int, int]]:
    aval = abs(val)
    deg = int(aval)
    rem = (aval - deg) * 60.0
    mins = int(rem)
    secs = int(round((rem - mins) * 60.0 * 1000))
    return (deg, 1), (mins, 1), (secs, 1000)


def make_jpeg_with_gps(lat: float, lon: float) -> bytes:
    """Create a tiny valid JPEG containing a little-endian EXIF TIFF GPSInfo IFD."""
    lat_ref = b"N\x00\x00\x00" if lat >= 0 else b"S\x00\x00\x00"
    lon_ref = b"E\x00\x00\x00" if lon >= 0 else b"W\x00\x00\x00"
    lat_dms = _deg_to_dms_rationals(lat)
    lon_dms = _deg_to_dms_rationals(lon)

    # TIFF layout (little-endian):
    #   0..7:   Header ("II", 42, ifd0_off=8)
    #   8..25:  IFD0 (1 entry: tag 0x8825 GPSInfo -> gps_ifd_off=26) + next=0
    #   26..79: GPS IFD (4 entries: LatRef, Lat, LonRef, Lon) + next=0
    #   80..103: Lat 3x RATIONAL (24 bytes)
    #   104..127: Lon 3x RATIONAL (24 bytes)
    gps_ifd_off = 26
    lat_val_off = 80
    lon_val_off = 104

    tiff = bytearray()
    tiff += b"II" + struct.pack("<HI", 42, 8)
    # IFD0: 1 entry (GPSInfo = 0x8825, LONG=4, count=1, offset=gps_ifd_off)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHII", 0x8825, 4, 1, gps_ifd_off)
    tiff += struct.pack("<I", 0)
    assert len(tiff) == gps_ifd_off

    # GPS IFD: 4 entries
    tiff += struct.pack("<H", 4)
    tiff += struct.pack("<HHI", 1, 2, 2) + lat_ref  # GPSLatitudeRef (ASCII, 2 bytes inline)
    tiff += struct.pack("<HHII", 2, 5, 3, lat_val_off)  # GPSLatitude (3x RATIONAL)
    tiff += struct.pack("<HHI", 3, 2, 2) + lon_ref  # GPSLongitudeRef
    tiff += struct.pack("<HHII", 4, 5, 3, lon_val_off)  # GPSLongitude (3x RATIONAL)
    tiff += struct.pack("<I", 0)
    assert len(tiff) == lat_val_off

    for num, den in lat_dms:
        tiff += struct.pack("<II", num, den)
    assert len(tiff) == lon_val_off
    for num, den in lon_dms:
        tiff += struct.pack("<II", num, den)

    app1_payload = b"Exif\x00\x00" + bytes(tiff)
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload

    # Minimal 1x1 JPEG body (SOI + APP1 + minimal SOF0/SOS/EOI)
    minimal_body = (
        b"\xff\xdb\x00\x43\x00" + bytes([16] * 64)
        + b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
        + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00"
        + b"\xff\xd9"
    )
    return b"\xff\xd8" + app1 + minimal_body


# A real, decodable 1000x600 baseline JPEG (flat colour), zlib-compressed + base64.
# Hugo can process this one (unlike the minimal 1x1 stubs above), so it exercises
# the responsive WebP srcset path of the render-image hook.
_REAL_JPEG_1000x600_Z = (
    "eNr7f+P/AwYBLzdPNwZGRgYGRiBk+H+bwZlBQ0ZOWU5SQ1lRWVdbw8AmxdHG3NymOiLWM2Viw8xp/Q09XQu2PDu8"
    "YNWttV09J/6fvvXu6////2cfBBK//j/7+/8HyBBGbV1dG1ObMkfHsh9Le5b+IBn8P8AgyMEUwfyCmVGJgUmQkVmQ"
    "8f8RBlGwU1EASFhEAF2UAaSYEUMxM0ixIKbiWww8zIxAa5gFGewZGrRmMIyCUTAKRsEoGAWjYBSMglEwCkbBKBg5"
    "wP7/TQBYIXMB"
)


def make_real_jpeg_with_gps(lat: float, lon: float) -> bytes:
    """Create a decodable 1000x600 JPEG carrying an EXIF APP1 GPSInfo block."""
    import base64

    base = zlib.decompress(base64.b64decode(_REAL_JPEG_1000x600_Z))
    stub = make_jpeg_with_gps(lat, lon)
    app1_len = struct.unpack(">H", stub[4:6])[0]
    app1 = stub[2 : 4 + app1_len]
    assert base[:2] == b"\xff\xd8"
    return b"\xff\xd8" + app1 + base[2:]


def make_png_with_exif() -> bytes:
    """Create a tiny valid 1x1 PNG containing an eXIf chunk."""
    return make_png_with_gps(56.812345, -5.123456)


def make_png_with_gps(lat: float, lon: float) -> bytes:
    """Create a tiny valid 1x1 PNG containing an eXIf chunk with a TIFF GPSInfo IFD."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    # Extract the TIFF bytes from make_jpeg_with_gps (skip SOI + APP1 header + "Exif\0\0")
    jpg = make_jpeg_with_gps(lat, lon)
    app1_len = struct.unpack(">H", jpg[4:6])[0]
    tiff = jpg[6 + 6 : 4 + app1_len]

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    exif = _chunk(b"eXIf", tiff)
    idat = _chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
    iend = _chunk(b"IEND", b"")
    return sig + ihdr + exif + idat + iend


def run_prebuild(site_root: Path, *extra_args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / "prebuild.py"), "--root", str(site_root), *extra_args],
        capture_output=True,
        text=True,
        check=False,
    )


def run_hugo(site_root: Path, dest: Path, *extra_args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "hugo",
            "--source",
            str(site_root),
            "--themesDir",
            str(REPO_ROOT.parent),
            "--minify",
            "--gc",
            "--destination",
            str(dest),
            *extra_args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def run_postbuild(site_root: Path, public_dir: Path, *extra_args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / "postbuild.py"), "--root", str(site_root), str(public_dir), *extra_args],
        capture_output=True,
        text=True,
        check=False,
    )


def create_rich_site(base_dir: Path) -> Path:
    """Create a clean, feature-rich Hugo site under base_dir for integration and browser tests."""
    site = base_dir / "site"
    if site.exists():
        shutil.rmtree(site)
    shutil.copytree(REPO_ROOT / "exampleSite", site)

    # Remove example posts so we control exact test data
    shutil.rmtree(site / "content" / "posts")
    (site / "content" / "posts").mkdir(parents=True)

    # Staging overlay config
    (site / "config" / "staging").mkdir(parents=True, exist_ok=True)
    (site / "config" / "staging" / "hugo.toml").write_text(
        "buildDrafts = true\nbuildFuture = true\n\n[params]\n  staging = true\n",
        encoding="utf-8",
    )

    # Enrich hugo.toml with authorColors, prelaunch, and lint params
    cfg = (site / "hugo.toml").read_text(encoding="utf-8")
    cfg += """
[params.authorColors]
  alex = "#f6f8f4"
  sam = "#f5f4f8"

[params.prelaunch]
  host = "preview.example.org"
  url = "https://example.org/"
  text = "Preview banner"

[params.lint]
  legacyHosts = ["old.example.org"]
  maxImageMB = 0.02
"""
    (site / "hugo.toml").write_text(cfg, encoding="utf-8")

    # Taxonomy tree with hierarchical categories, chaining, colors, and priorities
    (site / "data" / "taxonomy_tree.yaml").write_text(
        """categories:
  - name: Walks
    children:
      - name: Example Coast Path
        chained: true
        completed: false
        color: "#7b2cbf"
        color_priority: 100
      - name: Hill Walks
        color: "#d97706"
        color_priority: 20
        children:
          - name: Munros
  - name: General
""",
        encoding="utf-8",
    )

    # Minimal DoBIH CSV with 2 hills
    (site / "data" / "dobih").mkdir(parents=True, exist_ok=True)
    (site / "data" / "dobih" / "VERSION").write_text("18.6\n", encoding="utf-8")
    (site / "data" / "dobih" / "hillcsv.csv").write_text(
        "Number,Name,Metres,Feet,Grid ref,Latitude,Longitude,Classification,Country,Region\n"
        '1001,Ben Example,950.0,3117,NN123456,56.805000,-5.100000,"M,Ma",S,Lochaber\n'
        '1002,Meall Near,880.0,2887,NN124456,56.805500,-5.099200,"C,Ma",S,Lochaber\n',
        encoding="utf-8",
    )
    (site / "data" / "hill_lists.yaml").write_text(
        "lists:\n"
        "  - code: M\n    name: Munros\n    slug: munros\n"
        "  - code: C\n    name: Corbetts\n    slug: corbetts\n"
        "  - code: Ma\n    name: Marilyns\n    slug: marilyns\n",
        encoding="utf-8",
    )

    # Exclusion zone near (56.8000, -5.1000)
    (site / "data" / "location_exclusions.yaml").write_text(
        """default_strip_radius_m: 250
default_warn_radius_m: 1000
track_policy: trim
zones:
  - label: "Home Zone"
    lat: 56.8000
    lon: -5.1000
    strip_radius_m: 250
    warn_radius_m: 1000
    track_policy: trim
""",
        encoding="utf-8",
    )

    # Post 1 (2025): Coast Path stage 1 + Munros (tests color_priority, hill summit match, ferry gap, EXIF strip + warn)
    p1 = site / "content" / "posts" / "2025" / "05" / "01" / "harbour-to-summit"
    p1.mkdir(parents=True)
    seg1 = [
        (56.8000 + i * 0.0005, -5.1000, 100.0 + i * 85.0, f"2025-05-01T09:{i:02d}:00Z")
        for i in range(11)
    ]  # passes right through Home Zone at start and Ben Example (56.8050, -5.1000, 950m) at i=10!
    seg2 = [
        (56.8200 + i * 0.0005, -5.1000, 50.0 + i * 15.0, f"2025-05-01T11:{i:02d}:00Z")
        for i in range(10)
    ]  # ~1.6 km ferry gap across water between seg1 and seg2
    (p1 / "track.gpx").write_text(make_gpx([seg1, seg2], name="Harbour to Summit"), encoding="utf-8")
    (p1 / "home-photo.jpg").write_bytes(make_jpeg_with_gps(56.8001, -5.1000))  # inside 250m strip radius
    (p1 / "warn-photo.jpg").write_bytes(make_jpeg_with_gps(56.8050, -5.1000))  # ~556m -> inside 1000m warn radius
    (p1 / "safe-photo.jpg").write_bytes(make_jpeg_with_gps(56.8220, -5.1000))  # outside warn radius
    (p1 / "index.md").write_text(
        """---
title: "Harbour Town → Summit Point"
slug: "harbour-to-summit"
subtitle: "Coastal climb and ferry crossing"
date: 2025-05-01T10:00:00Z
author: "Alex"
categories: ["Example Coast Path", "Munros"]
distance_mi: 2.0
ascent_m: 985
moving_duration: "1:30"
elapsed_duration: "2:15"
ferries:
  - name: "Sound Ferry"
    gap: 1
---

A fine coastal walk with a ferry crossing.

{{< gallery >}}
![Morning view from the harbour](home-photo.jpg)
![View from Ben Example summit](warn-photo.jpg)
![Landing at the far shore](safe-photo.jpg)
{{< /gallery >}}
""",
        encoding="utf-8",
    )

    # Post 2 (2026): Coast Path stage 2 (tests chaining, year pills across 2025 & 2026, author color Sam, missing-subtitle warning for lint UI)
    p2 = site / "content" / "posts" / "2026" / "06" / "10" / "summit-to-cove"
    p2.mkdir(parents=True)
    seg_p2 = [
        (56.8245 + i * 0.0008, -5.1000, 180.0 + i * 20.0, f"2026-06-10T10:{i:02d}:00Z")
        for i in range(12)
    ]
    (p2 / "stage2.gpx").write_text(make_gpx([seg_p2], name="Summit to Cove"), encoding="utf-8")
    # Real decodable photo (outside all exclusion zones, so the original keeps GPS)
    (p2 / "cliff-view.jpg").write_bytes(make_real_jpeg_with_gps(56.8300, -5.1000))
    (p2 / "index.md").write_text(
        """---
title: "Summit Point → Cove Bay"
slug: "summit-to-cove"
date: 2026-06-10T10:00:00Z
author: "Sam"
categories: ["Example Coast Path"]
distance_mi: 1.0
ascent_m: 220
duration: "0:45"
---

Second stage along the cliffs.

![Looking back along the cliffs](cliff-view.jpg "Cliff view")
""",
        encoding="utf-8",
    )

    # Post 3: Draft post (should appear ONLY in staging, never in live)
    p3 = site / "content" / "posts" / "2026" / "07" / "01" / "draft-walk"
    p3.mkdir(parents=True)
    (p3 / "index.md").write_text(
        """---
title: "Secret Draft Walk"
slug: "draft-walk"
subtitle: "Not yet published"
date: 2026-07-01T10:00:00Z
draft: true
categories: ["General"]
---

Draft body.
""",
        encoding="utf-8",
    )

    return site


@pytest.fixture(scope="session")
def built_sites(tmp_path_factory):
    """Build both live and staging outputs of the rich fixture site once per session."""
    base = tmp_path_factory.mktemp("walks_blog_e2e")
    site = create_rich_site(base)

    # 1. Live build
    live_out = base / "public-live"
    r_pre_live = run_prebuild(site)
    assert r_pre_live.returncode == 0, f"Live prebuild failed:\n{r_pre_live.stderr}"
    r_hugo_live = run_hugo(site, live_out)
    assert r_hugo_live.returncode == 0, f"Live hugo failed:\n{r_hugo_live.stderr}"
    r_post_live = run_postbuild(site, live_out, "--no-search")
    assert r_post_live.returncode == 0, f"Live postbuild failed:\n{r_post_live.stderr}"

    # 2. Staging build (copy site so live & staging generated dirs don't interfere)
    staging_site = base / "site-staging"
    shutil.copytree(site, staging_site)
    staging_out = base / "public-staging"
    r_pre_stg = run_prebuild(staging_site, "--staging")
    assert r_pre_stg.returncode == 0, f"Staging prebuild failed:\n{r_pre_stg.stderr}"
    r_hugo_stg = run_hugo(
        staging_site,
        staging_out,
        "--config",
        f"{staging_site / 'hugo.toml'},{staging_site / 'config' / 'staging' / 'hugo.toml'}",
    )
    assert r_hugo_stg.returncode == 0, f"Staging hugo failed:\n{r_hugo_stg.stderr}"
    r_post_stg = run_postbuild(staging_site, staging_out, "--no-search")
    assert r_post_stg.returncode == 0, f"Staging postbuild failed:\n{r_post_stg.stderr}"

    return {
        "base": base,
        "live_site": site,
        "live_out": live_out,
        "staging_site": staging_site,
        "staging_out": staging_out,
    }
