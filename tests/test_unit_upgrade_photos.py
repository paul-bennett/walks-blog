"""Unit tests for tools/upgrade_photos.py."""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw

import upgrade_photos


def _make_textured_image(
    size: tuple[int, int], seed: int = 1, *, variant: str = "scene_a"
) -> Image.Image:
    """Create a deterministic, visually rich synthetic landscape image."""
    w, h = size
    im = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(im)

    if variant == "scene_a":
        # Sky gradient + hills + bright sun + diagonal path
        for y in range(h):
            t = y / max(1, h - 1)
            r = int(40 + 140 * (1 - t) + (seed * 7) % 20)
            g = int(80 + 110 * (1 - t))
            b = int(160 + 70 * (1 - t))
            draw.line([(0, y), (w, y)], fill=(min(255, r), min(255, g), min(255, b)))
        draw.polygon(
            [(0, int(h * 0.65)), (int(w * 0.35), int(h * 0.38)), (int(w * 0.7), int(h * 0.58)), (w, int(h * 0.42)), (w, h), (0, h)],
            fill=(45, 110, 52),
        )
        draw.ellipse(
            [int(w * 0.72), int(h * 0.12), int(w * 0.86), int(h * 0.30)],
            fill=(250, 230, 90),
        )
        draw.polygon(
            [(int(w * 0.45), h), (int(w * 0.55), h), (int(w * 0.52), int(h * 0.52)), (int(w * 0.49), int(h * 0.52))],
            fill=(195, 175, 130),
        )
    else:
        # Contrasting geometric seascape (different layout & colours)
        for y in range(h):
            t = y / max(1, h - 1)
            r = int(190 * t + 30)
            g = int(60 + 90 * (1 - t))
            b = int(90 + 130 * t)
            draw.line([(0, y), (w, y)], fill=(min(255, r), min(255, g), min(255, b)))
        draw.rectangle([0, 0, int(w * 0.42), int(h * 0.75)], fill=(30, 35, 50))
        draw.rectangle([int(w * 0.55), int(h * 0.25), int(w * 0.92), int(h * 0.85)], fill=(220, 95, 45))
        draw.ellipse([int(w * 0.15), int(h * 0.55), int(w * 0.45), int(h * 0.95)], fill=(240, 240, 240))

    return im


