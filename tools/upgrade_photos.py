#!/usr/bin/env python3
"""
Local tool to match low-resolution blog images against a local Apple Photos
library (or plain photo folder) and replace them in-place with HD exports.

All processing is strictly local — no images are ever uploaded to any cloud
service.

Workflow:
  1. Match (dry-run by default; never modifies blog files):
       python3 tools/upgrade_photos.py match \
           --content /path/to/blog-content/content/posts \
           --before 2019-02 \
           --year 2018 \
           --out ./upgrade-run

  2. Review uncertain matches side-by-side in your browser:
       open ./upgrade-run/review.html
     Approve/pick/skip matches and click "Download manifest.json".

  3. Apply approved upgrades (supports --dry-run):
       python3 tools/upgrade_photos.py apply \
           --manifest ./upgrade-run/manifest.json \
           --dry-run

Requires: Pillow (core), osxphotos (for Apple Photos library).
Optional accelerators: numpy, opencv-python-headless (SIFT crop/filter
verification), pillow-heif (HEIC in folder mode), pyobjc-framework-Vision
(macOS native feature-print embeddings).
"""

from __future__ import annotations

import argparse
import base64
import bisect
import datetime
import html
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence

from PIL import Image, ImageOps, UnidentifiedImageError

try:
    import numpy as _np
except ImportError:  # pragma: no cover - optional accelerator
    _np = None

try:
    import cv2 as _cv2
except ImportError:  # pragma: no cover - optional accelerator
    _cv2 = None

try:  # Optional HEIC support when using --folder backend
    import pillow_heif as _pillow_heif

    _pillow_heif.register_heif_opener()
except ImportError:  # pragma: no cover
    _pillow_heif = None

try:
    import exif_gps as _exif_gps
except ImportError:  # pragma: no cover - when run outside tools/ on sys.path
    _TOOLS_DIR = Path(__file__).resolve().parent
    if str(_TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(_TOOLS_DIR))
    import exif_gps as _exif_gps


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
FOLDER_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff"}

# Precomputed 8x32 cosine matrix for 2D DCT pHash (pure-Python fallback)
_DCT_SIZE = 32
_DCT_LOW = 8
_DCT_COS = [
    [
        math.cos(math.pi * (2 * x + 1) * u / (2 * _DCT_SIZE))
        for x in range(_DCT_SIZE)
    ]
    for u in range(_DCT_LOW)
]


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class BlogImage:
    path: Path
    rel_path: str
    post_dir: Path
    post_date: Optional[datetime.datetime]
    width: int
    height: int
    exif_date: Optional[datetime.datetime]
    gps: Optional[tuple[float, float]]
    file_size: int

    @property
    def min_dim(self) -> int:
        return min(self.width, self.height)

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height if self.height else 1.0


@dataclass
class LibraryPhoto:
    uuid: str
    filename: str
    date: Optional[datetime.datetime]
    gps: Optional[tuple[float, float]]
    width: int
    height: int
    match_path: Optional[Path]
    original_path: Optional[Path] = None
    edited_path: Optional[Path] = None
    has_edits: bool = False
    in_cloud_only: bool = False
    camera_make: Optional[str] = None
    camera_model: Optional[str] = None

    @property
    def min_dim(self) -> int:
        return min(self.width, self.height)


@dataclass
class CandidateMatch:
    uuid: str
    filename: str
    width: int
    height: int
    date: Optional[str]
    date_delta_hours: Optional[float]
    gps_distance_km: Optional[float]
    dhash_dist: int
    phash_dist: int
    ncc: float
    colour_ncc: float
    score: float
    match_method: str
    gps: Optional[list[float]] = None
    camera_make: Optional[str] = None
    camera_model: Optional[str] = None
    sift_inliers: Optional[int] = None
    crop_box: Optional[list[float]] = None
    vision_dist: Optional[float] = None
    match_path: Optional[str] = None
    has_edits: bool = False
    in_cloud_only: bool = False


@dataclass
class MatchRecord:
    rel_path: str
    blog_path: str
    post_date: Optional[str]
    exif_date: Optional[str]
    blog_width: int
    blog_height: int
    blog_gps: Optional[list[float]]
    status: str  # "auto" | "review" | "unmatched" | "no_upgrade"
    decision: str  # "approve" | "pending" | "skip"
    selected_uuid: Optional[str]
    reason: str
    candidates_checked: int
    candidates: list[CandidateMatch] = field(default_factory=list)


@dataclass
class ImageFingerprint:
    dhash: int
    phash: int
    gray64: list[float]  # zero-mean unit-norm 64x64 grayscale vector
    rgb32: list[float]   # zero-mean unit-norm 32x32x3 RGB vector
    # Optional centre-square crop features for non-square originals (matches 1:1 Instagram crops)
    sq_dhash: Optional[int] = None
    sq_phash: Optional[int] = None
    sq_gray64: Optional[list[float]] = None
    sq_rgb32: Optional[list[float]] = None


# ---------------------------------------------------------------------------
# Metadata & geometry helpers
# ---------------------------------------------------------------------------

def _to_naive_utc(dt: Optional[datetime.datetime]) -> Optional[datetime.datetime]:
    """Normalise a datetime to timezone-naive UTC for uniform comparisons."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt


def parse_exif_datetime(raw: Any) -> Optional[datetime.datetime]:
    """Parse EXIF date strings such as '2018:07:14 13:45:02'."""
    if not raw:
        return None
    text = str(raw).strip().rstrip("\x00")
    for fmt in (
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y:%m:%d %H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
    ):
        try:
            return _to_naive_utc(datetime.datetime.strptime(text, fmt))
        except ValueError:
            continue
    return None


def extract_image_metadata(
    path: Path,
) -> tuple[int, int, Optional[datetime.datetime], Optional[tuple[float, float]]]:
    """Return (width, height, exif_date, gps) with EXIF orientation applied."""
    exif_date: Optional[datetime.datetime] = None
    gps: Optional[tuple[float, float]] = None

    with Image.open(path) as raw_im:
        exif = raw_im.getexif()
        orientation = exif.get(274, 1) if exif else 1
        w, h = raw_im.size
        if orientation in (5, 6, 7, 8):
            w, h = h, w

        if exif:
            exif_ifd = exif.get_ifd(0x8769) if hasattr(exif, "get_ifd") else {}
            for raw_val in (
                exif_ifd.get(36867) if exif_ifd else None,  # DateTimeOriginal
                exif_ifd.get(36868) if exif_ifd else None,  # DateTimeDigitized
                exif.get(36867),
                exif.get(306),  # DateTime
            ):
                exif_date = parse_exif_datetime(raw_val)
                if exif_date is not None:
                    break

    try:
        gps = _exif_gps.extract_image_gps(path)
    except Exception:
        gps = None

    return w, h, exif_date, gps


def extract_camera_info(path: Path) -> tuple[Optional[str], Optional[str]]:
    """Return (camera_make, camera_model) from EXIF IFD0, if present."""
    try:
        with Image.open(path) as raw_im:
            exif = raw_im.getexif()
            if not exif:
                return None, None
            make = str(exif.get(271)).strip().rstrip("\x00") if exif.get(271) else None
            model = str(exif.get(272)).strip().rstrip("\x00") if exif.get(272) else None
            return make or None, model or None
    except Exception:
        return None, None


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance in kilometres between two (lat, lon) pairs."""
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 6371.0 * 2.0 * math.asin(min(1.0, math.sqrt(h)))


_FRONTMATTER_DATE_RE = re.compile(
    r"^date:\s*['\"]?(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:?\d{2})?)?)['\"]?",
    re.MULTILINE,
)


def parse_post_date(post_dir: Path, content_root: Path) -> Optional[datetime.datetime]:
    """Extract post date from frontmatter date: or YYYY/MM/DD path components."""
    index_md = post_dir / "index.md"
    if index_md.is_file():
        try:
            head = index_md.read_text(encoding="utf-8", errors="ignore")[:1500]
            m = _FRONTMATTER_DATE_RE.search(head)
            if m:
                raw = m.group(1).replace("Z", "+00:00")
                return _to_naive_utc(datetime.datetime.fromisoformat(raw))
        except Exception:
            pass

    try:
        parts = post_dir.relative_to(content_root).parts
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
            return datetime.datetime(int(parts[0]), int(parts[1]), int(parts[2]), 12, 0, 0)
    except Exception:
        pass
    return None


def parse_year_month(value: str) -> tuple[int, int]:
    """Parse 'YYYY-MM' into (year, month)."""
    m = re.fullmatch(r"(\d{4})-(\d{2})", value.strip())
    if not m:
        raise ValueError(f"Expected YYYY-MM format, got {value!r}")
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12:
        raise ValueError(f"Month out of range in {value!r}")
    return year, month


def scan_blog_images(
    content_root: Path,
    *,
    before: Optional[str] = None,
    after: Optional[str] = None,
    year: Optional[int] = None,
    post_filter: Optional[str] = None,
    min_dim: int = 1600,
    missing_exif: bool = False,
    limit: Optional[int] = None,
) -> list[BlogImage]:
    """
    Scan Hugo content/posts for images to upgrade.

    By default selects low-resolution images with min(width, height) < min_dim.
    When missing_exif=True, selects images missing EXIF capture date or GPS
    coordinates regardless of resolution (e.g. Instagram imports).
    """
    before_ym = parse_year_month(before) if before else None
    after_ym = parse_year_month(after) if after else None
    results: list[BlogImage] = []
    post_date_cache: dict[Path, Optional[datetime.datetime]] = {}

    for path in sorted(content_root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in IMAGE_EXTS:
            continue

        rel_str = path.relative_to(content_root).as_posix()
        if post_filter and post_filter.lower() not in rel_str.lower():
            continue

        post_dir = path.parent
        if post_dir not in post_date_cache:
            post_date_cache[post_dir] = parse_post_date(post_dir, content_root)
        post_date = post_date_cache[post_dir]

        if year is not None:
            if post_date is None or post_date.year != year:
                continue

        if before_ym is not None:
            if post_date is None or (post_date.year, post_date.month) >= before_ym:
                continue

        if after_ym is not None:
            if post_date is None or (post_date.year, post_date.month) < after_ym:
                continue

        try:
            w, h, exif_date, gps = extract_image_metadata(path)
        except Exception:
            continue

        if missing_exif:
            if exif_date is not None and gps is not None:
                continue
        else:
            if min(w, h) >= min_dim:
                continue

        results.append(
            BlogImage(
                path=path,
                rel_path=rel_str,
                post_dir=post_dir,
                post_date=post_date,
                width=w,
                height=h,
                exif_date=exif_date,
                gps=gps,
                file_size=path.stat().st_size,
            )
        )
        if limit is not None and len(results) >= limit:
            break

    return results


# ---------------------------------------------------------------------------
# Visual fingerprinting & similarity metrics
# ---------------------------------------------------------------------------

def _normalise_vec(values: Sequence[float]) -> list[float]:
    n = len(values)
    if n == 0:
        return []
    mean = sum(values) / n
    centered = [v - mean for v in values]
    norm = math.sqrt(sum(v * v for v in centered))
    if norm < 1e-9:
        return [0.0] * n
    inv = 1.0 / norm
    return [v * inv for v in centered]


def _image_pixels(img: Image.Image) -> list[Any]:
    """Return flattened pixel values, using get_flattened_data() on Pillow 12+ to avoid DeprecationWarning."""
    fn = getattr(img, "get_flattened_data", None)
    return list(fn()) if fn is not None else list(img.getdata())


def compute_dhash(img: Image.Image) -> int:
    """64-bit difference hash (horizontal gradient on 9x8 grayscale)."""
    small = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = _image_pixels(small)
    bits = 0
    for row in range(8):
        off = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[off + col] > px[off + col + 1] else 0)
    return bits


