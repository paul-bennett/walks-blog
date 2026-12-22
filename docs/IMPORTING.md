# Importing Content & Data

Reference for running the local import and pre-build scripts on macOS (or Linux).

> [!WARNING]
> Both the Instagram importer (`tools/ig2hugo/import_instagram.py`) and the Movable Type converter (`tools/mt2hugo/convert.py`) were designed to run against the author's very specific Instagram account and Movable Type blog (with custom caption formats, trail patterns, category IDs, and custom `<mt:pabWalk>` tags). They are unlikely to do anything particularly useful for anyone else in their current forms without modification.

## 1. Local Python setup (macOS / Homebrew)

Create a local virtual environment once inside the repo (`.venv/` is gitignored):

```bash
python3 -m venv .venv
.venv/bin/pip install pyyaml fitdecode
```

*(If you also re-run the Movable Type converter, install `beautifulsoup4` too: `.venv/bin/pip install beautifulsoup4`, and ensure `pandoc` is installed via `brew install pandoc`.)*

---

## 2. Instagram import (`tools/ig2hugo/import_instagram.py`)

### Exporting from Instagram
1. Instagram → **Settings** → **Accounts Center** → **Your information and permissions** → **Export your information**.
2. Choose **Download to device** → **Some of your information** → tick **Posts** only.
3. Choose **Format: JSON** and unzip the downloaded archive.

### Running the importer
Preview what will be detected without writing files:

```bash
.venv/bin/python3 tools/ig2hugo/import_instagram.py \
  --export-dir /path/to/unzipped-instagram-export \
  --dry-run
```

Run the import:

```bash
.venv/bin/python3 tools/ig2hugo/import_instagram.py \
  --export-dir /path/to/unzipped-instagram-export
```

### What it does
- Creates draft page bundles (`draft: true`, `source: instagram`) under `content/posts/YYYY/MM/DD/<slug>/` with slugs kept `< 20` characters and short non-walk titles.
- Resizes photos to max **1600 px** (via macOS built-in `sips`, preserving EXIF GPS; override with `--max-px 0` to disable).
- Skips videos (`.mp4`/`.mov`) and adds an HTML comment noting any skipped video.
- Parses trailing walk stats (`distance_mi`, `ascent_m`, `duration`) and detects Coastwalk and long-distance trails (`Start to End` → `start`/`end` + `Start → End` title) into `categories:`.
- Formats hashtags cleanly (strips `#`, splits CamelCase words, preserves internal casing, capitalises the first letter) and adds the **`Imported From Instagram`** tag to every draft.
- **Never overwrites existing posts** by default. Pass `--overwrite-instagram` to refresh `index.md` on previously imported `source: instagram` drafts while reusing already-resized photos.

### Removing imported Instagram drafts

Every imported Instagram bundle has `source: instagram` in its `index.md` front matter. To preview and delete all of them (and prune any empty date folders):

```bash
# Preview the bundles that will be removed
grep -rl '^source: instagram$' content/posts | sed 's|/index.md$||'

# Delete them and clean up empty YYYY/MM/DD folders
grep -rl '^source: instagram$' content/posts | sed 's|/index.md$||' | xargs rm -rf
find content/posts -type d -empty -delete
```

---

## 3. Database of British & Irish Hills (`tools/dobih-upgrade.py`)

Download the latest DoBIH CSV (either the official `hillcsv.csv` or a `hill-bagging.co.uk` `hbdownload.csv` export).

Preview changes affecting hills you have already bagged:

```bash
.venv/bin/python3 tools/dobih-upgrade.py --dry-run --csv ~/Downloads/hbdownload.csv
```

Install the new release into `data/dobih/hillcsv.csv` (and optionally import any `climbed` dates from `hbdownload.csv` into `data/ascents_extra.yaml`):

```bash
.venv/bin/python3 tools/dobih-upgrade.py --csv ~/Downloads/hbdownload.csv --version 18.6 --import-climbed
```

