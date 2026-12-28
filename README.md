# walks-blog

A Hugo theme and Python pre/post-build pipeline for walking, long-distance trail, and UK hill-bagging blogs.

## Features

- **Chained long-distance walks:** Define hierarchical walk categories in `data/taxonomy_tree.yaml` with `chained: true` (automatic prev/next stage navigation and cumulative distance) and `completed: true` (shows `Stage X of Y` totals on finished trails while keeping ongoing walks incremental-build friendly).
- **GPX & Garmin FIT tracks + ferry crossings:** Drop `.gpx` or `.fit` files in a post bundle to render an interactive Leaflet map (with zoom-responsive direction chevrons, full-window expand, and ocean-blue `~` ferry crossings), interactive elevation/temperature profile, track-derived start/end markers, and a sanitised GPX download.
- **Photo EXIF GPS markers & location privacy:** Automatically plots geotagged bundle photos on post maps with clickable thumbnail popups and lightbox zoom — and for photos without EXIF GPS on tracked posts, automatically infers coordinates by matching their EXIF capture timestamp against the post's GPX/FIT track (with `Europe/London` GMT/BST handling and linear interpolation). Supports geographic exclusion zones (`data/location_exclusions.yaml` with strip and warning radii) plus per-post `strip_location: true` front matter to omit map locations and losslessly strip EXIF/XMP GPS metadata from published photos via `tools/postbuild.py`.
- **UK hill-bagging (DoBIH):** Tracks Munros, Corbetts, Marilyns, County Tops, etc., auto-matches hills from GPX/FIT tracks, and renders progress bars, interactive maps, sortable tables, elevation summit markers, and hill-bagging.co.uk CSV exports.
- **Full-text search & selective incremental builds:** Static [Pagefind](https://pagefind.app/) search index built by `postbuild.py`, single-render `/sidebar.html` fragment, and content-fingerprinted minified CSS/JS assets.
- **Calendar archives, Site Lint & pull-based hosting:** Decade-aligned calendar archives, staging-only Maintenance & Site Lint dashboard ([`docs/LINTING.md`](docs/LINTING.md)), and zero-credential pull-based deployment ([`docs/HOSTING.md`](docs/HOSTING.md)).

---

## Prerequisites

- **Hugo** v0.140+ (tested with v0.172.4)
- **Python 3.12+** with `pyyaml` and `fitdecode`:
  ```bash
  pip install pyyaml fitdecode
  ```

---

## Try the Example Site

Clone this repository and run the bundled `exampleSite/`:

```bash
git clone https://github.com/paul-bennett/walks-blog.git
cd walks-blog
python3 tools/prebuild.py --root exampleSite
hugo server --source exampleSite --themesDir ..
```

Open `http://localhost:1313/` to browse the demo site.

---

## Creating Your Own Blog (Step-by-Step)

Keep your posts, photos, and personal data in your own repository (public or private) and attach `walks-blog` as a Hugo theme submodule.

### 1. Create your site repository and add the theme

```bash
mkdir my-walking-blog
cd my-walking-blog
git init
git submodule add https://github.com/paul-bennett/walks-blog.git themes/walks-blog
```

### 2. Copy the starter configuration and data files

```bash
cp themes/walks-blog/exampleSite/hugo.toml .
cp themes/walks-blog/exampleSite/.gitignore .
mkdir -p data config/staging content/posts
cp themes/walks-blog/exampleSite/data/*.yaml data/
```

Edit `hugo.toml` to set your `baseURL`, `title`, `copyright`, `params.author`, `params.defaultAuthor`, and `params.featuredWalk` (the slug of the walk you want summarised in the sidebar, or leave empty to omit it).

Optionally create `config/staging/hugo.toml` for a drafts/future-posts staging preview:

```toml
buildDrafts = true
buildFuture = true

[params]
  staging = true
```

### 3. Add your first post

Each post lives in a Hugo page bundle at `content/posts/YYYY/MM/DD/<slug>/index.md`. Drop any photos (`.jpg`/`.jpeg`/`.png`) and an optional `.gpx` or `.fit` track file into the same folder:

```markdown
---
title: "Harbour Town → Cliff Head"
date: 2025-05-01T17:00:00+01:00
author: "Alex"
categories: ["Example Coast Path"]
start: "Harbour Town"
end: "Cliff Head"
distance_mi: 4.8
ascent_m: 145
duration: "2:10"
---

Write your walk report here and embed photos from the same folder:

![View from the cliffs](cliffs.jpg)
```

- **Chained walks, categories & map colours:** Edit `data/taxonomy_tree.yaml` to define your category tree. Set `chained: true` on linear walks, `completed: true` on finished trails, and `colour: "#hex"` (with optional `colour_priority: <int>`, higher wins when a post belongs to multiple categories) to colour tracks on maps. All three inherit down the tree; individual posts can override their colour via `map_colour: "#hex"` in front matter (US `color` spellings are also accepted).
- **Site Lint & staging maintenance checks:** Staging builds run 20 automated checks across front matter, links, taxonomy, walk stats, GPS tracks, privacy, and bundle media, presented in a unified compiler-style inspector at `/maintenance/lint/` (and on the command line via `prebuild.py --staging --lint`). Any rule can be dismissed per post with `maintenance_ignore` (e.g. `maintenance_ignore: [distance-discrepancy, near-misses]` or `maintenance_ignore: all`). See [`docs/LINTING.md`](docs/LINTING.md) for the complete rule reference, example infractions and fixes, and `[params.lint]` configuration options.
- **Geographic exclusion zones & per-post privacy (optional):** Create `data/location_exclusions.yaml` with `default_strip_radius_m: 250`, `default_warn_radius_m: 1000`, and a `zones:` list (`label`, `postcode` and/or `lat`/`lon`, optional `strip_radius_m` and `warn_radius_m`). Run `python3 themes/walks-blog/tools/prebuild.py --lookup-exclusions` once to resolve UK postcodes via `postcodes.io` and cache their coordinates. Any geotagged photo within `strip_radius_m` (or in a post with `strip_location: true` in front matter) is omitted from post maps and stripped of EXIF/XMP GPS by `postbuild.py`; photos between `strip_radius_m` and `warn_radius_m`, along with a clustered map of all geotagged photos and zone circles, are shown on staging at `/maintenance/photo-map/`.
- **Place coordinates:** Run `python3 themes/walks-blog/tools/prebuild.py --lookup-gazetteer` to populate `data/gazetteer.yaml` automatically (set `OS_API_KEY` to use Ordnance Survey Names API first, otherwise OpenStreetMap Nominatim is used).
- **UK hill-bagging (optional):** Fetch the latest DoBIH database into `data/dobih/` with:
  ```bash
  python3 themes/walks-blog/tools/dobih-upgrade.py
  ```

### 4. Preview locally

Run `prebuild.py` before starting `hugo server` (and re-run it whenever you add posts, photos, or tracks):

```bash
# Live preview
python3 themes/walks-blog/tools/prebuild.py
hugo server

# Or staging preview (includes drafts, future posts, and Maintenance sidebar)
python3 themes/walks-blog/tools/prebuild.py --staging
hugo server --config hugo.toml,config/staging/hugo.toml

# Print compiler-style Site Lint diagnostics to the terminal
python3 themes/walks-blog/tools/prebuild.py --staging --lint

# Force re-parsing all GPX/FIT tracks (bypassing timestamp-based route cache)
python3 themes/walks-blog/tools/prebuild.py --rebuild-routes
```

### 5. Build for production

```bash
python3 themes/walks-blog/tools/prebuild.py
hugo --minify --gc --destination public
python3 themes/walks-blog/tools/postbuild.py public
```

`postbuild.py` losslessly strips EXIF/XMP GPS metadata from published photographs belonging to `strip_location: true` posts without modifying your source files in `content/posts/`.

For full front-matter, `hugo.toml`, ferry, shortcode, and CLI reference, see [`docs/REFERENCE.md`](docs/REFERENCE.md). For Site Lint rules and configuration, see [`docs/LINTING.md`](docs/LINTING.md). For automated GitHub Actions builds and pull-based hosting, see [`docs/HOSTING.md`](docs/HOSTING.md). For privacy setup and importers, see [`docs/IMPORTING.md`](docs/IMPORTING.md).

---

## Cloning Your Site Repo on Another Machine

Always pass `--recurse-submodules` so the theme is checked out alongside your content:

```bash
git clone --recurse-submodules <your-site-repo-url>
```

If you already cloned without `--recurse-submodules`, run:

```bash
git submodule update --init --recursive
```

---

## Pulling Content and Theme Changes Together

A plain `git pull` updates your site repository's commits, but leaves the `themes/walks-blog` submodule at its previous checkout even if the pinned theme commit has moved. To pull both your blog content and the updated `walks-blog` theme in one step:

```bash
git pull --recurse-submodules
```

To make this the default behaviour so a plain `git pull` (as well as `git checkout` / `git switch`) always keeps `themes/walks-blog` in sync automatically, run once inside your site repository:

```bash
git config submodule.recurse true
```

*(Pass `--global` instead if you want this enabled across all your git repositories. Note that `git pull --recurse-submodules` checks out the theme commit already pinned by your site repository; to bump that pointer to a newer commit on `walks-blog`, see below.)*

---

## Updating the Theme Submodule

A git submodule in your site repo is pinned to a specific commit SHA of `walks-blog` rather than tracking `main` automatically. This means updates pushed to `walks-blog` will never unexpectedly break your live site — your site only adopts a new version of the theme when you explicitly bump the pointer.

To pull the latest `walks-blog` changes into your site repo:

```bash
git submodule update --remote themes/walks-blog
git add themes/walks-blog
git commit -m "Update walks-blog theme"
git push
```

- `git submodule update --remote themes/walks-blog` fetches the latest `walks-blog` commit locally.
- `git add themes/walks-blog && git commit` records the new pinned commit SHA in your site repo.
- `git push` pushes the updated pointer to GitHub, which also triggers your site repo's GitHub Actions workflow to rebuild and deploy with the updated theme.

---

## Import Scripts (`tools/ig2hugo/` & `tools/mt2hugo/`)

> [!WARNING]
> The Instagram (`tools/ig2hugo/import_instagram.py`) and Movable Type (`tools/mt2hugo/convert.py`) import scripts were written specifically for the author's own Instagram account and Movable Type blog (relying on custom caption conventions, hashtags, category IDs, and custom `<mt:pabWalk>` tags). They are included for reference only and are unlikely to do anything particularly useful for anyone else in their current forms without modification.

---

## License

Licensed under the [Apache License, Version 2.0](LICENSE).