def _save_jpeg_with_exif(
    im: Image.Image,
    path: Path,
    *,
    exif_dt: str | None = None,
    quality: int = 90,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {"format": "JPEG", "quality": quality}
    if exif_dt:
        exif = Image.Exif()
        exif[306] = exif_dt
        exif[36867] = exif_dt
        kwargs["exif"] = exif.tobytes()
    im.save(path, **kwargs)


def test_parse_exif_datetime_and_year_month():
    dt = upgrade_photos.parse_exif_datetime("2018:07:14 13:45:02")
    assert dt == datetime.datetime(2018, 7, 14, 13, 45, 2)
    assert upgrade_photos.parse_exif_datetime("not-a-date") is None
    assert upgrade_photos.parse_year_month("2019-02") == (2019, 2)


def test_haversine_km():
    # London to Edinburgh is ~534 km
    d = upgrade_photos.haversine_km((51.5074, -0.1278), (55.9533, -3.1883))
    assert 520.0 < d < 550.0
    assert upgrade_photos.haversine_km((51.5, -0.1), (51.5, -0.1)) == 0.0


def test_scan_blog_images_filters_date_and_resolution(tmp_path: Path):
    posts = tmp_path / "posts"

    # Pre-2019-02 low-res image (should be included)
    p1 = posts / "2018" / "07" / "14" / "coast-walk"
    p1.mkdir(parents=True)
    (p1 / "index.md").write_text("---\ntitle: Coast\ndate: '2018-07-14T18:00:00Z'\n---\n", encoding="utf-8")
    _save_jpeg_with_exif(_make_textured_image((640, 480)), p1 / "lowres.jpg", exif_dt="2018:07:14 14:20:00")

    # Pre-2019-02 already HD image (should be skipped)
    _save_jpeg_with_exif(_make_textured_image((2400, 1600)), p1 / "already_hd.jpg")

    # Post-2019-02 low-res image (should be skipped by --before 2019-02)
    p2 = posts / "2019" / "03" / "05" / "later-walk"
    p2.mkdir(parents=True)
    (p2 / "index.md").write_text("---\ntitle: Later\ndate: '2019-03-05T12:00:00Z'\n---\n", encoding="utf-8")
    _save_jpeg_with_exif(_make_textured_image((640, 480)), p2 / "later.jpg")

    found = upgrade_photos.scan_blog_images(posts, before="2019-02", min_dim=1600)
    assert len(found) == 1
    assert found[0].rel_path == "2018/07/14/coast-walk/lowres.jpg"
    assert found[0].width == 640 and found[0].height == 480
    assert found[0].exif_date == datetime.datetime(2018, 7, 14, 14, 20, 0)
    assert found[0].post_date == datetime.datetime(2018, 7, 14, 18, 0, 0)


def test_match_and_apply_end_to_end_folder_backend(tmp_path: Path):
    posts = tmp_path / "posts"
    lib_dir = tmp_path / "photos_lib"
    out_dir = tmp_path / "run"

    # Build a high-res original (3200x2400) and a different distractor photo on the same day
    hd_orig = _make_textured_image((3200, 2400), variant="scene_a")
    distractor = _make_textured_image((3200, 2400), variant="scene_b")
    _save_jpeg_with_exif(hd_orig, lib_dir / "IMG_1001.jpg", exif_dt="2018:07:14 14:20:00", quality=92)
    _save_jpeg_with_exif(distractor, lib_dir / "IMG_1002.jpg", exif_dt="2018:07:14 14:25:00", quality=92)

    # Blog has a 640x480 downsample of IMG_1001 (without EXIF to test post-date window too)
    post_dir = posts / "2018" / "07" / "15" / "cliff-path"
    post_dir.mkdir(parents=True)
    (post_dir / "index.md").write_text("---\ntitle: Cliff\ndate: '2018-07-15T20:00:00Z'\n---\n", encoding="utf-8")
    blog_img_path = post_dir / "view.jpg"
    _save_jpeg_with_exif(hd_orig.resize((640, 480), Image.Resampling.LANCZOS), blog_img_path, quality=80)

    # Run match via CLI
    rc = upgrade_photos.main([
        "match",
        "--content", str(posts),
        "--folder", str(lib_dir),
        "--before", "2019-02",
        "--out", str(out_dir),
    ])
    assert rc == 0

    manifest_path = out_dir / "manifest.json"
    review_html = out_dir / "review.html"
    assert manifest_path.is_file()
    assert review_html.is_file()
    assert "data:image/jpeg;base64," in review_html.read_text(encoding="utf-8")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["summary"]["auto"] == 1
    rec = manifest["records"][0]
    assert rec["status"] == "auto"
    assert rec["decision"] == "approve"
    assert rec["selected_uuid"] == "folder:IMG_1001.jpg"
    assert rec["candidates"][0]["ncc"] > 0.95

    # Dry-run apply should not modify the blog image
    rc = upgrade_photos.main(["apply", "--manifest", str(manifest_path), "--dry-run"])
    assert rc == 0
    with Image.open(blog_img_path) as im:
        assert im.size == (640, 480)

    # Real apply should replace with min_dim == 1600 (2133x1600)
    rc = upgrade_photos.main(["apply", "--manifest", str(manifest_path), "--min-dim", "1600"])
    assert rc == 0
    with Image.open(blog_img_path) as im:
        w, h = im.size
        assert min(w, h) == 1600
        assert max(w, h) == 2133


def test_resize_for_blog_never_upscales_smaller_originals(tmp_path: Path):
    src = tmp_path / "old_camera_2mp.jpg"
    dest = tmp_path / "blog.jpg"
    _save_jpeg_with_exif(_make_textured_image((1280, 960)), src)

    w, h = upgrade_photos.resize_for_blog(src, dest, target_min_dim=1600)
    assert (w, h) == (1280, 960)
    with Image.open(dest) as im:
        assert im.size == (1280, 960)


def test_no_upgrade_when_library_photo_is_not_larger(tmp_path: Path):
    posts = tmp_path / "posts"
    lib_dir = tmp_path / "lib"

    small = _make_textured_image((640, 480), variant="scene_a")
    _save_jpeg_with_exif(small, lib_dir / "same_size.jpg", exif_dt="2015:05:10 10:00:00")

    post_dir = posts / "2015" / "05" / "10" / "old-walk"
    post_dir.mkdir(parents=True)
    _save_jpeg_with_exif(small, post_dir / "pic.jpg", exif_dt="2015:05:10 10:00:00")

    blog_imgs = upgrade_photos.scan_blog_images(posts, before="2019-02", min_dim=1600)
    library = upgrade_photos.FolderPhotoBackend(lib_dir)
    rec = upgrade_photos.match_blog_image(blog_imgs[0], library, {})
    assert rec.status == "no_upgrade"
    assert rec.decision == "skip"


def test_instagram_square_crop_match_and_lossless_exif_backfill(tmp_path: Path):
    """1600x1600 EXIF-stripped Instagram square crop matches 4:3 original and restores EXIF losslessly."""
    import exif_gps

    posts = tmp_path / "posts"
    lib_dir = tmp_path / "photos_lib"
    out_dir = tmp_path / "ig_run"

    # 4:3 original with full EXIF (date, GPS, camera make/model)
    hd_4x3 = _make_textured_image((2400, 1800), variant="scene_a")
    orig_path = lib_dir / "IMG_2022.jpg"
    orig_path.parent.mkdir(parents=True, exist_ok=True)
    orig_exif = upgrade_photos.build_exif_bytes(
        date_iso="2022-08-15T14:30:00",
        gps=(56.8198, -5.1052),
        camera_make="Apple",
        camera_model="iPhone 13",
    )
    hd_4x3.save(orig_path, format="JPEG", quality=92, exif=orig_exif)

    # Distractor on the same day
    _save_jpeg_with_exif(
        _make_textured_image((2400, 1800), variant="scene_b"),
        lib_dir / "IMG_2023.jpg",
        exif_dt="2022:08:15 14:35:00",
    )

    # Simulate Instagram import: centre-square 1600x1600 crop with NO EXIF at all
    side = 1800
    left = (2400 - side) // 2
    ig_square = hd_4x3.crop((left, 0, left + side, side)).resize((1600, 1600), Image.Resampling.LANCZOS)
    post_dir = posts / "2022" / "08" / "16" / "ben-nevis"
    post_dir.mkdir(parents=True)
    (post_dir / "index.md").write_text("---\ntitle: Ben Nevis\ndate: '2022-08-16T19:00:00Z'\n---\n", encoding="utf-8")
    ig_path = post_dir / "summit.jpg"
    ig_square.save(ig_path, format="JPEG", quality=85)

    # Capture pixel data before backfill to prove lossless EXIF injection
    with Image.open(ig_path) as before_im:
        before_size = before_im.size
        before_bytes = before_im.tobytes()

    # Match with --missing-exif --after 2019-02
    rc = upgrade_photos.main([
        "match",
        "--content", str(posts),
        "--folder", str(lib_dir),
        "--after", "2019-02",
        "--missing-exif",
        "--out", str(out_dir),
    ])
    assert rc == 0

    manifest_path = out_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["summary"]["auto"] == 1
    rec = manifest["records"][0]
    assert rec["status"] == "auto"
    assert rec["selected_uuid"] == "folder:IMG_2022.jpg"
    assert "centre-crop" in rec["candidates"][0]["match_method"]

    # Apply with --exif-only
    rc = upgrade_photos.main(["apply", "--manifest", str(manifest_path), "--exif-only"])
    assert rc == 0

    # Verify pixels are 100% identical (square crop preserved, no re-encoding)
    with Image.open(ig_path) as after_im:
        assert after_im.size == before_size == (1600, 1600)
        assert after_im.tobytes() == before_bytes
        e = after_im.getexif()
        assert e.get(271) == "Apple"
        assert e.get(272) == "iPhone 13"
        exif_ifd = e.get_ifd(0x8769)
        assert exif_ifd.get(36867) == "2022:08:15 14:30:00"
        assert exif_ifd.get(42016) == "folder:IMG_2022.jpg"

    gps = exif_gps.extract_image_gps(ig_path)
    assert gps is not None
    assert abs(gps[0] - 56.8198) < 0.001
    assert abs(gps[1] - (-5.1052)) < 0.001


def test_composite_multi_folder_with_subdirectories_and_source_resolution(tmp_path: Path):
    """Multiple folders (with nested subdirectories) combine cleanly and resolve source flags."""
    parser = upgrade_photos.build_parser()

    # --folder alone -> folder only
    a1 = parser.parse_args(["match", "--content", str(tmp_path), "--folder", str(tmp_path / "a")])
    assert upgrade_photos._resolve_sources(a1) == [f"folder:{(tmp_path / 'a').resolve()}"]

    # --folder + --with-photos -> Apple Photos AND folder
    a2 = parser.parse_args(["match", "--content", str(tmp_path), "--folder", str(tmp_path / "a"), "--with-photos"])
    assert upgrade_photos._resolve_sources(a2) == [
        "apple_photos:default",
        f"folder:{(tmp_path / 'a').resolve()}",
    ]

    # --extra-folder -> Apple Photos AND folder
    a3 = parser.parse_args(["match", "--content", str(tmp_path), "--extra-folder", str(tmp_path / "b")])
    assert upgrade_photos._resolve_sources(a3) == [
        "apple_photos:default",
        f"folder:{(tmp_path / 'b').resolve()}",
    ]

    # End-to-end match + apply across two folders (one photo in a nested subdirectory)
    posts = tmp_path / "posts"
    dir_a = tmp_path / "archive_a"
    dir_b = tmp_path / "archive_b" / "nested" / "sub"
    out_dir = tmp_path / "run"

    hd_a = _make_textured_image((2400, 1800), variant="scene_a")
    hd_b = _make_textured_image((2400, 1800), variant="scene_b")
    _save_jpeg_with_exif(hd_a, dir_a / "photo.jpg", exif_dt="2017:06:01 10:00:00")
    _save_jpeg_with_exif(hd_b, dir_b / "photo.jpg", exif_dt="2017:06:01 11:00:00")

    post_dir = posts / "2017" / "06" / "01" / "two-folders"
    post_dir.mkdir(parents=True)
    blog_pic = post_dir / "sea.jpg"
    _save_jpeg_with_exif(hd_b.resize((640, 480), Image.Resampling.LANCZOS), blog_pic)

    rc = upgrade_photos.main([
        "match",
        "--content", str(posts),
        "--folder", str(dir_a),
        "--folder", str(tmp_path / "archive_b"),
        "--before", "2019-02",
        "--out", str(out_dir),
    ])
    assert rc == 0

    manifest_path = out_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["sources"]) == 2
    assert manifest["summary"]["auto"] == 1
    assert manifest["records"][0]["selected_uuid"] == "folder:1:nested/sub/photo.jpg"

    rc = upgrade_photos.main(["apply", "--manifest", str(manifest_path), "--min-dim", "1600"])
    assert rc == 0
    with Image.open(blog_pic) as im:
        assert min(im.size) == 1600