def compute_phash(img: Image.Image) -> int:
    """64-bit perceptual hash via 2D DCT on a 32x32 grayscale thumbnail."""
    small = img.convert("L").resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS)

    if _np is not None:
        arr = _np.asarray(small, dtype=_np.float64)
        cos_m = _np.asarray(_DCT_COS, dtype=_np.float64)  # (8, 32)
        dct_low = (cos_m @ arr) @ cos_m.T  # (8, 8)
        vals = dct_low.flatten().tolist()
    else:
        px = _image_pixels(small)
        rows = [px[r * _DCT_SIZE : (r + 1) * _DCT_SIZE] for r in range(_DCT_SIZE)]
        # Horizontal pass: 32 rows x 8 cols
        tmp = [
            [
                sum(rows[y][x] * _DCT_COS[u][x] for x in range(_DCT_SIZE))
                for u in range(_DCT_LOW)
            ]
            for y in range(_DCT_SIZE)
        ]
        # Vertical pass: 8x8
        vals = []
        for v in range(_DCT_LOW):
            cos_v = _DCT_COS[v]
            for u in range(_DCT_LOW):
                vals.append(sum(tmp[y][u] * cos_v[y] for y in range(_DCT_SIZE)))

    # Exclude DC component (index 0) when computing median
    ac = sorted(vals[1:])
    median = ac[len(ac) // 2]
    bits = 0
    for v in vals:
        bits = (bits << 1) | (1 if v > median else 0)
    return bits


def hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _extract_img_features(img: Image.Image) -> tuple[int, int, list[float], list[float]]:
    dhash = compute_dhash(img)
    phash = compute_phash(img)
    gray64_im = img.convert("L").resize((64, 64), Image.Resampling.LANCZOS)
    rgb32_im = img.convert("RGB").resize((32, 32), Image.Resampling.LANCZOS)
    gray64 = _normalise_vec(_image_pixels(gray64_im))
    rgb_flat = [c for px in _image_pixels(rgb32_im) for c in px]
    rgb32 = _normalise_vec(rgb_flat)
    return dhash, phash, gray64, rgb32


def compute_fingerprint(path: Path) -> ImageFingerprint:
    """Load an image, apply EXIF orientation, and compute fast visual features."""
    with Image.open(path) as raw:
        img = ImageOps.exif_transpose(raw)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        dhash, phash, gray64, rgb32 = _extract_img_features(img)

        sq_dhash: Optional[int] = None
        sq_phash: Optional[int] = None
        sq_gray64: Optional[list[float]] = None
        sq_rgb32: Optional[list[float]] = None
        w, h = img.size
        if h > 0 and abs((w / h) - 1.0) > 0.08:
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            sq_im = img.crop((left, top, left + side, top + side))
            sq_dhash, sq_phash, sq_gray64, sq_rgb32 = _extract_img_features(sq_im)

    return ImageFingerprint(
        dhash=dhash,
        phash=phash,
        gray64=gray64,
        rgb32=rgb32,
        sq_dhash=sq_dhash,
        sq_phash=sq_phash,
        sq_gray64=sq_gray64,
        sq_rgb32=sq_rgb32,
    )


def dot_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Dot product of two zero-mean unit-norm vectors (= Pearson NCC in [-1, 1])."""
    if _np is not None:
        return float(_np.dot(a, b))
    return sum(x * y for x, y in zip(a, b))


def compute_sift_match(
    blog_path: Path, cand_path: Path, max_dim: int = 800
) -> tuple[int, Optional[list[float]]]:
    """
    Optional OpenCV SIFT + RANSAC geometric verification.

    Returns (inlier_count, normalised_crop_box_in_candidate) where crop_box is
    [x0, y0, x1, y1] in [0, 1] coordinates of the candidate image, or None.
    """
    if _cv2 is None or _np is None:
        return 0, None

    def _load_gray(p: Path) -> Optional[Any]:
        try:
            with Image.open(p) as raw:
                im = ImageOps.exif_transpose(raw).convert("L")
                if max(im.size) > max_dim:
                    im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                return _np.asarray(im, dtype=_np.uint8)
        except Exception:
            return None

    g1 = _load_gray(blog_path)
    g2 = _load_gray(cand_path)
    if g1 is None or g2 is None:
        return 0, None

    sift = _cv2.SIFT_create(nfeatures=600)
    kp1, des1 = sift.detectAndCompute(g1, None)
    kp2, des2 = sift.detectAndCompute(g2, None)
    if des1 is None or des2 is None or len(kp1) < 8 or len(kp2) < 8:
        return 0, None

    matcher = _cv2.BFMatcher(_cv2.NORM_L2)
    raw_matches = matcher.knnMatch(des1, des2, k=2)
    good = [m for pair in raw_matches if len(pair) == 2 for m, n in [pair] if m.distance < 0.75 * n.distance]
    if len(good) < 8:
        return len(good), None

    src_pts = _np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst_pts = _np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    homography, mask = _cv2.findHomography(src_pts, dst_pts, _cv2.RANSAC, 5.0)
    if homography is None or mask is None:
        return 0, None

    inliers = int(mask.ravel().sum())
    crop_box: Optional[list[float]] = None
    if inliers >= 12:
        h1, w1 = g1.shape[:2]
        h2, w2 = g2.shape[:2]
        corners = _np.float32([[0, 0], [w1, 0], [w1, h1], [0, h1]]).reshape(-1, 1, 2)
        projected = _cv2.perspectiveTransform(corners, homography).reshape(-1, 2)
        xs = projected[:, 0] / float(w2)
        ys = projected[:, 1] / float(h2)
        x0 = max(0.0, min(1.0, float(xs.min())))
        y0 = max(0.0, min(1.0, float(ys.min())))
        x1 = max(0.0, min(1.0, float(xs.max())))
        y1 = max(0.0, min(1.0, float(ys.max())))
        if (x1 - x0) > 0.15 and (y1 - y0) > 0.15:
            crop_box = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]

    return inliers, crop_box


def compute_vision_distance(path_a: Path, path_b: Path) -> Optional[float]:
    """
    Optional macOS Vision VNFeaturePrintObservation distance (lower = more similar).
    Returns None on non-macOS or when pyobjc-framework-Vision is not installed.
    """
    try:  # pragma: no cover - macOS-only optional accelerator
        import Foundation
        import Vision
    except ImportError:
        return None

    def _feature_print(p: Path):
        url = Foundation.NSURL.fileURLWithPath_(str(p))
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
        req = Vision.VNGenerateImageFeaturePrintRequest.alloc().init()
        ok, _err = handler.performRequests_error_([req], None)
        if not ok or not req.results():
            return None
        return req.results()[0]

    fp_a = _feature_print(path_a)
    fp_b = _feature_print(path_b)
    if fp_a is None or fp_b is None:
        return None
    ok, dist, _err = fp_a.computeDistance_toFeaturePrintObservation_error_(None, fp_b, None)
    return float(dist) if ok else None


# ---------------------------------------------------------------------------
# Photo library backends (Apple Photos via osxphotos, or plain folder)
# ---------------------------------------------------------------------------

class PhotoLibrary(Protocol):
    @property
    def total_count(self) -> int: ...

    def query_date_range(
        self, start: datetime.datetime, end: datetime.datetime
    ) -> list[LibraryPhoto]: ...

    def get_by_uuid(self, uuid: str) -> Optional[LibraryPhoto]: ...

    def export_photo(
        self, uuid: str, dest_dir: Path, *, prefer_edited: bool = True
    ) -> Optional[Path]: ...


class _IndexedPhotoLibrary:
    """Base date-indexed lookup shared by ApplePhotosBackend and FolderPhotoBackend."""

    def __init__(self, photos: list[LibraryPhoto]) -> None:
        self._by_uuid: dict[str, LibraryPhoto] = {p.uuid: p for p in photos}
        dated = [(p.date, p) for p in photos if p.date is not None]
        dated.sort(key=lambda item: item[0])
        self._dates: list[datetime.datetime] = [d for d, _ in dated]
        self._dated_photos: list[LibraryPhoto] = [p for _, p in dated]
        self._undated_photos: list[LibraryPhoto] = [p for p in photos if p.date is None]

    @property
    def total_count(self) -> int:
        return len(self._by_uuid)

    def query_date_range(
        self, start: datetime.datetime, end: datetime.datetime
    ) -> list[LibraryPhoto]:
        lo = bisect.bisect_left(self._dates, start)
        hi = bisect.bisect_right(self._dates, end)
        return self._dated_photos[lo:hi]

    def get_by_uuid(self, uuid: str) -> Optional[LibraryPhoto]:
        return self._by_uuid.get(uuid)


class FolderPhotoBackend(_IndexedPhotoLibrary):
    """Plain directory photo backend (great for testing and non-Photos folders)."""

    def __init__(self, folder: Path, *, uuid_prefix: Optional[str] = None) -> None:
        self.folder = folder
        photos: list[LibraryPhoto] = []
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in FOLDER_PHOTO_EXTS:
                continue
            try:
                w, h, exif_date, gps = extract_image_metadata(path)
            except Exception:
                continue
            if exif_date is None:
                exif_date = datetime.datetime.fromtimestamp(
                    path.stat().st_mtime, tz=datetime.timezone.utc
                ).replace(tzinfo=None)
            rel = path.relative_to(folder).as_posix()
            cam_make, cam_model = extract_camera_info(path)
            uid = f"folder:{uuid_prefix}:{rel}" if uuid_prefix else f"folder:{rel}"
            photos.append(
                LibraryPhoto(
                    uuid=uid,
                    filename=path.name,
                    date=exif_date,
                    gps=gps,
                    width=w,
                    height=h,
                    match_path=path,
                    original_path=path,
                    edited_path=None,
                    has_edits=False,
                    in_cloud_only=False,
                    camera_make=cam_make,
                    camera_model=cam_model,
                )
            )
        super().__init__(photos)

    def export_photo(
        self, uuid: str, dest_dir: Path, *, prefer_edited: bool = True
    ) -> Optional[Path]:
        photo = self.get_by_uuid(uuid)
        if photo is None or photo.original_path is None or not photo.original_path.is_file():
            return None
        dest_dir.mkdir(parents=True, exist_ok=True)
        out = dest_dir / photo.original_path.name
        shutil.copy2(photo.original_path, out)
        return out


class ApplePhotosBackend(_IndexedPhotoLibrary):
    """Read-only Apple Photos library backend powered by osxphotos."""

    def __init__(self, library_path: Optional[Path] = None) -> None:  # pragma: no cover - macOS only
        try:
            import osxphotos
        except ImportError as exc:
            raise RuntimeError(
                "osxphotos is required to read an Apple Photos library. "
                "Install it with: pip install -r tools/upgrade_photos_requirements.txt"
            ) from exc

        db_arg = str(library_path) if library_path else None
        self._db = osxphotos.PhotosDB(dbfile=db_arg) if db_arg else osxphotos.PhotosDB()
        self._osx_by_uuid: dict[str, Any] = {}

        photos: list[LibraryPhoto] = []
        for p in self._db.photos(movies=False):
            if getattr(p, "intrash", False) or getattr(p, "hidden", False):
                continue
            self._osx_by_uuid[p.uuid] = p

            orig = Path(p.path) if p.path and Path(p.path).is_file() else None
            edited = Path(p.path_edited) if p.path_edited and Path(p.path_edited).is_file() else None

            # Prefer local derivatives/thumbnails for matching so iCloud-only
            # originals are never downloaded during the search phase.
            match_path: Optional[Path] = None
            derivs = [Path(d) for d in (p.path_derivatives or []) if d and Path(d).is_file()]
            if derivs:
                match_path = max(derivs, key=lambda d: d.stat().st_size)
            elif edited is not None:
                match_path = edited
            elif orig is not None:
                match_path = orig

            gps: Optional[tuple[float, float]] = None
            loc = getattr(p, "location", None)
            if loc and loc[0] is not None and loc[1] is not None:
                gps = (float(loc[0]), float(loc[1]))

            exif_info = getattr(p, "exif_info", None)
            cam_make = getattr(exif_info, "camera_make", None) if exif_info else None
            cam_model = getattr(exif_info, "camera_model", None) if exif_info else None

            dt = _to_naive_utc(getattr(p, "date", None))
            photos.append(
                LibraryPhoto(
                    uuid=p.uuid,
                    filename=p.original_filename or p.filename or f"{p.uuid}.jpg",
                    date=dt,
                    gps=gps,
                    width=int(p.width or 0),
                    height=int(p.height or 0),
                    match_path=match_path,
                    original_path=orig,
                    edited_path=edited,
                    has_edits=bool(getattr(p, "hasadjustments", False)),
                    in_cloud_only=(orig is None and edited is None),
                    camera_make=cam_make,
                    camera_model=cam_model,
                )
            )
        super().__init__(photos)

    def export_photo(
        self, uuid: str, dest_dir: Path, *, prefer_edited: bool = True
    ) -> Optional[Path]:
        p = self._osx_by_uuid.get(uuid)
        if p is None:
            return None
        dest_dir.mkdir(parents=True, exist_ok=True)
        use_edited = bool(prefer_edited and getattr(p, "hasadjustments", False))

        # Build ordered export attempts: local file first when present on disk,
        # then Photos.app export (use_photos_export=True) to download iCloud-only
        # originals on demand. osxphotos raises FileNotFoundError when a photo is
        # missing locally and use_photos_export=False.
        attempts: list[tuple[bool, bool]] = []
        local_path = getattr(p, "path_edited", None) if use_edited else getattr(p, "path", None)
        if local_path and Path(local_path).is_file() and not getattr(p, "ismissing", False):
            attempts.append((use_edited, False))
        attempts.append((use_edited, True))
        if use_edited:
            attempts.append((False, True))

        last_err: Optional[Exception] = None
        for edited_flag, use_photos_app in attempts:
            try:
                exported = p.export(
                    str(dest_dir),
                    edited=edited_flag,
                    use_photos_export=use_photos_app,
                    overwrite=True,
                )
                if exported and Path(exported[0]).is_file():
                    return Path(exported[0])
            except Exception as exc:
                last_err = exc
                continue

        if last_err is not None:
            print(f"[warn] Export failed for {uuid}: {last_err}", file=sys.stderr)
        return None


class CompositePhotoLibrary:
    """Combines multiple PhotoLibrary backends (e.g. Apple Photos + extra folders)."""

    def __init__(self, backends: Sequence[PhotoLibrary]) -> None:
        self._backends = list(backends)

    @property
    def total_count(self) -> int:
        return sum(b.total_count for b in self._backends)

    def query_date_range(
        self, start: datetime.datetime, end: datetime.datetime
    ) -> list[LibraryPhoto]:
        results: list[LibraryPhoto] = []
        for b in self._backends:
            results.extend(b.query_date_range(start, end))
        return results

    def get_by_uuid(self, uuid: str) -> Optional[LibraryPhoto]:
        for b in self._backends:
            found = b.get_by_uuid(uuid)
            if found is not None:
                return found
        return None

    def export_photo(
        self, uuid: str, dest_dir: Path, *, prefer_edited: bool = True
    ) -> Optional[Path]:
        for b in self._backends:
            if b.get_by_uuid(uuid) is not None:
                return b.export_photo(uuid, dest_dir, prefer_edited=prefer_edited)
        return None


# ---------------------------------------------------------------------------
# Matching engine
# ---------------------------------------------------------------------------

def _visual_score(dhash_dist: int, phash_dist: int, ncc: float, colour_ncc: float) -> float:
    return (
        max(0.0, ncc) * 50.0
        + max(0.0, colour_ncc) * 15.0
        + max(0.0, (64 - phash_dist) / 64.0) * 20.0
        + max(0.0, (64 - dhash_dist) / 64.0) * 10.0
    )


def _score_candidate(
    blog: BlogImage,
    blog_fp: ImageFingerprint,
    cand: LibraryPhoto,
    cand_fp: ImageFingerprint,
    *,
    anchor_date: Optional[datetime.datetime],
    has_exif_anchor: bool,
) -> CandidateMatch:
    dhash_dist = hamming_distance(blog_fp.dhash, cand_fp.dhash)
    phash_dist = hamming_distance(blog_fp.phash, cand_fp.phash)
    ncc = dot_similarity(blog_fp.gray64, cand_fp.gray64)
    colour_ncc = dot_similarity(blog_fp.rgb32, cand_fp.rgb32)
    vis = _visual_score(dhash_dist, phash_dist, ncc, colour_ncc)
    match_method = "hash+ncc"

    # When the blog image is nearly square (e.g. 1600x1600 Instagram crop) and the
    # candidate is non-square, also compare against the candidate's centre-square crop.
    if (
        0.92 <= blog.aspect_ratio <= 1.08
        and cand_fp.sq_dhash is not None
        and cand_fp.sq_phash is not None
        and cand_fp.sq_gray64 is not None
        and cand_fp.sq_rgb32 is not None
    ):
        sq_dhash_dist = hamming_distance(blog_fp.dhash, cand_fp.sq_dhash)
        sq_phash_dist = hamming_distance(blog_fp.phash, cand_fp.sq_phash)
        sq_ncc = dot_similarity(blog_fp.gray64, cand_fp.sq_gray64)
        sq_colour_ncc = dot_similarity(blog_fp.rgb32, cand_fp.sq_rgb32)
        sq_vis = _visual_score(sq_dhash_dist, sq_phash_dist, sq_ncc, sq_colour_ncc)
        if sq_vis > vis:
            dhash_dist, phash_dist, ncc, colour_ncc, vis = (
                sq_dhash_dist,
                sq_phash_dist,
                sq_ncc,
                sq_colour_ncc,
                sq_vis,
            )
            match_method = "hash+ncc (centre-crop)"

    date_delta_hours: Optional[float] = None
    if anchor_date is not None and cand.date is not None:
        date_delta_hours = round(abs((cand.date - anchor_date).total_seconds()) / 3600.0, 2)

    gps_dist_km: Optional[float] = None
    if blog.gps is not None and cand.gps is not None:
        gps_dist_km = round(haversine_km(blog.gps, cand.gps), 3)

    meta_bonus = 0.0
    if has_exif_anchor and date_delta_hours is not None:
        if date_delta_hours <= 0.05:  # within 3 minutes
            meta_bonus += 4.0
        elif date_delta_hours <= 14.0:  # within timezone offset
            meta_bonus += 2.0
    if gps_dist_km is not None:
        if gps_dist_km <= 1.0:
            meta_bonus += 2.0
        elif gps_dist_km > 50.0:
            meta_bonus -= 5.0

    score = round(min(100.0, max(0.0, vis + meta_bonus)), 2)

    return CandidateMatch(
        uuid=cand.uuid,
        filename=cand.filename,
        width=cand.width,
        height=cand.height,
        date=cand.date.isoformat() if cand.date else None,
        date_delta_hours=date_delta_hours,
        gps_distance_km=gps_dist_km,
        dhash_dist=dhash_dist,
        phash_dist=phash_dist,
        ncc=round(ncc, 4),
        colour_ncc=round(colour_ncc, 4),
        score=score,
        match_method=match_method,
        gps=list(cand.gps) if cand.gps else None,
        camera_make=cand.camera_make,
        camera_model=cand.camera_model,
        match_path=str(cand.match_path) if cand.match_path else None,
        has_edits=cand.has_edits,
        in_cloud_only=cand.in_cloud_only,
    )


def _is_meaningful_upgrade(
    blog: BlogImage, cand: CandidateMatch, *, missing_exif_mode: bool = False
) -> bool:
    """True when the candidate improves resolution or (in missing_exif_mode) supplies missing EXIF."""
    if missing_exif_mode:
        adds_date = blog.exif_date is None and cand.date is not None
        adds_gps = blog.gps is None and cand.gps is not None
        if adds_date or adds_gps:
            return True
    if cand.width <= 0 or cand.height <= 0:
        return True  # Unknown dimensions (e.g. cloud placeholder) — verify on export
    return min(cand.width, cand.height) >= int(blog.min_dim * 1.15)


def match_blog_image(
    blog: BlogImage,
    library: PhotoLibrary,
    fp_cache: dict[str, Optional[ImageFingerprint]],
    *,
    post_window_days_before: int = 30,
    post_window_days_after: int = 2,
    expand_window: bool = True,
    use_sift: bool = True,
    use_vision: bool = False,
    missing_exif_mode: bool = False,
    top_k: int = 3,
) -> MatchRecord:
    """Find the best matching Apple Photos / folder candidates for one blog image."""
    blog_fp = compute_fingerprint(blog.path)

    def _get_fp(cand: LibraryPhoto) -> Optional[ImageFingerprint]:
        if cand.uuid not in fp_cache:
            if cand.match_path is None or not cand.match_path.is_file():
                fp_cache[cand.uuid] = None
            else:
                try:
                    fp_cache[cand.uuid] = compute_fingerprint(cand.match_path)
                except Exception:
                    fp_cache[cand.uuid] = None
        return fp_cache[cand.uuid]

    anchor_date = blog.exif_date or blog.post_date
    has_exif = blog.exif_date is not None

    # Build escalating search windows
    windows: list[tuple[str, datetime.datetime, datetime.datetime]] = []
    if blog.exif_date is not None:
        windows.append((
            "exif±14h",
            blog.exif_date - datetime.timedelta(hours=14),
            blog.exif_date + datetime.timedelta(hours=14),
        ))
        windows.append((
            "exif±2d",
            blog.exif_date - datetime.timedelta(days=2),
            blog.exif_date + datetime.timedelta(days=2),
        ))
    if blog.post_date is not None:
        windows.append((
            f"post-{post_window_days_before}d..+{post_window_days_after}d",
            blog.post_date - datetime.timedelta(days=post_window_days_before),
            blog.post_date + datetime.timedelta(days=post_window_days_after),
        ))
        if expand_window:
            windows.append((
                "post-365d..+14d",
                blog.post_date - datetime.timedelta(days=365),
                blog.post_date + datetime.timedelta(days=14),
            ))

    seen_uuids: set[str] = set()
    scored: list[CandidateMatch] = []

    for _label, start, end in windows:
        batch = library.query_date_range(start, end)
        for cand in batch:
            if cand.uuid in seen_uuids:
                continue
            seen_uuids.add(cand.uuid)
            cand_fp = _get_fp(cand)
            if cand_fp is None:
                continue
            scored.append(
                _score_candidate(
                    blog,
                    blog_fp,
                    cand,
                    cand_fp,
                    anchor_date=anchor_date,
                    has_exif_anchor=has_exif,
                )
            )

        scored.sort(key=lambda c: c.score, reverse=True)
        # Early stop if we already have an unambiguous high-confidence match
        if scored and scored[0].ncc >= 0.92 and scored[0].phash_dist <= 8 and scored[0].dhash_dist <= 10:
            break

    top = scored[: max(top_k, 5)]

    # Optional SIFT geometric verification when hash+NCC isn't already a slam dunk
    need_sift = (
        use_sift
        and _cv2 is not None
        and bool(top)
        and not (top[0].ncc >= 0.94 and top[0].phash_dist <= 6)
    )
    if need_sift:
        for cand_m in top[:5]:
            if cand_m.match_path:
                inliers, crop_box = compute_sift_match(blog.path, Path(cand_m.match_path))
                cand_m.sift_inliers = inliers
                cand_m.crop_box = crop_box
                if inliers >= 15:
                    cand_m.match_method = "sift"
                    cand_m.score = round(min(100.0, max(cand_m.score, 75.0 + min(25.0, inliers * 0.5))), 2)
        top.sort(key=lambda c: c.score, reverse=True)

    # Optional macOS Vision FeaturePrint scoring on top candidates
    if use_vision and top and not (top[0].ncc >= 0.94 and top[0].phash_dist <= 6):
        for cand_m in top[:5]:
            if cand_m.match_path:
                vdist = compute_vision_distance(blog.path, Path(cand_m.match_path))
                if vdist is not None:
                    cand_m.vision_dist = round(vdist, 4)
                    if vdist < 0.35:
                        cand_m.match_method = f"{cand_m.match_method}+vision"
                        cand_m.score = round(min(100.0, cand_m.score + (0.35 - vdist) * 40.0), 2)
        top.sort(key=lambda c: c.score, reverse=True)

    top = top[:top_k]

    # Classify confidence tier
    status = "unmatched"
    decision = "skip"
    selected_uuid: Optional[str] = None
    reason = "No visually similar candidate found in search window"

    if top:
        best = top[0]
        runner_up = top[1] if len(top) > 1 else None
        ncc_margin = (best.ncc - runner_up.ncc) if runner_up else 1.0

        strong_hash_ncc = (
            best.ncc >= 0.92
            and best.phash_dist <= 8
            and best.dhash_dist <= 10
            and (ncc_margin >= 0.04 or (has_exif and best.date_delta_hours is not None and best.date_delta_hours <= 14.0))
        )
        strong_sift = (best.sift_inliers or 0) >= 25
        plausible = (
            best.ncc >= 0.72
            or best.phash_dist <= 14
            or (best.sift_inliers or 0) >= 12
            or (best.vision_dist is not None and best.vision_dist <= 0.30)
        )

        if strong_hash_ncc or strong_sift:
            selected_uuid = best.uuid
            if not _is_meaningful_upgrade(blog, best, missing_exif_mode=missing_exif_mode):
                status = "no_upgrade"
                decision = "skip"
                reason = (
                    f"Matched {best.filename} ({best.width}x{best.height}), "
                    "no resolution or EXIF upgrade available"
                )
            else:
                status = "auto"
                decision = "approve"
                reason = (
                    f"High-confidence {best.match_method} match "
                    f"(NCC={best.ncc:.3f}, pHash={best.phash_dist}, dHash={best.dhash_dist}"
                    + (f", SIFT={best.sift_inliers}" if best.sift_inliers else "")
                    + ")"
                )
        elif plausible:
            selected_uuid = best.uuid
            if not _is_meaningful_upgrade(blog, best, missing_exif_mode=missing_exif_mode):
                status = "no_upgrade"
                decision = "skip"
                reason = f"Plausible match {best.filename} ({best.width}x{best.height}) offers no upgrade"
            else:
                status = "review"
                decision = "pending"
                if runner_up and ncc_margin < 0.04 and best.ncc >= 0.90:
                    reason = f"Close burst tie with runner-up (NCC {best.ncc:.3f} vs {runner_up.ncc:.3f})"
                else:
                    reason = (
                        f"Medium-confidence match — please verify visually "
                        f"(NCC={best.ncc:.3f}, pHash={best.phash_dist}, dHash={best.dhash_dist})"
                    )

    return MatchRecord(
        rel_path=blog.rel_path,
        blog_path=str(blog.path),
        post_date=blog.post_date.isoformat() if blog.post_date else None,
        exif_date=blog.exif_date.isoformat() if blog.exif_date else None,
        blog_width=blog.width,
        blog_height=blog.height,
        blog_gps=list(blog.gps) if blog.gps else None,
        status=status,
        decision=decision,
        selected_uuid=selected_uuid,
        reason=reason,
        candidates_checked=len(seen_uuids),
        candidates=top,
    )


# ---------------------------------------------------------------------------
# Self-contained HTML review report generator
# ---------------------------------------------------------------------------

def _make_data_uri(path: Optional[str], max_dim: int = 900) -> str:
    """Create a JPEG data URI for offline embedding in review.html (sized for QuickLook popover)."""
    if not path or not Path(path).is_file():
        return ""
    try:
        with Image.open(path) as raw:
            im = ImageOps.exif_transpose(raw).convert("RGB")
            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=78, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return ""


def generate_review_html(manifest: dict[str, Any], out_html: Path) -> None:
    """Generate a self-contained side-by-side HTML review page for a manifest."""
    records = manifest.get("records", [])
    thumbs: dict[str, str] = {}
    for rec in records:
        bp = rec.get("blog_path")
        if bp and bp not in thumbs:
            thumbs[bp] = _make_data_uri(bp)
        for cand in rec.get("candidates", []):
            cp = cand.get("match_path")
            if cp and cp not in thumbs:
                thumbs[cp] = _make_data_uri(cp)

    payload_json = json.dumps(manifest, ensure_ascii=False).replace("</", "<\\/")
    thumbs_json = json.dumps(thumbs, ensure_ascii=False).replace("</", "<\\/")

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Blog Photo Upgrade Review</title>
<style>
  :root {{
    --bg: #f6f7f9; --card: #ffffff; --border: #dde2e8; --text: #1c2430;
    --muted: #5a6678; --accent: #1d63dc; --ok: #1b8a4b; --warn: #c77700; --bad: #c0392b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); }}
  header {{ position: sticky; top: 0; z-index: 10; background: var(--card); border-bottom: 1px solid var(--border); padding: 12px 20px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }}
  header h1 {{ margin: 0; font-size: 16px; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  button {{ cursor: pointer; border: 1px solid var(--border); background: #fff; color: var(--text); border-radius: 6px; padding: 6px 11px; font-size: 13px; }}
  button:disabled {{ opacity: 0.45; cursor: default; }}
  button.active {{ background: var(--accent); color: #fff; border-color: var(--accent); }}
  button.primary {{ background: var(--ok); color: #fff; border-color: var(--ok); font-weight: 600; }}
  .stats {{ font-size: 13px; color: var(--muted); }}
  .kbd-bar {{ max-width: 1440px; margin: 12px auto 0; padding: 0 16px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; color: var(--muted); font-size: 13px; }}
  .nav-group {{ display: flex; gap: 8px; align-items: center; }}
  .row-pos {{ font-weight: 600; color: var(--text); min-width: 90px; text-align: center; }}
  kbd {{ display: inline-block; padding: 1px 6px; font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; background: #fff; border: 1px solid var(--border); border-bottom-width: 2px; border-radius: 4px; color: var(--text); }}
  main {{ max-width: 1440px; margin: 12px auto; padding: 0 16px 40px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
  .card-head {{ display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: center; margin-bottom: 8px; }}
  .path {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 14px; font-weight: 600; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 99px; font-size: 11px; font-weight: 600; text-transform: uppercase; }}
  .b-auto {{ background: #e3f6eb; color: var(--ok); }}
  .b-review {{ background: #fff3db; color: var(--warn); }}
  .b-unmatched {{ background: #fdecea; color: var(--bad); }}
  .b-no_upgrade {{ background: #eceff4; color: var(--muted); }}
  .b-focus {{ background: #e6effd; color: var(--accent); margin-left: 6px; }}
  .b-largest {{ background: #fef3c7; color: #92400e; margin-left: 6px; }}
  .size-largest {{ background: #fef3c7; color: #92400e; padding: 1px 5px; border-radius: 4px; font-weight: 700; }}
  .grid {{ display: grid; grid-template-columns: 320px 1fr; gap: 16px; align-items: start; }}
  @media (max-width: 900px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  .cands {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }}
  .pane {{ border: 2px solid var(--border); border-radius: 8px; padding: 10px; background: #fafbfc; transition: border-color 0.1s, box-shadow 0.1s; }}
  .pane.cand-pane {{ cursor: pointer; }}
  .pane.largest {{ border-color: #eab308; background: #fffdf4; }}
  .pane.focused {{ border-color: var(--accent); box-shadow: 0 0 0 3px rgba(29, 99, 220, 0.22); }}
  .pane.selected {{ border-color: var(--ok); background: #eefaf2; }}
  .pane.selected.focused {{ border-color: var(--ok); box-shadow: 0 0 0 3px rgba(29, 99, 220, 0.32); }}
  .pane img {{ width: 100%; height: 300px; object-fit: contain; background: #111; border-radius: 4px; display: block; }}
  .meta {{ margin-top: 8px; font-size: 12px; color: var(--muted); }}
  .meta strong {{ color: var(--text); }}
  .actions {{ margin-top: 8px; display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }}
  .reason {{ font-size: 12px; color: var(--muted); margin-bottom: 12px; }}
  .ql-backdrop {{ position: fixed; inset: 0; z-index: 100; background: rgba(15, 20, 28, 0.86); display: none; align-items: center; justify-content: center; padding: 20px; }}
  .ql-backdrop.open {{ display: flex; }}
  .ql-box {{ background: #141922; color: #f0f3f8; border: 1px solid rgba(255,255,255,0.14); border-radius: 12px; padding: 14px; max-width: 94vw; max-height: 92vh; display: flex; flex-direction: column; gap: 10px; box-shadow: 0 24px 60px rgba(0,0,0,0.55); }}
  .ql-box img {{ max-width: 90vw; max-height: 78vh; object-fit: contain; background: #000; border-radius: 6px; display: block; margin: 0 auto; }}
  .ql-caption {{ display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; align-items: center; font-size: 13px; color: #c5cedb; }}
  .ql-caption strong {{ color: #fff; }}
  .ql-caption kbd {{ background: #263042; border-color: #3d4b63; color: #fff; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Blog Photo Upgrade Review</h1>
    <div class="stats" id="stats"></div>
  </div>
  <div class="controls">
    <button data-filter="review" class="active">Needs review</button>
    <button data-filter="auto">Auto-matched</button>
    <button data-filter="unmatched">Unmatched</button>
    <button data-filter="no_upgrade">No upgrade</button>
    <button data-filter="all">All</button>
    <button class="primary" id="downloadBtn">Download manifest.json</button>
  </div>
</header>
<div class="kbd-bar">
  <div class="nav-group">
    <button id="prevRowBtn">↑ Prev</button>
    <span class="row-pos" id="rowPos">0 / 0</span>
    <button id="nextRowBtn">↓ Next</button>
  </div>
  <div>
    <kbd>↑</kbd><kbd>↓</kbd> change row &nbsp;·&nbsp;
    <kbd>←</kbd><kbd>→</kbd> switch photo &nbsp;·&nbsp;
    <kbd>Space</kbd> QuickLook &nbsp;·&nbsp;
    <kbd>Enter</kbd> pick &amp; next &nbsp;·&nbsp;
    <kbd>S</kbd> skip &amp; next
  </div>
</div>
<main id="list"></main>
<div class="ql-backdrop" id="quicklook" role="dialog" aria-modal="true" aria-label="QuickLook preview">
  <div class="ql-box" id="qlBox">
    <img id="qlImg" src="" alt="" />
    <div class="ql-caption">
      <div id="qlMeta"></div>
      <div>
        <kbd>←</kbd><kbd>→</kbd> switch &nbsp;·&nbsp;
        <kbd>Enter</kbd> pick &amp; next &nbsp;·&nbsp;
        <kbd>Space</kbd>/<kbd>Esc</kbd> close
      </div>
    </div>
  </div>
</div>
<script>
const manifest = {payload_json};
const thumbs = {thumbs_json};
let currentFilter = 'review';
let currentRowIdx = 0;
let focusedCandIdx = 0;
let quickLookOpen = false;

function esc(s) {{
  return String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}

function candPixels(c) {{
  return (c && c.width > 0 && c.height > 0) ? (c.width * c.height) : 0;
}}

function formatMp(px) {{
  return px > 0 ? ` (${{(px / 1e6).toFixed(1)}} MP)` : '';
}}

function maxCandPixels(cands) {{
  let best = 0;
  for (const c of cands || []) {{
    const px = candPixels(c);
    if (px > best) best = px;
  }}
  return best;
}}

function filteredRecords() {{
  return manifest.records.filter(r => currentFilter === 'all' || r.status === currentFilter);
}}

function syncFocusedCandidate(rec) {{
  const cands = (rec && rec.candidates) || [];
  if (!cands.length) {{
    focusedCandIdx = 0;
    return;
  }}
  const selIdx = cands.findIndex(c => c.uuid === rec.selected_uuid);
  focusedCandIdx = selIdx >= 0 ? selIdx : 0;
}}

function updateStats() {{
  const recs = manifest.records;
  const counts = {{ auto: 0, review: 0, unmatched: 0, no_upgrade: 0, approved: 0, skipped: 0, pending: 0 }};
  for (const r of recs) {{
    counts[r.status] = (counts[r.status] || 0) + 1;
    if (r.decision === 'approve') counts.approved++;
    else if (r.decision === 'skip') counts.skipped++;
    else counts.pending++;
  }}
  document.getElementById('stats').textContent =
    `Total: ${{recs.length}} | Auto: ${{counts.auto}} | Review: ${{counts.review}} | Unmatched: ${{counts.unmatched}} | No upgrade: ${{counts.no_upgrade}} — Approved: ${{counts.approved}}, Pending: ${{counts.pending}}, Skipped: ${{counts.skipped}}`;
}}

function renderQuickLook() {{
  const overlay = document.getElementById('quicklook');
  if (!quickLookOpen) {{
    overlay.classList.remove('open');
    return;
  }}
  const recs = filteredRecords();
  const r = recs[currentRowIdx];
  const cands = (r && r.candidates) || [];
  const cand = cands[focusedCandIdx];
  const src = cand ? thumbs[cand.match_path] : '';
  if (!cand || !src) {{
    quickLookOpen = false;
    overlay.classList.remove('open');
    return;
  }}
  const px = candPixels(cand);
  const isLargest = cands.length > 1 && px > 0 && px === maxCandPixels(cands);
  const img = document.getElementById('qlImg');
  img.src = src;
  img.alt = cand.filename || '';
  document.getElementById('qlMeta').innerHTML =
    `<strong>#${{focusedCandIdx + 1}} ${{esc(cand.filename)}}</strong> &nbsp;·&nbsp; ${{cand.width}}×${{cand.height}}${{formatMp(px)}}${{isLargest ? '<span class="badge b-largest">★ Most pixels</span>' : ''}} &nbsp;·&nbsp; Score ${{cand.score}} (NCC ${{cand.ncc}}) &nbsp;·&nbsp; ${{esc(cand.date || 'unknown')}}`;
  overlay.classList.add('open');
}}

function closeQuickLook() {{
  if (quickLookOpen) {{
    quickLookOpen = false;
    renderQuickLook();
  }}
}}

function toggleQuickLook() {{
  if (quickLookOpen) {{
    closeQuickLook();
    return;
  }}
  const recs = filteredRecords();
  const r = recs[currentRowIdx];
  const cands = (r && r.candidates) || [];
  const cand = cands[focusedCandIdx];
  if (cand && thumbs[cand.match_path]) {{
    quickLookOpen = true;
    renderQuickLook();
  }}
}}

function render() {{
  updateStats();
  const list = document.getElementById('list');
  const recs = filteredRecords();
  const prevBtn = document.getElementById('prevRowBtn');
  const nextBtn = document.getElementById('nextRowBtn');
  const rowPos = document.getElementById('rowPos');

  if (!recs.length) {{
    currentRowIdx = 0;
    focusedCandIdx = 0;
    quickLookOpen = false;
    renderQuickLook();
    rowPos.textContent = '0 / 0';
    prevBtn.disabled = true;
    nextBtn.disabled = true;
    list.innerHTML = '<div class="card">No images in this category.</div>';
    return;
  }}

  if (currentRowIdx < 0) currentRowIdx = 0;
  if (currentRowIdx >= recs.length) currentRowIdx = recs.length - 1;

  const r = recs[currentRowIdx];
  const cands = r.candidates || [];
  if (focusedCandIdx < 0) focusedCandIdx = 0;
  if (cands.length && focusedCandIdx >= cands.length) focusedCandIdx = cands.length - 1;

  rowPos.textContent = `${{currentRowIdx + 1}} / ${{recs.length}}`;
  prevBtn.disabled = currentRowIdx === 0;
  nextBtn.disabled = currentRowIdx >= recs.length - 1;

  const bThumb = thumbs[r.blog_path] || '';
  const maxPx = maxCandPixels(cands);
  const candsHtml = cands.map((c, idx) => {{
    const isSel = r.decision === 'approve' && r.selected_uuid === c.uuid;
    const isFoc = idx === focusedCandIdx;
    const px = candPixels(c);
    const isLargest = cands.length > 1 && maxPx > 0 && px === maxPx;
    const cThumb = thumbs[c.match_path] || '';
    const classes = ['pane', 'cand-pane', isLargest ? 'largest' : '', isSel ? 'selected' : '', isFoc ? 'focused' : ''].filter(Boolean).join(' ');
    const sizeText = `${{c.width}}×${{c.height}}${{formatMp(px)}}`;
    return `
      <div class="${{classes}}" data-cand-idx="${{idx}}" data-uuid="${{esc(c.uuid)}}">
        ${{cThumb ? `<img src="${{cThumb}}" alt="${{esc(c.filename)}}" />` : '<div style="height:300px;display:flex;align-items:center;justify-content:center;color:#888">No local preview</div>'}}
        <div class="meta">
          <div><strong>#${{idx + 1}} ${{esc(c.filename)}}</strong>${{isFoc ? '<span class="badge b-focus">Focused</span>' : ''}}${{isLargest ? '<span class="badge b-largest">★ Most pixels</span>' : ''}}</div>
          <div>Size: <strong class="${{isLargest ? 'size-largest' : ''}}">${{sizeText}}</strong>${{c.has_edits ? ' · Edited' : ''}}${{c.in_cloud_only ? ' · iCloud' : ''}}</div>
          <div>Score: ${{c.score}} | NCC: ${{c.ncc}} | pHash: ${{c.phash_dist}} | dHash: ${{c.dhash_dist}}${{c.sift_inliers != null ? ` | SIFT: ${{c.sift_inliers}}` : ''}}</div>
          <div>Method: ${{esc(c.match_method || '')}} | Date: ${{esc(c.date || 'unknown')}}${{c.date_delta_hours != null ? ` (Δ${{c.date_delta_hours}}h)` : ''}}</div>
          ${{c.gps_distance_km != null ? `<div>GPS Δ: ${{c.gps_distance_km}} km</div>` : ''}}
        </div>
        <div class="actions">
          <button data-act="pick" data-cand-idx="${{idx}}" data-rel="${{esc(r.rel_path)}}" data-uuid="${{esc(c.uuid)}}" class="${{isSel ? 'primary' : ''}}">${{isSel ? '✓ Approved' : 'Use this photo (Enter)'}}</button>
        </div>
      </div>`;
  }}).join('');

  list.innerHTML = `
    <div class="card">
      <div class="card-head">
        <span class="path">${{esc(r.rel_path)}}</span>
        <div>
          <span class="badge b-${{esc(r.status)}}">${{esc(r.status)}}</span>
          <button data-act="skip" data-rel="${{esc(r.rel_path)}}" class="${{r.decision === 'skip' ? 'active' : ''}}">${{r.decision === 'skip' ? 'Skipped' : 'Skip (S)'}}</button>
        </div>
      </div>
      <div class="reason">${{esc(r.reason)}} (checked ${{r.candidates_checked}} candidates)</div>
      <div class="grid">
        <div class="pane">
          ${{bThumb ? `<img src="${{bThumb}}" alt="${{esc(r.rel_path)}}" />` : ''}}
          <div class="meta">
            <div><strong>Current blog image</strong></div>
            <div>Size: <strong>${{r.blog_width}}×${{r.blog_height}}</strong></div>
            <div>Post date: ${{esc(r.post_date || 'unknown')}}</div>
            <div>EXIF date: ${{esc(r.exif_date || 'none')}}</div>
          </div>
        </div>
        <div class="cands">${{candsHtml || '<div class="meta">No candidates.</div>'}}</div>
      </div>
    </div>`;
  renderQuickLook();
}}

function moveRow(delta) {{
  const recs = filteredRecords();
  if (!recs.length) return;
  const next = Math.max(0, Math.min(recs.length - 1, currentRowIdx + delta));
  if (next !== currentRowIdx) {{
    quickLookOpen = false;
    currentRowIdx = next;
    syncFocusedCandidate(recs[currentRowIdx]);
    render();
  }}
}}

function moveCandidate(delta) {{
  const recs = filteredRecords();
  const r = recs[currentRowIdx];
  const cands = (r && r.candidates) || [];
  if (!cands.length) return;
  const next = Math.max(0, Math.min(cands.length - 1, focusedCandIdx + delta));
  if (next !== focusedCandIdx) {{
    focusedCandIdx = next;
    render();
  }}
}}

function pickFocusedCandidate(advance = false) {{
  const recs = filteredRecords();
  const r = recs[currentRowIdx];
  const cands = (r && r.candidates) || [];
  if (!r || !cands.length) return;
  const cand = cands[focusedCandIdx];
  if (!cand) return;
  r.selected_uuid = cand.uuid;
  r.decision = 'approve';
  quickLookOpen = false;
  if (advance && currentRowIdx < recs.length - 1) {{
    currentRowIdx += 1;
    syncFocusedCandidate(recs[currentRowIdx]);
  }}
  render();
}}

function skipCurrentRow(advance = false) {{
  const recs = filteredRecords();
  const r = recs[currentRowIdx];
  if (!r) return;
  r.decision = 'skip';
  quickLookOpen = false;
  if (advance && currentRowIdx < recs.length - 1) {{
    currentRowIdx += 1;
    syncFocusedCandidate(recs[currentRowIdx]);
  }}
  render();
}}

document.querySelectorAll('button[data-filter]').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.querySelectorAll('button[data-filter]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    currentFilter = btn.dataset.filter;
    currentRowIdx = 0;
    quickLookOpen = false;
    const recs = filteredRecords();
    syncFocusedCandidate(recs[0]);
    btn.blur();
    render();
  }});
}});

document.getElementById('prevRowBtn').addEventListener('click', e => {{
  e.currentTarget.blur();
  moveRow(-1);
}});

document.getElementById('nextRowBtn').addEventListener('click', e => {{
  e.currentTarget.blur();
  moveRow(1);
}});

document.getElementById('quicklook').addEventListener('click', e => {{
  if (e.target.id === 'quicklook') closeQuickLook();
}});

document.getElementById('list').addEventListener('click', e => {{
  const btn = e.target.closest('button[data-act]');
  if (btn) {{
    btn.blur();
    const rec = manifest.records.find(r => r.rel_path === btn.dataset.rel);
    if (!rec) return;
    if (btn.dataset.act === 'pick') {{
      if (btn.dataset.candIdx != null) focusedCandIdx = Number(btn.dataset.candIdx);
      pickFocusedCandidate(false);
    }} else if (btn.dataset.act === 'skip') {{
      skipCurrentRow(false);
    }}
    return;
  }}
  const pane = e.target.closest('.cand-pane');
  if (pane && pane.dataset.candIdx != null) {{
    focusedCandIdx = Number(pane.dataset.candIdx);
    render();
  }}
}});

window.addEventListener('keydown', e => {{
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const tag = (e.target && e.target.tagName) || '';
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

  if (e.key === 'Escape') {{
    if (quickLookOpen) {{
      e.preventDefault();
      closeQuickLook();
    }}
  }} else if (e.code === 'Space' || e.key === ' ') {{
    e.preventDefault();
    toggleQuickLook();
  }} else if (e.key === 'Enter') {{
    e.preventDefault();
    pickFocusedCandidate(true);
  }} else if (e.key === 's' || e.key === 'S') {{
    e.preventDefault();
    skipCurrentRow(true);
  }} else if (e.key === 'ArrowDown') {{
    e.preventDefault();
    moveRow(1);
  }} else if (e.key === 'ArrowUp') {{
    e.preventDefault();
    moveRow(-1);
  }} else if (e.key === 'ArrowRight') {{
    e.preventDefault();
    moveCandidate(1);
  }} else if (e.key === 'ArrowLeft') {{
    e.preventDefault();
    moveCandidate(-1);
  }}
}});

document.getElementById('downloadBtn').addEventListener('click', e => {{
  e.currentTarget.blur();
  const blob = new Blob([JSON.stringify(manifest, null, 2)], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'manifest.json';
  a.click();
  URL.revokeObjectURL(a.href);
}});

syncFocusedCandidate(filteredRecords()[0]);
render();
</script>
</body>
</html>
"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(page, encoding="utf-8")


# ---------------------------------------------------------------------------
# Apply / export / resize pipeline
# ---------------------------------------------------------------------------

def _decimal_to_dms(deg: float) -> tuple[float, float, float]:
    val = abs(deg)
    d = int(val)
    rem = (val - d) * 60.0
    m = int(rem)
    s = round((rem - m) * 60.0, 4)
    return (float(d), float(m), float(s))


_MAX_JPEG_EXIF_BYTES = 65500


def _compact_exif(src: Image.Exif) -> Image.Exif:
    """Copy essential EXIF tags (camera, dates, GPS, unique ID) into a compact EXIF block."""
    compact = Image.Exif()
    for tag in (271, 272, 274, 305, 306, 315, 33432):
        val = src.get(tag)
        if val is not None:
            compact[tag] = val
    compact[274] = 1

    try:
        src_exif_ifd = src.get_ifd(0x8769)
    except Exception:
        src_exif_ifd = None
    if src_exif_ifd:
        dst_exif_ifd = compact.get_ifd(0x8769)
        for tag in (33434, 33437, 34855, 36867, 36868, 36880, 36881, 36882, 37386, 42016, 42035, 42036):
            val = src_exif_ifd.get(tag)
            if val is not None:
                dst_exif_ifd[tag] = val

    try:
        src_gps_ifd = src.get_ifd(0x8825)
    except Exception:
        src_gps_ifd = None
    if src_gps_ifd:
        dst_gps_ifd = compact.get_ifd(0x8825)
        for tag, val in src_gps_ifd.items():
            dst_gps_ifd[tag] = val

    return compact


def build_exif_bytes(
    *,
    base_exif: Optional[Image.Exif] = None,
    date_iso: Optional[str] = None,
    gps: Optional[Sequence[float]] = None,
    camera_make: Optional[str] = None,
    camera_model: Optional[str] = None,
    unique_id: Optional[str] = None,
    strip_gps: bool = False,
) -> Optional[bytes]:
    """
    Build a TIFF/EXIF byte payload (starting with b'Exif\\x00\\x00') by merging
    optional base_exif with capture date, GPS, camera make/model, and unique ID.
    Automatically trims oversized MakerNotes/thumbnails so the result always
    fits within JPEG's 64 KB APP1 segment limit.
    """
    exif = base_exif if base_exif is not None else Image.Exif()
    exif[274] = 1  # Normalise Orientation since pixels are already oriented

    if camera_make and not exif.get(271):
        exif[271] = camera_make
    if camera_model and not exif.get(272):
        exif[272] = camera_model

    if date_iso:
        exif_ifd = exif.get_ifd(0x8769)
        if not exif_ifd.get(36867):
            try:
                dt = _to_naive_utc(datetime.datetime.fromisoformat(date_iso.replace("Z", "+00:00")))
            except ValueError:
                dt = None
            if dt is not None:
                exif_str = dt.strftime("%Y:%m:%d %H:%M:%S")
                if not exif.get(306):
                    exif[306] = exif_str  # DateTime
                exif_ifd[36867] = exif_str  # DateTimeOriginal
                if not exif_ifd.get(36868):
                    exif_ifd[36868] = exif_str  # DateTimeDigitized
                # Record explicit UTC offset so downstream readers don't reinterpret as local time (e.g. BST)
                if not exif_ifd.get(36881):
                    exif_ifd[36881] = "+00:00"  # OffsetTimeOriginal
                if not exif_ifd.get(36882):
                    exif_ifd[36882] = "+00:00"  # OffsetTimeDigitized
                if not exif_ifd.get(36880):
                    exif_ifd[36880] = "+00:00"  # OffsetTime

    if unique_id:
        exif_ifd = exif.get_ifd(0x8769)
        if not exif_ifd.get(42016):
            exif_ifd[42016] = unique_id  # ImageUniqueID

    if gps and len(gps) == 2 and not strip_gps:
        lat, lon = float(gps[0]), float(gps[1])
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = "N" if lat >= 0 else "S"
        gps_ifd[2] = _decimal_to_dms(lat)
        gps_ifd[3] = "E" if lon >= 0 else "W"
        gps_ifd[4] = _decimal_to_dms(lon)

    try:
        raw_bytes = exif.tobytes()
    except Exception:
        raw_bytes = None

    if raw_bytes is not None and len(raw_bytes) <= _MAX_JPEG_EXIF_BYTES:
        return raw_bytes

    # EXIF exceeded JPEG's 64 KB APP1 limit (typically huge MakerNote or embedded
    # thumbnail): strip MakerNote first, then fall back to compact essential tags.
    try:
        exif_ifd = exif.get_ifd(0x8769)
        if 37500 in exif_ifd:
            del exif_ifd[37500]  # MakerNote
        raw_bytes = exif.tobytes()
        if len(raw_bytes) <= _MAX_JPEG_EXIF_BYTES:
            return raw_bytes
    except Exception:
        pass

    try:
        compact_bytes = _compact_exif(exif).tobytes()
        return compact_bytes if len(compact_bytes) <= _MAX_JPEG_EXIF_BYTES else None
    except Exception:
        return None


def inject_jpeg_exif(jpeg_bytes: bytes, exif_bytes: bytes) -> bytes:
    """
    Losslessly insert or replace the APP1 Exif segment in a JPEG byte stream
    without decoding or re-encoding the image pixels.
    """
    if len(jpeg_bytes) < 2 or jpeg_bytes[:2] != b"\xff\xd8":
        raise ValueError("Not a valid JPEG byte stream")
    if not exif_bytes.startswith(b"Exif\x00\x00"):
        exif_bytes = b"Exif\x00\x00" + exif_bytes
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif_bytes) + 2) + exif_bytes

    out = bytearray(b"\xff\xd8")
    out.extend(app1)
    last_end = 2
    for marker, payload, seg_start, seg_end in _exif_gps._iter_jpeg_segments(jpeg_bytes):
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            out.extend(jpeg_bytes[last_end:seg_start])
            last_end = seg_end
    out.extend(jpeg_bytes[last_end:])
    return bytes(out)


def backfill_exif_only(
    blog_path: Path,
    *,
    source_path: Optional[Path] = None,
    date_iso: Optional[str] = None,
    gps: Optional[Sequence[float]] = None,
    camera_make: Optional[str] = None,
    camera_model: Optional[str] = None,
    unique_id: Optional[str] = None,
    strip_gps: bool = False,
) -> bool:
    """
    Backfill EXIF metadata (date, GPS, camera make/model, unique ID) into
    blog_path while keeping its existing pixels (e.g. Instagram square crop)
    byte-for-byte untouched for JPEGs.
    """
    base_exif: Optional[Image.Exif] = None
    if source_path and source_path.is_file():
        try:
            with Image.open(source_path) as src_im:
                base_exif = src_im.getexif()
        except Exception:
            base_exif = None

    exif_bytes = build_exif_bytes(
        base_exif=base_exif,
        date_iso=date_iso,
        gps=gps,
        camera_make=camera_make,
        camera_model=camera_model,
        unique_id=unique_id,
        strip_gps=strip_gps,
    )
    if not exif_bytes:
        return False

    suffix = blog_path.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        patched = inject_jpeg_exif(blog_path.read_bytes(), exif_bytes)
        if strip_gps:
            patched, _ = _exif_gps.strip_jpeg_gps(patched)
        blog_path.write_bytes(patched)
        return True

    # Fallback for PNG/WebP: re-save with EXIF attached
    with Image.open(blog_path) as im:
        buf = io.BytesIO()
        fmt = "PNG" if suffix == ".png" else "WEBP"
        im.save(buf, format=fmt, exif=exif_bytes)
        data = buf.getvalue()
        if strip_gps and suffix == ".png":
            data, _ = _exif_gps.strip_png_exif(data)
        blog_path.write_bytes(data)
    return True


def _ensure_readable_image(src_path: Path, tmp_dir: Path) -> Path:
    """
    Return a Pillow-readable path for src_path. If src_path is an HEIC/HEIF
    image and pillow-heif is not installed, convert it via macOS's built-in
    `sips` utility (which preserves EXIF and GPS).
    """
    try:
        with Image.open(src_path):
            return src_path
    except UnidentifiedImageError:
        sips = shutil.which("sips")
        if sips and src_path.suffix.lower() in (".heic", ".heif", ".hif"):
            converted = tmp_dir / f"{src_path.stem}_sips.jpg"
            res = subprocess.run(
                [sips, "-s", "format", "jpeg", str(src_path), "--out", str(converted)],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and converted.is_file():
                return converted
        raise


def resize_for_blog(
    src_path: Path,
    dest_path: Path,
    *,
    target_min_dim: int = 1600,
    jpeg_quality: int = 85,
    crop_box: Optional[list[float]] = None,
    strip_gps: bool = False,
    date_iso: Optional[str] = None,
    gps: Optional[Sequence[float]] = None,
    unique_id: Optional[str] = None,
) -> tuple[int, int]:
    """
    Auto-orient src_path, optionally apply normalised crop_box, resize so
    min(w, h) == target_min_dim without upscaling, and write to dest_path.
    Returns the final (width, height).
    """
    with tempfile.TemporaryDirectory(prefix="upgrade_heic_") as conv_tmp:
        readable_path = _ensure_readable_image(src_path, Path(conv_tmp))
        with Image.open(readable_path) as raw:
            exif = raw.getexif()
            im = ImageOps.exif_transpose(raw)

            if crop_box and len(crop_box) == 4:
                x0, y0, x1, y1 = crop_box
                w0, h0 = im.size
                box = (
                    max(0, int(round(x0 * w0))),
                    max(0, int(round(y0 * h0))),
                    min(w0, int(round(x1 * w0))),
                    min(h0, int(round(y1 * h0))),
                )
                if box[2] > box[0] + 16 and box[3] > box[1] + 16:
                    im = im.crop(box)

            w, h = im.size
            short_side = min(w, h)
            if short_side > target_min_dim:
                scale = target_min_dim / float(short_side)
                new_w = max(1, int(round(w * scale)))
                new_h = max(1, int(round(h * scale)))
                im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)

            final_w, final_h = im.size
            suffix = dest_path.suffix.lower()
            buf = io.BytesIO()

            exif_bytes = build_exif_bytes(
                base_exif=exif if exif else None,
                date_iso=date_iso,
                gps=gps,
                unique_id=unique_id,
                strip_gps=strip_gps,
            )

            if suffix in (".jpg", ".jpeg"):
                if im.mode != "RGB":
                    im = im.convert("RGB")
                save_kwargs: dict[str, Any] = {
                    "format": "JPEG",
                    "quality": jpeg_quality,
                    "optimize": True,
                    "progressive": True,
                }
                if exif_bytes:
                    save_kwargs["exif"] = exif_bytes
                im.save(buf, **save_kwargs)
                data = buf.getvalue()
                if strip_gps:
                    data, _ = _exif_gps.strip_jpeg_gps(data)
            elif suffix == ".png":
                im.save(buf, format="PNG", optimize=True)
                data = buf.getvalue()
                if strip_gps:
                    data, _ = _exif_gps.strip_png_exif(data)
            else:
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                im.save(buf, format="WEBP", quality=jpeg_quality)
                data = buf.getvalue()

            dest_path.write_bytes(data)
            return final_w, final_h


def apply_manifest(
    manifest: dict[str, Any],
    library: Optional[PhotoLibrary],
    *,
    target_min_dim: int = 1600,
    jpeg_quality: int = 85,
    prefer_edited: bool = True,
    preserve_crop: bool = False,
    exif_only: bool = False,
    strip_gps: bool = False,
    include_review: bool = False,
    dry_run: bool = False,
) -> dict[str, int]:
    """
    Apply approved matches in manifest.

    When exif_only=True, keeps existing blog image pixels untouched (ideal for
    1600x1600 Instagram square crops) and losslessly backfills EXIF date, GPS,
    camera info, and unique ID without needing to download iCloud originals.
    """
    stats = {"upgraded": 0, "skipped": 0, "failed": 0}
    records = manifest.get("records", [])

    with tempfile.TemporaryDirectory(prefix="upgrade_photos_") as tmp:
        tmp_root = Path(tmp)
        for idx, rec in enumerate(records):
            decision = rec.get("decision", "skip")
            if decision != "approve":
                if not (include_review and rec.get("status") == "review" and rec.get("selected_uuid")):
                    stats["skipped"] += 1
                    continue

            uuid = rec.get("selected_uuid")
            blog_path = Path(rec["blog_path"])
            if not uuid or not blog_path.is_file():
                stats["failed"] += 1
                continue

            cand = next((c for c in rec.get("candidates", []) if c.get("uuid") == uuid), None)
            if dry_run:
                if exif_only:
                    dt_s = cand.get("date") if cand else "?"
                    gps_s = cand.get("gps") if cand else None
                    print(
                        f"[dry-run exif-only] {rec['rel_path']} "
                        f"(date={dt_s}, gps={gps_s}, uuid={uuid})"
                    )
                else:
                    cw = cand["width"] if cand else "?"
                    ch = cand["height"] if cand else "?"
                    print(
                        f"[dry-run] {rec['rel_path']} "
                        f"({rec['blog_width']}x{rec['blog_height']} -> {cw}x{ch}, uuid={uuid})"
                    )
                stats["upgraded"] += 1
                continue

            if exif_only:
                local_src: Optional[Path] = None
                if library is not None:
                    lib_photo = library.get_by_uuid(uuid)
                    if lib_photo is not None:
                        local_src = lib_photo.original_path or lib_photo.edited_path
                try:
                    ok = backfill_exif_only(
                        blog_path,
                        source_path=local_src,
                        date_iso=cand.get("date") if cand else None,
                        gps=cand.get("gps") if cand else None,
                        camera_make=cand.get("camera_make") if cand else None,
                        camera_model=cand.get("camera_model") if cand else None,
                        unique_id=uuid,
                        strip_gps=strip_gps,
                    )
                    if ok:
                        print(f"[exif-backfilled] {rec['rel_path']} (uuid={uuid})")
                        stats["upgraded"] += 1
                    else:
                        print(f"[warn] Could not build EXIF for {rec['rel_path']}", file=sys.stderr)
                        stats["failed"] += 1
                except Exception as exc:
                    print(f"[warn] Error backfilling EXIF for {rec['rel_path']}: {exc}", file=sys.stderr)
                    stats["failed"] += 1
                continue

            if library is None:
                stats["failed"] += 1
                continue

            exported = library.export_photo(uuid, tmp_root / str(idx), prefer_edited=prefer_edited)
            if exported is None or not exported.is_file():
                print(f"[warn] Failed to export {uuid} for {rec['rel_path']}", file=sys.stderr)
                stats["failed"] += 1
                continue

            crop_box = cand.get("crop_box") if (preserve_crop and cand) else None
            try:
                new_w, new_h = resize_for_blog(
                    exported,
                    blog_path,
                    target_min_dim=target_min_dim,
                    jpeg_quality=jpeg_quality,
                    crop_box=crop_box,
                    strip_gps=strip_gps,
                    date_iso=cand.get("date") if cand else None,
                    gps=cand.get("gps") if cand else None,
                    unique_id=uuid,
                )
                print(
                    f"[upgraded] {rec['rel_path']} "
                    f"({rec['blog_width']}x{rec['blog_height']} -> {new_w}x{new_h})"
                )
                stats["upgraded"] += 1
            except Exception as exc:
                print(f"[warn] Error writing {rec['rel_path']}: {exc}", file=sys.stderr)
                stats["failed"] += 1

    return stats


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _resolve_sources(args: argparse.Namespace) -> list[str]:
    """Build the ordered list of source descriptors from CLI flags."""
    folders: list[str] = list(getattr(args, "folder", None) or [])
    extra_folders: list[str] = list(getattr(args, "extra_folder", None) or [])
    photos_lib = getattr(args, "photos_library", None)
    with_photos = bool(getattr(args, "with_photos", False))

    include_photos = (
        with_photos
        or photos_lib is not None
        or bool(extra_folders)
        or not folders
    )

    sources: list[str] = []
    if include_photos:
        sources.append(f"apple_photos:{photos_lib or 'default'}")
    for f in folders + extra_folders:
        sources.append(f"folder:{Path(f).expanduser().resolve()}")
    return sources


def _open_library_from_sources(sources: Sequence[str]) -> PhotoLibrary:
    backends: list[PhotoLibrary] = []
    folder_sources = [s for s in sources if s.startswith("folder:")]
    multi_folder = len(folder_sources) > 1
    folder_idx = 0

    for src in sources:
        if src.startswith("folder:"):
            folder_path = Path(src[len("folder:") :]).expanduser().resolve()
            prefix = f"{folder_idx}" if multi_folder else None
            folder_idx += 1
            backends.append(FolderPhotoBackend(folder_path, uuid_prefix=prefix))
        elif src.startswith("apple_photos:"):
            raw = src[len("apple_photos:") :]
            lib_path = None if raw == "default" else Path(raw).expanduser().resolve()
            backends.append(ApplePhotosBackend(lib_path))

    if len(backends) == 1:
        return backends[0]
    return CompositePhotoLibrary(backends)


def _open_library(args: argparse.Namespace) -> PhotoLibrary:
    return _open_library_from_sources(_resolve_sources(args))


def cmd_match(args: argparse.Namespace) -> int:
    content_root = Path(args.content).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Default --before to 2019-02 only for standard low-res runs when no date filter was passed
    before = args.before
    if before is None and args.after is None and args.year is None and not args.missing_exif:
        before = "2019-02"

    print(f"Scanning blog images in {content_root} ...")
    blog_images = scan_blog_images(
        content_root,
        before=before,
        after=args.after,
        year=args.year,
        post_filter=args.post,
        min_dim=args.min_dim,
        missing_exif=args.missing_exif,
        limit=args.limit,
    )
    if args.missing_exif:
        print(f"Found {len(blog_images)} blog image(s) missing EXIF date or GPS.")
    else:
        print(f"Found {len(blog_images)} low-res blog image(s) (min dim < {args.min_dim}px).")
    if not blog_images:
        return 0

    sources = _resolve_sources(args)
    print(f"Indexing photo source(s): {', '.join(sources)} ...")
    library = _open_library_from_sources(sources)
    print(f"Indexed {library.total_count} library photo(s).")

    fp_cache: dict[str, Optional[ImageFingerprint]] = {}
    records: list[dict[str, Any]] = []
    counts = {"auto": 0, "review": 0, "unmatched": 0, "no_upgrade": 0}

    for i, blog in enumerate(blog_images, 1):
        rec = match_blog_image(
            blog,
            library,
            fp_cache,
            post_window_days_before=args.window_before,
            post_window_days_after=args.window_after,
            expand_window=not args.no_expand_window,
            use_sift=not args.no_sift,
            use_vision=args.vision,
            missing_exif_mode=args.missing_exif,
            top_k=args.top_k,
        )
        counts[rec.status] += 1
        records.append(asdict(rec))
        if i % 25 == 0 or i == len(blog_images):
            print(
                f"  [{i}/{len(blog_images)}] "
                f"auto={counts['auto']} review={counts['review']} "
                f"unmatched={counts['unmatched']} no_upgrade={counts['no_upgrade']}"
            )

    manifest = {
        "version": 1,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "content_root": str(content_root),
        "source": sources[0],
        "sources": sources,
        "target_min_dim": args.min_dim,
        "missing_exif": args.missing_exif,
        "summary": counts,
        "records": records,
    }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Wrote manifest: {manifest_path}")

    if not args.no_html:
        review_html = out_dir / "review.html"
        generate_review_html(manifest, review_html)
        print(f"Wrote review page: {review_html}")

    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Allow overriding library source(s) via CLI, else infer from manifest
    cli_overridden = bool(
        args.folder or args.extra_folder or args.photos_library or args.with_photos
    )
    if cli_overridden:
        sources = _resolve_sources(args)
    else:
        sources = list(manifest.get("sources") or [])
        if not sources:
            src = manifest.get("source", "")
            sources = [src] if src else ["apple_photos:default"]

    # For --exif-only, opening the library is optional (used only to copy extra EXIF if local)
    library: Optional[PhotoLibrary] = None
    if not args.exif_only or cli_overridden or any(s.startswith("folder:") for s in sources):
        try:
            library = _open_library_from_sources(sources)
        except RuntimeError:
            if not args.exif_only:
                raise

    stats = apply_manifest(
        manifest,
        library,
        target_min_dim=args.min_dim,
        jpeg_quality=args.quality,
        prefer_edited=not args.original_only,
        preserve_crop=args.preserve_crop,
        exif_only=args.exif_only,
        strip_gps=args.strip_gps,
        include_review=args.include_review,
        dry_run=args.dry_run,
    )
    print(
        f"Done ({'dry-run' if args.dry_run else 'applied'}): "
        f"upgraded={stats['upgraded']} skipped={stats['skipped']} failed={stats['failed']}"
    )
    return 0 if stats["failed"] == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Match and upgrade low-res or EXIF-stripped blog photos from a local Apple Photos library."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_match = sub.add_parser("match", help="Scan blog images and find matches (dry-run)")
    p_match.add_argument("--content", required=True, help="Path to blog-content/content/posts")
    p_match.add_argument("--out", default="./upgrade-run", help="Output directory for manifest.json & review.html")
    p_match.add_argument("--photos-library", default=None, help="Path to .photoslibrary (default: system library)")
    p_match.add_argument("--folder", action="append", default=None, help="Scan a folder (and subdirectories) of photos; repeatable. Replaces Apple Photos unless --with-photos or --photos-library is also given")
    p_match.add_argument("--with-photos", action="store_true", help="Also scan the Apple Photos library when --folder is specified")
    p_match.add_argument("--extra-folder", action="append", default=None, help="Scan an extra folder (and subdirectories) in addition to the Apple Photos library; repeatable")
    p_match.add_argument("--before", default=None, help="Only scan posts before YYYY-MM (default: 2019-02 unless --after/--year/--missing-exif set)")
    p_match.add_argument("--after", default=None, help="Only scan posts from YYYY-MM onwards (inclusive)")
    p_match.add_argument("--year", type=int, default=None, help="Only scan posts from a single year (e.g. 2018)")
    p_match.add_argument("--post", default=None, help="Only scan paths matching this substring")
    p_match.add_argument("--min-dim", type=int, default=1600, help="Flag images with min(w,h) < this (default: 1600)")
    p_match.add_argument("--missing-exif", action="store_true", help="Select images missing EXIF date or GPS regardless of resolution (e.g. Instagram imports)")
    p_match.add_argument("--limit", type=int, default=None, help="Max number of blog images to process (for testing)")
    p_match.add_argument("--window-before", type=int, default=30, help="Days before post date to search (default: 30)")
    p_match.add_argument("--window-after", type=int, default=2, help="Days after post date to search (default: 2)")
    p_match.add_argument("--no-expand-window", action="store_true", help="Do not widen search to ±1 year on misses")
    p_match.add_argument("--no-sift", action="store_true", help="Disable OpenCV SIFT geometric verification")
    p_match.add_argument("--vision", action="store_true", help="Enable macOS Vision feature-print scoring")
    p_match.add_argument("--top-k", type=int, default=3, help="Number of top candidates to retain per image (default: 3)")
    p_match.add_argument("--no-html", action="store_true", help="Skip generating review.html")
    p_match.set_defaults(func=cmd_match)

    p_apply = sub.add_parser("apply", help="Export approved matches and replace or backfill blog images in-place")
    p_apply.add_argument("--manifest", required=True, help="Path to manifest.json (from match or review.html)")
    p_apply.add_argument("--photos-library", default=None, help="Override .photoslibrary path")
    p_apply.add_argument("--folder", action="append", default=None, help="Override plain photo folder path; repeatable")
    p_apply.add_argument("--with-photos", action="store_true", help="Also include Apple Photos library when --folder is specified")
    p_apply.add_argument("--extra-folder", action="append", default=None, help="Include an extra folder in addition to Apple Photos; repeatable")
    p_apply.add_argument("--min-dim", type=int, default=1600, help="Target minimum dimension in px (default: 1600, no upscaling)")
    p_apply.add_argument("--quality", type=int, default=85, help="JPEG quality (default: 85)")
    p_apply.add_argument("--original-only", action="store_true", help="Always export unedited original instead of Apple Photos edits")
    p_apply.add_argument("--preserve-crop", action="store_true", help="Re-apply SIFT-detected crop box when replacing")
    p_apply.add_argument("--exif-only", action="store_true", help="Keep existing blog image pixels (e.g. Instagram square crop) and losslessly backfill EXIF date/GPS/ID")
    p_apply.add_argument("--strip-gps", action="store_true", help="Strip GPS EXIF/XMP metadata from replaced images")
    p_apply.add_argument("--include-review", action="store_true", help="Also apply pending review matches without manual approval")
    p_apply.add_argument("--dry-run", action="store_true", help="Print planned upgrades without modifying any files")
    p_apply.set_defaults(func=cmd_apply)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
