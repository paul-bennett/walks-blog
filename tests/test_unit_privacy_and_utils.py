"""Layer 1 unit tests: EXIF/XMP GPS privacy stripping, scheduled-post checker, and offline ferry finder."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import check_scheduled
import exif_gps
import find_ferries
from conftest import make_gpx, make_jpeg_with_gps, make_png_with_exif


def test_jpeg_exif_gps_extract_and_strip(tmp_path: Path):
    lat_in, lon_in = 56.812345, -5.123456
    jpg_bytes = make_jpeg_with_gps(lat_in, lon_in)
    extracted = exif_gps.extract_jpeg_gps(jpg_bytes)
    assert extracted is not None
    assert abs(extracted[0] - lat_in) < 1e-4
    assert abs(extracted[1] - lon_in) < 1e-4

    stripped, changed = exif_gps.strip_jpeg_gps(jpg_bytes)
    assert changed is True
    assert exif_gps.extract_jpeg_gps(stripped) is None

    # Stripping an already-clean JPEG is a no-op
    p = tmp_path / "photo.jpg"
    p.write_bytes(jpg_bytes)
    assert exif_gps.strip_image_gps_file(p) is True
    assert exif_gps.extract_jpeg_gps(p) is None


def test_png_exif_chunk_strip(tmp_path: Path):
    lat_in, lon_in = 56.812345, -5.123456
    png_bytes = make_png_with_exif()
    assert b"eXIf" in png_bytes
    extracted = exif_gps.extract_png_gps(png_bytes)
    assert extracted is not None
    assert abs(extracted[0] - lat_in) < 1e-4
    assert abs(extracted[1] - lon_in) < 1e-4

    stripped, changed = exif_gps.strip_png_exif(png_bytes)
    assert changed is True
    assert b"eXIf" not in stripped
    assert exif_gps.extract_png_gps(stripped) is None

    p = tmp_path / "photo.png"
    p.write_bytes(png_bytes)
    assert exif_gps.extract_image_gps(p) is not None
    assert exif_gps.strip_image_gps_file(p) is True
    assert b"eXIf" not in p.read_bytes()
    assert exif_gps.extract_image_gps(p) is None


def test_postbuild_rejects_path_traversal(tmp_path: Path):
    import json
    from conftest import run_postbuild

    root = tmp_path / "site"
    (root / "data" / "generated").mkdir(parents=True)
    pub = tmp_path / "public"
    pub.mkdir()

    outside = tmp_path / "outside.jpg"
    outside.write_bytes(make_jpeg_with_gps(56.8, -5.1))
    (root / "data" / "generated" / "strip_location.json").write_text(
        json.dumps({"images": ["../outside.jpg"]}), encoding="utf-8"
    )
    res = run_postbuild(root, pub, "--no-search")
    assert res.returncode == 0, res.stderr
    # File outside public_dir must NEVER be modified
    assert exif_gps.extract_jpeg_gps(outside) is not None


def test_strip_jpeg_xmp_location_tags():
    import struct

    xmp = (
        b"http://ns.adobe.com/xap/1.0/\x00"
        b'<x:xmpmeta><rdf:RDF><rdf:Description photoshop:City="Glasgow" Iptc4xmpCore:Location="Home St">'
        b"<photoshop:Country>Scotland</photoshop:Country>"
        b"<dc:title>Keep Me</dc:title>"
        b"</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    app1 = b"\xff\xe1" + struct.pack(">H", len(xmp) + 2) + xmp
    jpg = b"\xff\xd8" + app1 + b"\xff\xd9"
    cleaned, changed = exif_gps.strip_jpeg_gps(jpg)
    assert changed is True
    assert b"Glasgow" not in cleaned
    assert b"Home St" not in cleaned
    assert b"Scotland" not in cleaned
    assert b"Keep Me" in cleaned


def test_postbuild_warns_on_unsupported_strip_format(tmp_path: Path):
    import json
    from conftest import run_postbuild

    root = tmp_path / "site"
    (root / "data" / "generated").mkdir(parents=True)
    pub = tmp_path / "public"
    (pub / "2025" / "05" / "01" / "walk").mkdir(parents=True)
    (pub / "2025" / "05" / "01" / "walk" / "photo.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
    (root / "data" / "generated" / "strip_location.json").write_text(
        json.dumps({"images": ["/2025/05/01/walk/photo.webp"]}), encoding="utf-8"
    )
    res = run_postbuild(root, pub, "--no-search")
    assert res.returncode == 0, res.stderr
    assert "cannot strip metadata from unsupported image format" in res.stdout


def test_check_scheduled_due_vs_future_vs_live(tmp_path: Path):
    posts = tmp_path / "content" / "posts"
    p_due = posts / "2026" / "05" / "01" / "due-walk"
    p_due.mkdir(parents=True)
    (p_due / "index.md").write_text(
        '---\ntitle: "Due Walk"\ndate: 2026-05-01T08:00:00Z\n---\nBody\n',
        encoding="utf-8",
    )

    p_future = posts / "2026" / "05" / "02" / "future-walk"
    p_future.mkdir(parents=True)
    (p_future / "index.md").write_text(
        '---\ntitle: "Future Walk"\ndate: 2026-05-02T08:00:00Z\n---\nBody\n',
        encoding="utf-8",
    )

    p_draft = posts / "2026" / "05" / "01" / "draft-walk"
    p_draft.mkdir(parents=True)
    (p_draft / "index.md").write_text(
        '---\ntitle: "Draft Walk"\ndate: 2026-05-01T07:00:00Z\ndraft: true\n---\nBody\n',
        encoding="utf-8",
    )

    now = datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc)

    # Not yet in live_paths -> due-walk triggers build
    should_build, reason, due, next_up = check_scheduled.check_posts(tmp_path, set(), now, daily_hour=6)
    assert should_build is True
    assert len(due) == 1
    assert "2026/05/01/due-walk/index.html" in due[0]
    assert next_up is not None and "future-walk" in next_up[1]

    # Once due-walk is in live_paths and not daily_hour -> skip build
    should_build2, _, due2, _ = check_scheduled.check_posts(
        tmp_path, {"2026/05/01/due-walk/index.html"}, now, daily_hour=6
    )
    assert should_build2 is False
    assert due2 == []

    # At daily_hour (06:00 UTC) -> forced daily rebuild
    daily_now = datetime(2026, 5, 1, 6, 1, tzinfo=timezone.utc)
    should_build3, _, _, _ = check_scheduled.check_posts(
        tmp_path, {"2026/05/01/due-walk/index.html"}, daily_now, daily_hour=6
    )
    assert should_build3 is True


def test_find_ferries_offline_detects_crossing(tmp_path: Path):
    post_dir = tmp_path / "content" / "posts" / "2025" / "06" / "01" / "island-ferry"
    post_dir.mkdir(parents=True)
    # 12 km/h+ crossing over ~2.5 km in 10 minutes + ferry mention in body
    seg1 = [
        (57.000, -5.700, 10.0, "2025-06-01T09:00:00Z"),
        (57.005, -5.700, 12.0, "2025-06-01T09:15:00Z"),
    ]
    seg2 = [
        (57.030, -5.700, 10.0, "2025-06-01T09:25:00Z"),
        (57.035, -5.700, 15.0, "2025-06-01T09:40:00Z"),
    ]
    (post_dir / "track.gpx").write_text(make_gpx([seg1, seg2]), encoding="utf-8")
    md = post_dir / "index.md"
    md.write_text(
        '---\ntitle: "Port A → Port B"\ndate: 2025-06-01\ncategories: ["Walks"]\n---\nTook the ferry across the sound.\n',
        encoding="utf-8",
    )
    report = find_ferries.analyze_post_offline(md, tmp_path)
    assert report is not None
    assert report["title"] == "Port A → Port B"
    assert report["mentions_ferry"] is True
    assert report["gap_matches"]


def test_extract_image_datetime_with_and_without_offset(tmp_path: Path):
    import pytest
    PIL = pytest.importorskip("PIL.Image")

    # Naive DateTimeOriginal
    p1 = tmp_path / "naive.jpg"
    ex1 = PIL.Exif()
    ex1.get_ifd(0x8769)[36867] = "2024:07:14 11:02:00"
    PIL.new("RGB", (8, 8), (10, 20, 30)).save(p1, format="JPEG", exif=ex1.tobytes())
    res1 = exif_gps.extract_image_datetime(p1)
    assert res1 is not None
    dt1, has_off1 = res1
    assert has_off1 is False
    assert dt1 == datetime(2024, 7, 14, 11, 2, 0)

    # Explicit OffsetTimeOriginal (+01:00)
    p2 = tmp_path / "offset.jpg"
    ex2 = PIL.Exif()
    ifd2 = ex2.get_ifd(0x8769)
    ifd2[36867] = "2024:07:14 11:02:00"
    ifd2[36881] = "+01:00"
    PIL.new("RGB", (8, 8), (10, 20, 30)).save(p2, format="JPEG", exif=ex2.tobytes())
    res2 = exif_gps.extract_image_datetime(p2)
    assert res2 is not None
    dt2, has_off2 = res2
    assert has_off2 is True
    assert dt2.utcoffset() == timedelta(hours=1)
    assert dt2.astimezone(timezone.utc) == datetime(2024, 7, 14, 10, 2, 0, tzinfo=timezone.utc)