def test_apple_photos_export_falls_back_to_icloud_photos_export(tmp_path: Path):
    """iCloud-only photos (missing locally) fall back to use_photos_export=True instead of raising FileNotFoundError."""
    calls: list[tuple[bool, bool]] = []

    class FakeCloudPhoto:
        uuid = "CE79411B-2A9D-483F-9AF8-0FCCC4150DA6"
        path = None
        path_edited = None
        ismissing = True
        hasadjustments = False

        def export(self, dest, *, edited=False, use_photos_export=False, overwrite=True):
            calls.append((edited, use_photos_export))
            if not use_photos_export:
                raise FileNotFoundError("file is missing")
            out = Path(dest) / "downloaded.jpg"
            out.write_bytes(b"fake-jpg")
            return [str(out)]

    backend = object.__new__(upgrade_photos.ApplePhotosBackend)
    backend._osx_by_uuid = {FakeCloudPhoto.uuid: FakeCloudPhoto()}

    exported = backend.export_photo(FakeCloudPhoto.uuid, tmp_path / "out")
    assert exported is not None and exported.name == "downloaded.jpg"
    assert calls == [(False, True)]


def test_build_exif_bytes_trims_oversized_makernote(tmp_path: Path):
    """EXIF blocks exceeding JPEG's 64 KB APP1 limit are compacted while keeping dates, camera, and GPS."""
    import exif_gps

    huge = Image.Exif()
    huge[271] = "Apple"
    huge[272] = "iPhone 7"
    huge_ifd = huge.get_ifd(0x8769)
    huge_ifd[36867] = "2017:07:22 14:10:00"
    huge_ifd[37500] = b"X" * 70000  # >64KB MakerNote

    raw = upgrade_photos.build_exif_bytes(
        base_exif=huge,
        gps=(51.2787, 0.5217),
        unique_id="test-uuid-123",
    )
    assert raw is not None
    assert len(raw) <= upgrade_photos._MAX_JPEG_EXIF_BYTES

    # Verify Pillow can save it into a JPEG without raising "EXIF data is too long"
    out = tmp_path / "trimmed.jpg"
    _make_textured_image((200, 150)).save(out, format="JPEG", quality=85, exif=raw)
    with Image.open(out) as im:
        e = im.getexif()
        assert e.get(271) == "Apple"
        assert e.get(272) == "iPhone 7"
        assert e.get_ifd(0x8769).get(36867) == "2017:07:22 14:10:00"
        assert e.get_ifd(0x8769).get(42016) == "test-uuid-123"
    gps = exif_gps.extract_image_gps(out)
    assert gps is not None and abs(gps[0] - 51.2787) < 0.001