- `--version` is optional (defaults to today's date) and is recorded in `data/dobih/VERSION`.
- Configure which lists appear on `/hills/` in `data/hill_lists.yaml`.
- Record hills climbed before the blog or without a walk post in `data/ascents_extra.yaml`.
- Each build outputs a `hill-bagging.co.uk`-compatible import CSV at `static/exports/hill-bagging.csv`.

---

## 4. GPX / Garmin FIT tracks, durations & gazetteer (`tools/prebuild.py`)

- **Track logs (`.gpx` or `.fit`):** drop any `*.gpx` or Garmin `*.fit` file into a post's bundle folder (`content/posts/YYYY/MM/DD/<slug>/`) — no front matter changes needed. Raw `.gpx`/`.fit` files in `content/posts/` are never published directly; instead `tools/prebuild.py` generates a sanitized GPX download (location, altitude, and UTC timestamp only — no heart rate or sensor extensions), simplifies the track to GeoJSON, builds the elevation profile, fills in missing distance/ascent, adds it to the walk map and site-wide `/map/`, matches DoBIH summits within 25 m (reporting 25–100 m near misses), and removes any matching `(dobih, date)` entry from `data/ascents_extra.yaml` once the post is published. Set `maintenance_ignore: [near-misses]` (legacy `hills_reviewed: true` also works) in front matter to dismiss near-miss warnings. See [`docs/REFERENCE.md`](REFERENCE.md#ferry-crossings-ferries) for multi-file tracks, GPS gap handling, and ferry crossings (`ferries:` / `tools/find_ferries.py`).
- **Walk durations:** posts (and individual `walk_legs` entries) support `duration`, `moving_duration`, and `elapsed_duration` (in `"H:MM"` format). When `moving_duration` and/or `elapsed_duration` are provided, both are displayed in the walk summary box and aggregated in `/stats/` and long-distance walk landing pages.
- **Gazetteer coordinates:** place coordinates and aliases are cached in `data/gazetteer.yaml` (hand-editable). To look up newly added place names online (OS Names API if `OS_API_KEY` is set, otherwise Nominatim):

```bash
OS_API_KEY=... .venv/bin/python3 tools/prebuild.py --lookup-gazetteer
```

### Deduplicating & organising a GPX archive by day (`tools/import_gpx.py`)

To clean up a folder tree of raw GPX files (potentially nested in subfolders with duplicate files, tracks, or segments) into one deduplicated GPX 1.1 file per day:

```bash
# Preview without writing files
python3 tools/import_gpx.py /path/to/raw-gpx-dir /path/to/daily-gpx-out --dry-run

# Run the import into a standalone YYYY/YYYY-MM/YYYY-MM-DD.gpx tree (stdlib only — no venv required)
python3 tools/import_gpx.py /path/to/raw-gpx-dir /path/to/daily-gpx-out

# Or write directly into matching Hugo walk post bundles, sending unmatched days to an unposted directory
python3 tools/import_gpx.py /path/to/raw-gpx-dir \
  --posts-dir content/posts \
  --unposted-dir /path/to/unposted-gpx \
  --dry-run
```

- **Output layout:** `<output_dir>/YYYY/YYYY-MM/YYYY-MM-DD.gpx` (using `YYYY-MM-DD_HHMMSS.gpx` from the first trackpoint's time when multiple files are needed for a day; tracks with no point timestamps go into `undated/undated.gpx`).
- **Blog posts mode (`--posts-dir` + `--unposted-dir` or positional `output_dir`):** matches each day against `content/posts/YYYY/MM/DD/<slug>/index.md` walk posts (using walk front-matter fields and the `Walks` subtree of `data/taxonomy_tree.yaml` when present). An unambiguous walk post without an existing `.gpx`/`.fit` track receives the GPX directly; unmatched, non-walk, or ambiguous multi-walk days go to the unposted directory, and posts that already have a track are skipped by default (override with `--match-any-post` / `--include-existing-tracks`).
- **Deduplication:** skips byte-identical files (SHA-256), deduplicates identical `<trkseg>`s across files by normalized `(lat, lon, UTC time)` (keeping the richest copy and merging any extra fields from dropped duplicates), and drops strict-subset segments whose timestamped points are already covered by a longer segment on the same day.
- **Data preserved:** keeps all `<trkpt>` data (elevation, timestamps, sensor `<extensions>` such as heart rate/cadence/temperature, and original XML namespace prefixes), track metadata (`<name>`, `<desc>`, `<type>`, etc.), and file `<metadata>` (`<author>`, `<copyright>`, `<time>`, `<bounds>`). Waypoints (`<wpt>`) and planned routes (`<rte>`) are ignored.
- **Recovery & bogus dates:** truncated GPX files are automatically recovered up to the last complete trackpoint/segment (with a warning). Non-standard `time`/`ele` attributes on `<trkpt>` are promoted to GPX 1.1 elements, and bogus pre-1990 timestamps (such as Unix epoch `1970-01-01` or Garmin epoch `1989-12-31`) are stripped — falling back to an unambiguous date in the filename (`YYYY-MM-DD`, `YYYYMMDD`, or `DD-MMM-YY`) when no valid point timestamps remain.
- **Options:** `--timezone Europe/London` (default `UTC`) to bucket midnight-crossing tracks by local date, `--split-tracks` to write each distinct track on a day to its own `YYYY-MM-DD_HHMMSS.gpx` file, `--overwrite` to allow writing into an existing non-empty output/unposted directory (using `_HHMMSS` suffixes on collisions), and `-v`/`--verbose`.

### Splitting accidental car/bus/train sections & >5 km gaps in-place (`tools/split_gpx.py`)

To separate accidental car, bus, or train sections out of an already-imported GPX file (while keeping ferries intact) and split walking tracks separated by more than 5 km:

```bash
# Preview splits on one or more files without modifying anything
python3 tools/split_gpx.py content/posts/2024/05/01/my-walk/2024-05-01.gpx --dry-run

# Split in-place (moves original to 2024-05-01.gpx.orig)
python3 tools/split_gpx.py content/posts/2024/05/01/my-walk/2024-05-01.gpx
```

- **Safe in-place workflow:** if no transport sections and no >5 km walking gaps are detected, the file is left completely untouched. Otherwise, the original is moved to `<file>.orig`, walking segments are written back under `<stem>.gpx` (with additional walking groups >5 km apart written to `<stem>_HHMMSS.gpx`), and car/bus/train sections are written to `<stem>-transport.gpx`. Remove `.gpx.orig` backups once you have verified the split (or exclude `\.gpx\.orig$` in `hugo.toml`'s `ignoreFiles`).
- **Ferry protection:** uses the bundled offline UK & Ireland OpenStreetMap `way["route"="ferry"]` dataset (`tools/data/osm_ferries_uk.json`) by default with zero network calls, keeping high-speed segments that run along a ferry corridor inside the walking file. Pass `--ferries-cache <file>` to supply a custom cache, `--fetch-ferries` to query Overpass live (e.g. for tracks outside the UK & Ireland), or `--no-ferries` to disable.
- **Tuning options:** `--max-walk-kmh 15`, `--boundary-kmh 9`, `--min-transport-sec 60`, `--min-transport-m 300`, `--split-gap-km 5` (`0` to disable), `--timezone`, `--overwrite`, and `--dry-run`.

---

## 5. Photo EXIF GPS markers & location privacy (`tools/prebuild.py`, `tools/postbuild.py`)

`tools/prebuild.py` automatically extracts EXIF GPS coordinates from bundle `.jpg`/`.jpeg` photos and plots them as clickable thumbnail markers on each post's Leaflet map (with start/end place markers derived from the GPX/FIT track when present, or from `data/gazetteer.yaml` otherwise).

To prevent home or private locations from leaking onto maps, downloadable tracks, or photographs, two mechanisms are supported:

### Geographic exclusion zones (`data/location_exclusions.yaml`)

Keep a private `data/location_exclusions.yaml` in your site repository (never published to the built site):

```yaml
default_strip_radius_m: 250
default_warn_radius_m: 1000
track_policy: trim          # "trim" (default) or "warn"
zones:
  - label: "Home"
    postcode: "AB12 3CD"   # optional UK postcode; resolved once via --lookup-exclusions
    strip_radius_m: 250    # optional; defaults to default_strip_radius_m
    warn_radius_m: 1000    # optional; defaults to default_warn_radius_m
    track_policy: trim     # optional per-zone override ("trim" or "warn")
    lat: 56.123456         # populated by --lookup-exclusions or entered directly
    lon: -4.123456
```

- **Resolving UK postcodes:** Run `--lookup-exclusions` once locally to resolve any zone with a UK `postcode` and missing `lat`/`lon` via [postcodes.io](https://postcodes.io/) and cache the coordinates back into `data/location_exclusions.yaml` (so normal local and CI builds make zero network calls):
  ```bash
  .venv/bin/python3 themes/walks-blog/tools/prebuild.py --lookup-exclusions
  ```
- **Strip radius (`strip_radius_m`, default `250 m`):** Any geotagged photo within `strip_radius_m` of a zone is omitted from the post's Leaflet map (`static/generated/routes/*.json`) and added to `data/generated/strip_location.json`.
- **Warning radius (`warn_radius_m`, default `1000 m`):** Photos outside `strip_radius_m` but within `warn_radius_m` are **not** stripped, but are flagged under **Nearby Warnings** on the staging Maintenance report so you can review them and either widen `strip_radius_m` or mark the post `strip_location: true`.
- **GPX/FIT track policy (`track_policy`, default `trim`):**
  - `trim`: leading and trailing track points inside `strip_radius_m` are automatically trimmed before emitting published route GeoJSON (`static/generated/routes/*.json`), sanitised GPX downloads (`static/generated/routes/*.gpx`), site-wide `/map/` features, and track-derived start/end markers — while preserving full track distance, ascent, and DoBIH summit matching.
  - `warn`: tracks are left untouched and flagged as warnings on `/maintenance/photo-map/` (incrementing the Maintenance sidebar warning badge).
  - Tracks whose untrimmed start/end falls within `warn_radius_m`, or whose interior passes through `strip_radius_m`, are also reported as warnings.

### Per-post override (`strip_location: true`)

For one-off posts outside any geographic exclusion zone, set `strip_location: true` in the post's front matter. All images in that post's bundle are omitted from maps and queued for EXIF GPS stripping, and any track/place markers for that post are omitted from published maps.

### Lossless EXIF/XMP GPS stripping (`tools/postbuild.py`)

Run `tools/postbuild.py <public_dir>` immediately after `hugo`:

```bash
.venv/bin/python3 themes/walks-blog/tools/postbuild.py public
```

- Losslessly and deterministically removes the TIFF `GPSInfo` IFD (`0x8825`, zeroing GPS data bytes in place without recompressing pixels) and `exif:GPS*` XMP tags from JPEGs, and drops `eXIf`/GPS XMP chunks from PNGs.
- Only modifies files inside `<public_dir>` — original source photos in `content/posts/` are never mutated.

### Staging Maintenance reports (`/maintenance/lint/`, `/maintenance/photo-map/`)

On staging builds (`params.staging = true`), the Maintenance sidebar includes:
- **Site lint (N)** (`/maintenance/lint/`): unified compiler-style audit covering all 20 content, front-matter, walk-data, GPS, privacy, and media rules (see [`docs/LINTING.md`](LINTING.md)).
- **Photo map (N)** (`/maintenance/photo-map/`, with a warning badge when any photos or tracks trigger a location warning), combining:
  - A clustered Leaflet map of all non-stripped geotagged photographs (with clickable thumbnail popups linking to each post, amber markers for nearby-warning photos, red circles for exclusion zones, and dashed amber circles for warning zones).
  - The **Exclusion Zones** list (label, postcode, strip radius, warning radius, track policy).
  - **Tracks in Exclusion / Warning Zones** (trimmed or flagged GPX/FIT tracks with post links and details).
  - **Nearby Warnings** (photos between `strip_radius_m` and `warn_radius_m`).
  - **Stripped Images** (all stripped photos with post links and reasons).

Neither these maintenance pages, nor `static/generated/all_photos.json`, nor `data/location_exclusions.yaml` is ever built on the live site.

---

## 6. Movable Type migration (`tools/mt2hugo/convert.py`)

Used for the initial migration from MT 4.25 SQLite (`mt.db`) and the published site folder:

```bash
.venv/bin/python3 tools/mt2hugo/convert.py \
  --db /path/to/mt-copy.db \
  --out . \
  --site-dir /path/to/public_html
```

- **Never commit `mt.db`** to git (it contains password hashes and private metadata).
- Outputs `tools/mt2hugo/conversion_report.md` and `static/.htaccess` (301 redirects from old MT URLs).

---

## 7. Local build & preview

Always run `prebuild.py` before `hugo` (since `data/generated/` is gitignored and generated at build time):

```bash
# Live preview (published posts only)
.venv/bin/python3 themes/walks-blog/tools/prebuild.py
hugo server

# Staging preview (includes drafts, future-dated posts, and Maintenance pages)
.venv/bin/python3 themes/walks-blog/tools/prebuild.py --staging
hugo server --config hugo.toml,config/staging/hugo.toml

# Full production build including lossless EXIF GPS stripping
.venv/bin/python3 themes/walks-blog/tools/prebuild.py
hugo --minify --gc --destination public
.venv/bin/python3 themes/walks-blog/tools/postbuild.py public
```
