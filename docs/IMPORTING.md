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

## 4. GPX / Garmin FIT tracks & gazetteer (`tools/prebuild.py`)

- **Track logs (`.gpx` or `.fit`):** drop any `*.gpx` or Garmin `*.fit` file into a post's bundle folder (`content/posts/YYYY/MM/DD/<slug>/`) — no front matter changes needed. Raw `.gpx`/`.fit` files in `content/posts/` are never published directly; instead `tools/prebuild.py` generates a sanitized GPX download (location, altitude, and UTC timestamp only — no heart rate or sensor extensions), simplifies the track to GeoJSON, builds the elevation profile, fills in missing distance/ascent, adds it to the walk map and site-wide `/map/`, matches DoBIH summits within 25 m (reporting 25–100 m near misses), and removes any matching `(dobih, date)` entry from `data/ascents_extra.yaml` once the post is published. Set `hills_reviewed: true` in front matter if you want to override auto-matched hills or silence near-miss warnings.
- **Gazetteer coordinates:** place coordinates and aliases are cached in `data/gazetteer.yaml` (hand-editable). To look up newly added place names online (OS Names API if `OS_API_KEY` is set, otherwise Nominatim):

```bash
OS_API_KEY=... .venv/bin/python3 tools/prebuild.py --lookup-gazetteer
```

---

## 5. Movable Type migration (`tools/mt2hugo/convert.py`)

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

## 6. Local build & preview

Always run `prebuild.py` before `hugo` (since `data/generated/` is gitignored and generated at build time):

```bash
# Live preview (published posts only)
.venv/bin/python3 tools/prebuild.py
hugo server

# Staging preview (includes drafts and future-dated posts)
.venv/bin/python3 tools/prebuild.py --staging
hugo server -D
```