def test_build_exif_bytes_preserves_existing_datetime_and_writes_utc_offset(tmp_path: Path):
    """Existing DateTimeOriginal is preserved; missing dates filled from UTC date_iso get OffsetTimeOriginal=+00:00."""
    import exif_gps

    # 1. Existing local BST DateTimeOriginal must NOT be overwritten by UTC date_iso
    existing = Image.Exif()
    existing.get_ifd(0x8769)[36867] = "2015:10:03 12:44:43"
    raw_preserved = upgrade_photos.build_exif_bytes(
        base_exif=existing,
        date_iso="2015-10-03T11:44:43",
    )
    assert raw_preserved is not None
    p1 = tmp_path / "preserved.jpg"
    _make_textured_image((120, 90)).save(p1, format="JPEG", quality=85, exif=raw_preserved)
    dt1 = exif_gps.extract_image_datetime(p1)
    assert dt1 == (datetime.datetime(2015, 10, 3, 12, 44, 43), False)

    # 2. Missing DateTimeOriginal filled from UTC date_iso must include explicit +00:00 offset
    raw_filled = upgrade_photos.build_exif_bytes(
        base_exif=Image.Exif(),
        date_iso="2015-10-03T11:44:43",
    )
    assert raw_filled is not None
    p2 = tmp_path / "filled.jpg"
    _make_textured_image((120, 90)).save(p2, format="JPEG", quality=85, exif=raw_filled)
    dt2 = exif_gps.extract_image_datetime(p2)
    assert dt2 is not None
    assert dt2[1] is True
    assert dt2[0] == datetime.datetime(2015, 10, 3, 11, 44, 43, tzinfo=datetime.timezone.utc)
