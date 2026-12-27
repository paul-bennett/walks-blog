# Upgrading Low-Res Blog Photos from Apple Photos

[`tools/upgrade_photos.py`](../tools/upgrade_photos.py) finds higher-resolution originals for pre-2019 low-resolution blog images in your local Apple Photos library (or a plain directory of photos), lets you visually verify uncertain matches in a local browser page, and replaces approved images in-place.

All processing runs **100% locally** — no photos are ever uploaded to any cloud service.

## Setup (macOS)

1. Create a local virtual environment and install dependencies:

   ```bash
   python3 -m venv .venv-photos
   source .venv-photos/bin/activate
   pip install -r tools/upgrade_photos_requirements.txt
   ```

   For cropped or heavily colour-filtered photos, also install OpenCV so SIFT + RANSAC geometric matching activates automatically:

   ```bash
   pip install opencv-python-headless
   ```

2. Grant **Full Disk Access** to your terminal app in **System Settings → Privacy & Security → Full Disk Access** so `osxphotos` can read the Apple Photos SQLite database read-only.

> **iCloud Photos ("Optimize Mac Storage"):** During the `match` step, the script compares against local Apple Photos thumbnails/derivatives (`resources/derivatives/`) first so it does not trigger iCloud downloads across all 130k photos. Full originals are only exported/downloaded during `apply` for approved matches.

## Step 1: Test on a Single Year (`match`)

`match` is strictly read-only — it never modifies your blog or your Photos library.

```bash
python3 tools/upgrade_photos.py match \
  --content /path/to/blog-content/content/posts \
  --before 2019-02 \
  --year 2018 \
  --out ./upgrade-2018
```

Useful flags:
- `--year 2018` / `--post sidmouth` / `--limit 25` — narrow down for fast test runs.
- `--photos-library ~/Pictures/Photos\ Library.photoslibrary` — point at a specific library (defaults to the system library).
- `--extra-folder /path/to/archive` — scan a folder (and all its subdirectories) **in addition to** the Apple Photos library (repeatable).
- `--folder /path/to/photos` — scan a plain folder (and all its subdirectories) instead of Apple Photos; add `--with-photos` if you want to include Apple Photos as well.
- `--vision` — enable macOS Vision feature-print scoring (requires `pyobjc-framework-Vision`).

This produces:
- `upgrade-2018/manifest.json` — full match scores, metadata, and confidence tiers (`auto`, `review`, `unmatched`, `no_upgrade`).
- `upgrade-2018/review.html` — a self-contained offline HTML review page with embedded thumbnails.

## Step 2: Review Uncertain Matches

Open the generated review page in your browser:

```bash
open ./upgrade-2018/review.html
```

- **Auto-matched** images are pre-approved (tight EXIF timestamp + high visual similarity, or strong SIFT geometric match).
- **Needs review** shows one blog image at a time alongside its top 1–3 candidates with resolution, date delta, GPS distance, and visual scores.
- Navigate rapidly with the keyboard:
  - **↑ / ↓** — move to previous / next row
  - **← / →** — switch between alternative candidate photos (also works inside QuickLook)
  - **Space** — toggle a large QuickLook-style popover for the focused candidate (`Space` or `Esc` to dismiss)
  - **Enter** — approve/select the focused candidate and advance to the next row
  - **S** — skip the current row and advance to the next row
- Click **Download manifest.json** to save your reviewed decisions.

## Step 3: Apply Upgrades (`apply`)

Run a dry run first to check what will be replaced:

```bash
python3 tools/upgrade_photos.py apply \
  --manifest ./upgrade-2018/manifest.json \
  --dry-run
```

Then apply in-place:

```bash
python3 tools/upgrade_photos.py apply \
  --manifest ./upgrade-2018/manifest.json \
  --min-dim 1600 \
  --quality 85
```

Behaviour:
- Auto-orients via EXIF and resets the EXIF Orientation tag to `1`.
- Scales down so `min(width, height) == 1600` (never upscales originals that are already smaller, e.g. early-2000s 2 MP cameras).
- Prefers Apple Photos edited versions when present (pass `--original-only` to always export unedited originals).
- Pass `--preserve-crop` to re-apply SIFT-detected crop rectangles on cropped blog images.
- Pass `--strip-gps` if you want GPS EXIF/XMP stripped immediately (otherwise `prebuild.py` handles GPS privacy at build time).

## Backfilling EXIF on Instagram-Imported Photos (`--missing-exif` + `--exif-only`)

More recent posts imported from Instagram are already `1600×1600` square crops, but Instagram strips EXIF capture dates, camera info, unique IDs, and GPS coordinates. To keep your exact Instagram square crop while losslessly restoring EXIF metadata:

```bash
# 1. Find matches for post-Feb-2019 images missing EXIF date or GPS
#    (automatically compares centre-square crops of 4:3/3:2 originals)
python3 tools/upgrade_photos.py match \
  --content /path/to/blog-content/content/posts \
  --after 2019-02 \
  --missing-exif \
  --year 2022 \
  --out ./exif-2022

# 2. Review any uncertain matches and download manifest.json
open ./exif-2022/review.html

# 3. Losslessly inject EXIF date, GPS, camera info, and Apple Photos UUID
#    without re-encoding the JPEG pixels or downloading iCloud originals
python3 tools/upgrade_photos.py apply \
  --manifest ./exif-2022/manifest.json \
  --exif-only \
  --dry-run
```

